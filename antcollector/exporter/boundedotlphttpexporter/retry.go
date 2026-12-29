package boundedotlphttpexporter

import (
	"errors"
	"os"
	"strings"

	"go.opentelemetry.io/collector/pdata/pcommon"
	"go.opentelemetry.io/collector/pdata/plog"
	"go.opentelemetry.io/collector/pdata/ptrace"
	"go.uber.org/zap"
)

// TraceRetryIsolationEnabled reports the original per-Trace grouping switch.
// Validate both switches here so invalid combinations fail on gateway startup.
func TraceRetryIsolationEnabled() (bool, error) {
	enabled, _, err := retryPolicy()
	return enabled, err
}

func retryPolicy() (bool, bool, error) {
	split, err := retrySetting("SIGNOZ_AIVISION_TRACE_RETRY_ENABLED")
	if err != nil {
		return false, false, err
	}
	isolate, err := retrySetting("SIGNOZ_AIVISION_TRACE_RETRY_ISOLATION_ENABLED")
	if err != nil {
		return false, false, err
	}
	if isolate && !split {
		return false, false, errors.New("SIGNOZ_AIVISION_TRACE_RETRY_ISOLATION_ENABLED requires SIGNOZ_AIVISION_TRACE_RETRY_ENABLED=true")
	}
	return split, isolate, nil
}

func retrySetting(name string) (bool, error) {
	switch strings.TrimSpace(os.Getenv(name)) {
	case "", "false":
		return false, nil
	case "true":
		return true, nil
	default:
		return false, errors.New(name + " must be true or false")
	}
}

// One entry per record, in first-seen Trace order. Queueing a group only
// visits its entries, never rescans the input for every Trace ID.
type retryPosition struct{ resource, scope, item int }
type retryPlan struct {
	index     map[pcommon.TraceID]int
	groups    [][]retryPosition
	remaining int
}

// Count repeated resource/scope metadata across all queued copies. This
// is an expansion budget, not an input limit. A single shared wrapper can
// otherwise be duplicated thousands of times by a small record batch.
const retryHeaderBudget = 8 << 20

func newRetryPlan(remaining int) retryPlan {
	return retryPlan{index: make(map[pcommon.TraceID]int), remaining: remaining}
}

type retryHeader struct {
	seen  bool
	bytes int
}

// Measure a shared header once, on first duplication. Use protobuf size
// regardless of downstream encoding, and account for fixed wrapper costs.
func (p *retryPlan) charge(h *retryHeader, size func() int) bool {
	if !h.seen {
		h.seen = true
		return true
	}
	if h.bytes == 0 {
		h.bytes = 128 + size()
	}
	p.remaining -= h.bytes
	return p.remaining >= 0
}

func (p *retryPlan) add(id pcommon.TraceID, pos retryPosition, res, scope *retryHeader, resSize, scopeSize func() int) bool {
	n, ok := p.index[id]
	if !ok {
		n = len(p.groups)
		p.index[id] = n
		p.groups = append(p.groups, nil)
	}
	group := p.groups[n]
	newResource := len(group) == 0 || group[len(group)-1].resource != pos.resource
	if newResource && !p.charge(res, resSize) {
		return false
	}
	if (newResource || group[len(group)-1].scope != pos.scope) && !p.charge(scope, scopeSize) {
		return false
	}
	p.groups[n] = append(group, pos)
	return true
}

func retryResourceBytes(res pcommon.Resource, schema string) func() int {
	return func() int {
		data := ptrace.NewTraces()
		resource := data.ResourceSpans().AppendEmpty()
		res.CopyTo(resource.Resource())
		resource.SetSchemaUrl(schema)
		return (&ptrace.ProtoMarshaler{}).TracesSize(data)
	}
}

func retryScopeBytes(scope pcommon.InstrumentationScope, schema string) func() int {
	return func() int {
		data := ptrace.NewTraces()
		ss := data.ResourceSpans().AppendEmpty().ScopeSpans().AppendEmpty()
		scope.CopyTo(ss.Scope())
		ss.SetSchemaUrl(schema)
		return (&ptrace.ProtoMarshaler{}).TracesSize(data)
	}
}

func retryFallback(logger *zap.Logger, reason string) {
	if logger != nil {
		logger.Warn("Retaining scoped OTLP retry batch", zap.String("reason", reason))
	}
}

func retryScope(attrs pcommon.Map) bool {
	s := resourceScope(attrs)
	return s.space != "" && s.agent != ""
}

