package boundedotlphttpexporter

import (
	"context"
	"errors"
	"net/http"
	"net/http/httptest"
	"sync"
	"testing"
	"time"

	"go.opentelemetry.io/collector/component"
	"go.opentelemetry.io/collector/component/componenttest"
)

func TestSendWindowOptIn(t *testing.T) {
	f, set, cfg := isolatedConfig(t)
	ctx := context.Background()
	t.Setenv(sendWindowFlag, "true")
	if _, e := f.CreateTracesExporter(ctx, set, cfg); e == nil {
		t.Fatal("accepted without W1")
	}
	t.Setenv(w1Flag, "true")
	t.Setenv(isolationFlag, "false")
	if _, e := f.CreateTracesExporter(ctx, set, cfg); e == nil {
		t.Fatal("accepted without scheduler")
	}
	t.Setenv(isolationFlag, "true")
	t.Setenv(sendWindowFlag, "typo")
	if _, e := f.CreateTracesExporter(ctx, set, cfg); e == nil {
		t.Fatal("invalid flag ignored")
	}
	t.Setenv(sendWindowFlag, "true")
	for _, n := range []int{2, 3, 4, 10} {
		cfg.QueueConfig.NumConsumers = n
		e, err := f.CreateTracesExporter(ctx, set, cfg)
		if err != nil {
			t.Fatal(err)
		}
		q := e.(*tracesExporter).Traces.(traceQueue)
		if q.window.limit != 2 || q.window.ceiling != min(n, 4) || q.consumers != 2 {
			t.Fatal("unexpected cold or max window")
		}
	}
	logs, err := f.CreateLogsExporter(ctx, set, cfg)
	if err != nil {
		t.Fatal(err)
	}
	if logs.(*logsExporter).Logs.(logQueue).window != nil {
		t.Fatal("changed log scheduler")
	}
	set.ID = component.NewIDWithName(f.Type(), "other")
	other, err := f.CreateTracesExporter(ctx, set, cfg)
	if err != nil || HasRetryQueue(other) {
		t.Fatalf("other exporter changed %v", err)
	}
}

func TestSendWindowFeedback(t *testing.T) {
	now := time.Now()
	w := sendWindow{limit: 2, ceiling: 4}
	good := feedback{200, 110 * time.Millisecond, 10 * time.Millisecond}
	for range 4 {
		w.update(now, good, true)
	}
	if w.limit != 4 || w.gap != 20*time.Millisecond {
		t.Fatal("not pipelining")
	}
	w.update(now, feedback{status: 503}, false)
	if w.limit != 4 {
		t.Fatal("scoped retry blocked healthy requests")
	}
	w.update(now, feedback{status: 429}, false)
	w.update(now.Add(time.Millisecond), good, true)
	w.update(now.Add(2*time.Millisecond), feedback{status: 200}, true)
	if w.limit != 2 || !w.next.After(now) {
		t.Fatal("concurrent completion canceled overload response")
	}
	w.update(now.Add(time.Second), good, true)
	if w.limit != 3 {
		t.Fatal("did not recover gradually")
	}
	w.limit = 4
	w.update(now.Add(2*time.Second), feedback{200, 165 * time.Millisecond, 65 * time.Millisecond}, true)
	if w.limit != 3 || w.gap != 35*time.Millisecond {
		t.Fatal("slow success collapsed the entire transport window")
	}
	w.update(now.Add(2200*time.Millisecond), good, true)
	if w.limit != 4 {
		t.Fatal("slow success suppressed growth beyond a round trip")
	}
	for _, test := range []struct {
		header  []string
		elapsed time.Duration
	}{
		{nil, 100 * time.Millisecond}, {[]string{"bad"}, 100 * time.Millisecond}, {[]string{"-1"}, 100 * time.Millisecond},
		{[]string{"1", "1"}, 100 * time.Millisecond}, {[]string{"100001"}, 100 * time.Millisecond},
		{[]string{"20000"}, 30 * time.Millisecond},
	} {
		var f feedback
		res := &http.Response{StatusCode: 200, Header: http.Header{}}
		for _, x := range test.header {
			res.Header.Add("X-Signoz-W1-Service-Us", x)
		}
		f.observe(res, test.elapsed)
		w.limit = 4
		w.update(now.Add(3*time.Second), f, true)
		if w.limit != 2 {
			t.Errorf("unsafe growth %v", test)
		}
	}
}

