package boundedotlphttpexporter

import (
	"context"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"go.opentelemetry.io/collector/component"
	"go.opentelemetry.io/collector/component/componenttest"
	"go.opentelemetry.io/collector/consumer/consumererror"
	"go.opentelemetry.io/collector/exporter"
	"go.opentelemetry.io/collector/exporter/otlphttpexporter"
	"go.opentelemetry.io/collector/pdata/ptrace"
	metricnoop "go.opentelemetry.io/otel/metric/noop"
	"go.opentelemetry.io/otel/trace"
	"go.uber.org/zap"
)

const isolationFlag = "SIGNOZ_AIVISION_TRACE_RETRY_ISOLATION_ENABLED"

func isolatedConfig(t *testing.T) (exporter.Factory, exporter.CreateSettings, *otlphttpexporter.Config) {
	t.Helper()
	t.Setenv(retryFlag, "true")
	t.Setenv(isolationFlag, "true")
	t.Setenv(w1Flag, "false")
	f := NewFactory()
	set := exporter.CreateSettings{
		ID: component.NewIDWithName(f.Type(), "signoz"),
		TelemetrySettings: component.TelemetrySettings{
			Logger: zap.NewNop(), TracerProvider: trace.NewNoopTracerProvider(), MeterProvider: metricnoop.NewMeterProvider(),
		},
	}
	cfg := f.CreateDefaultConfig().(*otlphttpexporter.Config)
	cfg.Endpoint = "http://127.0.0.1"
	cfg.Compression = "none"
	cfg.QueueConfig.NumConsumers = 4
	cfg.RetryConfig.InitialInterval = 20 * time.Millisecond
	cfg.RetryConfig.MaxInterval = 50 * time.Millisecond
	cfg.RetryConfig.MaxElapsedTime = 5 * time.Second
	cfg.RetryConfig.RandomizationFactor = 0
	return f, set, cfg
}

func TestRetryIsolationConfig(t *testing.T) {
	f, set, cfg := isolatedConfig(t)
	ctx := context.Background()
	for _, change := range []func(*otlphttpexporter.Config){
		func(c *otlphttpexporter.Config) { c.QueueConfig.Enabled = false },
		func(c *otlphttpexporter.Config) { c.QueueConfig.NumConsumers = 1 },
		func(c *otlphttpexporter.Config) { c.QueueConfig.QueueSize = 0 },
		func(c *otlphttpexporter.Config) { c.QueueConfig.StorageID = &set.ID },
		func(c *otlphttpexporter.Config) { c.RetryConfig.Enabled = false },
		func(c *otlphttpexporter.Config) { c.RetryConfig.MaxElapsedTime = 0 },
		func(c *otlphttpexporter.Config) { c.RetryConfig.InitialInterval = 0 },
		func(c *otlphttpexporter.Config) { c.Timeout = 0 },
	} {
		copy := *cfg
		change(&copy)
		if _, err := f.CreateTracesExporter(ctx, set, &copy); err == nil {
			t.Fatal("invalid isolation profile accepted")
		}
		if _, err := f.CreateLogsExporter(ctx, set, &copy); err == nil {
			t.Fatal("invalid isolation profile accepted for logs")
		}
	}
	cfg.QueueConfig.Enabled = false
	if _, err := f.CreateMetricsExporter(ctx, set, cfg); err != nil {
		t.Fatal(err)
	}
	other := set
	other.ID = component.NewIDWithName(f.Type(), "remote")
	if _, err := f.CreateLogsExporter(ctx, other, cfg); err != nil {
		t.Fatal(err)
	}
	t.Setenv(isolationFlag, "")
	if _, err := f.CreateTracesExporter(ctx, set, cfg); err != nil {
		t.Fatal(err)
	}
}

func awaitRequest(t *testing.T, events <-chan string, wait time.Duration) string {
	t.Helper()
	select {
	case name := <-events:
		return name
	case <-time.After(wait):
		t.Fatalf("no OTLP request within %v", wait)
	}
	return ""
}

