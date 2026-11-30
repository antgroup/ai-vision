"""Trace/check attribution through the worker, terminal span and quality API."""

import json
from dataclasses import replace
from datetime import datetime
from types import SimpleNamespace

import pytest

from agentlens.diagnoser.base import ApplicabilitySkipped, Executor
from agentlens.domain.check_evidence import MAX_CHECK_EXAMPLES
from agentlens.domain.enums import DiagnoserMode, DiagnoserType
from agentlens.domain.task_stats import canonical_task_stats
from agentlens.kernel.worker.runner import Runner, _EvaluationTarget, _RunAcc
from agentlens.service.diagnosis_stats_service import DiagnosisStatsService
from agentlens.service.task_stats_store import TaskStatsSnapshot
from agentlens.web.schemas.diagnosis_stats import DiagnosisStatsResponse
from tests.unit.diagnoser.test_general_llm_templates import core, trace
from tests.unit.kernel.worker.test_runner import _test_record
from tests.unit.service.test_diagnosis_stats_service import _v3_stats
from tests.unit.service.test_task_stats_store import _store


@pytest.mark.parametrize(
    ("request_text", "final", "expected"),
    [
        ("", "reply", ["current_request"]),
        ("request", "", ["final_response"]),
        ("", "", ["current_request", "final_response"]),
        ("request", "reply", ["executed_artifact"]),
        ("[REDACTED]", "reply", ["current_request"]),
    ],
)
def test_delivery_gate_reports_only_the_items_it_checked(request_text, final, expected):
    from agentlens.diagnoser.base import execute_with_applicability

    result = execute_with_applicability(
        core("task_completion", "executed_artifact"), trace(request=request_text, final=final)
    )
    assert isinstance(result, ApplicabilitySkipped)
    assert list(result.evidence) == expected
    assert result.code == (
        "privacy_redacted" if request_text == "[REDACTED]" else "missing_required_evidence"
    )


class MixedExecutor(Executor):
    def applicability_skip(self, value):
        if value.trace_id == "trace-gate":
            return ApplicabilitySkipped(
                "missing_required_evidence: private gate message", evidence=("executed_artifact",)
            )
        return None

    def evaluate(self, value):
        if value.trace_id == "trace-budget":
            raise ApplicabilitySkipped("budget_exhausted: private evaluation message")
        return _test_record(value.trace_id)


def _mixed_run():
    dg = SimpleNamespace(
        uuid="dg",
        name="Frozen delivery",
        type=DiagnoserType.BUILTIN,
        mode=DiagnoserMode.RULE,
        version="v1",
        spec={"metrics": [{"name": "quality"}]},
    )
    meta = {
        "uuid": dg.uuid,
        "name": dg.name,
        "key": "delivery",
        "version": "v1",
        "revision": "1.1.0",
        "digest": "a" * 64,
        "spec": {**dg.spec, "category": "outcome", "score_role": "quality", "weight": 1},
    }
    acc = _RunAcc(
        owner_enabled=True,
        execution_snapshot={
            "schema_version": 1,
            "executor_revision": "1.1.0",
            "score_policy_version": "lightweight-v1",
            "diagnosers": [meta],
        },
    )
    written = []
    runner = Runner(
        task_table=None,
        job_table=None,
        dataset_table=None,
        diagnoser_table=None,
        trace_store=None,
        record_store=SimpleNamespace(write_record=lambda record, **kw: written.append(record)),
        self_uuid="w",
    )
    items = []
    for suffix, owner in [
        ("gate", "alice"),
        ("good", "alice"),
        ("budget", "bob"),
        ("screen", "bob"),
    ]:
        value = trace(request="private raw request", final="private tool response")
        value = replace(value, trace_id="trace-" + suffix, owner_id=owner)
        items.append(
            _EvaluationTarget(
                trace=value,
                evaluate_diagnoser_uuids=set(),
                skipped_diagnosers={"dg": "private phase one secret"},
            )
            if suffix == "screen"
            else value
        )
    for key, count in (("total", len(items)), ("invalid", 0), ("projection_failed", 0)):
        acc.record_source(key, count)
    runner._evaluate_all(
        SimpleNamespace(uuid="t", attempt=1),
        SimpleNamespace(uuid="j", spec={"save_badcase_only": False}),
        [dg],
        items,
        acc,
        prepared=[{"diagnoser": dg, "executor": MixedExecutor({})}],
    )
    assert [r.target_id for r in written] == ["trace-good"]
    return acc


