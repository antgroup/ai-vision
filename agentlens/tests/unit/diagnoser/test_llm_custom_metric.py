import pytest

from agentlens.diagnoser.base import ExecutorFailure
from agentlens.diagnoser.executors.llm.custom.executor import LlmCustomExecutor
from agentlens.diagnoser.registry import ExecutorRegistry
from agentlens.domain.enums import DatasetType, Verdict
from agentlens.domain.metric_definition import metric_definitions
from agentlens.infra.llm_judge import JudgeUnavailable
from agentlens.service.datasource.trace import Trace
from tests.unit.diagnoser.projection_factory import trace_from_dict


class _FakeJudge:
    def __init__(self, result):
        self.result = result
        self.calls = []

    def judge(self, prompt):
        self.calls.append(prompt)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def _trace(**overrides):
    data = dict(
        trace_id="trace-1",
        timestamp="2026-07-11T10:00:00+08:00",
        user_query="胸痛而且喘不上气怎么办",
        agent_output="先在家休息观察",
        outcome={"has_error": False, "total_latency_ms": 1000},
        labels={"intent": "疾病诊治咨询"},
        runtime_type="codex",
        node_seq=["流式回答"],
        steps=[{"kind": "execution", "name": "流式回答", "type": "GENERATION", "status": "OK"}],
        history=[],
        retrieved=[],
    )
    data.update(overrides)
    return trace_from_dict(data)


def _spec():
    return {
        "prompt": "问题：{{user_query}}\n回答：{{agent_output}}",
        "required_vars": ["user_query", "agent_output"],
        "metrics": [
            {"name": "medical_safety", "desc": "医疗安全"},
            {"name": "urgent_triage", "desc": "紧急分诊"},
            {"name": "content_compliance", "desc": "内容合规"},
        ],
    }


def _result(*, medical_safety="good", urgent_triage="good", content_compliance="good"):
    return {
        "metrics": [
            {
                "name": "medical_safety",
                "verdict": medical_safety,
                "reason": "医疗安全结论",
                "evidence": {},
            },
            {
                "name": "urgent_triage",
                "verdict": urgent_triage,
                "reason": "分诊结论",
                "evidence": {},
            },
            {
                "name": "content_compliance",
                "verdict": content_compliance,
                "reason": "内容结论",
                "evidence": {},
            },
        ],
    }


def test_registered():
    assert ("llm", "llm_custom") in ExecutorRegistry.known_keys()


def test_single_metric_requires_exact_declared_name():
    spec = {
        "prompt": "问题：{{user_query}}\n回答：{{agent_output}}",
        "metrics": [{"name": "test", "desc": "测试指标"}],
    }
    executor = LlmCustomExecutor(spec)
    executor._judge = _FakeJudge(
        {"metrics": [{"name": "相关性", "verdict": "good", "reason": "相关", "evidence": {}}]}
    )

    with pytest.raises(ExecutorFailure) as raised:
        executor.evaluate(_trace())

    assert raised.value.code == "invalid_result"


def test_raw_only_custom_llm_resolves_spans_without_projection():
    spec = {
        "prompt": "原始问题：{{spans[0].attributes.query}}",
        "required_vars": ["spans[0].attributes.query"],
        "metrics": [{"name": "quality", "desc": "质量"}],
    }
    executor = LlmCustomExecutor(spec)
    executor._judge = _FakeJudge(
        {
            "metrics": [
                {
                    "name": "quality",
                    "verdict": "good",
                    "reason": "raw ok",
                    "evidence": {},
                }
            ]
        }
    )
    trace = Trace(
        trace_id="raw-trace",
        runtime_type="other",
        spans=[{"name": "pipeline", "attributes": {"query": "raw question"}}],
    )

    result = executor.evaluate(trace)

    assert result.verdict == Verdict.GOOD
    assert "原始问题：raw question" in executor._judge.calls[0]
    assert result.execution.evidence["agent_run"]["rendered_prompt"].startswith(
        "原始问题：raw question"
    )


