package spaceauthprocessor

import (
	"context"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"go.opentelemetry.io/collector/consumer/consumererror"
	"go.opentelemetry.io/collector/pdata/pcommon"
	"go.opentelemetry.io/collector/pdata/ptrace"
	"go.opentelemetry.io/collector/pdata/ptrace/ptraceotlp"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"

	"aivision/collector/pkg/ingestidentity"
)

const sampleEvidence = `[{"org_id":"org","space_id":"space","agent_id":"agent","trace_id":"abcdef0123456789abcdef0123456789","source_id":"0123456789abcdef0123456789abcdef"}]`

func publicationClaims() *ingestidentity.Claims {
	return &ingestidentity.Claims{OrgID: "org", SpaceID: "space", AgentID: "agent", KeyID: "agentlens", EvidencePublisher: true}
}

func publication(td ptrace.Traces, name string) ptrace.Span {
	r := td.ResourceSpans().AppendEmpty()
	res := r.Resource().Attributes()
	res.PutStr("service.name", "agentlens")
	res.PutStr(ingestidentity.TrustedOrgIDKey, "fake")
	res.PutStr(ingestidentity.TrustedKeyIDKey, "agentlens")
	res.PutBool(ingestidentity.TrustedEvidencePublisherKey, true)
	span := r.ScopeSpans().AppendEmpty().Spans().AppendEmpty()
	span.SetName(name)
	span.SetTraceID(pcommon.TraceID{byte(td.ResourceSpans().Len())})
	span.SetSpanID(pcommon.SpanID{1})
	attrs := span.Attributes()
	attrs.PutStr("space_id", "fake")
	attrs.PutStr("job_uuid", "job")
	attrs.PutStr("task_uuid", "task")
	attrs.PutStr("record.body", "private body")
	attrs.PutInt("attempt", 0)
	attrs.PutStr(ingestidentity.EvidenceSourceRefsKey, sampleEvidence)
	if name == "diagnosis_record" {
		attrs.PutStr("target_type", "trace")
		attrs.PutStr("target_id", "abcdef0123456789abcdef0123456789")
		attrs.PutStr("uuid", "record")
	} else {
		attrs.PutStr("status", "succeeded")
		attrs.PutStr("stats_scope", "global")
		attrs.PutStr("owner_id", "")
	}
	return span
}

func TestSplitPublisherAdmissionBeforeBatch(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		_, _ = io.WriteString(w, splitDescriptor)
	}))
	defer server.Close()
	storageConfig(t, server.URL)
	var accepted []ptrace.Traces
	p := newTracePipeline(t, func(_ context.Context, td ptrace.Traces) error {
		accepted = append(accepted, td)
		return nil
	})
	ctx := context.Background()
	if err := p.Start(ctx, nil); err != nil {
		t.Fatal(err)
	}
	defer p.Shutdown(ctx)
	publisher := ingestidentity.WithClaims(ctx, publicationClaims())
	normal := ingestidentity.WithClaims(ctx, &ingestidentity.Claims{OrgID: "org", SpaceID: "space", AgentID: "agent", KeyID: "business"})

	bad := ptrace.NewTraces()
	publication(bad, "diagnosis_record")
	publication(bad, "task_stats").Attributes().PutStr("owner_id", "user")
	if err := p.ConsumeTraces(publisher, bad); !consumererror.IsPermanent(err) || status.Code(err) != codes.InvalidArgument ||
		strings.Contains(err.Error(), "private body") || len(accepted) != 0 {
		t.Fatalf("invalid second resource must reject the entire request before batch: %v", err)
	}

	business := ptrace.NewTraces()
	publication(business, "diagnosis_record")
	if err := p.ConsumeTraces(normal, business); err != nil {
		t.Fatal(err)
	}
	valid := ptrace.NewTraces()
	publication(valid, "diagnosis_record")
	publication(valid, "task_stats").Attributes().PutStr("status", "canceled")
	owner := publication(valid, "task_stats").Attributes()
	owner.PutStr("stats_scope", "owner")
	owner.PutStr("owner_id", "user")
	owner.PutStr("status", "failed")
	other := strings.Replace(sampleEvidence, "abcdef0123456789abcdef0123456789", "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb", 1)
	owner.PutStr(ingestidentity.EvidenceSourceRefsKey, sampleEvidence[:len(sampleEvidence)-1]+","+other[1:])
	if err := p.ConsumeTraces(publisher, valid); err != nil {
		t.Fatal(err)
	}
	if len(accepted) != 2 || accepted[0].SpanCount() != 1 || accepted[1].SpanCount() != 3 {
		t.Fatal("business lookalike, detail and both stats scopes must be admitted")
	}
	for i, td := range accepted {
		r := td.ResourceSpans().At(0)
		res := r.Resource().Attributes()
		attrs := r.ScopeSpans().At(0).Spans().At(0).Attributes()
		if text(res, ingestidentity.TrustedOrgIDKey) != "org" || text(res, ingestidentity.TrustedSpaceIDKey) != "space" {
			t.Error("missing trusted tenant")
		}
		if _, ok := attrs.Get("space_id"); ok {
			t.Error("client identity leaked")
		}
		pub, present := res.Get(ingestidentity.TrustedEvidencePublisherKey)
		_, hasRefs := attrs.Get(ingestidentity.EvidenceSourceRefsKey)
		if present != (i == 1) || hasRefs != (i == 1) || (present && !pub.Bool()) {
			t.Error("publisher marker and evidence references must follow the signed identity")
		}
	}
}