// The existing scope split happens first. A missing Trace ID is an unknown
// group, never inferred from signal attributes. Preserve the complete batch
// if splitting would change a missing Span ID's index-based legacy identity.
func traceRetryGroups(td ptrace.Traces, remaining *int, logger *zap.Logger) [][]retryPosition {
	resources := td.ResourceSpans()
	if resources.Len() == 0 || !retryScope(resources.At(0).Resource().Attributes()) {
		return nil
	}
	plan := newRetryPlan(*remaining)
	for i := 0; i < resources.Len(); i++ {
		r := resources.At(i)
		var res retryHeader
		resSize := retryResourceBytes(r.Resource(), r.SchemaUrl())
		for j := 0; j < r.ScopeSpans().Len(); j++ {
			ss := r.ScopeSpans().At(j)
			var scope retryHeader
			scopeSize := retryScopeBytes(ss.Scope(), ss.SchemaUrl())
			spans := ss.Spans()
			mixed := false
			for k := 0; k < spans.Len(); k++ {
				sp := spans.At(k)
				mixed = mixed || sp.TraceID() != spans.At(0).TraceID()
				if mixed && sp.SpanID().IsEmpty() {
					retryFallback(logger, "missing_span_id")
					return nil
				}
				if !plan.add(sp.TraceID(), retryPosition{i, j, k}, &res, &scope, resSize, scopeSize) {
					retryFallback(logger, "shared_header_budget")
					return nil
				}
			}
		}
	}
	*remaining = plan.remaining
	return plan.groups
}

// Native logs are keyed by the first non-empty explicit UID (truncated
// to 255 runes) even across Trace IDs. Reordering versions of that key
// across queue consumers could undo a correction. Other logs include the
// Trace ID in their fallback key. Avoid rendering nested UID values.
func retryLogUID(attrs pcommon.Map) (string, bool) {
	for _, key := range []string{"log.record.uid", "event.id"} {
		v, ok := attrs.Get(key)
		if !ok {
			continue
		}
		switch v.Type() {
		case pcommon.ValueTypeMap, pcommon.ValueTypeSlice, pcommon.ValueTypeBytes:
			return "", false
		}
		id := v.AsString()
		if id == "" {
			continue
		}
		count := 0
		for i := range id {
			if count == 255 {
				return id[:i], true
			}
			count++
		}
		return id, true
	}
	return "", true
}

func logRetryGroups(ld plog.Logs, remaining *int, logger *zap.Logger) [][]retryPosition {
	resources := ld.ResourceLogs()
	if resources.Len() == 0 || !retryScope(resources.At(0).Resource().Attributes()) {
		return nil
	}
	plan := newRetryPlan(*remaining)
	uids := make(map[string]pcommon.TraceID)
	for i := 0; i < resources.Len(); i++ {
		r := resources.At(i)
		var res retryHeader
		resSize := retryResourceBytes(r.Resource(), r.SchemaUrl())
		for j := 0; j < r.ScopeLogs().Len(); j++ {
			sl := r.ScopeLogs().At(j)
			var scope retryHeader
			scopeSize := retryScopeBytes(sl.Scope(), sl.SchemaUrl())
			records := sl.LogRecords()
			for k := 0; k < records.Len(); k++ {
				record := records.At(k)
				id := record.TraceID()
				uid, valid := retryLogUID(record.Attributes())
				if !valid {
					retryFallback(logger, "unproven_log_uid")
					return nil
				}
				if uid != "" {
					if prior, seen := uids[uid]; seen && prior != id {
						retryFallback(logger, "shared_log_uid")
						return nil
					}
					uids[uid] = id
				}
				if !plan.add(id, retryPosition{i, j, k}, &res, &scope, resSize, scopeSize) {
					retryFallback(logger, "shared_header_budget")
					return nil
				}
			}
		}
	}
	*remaining = plan.remaining
	return plan.groups
}

func traceRetryPart(td ptrace.Traces, positions []retryPosition) ptrace.Traces {
	out := ptrace.NewTraces()
	var dst ptrace.ResourceSpans
	var scope ptrace.ScopeSpans
	for i, pos := range positions {
		r := td.ResourceSpans().At(pos.resource)
		ss := r.ScopeSpans().At(pos.scope)
		changed := i == 0 || positions[i-1].resource != pos.resource
		if changed {
			dst = out.ResourceSpans().AppendEmpty()
			r.Resource().CopyTo(dst.Resource())
			dst.SetSchemaUrl(r.SchemaUrl())
		}
		if changed || positions[i-1].scope != pos.scope {
			scope = dst.ScopeSpans().AppendEmpty()
			ss.Scope().CopyTo(scope.Scope())
			scope.SetSchemaUrl(ss.SchemaUrl())
		}
		ss.Spans().At(pos.item).CopyTo(scope.Spans().AppendEmpty())
	}
	return out
}

func logRetryPart(ld plog.Logs, positions []retryPosition) plog.Logs {
	out := plog.NewLogs()
	var dst plog.ResourceLogs
	var scope plog.ScopeLogs
	for i, pos := range positions {
		r := ld.ResourceLogs().At(pos.resource)
		sl := r.ScopeLogs().At(pos.scope)
		changed := i == 0 || positions[i-1].resource != pos.resource
		if changed {
			dst = out.ResourceLogs().AppendEmpty()
			r.Resource().CopyTo(dst.Resource())
			dst.SetSchemaUrl(r.SchemaUrl())
		}
		if changed || positions[i-1].scope != pos.scope {
			scope = dst.ScopeLogs().AppendEmpty()
			sl.Scope().CopyTo(scope.Scope())
			scope.SetSchemaUrl(sl.SchemaUrl())
		}
		sl.LogRecords().At(pos.item).CopyTo(scope.LogRecords().AppendEmpty())
	}
	return out
}
