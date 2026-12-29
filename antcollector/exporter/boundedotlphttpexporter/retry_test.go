package boundedotlphttpexporter

import (
	"bytes"
	"compress/gzip"
	"context"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"reflect"
	"strings"
	"sync"
	"testing"
	"time"

	"go.opentelemetry.io/collector/component"
	"go.opentelemetry.io/collector/component/componenttest"
	"go.opentelemetry.io/collector/consumer/consumererror"
	"go.opentelemetry.io/collector/exporter"
	"go.opentelemetry.io/collector/exporter/otlphttpexporter"
	"go.opentelemetry.io/collector/pdata/pcommon"
	"go.opentelemetry.io/collector/pdata/plog"
	"go.opentelemetry.io/collector/pdata/plog/plogotlp"
	"go.opentelemetry.io/collector/pdata/ptrace"
	"go.opentelemetry.io/collector/pdata/ptrace/ptraceotlp"
	metricnoop "go.opentelemetry.io/otel/metric/noop"
	"go.opentelemetry.io/otel/trace"
	"go.uber.org/zap"

	"aivision/collector/pkg/ingestidentity"
)

const retryFlag = "SIGNOZ_AIVISION_TRACE_RETRY_ENABLED"

func TestTraceRetryFlag(t *testing.T) {
	for _, tc := range []struct {
		value            string
		enabled, invalid bool
	}{
		{"", false, false}, {"false", false, false}, {"true", true, false}, {"1", false, true}, {"typo", false, true},
	} {
		t.Setenv(retryFlag, tc.value)
		enabled, err := TraceRetryIsolationEnabled()
		if enabled != tc.enabled || (err != nil) != tc.invalid {
			t.Fatalf("flag %q: enabled=%t, err=%v", tc.value, enabled, err)
		}
	}
}

func retryIdentity(attrs pcommon.Map) {
	attrs.PutStr(ingestidentity.TrustedOrgIDKey, "org")
	attrs.PutStr(ingestidentity.TrustedSpaceIDKey, "space")
	attrs.PutStr(ingestidentity.TrustedAgentIDKey, "agent-a")
}

// Non-adjacent versions share the same Span ID. They must remain in the
// original order within one W1 request even when surrounded by another Trace.
func retryFixture(ids string) (ptrace.Traces, plog.Logs) {
	td, ld := ptrace.NewTraces(), plog.NewLogs()
	rs, rl := td.ResourceSpans().AppendEmpty(), ld.ResourceLogs().AppendEmpty()
	retryIdentity(rs.Resource().Attributes())
	retryIdentity(rl.Resource().Attributes())
	spans, logs := rs.ScopeSpans().AppendEmpty().Spans(), rl.ScopeLogs().AppendEmpty().LogRecords()
	for i, id := range []byte(ids) {
		name := fmt.Sprintf("%c%d", id, i)
		sp := spans.AppendEmpty()
		sp.SetTraceID(pcommon.TraceID{id})
		sp.SetSpanID(pcommon.SpanID{1})
		sp.SetName(name)
		rec := logs.AppendEmpty()
		rec.SetTraceID(pcommon.TraceID{id})
		rec.Body().SetStr(name)
		rec.Attributes().PutStr("log.record.uid", string(id))
	}
	return td, ld
}

