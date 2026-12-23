"""Startup, authorization and reader/writer consistency on a provisioned split namespace."""

from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from agentlens.config import Settings
from agentlens.domain.dataset import TraceQuerySpec
from agentlens.domain.errors import Validation
from agentlens.domain.trace_source import NativeTraceSource, encode_source_refs
from agentlens.infra.antcollector import InMemoryAntcollectorClient
from agentlens.infra.signoz.dialect import SignozObDialect
from agentlens.infra.signoz.ob_client import SignozObClient
from agentlens.kernel.runtime import Runtime
from agentlens.kernel.worker.runner import Runner
from agentlens.main import build_app
from agentlens.service import diagnosis_storage as storage
from agentlens.service.datasource.diagnosis_input import read_authorized_diagnosis_rows
from agentlens.service.datasource.signoz import TraceStore
from agentlens.service.ingest_exporter import make_ingest_exporter
from agentlens.service.quick_runs import preflight, validate_plan_current
from agentlens.service.trace_deletion import NativeTraceDeletion
from agentlens.web import deps
from agentlens.web.errors import install_error_handlers
from agentlens.web.routes import dataset, diagnoser, internal
from tests.unit.service.test_authorized_diagnosis_input import output_span
from tests.unit.service.test_quick_runs import scoped_payload

BUSINESS = "signoz_traces"
RESULTS = "signoz_diagnosis_outputs"
INSTALLATION_ID = "c" * 32
SPLIT = storage.DiagnosisStorage(
    "split", BUSINESS, RESULTS, "telemetry", INSTALLATION_ID, has_mixed_outputs=False
)
DIALECT = SignozObDialect(org_id="org")


@pytest.fixture
def configured(monkeypatch, tmp_path):
    monkeypatch.delenv("OTEL_SDK_DISABLED", raising=False)
    monkeypatch.setattr("agentlens.config._resolve_env_file", lambda: "")
    for key, value in {
        "SIGNOZ_OB_URL": "mysql+pymysql://test/telemetry",
        "SIGNOZ_SPANS_TABLE": BUSINESS,
        "SIGNOZ_ORG_ID": "org",
        "SIGNOZ_INGEST_ENDPOINT": "http://provider/",
        "AIVISION_DIAGNOSIS_STORAGE_MODE": "split",
        "AIVISION_DIAGNOSIS_STORAGE_KEY": "private-fixture-key",
        "AIVISION_INGEST_TOKEN_URL": "http://platform/ingest-tokens",
        "AGENTLENS_TOKEN": "service-token",
        "ANTCOLLECTOR_ENDPOINT": "http://collector/v1/traces",
        "AIVISION_TRACE_DELETION_EPOCH": "",
    }.items():
        monkeypatch.setenv(key, value)
    get = Mock(
        return_value=httpx.Response(
            200,
            request=httpx.Request("GET", "http://provider/v1/diagnosis-storage"),
            json={
                "schema_version": 1,
                "installation_id": INSTALLATION_ID,
                "mode": "split",
                "prefix": "signoz",
                "business_table": BUSINESS,
                "result_table": RESULTS,
            },
        )
    )
    monkeypatch.setattr(storage.httpx, "get", get)
    engine = create_engine(f"sqlite:///{tmp_path}/telemetry.db")
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE signoz_diagnosis_storage "
            "(id INTEGER, storage_mode TEXT, schema_version INTEGER, ready INTEGER, "
            "installation_id TEXT)"
        )
        connection.exec_driver_sql(
            "INSERT INTO signoz_diagnosis_storage VALUES (1,'split',1,1,?)", (INSTALLATION_ID,)
        )
        for name in (BUSINESS, RESULTS, SPLIT.mixed_table):
            connection.exec_driver_sql(
                f"CREATE TABLE {name} (org_id TEXT, space_id TEXT, trace_id TEXT, span_id TEXT)"
            )
    reader = SignozObClient("", engine=engine)
    monkeypatch.setattr(storage, "SignozObClient", lambda *_args, **_kwargs: reader)
    deps.get_settings.cache_clear()
    deps.get_trace_store.cache_clear()
    try:
        yield get, engine
    finally:
        deps.get_settings.cache_clear()
        deps.get_trace_store.cache_clear()
        engine.dispose()