// A server receiving the request does not imply the client has read the
// response. Observe the scheduler before probing a free first-attempt permit.
func waitForBackoff(t *testing.T, q *retryQueue, count int) {
	t.Helper()
	until := time.Now().Add(750 * time.Millisecond)
	for {
		q.mu.Lock()
		delayed := len(q.delayed)
		q.mu.Unlock()
		if delayed == count {
			return
		}
		if time.Now().After(until) {
			t.Fatalf("expected %d envelopes backing off, got %d", count, delayed)
		}
		time.Sleep(time.Millisecond)
	}
}

// Eight failures are more than twice the available retry parallelism. First
// assert progress during backoff, then hold all eligible retry HTTP calls
// open and assert that a fresh request still reaches the real transport.
func TestRetryIsolationUnderPressure(t *testing.T) {
	for _, mode := range []string{"legacy", "w1", "logs"} {
		t.Run(mode, func(t *testing.T) {
			f, set, cfg := isolatedConfig(t)
			wantWorkers := 4
			if mode != "legacy" {
				// Eight async plus one synchronous. The W1 cap must not affect logs.
				cfg.QueueConfig.QueueSize = 9
				t.Setenv(w1Flag, "true")
			}
			if mode == "w1" {
				wantWorkers = 2
			}
			wantRetries := wantWorkers - 1
			if mode == "logs" {
				cfg.Compression = "gzip"
			}
			fresh, first, retries := make(chan string, 32), make(chan string, 32), make(chan string, 32)
			unblock := make(chan struct{})
			var once sync.Once
			release := func() { once.Do(func() { close(unblock) }) }
			var mu sync.Mutex
			counts := map[string]int{}
			started := map[string]time.Time{}
			var active atomic.Int32
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				inflight := int(active.Add(1))
				defer active.Add(-1)
				if inflight > wantWorkers {
					t.Errorf("%d concurrent HTTP requests, budget %d", inflight, wantWorkers)
				}
				name, err := retryRequest(r)
				if err != nil || name == "" || strings.Contains(name, ",") {
					t.Errorf("unexpected request %q: %v", name, err)
					w.WriteHeader(400)
					return
				}
				w.Header().Set("Content-Type", "application/x-protobuf")
				mu.Lock()
				counts[name]++
				n := counts[name]
				at := started[name]
				if n == 1 {
					started[name] = time.Now()
				}
				mu.Unlock()
				if name[0] >= 'X' {
					if name == "Z0" && inflight != wantWorkers {
						t.Errorf("first attempt alongside held retries: got %d in flight, want %d", inflight, wantWorkers)
					}
					fresh <- name
					return
				}
				if n == 1 {
					w.Header().Set("Retry-After", "1")
					status := http.StatusServiceUnavailable
					if name[0]%2 == 0 {
						status = http.StatusTooManyRequests
					}
					w.WriteHeader(status)
					first <- name
					return
				}
				if n != 2 || time.Since(at) < time.Second {
					t.Errorf("incorrect retry %s attempt %d elapsed=%v", name, n, time.Since(at))
				}
				retries <- name
				select {
				case <-unblock:
				case <-r.Context().Done():
				}
			}))
			defer server.Close()
			cfg.Endpoint = server.URL
			ctx, cancel := context.WithTimeout(context.Background(), 7*time.Second)
			defer cancel()
			var out component.Component
			var queue *retryQueue
			var send func(context.Context, string) error
			if mode == "logs" {
				e, err := f.CreateLogsExporter(ctx, set, cfg)
				if err != nil {
					t.Fatal(err)
				}
				out = e
				queue = e.(*logsExporter).Logs.(logQueue).retryQueue
				send = func(ctx context.Context, ids string) error { _, ld := retryFixture(ids); return e.ConsumeLogs(ctx, ld) }
			} else {
				e, err := f.CreateTracesExporter(ctx, set, cfg)
				if err != nil {
					t.Fatal(err)
				}
				out = e
				queue = e.(*tracesExporter).Traces.(traceQueue).retryQueue
				send = func(ctx context.Context, ids string) error {
					td, _ := retryFixture(ids)
					return e.ConsumeTraces(ctx, td)
				}
			}
			if queue.consumers != wantWorkers {
				t.Fatalf("got %d workers, want %d", queue.consumers, wantWorkers)
			}
			if !cfg.QueueConfig.Enabled || cfg.QueueConfig.NumConsumers != 4 || !cfg.RetryConfig.Enabled || cfg.CustomRoundTripper != nil {
				t.Fatal("mutated caller configuration")
			}
			if err := out.Start(ctx, componenttest.NewNopHost()); err != nil {
				t.Fatal(err)
			}
			defer out.Shutdown(ctx)
			defer release()
			input, done := context.WithCancel(ctx)
			err := send(input, "ABCDEFGH")
			done()
			if err != nil {
				t.Fatal(err)
			}
			for range 8 {
				awaitRequest(t, first, 750*time.Millisecond)
			}
			waitForBackoff(t, queue, 8)
			if err := send(ctx, "X"); err != nil {
				t.Fatal(err)
			}
			if awaitRequest(t, fresh, 500*time.Millisecond) != "X0" {
				t.Fatal("normal request stalled in backoff")
			}
			for range wantRetries {
				awaitRequest(t, retries, 2*time.Second)
			}
			if err := send(ctx, "Z"); err != nil {
				t.Fatal(err)
			}
			if awaitRequest(t, fresh, 500*time.Millisecond) != "Z0" {
				t.Fatal("normal request stalled behind active retries")
			}
			if len(retries) > 0 {
				t.Fatalf("more than %d concurrent retries", wantRetries)
			}
			release()
			if err := out.Shutdown(ctx); err != nil {
				t.Fatal(err)
			}
			mu.Lock()
			defer mu.Unlock()
			if len(counts) != 10 || counts["X0"] != 1 || counts["Z0"] != 1 || len(retries) != 8-wantRetries {
				t.Fatalf("delivery counts: %v", counts)
			}
			t.Logf("%s: eight 429/503 envelopes recovered once each, healthy sends during backoff and with %d held retries, peak %d HTTP requests", mode, wantRetries, wantWorkers)
		})
	}
}

