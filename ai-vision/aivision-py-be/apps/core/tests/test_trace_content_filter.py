"""Trace content is matched across visible observations before pagination."""

import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.test import SimpleTestCase, override_settings
from httpx import AsyncClient, MockTransport, Response

from apps.core.tests.test_native_query import trace
from apps.core.trace_query.content import parse_content_filter, trace_content_types
from apps.core.trace_query.langfuse.provider import LangfuseTraceProvider
from apps.core.trace_query.media_visibility import redact_trace_media
from apps.core.trace_query.native_query import NativeTraceWindow
from apps.core.trace_query.service import TraceQueryService
from apps.core.trace_query.signoz.provider import SignozTraceProvider
from apps.core.trace_query.types import TraceQueryServiceError


class TraceContentMatchingTests(SimpleTestCase):
    def test_classifies_recorded_formats_and_operations(self):
        content = parse_content_filter({"content_types": (
            "image,audio,video,pdf,markdown,html,powerpoint,conversation,mcp,skill,memory"
        )})
        report = {"observations": [
            {"input": [{"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": "https://example.test/photo"}},
            ]}]},
            {"output": {"files": [
                {"filename": "recording.wav"},
                {"filename": "picture.mp4", "mime_type": "video/mp4"},
                {"filename": "export.pdf", "mime_type": "application/pdf"},
                {"filename": "report.pptx", "mime_type": "application/octet-stream"},
            ]}},
            {"output": [
                {"type": "markdown", "text": "# Summary"},
                {"type": "html", "text": "<p>Summary</p>"},
            ]},
            {"attributes": {"agentic.tool.type": "mcp"}},
            {"attributes": {"agentic.skill.name": "review"}},
            {"attributes": {"aivision.otlp.scope.name": "powercontext.client",
                            "powercontext.operation.name": "prepare_context",
                            "powercontext.operation.unit": "dependency"}},
        ]}
        self.assertEqual(trace_content_types(report, content, allow_media=True), set(content.types))
        self.assertEqual(trace_content_types(report, content, allow_media=False),
                         {"conversation", "mcp", "skill", "memory"})

    def test_mentions_redactions_and_conflicting_mime_do_not_match(self):
        content = parse_content_filter({"content_types": "pdf,html,powerpoint"})
        report = {"output": [
            {"type": "text", "text": "Files report.pdf, [report.html](https://example.test/report.html)"},
            {"type": "aivision_media_error", "reason": "filtered"},
            {"type": "file", "filename": "hidden.pdf", "url": "[REDACTED]"},
            {"type": "file", "filename": "slide.pptx", "mime_type": "text/plain"},
        ]}
        self.assertEqual(trace_content_types(report, content, allow_media=True), set())
        value = {"output": {"artifacts": [{"filename": "board.pptx"}]}}
        filtered = redact_trace_media(value)
        self.assertEqual(filtered["output"]["artifacts"], [{"type": "aivision_media_error", "reason": "filtered"}])
        self.assertEqual(trace_content_types(filtered, content, allow_media=True), set())

    def test_classifies_typed_file_sources_without_counting_http_metadata_or_invalid_audio(self):
        content = parse_content_filter({"content_types": "powerpoint,audio,html"})
        inputs = (
            ({"type": "powerpoint", "mime_type": "application/vnd.ms-powerpoint",
              "url": "https://example.test/report.ppt"}, {"powerpoint"}),
            ({"filename": "report.pptx",
              "contentType": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
              "download_url": "https://example.test/private?signature=fixture"}, {"powerpoint"}),
            ({"type": "file", "path": "src/main.py", "size": 112}, set()),
            ({"type": "input_audio", "input_audio": {"format": "wav", "data": "AAAA"}}, {"audio"}),
            ({"type": "input_audio", "input_audio": {"format": "wav", "data": "broken!"}}, set()),
            ({"type": "input_audio", "input_audio": {"format": "wrong", "data": "AAAA"}}, set()),
            ({"type": "base64", "media_type": "audio/wav", "data": "broken!"}, set()),
            ({"type": "http_response", "contentType": "text/html", "path": "/health", "status": 200}, set()),
        )
        for output, expected in inputs:
            with self.subTest(output=output):
                self.assertEqual(trace_content_types({"output": output}, content, allow_media=True), expected)

    def test_native_window_all_any_direction_and_facets(self):
        first, second = trace(1), trace(2)
        for item in (first, second):
            item["spans"][0]["attributes"]["gen_ai.output.messages"] = {
                "files": [{"filename": "report.html"}],
            }
        second["spans"][-1]["attributes"]["agentic.tool.type"] = "mcp"
        window = NativeTraceWindow([first, second], project_id="space")
        params = {"page": 1, "limit": 1, "fields": ["trace_id"], "content_types": "html,mcp"}
        found = window.list(params)
        self.assertEqual(found["meta"]["totalItems"], 1)
        self.assertEqual(found["data"], [{"trace_id": second["traceId"], "matchedContentTypes": ["html", "mcp"]}])
        self.assertEqual(window.list({**params, "content_direction": "input"})["data"], [])
        self.assertEqual(window.list(params, allow_media=False)["data"], [])
        any_result = window.list({**params, "content_mode": "any", "content_direction": "input"})
        self.assertEqual(any_result["data"], [{"trace_id": second["traceId"], "matchedContentTypes": ["mcp"]}])
        self.assertEqual(window.list({**params, "content_mode": "any"})["meta"]["totalItems"], 2)

    def test_native_pdf_filter_respects_tool_null_and_explicit_trace_output(self):
        pdf = json.dumps({"type": "file", "filename": "report.pdf"})
        cases = (
            ({"gen_ai.tool.call.result": None, "aivision.request.output": pdf}, False),
            ({"aivision.request.output": pdf}, True),
            ({"gen_ai.tool.call.result": None, "aivision.request.output": pdf,
              "langfuse.trace.output": pdf}, True),
        )
        for attrs, expected in cases:
            with self.subTest(attributes=attrs):
                sample = trace(1)
                sample["spans"][0]["attributes"] = attrs
                result = NativeTraceWindow([sample], project_id="space").list({
                    "fields": ["trace_id"], "content_types": "pdf", "content_direction": "output",
                })
                self.assertEqual(result["data"], [{
                    "trace_id": sample["traceId"], "matchedContentTypes": ["pdf"],
                }] if expected else [])

    def test_native_operation_filters_use_drawer_evidence(self):
        decision = {
            "agentic.decision.type": "model_routing",
            "agentic.decision.model": "fixture",
            "gen_ai.usage.input_tokens": 10,
            "gen_ai.usage.output_tokens": 2,
        }
        memory_category = {"agentic.tool.category": "memory"}
        trace_input = [{"role": "user", "content": "Hello from the Trace overview"}]
        powercontext = {
            "aivision.otlp.scope.name": "powercontext.server",
            "powercontext.operation.name": "prepare_context",
            "powercontext.operation.unit": "application",
        }
        cases = (
            (decision, []),
            ({**decision, "gen_ai.input.messages": '[{"role":"user","content":"Hello"}]'}, ["conversation"]),
            ({**decision, "gen_ai.input.messages": json.dumps(json.dumps(trace_input))}, []),
            ({"gen_ai.operation.name": "chat"}, ["conversation"]),
            ({"gen_ai.operation.name": "execute_tool", "openinference.span.kind": "LLM"}, []),
            ({"langfuse.trace.input": [{"role": "user", "content": "Hello"}]}, ["conversation"]),
            ({"langfuse.trace.input": json.dumps(trace_input)}, ["conversation"]),
            ({"langfuse.trace.input": trace_input, "langfuse.observation.input": "tool metadata"}, ["conversation"]),
            ({"langfuse.trace.input": json.dumps(trace_input),
              "langfuse.observation.input": "tool metadata"}, ["conversation"]),
            ({"openinference.span.kind": "MCP", **memory_category}, ["mcp"]),
            ({"gen_ai.span.kind": "MCP", **memory_category}, ["mcp", "memory"]),
            ({"agentic.tool.type": "mcp", **memory_category}, ["mcp", "memory"]),
            ({"agentic.tool.raw_name": " ", "gen_ai.tool.name": "mcp__demo__search", **memory_category},
             ["mcp", "memory"]),
            (powercontext, ["memory"]),
            ({**powercontext, "openinference.span.kind": "MCP"}, ["mcp", "memory"]),
            ({**powercontext, "powercontext.transport": "mcp"}, []),
        )
        for attrs, expected in cases:
            with self.subTest(attributes=attrs):
                sample = trace(1)
                sample["spans"][0]["attributes"] = attrs
                window = NativeTraceWindow([sample], project_id="space")
                if attrs is decision:
                    self.assertEqual(window.traces[0]["observations"][0]["type"], "GENERATION")
                result = window.list({
                    "fields": ["trace_id"], "content_types": "conversation,mcp,memory", "content_mode": "any",
                })
                self.assertEqual(result["data"], [{
                    "trace_id": sample["traceId"], "matchedContentTypes": expected,
                }] if expected else [])

    def test_langfuse_conversation_filter_uses_explicit_operation_or_message_evidence(self):
        content = parse_content_filter({"content_types": "conversation"})
        operation = "gen_ai.operation.name"
        base = {"type": "GENERATION", "output": "ok"}
        cases = (
            ({**base, "metadata": {f"attributes.{operation}": "execute_tool"}}, set()),
            ({**base, "metadata": {f"attributes.{operation}": "chat"}}, {"conversation"}),
            ({**base, "metadata": {
                f"attributes.{operation}": "execute_tool",
                "attributes.aivision.normalization.sources": {operation: "legacy_observation"},
            }}, {"conversation"}),
            ({**base, "metadata": {f"attributes.{operation}": "execute_tool"},
              "input": [{"role": "user", "content": "An actual message"}]}, {"conversation"}),
        )
        for observation, expected in cases:
            with self.subTest(observation=observation):
                self.assertEqual(trace_content_types(
                    {"observations": [observation]}, content, allow_media=True, langfuse_io=True,
                ), expected)

    def test_native_filter_matches_attachment_before_or_after_long_message_history(self):
        messages = [{"role": "user", "content": "Hello"}] * 1100
        attachment = {"type": "file", "filename": "report.html"}
        params = {"fields": ["trace_id"], "content_types": "html", "content_direction": "output"}
        for output in ([attachment, *messages], [*messages, attachment]):
            with self.subTest(attachment_index=output.index(attachment)):
                sample = trace(1)
                sample["spans"][0]["attributes"]["gen_ai.output.messages"] = json.dumps(output)
                window = NativeTraceWindow([sample], project_id="space")
                result = window.list(params)
                self.assertEqual(result["meta"]["totalItems"], 1)
                self.assertEqual(result["data"], [{
                    "trace_id": sample["traceId"], "matchedContentTypes": ["html"],
                }])

    def test_native_filter_distinguishes_message_text_from_provider_attachment(self):
        example = json.dumps({"artifacts": [{"name": "report.html"}]})
        samples = [trace(index) for index in range(1, 6)]
        for sample, output in zip(samples, (
            [{"role": "user", "content": example}],
            [{"role": "assistant", "parts": [example]}],
            {"lc": 1, "type": "constructor", "kwargs": {"content": example}},
            {"result": example},
            [{"role": "assistant", "content": [{"type": "file", "filename": "report.html"}]}],
        ), strict=True):
            sample["spans"][0]["attributes"]["gen_ai.output.messages"] = json.dumps(output)
        window = NativeTraceWindow(samples, project_id="space")
        result = window.list({"fields": ["trace_id"], "content_types": "html"})
        self.assertEqual(result["meta"]["totalItems"], 2)
        self.assertEqual({row["trace_id"] for row in result["data"]}, {
            sample["traceId"] for sample in samples[-2:]
        })

    def test_media_scan_limits_raise_instead_of_reporting_no_match(self):
        content = parse_content_filter({"content_types": "html"})
        attachment = {"type": "file", "filename": "report.html"}
        with patch("apps.core.trace_query.content._MAX_MEDIA_SCAN_NODES", 2):
            with self.assertRaises(TraceQueryServiceError) as error:
                trace_content_types({"output": [{}, {}, attachment]}, content, allow_media=True)
        self.assertEqual(error.exception.code, 3036)
        with patch("apps.core.trace_query.content._MAX_MEDIA_SCAN_DEPTH", 1):
            with self.assertRaises(TraceQueryServiceError) as error:
                trace_content_types({"output": [[attachment]]}, content, allow_media=True)
        self.assertEqual(error.exception.code, 3036)
        with patch("apps.core.trace_query.content._MAX_ENVELOPE_CHARS", 2):
            with self.assertRaises(TraceQueryServiceError) as error:
                trace_content_types({"output": json.dumps(attachment)}, content, allow_media=True)
        self.assertEqual(error.exception.code, 3036)
        from apps.core.views.trace_handlers import handle_query_error
        response = handle_query_error(error.exception, "query traces")
        self.assertEqual(response.status_code, 413)
        self.assertEqual(response.data["data"], {"reason": "content_inspection_limit"})

    @override_settings(AIVISION_QUERY_MODE="raw")
    def test_authorized_raw_sig_noz_window_is_used(self):
        provider = SignozTraceProvider()
        service = TraceQueryService()
        service.register_provider("signoz", provider, source_systems=("signoz",))
        sample = trace(1)
        sample["spans"][0]["attributes"]["gen_ai.output.messages"] = {"files": [{"filename": "report.html"}]}
        window = NativeTraceWindow([sample], project_id="space")
        params = {"content_types": "html", "fields": ["trace_id"]}
        with patch("apps.core.trace_query.service.media_redaction_required", side_effect=[False, True]), patch(
            "apps.core.trace_query.signoz.snapshot_window.query_snapshot_window",
            return_value=(window, {"complete": True}),
        ) as snapshot, patch.object(provider, "_context", return_value=(Mock(), {})) as context:
            for total in (1, 0):
                reply = service.list_traces(
                    space=SimpleNamespace(uuid="space", type=2), user=SimpleNamespace(uuid="user"),
                    query_params=params, source_system_override="signoz",
                )
                self.assertEqual(reply["meta"]["totalItems"], total)
        snapshot.assert_called_once()
        self.assertTrue(snapshot.call_args.kwargs["raw"])
        context.assert_called_once()

    def test_langfuse_classifies_the_output_owned_by_metadata_or_direct_io(self):
        content = parse_content_filter({"content_types": "audio,powerpoint", "content_direction": "output"})
        audio = {"type": "input_audio", "input_audio": {"format": "wav", "data": "AAAA"}}
        deck = {"type": "file", "filename": "report.pptx", "url": "https://example.test/report.pptx"}
        standard = "gen_ai.output.messages"
        cases = (
            ({"output": None, "metadata": {"attributes": {standard: [audio, deck]}}}, {"audio", "powerpoint"}),
            ({"output": deck, "metadata": {"attributes": {standard: "ordinary text"}}}, set()),
            ({"output": deck, "metadata": {"attributes": {standard: None}}}, set()),
            ({"output": deck, "metadata": {f"attributes.{standard}": audio},
              "attributes": {standard: "direct attributes win"}}, set()),
            ({"output": deck, "metadata": {"attributes": {standard: audio}},
              "attributes": {"aivision.normalization.sources": json.dumps({standard: "sdk"})}}, {"powerpoint"}),
            ({"output": None, "attributes": json.dumps({standard: [audio]})}, {"audio"}),
            ({"output": "ordinary text", "metadata": {"attributes.langfuse.trace.output": json.dumps(deck)}},
             {"powerpoint"}),
            ({"metadata": {"attributes": {"gen_ai.tool.call.result": None,
                                          "aivision.request.output": deck}}}, set()),
        )
        for record, expected in cases:
            for trace in (record, {"observations": [record]}):
                with self.subTest(trace=trace):
                    self.assertEqual(trace_content_types(trace, content, allow_media=True, langfuse_io=True), expected)