func TestSendWindowHTTP(t *testing.T) {
	f, set, cfg := isolatedConfig(t)
	t.Setenv(w1Flag, "true")
	t.Setenv(sendWindowFlag, "true")
	events := make(chan string, 20)
	releases := make(chan struct{}, 20)
	ctx, cancel := context.WithTimeout(context.Background(), 6*time.Second)
	defer cancel()
	var mu sync.Mutex
	tries := map[string]int{}
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		name, err := retryRequest(r)
		if err != nil {
			t.Error(err)
			return
		}
		mu.Lock()
		tries[name]++
		n := tries[name]
		mu.Unlock()
		events <- name
		if r.Header.Get("X-Signoz-W1-Feedback") != "1" {
			t.Error("no timing request")
		}
		if name == "X0" && n == 1 {
			w.Header().Set("Retry-After", "1")
			w.WriteHeader(429)
			return
		}
		if name == "A0" || name == "B0" {
			time.Sleep(65 * time.Millisecond)
		} else {
			select {
			case <-releases:
			case <-ctx.Done():
				return
			}
		}
		w.Header().Set("X-Signoz-W1-Service-Us", "5000")
		w.WriteHeader(200)
	}))
	defer server.Close()
	cfg.Endpoint = server.URL
	exp, e := f.CreateTracesExporter(ctx, set, cfg)
	if e != nil {
		t.Fatal(e)
	}
	if err := exp.Start(ctx, componenttest.NewNopHost()); err != nil {
		t.Fatal(err)
	}
	defer exp.Shutdown(ctx)
	defer close(releases)
	q := exp.(*tracesExporter).Traces.(traceQueue).retryQueue
	send := func(id string) {
		td, _ := retryFixture(id)
		if err := exp.ConsumeTraces(ctx, td); err != nil {
			t.Fatal(err)
		}
	}
	for _, id := range []string{"A", "B", "C", "D", "E", "F", "G"} {
		send(id)
	}
	for range 6 {
		awaitRequest(t, events, time.Second)
	}
	select {
	case <-events:
		t.Fatal("exceeded 4 outstanding requests")
	case <-time.After(30 * time.Millisecond):
	}
	releases <- struct{}{}
	if got := awaitRequest(t, events, time.Second); got != "G0" {
		t.Fatal(got)
	}
	for range 4 {
		releases <- struct{}{}
	}
	send("X")
	if got := awaitRequest(t, events, time.Second); got != "X0" {
		t.Fatal(got)
	}
	waitForBackoff(t, q, 1)
	since := time.Now()
	send("Y")
	if got := awaitRequest(t, events, 400*time.Millisecond); got != "Y0" {
		t.Fatal(got)
	}
	releases <- struct{}{}
	if got := awaitRequest(t, events, 2*time.Second); got != "X0" || time.Since(since) < 950*time.Millisecond {
		t.Fatal("retry early or missing", got)
	}
	releases <- struct{}{}
	if err := exp.Shutdown(ctx); err != nil {
		t.Fatal(err)
	}
	mu.Lock()
	defer mu.Unlock()
	if len(tries) != 9 {
		t.Fatalf("lost traces %v", tries)
	}
	for id, n := range tries {
		if n != 1 && !(id == "X0" && n == 2) {
			t.Fatalf("replayed %s", id)
		}
	}
}

