from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine

from agentlens.domain.errors import NotFound
from agentlens.infra.signoz.client import InMemorySignozClient
from agentlens.infra.signoz.dialect import SignozObDialect
from agentlens.infra.signoz.ob_client import SignozObClient
from agentlens.service.datasource.signoz import TraceStore
from agentlens.web.routes.trace import selected_trace_window


def test_original_window_uses_all_scoped_rows_without_execution_or_list_cutoff():
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TABLE spans (org_id TEXT, space TEXT, product TEXT, owner TEXT, "
            "trace_id TEXT, timestamp BIGINT)"
        )
        source = ("tenant", "checkout", "eino", "member", "opaque")
        first = 1_700_000_000_000_000_000
        last = first + 9_000_000_000_000
        conn.exec_driver_sql(
            "INSERT INTO spans VALUES (?, ?, ?, ?, ?, ?)",
            [(*source, first), (*source, last)]
            + [(*source[:i], "other", *source[i + 1 :], last * 2) for i in range(len(source))],
        )
    spec = {
        "query": {"table": "spans", "time_range": "1h", "limit": 1},
        "trace_selection": {"mode": "explicit", "trace_ids": ["opaque", "expired"]},
        "scope_type": "personal",
        "space_column": "space",
        "space_filter": "checkout",
        "agent_product_column": "product",
        "agent_product_filter": "eino",
        "username_column": "owner",
        "username": "member",
    }
    jobs = SimpleNamespace(get_by_uuid=lambda _: SimpleNamespace(dataset_uuid="dataset"))
    datasets = SimpleNamespace(get_by_uuid=lambda _: SimpleNamespace(spec=spec))
    store = TraceStore(SignozObClient("", engine=engine), dialect=SignozObDialect(org_id="tenant"))

    def lookup(trace_id):
        return selected_trace_window(trace_id, "job", store, jobs, datasets)

    assert lookup("opaque") == {
        "trace_id": "opaque",
        "window": {"start_ms": first // 1_000_000, "end_ms": last // 1_000_000},
    }
    assert lookup("expired") == {"trace_id": "expired", "window": None}
    with pytest.raises(NotFound):
        lookup("other")
    del spec["trace_selection"]
    with pytest.raises(NotFound):
        lookup("opaque")


def test_flat_source_period_retains_explicit_offset():
    client = InMemorySignozClient()
    spec = {
        "query": {"table": "spans"},
        "space_column": "space",
        "space_filter": "checkout",
        "agent_product_column": "product",
        "agent_product_filter": "eino",
    }
    client.seed(
        "spans",
        [
            {
                "trace_id": "opaque",
                "space": "checkout",
                "product": "eino",
                "period": "2023-11-15T06:13:20+08:00",
            }
        ],
    )
    store = TraceStore(client)
    assert store.explicit_trace_window(spec, "opaque") == (1700000000000, 1700000000000)
    assert store.explicit_trace_window(spec, "expired") is None