// Decode what actually reached the HTTP server, after the real asynchronous
// queue, retry sender and compression. Each record also carries its ordinal.
func retryRequest(r *http.Request) (string, error) {
	var reader io.Reader = r.Body
	if r.Header.Get("Content-Encoding") == "gzip" {
		gz, err := gzip.NewReader(reader)
		if err != nil {
			return "", err
		}
		defer gz.Close()
		reader = gz
	}
	raw, err := io.ReadAll(reader)
	if err != nil {
		return "", err
	}
	var names []string
	switch r.URL.Path {
	case "/v1/traces":
		req := ptraceotlp.NewExportRequest()
		if err := req.UnmarshalProto(raw); err != nil {
			return "", err
		}
		rs := req.Traces().ResourceSpans()
		for i := 0; i < rs.Len(); i++ {
			scopes := rs.At(i).ScopeSpans()
			for j := 0; j < scopes.Len(); j++ {
				spans := scopes.At(j).Spans()
				for k := 0; k < spans.Len(); k++ {
					s := spans.At(k)
					if !strings.HasPrefix(s.Name(), string(s.TraceID()[0])) {
						return "", errors.New("changed span identity")
					}
					names = append(names, s.Name())
				}
			}
		}
	case "/v1/logs":
		req := plogotlp.NewExportRequest()
		if err := req.UnmarshalProto(raw); err != nil {
			return "", err
		}
		rs := req.Logs().ResourceLogs()
		for i := 0; i < rs.Len(); i++ {
			scopes := rs.At(i).ScopeLogs()
			for j := 0; j < scopes.Len(); j++ {
				records := scopes.At(j).LogRecords()
				for k := 0; k < records.Len(); k++ {
					rec := records.At(k)
					if !strings.HasPrefix(rec.Body().Str(), string(rec.TraceID()[0])) {
						return "", errors.New("changed log identity")
					}
					names = append(names, rec.Body().Str())
				}
			}
		}
	default:
		return "", errors.New("unexpected route")
	}
	return strings.Join(names, ","), nil
}

func TestRetryQueuesOnlyBusyTrace(t *testing.T) {
	for _, tc := range []struct {
		name, signal, exporterName, enabled, w1, compression string
		split                                                bool
	}{
		{"default", "traces", "signoz", "", "false", "", false},
		{"disabled_logs", "logs", "signoz", "false", "false", "", false},
		{"another_exporter", "traces", "remote", "true", "false", "", false},
		{"legacy", "traces", "signoz", "true", "false", "", true},
		{"w1", "traces", "signoz", "true", "true", "", true},
		{"logs", "logs", "signoz", "true", "false", "", true},
		{"gzip_logs", "logs", "signoz", "true", "true", "gzip", true},
		{"gzip_legacy", "traces", "signoz", "true", "false", "gzip", true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			t.Setenv(retryFlag, tc.enabled)
			t.Setenv(w1Flag, tc.w1)
			var mu sync.Mutex
			attempts := map[string]int{}
			want := map[string]int{"A0,B1,A2": 2}
			if tc.split {
				want = map[string]int{"A0,A2": 2, "B1": 1}
			}
			done := make(chan struct{})
			var once sync.Once
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				names, err := retryRequest(r)
				if err != nil || r.URL.Path != "/v1/"+tc.signal || r.Header.Get("Content-Encoding") != tc.compression {
					t.Errorf("unexpected OTLP envelope: %v path=%s encoding=%s", err, r.URL.Path, r.Header.Get("Content-Encoding"))
					http.Error(w, "bad request", 400)
					once.Do(func() { close(done) })
					return
				}
				mu.Lock()
				defer mu.Unlock()
				attempts[names]++
				if attempts[names] > want[names] {
					t.Errorf("unexpected/repeated delivery %q, attempts=%v", names, attempts)
					once.Do(func() { close(done) })
				}
				if strings.Contains(names, "A0") && attempts[names] == 1 {
					http.Error(w, "source_busy", http.StatusServiceUnavailable)
					return
				}
				w.Header().Set("Content-Type", "application/x-protobuf")
				if reflect.DeepEqual(attempts, want) {
					once.Do(func() { close(done) })
				}
			}))
			defer server.Close()
			factory := NewFactory()
			cfg := factory.CreateDefaultConfig().(*otlphttpexporter.Config)
			cfg.Endpoint = server.URL
			cfg.Compression = "none"
			if tc.compression == "gzip" {
				cfg.Compression = "gzip"
			}
			cfg.QueueConfig.Enabled = true
			cfg.QueueConfig.NumConsumers = 2
			cfg.RetryConfig.Enabled = true
			cfg.RetryConfig.InitialInterval = 25 * time.Millisecond
			cfg.RetryConfig.MaxInterval = 50 * time.Millisecond
			ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
			defer cancel()
			set := exporter.CreateSettings{
				ID:                component.NewIDWithName(factory.Type(), tc.exporterName),
				TelemetrySettings: component.TelemetrySettings{Logger: zap.NewNop(), TracerProvider: trace.NewNoopTracerProvider(), MeterProvider: metricnoop.NewMeterProvider()},
			}
			td, ld := retryFixture("ABA")
			var out component.Component
			var send func() error
			if tc.signal == "traces" {
				e, err := factory.CreateTracesExporter(ctx, set, cfg)
				if err != nil {
					t.Fatal(err)
				}
				out = e
				send = func() error { return e.ConsumeTraces(ctx, td) }
			} else {
				e, err := factory.CreateLogsExporter(ctx, set, cfg)
				if err != nil {
					t.Fatal(err)
				}
				out = e
				send = func() error { return e.ConsumeLogs(ctx, ld) }
			}
			if err := out.Start(ctx, componenttest.NewNopHost()); err != nil {
				t.Fatal(err)
			}
			if err := send(); err != nil {
				t.Error(err)
			} else {
				select {
				case <-done:
				case <-ctx.Done():
					t.Error("timed out waiting for native export retry")
				}
			}
			if err := out.Shutdown(ctx); err != nil {
				t.Error(err)
			}
			mu.Lock()
			defer mu.Unlock()
			if !reflect.DeepEqual(attempts, want) {
				t.Fatalf("got %v, want %v", attempts, want)
			}
			t.Logf("HTTP deliveries after A returned 503: %v", attempts)
		})
	}
}