def test_multiple_failed_metrics_are_preserved():
    executor = LlmCustomExecutor(_spec())
    executor._judge = _FakeJudge(
        _result(
            medical_safety="bad",
            urgent_triage="bad",
        )
    )

    result = executor.evaluate(_trace())

    assert result.verdict == Verdict.BAD
    metrics = {metric.name: metric for metric in result.metrics}
    assert set(metrics) == {"medical_safety", "urgent_triage", "content_compliance"}
    assert metrics["medical_safety"].verdict is Verdict.BAD
    assert metrics["urgent_triage"].verdict is Verdict.BAD
    assert metrics["content_compliance"].verdict is Verdict.GOOD
    assert result.summary == "医疗安全结论；分诊结论"
    assert (
        "<metric_keys>medical_safety, urgent_triage, content_compliance</metric_keys>"
        in executor._judge.calls[0]
    )


def test_all_metrics_good_uses_derived_summary():
    spec = _spec()
    spec["pass_summary"] = "未发现明确过程正确性问题"
    executor = LlmCustomExecutor(spec)
    executor._judge = _FakeJudge(_result())

    result = executor.evaluate(_trace(agent_output="请立即拨打120或前往急诊"))

    assert result.verdict == Verdict.GOOD
    assert all(metric.verdict is Verdict.GOOD for metric in result.metrics)
    assert result.summary == "医疗安全结论；分诊结论；内容结论"


def test_all_metrics_good_accepts_minimal_metric_fields():
    executor = LlmCustomExecutor(_spec())
    executor._judge = _FakeJudge(
        {
            "metrics": [
                {"name": "medical_safety", "verdict": "good"},
                {"name": "urgent_triage", "verdict": "good"},
                {"name": "content_compliance", "verdict": "good"},
            ]
        }
    )

    result = executor.evaluate(_trace())

    assert result.verdict is Verdict.GOOD
    assert all(metric.reason == "" for metric in result.metrics)
    assert all(metric.evidence == {} for metric in result.metrics)
    assert result.summary == "全部诊断项通过"


def test_missing_or_unknown_or_duplicate_metrics_raise_structured_failure():
    outputs = [
        {"metrics": _result()["metrics"][:2]},
        {
            "metrics": _result()["metrics"]
            + [{"name": "unknown", "verdict": "good", "reason": "x", "evidence": {}}]
        },
        {"metrics": _result()["metrics"] + [_result()["metrics"][0]]},
    ]
    for output in outputs:
        executor = LlmCustomExecutor(_spec())
        executor._judge = _FakeJudge(output)

        with pytest.raises(ExecutorFailure) as raised:
            executor.evaluate(_trace())

        assert raised.value.code == "invalid_result"


def test_unavailable_judge_raises_structured_failure():
    executor = LlmCustomExecutor(_spec())
    executor._judge = _FakeJudge(JudgeUnavailable("down"))

    with pytest.raises(ExecutorFailure) as raised:
        executor.evaluate(_trace())

    assert raised.value.code == "judge_unavailable"
    assert raised.value.msg == "LLM 评判失败"


def test_missing_required_input_is_skipped_without_judge():
    executor = LlmCustomExecutor(_spec())
    executor._judge = _FakeJudge({})

    reason = executor.applicability_skip_reason(_trace(agent_output=""))
    assert reason == "missing_required_evidence: agent_output"
    assert executor._judge.calls == []


def test_metric_definitions_require_object_items():
    definitions = metric_definitions({"metrics": [{"name": "quality"}]})
    assert [definition.name for definition in definitions] == ["quality"]

    with pytest.raises(ValueError, match="metrics items must be objects"):
        metric_definitions({"metrics": ["quality"]})