@pytest.mark.asyncio
async def test_same_split_destinations_for_api_remote_and_local_workers(configured, monkeypatch):
    get, _ = configured
    settings = build_app().state.settings
    assert settings is deps.get_settings()
    assert settings.diagnosis_storage == SPLIT
    assert "private-fixture-key" not in repr(settings) + repr(settings.to_safe_dict())

    sessions = Mock()
    reader = Mock()
    writer = InMemoryAntcollectorClient()
    monkeypatch.setattr(internal, "_engine_factory", lambda: sessions)
    monkeypatch.setattr(internal, "get_native_trace_deletion", lambda: None)
    monkeypatch.setattr(deps, "get_native_trace_deletion", lambda: None)
    monkeypatch.setattr("agentlens.infra.signoz.ob_client.SignozObClient", lambda *a, **kw: reader)
    stores = [
        (
            deps.get_trace_store(reader, DIALECT),
            deps.get_record_store(reader, writer, DIALECT),
            deps.get_task_stats_store(reader, writer, DIALECT),
        )
    ]
    remote = internal._make_runner(reader, writer, DIALECT, sessions())
    stores.append((remote.traces, remote.records, remote.task_stats))

    async def capture(runner, task_uuid):
        stores.append((runner.traces, runner.records, runner.task_stats))

    monkeypatch.setattr(Runner, "run", capture)
    local, client = Runtime(settings, session_factory=sessions)._make_local_execute()
    try:
        await local("task")
    finally:
        client.close()
    assert len(stores) == 3
    for traces, records, stats in stores:
        assert traces.storage == SPLIT
        assert records.table == stats.table == RESULTS
        assert stats.is_native_window_table(BUSINESS)
        assert not stats.is_native_window_table(RESULTS)

    get.assert_called_once_with(
        "http://provider/v1/diagnosis-storage",
        headers={"X-AIVision-Diagnosis-Storage-Key": "private-fixture-key"},
        follow_redirects=False,
        trust_env=False,
        timeout=5,
    )


def test_each_startup_rechecks_mixed_spans_before_omitting_locator_reads(configured):
    _, engine = configured

    def check_queries(*, mixed):
        reader = Mock()
        reader.query.return_value = []
        store = TraceStore(reader, dialect=DIALECT, storage=Settings().diagnosis_storage)
        store.read_trace_targets(TraceQuerySpec(BUSINESS), set(), set())
        store.read_explicit_trace_rows(scoped_payload()["dataset_spec"], ["trace-a"])
        for call in (reader.query, reader.query_select):
            assert (SPLIT.mixed_table in str(call.call_args.args[0])) is mixed

    check_queries(mixed=False)
    with engine.begin() as conn:
        conn.exec_driver_sql("INSERT INTO signoz_diagnosis_mixed VALUES ('org','s','retired','')")
    check_queries(mixed=False)
    # A new offline migration can introduce mixed spans under the same installation ID.
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "INSERT INTO signoz_diagnosis_mixed VALUES ('org','s','trace-a','result')"
        )
    check_queries(mixed=True)


def test_indeterminate_locator_probe_prevents_startup(configured, monkeypatch):
    reader = Mock()
    reader.query.return_value = [
        {
            "storage_mode": "split",
            "schema_version": 1,
            "installation_id": INSTALLATION_ID,
            "has_mixed_outputs": None,
        }
    ]
    monkeypatch.setattr(storage, "SignozObClient", lambda *args, **kwargs: reader)
    with pytest.raises(storage.DiagnosisStorageError, match="mixed-span"):
        build_app()
    reader.close.assert_called_once()


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE signoz_diagnosis_storage SET storage_mode='legacy'",
        "UPDATE signoz_diagnosis_storage SET ready=0",
        "UPDATE signoz_diagnosis_storage SET schema_version=2",
        "UPDATE signoz_diagnosis_storage SET installation_id='bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb'",
        "UPDATE signoz_diagnosis_storage SET installation_id=NULL",
        "DROP TABLE signoz_diagnosis_outputs",
        "DROP TABLE signoz_traces",
        "DROP TABLE signoz_diagnosis_mixed",
    ],
)
def test_split_reader_incompatible_with_provider_prevents_startup(configured, sql):
    _, engine = configured
    with engine.begin() as connection:
        connection.exec_driver_sql(sql)
    with pytest.raises(storage.DiagnosisStorageError):
        build_app()


