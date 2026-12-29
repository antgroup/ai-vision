package boundedotlphttpexporter

import (
	"errors"
	"os"
	"strconv"
	"strings"

	"go.opentelemetry.io/collector/pdata/pcommon"
	"go.opentelemetry.io/collector/pdata/ptrace"
)

const w1MaxBytes = 4 << 20

// TraceWriteIsolationEnabled selects the same request boundary in the Trace
// processor and exporter. A bad flag must not silently revert either side.
func TraceWriteIsolationEnabled() (bool, error) {
	value := strings.TrimSpace(os.Getenv("SIGNOZ_AIVISION_TRACE_W1_ENABLED"))
	if value == "" {
		return false, nil
	}
	enabled, err := strconv.ParseBool(value)
	if err != nil {
		return false, errors.New("SIGNOZ_AIVISION_TRACE_W1_ENABLED must be a boolean")
	}
	return enabled, nil
}

// These counts cover the native protobuf preflight, including nested
// KeyValueList and ArrayValue wrappers. Count one field per possible scalar
// in this pinned pdata version to conservatively bound wire-walk work.
type w1Budget struct {
	keys, nodes, events, links, fields int
}

func (b *w1Budget) attributes(attrs pcommon.Map, depth int) bool {
	b.keys += attrs.Len()
	b.fields += attrs.Len() * 3 // repeated tag, key, value
	if b.keys > 32768 {
		return false
	}
	valid := true
	attrs.Range(func(_ string, value pcommon.Value) bool {
		valid = b.value(value, depth)
		return valid
	})
	return valid
}

func (b *w1Budget) value(value pcommon.Value, depth int) bool {
	b.nodes++
	b.fields++
	if b.nodes > 65536 || depth > 32 {
		return false
	}
	switch value.Type() {
	case pcommon.ValueTypeMap:
		b.nodes++
		return b.nodes <= 65536 && b.attributes(value.Map(), depth+1)
	case pcommon.ValueTypeSlice:
		b.nodes++
		values := value.Slice()
		b.fields += values.Len()
		if b.nodes+values.Len() > 65536 {
			return false
		}
		for i := 0; i < values.Len(); i++ {
			if !b.value(values.At(i), depth+1) {
				return false
			}
		}
	}
	return true
}

func fitsW1(td ptrace.Traces, maxBytes int) bool {
	resources := td.ResourceSpans()
	if resources.Len() > 128 || td.SpanCount() > 256 {
		return false
	}
	var budget w1Budget
	scopeCount := 0
	for i := 0; i < resources.Len(); i++ {
		rs := resources.At(i)
		scopes := rs.ScopeSpans()
		scopeCount += scopes.Len()
		budget.fields += 4 + scopes.Len()*6
		if scopeCount > 256 || !budget.attributes(rs.Resource().Attributes(), 1) {
			return false
		}
		for j := 0; j < scopes.Len(); j++ {
			ss := scopes.At(j)
			if !budget.attributes(ss.Scope().Attributes(), 1) {
				return false
			}
			spans := ss.Spans()
			for k := 0; k < spans.Len(); k++ {
				span := spans.At(k)
				events, links := span.Events(), span.Links()
				budget.events += events.Len()
				budget.links += links.Len()
				// Include the enclosing Span tag and nested Status fields.
				budget.fields += 20 + 4*events.Len() + 6*links.Len()
				if budget.events > 8192 || budget.links > 8192 || !budget.attributes(span.Attributes(), 1) {
					return false
				}
				for n := 0; n < events.Len(); n++ {
					if !budget.attributes(events.At(n).Attributes(), 1) {
						return false
					}
				}
				for n := 0; n < links.Len(); n++ {
					if !budget.attributes(links.At(n).Attributes(), 1) {
						return false
					}
				}
			}
		}
	}
	return budget.fields <= 262144 && (&ptrace.ProtoMarshaler{}).TracesSize(td) <= maxBytes
}

// Keep all versions of an identity in one native request. Only SigNoz can
// compare normalized versions. If a single identity cannot fit, reject the
// entire set rather than letting queue scheduling pick a winning version.
func splitW1(td ptrace.Traces, maxBytes int) (ptrace.Traces, ptrace.Traces, int) {
	if td.SpanCount() < 2 {
		return ptrace.NewTraces(), ptrace.NewTraces(), td.SpanCount()
	}
	type identity struct {
		trace pcommon.TraceID
		span  pcommon.SpanID
	}
	ids := make(map[identity]int)
	drop := make(map[int]bool)
	partition := make([]int, 0, td.SpanCount())
	count := 0
	resources := td.ResourceSpans()
	for i := 0; i < resources.Len(); i++ {
		// Probe each shared wrapper with one empty Span before splitting it.
		// A single unexportable resource may be referenced thousands of times.
		rs := resources.At(i)
		probe := ptrace.NewTraces()
		header := probe.ResourceSpans().AppendEmpty()
		rs.Resource().CopyTo(header.Resource())
		header.SetSchemaUrl(rs.SchemaUrl())
		scope := header.ScopeSpans().AppendEmpty()
		scope.Spans().AppendEmpty()
		resourceFits := fitsW1(probe, maxBytes)
		scopes := rs.ScopeSpans()
		for j := 0; j < scopes.Len(); j++ {
			ss := scopes.At(j)
			scopeFits := false
			if resourceFits {
				ss.Scope().CopyTo(scope.Scope())
				scope.SetSchemaUrl(ss.SchemaUrl())
				scopeFits = fitsW1(probe, maxBytes)
			}
			spans := ss.Spans()
			for k := 0; k < spans.Len(); k++ {
				span := spans.At(k)
				key := identity{span.TraceID(), span.SpanID()}
				index, found := ids[key]
				if !found {
					index = count
					count++
					if !key.trace.IsEmpty() && !key.span.IsEmpty() {
						ids[key] = index
					}
				}
				partition = append(partition, index)
				if !scopeFits {
					drop[index] = true
				}
			}
		}
	}
	if count < 2 || len(drop) == count {
		return ptrace.NewTraces(), ptrace.NewTraces(), len(partition)
	}
	if len(drop) != 0 {
		live := selectSpans(td, func(i int) bool { return !drop[partition[i]] })
		return live, ptrace.NewTraces(), len(partition) - live.SpanCount()
	}
	left := selectSpans(td, func(i int) bool { return partition[i] < count/2 })
	right := selectSpans(td, func(i int) bool { return partition[i] >= count/2 })
	return left, right, 0
}