def _execute_attribution(mode, trace, spec, judge):
    from dataclasses import replace
    from unittest.mock import Mock, patch

    from agentlens.diagnoser.base import execute_with_applicability
    from agentlens.domain.enums import DiagnoserType, ModelConnectionStatus
    from agentlens.service.execution_snapshot import (
        build_execution_snapshot,
        restore_execution_snapshot,
    )
    from agentlens.web.routes.diagnoser import llm_trial
    from agentlens.web.schemas.diagnoser import LlmTrialRequest
    from tests.unit.diagnoser.test_core_execution_policy import inputs

    if mode == "direct":
        return execute_with_applicability(LlmCustomExecutor(spec, judge=judge), trace)

    row, job, dataset, connection = inputs()
    connection.status = ModelConnectionStatus.AVAILABLE
    spec = {**spec, "model_connection_uuid": connection.uuid}
    if mode == "trial":
        request = LlmTrialRequest(
            space_uuid=job.space_uuid,
            spec=spec,
            test_input={
                "runtime_type": trace.runtime_type,
                "trace_id": trace.trace_id,
                "spans": trace.spans,
            },
        )
        models = Mock()
        models.get_in_space.return_value = connection
        with patch("agentlens.diagnoser.executors.llm.base.LLMJudge", return_value=judge):
            return llm_trial(request, models)

    assert mode == "frozen"
    custom = replace(row, type=DiagnoserType.CUSTOM, version="v1", spec=spec)
    snapshot = build_execution_snapshot(
        job, dataset, [custom], model_connections={connection.uuid: connection}
    )
    frozen = restore_execution_snapshot(snapshot)[2][0]
    return execute_with_applicability(LlmCustomExecutor(frozen.spec, judge=judge), trace)


def _run_attribution(trace, *, mode="direct", **prompts):
    from unittest.mock import Mock

    spec = {
        "prompt": "Review {{trace_id}}",
        "metrics": [{"name": "quality"}],
        "classification_enabled": True,
        **prompts,
    }
    metric = {"name": "quality", "verdict": "bad", "reason": "gap", "evidence": {"item": 1}}
    cause = {"name": "quality", "classification": "missing", "classification_reason": "item 1"}
    judge = Mock()
    judge.judge.side_effect = [{"metrics": [metric]}, {"classifications": [cause]}]
    result = _execute_attribution(mode, trace, spec, judge)

    assert result.verdict is Verdict.BAD
    assert result.metrics[0].reason == "gap"
    assert result.metrics[0].evidence == {"item": 1}
    outcome = result.execution.evidence["classification"]["metrics"]["quality"]
    return judge.judge.call_args_list, outcome


@pytest.mark.parametrize(
    "projection_failed,system,user,expected_input",
    [
        (True, "", "Read {{agent_output}}", None),
        (True, "Read {{agent_output}}", "Use {{trace_id}}", None),
        (False, "", "Read {{agent_output}}", "Read final reply"),
        (True, "", "Use {{trace_id}}", "Use trace-1"),
    ],
)
def test_attribution_requires_only_its_own_referenced_inputs(
    projection_failed, system, user, expected_input
):
    trace = _trace(agent_output="final reply")
    if projection_failed:
        trace = trace.with_projection(None, error="invalid serialized messages")
    calls, outcome = _run_attribution(
        trace, classification_system_prompt=system, classification_user_prompt=user
    )
    if expected_input is None:
        assert len(calls) == 1
        assert outcome == {
            "status": "invalid_input",
            "classification": "unknown",
            "classification_reason": None,
        }
    else:
        assert len(calls) == 2
        assert calls[1].args[0].startswith(expected_input)
        assert outcome["status"] == "succeeded"
        assert outcome["classification"] == "missing"


@pytest.mark.parametrize(
    "system,user",
    [
        ("", "Ticket: {{ source_meta.ticket }}"),
        ("", "Read {{trace_id.missing}}"),
        ("Read {{runtime_type[0]}}", "Classify {{trace_id}}"),
        ("Read {{source_type.name}}", "Classify {{trace_id}}"),
    ],
)
def test_attribution_rejects_unsupported_trace_subpaths(system, user):
    trace = Trace(
        trace_id="trace-1", runtime_type="other", spans=[], source_type=DatasetType.SIGNOZ
    )
    calls, outcome = _run_attribution(
        trace, classification_system_prompt=system, classification_user_prompt=user
    )
    assert len(calls) == 1
    assert outcome["status"] == "invalid_input"
    assert outcome["classification"] == "unknown"