@pytest.mark.parametrize(
    "status, response", [(302, "{}"), (401, "{}"), (200, "null"), (200, "sensitive")]
)
def test_explicit_capability_failure_never_selects_legacy(configured, status, response):
    get, _ = configured
    get.return_value = httpx.Response(
        status, request=httpx.Request("GET", "http://provider"), text=response
    )
    with pytest.raises(storage.DiagnosisStorageError) as exc:
        build_app()
    assert "private-fixture-key" not in str(exc.value)
    assert "sensitive" not in str(exc.value)


def test_missing_discovery_key_blocks_startup(configured, monkeypatch):
    get, _ = configured
    monkeypatch.delenv("AIVISION_DIAGNOSIS_STORAGE_MODE")
    monkeypatch.delenv("AIVISION_DIAGNOSIS_STORAGE_KEY")
    with pytest.raises(storage.DiagnosisStorageError, match="discovery key"):
        build_app()
    get.assert_not_called()


def test_missing_storage_marker_blocks_startup(configured, monkeypatch):
    _, engine = configured
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP TABLE signoz_diagnosis_storage")
    monkeypatch.delenv("AIVISION_DIAGNOSIS_STORAGE_MODE")
    with pytest.raises(storage.DiagnosisStorageError):
        build_app()


def test_maintenance_probe_never_starts_runtime_or_exposes_work_routes(
    configured, monkeypatch, tmp_path
):
    monkeypatch.setenv("AIVISION_DIAGNOSIS_MAINTENANCE", "true")
    runtime = Mock(side_effect=AssertionError("probe must not start workers"))
    monkeypatch.setattr("agentlens.main.Runtime", runtime)
    engine = create_engine(f"sqlite:///{tmp_path}/health.db")
    monkeypatch.setattr("agentlens.main._engine_factory", lambda: sessionmaker(engine))
    try:
        with TestClient(build_app()) as client:
            assert client.get("/internal/healthz").status_code == 200
            assert client.get("/internal/readyz").status_code == 200
            assert client.get("/internal/config").status_code == 401
            client.headers.update({"x-antmonitor-token": "service-token"})
            assert client.get("/internal/config").json()["diagnosis_maintenance"] is True
            assert client.get("/openapi.json").status_code == 404
            assert client.post("/api/v1/dataset").status_code == 404
            assert client.post("/internal/execute").status_code == 404
        runtime.assert_not_called()
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    "setting, value",
    [
        ("AIVISION_DIAGNOSIS_STORAGE_KEY", ""),
        ("SIGNOZ_INGEST_ENDPOINT", ""),
        ("SIGNOZ_INGEST_ENDPOINT", "http://user:password@provider/"),
        ("SIGNOZ_ORG_ID", " "),
        ("ANTCOLLECTOR_ENDPOINT", ""),
        ("AIVISION_INGEST_TOKEN_URL", ""),
        ("AGENTLENS_TOKEN", ""),
        ("OTEL_SDK_DISABLED", "true"),
    ],
)
def test_missing_split_dependencies_never_start_or_use_unscoped_exporter(
    configured, monkeypatch, setting, value
):
    get, _ = configured
    monkeypatch.setenv(setting, value)
    with pytest.raises(storage.DiagnosisStorageError):
        build_app()
    get.assert_not_called()
    if setting not in {"AIVISION_DIAGNOSIS_STORAGE_KEY", "SIGNOZ_INGEST_ENDPOINT"}:
        with pytest.raises(storage.DiagnosisStorageError):
            make_ingest_exporter(Settings(), Mock())


@pytest.mark.parametrize(
    "name",
    [
        RESULTS,
        "other.signoz_traces",
        "telemetry.results_view",
        "`telemetry` . `SIGNOZ_DIAGNOSIS_OUTPUTS`",
    ],
)
def test_dataset_and_editor_reject_non_business_sources_before_query(name):
    app = FastAPI()
    install_error_handlers(app)
    app.include_router(dataset.router)
    app.include_router(diagnoser.router)
    reader, datasets = Mock(), Mock()
    app.dependency_overrides[deps.get_settings] = lambda: SimpleNamespace(diagnosis_storage=SPLIT)
    app.dependency_overrides[deps.get_trace_store] = lambda: TraceStore(reader, storage=SPLIT)
    app.dependency_overrides[deps.get_dataset_table] = lambda: datasets
    spec = {"query": {"table": name}, "runtime_type": "codex", "mode": "legacy"}
    payload = {"space_uuid": "s", "agent_uuid": "a", "name": "data", "type": "signoz", "spec": spec}
    with TestClient(app) as client:
        assert client.post("/api/v1/dataset", json=payload).status_code == 422
        for extra in ({}, {"trace_id": "t"}):
            response = client.post(
                "/api/v1/diagnoser/trace-sample",
                json={"dataset_type": "signoz", "spec": spec, **extra},
            )
            assert response.status_code == 422
    assert not reader.mock_calls and not datasets.mock_calls


