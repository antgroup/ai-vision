"""Only visible excerpts may contribute to judgments, pairings and review."""

import hashlib
import json
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase, override_settings

from apps.core.services import insight_agent, insight_analysis, insight_evidence
from apps.core.services.insight_cohort import link_comparisons
from apps.core.services.insight_source import _sample
from apps.core.tests.test_hermes_turn_io import detail as hermes_detail
from apps.core.tests.test_insight_agent import decision
from apps.core.tests.test_native_query import trace
from apps.core.tests.test_native_trace_summary import environment_trace
from apps.core.tests.test_primary_agent_io import agent_tree, message
from apps.core.trace_query.native_query import NativeTraceWindow
from apps.core.trace_query.signoz.read_model import projection_context


def preview(index, prompt, answer, attr="langfuse.trace.output"):
    detail = trace(index)
    detail["spans"][0]["attributes"].update(
        {"langfuse.trace.input": prompt, attr: answer}
    )
    window = NativeTraceWindow([detail], project_id="space", include_previews=True)
    return _sample(window.rows[0])


@override_settings(AGENTLENS_BASE_URL="https://trial.invalid", AGENTLENS_TOKEN="test")
class VisibleEvidenceTests(SimpleTestCase):
    def setUp(self):
        self.post = self.enterContext(patch.object(insight_analysis.requests, "post"))

    def judge(self, samples):
        self.post.return_value = decision(
            {
                "assessments": [
                    [i, "provided", "Check", "Completed", False]
                    for i in range(len(samples))
                ]
            }
        )
        return insight_analysis.assess_tasks(
            space_id="space", model_connection_uuid="test", samples=samples
        )

    def test_internal_only_previews_cannot_prove_task_completion(self):
        for attr in ("langfuse.trace.output", "gen_ai.output.messages"):
            for part in (
                {"type": "thinking", "text": "InternalOnly"},
                {"type": "reasoning", "content": "InternalOnly" * 200},
                {"type": "function_call", "arguments": "InternalOnly"},
            ):
                with self.subTest(attr=attr, kind=part["type"]):
                    message = {"role": "assistant", "parts": [part]}
                    row = preview(1, "Check", json.dumps([message]), attr)
                    [result] = self.judge([row])
                    self.assertNotIn("InternalOnly", str(self.post.call_args))
                    self.assertEqual(result["outcome"], "unknown")
                    self.assertNotIn("Completed", result["reason"])

    def test_plaintext_projection_must_not_strip_internal_type_or_role(self):
        # v33 flattened typed internal content into unmarked plain text.
        old_context = hashlib.sha256(
            b'{"prices":[],"semantics":"native-trace-summary-v33-user-id-text"}'
        ).hexdigest()
        self.assertNotEqual(projection_context([]), old_context)
        hidden = {"type": "thinking", "content": "InternalOnly"}
        for value in (
            [hidden],
            {"messages": [{"role": "system", "content": "InternalOnly"}]},
            {"args": [hidden]},
            {"role": "analysis", "content": "InternalOnly"},
            {"type": "reasoning_summary", "content": "InternalOnly"},
        ):
            with self.subTest(value=value):
                row = preview(1, "Check", json.dumps(value))
                [result] = self.judge([row])
                self.assertNotIn("InternalOnly", str(self.post.call_args))
                self.assertEqual(result["outcome"], "unknown")

    def test_incompatible_message_directions_cannot_supply_visible_evidence(self):
        for field, role, kind in (
            ("input", "assistant", "output_text"),
            ("output", "user", "input_text"),
        ):
            message = {"role": role, "content": "Wrong speaker"}
            for value in (
                message,
                [{"role": "user", "content": "Earlier"}, message],
                {"messages": [message]},
                {"role": role, "messages": [{"content": "Wrong speaker"}]},
                {"args": [message]},
                {"parts": [{"type": kind, "text": "Wrong speaker"}]},
                {"content": [message]},
                {"role": role, "content": ""},
                {"role": role, "content": "Wrong speaker" * 200},
            ):
                with self.subTest(field=field, value=value):
                    pair = {"input": "Release?", "output": "Approved"}
                    pair[field] = json.dumps(value)
                    row = preview(1, pair["input"], pair["output"])
                    self.assertEqual(
                        insight_analysis._excerpt(0, row)[field], "[redacted]"
                    )
                    [judgment] = self.judge([row])
                    self.assertNotIn("Wrong speaker", str(self.post.call_args))
                    self.assertEqual(judgment, {"outcome": "unknown", "reason": ""})

    def test_only_selected_speaker_affects_visible_evidence(self):
        history = [
            {"role": "assistant", "content": "Earlier"},
            {"role": "user", "content": "Release?"},
        ]
        answer = {"role": "assistant", "content": "Approved"}
        row = preview(1, history, {"messages": [*history, answer]})
        self.assertEqual((row["input"], row["output"]), ("Release?", "Approved"))
        [judgment] = self.judge([row])
        self.assertEqual(judgment["outcome"], "success")

    def test_only_generated_direction_markers_apply_to_evidence(self):
        literal = '{"content":"literal JSON","directionMismatch":true}'
        answer = {"role": "assistant", "content": literal, "directionMismatch": True}
        row = preview(1, "Read", answer)
        self.assertEqual(row["output"], literal)
        self.assertFalse(row["truncated"])
        row = preview(
            1, "Read", {"role": "user", "content": "Wrong", "directionMismatch": False}
        )
        self.assertEqual(row["output"], "[redacted]")

    def test_nested_parts_preserve_visible_text_in_every_model_excerpt(self):
        parts = [
            {"type": "internal_reasoning", "text": "InternalOnly"},
            {"type": "text", "text": "Public"},
            {"type": "output_text", "text": "answer"},
        ]
        message = json.dumps({"messages": [{"role": "assistant", "parts": parts}]})
        row = preview(
            1,
            json.dumps({"parts": [{"type": "input_text", "text": "Check"}]}),
            json.dumps({"result": message, "debug": "InternalOnly"}),
        )
        [result] = self.judge([row])
        self.assertEqual(result["outcome"], "success")
        self.post.return_value = decision(
            {
                "labels": [
                    {
                        "label": 1,
                        "topic": "Review",
                        "subtopic": "Read",
                        "description": "Check",
                    }
                ],
                "rows": [[0, 1]],
            }
        )
        insight_analysis.analyze_traces(
            space_id="space",
            model_connection_uuid="test",
            samples=[row],
            question="What?",
        )
        for call in self.post.call_args_list:
            batch = call.kwargs["json"]["test_input"]["spans"][0]["batch"]
            self.assertNotIn("InternalOnly", str(batch))
            self.assertEqual(batch["samples"][0]["input"], "Check")
            self.assertEqual(batch["samples"][0]["output"], "Public\nanswer")

    def test_scalar_answers_and_quoted_prose_survive_extraction(self):
        for value, expected in (
            ('{"result":42}', "42"),
            ('{"answer":false}', "false"),
            ("[1, 2, 3]", "[1, 2, 3]"),
            ('"Hello" is a greeting.', '"Hello" is a greeting.'),
        ):
            with self.subTest(value=value):
                prompt = {
                    "args": [
                        {"role": "system", "content": "InternalOnly"},
                        {"role": "user", "content": "Check"},
                    ]
                }
                self.judge([preview(1, json.dumps(prompt), value)])
                [row] = self.post.call_args.kwargs["json"]["test_input"]["spans"][0][
                    "batch"
                ]["samples"]
                self.assertEqual(row["input"], "Check")
                self.assertEqual(row["output"], expected)

    def test_media_missing_from_matching_captions_prevents_pairing(self):
        rows = []
        for index, answer in enumerate(("Yes", "No")):
            image = {
                "type": "image_url",
                "image_url": f"https://test.invalid/{index}.png",
            }
            caption = {"type": "text", "text": "Check this picture"}
            prompt = [{"role": "user", "content": [image, caption]}]
            rows.append(preview(index, prompt, answer))
            self.assertEqual(rows[-1]["input"], "Check this picture")
            result = preview(index, "Draw", [{"role": "assistant", "content": [image]}])
            [judgment] = self.judge([result])
            self.assertEqual(judgment["outcome"], "unknown")
        self.assertEqual(list(insight_analysis.contrasts(rows)), [])

    def test_sidecar_and_argument_media_prevent_contrasts(self):
        for shape in ("attachments", "parts", "args"):
            with self.subTest(shape=shape):
                rows = []
                for i, reply in enumerate(("Yes", "No")):
                    image = {
                        "type": "image_url",
                        "image_url": f"https://test.invalid/{i}",
                    }
                    prompt = (
                        {"args": ["Caption", image]}
                        if shape == "args"
                        else {
                            "messages": [
                                {"role": "user", "content": "Caption", shape: [image]}
                            ]
                        }
                    )
                    sample = preview(i, prompt, reply)
                    self.assertEqual(sample["input"], "Caption")
                    self.assertTrue(sample["truncated"])
                    rows.append(sample)
                self.assertEqual(list(insight_analysis.contrasts(rows)), [])

    def test_derived_captions_do_not_hide_selected_media_or_inherit_history(self):
        def sample(detail):
            window = NativeTraceWindow(
                [detail], project_id="space", include_previews=True
            )
            self.assertTrue(window.rows[0]["ioPreview"]["inputSource"])
            return _sample(window.rows[0])

        images = [
            {"type": "image_url", "image_url": f"https://test.invalid/{i}"}
            for i in range(2)
        ]
        for source in ("primary", "inline", "hermes", "pilot"):
            with self.subTest(source=source):
                rows = []
                for i, reply in enumerate(("Yes", "No")):
                    image = images[i]
                    blocks = [{"type": "text", "text": "Caption"}, image]
                    prompt = message("user", "Caption", attachments=[image])
                    if source == "hermes":
                        detail = hermes_detail(second_reply=reply)
                        attrs = detail["spans"][-1]["attributes"]
                        attrs["llm.input_messages.0.message.content"] = blocks
                    elif source == "pilot":
                        detail = environment_trace(
                            {
                                "gen_ai.span.kind": "ENTRY",
                                "gen_ai.input.messages": [prompt],
                                "gen_ai.output.messages": [message("assistant", reply)],
                            },
                            resource={"service.namespace": "loongsuite-pilot"},
                        )
                        detail["spans"][0]["name"] = "enter_ai_application_system"
                    else:
                        detail = agent_tree(
                            input_messages=[
                                message("user", blocks)
                                if source == "inline"
                                else prompt
                            ],
                            output_messages=[message("assistant", reply)],
                        )
                    row = sample(detail)
                    self.assertEqual((row["input"], row["output"]), ("Caption", reply))
                    self.assertTrue(row["truncated"])
                    rows.append(row)
                self.assertEqual(list(insight_analysis.contrasts(rows)), [])

        detail = hermes_detail()
        attrs = detail["spans"][-1]["attributes"]
        attrs["llm.input_messages.0.message.attachments"] = images
        attrs["llm.input_messages.1.message.role"] = "user"
        attrs["llm.input_messages.1.message.content"] = "Current"
        row = sample(detail)
        self.assertEqual(row["input"], "Current")
        self.assertFalse(row["truncated"])

        for old, current in ((images, []), ([], images)):
            detail = agent_tree(
                input_messages=[message("user", "Current")],
                output_messages=[
                    message("assistant", "Old", attachments=old),
                    message("assistant", "Answer", attachments=current),
                ],
            )
            row = sample(detail)
            self.assertEqual(row["output"], "Answer")
            self.assertEqual(row["truncated"], bool(current))

    def test_an_earlier_attachment_or_a_literal_name_does_not_hide_a_plain_request(
        self,
    ):
        image = {"type": "image_url", "image_url": "https://demo.invalid/old"}
        for field in ("attachments", "content", "parts"):
            prompt = [
                {"role": "user", field: [image]},
                {"role": "user", "content": "Explain aivision_media_error"},
            ]
            for value in (prompt, {"messages": prompt}):
                samples = [
                    preview(i, value, text) for i, text in enumerate(("yes", "no"))
                ]
                self.assertEqual(list(insight_analysis.contrasts(samples)), [(0, 1)])

    def test_native_redaction_never_links_different_media_as_a_contrast(self):
        for prompt in (
            "read data:image/png;base64,",
            "read [ReDaCtEd]",
            "read [MASKED]",
            "read [filtered: attachment]",
            "read this",
        ):
            with self.subTest(prompt=prompt):
                samples = [
                    preview(
                        i, prompt + (f"{i}ABC" if prompt.endswith(",") else ""), answer
                    )
                    for i, answer in enumerate(("failed", "done"))
                ]
                rows = [
                    SimpleNamespace(
                        trace_id=sample["trace_id"],
                        outcome="problem" if not i else "success",
                        category="Read" if not i else "",
                        comparison_id="",
                        truncated=False,
                    )
                    for i, sample in enumerate(samples)
                ]
                link_comparisons(samples, rows)
                valid = prompt == "read this"
                self.assertEqual(rows[0].comparison_id, "trace-0001" if valid else "")
                self.assertEqual(
                    list(insight_analysis.contrasts(samples)), [(0, 1)] if valid else []
                )

    def test_only_redacted_outputs_cannot_supply_a_task_result(self):
        for output in (
            "[REDACTED]",
            "[redacted] [REDACTED]",
            "[masked]",
            "[FILTERED: private field]",
            '{"api_key":"private"}',
        ):
            with self.subTest(output=output):
                [judgment] = self.judge([preview(1, "Check", output)])
                self.assertEqual(judgment["outcome"], "unknown")
                self.assertNotIn("Completed", judgment["reason"])

    def review(self, value, status="OK"):
        detail = trace(1)
        detail["meta"] = {"complete": True, "expectedSpanCount": 1}
        span = detail["spans"][0]
        span["status"] = {"code": status}
        span["attributes"] = {
            "gen_ai.operation.name": "execute_tool",
            "gen_ai.tool.call.result": value,
        }
        [node] = insight_evidence._select(detail, detail["traceId"])
        job = SimpleNamespace(
            space=SimpleNamespace(uuid="space"),
            connection_for=lambda node: "model",
            question="Why?",
            direction="negative",
        )
        window = SimpleNamespace(job=job, trace=None, renew=lambda: None)
        session = insight_agent.Session(window)
        session.selected = {
            "case": {"category": "Read", "subcategory": "Failed"},
            "opposite": {},
        }
        session.references = [
            {"trace_id": detail["traceId"], "span_id": node.pop("span_id")}
        ]
        session.observations = [{"role": "target", "spans": [dict(node, ref=1)]}]
        self.post.return_value = decision(
            {
                "action": "finish",
                "verdict": "supported",
                "finding": "Unverified guess",
                "next_step": "Check",
                "refs": [1],
            }
        )
        insight_agent._review({}, SimpleNamespace(context=session))
        return job.investigation

    def test_masked_tool_output_alone_never_supports_a_finding(self):
        for output in ("data:image/png;base64,AQID", "[ReDacTed]", "token=private"):
            with self.subTest(output=output):
                review = self.review(output)
                self.assertEqual(review["verdict"], "inconclusive")
                self.assertEqual(review["evidence"], [])
                self.assertNotIn("guess", str(review))
                self.post.assert_not_called()

    def test_actual_failure_or_visible_result_remains_reviewable(self):
        for output, status in (
            ("[REDACTED]", "ERROR"),
            ({"result": "Timed out", "args": "InternalOnly"}, "OK"),
            (
                {
                    "result": [
                        {"type": "text", "text": "Timed out"},
                        {"type": "thinking", "text": "InternalOnly"},
                    ]
                },
                "OK",
            ),
        ):
            with self.subTest(output=output, status=status):
                review = self.review(output, status)
                self.assertEqual(review["verdict"], "supported")
                self.assertEqual(review["evidence"][0]["span_id"], "span-1")
                self.assertNotIn("InternalOnly", str(self.post.call_args))