func TestInvalidPublication(t *testing.T) {
	storageConfig(t, "")
	p := newSpaceAuthProcessor(&Config{RequireClaims: true})
	p.split = true
	for _, tc := range []struct {
		name, kind string
		edit       func(*ingestidentity.Claims, ptrace.Span)
	}{
		{"publisher key only", "diagnosis_record", func(c *ingestidentity.Claims, _ ptrace.Span) { c.EvidencePublisher = false }},
		{"publisher flag only", "diagnosis_record", func(c *ingestidentity.Claims, _ ptrace.Span) { c.KeyID = "other" }},
		{"missing org", "diagnosis_record", func(c *ingestidentity.Claims, _ ptrace.Span) { c.OrgID = "" }},
		{"blank agent", "diagnosis_record", func(c *ingestidentity.Claims, _ ptrace.Span) { c.AgentID = " " }},
		{"unknown span", "diagnosis_record", func(_ *ingestidentity.Claims, s ptrace.Span) { s.SetName("business") }},
		{"child", "diagnosis_record", func(_ *ingestidentity.Claims, s ptrace.Span) { s.SetParentSpanID(pcommon.SpanID{2}) }},
		{"no trace", "diagnosis_record", func(_ *ingestidentity.Claims, s ptrace.Span) { s.SetTraceID(pcommon.TraceID{}) }},
		{"span service", "diagnosis_record", func(_ *ingestidentity.Claims, s ptrace.Span) { s.Attributes().PutStr("service.name", "other") }},
		{"missing id", "diagnosis_record", func(_ *ingestidentity.Claims, s ptrace.Span) { s.Attributes().Remove("uuid") }},
		{"target", "diagnosis_record", func(_ *ingestidentity.Claims, s ptrace.Span) { s.Attributes().PutStr("target_type", "session") }},
		{"wrong evidence target", "diagnosis_record", func(_ *ingestidentity.Claims, s ptrace.Span) {
			s.Attributes().PutStr("target_id", "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb")
		}},
		{"multiple evidence targets", "diagnosis_record", func(_ *ingestidentity.Claims, s ptrace.Span) {
			s.Attributes().PutStr(ingestidentity.EvidenceSourceRefsKey, sampleEvidence[:len(sampleEvidence)-1]+","+sampleEvidence[1:])
		}},
		{"blank body", "diagnosis_record", func(_ *ingestidentity.Claims, s ptrace.Span) { s.Attributes().PutStr("record.body", "  ") }},
		{"typed job", "diagnosis_record", func(_ *ingestidentity.Claims, s ptrace.Span) { s.Attributes().PutInt("job_uuid", 123) }},
		{"string attempt", "diagnosis_record", func(_ *ingestidentity.Claims, s ptrace.Span) { s.Attributes().PutStr("attempt", "0") }},
		{"negative attempt", "diagnosis_record", func(_ *ingestidentity.Claims, s ptrace.Span) { s.Attributes().PutInt("attempt", -1) }},
		{"stats running", "task_stats", func(_ *ingestidentity.Claims, s ptrace.Span) { s.Attributes().PutStr("status", "running") }},
		{"stats owner", "task_stats", func(_ *ingestidentity.Claims, s ptrace.Span) { s.Attributes().PutStr("stats_scope", "owner") }},
		{"stats missing owner", "task_stats", func(_ *ingestidentity.Claims, s ptrace.Span) { s.Attributes().Remove("owner_id") }},
		{"stats untyped owner", "task_stats", func(_ *ingestidentity.Claims, s ptrace.Span) { s.Attributes().PutInt("owner_id", 0) }},
		{"cross space", "diagnosis_record", func(_ *ingestidentity.Claims, s ptrace.Span) {
			s.Attributes().PutStr(ingestidentity.EvidenceSourceRefsKey, strings.ReplaceAll(sampleEvidence, `"space"`, `"elsewhere"`))
		}},
		{"bad references", "diagnosis_record", func(_ *ingestidentity.Claims, s ptrace.Span) {
			s.Attributes().PutStr(ingestidentity.EvidenceSourceRefsKey, "null")
		}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			td := ptrace.NewTraces()
			s := publication(td, tc.kind)
			c := publicationClaims()
			tc.edit(c, s)
			if _, err := p.processTraces(ingestidentity.WithClaims(context.Background(), c), td); !consumererror.IsPermanent(err) {
				t.Fatalf("want permanent rejection, got %v", err)
			}
		})
	}
}

func TestPublisherRejectsConflictingServiceIdentity(t *testing.T) {
	storageConfig(t, "")
	p := newSpaceAuthProcessor(&Config{RequireClaims: true})
	p.split = true
	ctx := ingestidentity.WithClaims(context.Background(), publicationClaims())
	request := ptraceotlp.NewExportRequest()
	if err := request.UnmarshalJSON([]byte(`{"resourceSpans":[{"resource":{"attributes":[
		{"key":"service.name","value":{"stringValue":"agentlens"}},
		{"key":"service.name","value":{"stringValue":"other"}}
	]}}]}`)); err != nil {
		t.Fatal(err)
	}
	td := request.Traces()
	span := td.ResourceSpans().At(0).ScopeSpans().AppendEmpty().Spans().AppendEmpty()
	publication(ptrace.NewTraces(), "diagnosis_record").CopyTo(span)
	if _, err := p.processTraces(ctx, td); !consumererror.IsPermanent(err) {
		t.Fatalf("conflicting service names accepted: %v", err)
	}
}