def test_frozen_or_indirect_references_never_query_results():
    reader = Mock()
    traces = TraceStore(reader, storage=SPLIT)
    allowed, denied = TraceQuerySpec(BUSINESS), TraceQuerySpec(RESULTS)
    for query in (
        lambda: traces.read_explicit_trace_rows({"query": {"table": RESULTS}}, ["id"]),
        lambda: traces.read_trace_rows_by_id(denied, "id"),
        lambda: traces.read_recent_trace_rows(denied),
        lambda: traces.read_recent_trace_rows(allowed, trace_spec=denied),
        lambda: traces.read_trace_targets(denied, set(), set()),
        lambda: traces.read_trace_spans_batch_range(denied, ["id"], "start", "end"),
    ):
        with pytest.raises(Validation, match="native business trace table"):
            query()
    assert not reader.mock_calls


def test_exact_selection_uses_verified_business_source_for_both_quick_and_specialist():
    reader = Mock()
    reader.query_select.return_value = [output_span("trace-a")]
    traces = TraceStore(reader, dialect=DIALECT, storage=SPLIT)
    payload, session = scoped_payload(), Mock()
    payload["dataset_spec"]["query"]["table"] = "`telemetry`.`signoz_traces`"
    plan = preflight(session, traces, payload)["plan"]
    assert plan["dataset_spec"]["query"]["table"] == BUSINESS
    validate_plan_current(session, traces, plan)
    assert read_authorized_diagnosis_rows(
        traces, dataset_spec=payload["dataset_spec"], trace_ids=["trace-a"], expected_space_uuid="s"
    ) == {"trace-a": [output_span("trace-a")]}
    payload["trace_ids"].append("missing")
    with pytest.raises(Validation, match="QUICK_TRACE_SCOPE_REJECTED"):
        preflight(session, traces, payload)
    with pytest.raises(ValueError):
        read_authorized_diagnosis_rows(
            traces,
            dataset_spec=payload["dataset_spec"],
            trace_ids=payload["trace_ids"],
            expected_space_uuid="s",
        )
    assert not session.mock_calls


def test_native_source_identity_and_evidence_use_different_tables(configured):
    service = NativeTraceDeletion(Settings(), Mock())
    spec = scoped_payload()["dataset_spec"]
    spec["query"]["table"] = "`telemetry`.`signoz_traces`"
    assert service.is_native_dataset(spec, "s")
    spec["query"]["table"] = RESULTS
    assert not service.is_native_dataset(spec, "s")
    ref = NativeTraceSource("org", "s", "a", "a" * 32, "1")
    reader = Mock()
    reader.query.return_value = [
        {
            "task_uuid": "task",
            "evidence_kind": "diagnosis_record",
            "target_trace_id": ref.trace_id,
            "source_refs": encode_source_refs([ref]),
            "publisher": "true",
        }
    ]
    assert service._telemetry_task_ids([ref], reader, DIALECT) == {"task"}
    sql = reader.query.call_args.args[0]
    assert "FROM `signoz_diagnosis_outputs`" in sql and "signoz_traces" not in sql


@pytest.mark.parametrize(
    "override",
    [
        {"schema_version": True},
        {"schema_version": 2},
        {"installation_id": None},
        {"installation_id": "C" * 32},
        {"installation_id": "a" * 31},
        {"mode": "unknown"},
        {"prefix": "untrusted."},
        {"result_table": BUSINESS},
        {"business_table": "db.signoz_traces"},
        {"result_table": "wrong_diagnosis_outputs"},
    ],
)
def test_split_rejects_unknown_or_conflicting_descriptor(override):
    capability = {
        "schema_version": 1,
        "installation_id": INSTALLATION_ID,
        "mode": "split",
        "prefix": "signoz",
        "business_table": BUSINESS,
        "result_table": RESULTS,
        **override,
    }
    with pytest.raises(storage.DiagnosisStorageError):
        storage.resolve_diagnosis_storage(
            expected_mode="split", business_table=BUSINESS, capability=capability
        )


