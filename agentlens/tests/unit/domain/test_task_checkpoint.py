from dataclasses import replace
from datetime import datetime

import pytest

from agentlens.domain.specialist_policy import canonical_digest
from agentlens.domain.task_checkpoint import (
    CheckpointBinding,
    build_checkpoint,
    checkpoint_due,
    input_identity,
    validate_resume,
)
from agentlens.domain.task_stats import new_task_stats

IDS = [f"t{i:03d}" for i in range(1, 101)]
STAMP = datetime(2027, 1, 2, 10, 0, 0)
DEFINITIONS = {
    "dg-a": {
        "uuid": "dg-a",
        "key": "rule",
        "name": "Rule",
        "category": "outcome",
        "weight": 1,
        "score_role": "quality",
        "metrics": [{"name": "quality"}],
        "version": "v1",
        "revision": "1.4.0",
        "digest": "a" * 64,
    }
}


def _input_digest(ids):
    return canonical_digest(
        input_identity(
            dataset_type="signoz",
            table="trace",
            window_start="2027-01-02 09:00:00",
            window_end="2027-01-02 09:05:00",
            business_time=STAMP,
            ordered_target_ids=ids,
        )
    )


def _binding(**changes):
    binding = CheckpointBinding(
        task_uuid="task-a",
        executor_revision="1.4.0",
        snapshot_digest=canonical_digest({"job": {"uuid": "j"}, "diagnosers": DEFINITIONS}),
        input_digest=_input_digest(IDS),
        total_inputs=100,
        interval=10,
    )
    return replace(binding, **changes)


def _acc(completed=60):
    stats = new_task_stats(definitions=DEFINITIONS)
    stats["source"] = {"total": len(IDS), "invalid": 0, "projection_failed": 0}
    stats["diagnosers"]["dg-a"] = {
        "quality": {
            "total": completed,
            "good": completed - 1,
            "bad": 1,
            "failed": 0,
            "evaluate": completed,
        }
    }
    return {
        "stats": stats,
        "span_digest": "b" * 64,
        "hydrated": "1" * completed,
        "owner_stats": {},
        "check_examples": {
            "": {
                "skipped": [],
                "evaluated": [{"trace_id": "t003", "diagnoser_uuid": "dg-a", "good": 0, "bad": 1}],
            }
        },
        "observed_window_ids": ["t003"],
        "consecutive_failures": {"dg-a": 0},
    }


def _payload(*, completed=60, acc=None, **changes):
    payload = build_checkpoint(
        _binding(),
        worker="worker-1",
        attempt=1,
        completed=completed,
        last_target_id=IDS[completed - 1],
        saved_records=completed,
        acc_state=_acc(completed) if acc is None else acc,
        committed_at=STAMP,
    )
    payload.update(changes)
    return payload


@pytest.mark.parametrize("completed", [60, 100])
def test_round_trip(completed):
    payload = _payload(completed=completed)
    restored, reason = validate_resume(payload, _binding(), IDS, attempt=2, definitions=DEFINITIONS)
    assert reason is None
    assert restored["completed"] == completed
    group = restored["acc"]["check_examples"][""]
    assert group.model_dump(mode="json") == payload["acc"]["check_examples"][""]
    assert payload["owner"] == {"worker": "worker-1", "attempt": 1}


@pytest.mark.parametrize(
    ("payload", "binding", "reason"),
    [
        (None, _binding(), "absent"),
        (_payload(schema_version=2), _binding(), "schema"),
        (_payload(owner=None), _binding(), "schema"),
        (_payload(owner={"attempt": -1, "worker": "w"}), _binding(), "schema"),
        (_payload(owner={"attempt": 2, "worker": "w"}), _binding(), "schema"),
        (_payload(owner={"attempt": 3, "worker": "w"}), _binding(), "schema"),
        (_payload(owner={"attempt": 1}), _binding(), "schema"),
        (_payload(committed_at="invalid"), _binding(), "schema"),
        (_payload(), _binding(task_uuid="task-b"), "task"),
        (_payload(), _binding(snapshot_digest="other"), "snapshot"),
        (_payload(), _binding(executor_revision="1.3.0"), "executor_revision"),
        (_payload(), _binding(input_digest=_input_digest([*IDS, "t101"])), "input"),
        (_payload(), _binding(input_digest=_input_digest(IDS[:-1])), "input"),
        (_payload(), _binding(input_digest=_input_digest(IDS[::-1])), "input"),
        (_payload(), _binding(interval=20), "interval"),
        (_payload() | {"completed": 0}, _binding(), "range"),
        (_payload() | {"completed": 110}, _binding(), "range"),
        (_payload(completed=65), _binding(), "range"),
        (_payload(saved_records=-1), _binding(), "range"),
        (_payload(saved_records=999), _binding(), "range"),
        (_payload(saved_records=59), _binding(), "state"),
        (_payload(last_target_id="t061"), _binding(), "last_target"),
    ],
)
def test_validate_resume_rejects_each_mismatch(payload, binding, reason):
    actual = validate_resume(payload, binding, IDS, attempt=2, definitions=DEFINITIONS)
    assert actual == (None, reason)


@pytest.mark.parametrize(
    "corrupt",
    [
        lambda a: a["stats"]["diagnosers"].clear(),
        lambda a: a["stats"]["diagnoser_definitions"]["dg-a"].update(name="other"),
        lambda a: a["stats"]["diagnosers"]["dg-a"]["quality"].update(
            total=59, good=58, evaluate=59
        ),
        lambda a: a["stats"]["diagnosers"]["dg-a"]["quality"].update(evaluate=59),
        lambda a: a["check_examples"][""]["evaluated"][0].update(good=-1),
        lambda a: a["check_examples"][""]["evaluated"][0].update(trace_id="t061"),
        lambda a: a["check_examples"][""]["evaluated"][0].update(diagnoser_uuid="unknown"),
        lambda a: a.pop("span_digest"),
        lambda a: a.update(hydrated="1" * 59),
        lambda a: a.update(hydrated="2" * 60),
        lambda a: a.pop("observed_window_ids"),
        lambda a: a["observed_window_ids"].append("t100"),
        lambda a: a["consecutive_failures"].update(unknown=1),
        lambda a: a.update(consecutive_failures={"dg-a": -1}),
    ],
)
def test_invalid_accumulator_rejected_even_with_matching_digest(corrupt):
    acc = _acc()
    corrupt(acc)
    payload = _payload(acc=acc)
    actual = validate_resume(payload, _binding(), IDS, attempt=2, definitions=DEFINITIONS)
    assert actual == (None, "state")


@pytest.mark.parametrize("total", [10, 100, 105])
def test_commits_at_every_full_interval(total):
    due = [n for n in range(1, total + 1) if checkpoint_due(n, total, 10)]
    assert due == list(range(10, total + 1, 10))
