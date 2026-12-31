import gzip
import json
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
)

from apps.core.trace_query.semantics.skill_recognition import trace_skill_tag_changes
from apps.core.views.langfuse_ingest import (
    _normalize_langfuse_span,
    normalize_langfuse_otlp_payload,
)
from apps.core.views.labs_skill import _scan_skill_window


def _make_span(name, attributes):
    request = ExportTraceServiceRequest()
    resource_spans = request.resource_spans.add()
    scope_spans = resource_spans.scope_spans.add()
    span = scope_spans.spans.add()
    span.trace_id = b"0123456789abcdef"
    span.span_id = b"01234567"
    span.name = name
    for key, value in attributes.items():
        item = span.attributes.add()
        item.key = key
        if isinstance(value, bool):
            item.value.bool_value = value
        elif isinstance(value, int):
            item.value.int_value = value
        else:
            item.value.string_value = str(value)
    return span


def _attr_dict(span):
    return {item.key: item.value for item in span.attributes}


class LangfuseNormalizeSpanMappingsTests(TestCase):
    """验证 _normalize_langfuse_span 补全的 5 个 gen_ai 映射。"""

    def test_authenticated_agent_product_stamps_storage_resource_for_plain_sdk(self):
        request = ExportTraceServiceRequest()
        for supplied in ([], ["Codex"], ["Codex", "forged-other-agent"]):
            resource_spans = request.resource_spans.add()
            for value in supplied:
                item = resource_spans.resource.attributes.add(key="ant.agent.product")
                item.value.string_value = value
            resource_spans.scope_spans.add().spans.add().name = "sdk-direct"
        normalized = normalize_langfuse_otlp_payload(
            request.SerializeToString(), None, agent_product="langfuse"
        )
        parsed = ExportTraceServiceRequest.FromString(normalized)
        for resource_spans in parsed.resource_spans:
            self.assertEqual(
                [
                    item.value.string_value
                    for item in resource_spans.resource.attributes
                    if item.key == "ant.agent.product"
                ],
                ["langfuse"],
            )

    def test_generation_does_not_duplicate_langfuse_io_into_genai_messages(self):
        raw_input = json.dumps(
            [
                {"role": "system", "content": "You are an expert."},
                {"role": "user", "content": "What is Langfuse?"},
            ]
        )
        raw_output = json.dumps(
            [{"role": "assistant", "content": "Langfuse is..."}]
        )
        span = _make_span(
            "Chat",
            {
                "langfuse.observation.type": "generation",
                "langfuse.observation.model.name": "gpt-4o",
                "langfuse.observation.input": raw_input,
                "langfuse.observation.output": raw_output,
            },
        )
        _normalize_langfuse_span(span)
        attrs = _attr_dict(span)
        self.assertNotIn("gen_ai.input.messages", attrs)
        self.assertNotIn("gen_ai.output.messages", attrs)
        self.assertEqual(attrs["langfuse.observation.input"].string_value, raw_input)
        self.assertEqual(attrs["langfuse.observation.output"].string_value, raw_output)
        self.assertEqual(attrs["gen_ai.request.model"].string_value, "gpt-4o")
        self.assertEqual(attrs["gen_ai.provider.name"].string_value, "openai")
        self.assertEqual(attrs["gen_ai.operation.name"].string_value, "chat")
        sources = json.loads(attrs["aivision.normalization.sources"].string_value)
        self.assertNotIn("gen_ai.input.messages", sources)
        self.assertNotIn("gen_ai.output.messages", sources)

    def test_generation_string_input_not_duplicated_and_explicit_genai_preserved(self):
        span = _make_span(
            "Chat",
            {
                "langfuse.observation.type": "generation",
                "langfuse.observation.input": "What is Langfuse?",
            },
        )
        _normalize_langfuse_span(span)
        attrs = _attr_dict(span)
        self.assertNotIn("gen_ai.input.messages", attrs)
        self.assertEqual(
            attrs["langfuse.observation.input"].string_value, "What is Langfuse?"
        )

        explicit_input = json.dumps([{"role": "user", "content": "Explicit OTel"}])
        explicit_output = json.dumps(
            [{"role": "assistant", "content": "Explicit Reply"}]
        )
        explicit_span = _make_span(
            "ChatExplicit",
            {
                "langfuse.observation.type": "generation",
                "gen_ai.input.messages": explicit_input,
                "gen_ai.output.messages": explicit_output,
                "langfuse.observation.input": "Langfuse raw",
                "langfuse.observation.output": "Langfuse reply",
            },
        )
        _normalize_langfuse_span(explicit_span)
        explicit_attrs = _attr_dict(explicit_span)
        self.assertEqual(
            explicit_attrs["gen_ai.input.messages"].string_value, explicit_input
        )
        self.assertEqual(
            explicit_attrs["gen_ai.output.messages"].string_value, explicit_output
        )
        self.assertEqual(
            explicit_attrs["langfuse.observation.input"].string_value, "Langfuse raw"
        )
        self.assertEqual(
            explicit_attrs["langfuse.observation.output"].string_value, "Langfuse reply"
        )

    def test_langfuse_generation_with_otel_events_does_not_overshadow_langfuse_io(self):
        raw_input = json.dumps(
            [
                {"role": "system", "content": "System instructions"},
                {"role": "user", "content": "Authoritative user prompt"},
            ]
        )
        raw_output = json.dumps(
            [{"role": "assistant", "content": "Authoritative assistant reply"}]
        )
        request = ExportTraceServiceRequest()
        scope = request.resource_spans.add().scope_spans.add()

        # 1. Langfuse generation span carrying OTel GenAI events must keep
        # langfuse.observation.input/output authoritative without lifting events.
        gen_span = scope.spans.add(
            name="ChatWithEvents",
            trace_id=b"0123456789abcdef",
            span_id=b"01234567",
            start_time_unix_nano=1780000000000000001,
            end_time_unix_nano=1780000000000000009,
        )
        for key, value in (
            ("langfuse.observation.type", "generation"),
            ("langfuse.observation.model.name", "gpt-4o"),
            ("langfuse.observation.input", raw_input),
            ("langfuse.observation.output", raw_output),
        ):
            gen_span.attributes.add(key=key).value.string_value = value
        for event_name, content in (
            ("gen_ai.system.message", "System instructions"),
            ("gen_ai.user.message", "Event user prompt"),
            ("gen_ai.choice", "Event choice text"),
        ):
            event = gen_span.events.add(name=event_name)
            event.attributes.add(key="content").value.string_value = content

        # 2. guardrails.* span carrying langfuse.observation.input must not
        # synthesize gen_ai.input.messages over it.
        gr_lf_span = scope.spans.add(
            name="guardrails.request",
            trace_id=b"0123456789abcdef",
            span_id=b"11234567",
        )
        gr_lf_span.attributes.add(key="langfuse.observation.input").value.string_value = (
            "Authoritative guardrails input"
        )
        gr_lf_event = gr_lf_span.events.add(name="guardrails.user_message")
        gr_lf_event.attributes.add(key="content").value.string_value = "Event input"

        # 3. Pure NeMo Guardrails spans (no langfuse.observation.input/output)
        # still lift events into gen_ai.input/output.messages.
        gr_pure_span = scope.spans.add(
            name="guardrails.request",
            trace_id=b"0123456789abcdef",
            span_id=b"21234567",
        )
        gr_pure_event = gr_pure_span.events.add(name="guardrails.user_message")
        gr_pure_event.attributes.add(key="content").value.string_value = "Guardrails Q"

        gr_llm_span = scope.spans.add(
            name="chat gpt-4o",
            trace_id=b"0123456789abcdef",
            span_id=b"31234567",
        )
        gr_llm_span.attributes.add(key="gen_ai.request.model").value.string_value = "gpt-4o"
        gr_llm_span.events.add(name="gen_ai.content.prompt").attributes.add(
            key="content"
        ).value.string_value = "Guardrails prompt"
        gr_llm_span.events.add(name="gen_ai.content.completion").attributes.add(
            key="content"
        ).value.string_value = "Guardrails completion"

        # 4. Explicit empty gen_ai.input/output.messages must not be overwritten.
        empty_explicit_span = scope.spans.add(
            name="chat empty",
            trace_id=b"0123456789abcdef",
            span_id=b"41234567",
        )
        for key, value in (
            ("gen_ai.request.model", "gpt-4o"),
            ("gen_ai.input.messages", ""),
            ("gen_ai.output.messages", ""),
        ):
            empty_explicit_span.attributes.add(key=key).value.string_value = value
        empty_explicit_span.events.add(name="gen_ai.content.prompt").attributes.add(
            key="content"
        ).value.string_value = "Should not overwrite input"
        empty_explicit_span.events.add(name="gen_ai.content.completion").attributes.add(
            key="content"
        ).value.string_value = "Should not overwrite output"

        normalized = normalize_langfuse_otlp_payload(
            request.SerializeToString(), None, agent_product="langfuse"
        )
        spans = ExportTraceServiceRequest.FromString(normalized).resource_spans[0].scope_spans[0].spans

        gen_attrs = _attr_dict(spans[0])
        self.assertNotIn("gen_ai.input.messages", gen_attrs)
        self.assertNotIn("gen_ai.output.messages", gen_attrs)
        self.assertEqual(gen_attrs["langfuse.observation.input"].string_value, raw_input)
        self.assertEqual(gen_attrs["langfuse.observation.output"].string_value, raw_output)

        from apps.core.trace_query.semantics.observations import project_observation

        projected = project_observation(
            {
                "trace_id": spans[0].trace_id.hex(),
                "span_id": spans[0].span_id.hex(),
                "name": spans[0].name,
                "start_time_unix_nano": spans[0].start_time_unix_nano,
                "end_time_unix_nano": spans[0].end_time_unix_nano,
                "attributes": {k: v.string_value for k, v in gen_attrs.items()},
            },
            project_id="space-1",
        )
        self.assertEqual(projected["input"], json.loads(raw_input))
        self.assertEqual(projected["output"], json.loads(raw_output))

        gr_lf_attrs = _attr_dict(spans[1])
        self.assertNotIn("gen_ai.input.messages", gr_lf_attrs)
        self.assertEqual(
            gr_lf_attrs["langfuse.observation.input"].string_value,
            "Authoritative guardrails input",
        )

        gr_pure_attrs = _attr_dict(spans[2])
        self.assertEqual(
            gr_pure_attrs["gen_ai.input.messages"].string_value,
            json.dumps([{"role": "user", "content": "Guardrails Q"}], ensure_ascii=False),
        )

        gr_llm_attrs = _attr_dict(spans[3])
        self.assertEqual(
            gr_llm_attrs["gen_ai.input.messages"].string_value,
            json.dumps(
                [{"role": "user", "content": "Guardrails prompt"}], ensure_ascii=False
            ),
        )
        self.assertEqual(
            gr_llm_attrs["gen_ai.output.messages"].string_value,
            json.dumps(
                [{"role": "user", "content": "Guardrails completion"}],
                ensure_ascii=False,
            ),
        )

        empty_explicit_attrs = _attr_dict(spans[4])
        self.assertEqual(empty_explicit_attrs["gen_ai.input.messages"].string_value, "")
        self.assertEqual(empty_explicit_attrs["gen_ai.output.messages"].string_value, "")

    def test_large_langfuse_generation_payload_is_not_doubled_on_ingest(self):
        large_input = json.dumps([{"role": "user", "content": "x" * 65536}])
        large_output = json.dumps([{"role": "assistant", "content": "y" * 65536}])
        request = ExportTraceServiceRequest()
        scope = request.resource_spans.add().scope_spans.add()
        span = scope.spans.add(
            name="ChatLarge",
            trace_id=b"0123456789abcdef",
            span_id=b"01234567",
            start_time_unix_nano=1780000000000000001,
            end_time_unix_nano=1780000000000000009,
        )
        for key, value in (
            ("langfuse.observation.type", "generation"),
            ("langfuse.observation.model.name", "gpt-4o"),
            ("langfuse.observation.input", large_input),
            ("langfuse.observation.output", large_output),
        ):
            span.attributes.add(key=key).value.string_value = value

        raw_bytes = request.SerializeToString()
        normalized_bytes = normalize_langfuse_otlp_payload(
            raw_bytes, None, agent_product="langfuse"
        )
        # Only compact non-I/O metadata is added; payload must not roughly double.
        self.assertLess(len(normalized_bytes), len(raw_bytes) + 4096)

        parsed = ExportTraceServiceRequest.FromString(normalized_bytes)
        out_span = parsed.resource_spans[0].scope_spans[0].spans[0]
        attrs = _attr_dict(out_span)
        self.assertNotIn("gen_ai.input.messages", attrs)
        self.assertNotIn("gen_ai.output.messages", attrs)
        self.assertEqual(attrs["gen_ai.request.model"].string_value, "gpt-4o")
        self.assertEqual(attrs["gen_ai.operation.name"].string_value, "chat")
        self.assertEqual(attrs["gen_ai.provider.name"].string_value, "openai")

        from apps.core.trace_query.semantics.observations import project_observation

        projected = project_observation(
            {
                "trace_id": out_span.trace_id.hex(),
                "span_id": out_span.span_id.hex(),
                "name": out_span.name,
                "start_time_unix_nano": out_span.start_time_unix_nano,
                "end_time_unix_nano": out_span.end_time_unix_nano,
                "attributes": {k: v.string_value for k, v in attrs.items()},
            },
            project_id="space-1",
        )
        self.assertEqual(projected["input"], json.loads(large_input))
        self.assertEqual(projected["output"], json.loads(large_output))

    def test_tool_maps_tool_name(self):
        span = _make_span(
            "internet_search",
            {
                "langfuse.observation.type": "tool",
                "langfuse.observation.input": json.dumps(
                    {"query": "Langfuse", "max_results": 5}
                ),
            },
        )
        _normalize_langfuse_span(span)
        attrs = _attr_dict(span)
        self.assertEqual(attrs["gen_ai.tool.call.name"].string_value, "internet_search")
        self.assertEqual(attrs["gen_ai.tool.name"].string_value, "internet_search")
        self.assertEqual(attrs["gen_ai.operation.name"].string_value, "execute_tool")

    def test_tool_name_with_prefix_is_stripped(self):
        span = _make_span(
            "LangGraph:internet_search",
            {"langfuse.observation.type": "tool"},
        )
        _normalize_langfuse_span(span)
        attrs = _attr_dict(span)
        self.assertEqual(attrs["gen_ai.tool.call.name"].string_value, "internet_search")

    def test_tool_observation_promotes_arguments_and_result(self):
        """langfuse 原生 tool observation 的 input/output 应提升为 Tool 明细的 arguments/result。"""
        span = _make_span(
            "get_weather",
            {
                "langfuse.observation.type": "tool",
                "langfuse.observation.input": json.dumps({"city": "San Francisco"}),
                "langfuse.observation.output": json.dumps(
                    {"content": "It's always sunny in San Francisco!"}
                ),
            },
        )
        _normalize_langfuse_span(span)
        attrs = _attr_dict(span)
        self.assertEqual(
            attrs["gen_ai.tool.call.arguments"].string_value,
            json.dumps({"city": "San Francisco"}),
        )
        self.assertEqual(
            attrs["gen_ai.tool.call.result"].string_value,
            json.dumps({"content": "It's always sunny in San Francisco!"}),
        )

    def test_session_and_user_id_mapped(self):
        span = _make_span(
            "Chat",
            {
                "langfuse.observation.type": "generation",
                "session.id": "session-123",
                "user.id": "user-456",
            },
        )
        _normalize_langfuse_span(span)
        attrs = _attr_dict(span)
        self.assertEqual(attrs["gen_ai.conversation.id"].string_value, "session-123")
        self.assertEqual(attrs["gen_ai.user.id"].string_value, "user-456")

    def test_usage_still_mapped_independently(self):
        span = _make_span(
            "Chat",
            {
                "langfuse.observation.type": "generation",
                "langfuse.observation.usage_details": json.dumps(
                    {"input": 3, "output": 5, "total": 8}
                ),
            },
        )
        _normalize_langfuse_span(span)
        attrs = _attr_dict(span)
        self.assertEqual(attrs["gen_ai.usage.input_tokens"].int_value, 3)
        self.assertEqual(attrs["gen_ai.usage.output_tokens"].int_value, 5)
        self.assertEqual(attrs["gen_ai.usage.total_tokens"].int_value, 8)

    def test_span_with_existing_genai_attr_is_skipped(self):
        span = _make_span(
            "Chat",
            {
                "langfuse.observation.type": "generation",
                "gen_ai.request.model": "existing-model",
            },
        )
        _normalize_langfuse_span(span)
        attrs = _attr_dict(span)
        self.assertEqual(attrs["gen_ai.request.model"].string_value, "existing-model")
        self.assertNotIn("gen_ai.input.messages", attrs)

    def test_plain_span_gets_no_message_mapping(self):
        span = _make_span(
            "LangGraph",
            {"langfuse.observation.type": "span"},
        )
        _normalize_langfuse_span(span)
        attrs = _attr_dict(span)
        self.assertNotIn("gen_ai.input.messages", attrs)
        self.assertNotIn("gen_ai.tool.call.name", attrs)


