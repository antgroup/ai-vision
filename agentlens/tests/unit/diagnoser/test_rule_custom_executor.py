import json
from datetime import date, datetime, timedelta, timezone

import pytest

from agentlens.diagnoser.base import ExecutorFailure
from agentlens.diagnoser.executors.rule.custom.executor import RuleCustomExecutor
from agentlens.diagnoser.executors.rule.custom.pool import CustomRuleWorkerPool
from agentlens.diagnoser.executors.rule.custom.validator import ValidationError
from agentlens.domain.enums import ExecutionStatus, Verdict
from agentlens.service.datasource.trace import Trace
from tests.unit.diagnoser.projection_factory import trace_from_dict


def _projection(agent_output: str = "hello"):
    return trace_from_dict(
        {
            "trace_id": "t-1",
            "runtime_type": "codex",
            "user_query": "test question",
            "agent_output": agent_output,
            "intent": "",
            "steps": [],
            "outcome": {"total_latency_ms": 100},
        }
    )


GOOD_CODE = """
def evaluate(trace):
    output = trace.get("agent_output", "")
    if output:
        return {"metrics": [{
            "name": "test_metric", "verdict": "good",
            "reason": "has output", "evidence": {}
        }]}
    return {"metrics": [{
        "name": "test_metric", "verdict": "bad",
        "reason": "no output", "evidence": {}
    }]}
"""

BAD_CODE = """
def evaluate(trace):
    return {"metrics": [{
        "name": "test_metric", "verdict": "bad",
        "reason": "low quality", "evidence": {"signal": "missing answer"}
    }]}
"""

RUNTIME_ERROR_CODE = """
def evaluate(trace):
    return 1 / 0
"""

INVALID_RETURN_CODE = """
def evaluate(trace):
    return "not a dict"
"""


def _spec(code: str) -> dict:
    return {
        "code": code,
        "metrics": [{"name": "test_metric", "desc": "Test"}],
    }


class TestRuleCustomExecutor:
    def test_returned_names_must_match_declared_names(self):
        code = """
def evaluate(trace):
    return {"metrics": [{
        "name": "quality", "verdict": "good", "reason": "ok", "evidence": {}
    }]}
"""
        executor = RuleCustomExecutor({"code": code, "metrics": [{"name": "diagnoser-name"}]})

        with pytest.raises(ExecutorFailure, match="声明指标"):
            executor.evaluate(_projection())

    def test_good_verdict_and_success_execution(self):
        result = RuleCustomExecutor(_spec(GOOD_CODE)).evaluate(_projection("hello"))

        assert result.verdict is Verdict.GOOD
        assert result.metrics[0].name == "test_metric"
        assert result.metrics[0].verdict is Verdict.GOOD
        assert result.execution.status is ExecutionStatus.SUCCEEDED

    def test_bad_verdict_and_metric_evidence(self):
        result = RuleCustomExecutor(_spec(BAD_CODE)).evaluate(_projection())

        assert result.verdict is Verdict.BAD
        assert result.metrics[0].reason == "low quality"
        assert result.metrics[0].evidence == {"signal": "missing answer"}

    def test_runtime_error_raises_structured_failure(self):
        executor = RuleCustomExecutor(_spec(RUNTIME_ERROR_CODE))

        with pytest.raises(ExecutorFailure) as exc_info:
            executor.evaluate(_projection())

        assert exc_info.value.code == "rule_runtime_error"
        assert "ZeroDivisionError" in exc_info.value.msg
        assert "code_hash" in exc_info.value.evidence

    def test_invalid_return_raises_structured_failure(self):
        executor = RuleCustomExecutor(_spec(INVALID_RETURN_CODE))

        with pytest.raises(ExecutorFailure) as exc_info:
            executor.evaluate(_projection())

        assert exc_info.value.code == "invalid_result"

    def test_missing_code_raises_at_init(self):
        with pytest.raises(ValidationError, match="code"):
            RuleCustomExecutor({"metrics": [{"name": "m"}]})

    def test_execution_evidence_includes_code_hash_and_duration(self):
        result = RuleCustomExecutor(_spec(GOOD_CODE)).evaluate(_projection())

        assert isinstance(result.execution.evidence["code_hash"], str)
        assert result.execution.evidence["execution_ms"] >= 0