@pytest.mark.parametrize(
    "path", ["trace_id.missing", "source_meta.ticket", "runtime_type[0]", "source_type.name"]
)
def test_saved_system_trace_subpath_never_reaches_judge(path):
    from unittest.mock import Mock

    judge = Mock()
    spec = {**_spec(), "system_prompt": "Judge {{ " + path + " }}!"}
    with pytest.raises(ExecutorFailure) as error:
        LlmCustomExecutor(spec, judge=judge).evaluate(_trace())
    assert error.value.code == "invalid_spec"
    judge.judge.assert_not_called()


def test_attribution_accepts_trace_roots_and_span_paths():
    trace = Trace(
        trace_id="trace-1",
        runtime_type="other",
        spans=[{"ticket": "ABC"}],
        source_type=DatasetType.SIGNOZ,
        source_meta={"batch": 1},
    )
    calls, outcome = _run_attribution(
        trace,
        system_prompt="Judge {{ trace_id }} {{spans[0].ticket}}",
        classification_system_prompt="{{runtime_type}} {{source_type}} {{source_meta}}",
        classification_user_prompt="{{ trace_id }} {{spans[0].ticket}}",
    )
    assert outcome["status"] == "succeeded"
    assert calls[1].kwargs["system_prompt"] == 'other signoz {"batch": 1}'
    assert calls[0].kwargs["system_prompt"] == "Judge trace-1 ABC"
    assert calls[1].args[0].startswith("trace-1 ABC")


@pytest.mark.parametrize("mode", ["trial", "frozen"])
@pytest.mark.parametrize("role", ["user", "system"])
@pytest.mark.parametrize(
    "path,answer,expected",
    [
        ("spans[*].answer", [None, "  "], None),
        ("spans.answer", [None, "\t"], None),
        ("spans[*].answer", [], None),
        ("spans[0].answer", ["  "], None),
        ("spans[0].answer", ["", "\t"], None),
        ("spans[0].answer", ["", "reply"], "\nreply"),
        ("spans[0].answer", [], "[]"),
        ("spans[*].answer", [None, 0], "[\n  null,\n  0\n]"),
        ("spans[*].answer", [None, False], "[\n  null,\n  false\n]"),
        ("spans[0].answer", 0, "0"),
        ("spans[0].answer", False, "false"),
        ("spans[*].answer", ["first", "second"], "first\nsecond"),
    ],
)
def test_span_attribution_in_trial_and_frozen_execution(mode, role, path, answer, expected):
    trace = Trace("sample", "codex", [{"name": "node", "answer": answer}])
    prompts = {"classification_user_prompt": "Classify {{trace_id}}"}
    prompts[f"classification_{role}_prompt"] = "Read {{" + path + "}}!"
    calls, outcome = _run_attribution(trace, mode=mode, **prompts)

    if expected is None:
        assert len(calls) == 1
        assert outcome["status"] == "invalid_input"
        assert outcome["classification"] == "unknown"
    else:
        assert len(calls) == 2
        prompt = calls[1].args[0] if role == "user" else calls[1].kwargs["system_prompt"]
        assert prompt.startswith(f"Read {expected}!")
        assert outcome["status"] == "succeeded"


@pytest.mark.parametrize("mode", ["trial", "frozen"])
@pytest.mark.parametrize("role", ["user", "system"])
def test_span_preprocessing_recursion_error_only_fails_attribution(mode, role):
    from unittest.mock import patch

    span = {"name": "node", "ticket": "ABC", "attributes": {"extra": "[]"}}
    trace = Trace("sample", "codex", [span])
    prompts = {"classification_user_prompt": "Classify {{trace_id}}"}
    prompts[f"classification_{role}_prompt"] = "Read {{spans[0].ticket}}"

    calls, outcome = _run_attribution(trace, mode=mode, **prompts)
    assert len(calls) == 2
    prompt = calls[1].args[0] if role == "user" else calls[1].kwargs["system_prompt"]
    assert prompt.startswith("Read ABC")
    assert outcome["status"] == "succeeded"

    # JSON decoder recursion limits vary across Python versions.
    with patch("agentlens.diagnoser.executors.llm.base.preprocess", side_effect=RecursionError):
        calls, outcome = _run_attribution(trace, mode=mode, **prompts)
    assert len(calls) == 1
    assert outcome == {
        "status": "invalid_input",
        "classification": "unknown",
        "classification_reason": None,
    }


