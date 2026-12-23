import json
from datetime import datetime, timedelta

import pytest

from agentlens.domain.errors import InvalidTimeRange
from agentlens.infra.antcollector import InMemoryAntcollectorClient
from agentlens.infra.signoz.client import InMemorySignozClient
from agentlens.service.task_stats_store import (
    TaskStatsSnapshot,
    TaskStatsStore,
    resolve_task_stats_window,
)


def _stats(*, total=2, good=1, bad=1, failed=0, source=None):
    return {
        "source": source or {},
        "diagnosers": {
            "dg-1": {
                "quality": {
                    "total": total,
                    "good": good,
                    "bad": bad,
                    "failed": failed,
                }
            }
        },
    }


def _selector_stats():
    return {
        "type": "legacy_experiment",
        "status": "complete",
        "scanned_targets": 3,
        "scanned_users": 3,
        "selected_targets": 2,
        "selected_users": 2,
        "rejected_targets": 1,
        "rejected_users": 1,
        "invalid_targets": 0,
        "unresolved_targets": 0,
        "unresolved_users": 0,
        "total_batches": 1,
        "failed_batches": 0,
    }


def _store(*, service_token=""):
    rows = {}
    reader = InMemorySignozClient(rows)
    writer = InMemoryAntcollectorClient(rows)
    return TaskStatsStore(
        reader,
        writer,
        table="agentlens_trace",
        source_table="agentlens_trace",
        service_token=service_token,
    ), rows


def _snapshot(
    task_uuid,
    *,
    attempt=1,
    period=None,
    end_time=None,
    stats=None,
):
    now = datetime.now()
    return TaskStatsSnapshot(
        task_uuid=task_uuid,
        job_uuid="j-1",
        attempt=attempt,
        status="succeeded",
        stats_scope="global",
        owner_id="",
        stats=stats or _stats(),
        period=period or now - timedelta(minutes=5),
        end_time=end_time or now,
    )


def test_write_and_query_global_and_owner_snapshots():
    store, rows = _store()
    business_time = datetime.now() - timedelta(minutes=5)
    store.write_terminal_snapshots(
        task_uuid="t-1",
        job_uuid="j-1",
        attempt=2,
        status="succeeded",
        stats=_stats(source={"total": 3, "invalid": 1, "projection_failed": 0}),
        business_time=business_time,
        owner_stats={"owner-1": _stats()},
    )

    assert [row["name"] for row in rows["agentlens_trace"]] == ["task_stats", "task_stats"]
    assert store.latest_succeeded(job_uuid="j-1").stats_scope == "global"
    owner = store.latest_succeeded(job_uuid="j-1", owner_id="owner-1")
    assert owner is not None
    assert owner.owner_id == "owner-1"
    assert owner.stats["source"] == {}
    assert owner.period == business_time


def test_global_snapshot_round_trip_preserves_selector_stats():
    store, _ = _store()
    stats = _stats(source={"total": 2, "invalid": 0, "projection_failed": 0})
    stats["selector"] = _selector_stats()

    store.write_snapshot(_snapshot("t-selector", stats=stats))

    restored = store.latest_succeeded(job_uuid="j-1")
    assert restored is not None
    assert restored.stats["selector"] == _selector_stats()


def test_global_snapshot_round_trip_preserves_evaluate_counter():
    store, _ = _store()
    stats = _stats()
    stats["diagnosers"]["dg-1"]["quality"]["evaluate"] = 1

    store.write_snapshot(_snapshot("t-evaluate", stats=stats))

    restored = store.latest_succeeded(job_uuid="j-1")
    assert restored is not None
    assert restored.stats["diagnosers"]["dg-1"]["quality"]["evaluate"] == 1


def test_latest_physical_row_wins_and_invalid_latest_does_not_fall_back():
    store, rows = _store()
    period = datetime.now() - timedelta(minutes=5)
    store.write_snapshot(_snapshot("t-1", attempt=1, period=period))
    store.write_snapshot(_snapshot("t-1", attempt=2, period=period))
    latest = rows["agentlens_trace"][-1]
    body = json.loads(latest["attributes.record.body"])
    body["job_uuid"] = "j-other"
    latest["attributes.record.body"] = json.dumps(body)

    assert store.latest_succeeded(job_uuid="j-1") is None


def test_bad_row_does_not_hide_other_logical_snapshot():
    store, rows = _store()
    now = datetime.now()
    store.write_snapshot(_snapshot("t-bad", period=now - timedelta(minutes=10)))
    store.write_snapshot(_snapshot("t-good", period=now - timedelta(minutes=5)))
    rows["agentlens_trace"][0]["attributes.record.body"] = "{"

    snapshots = store.query_succeeded(job_uuid="j-1")

    assert [snapshot.task_uuid for snapshot in snapshots] == ["t-good"]