class OpenInferenceTokenUsageTests(TestCase):
    """openinference 的 llm.token_count.* 提升为 gen_ai.usage.*。"""

    def test_token_count_promoted_to_genai_usage(self):
        span = _make_span(
            "ChatCompletion",
            {
                "llm.token_count.prompt": 802,
                "llm.token_count.completion": 376,
                "llm.token_count.total": 1178,
            },
        )
        _normalize_langfuse_span(span)
        attrs = _attr_dict(span)
        self.assertEqual(attrs["gen_ai.usage.input_tokens"].int_value, 802)
        self.assertEqual(attrs["gen_ai.usage.output_tokens"].int_value, 376)
        self.assertEqual(attrs["gen_ai.usage.total_tokens"].int_value, 1178)

    def test_total_summed_when_missing(self):
        span = _make_span(
            "ChatCompletion",
            {"llm.token_count.prompt": 340, "llm.token_count.completion": 194},
        )
        _normalize_langfuse_span(span)
        attrs = _attr_dict(span)
        self.assertEqual(attrs["gen_ai.usage.total_tokens"].int_value, 534)

    def test_usage_details_wins_over_token_count(self):
        """langfuse 原生 usage_details 已写值时不被 openinference 属性覆盖。"""
        span = _make_span(
            "ChatCompletion",
            {
                "langfuse.observation.usage_details": json.dumps({"input": 11}),
                "llm.token_count.prompt": 999,
            },
        )
        _normalize_langfuse_span(span)
        attrs = _attr_dict(span)
        self.assertNotIn("gen_ai.usage.input_tokens", attrs)
        self.assertNotIn("gen_ai.usage.total_tokens", attrs)
        self.assertEqual(
            json.loads(attrs["langfuse.observation.usage_details"].string_value),
            {"input": 11},
        )