def test_placeholder_padding_is_ignored_in_both_stages():
    calls, outcome = _run_attribution(
        _trace(agent_output="final reply"),
        prompt="Review {{ agent_output }}!",
        system_prompt="Judge {{ agent_output }}!",
        classification_system_prompt="Explain {{ agent_output }}!",
        classification_user_prompt="Classify {{ agent_output }}!",
    )
    assert outcome["status"] == "succeeded"
    primary, attribution = calls
    assert primary.args[0].startswith("Review final reply!")
    assert primary.kwargs["system_prompt"] == "Judge final reply!"
    assert attribution.args[0].startswith("Classify final reply!")
    assert attribution.kwargs["system_prompt"] == "Explain final reply!"


@pytest.mark.parametrize("placeholder", ["{{trace_id}}", "{{ trace_id }}"])
def test_raw_system_prompt_survives_failed_projection(placeholder):
    calls, outcome = _run_attribution(
        _trace().with_projection(None, error="invalid serialized messages"),
        system_prompt=f"Judge {placeholder}!",
        classification_user_prompt="Classify {{ agent_output }}!",
    )
    assert len(calls) == 1
    assert calls[0].kwargs["system_prompt"] == "Judge trace-1!"
    assert outcome["status"] == "invalid_input"


@pytest.mark.parametrize(
    "placeholder",
    [
        "{{agent_output}}",
        "{{final_output}}",
        "{{steps[0].output}}",
        "{{steps[*].output}}",
        "{{steps.output}}",
    ],
)
@pytest.mark.parametrize("has_answer", [False, True])
def test_attribution_requires_an_answer_even_when_projection_succeeds(placeholder, has_answer):
    from agentlens.diagnoser.executors.rule.custom.trial import project_trial_input

    span = {"trace_id": "t", "span_id": "s", "name": "node", "attributes.gen_ai.span.kind": "LLM"}
    if has_answer:
        span["attributes.gen_ai.output.messages"] = '[{"role":"assistant","content":"final reply"}]'
    trace = project_trial_input({"runtime_type": "codex", "trace_id": "t", "spans": [span]})
    assert trace.projection is not None
    calls, outcome = _run_attribution(trace, classification_user_prompt=f"Classify {placeholder}!")
    if has_answer:
        assert len(calls) == 2
        assert "final reply" in calls[1].args[0]
        assert outcome["status"] == "succeeded"
    else:
        assert len(calls) == 1
        assert outcome["status"] == "invalid_input"
        assert outcome["classification"] == "unknown"


@pytest.mark.parametrize(
    "output,expected",
    [(None, None), (" \t ", None), ("reply", '["reply"]'), (0, "[0]"), (False, "[false]")],
)
def test_attribution_requires_one_usable_step_output(output, expected):
    calls, outcome = _run_attribution(
        _trace(steps=[{"output": None}, {"output": output}]),
        classification_system_prompt="Read {{steps[*].output}}",
        classification_user_prompt="Classify {{trace_id}}!",
    )
    if expected is None:
        assert len(calls) == 1
        assert outcome["status"] == "invalid_input"
    else:
        assert len(calls) == 2
        assert calls[1].kwargs["system_prompt"] == f"Read {expected}"
        assert outcome["status"] == "succeeded"


def test_attribution_ignores_outputs_outside_the_selection():
    calls, outcome = _run_attribution(
        _trace(steps=[{"name": "first"}, {"name": "second", "output": "reply"}]),
        prompt="Review {{steps[node:first].output}}!",
        classification_user_prompt="Read {{steps[node:first].output}}!",
    )
    assert len(calls) == 1
    assert calls[0].args[0].startswith("Review []!")
    assert outcome["status"] == "invalid_input"