def test_latest_successful_task_replaces_same_business_window():
    store, _ = _store()
    period = datetime.now() - timedelta(minutes=5)
    store.write_snapshot(_snapshot("t-old", period=period, end_time=period + timedelta(minutes=1)))
    store.write_snapshot(_snapshot("t-new", period=period, end_time=period + timedelta(minutes=2)))

    snapshots = store.query_succeeded(job_uuid="j-1")

    assert [snapshot.task_uuid for snapshot in snapshots] == ["t-new"]


def test_same_business_window_uses_task_uuid_as_stable_tiebreaker():
    store, _ = _store()
    period = datetime.now() - timedelta(minutes=5)
    end_time = period + timedelta(minutes=1)
    store.write_snapshot(_snapshot("t-a", period=period, end_time=end_time))
    store.write_snapshot(_snapshot("t-z", period=period, end_time=end_time))

    snapshots = store.query_succeeded(job_uuid="j-1")

    assert [snapshot.task_uuid for snapshot in snapshots] == ["t-z"]


def test_window_defaults_and_rejects_invalid_ranges():
    now = datetime(2026, 8, 5, 12, 0, 0)
    start, end = resolve_task_stats_window(None, None, now=now)
    assert end == now
    assert start == now - timedelta(hours=6)

    with pytest.raises(InvalidTimeRange):
        resolve_task_stats_window("2026-08-05T12:00:00", "2026-08-05T12:00:00")
    with pytest.raises(InvalidTimeRange):
        resolve_task_stats_window("2026-07-01T00:00:00", "2026-08-05T12:00:00")
    with pytest.raises(InvalidTimeRange):
        resolve_task_stats_window("not-a-time", None)


@pytest.mark.parametrize("host", ["UTC", "America/New_York"])
@pytest.mark.parametrize(
    ("start", "end", "offset"),
    [
        ("2026-03-08T00:00:00-05:00", "2026-03-15", "-04:00"),
        ("2026-11-01T00:00:00-04:00", "2026-11-08", "-05:00"),
    ],
)
def test_calendar_week_limit_across_dst(monkeypatch, host, start, end, offset):
    import time

    try:
        with monkeypatch.context() as env:
            env.setenv("TZ", host)
            time.tzset()
            exact = resolve_task_stats_window(start, f"{end}T00:00:00{offset}")
            assert exact[0] < exact[1]
            with pytest.raises(InvalidTimeRange, match="7 days"):
                resolve_task_stats_window(start, f"{end}T00:01:00{offset}")
    finally:
        time.tzset()


def test_default_end_does_not_treat_client_offset_as_dst(monkeypatch):
    import time

    try:
        with monkeypatch.context() as env:
            env.setenv("TZ", "UTC")
            time.tzset()
            now = datetime(2026, 6, 8, 12)
            # Neither client changed clocks. Only their offsets differ from UTC.
            assert resolve_task_stats_window("2026-06-01T11:00:00-01:00", None, now=now) == (
                now - timedelta(days=7),
                now,
            )
            with pytest.raises(InvalidTimeRange, match="7 days"):
                resolve_task_stats_window("2026-06-01T12:00:00+01:00", None, now=now)
    finally:
        time.tzset()


def test_window_default_end_uses_host_offset_at_now(monkeypatch):
    import time

    try:
        with monkeypatch.context() as env:
            env.setenv("TZ", "America/New_York")
            time.tzset()
            # A UTC client and a New York host have different wall clocks.
            # Explicit and default ends still represent the same instant.
            for start, now, end in [
                ("2026-10-30T19:00:00Z", datetime(2026, 11, 6, 14), "2026-11-06T19:00:00Z"),
                (
                    "2026-10-30T12:00:00-07:00",
                    datetime(2026, 11, 6, 14),
                    "2026-11-06T12:00:00-07:00",
                ),
                (
                    "2026-10-30T14:01:00-04:00",
                    datetime(2026, 11, 6, 14),
                    "2026-11-06T14:00:00-05:00",
                ),
                (
                    "2026-03-06T14:00:00-05:00",
                    datetime(2026, 3, 13, 14),
                    "2026-03-13T14:00:00-04:00",
                ),
            ]:
                assert resolve_task_stats_window(start, None, now=now) == resolve_task_stats_window(
                    start, end
                )
            assert resolve_task_stats_window(None, "2026-03-08T06:00:00-04:00") == (
                datetime(2026, 3, 7, 23),
                datetime(2026, 3, 8, 6),
            )
            with pytest.raises(InvalidTimeRange, match="7 days"):
                resolve_task_stats_window(
                    "2026-03-06T13:59:00-05:00", None, now=datetime(2026, 3, 13, 14)
                )
    finally:
        time.tzset()


