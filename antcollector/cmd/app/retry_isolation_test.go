package main

import (
	"bytes"
	"context"
	"crypto/hmac"
	"crypto/sha256"
	"encoding/base64"
	"encoding/json"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"testing"
	"time"

	"go.opentelemetry.io/collector/confmap"
	"go.opentelemetry.io/collector/confmap/converter/expandconverter"
	"go.opentelemetry.io/collector/confmap/provider/envprovider"
	"go.opentelemetry.io/collector/confmap/provider/yamlprovider"
	"go.opentelemetry.io/collector/otelcol"
	"go.opentelemetry.io/collector/pdata/pcommon"
	"go.opentelemetry.io/collector/pdata/plog/plogotlp"
	"go.opentelemetry.io/collector/pdata/ptrace/ptraceotlp"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/credentials/insecure"
	"google.golang.org/grpc/metadata"
	"google.golang.org/grpc/status"
)

func isolationToken() string {
	payload, _ := json.Marshal(map[string]any{
		"v": 2, "sp": "space", "org": "org", "u": "user", "kid": "key", "aid": "agent", "ap": "product",
		"iat": time.Now().Add(-time.Minute).Unix(), "exp": time.Now().Add(time.Minute).Unix(),
	})
	encoded := base64.RawURLEncoding.EncodeToString(payload)
	mac := hmac.New(sha256.New, []byte("fixture-secret"))
	mac.Write([]byte(encoded))
	return "Bearer " + encoded + "." + base64.RawURLEncoding.EncodeToString(mac.Sum(nil))
}

func loopbackAddress(t *testing.T) string {
	t.Helper()
	l, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer l.Close()
	return l.Addr().String()
}

// Exercise the actual service graph. An asynchronous batch processor before
// the bounded queue would acknowledge the second call despite saturation.
func TestRetryIsolationGatewayBackpressure(t *testing.T) {
	for _, capacity := range []string{"1", "2"} {
		t.Run("capacity_"+capacity, func(t *testing.T) { testGatewayPressure(t, capacity, false) })
	}
}

// Hold both cold HTTP permits while a third admitted trace waits.
// The fourth must see backpressure well before the 10,000-item hard cap.
func TestSendWindowGatewayAge(t *testing.T) {
	testGatewayPressure(t, "10000", true)
}

