package query

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

func TestTracePreparationRetriesFrozenWindowAcrossPages(t *testing.T) {
	calls := 0
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls++
		var body map[string]any
		if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
			t.Error(err)
		}
		if calls > 1 && (body["from"] != float64(1000) || body["to"] != float64(2000)) {
			t.Errorf("retry/page moved frozen window: %#v", body)
		}
		if _, present := body["query_id"]; present {
			t.Error("diagnostic query_id leaked into query parameters")
		}
		if calls == 1 {
			w.WriteHeader(503)
			fmt.Fprint(w, `{"code":3039,"message":"preparing","data":{"from":1000,"to":2000,"query_id":"`+strings.Repeat("a", 64)+`"}}`)
			return
		}
		fmt.Fprint(w, `{"code":0,"data":{"data":[{"trace_id":"abc"}],"meta":{"totalPages":2}}}`)
	}))
	defer server.Close()
	client := New(server.URL, "key", "space", "product")
	body := map[string]any{"page": 1, "limit": 1}
	policy := tracePreparationRetryPolicy{attempts: 3, delay: time.Millisecond, timeout: time.Second}
	if _, err := client.postTraceList(context.Background(), client.AgentURL("traces/list"), body, policy); err != nil {
		t.Fatal(err)
	}
	body["page"] = 2
	if _, err := client.postTraceList(context.Background(), client.AgentURL("traces/list"), body, policy); err != nil {
		t.Fatal(err)
	}
	if calls != 3 {
		t.Fatalf("calls=%d want3", calls)
	}
}
func TestTracePreparationStopsAtFiniteAttemptBudget(t *testing.T) {
	calls := 0
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls++
		w.WriteHeader(503)
		fmt.Fprint(w, `{"code":3039,"message":"preparing","data":{"from":1000,"to":2000}}`)
	}))
	defer server.Close()
	client := New(server.URL, "key", "space", "product")
	_, err := client.postTraceList(context.Background(), client.AgentURL("traces/list"), map[string]any{}, tracePreparationRetryPolicy{attempts: 3, delay: time.Millisecond, timeout: time.Second})
	if err == nil || !strings.Contains(err.Error(), "still being prepared") {
		t.Fatalf("error=%v", err)
	}
	if calls != 3 {
		t.Fatalf("calls=%d want3", calls)
	}
}
func TestTracePreparationDoesNotRetryTerminalOrOtherEndpoints(t *testing.T) {
	for _, tc := range []struct {
		code   int
		suffix string
	}{{3040, "traces/list"}, {3037, "traces/list"}, {3039, "sessions/list"}} {
		t.Run(fmt.Sprint(tc.code, tc.suffix), func(t *testing.T) {
			calls := 0
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				calls++
				w.WriteHeader(503)
				fmt.Fprintf(w, `{"code":%d,"message":"unavailable","data":{"from":1000,"to":2000}}`, tc.code)
			}))
			defer server.Close()
			client := New(server.URL, "key", "space", "product")
			_, err := client.Post(context.Background(), client.AgentURL(tc.suffix), map[string]any{})
			if err == nil || calls != 1 {
				t.Fatalf("err=%v calls=%d want one failed request", err, calls)
			}
		})
	}
}
func TestTracePreparationRejectsMalformedOrChangingReceipt(t *testing.T) {
	for _, data := range []string{`{}`, `{"from":2,"to":1}`, `{"from":1.5,"to":2}`, `{"from":1100,"to":2000}`} {
		t.Run(data, func(t *testing.T) {
			calls := 0
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				calls++
				w.WriteHeader(503)
				payload := data
				if calls == 1 && strings.Contains(data, "1100") {
					payload = `{"from":1000,"to":2000}`
				}
				fmt.Fprintf(w, `{"code":3039,"data":%s}`, payload)
			}))
			defer server.Close()
			client := New(server.URL, "key", "space", "product")
			_, err := client.postTraceList(context.Background(), client.AgentURL("traces/list"), map[string]any{}, tracePreparationRetryPolicy{attempts: 4, delay: time.Millisecond, timeout: time.Second})
			if err == nil || !strings.Contains(err.Error(), "frozen time") {
				t.Fatalf("error=%v", err)
			}
			if calls > 2 {
				t.Fatalf("retried invalid receipt %d times", calls)
			}
		})
	}
}
func TestTracePreparationCancellationStopsWait(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	calls := 0
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls++
		w.WriteHeader(503)
		fmt.Fprint(w, `{"code":3039,"data":{"from":1000,"to":2000}}`)
	}))
	defer server.Close()
	client := New(server.URL, "key", "space", "product")
	time.AfterFunc(20*time.Millisecond, cancel)
	start := time.Now()
	_, err := client.postTraceList(ctx, client.AgentURL("traces/list"), map[string]any{}, tracePreparationRetryPolicy{attempts: 20, delay: time.Second, timeout: time.Minute})
	if err == nil || time.Since(start) > 500*time.Millisecond || calls != 1 {
		t.Fatalf("err=%v elapsed=%v calls=%d", err, time.Since(start), calls)
	}
}

func TestTracePreparationOverallDeadlineBoundsSlowRetryBudget(t *testing.T) {
	calls := 0
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls++
		w.WriteHeader(503)
		fmt.Fprint(w, `{"code":3039,"data":{"from":1000,"to":2000}}`)
	}))
	defer server.Close()
	client := New(server.URL, "key", "space", "product")
	start := time.Now()
	_, err := client.postTraceList(context.Background(), client.AgentURL("traces/list"), map[string]any{}, tracePreparationRetryPolicy{attempts: 100, delay: time.Second, timeout: 50 * time.Millisecond})
	if err == nil || !strings.Contains(err.Error(), "still being prepared") || calls != 1 || time.Since(start) > time.Second {
		t.Fatalf("err=%v calls=%d elapsed=%v", err, calls, time.Since(start))
	}
}

func TestTracePreparationCancellationDuringSuccessfulBodyCannotReportSuccess(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(http.StatusOK)
		fmt.Fprint(w, `{"code":0,"data":`)
		w.(http.Flusher).Flush()
		<-r.Context().Done()
	}))
	defer server.Close()
	client := New(server.URL, "key", "space", "product")
	data, err := client.postTraceList(context.Background(), client.AgentURL("traces/list"), map[string]any{}, tracePreparationRetryPolicy{attempts: 3, delay: time.Millisecond, timeout: 50 * time.Millisecond})
	if err == nil || data != nil {
		t.Fatalf("incomplete successful body returned data=%s error=%v", data, err)
	}
}
func TestQueryMalformedSuccessCannotBecomeEmptyResult(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { fmt.Fprint(w, `{"code":0,"data":`) }))
	defer server.Close()
	client := New(server.URL, "key", "space", "product")
	data, err := client.Post(context.Background(), client.AgentURL("sessions/list"), map[string]any{})
	if err == nil || data != nil {
		t.Fatalf("malformed successful body returned data=%s error=%v", data, err)
	}
}