def test_window_converts_offset_aware_iso_to_server_timezone_and_handles_dst_fallback(monkeypatch):
    import time

    def set_tz(tz: str) -> None:
        monkeypatch.setenv("TZ", tz)
        time.tzset()

    try:
        set_tz("UTC")
        start, end = resolve_task_stats_window(
            "2026-12-15T17:06:38+08:00",
            "2026-12-15T20:06:38+08:00",
        )
        assert start == datetime(2026, 12, 15, 9, 6, 38)
        assert end == datetime(2026, 12, 15, 12, 6, 38)

        # Valid 20-minute interval across America/New_York repeated DST hour on a UTC host.
        repeat_start, repeat_end = resolve_task_stats_window(
            "2026-11-01T01:50:00-04:00",
            "2026-11-01T01:10:00-05:00",
        )
        assert repeat_start == datetime(2026, 11, 1, 5, 50, 0)
        assert repeat_end == datetime(2026, 11, 1, 6, 10, 0)

        # Seven calendar days in America/New_York across autumn fallback (169 elapsed hours).
        dst_start, dst_end = resolve_task_stats_window(
            "2026-11-01T00:00:00-04:00",
            "2026-11-08T00:00:00-05:00",
        )
        assert dst_start == datetime(2026, 11, 1, 4, 0, 0)
        assert dst_end == datetime(2026, 11, 8, 5, 0, 0)

        # One minute past seven calendar days is still rejected across autumn fallback.
        with pytest.raises(InvalidTimeRange):
            resolve_task_stats_window(
                "2026-11-01T00:00:00-04:00",
                "2026-11-08T00:01:00-05:00",
            )
        # Arbitrary large offset deltas cannot extend the 7-day cap.
        with pytest.raises(InvalidTimeRange):
            resolve_task_stats_window(
                "2026-11-01T00:00:00+14:00",
                "2026-11-08T00:00:00-12:00",
            )

        # Non-UTC fixed-offset host converts the same repeated-hour range unambiguously.
        set_tz("Asia/Shanghai")
        sh_start, sh_end = resolve_task_stats_window(
            "2026-11-01T01:50:00-04:00",
            "2026-11-01T01:10:00-05:00",
        )
        assert sh_start == datetime(2026, 11, 1, 13, 50, 0)
        assert sh_end == datetime(2026, 11, 1, 14, 10, 0)

        # Non-UTC DST host rejects ambiguous repeated-hour boundaries explicitly instead of
        # misreporting a valid forward interval as inverted.
        set_tz("America/New_York")
        with pytest.raises(InvalidTimeRange, match="ambiguous repeated local DST hour"):
            resolve_task_stats_window(
                "2026-11-01T01:50:00-04:00",
                "2026-11-01T01:10:00-05:00",
            )
        # A genuinely inverted interval is still rejected as start >= end in UTC.
        with pytest.raises(InvalidTimeRange, match="start_time must be earlier than end_time"):
            resolve_task_stats_window(
                "2026-11-01T01:10:00-05:00",
                "2026-11-01T01:50:00-04:00",
            )
        # Non-ambiguous boundaries spanning the autumn fallback still resolve cleanly.
        ny_start, ny_end = resolve_task_stats_window(
            "2026-11-01T00:00:00-04:00",
            "2026-11-08T00:00:00-05:00",
        )
        assert ny_start == datetime(2026, 11, 1, 0, 0, 0)
        assert ny_end == datetime(2026, 11, 8, 0, 0, 0)
        # Naive 7-day wall-clock range across host autumn fallback keeps working.
        naive_start, naive_end = resolve_task_stats_window(
            "2026-11-01T00:00:00",
            "2026-11-08T00:00:00",
        )
        assert naive_start == datetime(2026, 11, 1, 0, 0, 0)
        assert naive_end == datetime(2026, 11, 8, 0, 0, 0)
    finally:
        monkeypatch.undo()
        time.tzset()


def test_owner_snapshot_rejects_source_stats():
    store, _ = _store()
    with pytest.raises(ValueError, match="empty source"):
        store.write_snapshot(
            TaskStatsSnapshot(
                "t-1",
                "j-1",
                1,
                "succeeded",
                "owner",
                "owner-1",
                _stats(source={"total": 1, "invalid": 0, "projection_failed": 0}),
                period=datetime.now() - timedelta(minutes=5),
            )
        )


def test_owner_snapshot_rejects_selector_stats():
    store, _ = _store()
    stats = _stats()
    stats["selector"] = _selector_stats()
    with pytest.raises(ValueError, match="canonical|selector"):
        store.write_snapshot(
            TaskStatsSnapshot(
                "t-1",
                "j-1",
                1,
                "succeeded",
                "owner",
                "owner-1",
                stats,
                period=datetime.now() - timedelta(minutes=5),
            )
        )


