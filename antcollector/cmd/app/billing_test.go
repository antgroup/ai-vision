package main

import (
	"context"
	"reflect"
	"testing"

	"go.opentelemetry.io/collector/component"
	"go.opentelemetry.io/collector/consumer"
	"go.opentelemetry.io/collector/pdata/ptrace"
	"go.opentelemetry.io/collector/processor"
)

func TestGatewayModelBilling(t *testing.T) {
	const (
		baiduURL  = "https://qianfan.baidubce.com/v2/tokenplan/personal/chat/completions"
		glmPath   = "/api/coding/paas/v4/chat/completions"
		operation = "gen_ai.operation.name"
		provider  = "gen_ai.provider.name"
		mode      = "aivision.billing.mode"
		sources   = "aivision.normalization.sources"
	)
	cases := []struct {
		name    string
		attrs   map[string]any
		changes map[string]any
	}{
		{"Baidu Langfuse generation", map[string]any{"langfuse.observation.type": "GENERATION", "url.full": baiduURL}, map[string]any{mode: "subscription", provider: "baidu"}},
		{"Baidu OTLP chat", map[string]any{operation: "chat", "url.full": baiduURL}, map[string]any{mode: "subscription", provider: "baidu"}},
		{"Baidu Anthropic legacy URL", map[string]any{operation: "chat", "http.url": "https://qianfan.baidubce.com/anthropic/tokenplan/personal/v1/messages"}, map[string]any{mode: "subscription", provider: "baidu"}},
		{"GLM domestic split endpoint", map[string]any{operation: "chat", "server.address": "open.bigmodel.cn", "url.path": glmPath, "server.port": int64(443)}, map[string]any{mode: "subscription", provider: "zhipuai"}},
		{"GLM international endpoint", map[string]any{operation: "chat", "url.full": "https://api.z.ai" + glmPath}, map[string]any{mode: "subscription", provider: "zai"}},
		{"generate content on subscription endpoint", map[string]any{operation: "generate_content", "url.full": baiduURL}, map[string]any{mode: "subscription", provider: "baidu"}},
		{"image generation preserves explicit provider and paygo evidence", map[string]any{operation: "image_generation", "url.full": baiduURL, provider: "supplier-a", mode: "pay_as_you_go", "aivision.billing.usage": `{"images":2}`}, nil},
		{"video generation on known subscription endpoint", map[string]any{operation: "video_generation", "url.full": baiduURL}, map[string]any{mode: "subscription", provider: "baidu"}},
		{"realtime inference on subscription endpoint", map[string]any{operation: "realtime_inference", "url.full": baiduURL}, map[string]any{mode: "subscription", provider: "baidu"}},
		{"generic compatibility kind does not override model operation", map[string]any{operation: "generate_content", "gen_ai.span.kind": "CHAIN", "url.full": baiduURL}, map[string]any{mode: "subscription", provider: "baidu"}},
		{"reported tool overrides JSON-derived operation", map[string]any{operation: "generate_content", "langfuse.observation.type": "TOOL", "url.full": baiduURL, sources: `{"gen_ai.operation.name":"span.name"}`}, nil},
		{"reported chain overrides map-derived operation and later compatibility kind", map[string]any{operation: "generate_content", "gen_ai.span.kind": "CHAIN", "openinference.span.kind": "LLM", "url.full": baiduURL, sources: map[string]any{operation: "span.name"}}, nil},
		{"reported LLM confirms derived realtime inference", map[string]any{operation: "realtime_inference", "openinference.span.kind": "LLM", "url.full": baiduURL, sources: map[string]any{operation: "span.name"}}, map[string]any{mode: "subscription", provider: "baidu"}},
		{"legacy Langfuse generation keeps derived chat and endpoint inference", map[string]any{operation: "chat", "langfuse.observation.type": "GENERATION", "url.full": baiduURL, sources: `{"gen_ai.operation.name":"langfuse.observation.type"}`}, map[string]any{mode: "subscription", provider: "baidu"}},
		{"derived operation applies without a reported type", map[string]any{operation: "generate_content", "url.full": baiduURL, sources: `{"gen_ai.operation.name":"span.name"}`}, map[string]any{mode: "subscription", provider: "baidu"}},
		{"unrelated provenance leaves operation explicit", map[string]any{operation: "realtime_inference", "openinference.span.kind": "TOOL", "url.full": baiduURL, sources: `{"gen_ai.request.model":"span.name"}`}, map[string]any{mode: "subscription", provider: "baidu"}},
		{"unusable provenance leaves operation explicit", map[string]any{operation: "generate_content", "gen_ai.span.kind": "CHAIN", "url.full": baiduURL, sources: `["gen_ai.operation.name"]`}, map[string]any{mode: "subscription", provider: "baidu"}},
		{"realtime inference preserves explicit billing mode", map[string]any{operation: "realtime_inference", "openinference.span.kind": "LLM", mode: "pay_as_you_go", "url.full": baiduURL}, map[string]any{provider: "baidu"}},
		{"generate content on unknown endpoint", map[string]any{operation: "generate_content", "url.full": "https://models.example/v1/generate"}, nil},
		{"unknown provider explicit subscription", map[string]any{operation: "chat", mode: "subscription", provider: "my-company", "url.full": "https://models.example/v1/chat/completions"}, nil},
		{"explicit pay as you go survives", map[string]any{operation: "chat", mode: "pay_as_you_go", provider: "my-company", "url.full": baiduURL}, nil},
		{"explicit provider survives endpoint inference", map[string]any{operation: "chat", provider: "my-company", "url.full": baiduURL}, map[string]any{mode: "subscription"}},
		{"weak Langfuse model prefix replaced", map[string]any{operation: "chat", provider: "deepseek", "url.full": baiduURL, sources: `{"gen_ai.provider.name":"model_prefix_inference","gen_ai.request.model":"langfuse.observation.model.name"}`}, map[string]any{mode: "subscription", provider: "baidu", sources: `{"gen_ai.request.model":"langfuse.observation.model.name"}`}},
		{"JSON inferred provider replaced for generate content", map[string]any{operation: "generate_content", provider: "deepseek", "url.full": baiduURL, sources: `{"gen_ai.provider.name":"model_prefix_inference","gen_ai.request.model":"span.name"}`}, map[string]any{mode: "subscription", provider: "baidu", sources: `{"gen_ai.request.model":"span.name"}`}},
		{"native map inferred provider replaced for generate content", map[string]any{operation: "generate_content", provider: "deepseek", "url.full": baiduURL, sources: map[string]any{provider: "model_prefix_inference", "gen_ai.request.model": "span.name"}}, map[string]any{mode: "subscription", provider: "baidu", sources: map[string]any{"gen_ai.request.model": "span.name"}}},
		{"empty native provenance is removed after provider correction", map[string]any{operation: "realtime_inference", provider: "deepseek", "url.full": baiduURL, sources: map[string]any{provider: "model_prefix_inference"}}, map[string]any{mode: "subscription", provider: "baidu", sources: nil}},
		{"stale provenance is removed when the missing provider is filled", map[string]any{operation: "generate_content", "url.full": baiduURL, sources: map[string]any{provider: "model_prefix_inference"}}, map[string]any{mode: "subscription", provider: "baidu", sources: nil}},
		{"native provenance without inferred provider keeps explicit provider", map[string]any{operation: "generate_content", provider: "my-company", "url.full": baiduURL, sources: map[string]any{"gen_ai.request.model": "span.name"}}, map[string]any{mode: "subscription"}},
		{"native provenance on other endpoint stays intact", map[string]any{operation: "generate_content", provider: "deepseek", "url.full": "https://models.example/v1/generate", sources: map[string]any{provider: "model_prefix_inference"}}, nil},
		{"pay as you go on same GLM host", map[string]any{operation: "chat", "url.full": "https://api.z.ai/api/paas/v4/chat/completions"}, nil},
		{"shared GLM Responses route", map[string]any{operation: "chat", "url.full": "https://api.z.ai/api/v1/responses"}, nil},
		{"provider hostname alone", map[string]any{operation: "chat", "server.address": "qianfan.baidubce.com"}, nil},
		{"endpoint on non-model span", map[string]any{operation: "invoke_agent", "url.full": baiduURL}, nil},
		{"lookalike host", map[string]any{operation: "chat", "url.full": "https://qianfan.baidubce.com.example/v2/tokenplan/personal/chat/completions"}, nil},
		{"lookalike path", map[string]any{operation: "chat", "url.full": "https://qianfan.baidubce.com/v2/tokenplan/personal-preview/chat/completions"}, nil},
		{"endpoint in URL userinfo", map[string]any{operation: "chat", "url.full": "https://qianfan.baidubce.com@elsewhere.example/v2/tokenplan/personal/chat/completions"}, nil},
		{"contradictory split endpoint", map[string]any{operation: "chat", "url.full": "https://api.z.ai/api/paas/v4/chat/completions", "server.address": "api.z.ai", "url.path": glmPath}, nil},
	}
	factories, err := components()
	if err != nil {
		t.Fatal(err)
	}
	processorType := component.MustNewType("modelbilling")
	factory := factories.Processors[processorType]
	if factory == nil {
		t.Fatal("gateway does not register modelbilling")
	}
	ctx := context.Background()
	var forwarded ptrace.Traces
	sink, err := consumer.NewTraces(func(_ context.Context, td ptrace.Traces) error {
		forwarded = td
		return nil
	})
	if err != nil {
		t.Fatal(err)
	}
	p, err := factory.CreateTracesProcessor(ctx, processor.CreateSettings{ID: component.NewID(processorType)}, factory.CreateDefaultConfig(), sink)
	if err != nil {
		t.Fatal(err)
	}
	input := ptrace.NewTraces()
	spans := input.ResourceSpans().AppendEmpty().ScopeSpans().AppendEmpty().Spans()
	for _, tc := range cases {
		span := spans.AppendEmpty()
		span.SetName(tc.name)
		if err := span.Attributes().FromRaw(tc.attrs); err != nil {
			t.Fatal(err)
		}
		span.Attributes().PutInt("gen_ai.usage.input_tokens", 218)
		span.Attributes().PutStr("gen_ai.request.model", "test-model")
	}
	if err := p.ConsumeTraces(ctx, input); err != nil {
		t.Fatal(err)
	}
	gotSpans := forwarded.ResourceSpans().At(0).ScopeSpans().At(0).Spans()
	if gotSpans.Len() != len(cases) {
		t.Fatalf("forwarded %d spans, want %d", gotSpans.Len(), len(cases))
	}
	for i, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			want := map[string]any{"gen_ai.usage.input_tokens": int64(218), "gen_ai.request.model": "test-model"}
			for k, v := range tc.attrs {
				want[k] = v
			}
			for k, v := range tc.changes {
				if v == nil {
					delete(want, k)
				} else {
					want[k] = v
				}
			}
			if got := gotSpans.At(i).Attributes().AsRaw(); !reflect.DeepEqual(got, want) {
				t.Fatalf("attributes = %#v, want %#v", got, want)
			}
		})
	}
}
