from types import SimpleNamespace

from agentlens.domain.task_usage import TaskUsageAccumulator


def _obs(outcome="response", **usage):
    return SimpleNamespace(
        outcome=outcome,
        usage=SimpleNamespace(
            input_tokens=usage.get("input_tokens"),
            output_tokens=usage.get("output_tokens"),
            total_tokens=usage.get("total_tokens"),
            known_fields=tuple(usage),
        ),
    )


def test_all_zero_usage_is_known_zero():
    acc = TaskUsageAccumulator(attempt=1)
    acc.observe(_obs(input_tokens=0, output_tokens=0, total_tokens=0))
    summary = acc.snapshot(final=True)
    assert (summary["input_tokens"], summary["output_tokens"], summary["total_tokens"]) == (
        0,
        0,
        0,
    )
    assert summary["final"] is True
    assert summary["attempted_requests"] == 1


def test_missing_usage_makes_total_unknown_and_keeps_partial():
    acc = TaskUsageAccumulator(attempt=2)
    acc.observe(_obs(input_tokens=100, output_tokens=7, total_tokens=107))
    acc.observe(_obs(input_tokens=50))
    summary = acc.snapshot(final=False)
    assert summary["attempt"] == 2
    assert summary["final"] is False
    assert summary["input_tokens"] == 150
    assert summary["output_tokens"] is None
    assert summary["total_tokens"] is None
    assert summary["usage_known_attempts"] == {
        "input_tokens": 2,
        "output_tokens": 1,
        "total_tokens": 1,
    }
    assert summary["known_token_totals"] == {
        "input_tokens": 150,
        "output_tokens": 7,
        "total_tokens": 107,
    }


def test_no_attempts_is_unknown_not_zero():
    summary = TaskUsageAccumulator(attempt=1).snapshot(final=True)
    assert summary["attempted_requests"] == 0
    assert (summary["input_tokens"], summary["output_tokens"], summary["total_tokens"]) == (
        None,
        None,
        None,
    )


def test_request_error_counts_as_unknown():
    acc = TaskUsageAccumulator(attempt=1)
    acc.observe(_obs(input_tokens=10, output_tokens=2, total_tokens=12))
    acc.observe(_obs("request_error"))
    summary = acc.snapshot(final=True)
    assert summary["attempted_requests"] == 2
    assert summary["response_confirmed_attempts"] == 1
    assert summary["request_error_attempts"] == 1
    assert summary["total_tokens"] is None
    assert summary["known_token_totals"]["total_tokens"] == 12


def test_takeover_keeps_known_fields_and_counts_a_late_response_once():
    first = TaskUsageAccumulator(attempt=1)
    first.observe(_obs(total_tokens=10, output_tokens=0))
    partial = first.snapshot(final=False, in_flight=1)
    second = TaskUsageAccumulator(attempt=2, summary=partial)
    second.observe(_obs(total_tokens=7, output_tokens=0))
    summary = second.snapshot(final=True)
    assert summary["attempt"] == 2
    assert summary["attempted_requests"] == 2
    assert summary["total_tokens"] == 17
    assert summary["output_tokens"] == 0
    assert summary["input_tokens"] is None
    assert partial["known_token_totals"]["total_tokens"] == 10