class OpenInferenceIOMappingTests(TestCase):
    """openinference input.value / output.value 的信封分层提取。"""

    def test_plain_string_value_wrapped(self):
        span = _make_span("crewai-index-trace", {"input.value": "Analyze this code"})
        _normalize_langfuse_span(span)
        attrs = _attr_dict(span)
        self.assertEqual(
            attrs["gen_ai.input.messages"].string_value,
            json.dumps(
                [{"role": "user", "content": "Analyze this code"}], ensure_ascii=False
            ),
        )

    def test_langchain_envelope_picks_by_field(self):
        envelope = json.dumps(
            {
                "messages": [
                    {
                        "type": "human",
                        "data": {"content": "What is deep agents?"},
                    },
                    {
                        "type": "ai",
                        "data": {
                            "content": [{"type": "text", "text": "Deep agents are..."}]
                        },
                    },
                ]
            }
        )
        span = _make_span(
            "LangGraph", {"input.value": envelope, "output.value": envelope}
        )
        _normalize_langfuse_span(span)
        attrs = _attr_dict(span)
        self.assertEqual(
            attrs["gen_ai.input.messages"].string_value,
            json.dumps(
                [{"role": "user", "content": "What is deep agents?"}],
                ensure_ascii=False,
            ),
        )
        self.assertEqual(
            attrs["gen_ai.output.messages"].string_value,
            json.dumps(
                [{"role": "assistant", "content": "Deep agents are..."}],
                ensure_ascii=False,
            ),
        )

    def test_responses_api_envelope_extracts_output_text(self):
        """openai-agents 的 Responses API 信封：不得误抓顶层 text 格式配置的判别值。"""
        envelope = json.dumps(
            {
                "object": "response",
                "model": "gpt-6-sol",
                "text": {"format": {"type": "text"}},
                "output": [
                    {"type": "reasoning", "summary": [], "content": []},
                    {
                        "type": "message",
                        "role": "assistant",
                        "content": [
                            {
                                "type": "output_text",
                                "text": "Division by zero is undefined.",
                            }
                        ],
                    },
                ],
            }
        )
        span = _make_span("response", {"output.value": envelope})
        _normalize_langfuse_span(span)
        attrs = _attr_dict(span)
        message = json.loads(attrs["gen_ai.output.messages"].string_value)[0]
        self.assertEqual(message["content"], "Division by zero is undefined.")
        self.assertEqual(message["role"], "assistant")

    def test_langchain_constructor_envelope_nested_messages(self):
        """新版 openinference-langchain LLM span 信封：constructor 形态 + 双嵌套 messages，
        不得误抓判别字段 \"constructor\" 作为内容。"""
        envelope = json.dumps(
            {
                "messages": [
                    [
                        {
                            "lc": 1,
                            "type": "constructor",
                            "id": ["langchain", "schema", "messages", "SystemMessage"],
                            "kwargs": {
                                "content": "You are a research assistant.",
                                "type": "system",
                            },
                        },
                        {
                            "lc": 1,
                            "type": "constructor",
                            "id": ["langchain", "schema", "messages", "HumanMessage"],
                            "kwargs": {
                                "content": "What is the refund policy?",
                                "type": "human",
                            },
                        },
                    ]
                ]
            }
        )
        span = _make_span("ChatOpenAI", {"input.value": envelope})
        _normalize_langfuse_span(span)
        attrs = _attr_dict(span)
        self.assertEqual(
            attrs["gen_ai.input.messages"].string_value,
            json.dumps(
                [{"role": "user", "content": "What is the refund policy?"}],
                ensure_ascii=False,
            ),
        )

    def test_langchain_single_constructor_output(self):
        """output.value 是单条 constructor AIMessage（无 messages 包裹）时取 kwargs.content。"""
        envelope = json.dumps(
            {
                "lc": 1,
                "type": "constructor",
                "id": ["langchain", "schema", "messages", "AIMessage"],
                "kwargs": {"content": "How can I help?", "type": "ai"},
            }
        )
        span = _make_span("ChatOpenAI", {"output.value": envelope})
        _normalize_langfuse_span(span)
        attrs = _attr_dict(span)
        self.assertEqual(
            attrs["gen_ai.output.messages"].string_value,
            json.dumps(
                [{"role": "assistant", "content": "How can I help?"}],
                ensure_ascii=False,
            ),
        )

    def test_langchain_llmresult_generations_envelope(self):
        """LLMResult 信封：从 generations 项的 message 取内容；优先最后一组，跳过空 content。"""
        envelope = json.dumps(
            {
                "generations": [
                    [
                        {
                            "text": "",
                            "type": "ChatGeneration",
                            "message": {
                                "lc": 1,
                                "type": "constructor",
                                "kwargs": {"content": "", "type": "ai"},
                            },
                        }
                    ],
                    [
                        {
                            "type": "ChatGeneration",
                            "message": {
                                "lc": 1,
                                "type": "constructor",
                                "kwargs": {
                                    "content": "The final answer.",
                                    "type": "ai",
                                },
                            },
                        }
                    ],
                ]
            }
        )
        span = _make_span("ChatOpenAI", {"output.value": envelope})
        _normalize_langfuse_span(span)
        attrs = _attr_dict(span)
        self.assertEqual(
            attrs["gen_ai.output.messages"].string_value,
            json.dumps(
                [{"role": "assistant", "content": "The final answer."}],
                ensure_ascii=False,
            ),
        )

    def test_langchain_llmresult_empty_content_not_mapped(self):
        """纯 tool 调用轮（content 全空）不写 gen_ai.output.messages，不得误抓 constructor。"""
        envelope = json.dumps(
            {
                "generations": [
                    [
                        {
                            "text": "",
                            "type": "ChatGeneration",
                            "message": {
                                "lc": 1,
                                "type": "constructor",
                                "kwargs": {
                                    "content": "",
                                    "type": "ai",
                                    "tool_calls": [{"name": "search_docs"}],
                                },
                            },
                        }
                    ]
                ]
            }
        )
        span = _make_span("ChatOpenAI", {"output.value": envelope})
        _normalize_langfuse_span(span)
        attrs = _attr_dict(span)
        self.assertNotIn("gen_ai.output.messages", attrs)

    def test_plain_output_value_wrapped_as_assistant(self):
        """output.value 纯文本兜底包为 assistant（列表列取末元素 content，与 role 无关）。"""
        span = _make_span("ChatCompletion", {"output.value": "The answer is 42."})
        _normalize_langfuse_span(span)
        attrs = _attr_dict(span)
        self.assertEqual(
            attrs["gen_ai.output.messages"].string_value,
            json.dumps(
                [{"role": "assistant", "content": "The answer is 42."}],
                ensure_ascii=False,
            ),
        )

    def test_langfuse_observation_output_not_overwritten_by_output_value(self):
        """两个来源同时存在时，不将 output.value 提升为 gen_ai.output.messages，保留原生 Langfuse 输出。"""
        authoritative = json.dumps([{"role": "assistant", "content": "authoritative"}])
        span = _make_span(
            "Chat",
            {
                "langfuse.observation.type": "generation",
                "langfuse.observation.output": authoritative,
                "output.value": "fallback text",
            },
        )
        _normalize_langfuse_span(span)
        attrs = _attr_dict(span)
        self.assertNotIn("gen_ai.output.messages", attrs)
        self.assertEqual(
            attrs["langfuse.observation.output"].string_value, authoritative
        )

    def test_empty_or_non_string_langfuse_io_still_blocks_openinference_fallback(self):
        """显式空字符串或非字符串 Langfuse I/O 仍视为已存在，不被 OpenInference 回退覆盖。"""
        empty_span = _make_span(
            "ChatEmpty",
            {
                "langfuse.observation.type": "generation",
                "langfuse.observation.input": "",
                "langfuse.observation.output": "",
                "input.value": "fallback input",
                "output.value": "fallback output",
            },
        )
        _normalize_langfuse_span(empty_span)
        empty_attrs = _attr_dict(empty_span)
        self.assertNotIn("gen_ai.input.messages", empty_attrs)
        self.assertNotIn("gen_ai.output.messages", empty_attrs)
        self.assertEqual(empty_attrs["langfuse.observation.input"].string_value, "")
        self.assertEqual(empty_attrs["langfuse.observation.output"].string_value, "")

        non_string_span = _make_span(
            "ChatScalar",
            {
                "langfuse.observation.type": "generation",
                "langfuse.observation.input": 0,
                "langfuse.observation.output": False,
                "input.value": "fallback input",
                "output.value": "fallback output",
            },
        )
        _normalize_langfuse_span(non_string_span)
        non_string_attrs = _attr_dict(non_string_span)
        self.assertNotIn("gen_ai.input.messages", non_string_attrs)
        self.assertNotIn("gen_ai.output.messages", non_string_attrs)

        # Unset OTLP AnyValue (null) does not block OpenInference fallback.
        unset_span = _make_span(
            "ChatUnset",
            {
                "input.value": "fallback input",
                "output.value": "fallback output",
            },
        )
        unset_span.attributes.add(key="langfuse.observation.input")
        unset_span.attributes.add(key="langfuse.observation.output")
        _normalize_langfuse_span(unset_span)
        unset_attrs = _attr_dict(unset_span)
        self.assertEqual(
            unset_attrs["gen_ai.input.messages"].string_value,
            json.dumps([{"role": "user", "content": "fallback input"}], ensure_ascii=False),
        )
        self.assertEqual(
            unset_attrs["gen_ai.output.messages"].string_value,
            json.dumps(
                [{"role": "assistant", "content": "fallback output"}],
                ensure_ascii=False,
            ),
        )