class LangfuseContentPaginationTests(SimpleTestCase):
    def test_lists_mcp_tool_with_explicit_operation_without_overriding_conversation_precedence(self):
        provider = LangfuseTraceProvider()
        traces = {
            "mcp-tool": {"type": "TOOL", "metadata": {"attributes": {
                "openinference.span.kind": "MCP", "gen_ai.operation.name": "execute_tool",
            }}},
            "plain-tool": {"type": "GENERATION", "metadata": {"attributes": {
                "gen_ai.operation.name": "execute_tool",
            }}},
            "normalized-chat": {"type": "GENERATION", "metadata": {"attributes": {
                "gen_ai.operation.name": "execute_tool",
                "aivision.normalization.sources": {"gen_ai.operation.name": "langfuse.observation.type"},
            }}},
            "mcp-name": {"type": "TOOL", "metadata": {"attributes": {
                "agentic.tool.raw_name": " ", "gen_ai.tool.name": "mcp__filesystem__read",
            }}},
        }

        def respond(request):
            path = request.url.path
            if path == "/api/public/traces":
                return Response(200, json={"data": [{"id": identifier} for identifier in traces],
                                           "meta": {"totalItems": len(traces)}})
            identifier = path.rsplit("/", 1)[-1]
            return Response(200, json={"id": identifier, "observations": [traces[identifier]]})

        client = AsyncClient(transport=MockTransport(respond))
        with patch("apps.core.views.get_langfuse_auth_header", return_value={}), patch(
            "apps.core.trace_query.langfuse.provider.httpx.AsyncClient", return_value=client,
        ):
            result = provider._list_traces_by_content(
                {"host": "https://langfuse.test"}, {},
                content=parse_content_filter({"content_types": "mcp,conversation", "content_mode": "any"}),
                allow_media=False, page=1, limit=10, keyword="", tags=[], trace_id=None,
            )
        self.assertEqual(result["data"], [
            {"id": "mcp-tool", "matchedContentTypes": ["mcp"]},
            {"id": "normalized-chat", "matchedContentTypes": ["conversation"]},
            {"id": "mcp-name", "matchedContentTypes": ["mcp"]},
        ])

    def test_complete_scan_finds_a_match_on_second_provider_page(self):
        provider = LangfuseTraceProvider()
        previous = [{"id": f"earlier-{i}", "input": "other"} for i in range(100)]
        source = {"id": "match", "input": "report"}
        responses = [
            {"data": previous, "meta": {"totalItems": 101}},
            {"data": [source], "meta": {"totalItems": 101}},
            {"id": "match", "observations": [
                {"type": "TOOL", "metadata": {"attributes": {"agentic.tool.type": "mcp"}}},
                {"type": "TOOL", "output": {"artifacts": [{"filename": "report.html"}]}},
            ]},
        ]
        get = Mock(side_effect=[Response(200, json=payload) for payload in responses])
        client = AsyncClient(transport=MockTransport(get))
        with patch("apps.core.views.get_langfuse_auth_header", return_value={}), patch(
            "apps.core.trace_query.langfuse.provider.httpx.AsyncClient", return_value=client,
        ):
            result = provider._list_traces_by_content(
                {"host": "https://langfuse.test"}, {"filter": "scoped"},
                content=parse_content_filter({"content_types": "html,mcp"}), allow_media=True,
                page=1, limit=1, keyword="report", tags=[], trace_id=None,
            )
        self.assertEqual(result["meta"]["totalItems"], 1)
        self.assertEqual(result["data"], [{**source, "matchedContentTypes": ["html", "mcp"]}])
        params = get.call_args_list[1].args[0].url.params
        self.assertEqual(params["filter"], "scoped")
        self.assertEqual(params["page"], "2")

    def test_scan_limits_fail_instead_of_showing_partial_counts(self):
        provider = LangfuseTraceProvider()
        response = Response(200, json={"data": [], "meta": {"totalItems": 501}})
        client = AsyncClient(transport=MockTransport(lambda _request: response))
        with patch("apps.core.views.get_langfuse_auth_header", return_value={}), patch(
            "apps.core.trace_query.langfuse.provider.httpx.AsyncClient", return_value=client,
        ):
            with self.assertRaises(TraceQueryServiceError) as error:
                provider._list_traces_by_content(
                    {"host": "https://langfuse.test"}, {},
                    content=parse_content_filter({"content_types": "mcp"}), allow_media=True,
                    page=1, limit=1, keyword="", tags=[], trace_id=None,
                )
        self.assertEqual(error.exception.code, 3036)