func TestRetryIsolationDeadlineAndPermanent(t *testing.T) {
	f, set, cfg := isolatedConfig(t)
	cfg.Timeout = 150 * time.Millisecond
	cfg.RetryConfig.MaxElapsedTime = 750 * time.Millisecond
	var permanent, exhausted, timeout atomic.Int32
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		name, err := retryRequest(r)
		if err != nil {
			t.Error(err)
			return
		}
		switch name {
		case "A0":
			permanent.Add(1)
			w.WriteHeader(413)
		case "B1":
			exhausted.Add(1)
			w.Header().Set("Retry-After", "1")
			w.WriteHeader(429)
		case "C2":
			if timeout.Add(1) == 1 {
				<-r.Context().Done()
			}
		default:
			t.Errorf("unexpected %q", name)
		}
	}))
	defer server.Close()
	cfg.Endpoint = server.URL
	ctx := context.Background()
	e, err := f.CreateTracesExporter(ctx, set, cfg)
	if err != nil {
		t.Fatal(err)
	}
	if err = e.Start(ctx, componenttest.NewNopHost()); err != nil {
		t.Fatal(err)
	}
	td, _ := retryFixture("ABC")
	if err = e.ConsumeTraces(ctx, td); err != nil {
		t.Fatal(err)
	}
	if err = e.Shutdown(ctx); err != nil {
		t.Fatal(err)
	}
	if permanent.Load() != 1 || exhausted.Load() != 1 || timeout.Load() != 2 {
		t.Fatalf("permanent=%d, expired=%d, timeout=%d", permanent.Load(), exhausted.Load(), timeout.Load())
	}
}

