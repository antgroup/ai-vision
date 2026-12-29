package spaceauthprocessor

import (
	"context"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"slices"
	"testing"

	"go.opentelemetry.io/collector/pdata/pcommon"
	"go.opentelemetry.io/collector/pdata/plog"
	"go.opentelemetry.io/collector/pdata/ptrace"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"

	"aivision/collector/pkg/ingestidentity"
)

func gateTraceID(n uint32) pcommon.TraceID {
	var id pcommon.TraceID
	binary.BigEndian.PutUint32(id[12:], n)
	return id
}

func TestGateScopesAuthenticatedTraceAndLogBatches(t *testing.T) {
	for _, tc := range []struct {
		name   string
		input  []uint32
		legacy bool
		want   codes.Code
	}{
		{"blocked", []uint32{10, 10}, false, codes.Unavailable},
		{"other", []uint32{11, 11}, false, codes.OK},
		{"mixed", []uint32{10, 10, 11}, false, codes.OK},
		{"old_agent_gate", []uint32{11}, true, codes.Unavailable},
		{"unknown", []uint32{0}, false, codes.Unavailable},
		{"unrelated_with_unknown", []uint32{0, 11}, false, codes.OK},
	} {
		t.Run(tc.name, func(t *testing.T) {
			td, ld := ptrace.NewTraces(), plog.NewLogs()
			var wantIDs []string
			for _, n := range tc.input {
				rs := td.ResourceSpans().AppendEmpty()
				rl := ld.ResourceLogs().AppendEmpty()
				for _, attrs := range []pcommon.Map{rs.Resource().Attributes(), rl.Resource().Attributes()} {
					attrs.PutStr(ingestidentity.TrustedAgentIDKey, "spoofed")
					attrs.PutStr("trace_id", "11111111111111111111111111111111")
				}
				id := gateTraceID(n)
				rs.ScopeSpans().AppendEmpty().Spans().AppendEmpty().SetTraceID(id)
				rl.ScopeLogs().AppendEmpty().LogRecords().AppendEmpty().SetTraceID(id)
				if n != 0 {
					wantIDs = append(wantIDs, hex.EncodeToString(id[:]))
				}
			}
			wantIDs = slices.Compact(wantIDs)
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				var scope struct {
					Org   string   `json:"org_id"`
					Space string   `json:"space_id"`
					Agent string   `json:"agent_id"`
					IDs   []string `json:"trace_ids"`
				}
				if err := json.NewDecoder(r.Body).Decode(&scope); err != nil {
					t.Error(err)
				}
				if scope.Agent != "a" || scope.Space != "s" || scope.Org != "o" || !slices.Equal(scope.IDs, wantIDs) {
					t.Errorf("unexpected scope %+v, expected IDs %v", scope, wantIDs)
				}
				if tc.legacy || !slices.Contains(scope.IDs, "0000000000000000000000000000000b") {
					w.WriteHeader(http.StatusConflict)
					_, _ = w.Write([]byte(`{"code":"source_busy"}`))
				}
			}))
			defer server.Close()
			p := newSpaceAuthProcessor(&Config{RequireClaims: true, TraceDeletionGateEndpoint: server.URL, TraceDeletionGateKey: "fixture"})
			ctx := ingestidentity.WithClaims(context.Background(), &ingestidentity.Claims{OrgID: "o", SpaceID: "s", AgentID: "a"})
			if out, err := p.processTraces(ctx, td); status.Code(err) != tc.want || out.SpanCount() != len(tc.input) {
				t.Errorf("traces: got %v and %d spans", err, out.SpanCount())
			}
			if out, err := p.processLogs(ctx, ld); status.Code(err) != tc.want || out.LogRecordCount() != len(tc.input) {
				t.Errorf("logs: got %v and %d records", err, out.LogRecordCount())
			}
		})
	}
}

func TestGateRejectsOnlyIfAllChunksAreBusy(t *testing.T) {
	for _, tc := range []struct {
		name       string
		lastStatus int
		want       codes.Code
	}{
		{"last_open", http.StatusOK, codes.OK},
		{"last_unavailable", http.StatusServiceUnavailable, codes.OK},
		{"all_busy", http.StatusConflict, codes.Unavailable},
	} {
		t.Run(tc.name, func(t *testing.T) {
			calls := make(chan int, 4)
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				var scope struct {
					IDs []string `json:"trace_ids"`
				}
				if err := json.NewDecoder(r.Body).Decode(&scope); err != nil {
					t.Error(err)
				}
				calls <- len(scope.IDs)
				if len(scope.IDs) == 1 {
					if scope.IDs[0] != "000000000000000000000000000003e9" {
						t.Errorf("invalid final ID %s", scope.IDs[0])
					}
					w.WriteHeader(tc.lastStatus)
				} else {
					w.WriteHeader(http.StatusConflict)
				}
				_, _ = w.Write([]byte(`{"code":"source_busy"}`))
			}))
			defer server.Close()
			td := ptrace.NewTraces()
			spans := td.ResourceSpans().AppendEmpty().ScopeSpans().AppendEmpty().Spans()
			for n := uint32(1); n <= 1001; n++ {
				spans.AppendEmpty().SetTraceID(gateTraceID(n))
				spans.AppendEmpty().SetTraceID(gateTraceID(n))
			}
			p := newSpaceAuthProcessor(&Config{RequireClaims: true, TraceDeletionGateEndpoint: server.URL, TraceDeletionGateKey: "fixture"})
			ctx := ingestidentity.WithClaims(context.Background(), &ingestidentity.Claims{OrgID: "o", SpaceID: "s", AgentID: "a"})
			out, err := p.processTraces(ctx, td)
			if status.Code(err) != tc.want || out.SpanCount() != 2002 {
				t.Errorf("got %v and %d spans", err, out.SpanCount())
			}
			if len(calls) != 2 || <-calls != 1000 || <-calls != 1 {
				t.Error("expected two deduplicated requests with 1000 and 1 IDs")
			}
		})
	}
}