func testGatewayPressure(t *testing.T, capacity string, window bool) {
	reserved := capacity == "2"
	release := make(chan struct{})
	arrived := make(chan string, 8)
	downstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("X-Signoz-Ingest-Key") != "fixture-ingest" {
			t.Error("missing gateway header")
		}
		raw, err := io.ReadAll(r.Body)
		if err != nil {
			t.Error(err)
			return
		}
		if reserved {
			switch {
			case bytes.Contains(raw, []byte("busy")):
				select {
				case <-release:
					return
				default:
				}
				arrived <- r.URL.Path
				w.Header().Set("Retry-After", "1")
				w.WriteHeader(429)
			case bytes.Contains(raw, []byte("temporary")):
				arrived <- r.URL.Path
				w.WriteHeader(429)
			case bytes.Contains(raw, []byte("healthy")):
				arrived <- r.URL.Path
			default:
				t.Error("missing fixture marker")
			}
			return
		}
		arrived <- r.URL.Path
		select {
		case <-release:
		case <-r.Context().Done():
		}
		w.Header().Set("Content-Type", "application/x-protobuf")
	}))
	defer downstream.Close()

	t.Setenv("AIVISION_INGEST_SECRET", "fixture-secret")
	t.Setenv("AIVISION_BACKEND_ENDPOINT", "")
	t.Setenv("AIVISION_TRACE_DELETION_EPOCH", "")
	t.Setenv("SIGNOZ_INGEST_INTERNAL_KEY", "fixture-ingest")
	t.Setenv("SIGNOZ_INGEST_ENDPOINT", downstream.URL)
	t.Setenv("SIGNOZ_AIVISION_TRACE_RETRY_ENABLED", "true")
	t.Setenv("SIGNOZ_AIVISION_TRACE_RETRY_ISOLATION_ENABLED", "true")
	if window {
		t.Setenv("SIGNOZ_AIVISION_TRACE_W1_ENABLED", "true")
		t.Setenv("SIGNOZ_AIVISION_TRACE_SEND_WINDOW_ENABLED", "true")
	} else {
		t.Setenv("SIGNOZ_AIVISION_TRACE_W1_ENABLED", "false")
		t.Setenv("SIGNOZ_AIVISION_TRACE_SEND_WINDOW_ENABLED", "false")
	}

	raw, err := os.ReadFile("../../conf/antcollectorsignoz/gateway.yaml")
	if err != nil {
		t.Fatal(err)
	}
	web, rpc := loopbackAddress(t), loopbackAddress(t)
	cfg := strings.NewReplacer(
		"0.0.0.0:4317", rpc, "0.0.0.0:4318", web, "0.0.0.0:13133", "127.0.0.1:0",
		"queue_size: 10000", "queue_size: "+capacity,
		"service:\n", "service:\n  telemetry:\n    metrics:\n      address: 127.0.0.1:0\n",
	).Replace(string(raw))
	col, err := otelcol.NewCollector(otelcol.CollectorSettings{
		Factories: components, DisableGracefulShutdown: true, SkipSettingGRPCLogger: true,
		ConfigProviderSettings: otelcol.ConfigProviderSettings{ResolverSettings: confmap.ResolverSettings{
			URIs:               []string{"yaml:" + cfg},
			ProviderFactories:  []confmap.ProviderFactory{yamlprovider.NewFactory(), envprovider.NewFactory()},
			ConverterFactories: []confmap.ConverterFactory{expandconverter.NewFactory()},
		}},
	})
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	stopped := make(chan error, 1)
	go func() { stopped <- col.Run(ctx); close(stopped) }()
	released := false
	defer func() {
		if !released {
			close(release)
		}
		col.Shutdown()
		if err := <-stopped; err != nil {
			t.Error(err)
		}
		if len(arrived) > 0 {
			t.Error("forwarded a rejected envelope")
		}
	}()
	for col.GetState() != otelcol.StateRunning {
		select {
		case err := <-stopped:
			t.Fatalf("gateway failed to start: %v", err)
		case <-ctx.Done():
			t.Fatal(ctx.Err())
		case <-time.After(10 * time.Millisecond):
		}
	}
	conn, err := grpc.DialContext(ctx, rpc, grpc.WithTransportCredentials(insecure.NewCredentials()), grpc.WithBlock())
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	token := isolationToken()
	outgoing := metadata.NewOutgoingContext(ctx, metadata.Pairs("authorization", token))
	client := &http.Client{Timeout: 2 * time.Second}
	defer client.CloseIdleConnections()
	for _, signal := range []string{"traces", "logs"} {
		if window && signal != "traces" {
			continue
		}
		var sendRPC func() error
		markers := []string{"busy", "temporary"}
		if reserved {
			markers = []string{"busy", "healthy", "temporary"}
		}
		if window {
			markers = []string{"first", "second", "queued", "temporary"}
		}
		expectForwarded := func() {
			t.Helper()
			select {
			case path := <-arrived:
				if path != "/v1/"+signal {
					t.Fatalf("unexpected signal: %s", path)
				}
			case <-time.After(2 * time.Second):
				t.Fatal("request not forwarded")
			}
		}
		for i, marker := range markers {
			var data []byte
			want := 200
			if marker == "temporary" {
				want = 503
			}
			id := pcommon.TraceID{byte(i + 1)}
			if signal == "traces" {
				req := ptraceotlp.NewExportRequest()
				sp := req.Traces().ResourceSpans().AppendEmpty().ScopeSpans().AppendEmpty().Spans().AppendEmpty()
				sp.SetTraceID(id)
				sp.SetName(marker)
				sp.SetSpanID(pcommon.SpanID{1})
				data, err = req.MarshalProto()
				sendRPC = func() error { _, err := ptraceotlp.NewGRPCClient(conn).Export(outgoing, req); return err }
			} else {
				req := plogotlp.NewExportRequest()
				record := req.Logs().ResourceLogs().AppendEmpty().ScopeLogs().AppendEmpty().LogRecords().AppendEmpty()
				record.SetTraceID(id)
				record.Body().SetStr(marker)
				data, err = req.MarshalProto()
				sendRPC = func() error { _, err := plogotlp.NewGRPCClient(conn).Export(outgoing, req); return err }
			}
			if err != nil {
				t.Fatal(err)
			}
			req, err := http.NewRequestWithContext(ctx, http.MethodPost, "http://"+web+"/v1/"+signal, bytes.NewReader(data))
			if err != nil {
				t.Fatal(err)
			}
			req.Header.Set("Authorization", token)
			req.Header.Set("Content-Type", "application/x-protobuf")
			res, err := client.Do(req)
			if err != nil {
				t.Fatal(err)
			}
			res.Body.Close()
			if res.StatusCode != want || (want == 503 && res.Header.Get("Retry-After") != "1") {
				t.Fatalf("queue %s: got %d Retry-After=%s, want %d", signal, res.StatusCode, res.Header.Get("Retry-After"), want)
			}
			if marker == "queued" {
				time.Sleep(1100 * time.Millisecond)
				continue
			}
			if want == 200 || reserved {
				expectForwarded()
			}
		}
		if err := sendRPC(); status.Code(err) != codes.Unavailable {
			t.Fatalf("queue %s: gRPC failure = %v", signal, err)
		}
		if window {
			close(release)
			released = true
			expectForwarded()
			t.Log("aged queue returned HTTP 503 Retry-After=1 and gRPC Unavailable, admitted work drained")
			continue
		}
		if reserved {
			expectForwarded()
			t.Logf("%s: 429 backlog, healthy synchronous first attempt returned 200, temporary first attempts returned HTTP 503 Retry-After=1 and gRPC Unavailable", signal)
			continue
		}
		t.Logf("%s: first request admitted asynchronously; saturated queue returned HTTP 503 Retry-After=1 and gRPC Unavailable", signal)
	}
}