func TestRetryIsolationBudgetAndShutdown(t *testing.T) {
	for _, limit := range []string{"count", "bytes"} {
		t.Run(limit, func(t *testing.T) {
			f, set, cfg := isolatedConfig(t)
			if limit == "count" {
				cfg.QueueConfig.QueueSize = 2
			}
			events := make(chan string, 8)
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				name, err := retryRequest(r)
				if err != nil {
					t.Error(err)
					return
				}
				events <- name
				switch name {
				case "A0", "R0":
					w.Header().Set("Retry-After", "3")
					w.WriteHeader(429)
				case "X0":
					w.WriteHeader(200)
				case "P0":
					w.Header().Set("Content-Type", "application/json")
					io.WriteString(w, `{"partialSuccess":{"rejectedSpans":"1","errorMessage":"fixture"}}`)
				case "B0":
					<-r.Context().Done()
				default:
					t.Errorf("unexpected attempt: %s", name)
				}
			}))
			defer server.Close()
			cfg.Endpoint = server.URL
			ctx := context.Background()
			e, err := f.CreateTracesExporter(ctx, set, cfg)
			if err != nil {
				t.Fatal(err)
			}
			q := e.(*tracesExporter).Traces.(traceQueue).retryQueue
			td, _ := retryFixture("A")
			if limit == "bytes" {
				q.maxBytes = 2 * (&ptrace.ProtoMarshaler{}).TracesSize(td)
			}
			if err = e.Start(ctx, componenttest.NewNopHost()); err != nil {
				t.Fatal(err)
			}
			defer func() {
				stop, cancel := context.WithTimeout(ctx, 100*time.Millisecond)
				defer cancel()
				_ = e.Shutdown(stop)
			}()
			send := func(c context.Context, id string) error { td, _ := retryFixture(id); return e.ConsumeTraces(c, td) }
			if err = send(ctx, "A"); err != nil {
				t.Fatal(err)
			}
			if awaitRequest(t, events, time.Second) != "A0" {
				t.Fatal("first attempt missing")
			}
			waitForBackoff(t, q, 1)
			for _, id := range []string{"X", "R", "P"} {
				err = send(ctx, id)
				if id == "R" {
					if !errors.Is(err, errFirstAttempt) || consumererror.IsPermanent(err) {
						t.Fatalf("429 was hidden or marked permanent: %v", err)
					}
				} else if err != nil {
					t.Fatal(err)
				}
				if awaitRequest(t, events, time.Second) != id+"0" {
					t.Fatal("unexpected retry")
				}
				q.mu.Lock()
				held, pending, active := q.count, len(q.delayed), q.busy
				q.mu.Unlock()
				if held != 1 || pending != 1 || active != 0 {
					t.Fatalf("sync send leaked work: held=%d pending=%d active=%d", held, pending, active)
				}
			}
			finished := make(chan error, 1)
			go func() { finished <- send(ctx, "B") }()
			if awaitRequest(t, events, time.Second) != "B0" {
				t.Fatal("reserved first attempt did not start")
			}
			err = send(ctx, "CD")
			var subset consumererror.Traces
			if !errors.Is(err, errQueueFull) || consumererror.IsPermanent(err) || !errors.As(err, &subset) || subset.Data().SpanCount() != 2 || strings.Count(err.Error(), errQueueFull.Error()) != 1 {
				t.Fatalf("unexpected admission beyond hard limit: %v", err)
			}
			drain, cancel := context.WithTimeout(ctx, 100*time.Millisecond)
			defer cancel()
			if err = e.Shutdown(drain); !errors.Is(err, context.DeadlineExceeded) {
				t.Fatalf("missing shutdown loss: %v", err)
			}
			if err = <-finished; !errors.Is(err, errFirstAttempt) {
				t.Fatalf("shutdown did not cancel reserved send: %v", err)
			}
			if len(events) != 0 || q.count != 0 || q.bytes != 0 || q.direct != 0 || q.busy != 0 || q.directBytes != 0 || len(q.delayed) != 0 {
				t.Fatalf("premature retries or retained queue state: %d %d", q.count, q.bytes)
			}
			if err = e.ConsumeTraces(ctx, td); !errors.Is(err, errQueueClosed) {
				t.Fatalf("admitted after shutdown: %v", err)
			}
		})
	}
}

func TestRetryAfterParsing(t *testing.T) {
	now := time.Now().UTC().Truncate(time.Second)
	for raw, want := range map[string]time.Time{"7": now.Add(7 * time.Second), now.Add(time.Minute).Format(http.TimeFormat): now.Add(time.Minute), "-1": {}, "invalid": {}} {
		if got := retryAfter(raw, now); !got.Equal(want) {
			t.Fatalf("Retry-After %q: got %v, want %v", raw, got, want)
		}
	}
	if !retryAfter(strings.Repeat("9", 40), now).After(now.Add(time.Hour)) {
		t.Fatal("overflowed Retry-After retried early")
	}
}
