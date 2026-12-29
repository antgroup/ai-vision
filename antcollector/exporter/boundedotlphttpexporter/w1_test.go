package boundedotlphttpexporter

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
	"time"

	"go.opentelemetry.io/collector/component"
	"go.opentelemetry.io/collector/component/componenttest"
	"go.opentelemetry.io/collector/config/configcompression"
	"go.opentelemetry.io/collector/consumer/consumererror"
	"go.opentelemetry.io/collector/exporter"
	"go.opentelemetry.io/collector/exporter/otlphttpexporter"
	"go.opentelemetry.io/collector/pdata/pcommon"
	"go.opentelemetry.io/collector/pdata/ptrace"
	"go.opentelemetry.io/collector/pdata/ptrace/ptraceotlp"
	metricnoop "go.opentelemetry.io/otel/metric/noop"
	"go.opentelemetry.io/otel/trace"
	"go.uber.org/zap"
	"go.uber.org/zap/zapcore"

	"aivision/collector/pkg/ingestidentity"
)

const w1Flag = "SIGNOZ_AIVISION_TRACE_W1_ENABLED"

func TestW1FactoryRejectsIncompatibleConfiguration(t *testing.T) {
	for _, value := range []string{"", "  ", "false"} {
		t.Setenv(w1Flag, value)
		if enabled, err := TraceWriteIsolationEnabled(); err != nil || enabled {
			t.Fatalf("unexpected opt-in for %q", value)
		}
	}
	factory := NewFactory()
	cfg := factory.CreateDefaultConfig().(*otlphttpexporter.Config)
	cfg.Endpoint = "http://127.0.0.1"
	for _, tc := range []struct {
		flag        string
		encoding    otlphttpexporter.EncodingType
		compression configcompression.Type
	}{
		{"typo", otlphttpexporter.EncodingProto, "none"},
		{"true", otlphttpexporter.EncodingProto, "gzip"},
		{"true", otlphttpexporter.EncodingJSON, "none"},
	} {
		t.Setenv(w1Flag, tc.flag)
		cfg.Encoding, cfg.Compression = tc.encoding, tc.compression
		if _, err := factory.CreateTracesExporter(context.Background(), exporter.CreateSettings{}, cfg); err == nil {
			t.Fatalf("invalid W1 config accepted: %+v", tc)
		}
	}
}

func w1Span(ss ptrace.ScopeSpans, id int) ptrace.Span {
	span := ss.Spans().AppendEmpty()
	span.SetTraceID(pcommon.TraceID{1})
	span.SetSpanID(pcommon.SpanID{byte(id), byte(id >> 8)})
	span.SetName(fmt.Sprint(id))
	return span
}

func TestW1NativeEnvelopeBudgets(t *testing.T) {
	for _, kind := range []string{"resources", "scopes", "spans", "attributes", "events", "links", "nodes", "depth"} {
		t.Run(kind, func(t *testing.T) {
			td := ptrace.NewTraces()
			resource := td.ResourceSpans().AppendEmpty()
			scope := resource.ScopeSpans().AppendEmpty()
			first := w1Span(scope, 1)
			switch kind {
			case "resources":
				for i := 2; i <= 128; i++ {
					w1Span(td.ResourceSpans().AppendEmpty().ScopeSpans().AppendEmpty(), i)
				}
			case "scopes", "spans", "attributes", "events", "links":
				for i := 1; i <= 256; i++ {
					span := first
					if i != 1 {
						target := scope
						if kind == "scopes" {
							target = resource.ScopeSpans().AppendEmpty()
						}
						span = w1Span(target, i)
					}
					switch kind {
					case "attributes":
						for j := 0; j < 128; j++ {
							span.Attributes().PutInt(fmt.Sprint(j), 1)
						}
					case "events", "links":
						for j := 0; j < 32; j++ {
							if kind == "events" {
								span.Events().AppendEmpty()
							} else {
								span.Links().AppendEmpty()
							}
						}
					}
				}
			case "nodes":
				values := first.Attributes().PutEmptySlice("values")
				values.EnsureCapacity(65535)
				for i := 0; i < 65534; i++ {
					values.AppendEmpty().SetInt(1)
				}
			case "depth":
				value := first.Attributes().PutEmpty("nested")
				for i := 1; i < 32; i++ {
					value = value.SetEmptyMap().PutEmpty("nested")
				}
				value.SetInt(1)
			}
			if !fitsW1(td, w1MaxBytes) {
				t.Fatal("at-limit envelope rejected")
			}
			switch kind {
			case "resources":
				w1Span(td.ResourceSpans().AppendEmpty().ScopeSpans().AppendEmpty(), 129)
			case "scopes":
				resource.ScopeSpans().AppendEmpty()
			case "spans":
				w1Span(scope, 257)
			case "attributes":
				first.Attributes().PutInt("extra", 1)
			case "events":
				first.Events().AppendEmpty()
			case "links":
				first.Links().AppendEmpty()
			case "nodes":
				first.Attributes().PutInt("extra", 1)
			case "depth":
				value, _ := first.Attributes().Get("nested")
				for i := 1; i < 32; i++ {
					value, _ = value.Map().Get("nested")
				}
				value.SetEmptySlice().AppendEmpty().SetInt(1)
			}
			if fitsW1(td, w1MaxBytes) {
				t.Fatal("over-limit envelope accepted")
			}
			if kind == "scopes" {
				w1Span(resource.ScopeSpans().At(256), 257)
			}
			if kind == "depth" || kind == "nodes" {
				w1Span(scope, 2)
			}
			next := &recordingExporter{}
			output := tracesExporter{Traces: next, isolated: true, maxBytes: w1MaxBytes}
			if err := output.ConsumeTraces(context.Background(), td); err != nil {
				t.Fatal(err)
			}
			want := td.SpanCount()
			if kind == "depth" || kind == "nodes" {
				want--
			}
			if len(next.names) != want {
				t.Fatalf("delivered %d, want %d", len(next.names), want)
			}
		})
	}
}