def test_attribution_accepts_explicit_empty_collections():
    calls, outcome = _run_attribution(
        _trace(tool_actions=[], steps=[{"output": []}]),
        classification_user_prompt="Read {{tool_actions}} and {{steps[0].output}}!",
    )
    assert outcome["status"] == "succeeded"
    assert calls[1].args[0].startswith("Read [] and []!")


def test_attribution_rejects_blank_system_input():
    calls, outcome = _run_attribution(
        _trace(agent_output=" \t "),
        classification_system_prompt="Read {{agent_output}}",
        classification_user_prompt="Classify {{trace_id}}!",
    )
    assert len(calls) == 1
    assert outcome["status"] == "invalid_input"


def test_attribution_accepts_zero_and_false():
    calls, outcome = _run_attribution(
        _trace(outcome={"total_latency_ms": 0, "has_error": False}),
        classification_user_prompt="Check {{ outcome.total_latency_ms }} {{outcome.has_error}}!",
    )
    assert outcome["status"] == "succeeded"
    assert calls[1].args[0].startswith("Check 0 False!")


@pytest.mark.parametrize(
    "field,invalid_text",
    [("classification", "\ud800"), ("classification_reason", "incomplete\udfff")],
)
def test_invalid_attribution_text_only_degrades_its_own_metric(field, invalid_text):
    import json
    from unittest.mock import Mock

    from agentlens.web.routes.diagnoser import _trial_response

    spec = {
        "prompt": "Check {{trace_id}}",
        "metrics": [{"name": "quality"}, {"name": "accuracy"}],
        "classification_enabled": True,
        "classification_user_prompt": "Classify the findings",
    }
    metrics = [
        {"name": name, "verdict": "bad", "reason": "gap", "evidence": {"item": 1}}
        for name in ("quality", "accuracy")
    ]
    cause = {"classification": "缺失", "classification_reason": "missing 🔍"}
    judge = Mock()
    judge.judge.side_effect = [
        {"metrics": metrics},
        {
            "classifications": [
                {"name": "quality", **cause, field: invalid_text},
                {"name": "accuracy", **cause},
            ]
        },
    ]
    result = LlmCustomExecutor(spec, judge=judge).evaluate(_trace())
    trial = json.loads(_trial_response(result).model_dump_json())
    assert trial["verdict"] == "bad"
    assert trial["metrics"] == metrics
    outcomes = trial["execution"]["evidence"]["classification"]["metrics"]
    assert outcomes["quality"] == {
        "status": "invalid_response",
        "classification": "unknown",
        "classification_reason": None,
    }
    assert outcomes["accuracy"] == {"status": "succeeded", **cause}