def test_owner_snapshots_force_flush_in_batches_of_five_hundred():
    class Writer:
        def __init__(self):
            self.writes = 0
            self.flushes = 0

        def write_span(self, *_args, **_kwargs):
            self.writes += 1

        def force_flush(self):
            self.flushes += 1
            return True

        def close(self):
            pass

    writer = Writer()
    store = TaskStatsStore(
        InMemorySignozClient(), writer, table="agentlens_trace", source_table="agentlens_trace"
    )

    store.write_terminal_snapshots(
        task_uuid="t-1",
        job_uuid="j-1",
        attempt=1,
        status="succeeded",
        stats=_stats(),
        business_time=datetime.now() - timedelta(minutes=5),
        owner_stats={f"owner-{index}": _stats() for index in range(501)},
    )

    assert writer.writes == 502
    assert writer.flushes == 2


def test_signoz_query_failure_propagates_without_fallback():
    class Reader:
        def query(self, *_args, **_kwargs):
            raise RuntimeError("signoz unavailable")

    store = TaskStatsStore(
        Reader(),
        InMemoryAntcollectorClient(),
        table="agentlens_trace",
        source_table="agentlens_trace",
    )

    with pytest.raises(RuntimeError, match="signoz unavailable"):
        store.query_succeeded(job_uuid="j-1")


def test_v3_stats_store_roundtrip_preserves_metadata_and_legacy_numbers():
    from tests.unit.service.test_diagnosis_stats_service import _v3_stats

    store, rows = _store()
    v3 = _v3_stats()
    period = datetime.now() - timedelta(minutes=5)
    store.write_snapshot(_snapshot("t-v3", period=period, stats=v3))
    store.write_snapshot(
        _snapshot("t-legacy", period=period - timedelta(minutes=1), stats=_stats())
    )
    result = {
        snapshot.task_uuid: snapshot.stats for snapshot in store.query_succeeded(job_uuid="j-1")
    }
    assert result["t-v3"] == v3
    assert result["t-legacy"] == _stats()
    assert "schema_version" not in result["t-legacy"]


def test_split_quality_snapshot_signs_and_proves_business_source_only():
    from unittest.mock import Mock

    from agentlens.domain.check_evidence import CheckExamples
    from agentlens.infra.signoz.dialect import SignozObDialect
    from tests.unit.service.test_diagnosis_stats_service import _v3_stats

    reader, writer = Mock(), InMemoryAntcollectorClient()
    reader.query_select.return_value = [{"trace_id": "observed", "verified": 1}]
    store = TaskStatsStore(
        reader,
        writer,
        table="signoz_diagnosis_outputs",
        source_table="signoz_traces",
        dialect=SignozObDialect(org_id="org"),
        service_token="test-window-key",
    )
    stats = _v3_stats()
    stats["skip_reasons"] = {"dg-old": {"missing_required_evidence": 1}}
    stats["diagnosers"]["dg-old"]["quality"]["skipped"] = 1
    sample = {
        "trace_id": "observed",
        "diagnoser_uuid": "dg-old",
        "phase": "pre_evaluate",
        "reason": "missing_required_evidence",
        "evidence": [],
    }
    scope = {"space_uuid": "space", "agent_uuid": "agent"}
    frozen = {
        "job": {"uuid": "job", "dataset_uuid": "dataset", **scope},
        "dataset": {
            "uuid": "dataset",
            "type": "signoz",
            **scope,
            "spec": {
                "scope_type": "space",
                "query": {"table": "signoz_traces"},
                "space_filter": "space",
                "space_column": "space_id",
                "agent_product_filter": "product",
                "agent_product_column": "agent_product",
            },
        },
    }
    store.write_snapshot(
        TaskStatsSnapshot(
            "task",
            "job",
            1,
            "succeeded",
            "global",
            "",
            stats,
            period=datetime.now(),
            space_uuid="space",
            check_examples=CheckExamples.model_validate({"skipped": [sample]}),
        ),
        execution_snapshot=frozen,
        observed_window_ids={"observed"},
    )
    identity_query = str(reader.query_select.call_args.args[0])
    assert 'FROM "signoz_traces"' in identity_query
    assert set(writer.records) == {"signoz_diagnosis_outputs"}
    reader.query.return_value = writer.records["signoz_diagnosis_outputs"]
    snapshot = store.latest_succeeded(job_uuid="job", task_uuid="task")
    assert "FROM signoz_diagnosis_outputs" in reader.query.call_args.args[0]
    assert snapshot.window_source == ["signoz_traces", "product"]
    assert snapshot.window_checks.skipped[0].trace_id == "observed"