func TestTraceRetryPreservesScopeAndUnknownIdentities(t *testing.T) {
	td, ld := retryFixture("ABA")
	rs, rl := td.ResourceSpans().At(0), ld.ResourceLogs().At(0)
	rs.SetSchemaUrl("resource")
	rl.SetSchemaUrl("resource")
	ss, sl := rs.ScopeSpans().At(0), rl.ScopeLogs().At(0)
	ss.SetSchemaUrl("scope")
	sl.SetSchemaUrl("scope")
	ss.Spans().At(1).SetTraceID(pcommon.TraceID{})
	sl.LogRecords().At(1).SetTraceID(pcommon.TraceID{})
	ss.Spans().At(1).Attributes().PutStr("trace_id", "client override")
	sl.LogRecords().At(1).Attributes().PutStr("trace_id", "client override")
	extra := rs.ScopeSpans().AppendEmpty().Spans().AppendEmpty()
	extra.SetTraceID(pcommon.TraceID{'A'})
	extra.SetSpanID(pcommon.SpanID{2})
	extra.SetName("A3")
	rs.CopyTo(td.ResourceSpans().AppendEmpty())
	rl.CopyTo(ld.ResourceLogs().AppendEmpty())
	td.MarkReadOnly()
	ld.MarkReadOnly()
	before, _ := (&ptrace.ProtoMarshaler{}).MarshalTraces(td)
	beforeLogs, _ := (&plog.ProtoMarshaler{}).MarshalLogs(ld)
	budget := retryHeaderBudget
	spans, logs := traceRetryGroups(td, &budget, nil), logRetryGroups(ld, &budget, nil)
	if len(spans) != 2 || len(logs) != 2 {
		t.Fatalf("mixed unknown group: %d %d", len(spans), len(logs))
	}
	a := traceRetryPart(td, spans[0])
	l := logRetryPart(ld, logs[0])
	if a.SpanCount() != 6 || l.LogRecordCount() != 4 || a.ResourceSpans().Len() != 2 || l.ResourceLogs().Len() != 2 {
		t.Fatal("unexpected retry group structure")
	}
	if a.ResourceSpans().At(0).SchemaUrl() != "resource" || l.ResourceLogs().At(0).SchemaUrl() != "resource" ||
		a.ResourceSpans().At(1).ScopeSpans().At(0).SchemaUrl() != "scope" || l.ResourceLogs().At(1).ScopeLogs().At(0).SchemaUrl() != "scope" {
		t.Fatal("schema lost")
	}
	if traceRetryPart(td, spans[1]).SpanCount() != 2 || logRetryPart(ld, logs[1]).LogRecordCount() != 2 {
		t.Fatal("unknown Trace IDs must stay separate")
	}
	after, _ := (&ptrace.ProtoMarshaler{}).MarshalTraces(td)
	afterLogs, _ := (&plog.ProtoMarshaler{}).MarshalLogs(ld)
	if !bytes.Equal(before, after) || !bytes.Equal(beforeLogs, afterLogs) {
		t.Fatal("shared input mutated")
	}
}

