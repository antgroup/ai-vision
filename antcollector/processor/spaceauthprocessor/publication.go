package spaceauthprocessor

import (
	"encoding/json"
	"io"
	"regexp"
	"strings"

	"go.opentelemetry.io/collector/consumer/consumererror"
	"go.opentelemetry.io/collector/pdata/pcommon"
	"go.opentelemetry.io/collector/pdata/ptrace"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"

	"aivision/collector/pkg/ingestidentity"
)

// validatePublication runs on a single authenticated request before batch.
// Business spans can have any service, name and payload, even exact lookalikes.
// Only the verified credential selects the publisher contract.
func validatePublication(td ptrace.Traces, claims *ingestidentity.Claims) error {
	if claims == nil {
		return errNoClaims
	}
	if !claims.EvidencePublisher && claims.KeyID != "agentlens" {
		return nil
	}
	if !claims.EvidencePublisher || claims.KeyID != "agentlens" || !validScopeID(claims.OrgID) ||
		!validScopeID(claims.SpaceID) || !validScopeID(claims.AgentID) {
		return consumererror.NewPermanent(status.Error(codes.InvalidArgument, "spaceauth: invalid publisher identity"))
	}
	for i := 0; i < td.ResourceSpans().Len(); i++ {
		resource := td.ResourceSpans().At(i)
		attrs := resource.Resource().Attributes()
		if !uniqueKeys(attrs) || text(attrs, "service.name") != "agentlens" {
			return consumererror.NewPermanent(status.Error(codes.InvalidArgument, "spaceauth: invalid publisher resource"))
		}
		for j := 0; j < resource.ScopeSpans().Len(); j++ {
			spans := resource.ScopeSpans().At(j).Spans()
			for k := 0; k < spans.Len(); k++ {
				if !validOutput(spans.At(k), claims) {
					return consumererror.NewPermanent(status.Error(codes.InvalidArgument, "spaceauth: invalid diagnosis output"))
				}
			}
		}
	}
	return nil
}

func validScopeID(value string) bool {
	return len(value) <= 255 && strings.TrimSpace(value) != ""
}

// OTLP wire data can contain duplicate keys. A first-match lookup and the
// provider's flattened representation must never disagree on an output.
func uniqueKeys(attrs pcommon.Map) bool {
	keys := make(map[string]struct{}, attrs.Len())
	attrs.Range(func(key string, _ pcommon.Value) bool {
		if _, duplicate := keys[key]; duplicate {
			return false
		}
		keys[key] = struct{}{}
		return true
	})
	return len(keys) == attrs.Len()
}

func text(attrs pcommon.Map, key string) string {
	if value, ok := attrs.Get(key); ok && value.Type() == pcommon.ValueTypeStr {
		return value.Str()
	}
	return ""
}

func validOutput(span ptrace.Span, claims *ingestidentity.Claims) bool {
	attrs := span.Attributes()
	if span.TraceID().IsEmpty() || span.SpanID().IsEmpty() || !span.ParentSpanID().IsEmpty() || !uniqueKeys(attrs) {
		return false
	}
	if service, ok := attrs.Get("service.name"); ok && service.Str() != "agentlens" {
		return false
	}
	for _, key := range []string{"job_uuid", "task_uuid", "record.body"} {
		if strings.TrimSpace(text(attrs, key)) == "" {
			return false
		}
	}
	if attempt, ok := attrs.Get("attempt"); !ok || attempt.Type() != pcommon.ValueTypeInt || attempt.Int() < 0 {
		return false
	}
	if refs, ok := attrs.Get(ingestidentity.EvidenceSourceRefsKey); ok {
		var recordTarget string
		if span.Name() == "diagnosis_record" {
			recordTarget = text(attrs, "target_id")
		}
		if !validReferences(refs.Str(), claims, recordTarget) {
			return false
		}
	}
	switch span.Name() {
	case "diagnosis_record":
		return text(attrs, "target_type") == "trace" && strings.TrimSpace(text(attrs, "target_id")) != "" &&
			strings.TrimSpace(text(attrs, "uuid")) != ""
	case "task_stats":
		switch text(attrs, "status") {
		case "succeeded", "failed", "canceled":
		default:
			return false
		}
		owner, ok := attrs.Get("owner_id")
		if !ok || owner.Type() != pcommon.ValueTypeStr {
			return false
		}
		scope := text(attrs, "stats_scope")
		return (scope == "global" && owner.Str() == "") || (scope == "owner" && strings.TrimSpace(owner.Str()) != "")
	default:
		return false
	}
}

var lowerHexID = regexp.MustCompile(`^[0-9a-f]{32}$`)

func validReferences(raw string, claims *ingestidentity.Claims, recordTarget string) bool {
	// Enforce the provider's count limit before materializing a large list.
	dec := json.NewDecoder(strings.NewReader(raw))
	if token, err := dec.Token(); err != nil || token != json.Delim('[') {
		return false
	}
	const zero = "00000000000000000000000000000000"
	for i := 0; dec.More(); i++ {
		var ref struct {
			Org    string `json:"org_id"`
			Space  string `json:"space_id"`
			Agent  string `json:"agent_id"`
			Trace  string `json:"trace_id"`
			Source string `json:"source_id"`
		}
		if i >= 1000 || dec.Decode(&ref) != nil {
			return false
		}
		// A detail refers to its target trace. Statistics can link samples
		// from multiple traces in the same Space.
		if recordTarget != "" && (i != 0 || ref.Trace != recordTarget) {
			return false
		}
		if ref.Org != claims.OrgID || ref.Space != claims.SpaceID || !validScopeID(ref.Agent) ||
			!lowerHexID.MatchString(ref.Trace) || ref.Trace == zero || !lowerHexID.MatchString(ref.Source) || ref.Source == zero {
			return false
		}
	}
	if token, err := dec.Token(); err != nil || token != json.Delim(']') {
		return false
	}
	_, err := dec.Token()
	return err == io.EOF
}