class ProviderInferenceTests(TestCase):
    """gen_ai.provider.name 由模型名推断（参与定价发现，不能无条件写死 openai）。"""

    def _provider_for(self, model):
        span = _make_span(
            "Chat",
            {
                "langfuse.observation.type": "generation",
                "langfuse.observation.model.name": model,
            },
        )
        _normalize_langfuse_span(span)
        return _attr_dict(span)["gen_ai.provider.name"].string_value

    def test_prefix_slash_and_colon(self):
        self.assertEqual(self._provider_for("anthropic:claude-3-7-sonnet"), "anthropic")
        self.assertEqual(self._provider_for("openai/gpt-6-sol"), "openai")

    def test_bare_model_prefix_heuristic(self):
        self.assertEqual(self._provider_for("claude-3-5-sonnet"), "anthropic")
        self.assertEqual(self._provider_for("gemini-2.0-flash"), "gcp.gemini")
        self.assertEqual(self._provider_for("gpt-6-sol"), "openai")

    def test_unknown_provider_remains_unknown(self):
        span = _make_span(
            "Chat",
            {
                "langfuse.observation.type": "generation",
                "langfuse.observation.model.name": "private-model",
            },
        )
        _normalize_langfuse_span(span)
        self.assertNotIn("gen_ai.provider.name", _attr_dict(span))

    def test_openinference_llm_span_also_gets_provider(self):
        """openinference LLM span（只有 llm.model_name / openinference.span.kind）同样补齐模型与 provider。"""
        span = _make_span(
            "ChatCompletion",
            {
                "openinference.span.kind": "LLM",
                "llm.model_name": "gpt-6-sol",
            },
        )
        _normalize_langfuse_span(span)
        attrs = _attr_dict(span)
        self.assertEqual(attrs["gen_ai.request.model"].string_value, "gpt-6-sol")
        self.assertEqual(attrs["gen_ai.provider.name"].string_value, "openai")
        self.assertEqual(attrs["gen_ai.operation.name"].string_value, "chat")

    def test_openinference_agent_span_not_treated_as_generation(self):
        """非 LLM 的 openinference span（AGENT/CHAIN）不写 provider，有模型名也只提升模型。"""
        span = _make_span(
            "Captain Obvious",
            {"openinference.span.kind": "AGENT", "llm.model_name": "gpt-6-sol"},
        )
        _normalize_langfuse_span(span)
        attrs = _attr_dict(span)
        self.assertEqual(attrs["gen_ai.request.model"].string_value, "gpt-6-sol")
        self.assertNotIn("gen_ai.provider.name", attrs)
        self.assertNotIn("gen_ai.operation.name", attrs)

    def test_openinference_tool_span_maps_tool_call_fields(self):
        """openinference TOOL span（kind=TOOL + tool.name）补齐看板 Tool 明细字段。"""
        span = _make_span(
            "search_docs",
            {
                "openinference.span.kind": "TOOL",
                "tool.name": "search_docs",
                "input.value": "refund policy",
                "output.value": "Example result for: refund policy",
            },
        )
        _normalize_langfuse_span(span)
        attrs = _attr_dict(span)
        self.assertEqual(attrs["gen_ai.operation.name"].string_value, "execute_tool")
        self.assertEqual(attrs["gen_ai.tool.call.name"].string_value, "search_docs")
        self.assertEqual(attrs["gen_ai.tool.name"].string_value, "search_docs")
        self.assertEqual(
            attrs["gen_ai.tool.call.arguments"].string_value, "refund policy"
        )
        self.assertEqual(
            attrs["gen_ai.tool.call.result"].string_value,
            "Example result for: refund policy",
        )

    def test_openinference_tool_span_without_name_skipped(self):
        """langgraph 聚合 tools 节点 kind=TOOL 但无 tool.name，不写残缺 Tool 明细。"""
        span = _make_span(
            "tools",
            {
                "openinference.span.kind": "TOOL",
                "input.value": "refund policy",
            },
        )
        _normalize_langfuse_span(span)
        attrs = _attr_dict(span)
        self.assertNotIn("gen_ai.tool.call.name", attrs)
        self.assertNotIn("gen_ai.tool.call.arguments", attrs)

    def test_openinference_tool_result_envelope_unwrapped(self):
        """ToolMessage 信封的 output.value 应提纯为 content 而非原始 JSON。"""
        envelope = (
            '{"type": "tool", "data": {"content": "Example result for: refund policy", '
            '"name": "search_docs", "status": "success"}}'
        )
        span = _make_span(
            "search_docs",
            {
                "openinference.span.kind": "TOOL",
                "tool.name": "search_docs",
                "output.value": envelope,
            },
        )
        _normalize_langfuse_span(span)
        attrs = _attr_dict(span)
        self.assertEqual(
            attrs["gen_ai.tool.call.result"].string_value,
            "Example result for: refund policy",
        )

    def test_openinference_entry_read_keeps_tool_message_outcome_after_normalization(self):
        for outcome, expected_tags in (("success", ["skill:demo"]), ("error", [])):
            with self.subTest(outcome=outcome):
                span = _make_span("read_file", {
                    "openinference.span.kind": "TOOL",
                    "tool.name": "read_file",
                    "input.value": '{"file_path":"skills/demo/SKILL.md"}',
                    "output.value": json.dumps({
                        "type": "tool",
                        "data": {"name": "read_file", "content": "Read result", "status": outcome},
                    }),
                })
                _normalize_langfuse_span(span)
                attrs = {key: value.string_value for key, value in _attr_dict(span).items()}
                self.assertEqual(attrs["gen_ai.tool.call.result"], "Read result")
                self.assertEqual(trace_skill_tag_changes([{"attributes": attrs}]), (expected_tags, set()))


