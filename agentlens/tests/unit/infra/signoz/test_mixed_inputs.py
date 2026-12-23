"""Migrated mixed spans are removed before selection and on every material read."""

from unittest.mock import Mock

import pytest
from sqlalchemy import create_engine, text

from agentlens.domain.dataset import TraceQuerySpec
from agentlens.domain.errors import Validation
from agentlens.infra.signoz.client import SignozQueryError
from agentlens.infra.signoz.dialect import SignozObDialect, period_to_unix_nano
from agentlens.infra.signoz.ob_client import SignozObClient
from agentlens.service.datasource.diagnosis_input import read_authorized_diagnosis_rows
from agentlens.service.datasource.signoz import TraceStore
from agentlens.service.diagnosis_storage import DiagnosisStorage
from agentlens.service.quick_runs import preflight, validate_option_selection, validate_plan_current
from tests.unit.service.test_quick_runs import scoped_payload

STORAGE = DiagnosisStorage("split", "signoz_traces", "signoz_diagnosis_outputs")
START = "2026-06-01 00:00:00"
END = "2026-06-01 00:01:00"


@pytest.fixture(params=["sqlite", "native"])
def source(request):
    engine = (
        create_engine("sqlite://")
        if request.param == "sqlite"
        else request.getfixturevalue("engine")
    )
    key = "org_id VARCHAR(32), space_id VARCHAR(32), trace_id VARCHAR(32), span_id VARCHAR(32)"
    primary = "PRIMARY KEY (org_id, space_id, trace_id, span_id)"
    try:
        with engine.begin() as conn:
            conn.exec_driver_sql(
                f"CREATE TABLE signoz_traces ({key}, user_id VARCHAR(32), "
                "agent_product VARCHAR(32), "
                f"span_name VARCHAR(32), timestamp BIGINT, start_time_unix_nano BIGINT, {primary})"
            )
            for name in (STORAGE.mixed_table, STORAGE.result_table):
                conn.exec_driver_sql(f"CREATE TABLE {name} ({key}, {primary})")
            # A result-table collision must not suppress an unrelated business span.
            conn.exec_driver_sql(
                "INSERT INTO signoz_diagnosis_outputs VALUES ('org','s','trace-a','input')"
            )
            for trace_id, span_id, seconds in (
                ("trace-a", "input", 1),
                ("trace-a", "result", 8),
                ("trace-b", "input", 3),
                ("aaa-old", "input", -2),
                ("aaa-old", "result", 9),
            ):
                conn.execute(
                    text(
                        "INSERT INTO signoz_traces VALUES "
                        "('org','s',:trace,:span,'u','p','diagnosis_record',:ts,:ts)"
                    ),
                    {
                        "trace": trace_id,
                        "span": span_id,
                        "ts": period_to_unix_nano(START) + seconds * 10**9,
                    },
                )
            conn.exec_driver_sql(
                "INSERT INTO signoz_diagnosis_mixed VALUES "
                "('org','s','trace-a','result'), ('org','s','aaa-old','result'), "
                "('org','other','trace-a','input'), ('other','s','trace-b','input'), "
                "('org','s','different','input')"
            )
        store = TraceStore(
            SignozObClient("", engine=engine),
            dialect=SignozObDialect(org_id="org"),
            storage=STORAGE,
        )
        yield engine, store
    finally:
        with engine.begin() as conn:
            for name in (STORAGE.business_table, STORAGE.result_table, STORAGE.mixed_table):
                conn.exec_driver_sql(f"DROP TABLE IF EXISTS {name}")
        if request.param == "sqlite":
            engine.dispose()


def test_mixed_exclusions_apply_before_limits_and_again_on_hydration(source):
    _, store = source
    spec = TraceQuerySpec(STORAGE.business_table, start_time=START, end_time=END, limit=1)
    ids, fields = store.read_trace_targets(spec, {"span_id"}, {"diagnosis_record"})
    assert ids == ["trace-a"]
    assert [r["span_id"] for r in fields] == ["input"]
    recent = store.read_recent_trace_rows(spec, count=1)
    assert [r["trace_id"] for rows in recent for r in rows] == ["trace-b"]
    recent = store.read_recent_trace_rows(spec, count=3)
    assert [(row["trace_id"], row["span_id"]) for rows in recent for row in rows] == [
        ("trace-b", "input"),
        ("trace-a", "input"),
    ]
    assert [r["span_id"] for r in store.read_trace_rows_by_id(spec, "trace-a")] == ["input"]
    assert [r["span_id"] for r in store.read_trace_spans_batch_range(spec, ids, START, END)] == [
        "input"
    ]


def test_option_selection_uses_scoped_business_ids_without_a_time_window(source):
    engine, store = source
    payload = scoped_payload()
    payload["trace_ids"] = ["aaa-old", "trace-b", "trace-a"]
    validate_option_selection(store, payload)
    # Only an old diagnostic copy remains for the selected product and subject.
    for field in ("agent_product", "user_id"):
        with engine.begin() as conn:
            conn.exec_driver_sql(
                f"UPDATE signoz_traces SET {field}='other' "
                "WHERE trace_id='trace-a' AND span_id='input'"
            )
        with pytest.raises(Validation, match="QUICK_TRACE_SCOPE_REJECTED"):
            validate_option_selection(store, payload)
        with engine.begin() as conn:
            conn.exec_driver_sql("UPDATE signoz_traces SET agent_product='p', user_id='u'")
    # The check at submission remains authoritative even after a successful preview.
    validate_option_selection(store, payload)
    with engine.begin() as conn:
        conn.exec_driver_sql("DELETE FROM signoz_traces WHERE trace_id='trace-b'")
    with pytest.raises(Validation, match="QUICK_TRACE_SCOPE_REJECTED"):
        preflight(Mock(), store, payload)


def test_exact_reads_and_frozen_plans_fail_closed_if_selection_moves(source):
    engine, store = source
    payload, session = scoped_payload(), Mock()
    spec = payload["dataset_spec"]
    plan = preflight(session, store, payload)["plan"]
    rows = read_authorized_diagnosis_rows(
        store, dataset_spec=spec, trace_ids=["trace-a"], expected_space_uuid="s"
    )
    assert [row["span_id"] for row in rows["trace-a"]] == ["input"]
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "DELETE FROM signoz_traces WHERE trace_id='trace-a' AND span_id='input'"
        )
    with pytest.raises(Validation, match="QUICK_TRACE_SCOPE_REJECTED"):
        validate_plan_current(session, store, plan)
    with pytest.raises(ValueError):
        read_authorized_diagnosis_rows(
            store, dataset_spec=spec, trace_ids=["trace-a"], expected_space_uuid="s"
        )
    assert not session.mock_calls
    with engine.begin() as conn:
        conn.exec_driver_sql("DROP TABLE signoz_diagnosis_mixed")
    with pytest.raises(SignozQueryError):
        store.read_explicit_trace_rows(spec, ["trace-a"])
