package main

import (
	"context"
	"go.opentelemetry.io/collector/component"
	"go.opentelemetry.io/collector/consumer"
	"go.opentelemetry.io/collector/pdata/ptrace"
	"go.opentelemetry.io/collector/processor"
	"testing"
)

func TestIsolatedGatewayPreservesTraceRequests(t *testing.T) {
	const flag = "SIGNOZ_AIVISION_TRACE_W1_ENABLED"
	t.Setenv(flag, "incorrect")
	if _, err := components(); err == nil {
		t.Fatal("unexpected fallback for an invalid write policy")
	}
	t.Setenv(flag, "true")
	factories, err := components()
	if err != nil {
		t.Fatal(err)
	}
	kind := component.MustNewType("batch")
	factory := factories.Processors[kind]
	var received []string
	sink, err := consumer.NewTraces(func(_ context.Context, td ptrace.Traces) error {
		if td.SpanCount() != 1 {
			t.Fatalf("combined %d spans", td.SpanCount())
		}
		received = append(received, td.ResourceSpans().At(0).ScopeSpans().At(0).Spans().At(0).Name())
		return nil
	})
	if err != nil {
		t.Fatal(err)
	}
	ctx := context.Background()
	p, err := factory.CreateTracesProcessor(ctx, processor.CreateSettings{ID: component.NewID(kind)}, factory.CreateDefaultConfig(), sink)
	if err != nil {
		t.Fatal(err)
	}
	if err := p.Start(ctx, nil); err != nil {
		t.Fatal(err)
	}
	defer p.Shutdown(ctx)
	for i, name := range []string{"original", "correction"} {
		td := ptrace.NewTraces()
		td.ResourceSpans().AppendEmpty().ScopeSpans().AppendEmpty().Spans().AppendEmpty().SetName(name)
		if err := p.ConsumeTraces(ctx, td); err != nil {
			t.Fatal(err)
		}
		if len(received) != i+1 || received[i] != name {
			t.Fatalf("forwarded %v after %q", received, name)
		}
	}
}

func TestInvalidTraceRetryPolicyFailsGatewayStartup(t *testing.T) {
	t.Setenv("SIGNOZ_AIVISION_TRACE_RETRY_ENABLED", "accidental")
	if _, err := components(); err == nil {
		t.Fatal("unexpected fallback for invalid retry policy")
	}
}

func TestInvalidRetryIsolationFailsGatewayStartup(t *testing.T) {
	for _, pair := range [][2]string{{"false", "true"}, {"true", "invalid"}} {
		t.Setenv("SIGNOZ_AIVISION_TRACE_RETRY_ENABLED", pair[0])
		t.Setenv("SIGNOZ_AIVISION_TRACE_RETRY_ISOLATION_ENABLED", pair[1])
		if _, err := components(); err == nil {
			t.Fatalf("accepted split=%s, isolation=%s", pair[0], pair[1])
		}
	}
}