func TestW1UnpackableSharedWrapper(t *testing.T) {
	for _, kind := range []string{"resource", "scope"} {
		t.Run(kind, func(t *testing.T) {
			td := ptrace.NewTraces()
			resource := td.ResourceSpans().AppendEmpty()
			scope := resource.ScopeSpans().AppendEmpty()
			attrs := scope.Scope().Attributes()
			if kind == "resource" {
				attrs = resource.Resource().Attributes()
			}
			attrs.PutEmptyBytes("large").FromRaw(make([]byte, w1MaxBytes))
			for i := 1; i <= 1024; i++ {
				w1Span(scope, i)
			}
			healthy := td.ResourceSpans().AppendEmpty().ScopeSpans().AppendEmpty()
			w1Span(healthy, 1).SetName("conflicting version")
			w1Span(healthy, 1025)
			left, right, dropped := splitW1(td, w1MaxBytes)
			if dropped != 1025 || right.SpanCount() != 0 || left.SpanCount() != 1 || left.ResourceSpans().At(0).ScopeSpans().At(0).Spans().At(0).Name() != "1025" {
				t.Fatalf("failed to isolate oversized wrapper in one pass: rejected %d", dropped)
			}
			if td.SpanCount() != 1026 {
				t.Fatal("shared input was mutated")
			}
		})
	}
}

func TestW1ExactBytesAndRetrySubset(t *testing.T) {
	td := ptrace.NewTraces()
	scope := td.ResourceSpans().AppendEmpty().ScopeSpans().AppendEmpty()
	attrs := w1Span(scope, 1).Attributes()
	// Keep protobuf length prefixes at the same width for both measurements.
	attrs.PutStr("payload", strings.Repeat("x", 3<<20))
	encoded, err := ptraceotlp.NewExportRequestFromTraces(td).MarshalProto()
	if err != nil {
		t.Fatal(err)
	}
	n := (3 << 20) + w1MaxBytes - len(encoded)
	attrs.PutStr("payload", strings.Repeat("x", n))
	next := &recordingExporter{}
	output := tracesExporter{Traces: next, isolated: true, maxBytes: w1MaxBytes}
	if err := output.ConsumeTraces(context.Background(), td); err != nil || len(next.bodies) != 1 || len(next.bodies[0]) != w1MaxBytes {
		t.Fatalf("exact limit: %v", err)
	}
	attrs.PutStr("payload", strings.Repeat("x", n+1))
	var partial consumererror.Traces
	err = output.ConsumeTraces(context.Background(), td)
	if !consumererror.IsPermanent(err) || !errors.As(err, &partial) || partial.Data().SpanCount() != 1 {
		t.Fatalf("want permanent single-span rejection: %v", err)
	}
	next.fail = "2"
	w1Span(scope, 2)
	other := td.ResourceSpans().AppendEmpty()
	other.Resource().Attributes().PutStr(ingestidentity.TrustedAgentIDKey, "other")
	w1Span(other.ScopeSpans().AppendEmpty(), 3)
	err = output.ConsumeTraces(context.Background(), td)
	if consumererror.IsPermanent(err) || !errors.As(err, &partial) || partial.Data().SpanCount() != 1 {
		t.Fatalf("want retryable subset: %v", err)
	}
	next.fail = ""
	if err := output.ConsumeTraces(context.Background(), partial.Data()); err != nil || strings.Join(next.names, ",") != "1,3,2" {
		t.Fatalf("retry: %v names=%v", err, next.names)
	}
}