class TestTraceInput:
    """Custom Rule reads one custom Trace contract for every runtime."""

    PROJECTION_CODE = """
def evaluate(trace):
    rows = trace.get("spans", [])
    row_count = len(rows)
    if trace.get("user_query"):
        return {"metrics": [{
            "name": "test", "verdict": "good",
            "reason": "projection mode", "evidence": {}
        }]}
    return {"metrics": [{
        "name": "test", "verdict": "good", "reason": "raw mode, N rows",
        "evidence": {"row_count": row_count}
    }]}
"""

    def _executor(self):
        return RuleCustomExecutor(
            {
                "code": self.PROJECTION_CODE,
                "metrics": [{"name": "test", "desc": "Test"}],
            }
        )

    def test_semantic_projection_is_exposed_alongside_spans(self):
        value = trace_from_dict(
            {
                "trace_id": "t-1",
                "runtime_type": "codex",
                "user_query": "hello",
                "agent_output": "hi",
            }
        )

        result = self._executor().evaluate(value)

        assert result.verdict is Verdict.GOOD
        assert result.metrics[0].reason == "projection mode"

    def test_custom_input_receives_the_same_span_rows_as_llm_templates(self):
        spans = [
            {"span_id": "s1", "name": "step1", "trace_id": "t-1"},
            {"span_id": "s2", "name": "step2", "trace_id": "t-1"},
        ]
        value = Trace(trace_id="t-1", runtime_type="other", spans=spans)

        result = self._executor().evaluate(value)

        assert result.metrics[0].reason.startswith("raw mode")
        assert result.metrics[0].evidence == {"row_count": 2}

    @pytest.mark.parametrize("execution_path", ["one_shot", "pool", "pool_fallback"])
    def test_source_dates_cross_worker_boundary_without_mutating_trace(
        self, monkeypatch, execution_path
    ):
        updated_at = datetime(2026, 10, 27, 17, 40, 21, 123456)
        observed_at = updated_at.replace(tzinfo=timezone(timedelta(hours=8)))
        spans = [
            {
                "span_id": "s1",
                "updated_at": updated_at,
                "attributes": {
                    "date": date(2026, 10, 27),
                    "observations": [observed_at, "回答", True, 3, None],
                },
            }
        ]
        trace = Trace(trace_id="t-1", runtime_type="other", spans=spans)
        code = """
def evaluate(trace):
    return {"metrics": [{
        "name": "test", "verdict": "good", "evidence": {"span": trace["spans"][0]}
    }]}
"""
        pool = None if execution_path == "one_shot" else CustomRuleWorkerPool(size=1)
        if execution_path == "pool":
            pool.start()
        monkeypatch.setattr(
            "agentlens.diagnoser.executors.rule.custom.executor.get_custom_rule_worker_pool",
            lambda: pool,
        )
        try:
            result = RuleCustomExecutor({"code": code, "metrics": [{"name": "test"}]}).evaluate(
                trace
            )
        finally:
            if pool is not None:
                pool.stop()

        assert result.execution.status is ExecutionStatus.SUCCEEDED
        assert result.metrics[0].evidence == {
            "span": {
                "span_id": "s1",
                "updated_at": "2026-10-27T17:40:21.123456",
                "attributes": {
                    "date": "2026-10-27",
                    "observations": ["2026-10-27T17:40:21.123456+08:00", "回答", True, 3, None],
                },
            }
        }
        assert trace.spans is spans
        assert spans[0]["updated_at"] is updated_at
        assert spans[0]["attributes"]["observations"][0] is observed_at

    @pytest.mark.parametrize("trial", [False, True], ids=["formal", "trial"])
    @pytest.mark.parametrize("mode", ["langfuse_only", "dual_present"])
    def test_saved_python_rules_read_langfuse_generation_output_without_genai_duplication(
        self, trial, mode
    ):
        from unittest.mock import MagicMock

        from agentlens.diagnoser.base import execute_with_applicability
        from agentlens.diagnoser.executors.rule.custom.trial import project_trial_input
        from agentlens.infra.signoz.ob_client import SignozObClient
        from agentlens.service.datasource.signoz import TraceStore

        attrs = {
            "langfuse.observation.type": "generation",
            "langfuse.observation.input": "What is Langfuse?",
            "langfuse.observation.output": "model-reply",
        }
        if mode == "dual_present":
            attrs["gen_ai.output.messages"] = [{"role": "assistant", "content": "model-reply"}]

        physical_rows = [
            {
                "trace_id": "trace-lf-rule",
                "span_id": "span-gen",
                "parent_span_id": "",
                "span_name": "Chat",
                "attributes": json.dumps(attrs),
            },
            {
                "trace_id": "trace-lf-rule",
                "span_id": "span-ret",
                "parent_span_id": "span-gen",
                "span_name": "Retrieve",
                "attributes": json.dumps(
                    {
                        "langfuse.observation.type": "retriever",
                        "langfuse.observation.output": "retrieved-docs",
                    }
                ),
            },
        ]
        engine = MagicMock()
        connection = engine.connect.return_value.__enter__.return_value
        connection.execute.return_value.mappings.return_value.all.return_value = physical_rows
        store = TraceStore(SignozObClient("unused", engine=engine))
        rows = store.read_explicit_trace_rows(
            {
                "query": {"table": "signoz_traces"},
                "space_column": "space_id",
                "space_filter": "space-1",
                "agent_product_column": "agent_product",
                "agent_product_filter": "langfuse",
            },
            ["trace-lf-rule"],
        )
        if trial:
            sample = json.loads(json.dumps({"runtime_type": "other", "spans": rows}))
            trace = project_trial_input(sample)
        else:
            trace = Trace(trace_id="trace-lf-rule", runtime_type="other", spans=rows)

        picker_get_rule = """
def evaluate(trace):
    spans = trace.get("spans") or []
    matches = [
        span.get("attributes.gen_ai.output.messages")
        for span in spans
        if span.get("name") == "Chat"
    ]
    raw = matches[-1] if matches else None
    retriever_msg = spans[1].get("attributes.gen_ai.output.messages")
    answer = json.loads(raw)[0]["content"] if raw else ""
    ok = answer == "model-reply" and retriever_msg is None
    return {"metrics": [{
        "name": "quality",
        "verdict": "good" if ok else "bad",
        "reason": answer or "missing",
        "evidence": {"retriever_msg": retriever_msg},
    }]}
"""
        direct_index_rule = """
def evaluate(trace):
    answer = json.loads(trace["spans"][0]["attributes.gen_ai.output.messages"])[0]["content"]
    prompt = json.loads(trace["spans"][0]["attributes.gen_ai.input.messages"])[0]["content"]
    ok = len(answer.strip()) > 10 and prompt == "What is Langfuse?"
    return {"metrics": [{
        "name": "quality",
        "verdict": "good" if ok else "bad",
        "reason": answer,
        "evidence": {"length": len(answer.strip())},
    }]}
"""
        for code in (picker_get_rule, direct_index_rule):
            executor = RuleCustomExecutor({"code": code, "metrics": [{"name": "quality"}]})
            result = execute_with_applicability(executor, trace)
            assert result.execution.status is ExecutionStatus.SUCCEEDED
            assert result.verdict is Verdict.GOOD
            assert result.metrics[0].reason == "model-reply"

        # Original Trace spans and to_python_value() must remain unmutated.
        if mode == "langfuse_only":
            assert "attributes.gen_ai.output.messages" not in trace.spans[0]
            assert "attributes.gen_ai.input.messages" not in trace.spans[0]
            assert trace.to_python_value()["spans"] is trace.spans

    def test_saved_python_rule_preserves_explicit_genai_and_nested_attributes(self):
        spans = [
            {
                "span_id": "s-explicit",
                "name": "Explicit",
                "attributes.langfuse.observation.type": "generation",
                "attributes.gen_ai.output.messages": json.dumps(
                    [{"role": "assistant", "content": "explicit-reply"}]
                ),
                "attributes.langfuse.observation.output": "fallback-reply",
            },
            {
                "span_id": "s-nested",
                "name": "Nested",
                "attributes": {
                    "langfuse.observation.type": "generation",
                    "langfuse.observation.output": "nested-reply",
                },
            },
        ]
        trace = Trace(trace_id="t-nested", runtime_type="other", spans=spans)
        code = """
def evaluate(trace):
    first = json.loads(trace["spans"][0]["attributes.gen_ai.output.messages"])[0]["content"]
    second = json.loads(trace["spans"][1]["attributes"]["gen_ai.output.messages"])[0]["content"]
    return {"metrics": [{
        "name": "quality",
        "verdict": "good" if first == "explicit-reply" and second == "nested-reply" else "bad",
        "reason": first + "|" + second,
        "evidence": {},
    }]}
"""
        result = RuleCustomExecutor({"code": code, "metrics": [{"name": "quality"}]}).evaluate(
            trace
        )
        assert result.verdict is Verdict.GOOD
        assert result.metrics[0].reason == "explicit-reply|nested-reply"
        assert "gen_ai.output.messages" not in spans[1]["attributes"]

    @pytest.mark.parametrize("trial", [False, True], ids=["formal", "trial"])
    @pytest.mark.parametrize("mode", ["langfuse_only", "dual_present"])
    @pytest.mark.parametrize(
        ("encoded_raw", "expected_content"),
        [('""', ""), ('"   "', "   ")],
        ids=["json_empty_string", "json_whitespace_string"],
    )
    def test_saved_python_rules_preserve_wrapper_for_json_encoded_empty_langfuse_io(
        self, trial, mode, encoded_raw, expected_content
    ):
        from unittest.mock import MagicMock

        from agentlens.diagnoser.base import execute_with_applicability
        from agentlens.diagnoser.executors.rule.custom.trial import project_trial_input
        from agentlens.infra.signoz.ob_client import SignozObClient
        from agentlens.service.datasource.signoz import TraceStore

        attrs: dict[str, object] = {
            "langfuse.observation.type": "generation",
            "langfuse.observation.input": encoded_raw,
            "langfuse.observation.output": encoded_raw,
        }
        if mode == "dual_present":
            attrs["gen_ai.input.messages"] = json.dumps(
                [{"role": "user", "content": expected_content}], ensure_ascii=False
            )
            attrs["gen_ai.output.messages"] = json.dumps(
                [{"role": "assistant", "content": expected_content}], ensure_ascii=False
            )

        physical_rows = [
            {
                "trace_id": "trace-lf-empty",
                "span_id": "span-gen",
                "parent_span_id": "",
                "span_name": "Chat",
                "attributes": json.dumps(attrs),
            }
        ]
        engine = MagicMock()
        connection = engine.connect.return_value.__enter__.return_value
        connection.execute.return_value.mappings.return_value.all.return_value = physical_rows
        store = TraceStore(SignozObClient("unused", engine=engine))
        rows = store.read_explicit_trace_rows(
            {
                "query": {"table": "signoz_traces"},
                "space_column": "space_id",
                "space_filter": "space-1",
                "agent_product_column": "agent_product",
                "agent_product_filter": "langfuse",
            },
            ["trace-lf-empty"],
        )
        if trial:
            sample = json.loads(json.dumps({"runtime_type": "other", "spans": rows}))
            trace = project_trial_input(sample)
        else:
            trace = Trace(trace_id="trace-lf-empty", runtime_type="other", spans=rows)

        direct_index_rule = """
def evaluate(trace):
    output_msgs = json.loads(trace["spans"][0]["attributes.gen_ai.output.messages"])
    input_msgs = json.loads(trace["spans"][0]["attributes.gen_ai.input.messages"])
    answer = output_msgs[0]["content"]
    return {"metrics": [{
        "name": "quality",
        "verdict": "bad" if len(answer.strip()) <= 10 else "good",
        "reason": "answer length checked",
        "evidence": {
            "length": len(answer.strip()),
            "output_role": output_msgs[0]["role"],
            "input_role": input_msgs[0]["role"],
            "input_content": input_msgs[0]["content"],
        },
    }]}
"""
        presence_rule = """
def evaluate(trace):
    span = (trace.get("spans") or [{}])[0]
    has_output = span.get("attributes.gen_ai.output.messages") is not None
    has_input = span.get("attributes.gen_ai.input.messages") is not None
    return {"metrics": [{
        "name": "quality",
        "verdict": "good" if (has_output and has_input) else "bad",
        "reason": "field presence checked",
        "evidence": {"has_output": has_output, "has_input": has_input},
    }]}
"""
        direct_result = execute_with_applicability(
            RuleCustomExecutor({"code": direct_index_rule, "metrics": [{"name": "quality"}]}),
            trace,
        )
        assert direct_result.execution.status is ExecutionStatus.SUCCEEDED
        assert direct_result.verdict is Verdict.BAD
        assert direct_result.metrics[0].evidence == {
            "length": 0,
            "output_role": "assistant",
            "input_role": "user",
            "input_content": expected_content,
        }

        presence_result = execute_with_applicability(
            RuleCustomExecutor({"code": presence_rule, "metrics": [{"name": "quality"}]}),
            trace,
        )
        assert presence_result.execution.status is ExecutionStatus.SUCCEEDED
        assert presence_result.verdict is Verdict.GOOD
        assert presence_result.metrics[0].evidence == {"has_output": True, "has_input": True}

    @pytest.mark.parametrize(
        "raw_value",
        [None, "", "null", "0", "false", "[]", "{}", '{"messages": []}'],
        ids=[
            "none",
            "raw_empty",
            "json_null",
            "zero",
            "false",
            "empty_list",
            "empty_dict",
            "empty_messages",
        ],
    )
    def test_saved_python_rules_do_not_synthesize_aliases_for_raw_empty_or_non_string_scalars(
        self, raw_value
    ):
        from agentlens.diagnoser.executors.rule.custom.executor import rule_trace_input

        span: dict[str, object] = {
            "span_id": "s-gen",
            "name": "Chat",
            "attributes.langfuse.observation.type": "generation",
            "attributes.langfuse.observation.output": raw_value,
            "attributes.langfuse.observation.input": raw_value,
        }
        trace_dict = rule_trace_input(Trace(trace_id="t-empty", runtime_type="other", spans=[span]))
        assert "attributes.gen_ai.output.messages" not in trace_dict["spans"][0]
        assert "attributes.gen_ai.input.messages" not in trace_dict["spans"][0]