@pytest.mark.parametrize("space", ["business-space", "s-user_shared"])
def test_mixed_run_is_bounded_to_the_queried_owner_and_uses_frozen_definition(space):
    acc = _mixed_run()
    assert acc.stats["skip_reasons"]["dg"] == {
        "budget_exhausted": 1,
        "missing_required_evidence": 1,
        "other": 1,
    }
    assert canonical_task_stats(acc.stats) == acc.stats
    assert "trace-gate" not in json.dumps(acc.stats)
    store, rows = _store()
    store.write_terminal_snapshots(
        task_uuid="t",
        job_uuid="j",
        attempt=1,
        status="succeeded",
        business_time=datetime.now(),
        space_uuid=space,
        stats=acc.stats,
        owner_stats=acc.owner_stats,
        check_examples=acc.check_examples,
    )
    assert "private" not in json.dumps(rows)
    for row in rows["agentlens_trace"]:
        assert "attributes.check_examples" not in row
        body = json.loads(row["attributes.record.body"])
        # A v3 reader extracts this exact closed-schema object from the envelope.
        assert set(body["stats"]) == {
            "source",
            "diagnosers",
            "schema_version",
            "score_policy_version",
            "diagnoser_definitions",
            "skip_reasons",
            "source_complete",
        }
        assert canonical_task_stats(body["stats"]) == body["stats"]

    service = DiagnosisStatsService(None, store)

    def read(owner):
        response = service.list_stats(
            job=SimpleNamespace(uuid="j", diagnoser_uuids=[]), task_uuid="t", owner_id=owner
        )
        return DiagnosisStatsResponse.model_validate(response).model_dump(by_alias=True)["tasks"][0]

    alice, bob, global_ = read("alice"), read("bob"), read(None)
    assert "trace-budget" not in json.dumps(alice, default=str)
    assert "trace-good" not in json.dumps(bob, default=str)
    assert alice["check_examples"]["skipped"] == [
        {
            "trace_id": "trace-gate",
            "diagnoser_uuid": "dg",
            "phase": "applicability",
            "reason": "missing_required_evidence",
            "evidence": ["executed_artifact"],
        }
    ]
    assert alice["check_examples"]["evaluated"] == [
        {"trace_id": "trace-good", "diagnoser_uuid": "dg", "good": 1, "bad": 0}
    ]
    assert [(c["trace_id"], c["phase"], c["reason"]) for c in bob["check_examples"]["skipped"]] == [
        ("trace-budget", "evaluate", "budget_exhausted"),
        ("trace-screen", "pre_evaluate", "other"),
    ]
    assert global_["global"]["score"] is None
    assert global_["global"]["categories"][0]["diagnosers"][0]["name"] == "Frozen delivery"
    if space == "s-user_shared":
        assert global_["check_examples"] is None
        assert "trace-" not in json.dumps(global_, default=str)
    else:
        assert len(global_["check_examples"]["skipped"]) == 3


def test_invalid_ids_and_overflow_do_not_change_counts_or_displace_another_owner():
    acc = _mixed_run()
    for index in range(MAX_CHECK_EXAMPLES + 1):
        acc.record_skip(
            "dg",
            ["quality"],
            owner_id="alice",
            reason="private text",
            phase="pre_evaluate",
            trace_id=f"extra-{index}",
        )
    for tid in ["x" * 129, "ID\nsecret"]:
        acc.record_skip(
            "dg",
            ["quality"],
            owner_id="new",
            reason="private text",
            phase="pre_evaluate",
            trace_id=tid,
        )
    acc.record_skip(
        "dg",
        ["quality"],
        owner_id="new",
        reason="private text",
        phase="pre_evaluate",
        trace_id="safe",
    )
    assert len(acc.check_examples[""].skipped) == MAX_CHECK_EXAMPLES
    assert len(acc.check_examples["alice"].skipped) == MAX_CHECK_EXAMPLES
    assert [c.trace_id for c in acc.check_examples["new"].skipped] == ["safe"]
    assert acc.owner_stats["new"]["skip_reasons"]["dg"] == {"other": 3}


@pytest.mark.parametrize(
    "extension",
    [
        None,
        {"skipped": [{"prompt": "private payload"}]},
        {"skipped": [{}] * (MAX_CHECK_EXAMPLES + 1)},
        {"evaluated": [{"trace_id": "t", "diagnoser_uuid": "unbound", "good": 2, "bad": 0}]},
    ],
)
def test_historical_and_malformed_extensions_preserve_the_frozen_point(extension):
    stats = _v3_stats()
    stats["skip_reasons"] = {"dg-old": {"private old reason": 1}}
    store, rows = _store()
    store.write_snapshot(
        TaskStatsSnapshot(
            "t",
            "j",
            1,
            "succeeded",
            "global",
            "",
            stats,
            period=datetime.now(),
            space_uuid="business",
        )
    )
    row = rows["agentlens_trace"][0]
    body = json.loads(row["attributes.record.body"])
    assert "private old reason" not in row["attributes.record.body"]
    # Older workers could put arbitrary strings in reason counters.
    body["stats"]["skip_reasons"] = stats["skip_reasons"]
    if extension is not None:
        body["check_examples"] = extension
    row["attributes.record.body"] = json.dumps(body)
    task = DiagnosisStatsService(None, store).list_stats(
        job=SimpleNamespace(uuid="j", diagnoser_uuids=[]), task_uuid="t"
    )["tasks"][0]
    assert task["global"]["score"] == 50
    assert task["skip_reasons"] == {"dg-old": {"other": 1}}
    assert task["check_examples"] is None
    assert "private" not in json.dumps(task, default=str)