func TestW1QueuedProtobufFromJSON(t *testing.T) {
	t.Setenv(w1Flag, "true")
	var mu sync.Mutex
	var requests, delivered, duplicates int
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		body, err := io.ReadAll(http.MaxBytesReader(w, r.Body, w1MaxBytes))
		req := ptraceotlp.NewExportRequest()
		if err != nil || r.Header.Get("Content-Encoding") != "" || r.Header.Get("Content-Type") != "application/x-protobuf" || req.UnmarshalProto(body) != nil {
			t.Error("expected uncompressed protobuf within W1 byte budget")
			http.Error(w, "bad request", 400)
			return
		}
		td := req.Traces()
		if td.SpanCount() > 256 || td.ResourceSpans().Len() != 1 {
			t.Error("scope or count limit violated")
		}
		rs := td.ResourceSpans().At(0)
		agent, _ := rs.Resource().Attributes().Get(ingestidentity.TrustedAgentIDKey)
		spans := rs.ScopeSpans().At(0).Spans()
		mu.Lock()
		defer mu.Unlock()
		requests++
		delivered += spans.Len()
		both := 0
		for i := 0; i < spans.Len(); i++ {
			if spans.At(i).Name() == "private rejected payload" {
				t.Error("oversized span reached queue")
			}
			if spans.At(i).SpanID() == (pcommon.SpanID{1}) && agent.Str() == "agent-a" {
				both++
			}
		}
		if both != 0 && both != 2 {
			t.Error("conflicting versions split across native requests")
		}
		duplicates += both
		w.Header().Set("Content-Type", "application/x-protobuf")
	}))
	defer server.Close()
	var warnings bytes.Buffer
	logger := zap.New(zapcore.NewCore(zapcore.NewJSONEncoder(zap.NewProductionEncoderConfig()), zapcore.AddSync(&warnings), zap.WarnLevel))
	factory := NewFactory()
	cfg := factory.CreateDefaultConfig().(*otlphttpexporter.Config)
	cfg.TracesEndpoint = server.URL + "/v1/traces"
	cfg.Compression = configcompression.Type("none")
	cfg.QueueConfig.Enabled = true
	cfg.RetryConfig.Enabled = false
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	output, err := factory.CreateTracesExporter(ctx, exporter.CreateSettings{
		ID:                component.NewID(factory.Type()),
		TelemetrySettings: component.TelemetrySettings{Logger: logger, TracerProvider: trace.NewNoopTracerProvider(), MeterProvider: metricnoop.NewMeterProvider()},
	}, cfg)
	if err != nil {
		t.Fatal(err)
	}
	if err = output.Start(ctx, componenttest.NewNopHost()); err != nil {
		t.Fatal(err)
	}
	td := ptrace.NewTraces()
	for _, agent := range []string{"agent-a", "agent-b"} {
		rs := td.ResourceSpans().AppendEmpty()
		rs.Resource().Attributes().PutStr(ingestidentity.TrustedAgentIDKey, agent)
		scope := rs.ScopeSpans().AppendEmpty()
		w1Span(scope, 1)
		if agent == "agent-a" {
			large := w1Span(scope, 2)
			large.SetName("private rejected payload")
			large.Attributes().PutStr("value", strings.Repeat("x", w1MaxBytes))
			for i := 3; i <= 257; i++ {
				w1Span(scope, i)
			}
			w1Span(scope, 1).SetName("second version")
		}
	}
	jsonBytes, err := ptraceotlp.NewExportRequestFromTraces(td).MarshalJSON()
	if err != nil {
		t.Fatal(err)
	}
	fromJSON := ptraceotlp.NewExportRequest()
	if err = fromJSON.UnmarshalJSON(jsonBytes); err != nil {
		t.Fatal(err)
	}
	if err = output.ConsumeTraces(ctx, fromJSON.Traces()); err != nil {
		t.Errorf("healthy queue admission failed: %v", err)
	}
	if err = output.Shutdown(ctx); err != nil {
		t.Fatal(err)
	}
	mu.Lock()
	defer mu.Unlock()
	if requests < 3 || delivered != 258 || duplicates != 2 {
		t.Fatalf("requests=%d delivered=%d duplicated=%d", requests, delivered, duplicates)
	}
	if !strings.Contains(warnings.String(), `"rejected_spans":1`) || strings.Contains(warnings.String(), "private rejected payload") {
		t.Fatal("missing count or unsafe diagnostic")
	}
}