class HermesRelaySkillMappingTests(SimpleTestCase):
    def normalize(self, calls, *, product="Hermes", service="hermes-agent"):
        request = ExportTraceServiceRequest()
        resource = request.resource_spans.add()
        resource.resource.attributes.add(key="service.name").value.string_value = service
        scope = resource.scope_spans.add()
        for call_index, (name, arguments, result, extras) in enumerate(calls, start=1):
            span = scope.spans.add(
                name=name, trace_id=b"0123456789abcdef", span_id=bytes([call_index]) * 8
            )
            values = {
                "openinference.span.kind": "TOOL",
                "input.value": json.dumps(arguments),
                "output.value": result.get("content", json.dumps(result)),
                "nemo_relay.end.output": json.dumps(result),
                **extras,
            }
            for key, value in values.items():
                span.attributes.add(key=key).value.string_value = value
        agent = SimpleNamespace(
            agent_product=product, agent_type=SimpleNamespace(agent_product=product),
            space=object(), uuid="test-agent",
        )
        datasource = SimpleNamespace(config={"agent_product_filter": "storage-product"})
        with patch("apps.core.views.langfuse_ingest.get_trace_datasource", return_value=datasource):
            normalized = normalize_langfuse_otlp_payload(request.SerializeToString(), None, agent=agent)
        spans = ExportTraceServiceRequest.FromString(normalized).resource_spans[0].scope_spans[0].spans
        return [
            {
                "span_id": span.span_id.hex(),
                "attributes": {
                    key: value.string_value for key, value in _attr_dict(span).items()
                },
            }
            for span in spans
        ]

    def test_main_load_failure_discovery_and_companion_replay(self):
        main, companion, missing, discovery = self.normalize([
            ("skill_view", {"name": "category/weather"},
             {"success": True, "name": "weather", "content": "Skill instructions"}, {}),
            ("skill_view", {"name": "weather", "file_path": "references/weather.md"},
             {"success": True, "name": "weather", "file": "references/weather.md", "content": "Reference"},
             {"tool.name": "skill_view"}),
            ("skill_view", {"name": "missing"}, {"success": False, "error": "Skill not found"},
             {"tool.name": "skill_view"}),
            ("skills_list", {}, {"success": True, "skills": [{"name": "weather"}]},
             {"tool.name": "skills_list"}),
        ])
        self.assertEqual(main["attributes"]["gen_ai.tool.name"], "skill_view")
        self.assertEqual(main["attributes"]["output.value"], "Skill instructions")
        self.assertEqual(main["attributes"]["agentic.tool.type"], "skill")
        self.assertEqual(main["attributes"]["agentic.skill.requested_name"], "category/weather")
        self.assertEqual(companion["attributes"]["gen_ai.skill.name"], "weather")
        self.assertEqual(companion["attributes"]["gen_ai.skill.resource.name"], "references/weather.md")
        self.assertEqual(companion["attributes"]["agentic.skill.file.action"], "read")
        self.assertNotIn("agentic.tool.type", companion["attributes"])
        self.assertNotIn("agentic.tool.type", discovery["attributes"])
        trace = {"trace_id": "trace-issue-184", "spans": [main, companion, missing, discovery]}
        stats = _scan_skill_window([trace], "Hermes")
        self.assertEqual(stats["overview"]["calls"], 1)
        self.assertEqual(stats["overview"]["failedReads"], 1)
        history = {row["name"]: row["recentCalls"][0] for row in stats["skills"]}
        self.assertEqual((history["weather"]["status"], history["weather"]["spanId"]), ("ok", main["span_id"]))
        self.assertEqual((history["missing"]["status"], history["missing"]["spanId"]), ("error", missing["span_id"]))

    def test_companion_read_preserves_raw_evidence_and_normalizes_leading_dot_slash(self):
        raw_path = "./references/weather.md"
        arguments = {"name": "weather", "file_path": raw_path}
        result = {"success": True, "name": "weather", "file": raw_path}
        main, companion = self.normalize([
            ("skill_view", {"name": "weather"}, {"success": True, "name": "weather"}, {}),
            ("skill_view", arguments, result, {}),
        ])
        attrs = companion["attributes"]
        self.assertEqual(attrs["gen_ai.skill.name"], "weather")
        self.assertEqual(attrs["gen_ai.skill.resource.name"], "references/weather.md")
        self.assertEqual(attrs["agentic.skill.file.action"], "read")
        self.assertEqual(json.loads(attrs["input.value"]), arguments)
        self.assertEqual(json.loads(attrs["nemo_relay.end.output"]), result)
        stats = _scan_skill_window([{"spans": [main, companion]}], "Hermes")
        self.assertEqual(stats["overview"]["calls"], 1)
        self.assertEqual(stats["skills"][0]["recentCalls"][0]["spanId"], main["span_id"])

    def test_companion_dot_slash_does_not_hide_unsafe_or_mismatched_paths(self):
        for requested, reported in (
            ("./references/weather.md", "references/weather.md"),
            ("./../weather.md", "./../weather.md"),
            (".//weather.md", ".//weather.md"),
            ("./", "./"),
        ):
            with self.subTest(requested=requested, reported=reported):
                span, = self.normalize([
                    ("skill_view", {"name": "weather", "file_path": requested},
                     {"success": True, "name": "weather", "file": reported}, {}),
                ])
                self.assertNotIn("gen_ai.skill.resource.name", span["attributes"])
                self.assertNotIn("agentic.tool.type", span["attributes"])

    def test_unknown_or_unattributed_file_results_are_not_loads(self):
        redacted, unsafe, unmatched, invalid, other_tool = self.normalize([
            ("skill_view", {"name": "weather"}, {},
             {"output.value": "[REDACTED]", "nemo_relay.end.output": "[REDACTED]"}),
            ("skill_view", {"name": "weather", "file_path": "/skills/wrong/SKILL.md"},
             {"success": False, "error": "blocked"}, {}),
            ("skill_view", {"name": "weather", "file_path": "references/doc.md"},
             {"success": True, "name": "weather", "file": "references/other.md"}, {}),
            ("skill_view", {"name": "weather", "file_path": True}, {"success": True}, {}),
            ("skill_view", {"name": "weather"}, {"success": True}, {"tool.name": "other"}),
        ])
        for span in (redacted, unsafe, unmatched, invalid, other_tool):
            self.assertNotIn("agentic.tool.type", span["attributes"])
            self.assertNotIn("agentic.skill.file.action", span["attributes"])
        self.assertEqual(other_tool["attributes"]["gen_ai.tool.name"], "other")
        self.assertEqual(_scan_skill_window([{"spans": [unsafe]}], "Hermes")["skills"], [])

    def test_projection_requires_hermes_routing_and_official_exporter_resource(self):
        calls = [("skill_view", {"name": "weather"}, {"success": True, "name": "weather"}, {})]
        for product, service in (("Codex", "hermes-agent"), ("Hermes", "another-sdk")):
            with self.subTest(product=product, service=service):
                span, = self.normalize(calls, product=product, service=service)
                self.assertNotIn("gen_ai.tool.name", span["attributes"])
                self.assertNotIn("agentic.tool.type", span["attributes"])

    def test_escaped_non_utf8_text_does_not_reject_the_otlp_batch(self):
        span, = self.normalize([
            ("skill_view", {"name": "weather"}, {"success": True, "name": "weather"},
             {"nemo_relay.end.output": r'{"success":true,"name":"weather","content":"\ud800"}'}),
        ])
        result = json.loads(span["attributes"]["gen_ai.tool.call.result"])
        self.assertEqual(result, {"status": "success", "content": "\ud800"})


