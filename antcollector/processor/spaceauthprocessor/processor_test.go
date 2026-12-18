/*
 * Alipay.com Inc.
 * Copyright (c) 2004 All Rights Reserved.
 */

package spaceauthprocessor

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"testing"

	"go.opentelemetry.io/collector/pdata/plog"
	"go.opentelemetry.io/collector/pdata/pmetric"
	"go.opentelemetry.io/collector/pdata/ptrace"
	"go.opentelemetry.io/collector/pdata/ptrace/ptraceotlp"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"

	"aivision/collector/pkg/ingestidentity"
)

func TestTraceDeletionGateUsesAuthenticatedScopeAndPreservesMetrics(t *testing.T) {
	for _, tc := range []struct {
		name       string
		httpStatus int
		body       string
		want       codes.Code
	}{
		{"closed", http.StatusConflict, `{"code":"source_busy"}`, codes.Unavailable},
		{"open", http.StatusNoContent, "", codes.OK},
		{"old_data_plane", http.StatusNotFound, "", codes.OK},
		{"inconclusive", http.StatusConflict, `{"code":"another_conflict"}`, codes.OK},
	} {
		t.Run(tc.name, func(t *testing.T) {
			calls := make(chan struct{}, 3)
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				calls <- struct{}{}
				if r.Method != http.MethodPost || r.URL.Path != "/v1/trace-deletions/gate" || r.Header.Get("X-Signoz-Ingest-Key") != "ingest-test-key" {
					t.Errorf("invalid gate request: method=%s path=%s", r.Method, r.URL.Path)
				}
				var input map[string]string
				if err := json.NewDecoder(r.Body).Decode(&input); err != nil {
					t.Errorf("decode gate input: %v", err)
				}
				if input["agent_id"] != "agent-a" || input["space_id"] != "space-a" || input["org_id"] != "org-a" {
					t.Errorf("gate input must come from authenticated claims: %+v", input)
				}
				w.WriteHeader(tc.httpStatus)
				if tc.body != "" {
					_, _ = w.Write([]byte(tc.body))
				}
			}))
			defer server.Close()
			p := newSpaceAuthProcessor(&Config{
				RequireClaims:             true,
				TraceDeletionGateEndpoint: server.URL + "/v1/trace-deletions/gate",
				TraceDeletionGateKey:      "ingest-test-key",
			})
			ctx := ingestidentity.WithClaims(context.Background(), &ingestidentity.Claims{OrgID: "org-a", SpaceID: "space-a", AgentID: "agent-a"})
			td, ld := ptrace.NewTraces(), plog.NewLogs()
			td.ResourceSpans().AppendEmpty().Resource().Attributes().PutStr(ingestidentity.TrustedAgentIDKey, "spoofed-agent")
			ld.ResourceLogs().AppendEmpty().Resource().Attributes().PutStr(ingestidentity.TrustedAgentIDKey, "spoofed-agent")
			if _, err := p.processTraces(ctx, td); status.Code(err) != tc.want {
				t.Fatalf("trace gate error=%v, want %v", err, tc.want)
			}
			if _, err := p.processLogs(ctx, ld); status.Code(err) != tc.want {
				t.Fatalf("log gate error=%v, want %v", err, tc.want)
			}
			if _, err := p.processMetrics(ctx, pmetric.NewMetrics()); err != nil {
				t.Fatalf("metrics unexpectedly gated: %v", err)
			}
			if len(calls) != 2 {
				t.Fatalf("gate calls=%d, expected exactly one for traces and logs", len(calls))
			}
		})
	}
}

func TestDeploymentGateRunsOnlyInDeletionEpoch(t *testing.T) {
	t.Setenv("AIVISION_TRACE_DELETION_EPOCH", "")
	config := &Config{
		TraceDeletionGateEndpoint:      "http://127.0.0.1/v1/trace-deletions/gate",
		TraceDeletionGateKey:           "fixture",
		TraceDeletionGateRequiresEpoch: true,
	}
	if p := newSpaceAuthProcessor(config); p.gate != nil {
		t.Fatal("deletion disabled deployments must not probe storage before queueing")
	}
	t.Setenv("AIVISION_TRACE_DELETION_EPOCH", "fixture-epoch")
	if p := newSpaceAuthProcessor(config); p.gate == nil {
		t.Fatal("deletion enabled deployment should check admission")
	}
}

