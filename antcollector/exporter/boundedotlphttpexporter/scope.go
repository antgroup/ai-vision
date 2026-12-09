package boundedotlphttpexporter

import (
	"go.opentelemetry.io/collector/pdata/pcommon"
	"go.opentelemetry.io/collector/pdata/plog"
	"go.opentelemetry.io/collector/pdata/ptrace"

	"aivision/collector/pkg/ingestidentity"
)

type ingestScope struct {
	org, space, agent string
}

func scopeAttribute(attrs pcommon.Map, name string) string {
	if value, ok := attrs.Get(name); ok && value.Type() == pcommon.ValueTypeStr {
		return value.Str()
	}
	return ""
}

func resourceScope(attrs pcommon.Map) ingestScope {
	// These resource attributes are stamped by spaceauth before batching.
	// Never group on the client-provided signal attributes or labels.
	return ingestScope{
		org:   scopeAttribute(attrs, ingestidentity.TrustedOrgIDKey),
		space: scopeAttribute(attrs, ingestidentity.TrustedSpaceIDKey),
		agent: scopeAttribute(attrs, ingestidentity.TrustedAgentIDKey),
	}
}

// groupResourceIndices keeps request order within each scope and returns nil
// for the common single-scope case so large media payloads are not copied.
func groupResourceIndices(count int, attrsAt func(int) pcommon.Map) [][]int {
	if count < 2 {
		return nil
	}
	indices := make(map[ingestScope]int)
	var groups [][]int
	for i := 0; i < count; i++ {
		scope := resourceScope(attrsAt(i))
		group, ok := indices[scope]
		if !ok {
			group = len(groups)
			indices[scope] = group
			groups = append(groups, nil)
		}
		groups[group] = append(groups[group], i)
	}
	if len(groups) == 1 {
		return nil
	}
	return groups
}

func tracesByScope(traces ptrace.Traces) []ptrace.Traces {
	resources := traces.ResourceSpans()
	groups := groupResourceIndices(resources.Len(), func(i int) pcommon.Map {
		return resources.At(i).Resource().Attributes()
	})
	if len(groups) == 0 {
		return []ptrace.Traces{traces}
	}
	parts := make([]ptrace.Traces, 0, len(groups))
	for _, indices := range groups {
		part := ptrace.NewTraces()
		for _, i := range indices {
			resources.At(i).CopyTo(part.ResourceSpans().AppendEmpty())
		}
		parts = append(parts, part)
	}
	return parts
}

func logsByScope(logs plog.Logs) []plog.Logs {
	resources := logs.ResourceLogs()
	groups := groupResourceIndices(resources.Len(), func(i int) pcommon.Map {
		return resources.At(i).Resource().Attributes()
	})
	if len(groups) == 0 {
		return []plog.Logs{logs}
	}
	parts := make([]plog.Logs, 0, len(groups))
	for _, indices := range groups {
		part := plog.NewLogs()
		for _, i := range indices {
			resources.At(i).CopyTo(part.ResourceLogs().AppendEmpty())
		}
		parts = append(parts, part)
	}
	return parts
}