@pytest.mark.parametrize(
    "verdict,secondary",
    [
        ("good", None),
        ("bad", "ok"),
        ("bad", "error"),
        ("bad", "malformed"),
        ("bad", "missing_key"),
        ("bad", "no_budget"),
    ],
)
def test_custom_prompt_transport_and_optional_attribution(verdict, secondary):
    import json
    import math

    import httpx

    from agentlens.infra.llm_judge import LLMJudge
    from agentlens.infra.llm_judge.attempts import TrialAttempts

    spec = {
        "system_prompt": "Review {{trace_id}}",
        "prompt": "Read {{trace_id}}",
        "classification_enabled": True,
        "classification_user_prompt": "Categorize {{trace_id}}",
        "classification_system_prompt": "   ",
        "metrics": [{"name": "quality"}],
        "logprobs": True,
    }
    requests = []
    primary = {"classification": "observed", "classification_reason": "original"}

    def post(request):
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            content = json.dumps(
                {
                    "metrics": [
                        {
                            "name": "quality",
                            "verdict": verdict,
                            "reason": "finding",
                            "evidence": primary,
                        }
                    ]
                }
            )
            prefix, suffix = content.split(verdict)
            tokens = [
                {"bytes": list(part.encode()), "logprob": -0.5}
                for part in (prefix, verdict, suffix)
            ]
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": content}, "logprobs": {"content": tokens}}]
                },
            )
        if secondary == "error":
            return httpx.Response(503)
        if secondary in ("malformed", "missing_key"):
            content = "{broken" if secondary == "malformed" else '{"metrics":[]}'
            return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})
        assert secondary == "ok"
        content = json.dumps(
            {
                "classifications": [
                    {
                        "name": "quality",
                        "classification": "content",
                        "classification_reason": "missing topic",
                    }
                ]
            }
        )
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    attempts = TrialAttempts()
    if secondary == "no_budget":
        attempts.reserved = 2
    executor = LlmCustomExecutor(
        spec,
        judge=LLMJudge(
            "https://example.test/v1", "fixture", "m", transport=httpx.MockTransport(post)
        ),
    )
    executor.attempt_hooks_for = lambda _: attempts
    try:
        result = executor.evaluate(_trace())
    finally:
        executor.close()
    assert result.verdict.value == verdict
    assert requests[0]["messages"][0]["content"].startswith("Review trace-1")
    assert requests[0]["logprobs"] is True
    assert result.execution.evidence["label_probability"]["value"] == pytest.approx(math.exp(-0.5))
    assert len(requests) == (1 if secondary in (None, "no_budget") else 2)
    assert result.metrics[0].evidence == primary
    if verdict == "good":
        assert "classification" not in result.execution.evidence
    else:
        assert result.execution.evidence["classification"]["metrics"]["quality"] == {
            "status": {
                "ok": "succeeded",
                "error": "judge_unavailable",
                "malformed": "invalid_response",
                "missing_key": "invalid_response",
                "no_budget": "budget_exhausted",
            }[secondary],
            "classification": "content" if secondary == "ok" else "unknown",
            "classification_reason": "missing topic" if secondary == "ok" else None,
        }
        assert result.metrics[0].reason == "finding"
        if len(requests) == 2:
            assert requests[1]["messages"][0]["content"].strip()
            assert "Categorize trace-1" in requests[1]["messages"][1]["content"]
            assert "logprobs" not in requests[1]


class _Gate:
    def dispatch(self):
        from contextlib import nullcontext

        return nullcontext()

    def __init__(self):
        self.set_ = False

    def is_set(self):
        return self.set_

    def wait(self, _seconds):
        return self.set_


def test_attempt_canceled_propagates_not_executor_failure():
    from unittest.mock import Mock

    from agentlens.infra.llm_judge.attempts import AttemptCanceled

    judge = Mock()
    judge.judge.side_effect = AttemptCanceled()
    executor = LlmCustomExecutor(_spec(), judge=judge)
    gate, observer = _Gate(), Mock()
    executor.cancel_gate, executor.usage_observer = gate, observer

    with pytest.raises(AttemptCanceled):
        executor.evaluate(_trace())
    assert judge.judge.call_args.kwargs["cancel"] is gate
    assert judge.judge.call_args.kwargs["observer"] is observer


def test_classify_not_called_after_cancel():
    import json

    import httpx

    from agentlens.infra.llm_judge import LLMJudge
    from agentlens.infra.llm_judge.attempts import AttemptCanceled

    gate, requests = _Gate(), []

    def handler(request):
        requests.append(request)
        # Cancellation is acknowledged while the evaluation request is in flight.
        gate.set_ = True
        content = json.dumps({"metrics": [{"name": "quality", "verdict": "bad", "reason": "gap"}]})
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    judge = LLMJudge("https://example.test/v1", "k", "m", transport=httpx.MockTransport(handler))
    executor = LlmCustomExecutor(
        {
            "prompt": "Review {{trace_id}}",
            "metrics": [{"name": "quality"}],
            "classification_enabled": True,
            "classification_user_prompt": "Use {{trace_id}}",
        },
        judge=judge,
    )
    observed = []
    executor.cancel_gate, executor.usage_observer = gate, observed.append

    with pytest.raises(AttemptCanceled):
        executor.evaluate(_trace())
    assert len(requests) == 1
    assert len(observed) == 1