def test_no_capability_is_never_a_split_downgrade():
    with pytest.raises(storage.DiagnosisStorageError):
        storage.resolve_diagnosis_storage(
            expected_mode="split", business_table=BUSINESS, capability=None
        )


def test_keyed_legacy_reader_also_requires_migration(configured, monkeypatch):
    get, _ = configured
    monkeypatch.setenv("AIVISION_DIAGNOSIS_STORAGE_MODE", "legacy")
    with pytest.raises(storage.DiagnosisStorageError, match="split"):
        build_app()
    get.assert_not_called()


def test_native_startup_distinguishes_old_schema_and_split_marker(engine, mysql_url, monkeypatch):
    def reader():
        return Settings(
            _env_file=None,
            SIGNOZ_OB_URL=mysql_url,
            SIGNOZ_ORG_ID="org",
            SIGNOZ_SPANS_TABLE="probe_traces",
            AGENTLENS_TOKEN="local",
            ANTCOLLECTOR_ENDPOINT="http://collector/v1/traces",
            SIGNOZ_INGEST_ENDPOINT="http://provider",
            AIVISION_INGEST_TOKEN_URL="http://platform/ingest-tokens",
            AIVISION_DIAGNOSIS_STORAGE_KEY="key",
            AIVISION_DIAGNOSIS_STORAGE_MODE="split",
        )

    monkeypatch.delenv("OTEL_SDK_DISABLED", raising=False)
    descriptor = httpx.Response(
        200,
        request=httpx.Request("GET", "http://provider"),
        json={
            "schema_version": 1,
            "installation_id": INSTALLATION_ID,
            "mode": "split",
            "prefix": "probe",
            "business_table": "probe_traces",
            "result_table": "probe_diagnosis_outputs",
        },
    )
    monkeypatch.setattr(storage.httpx, "get", Mock(return_value=descriptor))
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TABLE probe_traces (org_id VARCHAR(32), space_id VARCHAR(32), "
            "trace_id VARCHAR(32), span_id VARCHAR(16))"
        )
    try:
        with pytest.raises(storage.DiagnosisStorageError):
            _ = reader().diagnosis_record_table
        with engine.begin() as conn:
            conn.exec_driver_sql(
                "CREATE TABLE probe_diagnosis_storage "
                "(id INT PRIMARY KEY, storage_mode VARCHAR(16), schema_version INT, ready BOOLEAN, "
                "installation_id CHAR(32))"
            )
            conn.exec_driver_sql(
                "INSERT INTO probe_diagnosis_storage VALUES (1, 'split', 1, TRUE, %s)",
                (INSTALLATION_ID,),
            )
            conn.exec_driver_sql("CREATE TABLE probe_diagnosis_outputs LIKE probe_traces")
        with pytest.raises(storage.DiagnosisStorageError):
            _ = reader().diagnosis_record_table
        with engine.begin() as conn:
            conn.exec_driver_sql("CREATE TABLE probe_diagnosis_mixed LIKE probe_traces")
        clean = reader()
        assert clean.diagnosis_record_table == "probe_diagnosis_outputs"
        assert clean.diagnosis_storage.has_mixed_outputs is False
        with engine.begin() as conn:
            conn.exec_driver_sql(
                "INSERT INTO probe_diagnosis_mixed VALUES ('org','s','old',''), "
                "('org','s','trace-a','result')"
            )
        assert reader().diagnosis_storage.has_mixed_outputs is True
        with engine.begin() as conn:
            conn.exec_driver_sql(
                "UPDATE probe_diagnosis_storage SET installation_id=%s", ("b" * 32,)
            )
        with pytest.raises(storage.DiagnosisStorageError, match="installation"):
            _ = reader().diagnosis_record_table
    finally:
        with engine.begin() as conn:
            for table in ("diagnosis_storage", "diagnosis_mixed", "diagnosis_outputs", "traces"):
                conn.exec_driver_sql(f"DROP TABLE IF EXISTS probe_{table}")