class TraceSemanticsNormalizationTests(SimpleTestCase):
    def test_langfuse_reasoning_keeps_the_native_key_and_usage_source(self):
        raw_key = "langfuse.observation.usage_details"
        reasoning_key = "gen_ai.usage.reasoning.output_tokens"
        for reported in (2, 0, None):
            with self.subTest(reported=reported):
                usage = {"input": 4, "output": 5 - (reported or 0), "total": 9}
                if reported is not None:
                    usage["output_reasoning_tokens"] = reported
                raw = json.dumps(usage)
                span = _make_span(
                    "Chat", {"langfuse.observation.type": "generation", raw_key: raw}
                )
                _normalize_langfuse_span(span)
                attrs = _attr_dict(span)
                sources = json.loads(attrs["aivision.normalization.sources"].string_value)
                self.assertEqual(attrs[raw_key].string_value, raw)
                self.assertEqual(attrs["gen_ai.usage.output_tokens"].int_value, 5)
                self.assertEqual(attrs[reasoning_key].int_value, reported or 0)
                self.assertEqual(
                    sources[reasoning_key],
                    f"{raw_key}.output_reasoning_tokens"
                    if reported is not None
                    else "langfuse.complete_usage_absent_bucket",
                )
                self.assertNotIn("gen_ai.usage.reasoning_tokens", sources)

    def test_openinference_reasoning_keeps_its_existing_otlp_key(self):
        source = "llm.token_count.completion_details.reasoning"
        span = _make_span("Chat", {"openinference.span.kind": "LLM", source: 3})
        _normalize_langfuse_span(span)
        attrs = _attr_dict(span)
        sources = json.loads(attrs["aivision.normalization.sources"].string_value)
        self.assertEqual(attrs["gen_ai.usage.reasoning_tokens"].int_value, 3)
        self.assertEqual(sources["gen_ai.usage.reasoning_tokens"], source)
        self.assertNotIn("gen_ai.usage.reasoning.output_tokens", attrs)

    def test_real_sdk_cache_aliases_and_user_identity_survive_collector_sanitization(
        self,
    ):
        span = _make_span(
            "generation",
            {
                "langfuse.observation.type": "generation",
                "user.id": "end-user",
                "langfuse.observation.usage_details": '{"input":474,"output":62,"total":792,"input_cache_read":256}',
            },
        )
        _normalize_langfuse_span(span)
        attrs = _attr_dict(span)
        self.assertEqual(attrs["gen_ai.usage.input_tokens"].int_value, 730)
        self.assertEqual(attrs["gen_ai.usage.cache_read.input_tokens"].int_value, 256)
        self.assertEqual(attrs["langfuse.user.id"].string_value, "end-user")

    def test_mixed_attributes_fill_missing_fields_without_overwriting_explicit_values(
        self,
    ):
        span = _make_span(
            "Chat",
            {
                "langfuse.observation.type": "generation",
                "gen_ai.request.model": "explicit-model",
                "gen_ai.usage.input_tokens": 0,
                "langfuse.observation.model.name": "gpt-4o",
                "langfuse.observation.usage_details": json.dumps(
                    {"input": 100, "output": 3}
                ),
                "langfuse.observation.input": "question",
                "session.id": "s-one",
            },
        )
        _normalize_langfuse_span(span)
        attrs = _attr_dict(span)
        self.assertEqual(attrs["gen_ai.request.model"].string_value, "explicit-model")
        self.assertEqual(attrs["gen_ai.usage.input_tokens"].int_value, 0)
        self.assertNotIn("gen_ai.usage.output_tokens", attrs)
        self.assertNotIn("gen_ai.usage.total_tokens", attrs)
        self.assertEqual(
            json.loads(attrs["langfuse.observation.usage_details"].string_value),
            {"input": 100, "output": 3},
        )
        self.assertEqual(attrs["gen_ai.conversation.id"].string_value, "s-one")
        self.assertNotIn("gen_ai.input.messages", attrs)
        self.assertEqual(attrs["langfuse.observation.input"].string_value, "question")

    def test_embedding_retains_operation_and_raw_io(self):
        span = _make_span(
            "embed",
            {
                "langfuse.observation.type": "embedding",
                "langfuse.observation.model.name": "text-embedding-3-small",
                "langfuse.observation.input": '["a", "b"]',
            },
        )
        _normalize_langfuse_span(span)
        attrs = _attr_dict(span)
        self.assertEqual(attrs["gen_ai.operation.name"].string_value, "embeddings")
        self.assertEqual(attrs["langfuse.observation.input"].string_value, '["a", "b"]')
        self.assertNotIn("gen_ai.input.messages", attrs)

    def test_repeated_normalization_is_idempotent(self):
        span = _make_span(
            "Chat",
            {
                "langfuse.observation.type": "generation",
                "langfuse.observation.model.name": "gpt-4o",
                "langfuse.observation.usage_details": '{"input":3,"output":2}',
            },
        )
        _normalize_langfuse_span(span)
        once = span.SerializeToString()
        _normalize_langfuse_span(span)
        self.assertEqual(span.SerializeToString(), once)

    def test_bad_gzip_is_a_validation_error(self):
        valid = gzip.compress(ExportTraceServiceRequest().SerializeToString())
        crc = bytearray(valid)
        crc[-8] ^= 255
        damaged = [
            b"invalid-gzip-header" + valid,
            valid[:-3],
            bytes(crc),
            b"\x1f\x8b\x08\x00" + b"\x00" * 6 + b"\xff" * 16,
        ]
        for payload in damaged:
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                normalize_langfuse_otlp_payload(payload, "gzip")

    def test_valid_gzip_round_trips(self):
        request = ExportTraceServiceRequest()
        request.resource_spans.add().scope_spans.add().spans.add().name = "root"
        result = normalize_langfuse_otlp_payload(
            gzip.compress(request.SerializeToString()), "gzip"
        )
        decoded = ExportTraceServiceRequest.FromString(gzip.decompress(result))
        self.assertEqual(decoded.resource_spans[0].scope_spans[0].spans[0].name, "root")