func TestOnlySignedEvidencePublisherCanAttachSpanSourceReferences(t *testing.T) {
	for _, authorized := range []bool{false, true} {
		req := ptraceotlp.NewExportRequest()
		// Duplicate reserved attributes can arrive on the wire. Strip them all
		// before stamping authoritative values.
		payload := []byte(`{"resourceSpans":[{"resource":{"attributes":[
			{"key":"aivision.org.id","value":{"stringValue":"untrusted"}},
			{"key":"aivision.org.id","value":{"stringValue":"untrusted-again"}},
			{"key":"aivision.internal.evidence_publisher","value":{"boolValue":true}},
			{"key":"aivision.internal.evidence_publisher","value":{"boolValue":true}},
			{"key":"aivision.internal.source_refs","value":{"stringValue":"resource-ref"}}]},
			"scopeSpans":[{"spans":[{"name":"diagnosis","attributes":[
			{"key":"aivision.internal.source_refs","value":{"stringValue":"span-ref"}}]}]}]}]}`)
		if err := req.UnmarshalJSON(payload); err != nil {
			t.Fatal(err)
		}
		ctx := ingestidentity.WithClaims(context.Background(), &ingestidentity.Claims{SpaceID: "space", AgentID: "agent", EvidencePublisher: authorized})
		p := newSpaceAuthProcessor(&Config{RequireClaims: true})
		out, err := p.processTraces(ctx, req.Traces())
		if err != nil {
			t.Fatal(err)
		}
		resource := out.ResourceSpans().At(0)
		attrs := resource.Resource().Attributes()
		for _, key := range []string{"aivision.org.id", "aivision.internal.source_refs"} {
			if _, ok := attrs.Get(key); ok {
				t.Errorf("client attribute %q leaked (authorized=%t)", key, authorized)
			}
		}
		publisher, present := attrs.Get("aivision.internal.evidence_publisher")
		if present != authorized || (present && !publisher.Bool()) {
			t.Errorf("evidence publisher marker present=%t, want %t", present, authorized)
		}
		span := resource.ScopeSpans().At(0).Spans().At(0)
		if ref, present := span.Attributes().Get("aivision.internal.source_refs"); present != authorized || (present && ref.Str() != "span-ref") {
			t.Errorf("span source ref present=%t, want %t", present, authorized)
		}
	}
}

func TestProcessTraces_TrustedOverridesClient(t *testing.T) {
	td := ptrace.NewTraces()
	res := td.ResourceSpans().AppendEmpty().Resource().Attributes()
	// A client trying to steer its own partition.
	res.PutStr("space.id", "evil-space")
	res.PutStr("aivision.space.id", "evil-space-2")
	res.PutStr("user.id", "spoofed-user")
	span := td.ResourceSpans().At(0).ScopeSpans().AppendEmpty().Spans().AppendEmpty()
	span.Attributes().PutStr("space.id", "evil-span")

	ctx := ingestidentity.WithClaims(context.Background(), &ingestidentity.Claims{
		SpaceID: "a59954e6-e174-43f7-bc10-b1f1cc0e4340",
		OrgID:   "org-authoritative",
		UserID:  "100001",
		KeyID:   "sk-aiv-demo",
	})

	p := newSpaceAuthProcessor(&Config{RequireClaims: true})
	out, err := p.processTraces(ctx, td)
	if err != nil {
		t.Fatalf("processTraces: %v", err)
	}

	gotRes := out.ResourceSpans().At(0).Resource().Attributes()
	// Client-supplied space keys must be gone.
	for _, k := range ingestidentity.ClientSpaceIDKeys {
		if _, ok := gotRes.Get(k); ok && k != ingestidentity.TrustedSpaceIDKey {
			t.Fatalf("client key %q should have been stripped from resource", k)
		}
	}
	// Trusted keys must be present with authoritative values.
	if v, ok := gotRes.Get(ingestidentity.TrustedSpaceIDKey); !ok || v.AsString() != "a59954e6-e174-43f7-bc10-b1f1cc0e4340" {
		t.Fatalf("trusted space id not stamped: ok=%v", ok)
	}
	if v, ok := gotRes.Get(ingestidentity.TrustedUserIDKey); !ok || v.AsString() != "100001" {
		t.Fatalf("trusted user id not stamped: ok=%v", ok)
	}
	if v, ok := gotRes.Get(ingestidentity.TrustedOrgIDKey); !ok || v.AsString() != "org-authoritative" {
		t.Fatal("the trace resource must carry the authenticated organization")
	}
	// Span-level client space key must be scrubbed too.
	if _, ok := out.ResourceSpans().At(0).ScopeSpans().At(0).Spans().At(0).Attributes().Get("space.id"); ok {
		t.Fatal("client space.id should have been stripped from span attributes")
	}
}

func TestProcessTraces_NoClaimsRequire(t *testing.T) {
	td := ptrace.NewTraces()
	td.ResourceSpans().AppendEmpty().Resource().Attributes().PutStr("space.id", "x")

	p := newSpaceAuthProcessor(&Config{RequireClaims: true})
	if _, err := p.processTraces(context.Background(), td); err == nil {
		t.Fatal("expected rejection when RequireClaims and no claims present")
	}
}

func TestProcessTraces_NoClaimsPassthrough(t *testing.T) {
	td := ptrace.NewTraces()
	attrs := td.ResourceSpans().AppendEmpty().Resource().Attributes()
	attrs.PutStr("space.id", "x")
	attrs.PutStr(ingestidentity.TrustedAgentIDKey, "not-authenticated")
	attrs.PutBool(ingestidentity.TrustedEvidencePublisherKey, true)

	p := newSpaceAuthProcessor(&Config{RequireClaims: false})
	if _, err := p.processTraces(context.Background(), td); err != nil {
		t.Fatalf("expected passthrough when RequireClaims=false, got %v", err)
	}
	if attrs.Len() != 1 {
		t.Fatalf("compatibility input retained reserved identity attributes: %+v", attrs.AsRaw())
	}
	if value, ok := attrs.Get("space.id"); !ok || value.Str() != "x" {
		t.Fatal("compatibility space label was dropped")
	}
}