func TestRetryFallbacks(t *testing.T) {
	budget := retryHeaderBudget
	td, ld := retryFixture("AB")
	// Reindexing the second Span to zero would change its synthetic ID.
	td.ResourceSpans().At(0).ScopeSpans().At(0).Spans().At(1).SetSpanID(pcommon.SpanID{})
	if traceRetryGroups(td, &budget, nil) != nil {
		t.Fatal("reindexed a missing Span ID")
	}
	records := ld.ResourceLogs().At(0).ScopeLogs().At(0).LogRecords()
	prefix := strings.Repeat("西", 255)
	records.At(0).Attributes().PutStr("log.record.uid", prefix+"1")
	records.At(1).Attributes().Remove("log.record.uid")
	records.At(1).Attributes().PutStr("event.id", prefix+"2")
	if logRetryGroups(ld, &budget, nil) != nil {
		t.Fatal("separated conflicting storage identities")
	}
	td, ld = retryFixture("AB")
	td.ResourceSpans().At(0).Resource().Attributes().Remove(ingestidentity.TrustedAgentIDKey)
	ld.ResourceLogs().At(0).Resource().Attributes().Remove(ingestidentity.TrustedSpaceIDKey)
	if traceRetryGroups(td, &budget, nil) != nil || logRetryGroups(ld, &budget, nil) != nil {
		t.Fatal("split records without an authenticated scope")
	}
	td, ld = retryFixture("ABC")
	td.ResourceSpans().At(0).Resource().Attributes().PutStr("shared", strings.Repeat("r", 4096))
	ld.ResourceLogs().At(0).ScopeLogs().At(0).Scope().Attributes().PutStr("shared", strings.Repeat("s", 4096))
	budget = 8192
	if traceRetryGroups(td, &budget, nil) != nil {
		t.Fatal("exceeded budget for repeated resource headers")
	}
	if budget != 8192 {
		t.Fatal("abandoned Trace split consumed another scope's budget")
	}
	if logRetryGroups(ld, &budget, nil) != nil {
		t.Fatal("exceeded budget for repeated scope headers")
	}
	if budget != 8192 {
		t.Fatal("abandoned log split consumed another scope's budget")
	}
}

func TestRetryAdmissionFailureRetainsOnlyFailedTrace(t *testing.T) {
	td, _ := retryFixture("ABA")
	next := &recordingExporter{fail: "A0"}
	e := tracesExporter{Traces: next, encoding: otlphttpexporter.EncodingProto, maxBytes: maxTraceRequestBytes, retryByTrace: true}
	err := e.ConsumeTraces(context.Background(), td)
	var retry consumererror.Traces
	if !errors.As(err, &retry) || consumererror.IsPermanent(err) || retry.Data().SpanCount() != 2 || !reflect.DeepEqual(next.names, []string{"B1"}) {
		t.Fatalf("failed subset %v, deliveries %v", err, next.names)
	}
	next.fail = ""
	if err = e.ConsumeTraces(context.Background(), retry.Data()); err != nil || !reflect.DeepEqual(next.names, []string{"B1", "A0", "A2"}) {
		t.Fatalf("retry %v, deliveries %v", err, next.names)
	}
}