func TestSendWindowAgeAndBulkIsolation(t *testing.T) {
	f, set, cfg := isolatedConfig(t)
	t.Setenv(w1Flag, "true")
	t.Setenv(sendWindowFlag, "true")
	events := make(chan string, 8)
	release := make(chan struct{})
	ctx, cancel := context.WithTimeout(context.Background(), 4*time.Second)
	defer cancel()
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		name, err := retryRequest(r)
		if err != nil {
			t.Error(err)
			return
		}
		events <- name
		if name == "A0,A1" {
			if r.Header.Get("X-Signoz-W1-Feedback") != "" {
				t.Error("bulk requested expansion")
			}
			select {
			case <-release:
			case <-ctx.Done():
			}
		}
		w.WriteHeader(200)
	}))
	defer server.Close()
	cfg.Endpoint = server.URL
	exp, e := f.CreateTracesExporter(ctx, set, cfg)
	if e != nil {
		t.Fatal(e)
	}
	if err := exp.Start(ctx, componenttest.NewNopHost()); err != nil {
		t.Fatal(err)
	}
	defer exp.Shutdown(ctx)
	defer close(release)
	q := exp.(*tracesExporter).Traces.(traceQueue).retryQueue
	send := func(ids string) error { td, _ := retryFixture(ids); return exp.ConsumeTraces(ctx, td) }
	if e := send("AA"); e != nil {
		t.Fatal(e)
	}
	if got := awaitRequest(t, events, time.Second); got != "A0,A1" {
		t.Fatal(got)
	}
	if e := send("BB"); e != nil {
		t.Fatal(e)
	}
	q.mu.Lock()
	if len(q.window.bulk) != 1 {
		q.mu.Unlock()
		t.Fatal("second bulk bypassed the bulk limit")
	}
	q.window.bulk[0].admitted = time.Now().Add(-2 * maxQueueAge)
	q.mu.Unlock()
	if e := send("CC"); !errors.Is(e, errQueueFull) {
		t.Fatalf("stale queue admitted bulk %v", e)
	}
	if e := send("D"); e != nil {
		t.Fatal(e)
	}
	if got := awaitRequest(t, events, time.Second); got != "D0" {
		t.Fatal(got)
	}
	release <- struct{}{}
	if got := awaitRequest(t, events, time.Second); got != "B0,B1" {
		t.Fatal(got)
	}
	if err := exp.Shutdown(ctx); err != nil {
		t.Fatal(err)
	}
	if q.bytes != 0 || q.count != 0 {
		t.Fatal("leaked admission")
	}
}

// A slow fresh bulk must not hide an eligible ordinary retry, even if
// another bulk retry became due first. Both heaps share one retry permit.
func TestSendWindowBlockedBulkRetry(t *testing.T) {
	f, set, cfg := isolatedConfig(t)
	t.Setenv(w1Flag, "true")
	t.Setenv(sendWindowFlag, "true")
	exp, e := f.CreateTracesExporter(context.Background(), set, cfg)
	if e != nil {
		t.Fatal(e)
	}
	q := exp.(*tracesExporter).Traces.(traceQueue).retryQueue
	defer q.cancel()
	q.busy = 1
	q.window.bulkBusy = true
	due := time.Now().Add(-time.Second)
	big := &envelope{bulk: true, due: due}
	single := &envelope{due: due.Add(time.Millisecond)}
	q.window.bulkRetries = retryHeap{big}
	q.delayed = retryHeap{single}
	ctx, stop := context.WithTimeout(q.active, time.Second)
	defer stop()
	unblock := context.AfterFunc(ctx, func() { q.mu.Lock(); q.cancel(); q.ready.Broadcast(); q.mu.Unlock() })
	defer unblock()
	if got := q.take(); got != single || q.retrying != 1 || q.busy != 2 {
		t.Fatal("missed eligible ordinary retry")
	}
	q.mu.Lock()
	q.window.bulkBusy = false
	q.retrying = 0
	q.busy = 0
	q.mu.Unlock()
	if got := q.take(); got != big || q.retrying != 1 || !q.window.bulkBusy {
		t.Fatal("lost queued bulk retry")
	}
}

func TestSendWindowProgress(t *testing.T) {
	now := time.Now()
	w := sendWindow{limit: 4, ceiling: 4, last: now.Add(-84 * time.Millisecond)}
	if w.available(now) != 2 {
		t.Fatal("speculated through a stalled response")
	}
	w.update(now, feedback{200, 280 * time.Millisecond, 180 * time.Millisecond}, true)
	if w.limit != 2 {
		t.Fatal("service slower than admission budget expanded window")
	}
	pending := []*envelope{{admitted: now.Add(-1300 * time.Millisecond)}}
	if !w.stale(now, false, pending) {
		t.Fatal("stalled queue accepted new traffic")
	}
	w.latestAck = now.Add(-30 * time.Millisecond)
	if !w.stale(now, false, pending) {
		t.Fatal("one isolated success hid the stall")
	}
	w.previousAck = now.Add(-220 * time.Millisecond)
	if w.stale(now, false, pending) {
		t.Fatal("recovery mistaken for an outage")
	}
	pending[0].admitted = now.Add(-maxQueueAge)
	if !w.stale(now, false, pending) {
		t.Fatal("progress bypassed hard gate")
	}
}
