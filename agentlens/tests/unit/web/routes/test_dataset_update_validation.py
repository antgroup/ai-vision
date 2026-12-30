"""Offline validation tests for Dataset PATCH and corrupt-dataset Job triggers."""

from datetime import datetime
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Integer, MetaData, create_engine, event, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from agentlens.domain.errors import Validation
from agentlens.infra.ob.models import (
    DatasetModel,
    DiagnoserModel,
    JobModel,
    ModelConnectionModel,
    SandboxBindingModel,
    SpaceAdmissionModel,
    TaskModel,
)
from agentlens.infra.ob.tables.dataset_table import DatasetTable
from agentlens.infra.ob.tables.diagnoser_table import DiagnoserTable
from agentlens.infra.ob.tables.job_table import JobTable
from agentlens.infra.ob.tables.task_table import TaskTable
from agentlens.web import deps
from agentlens.web.errors import install_error_handlers
from agentlens.web.routes import dataset as dataset_routes
from agentlens.web.routes import job as job_routes
from agentlens.web.schemas.dataset import DatasetUpdate


@pytest.fixture
def offline_env():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "before_cursor_execute", retval=True)
    def _strip_for_update(_conn, _cursor, statement, parameters, _context, _executemany):
        if " FOR UPDATE" in statement:
            statement = statement.replace(" FOR UPDATE", "")
        return statement, parameters

    metadata = MetaData()
    for model in (
        DatasetModel,
        DiagnoserModel,
        JobModel,
        ModelConnectionModel,
        SandboxBindingModel,
        SpaceAdmissionModel,
        TaskModel,
    ):
        table = model.__table__.to_metadata(metadata)
        if "id" in table.c:
            table.c.id.type = Integer()
    metadata.create_all(engine)

    session = sessionmaker(engine, expire_on_commit=False)()
    app = FastAPI()
    install_error_handlers(app)
    app.include_router(dataset_routes.router)
    app.include_router(job_routes.router)
    app.dependency_overrides[deps.get_dataset_table] = lambda: DatasetTable(session)
    app.dependency_overrides[deps.get_job_table] = lambda: JobTable(session)
    app.dependency_overrides[deps.get_task_table] = lambda: TaskTable(session)
    app.dependency_overrides[deps.get_diagnoser_table] = lambda: DiagnoserTable(session)
    app.dependency_overrides[deps.get_settings] = lambda: SimpleNamespace(
        token="test-token",
        port=18080,
    )

    client = TestClient(app)
    try:
        yield client, session
    finally:
        session.close()
        engine.dispose()


@pytest.mark.parametrize("bad_spec", [None, [], "invalid", 123, True])
def test_dataset_patch_rejects_null_and_non_object_spec_preserving_existing(offline_env, bad_spec):
    client, session = offline_env
    original_spec = {
        "runtime_type": "custom-runtime",
        "query": {"table": "trace", "time_range": "10m"},
    }
    created = client.post(
        "/api/v1/dataset",
        json={
            "space_uuid": "space-1",
            "agent_uuid": "agent-1",
            "name": "ds-valid",
            "type": "signoz",
            "spec": original_spec,
        },
    )
    assert created.status_code == 201, created.text
    dataset_uuid = created.json()["uuid"]

    rejected = client.patch(f"/api/v1/dataset/{dataset_uuid}", json={"spec": bad_spec})
    assert rejected.status_code == 422
    assert rejected.json()["code"] == "validation"

    fetched = client.get(f"/api/v1/dataset/{dataset_uuid}")
    assert fetched.status_code == 200
    assert fetched.json()["spec"] == original_spec
    stored_spec = session.scalar(select(DatasetModel.spec).where(DatasetModel.uuid == dataset_uuid))
    assert stored_spec == original_spec


def test_dataset_patch_omitting_spec_updates_description_and_preserves_spec(offline_env):
    client, _ = offline_env
    original_spec = {
        "runtime_type": "custom-runtime",
        "query": {"table": "trace", "time_range": "10m"},
    }
    created = client.post(
        "/api/v1/dataset",
        json={
            "space_uuid": "space-1",
            "agent_uuid": "agent-1",
            "name": "ds-desc",
            "type": "signoz",
            "spec": original_spec,
        },
    )
    assert created.status_code == 201
    dataset_uuid = created.json()["uuid"]

    updated = client.patch(
        f"/api/v1/dataset/{dataset_uuid}",
        json={"description": "updated description"},
    )
    assert updated.status_code == 200
    assert updated.json()["description"] == "updated description"
    assert updated.json()["spec"] == original_spec


def test_update_dataset_route_rejects_constructed_null_spec(offline_env):
    client, session = offline_env
    original_spec = {
        "runtime_type": "custom-runtime",
        "query": {"table": "trace"},
    }
    created = client.post(
        "/api/v1/dataset",
        json={
            "space_uuid": "space-1",
            "agent_uuid": "agent-1",
            "name": "ds-direct",
            "type": "signoz",
            "spec": original_spec,
        },
    )
    assert created.status_code == 201
    dataset_uuid = created.json()["uuid"]

    table = DatasetTable(session)
    constructed = DatasetUpdate.model_construct(spec=None, _fields_set={"spec"})
    with pytest.raises(Validation, match="dataset spec must be an object"):
        dataset_routes.update_dataset(dataset_uuid, constructed, table)

    assert table.get_by_uuid(dataset_uuid).spec == original_spec


@pytest.mark.parametrize(
    "corrupt_spec",
    [
        ["bad"],
        "bad",
        123,
        None,
        [],
        {"runtime_type": "custom-runtime"},
        {"runtime_type": "custom-runtime", "query": "not-an-object"},
        {
            "runtime_type": "custom-runtime",
            "query": {"table": "trace"},
            "selector": {"type": "retired_selector"},
        },
    ],
)
def test_manual_trigger_returns_422_for_corrupt_persisted_dataset_spec(offline_env, corrupt_spec):
    client, session = offline_env
    now = datetime(2026, 12, 29, 10, 0)
    session.add(
        DatasetModel(
            uuid="ds-corrupt",
            space_uuid="space-1",
            agent_uuid="agent-1",
            name="ds-corrupt",
            type="signoz",
            spec=corrupt_spec,
            gmt_create=now,
            gmt_modified=now,
        )
    )
    session.add(
        DiagnoserModel(
            uuid="dg-corrupt",
            space_uuid="space-1",
            agent_uuid="agent-1",
            name="dg-corrupt",
            type="custom",
            mode="rule",
            version="v1",
            spec={
                "metrics": [{"name": "quality"}],
                "code": (
                    "def evaluate(trace):\n"
                    '    return {"metrics": [{"name": "quality", "verdict": "good"}]}\n'
                ),
            },
            gmt_create=now,
            gmt_modified=now,
        )
    )
    session.add(
        JobModel(
            uuid="job-corrupt",
            space_uuid="space-1",
            agent_uuid="agent-1",
            name="job-corrupt",
            trigger_type="manual",
            schedule_cron=None,
            status="enabled",
            dataset_uuid="ds-corrupt",
            diagnoser_uuids=["dg-corrupt"],
            spec={},
            gmt_create=now,
            gmt_modified=now,
        )
    )
    session.commit()

    response = client.post("/api/v1/job/job-corrupt/trigger")
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "validation"
    assert session.scalars(select(TaskModel)).all() == []


def test_manual_trigger_returns_422_for_corrupt_persisted_diagnoser_spec(offline_env):
    client, session = offline_env
    now = datetime(2026, 12, 29, 10, 0)
    session.add(
        DatasetModel(
            uuid="ds-valid-trigger",
            space_uuid="space-1",
            agent_uuid="agent-1",
            name="ds-valid-trigger",
            type="signoz",
            spec={"runtime_type": "custom-runtime", "query": {"table": "trace"}},
            gmt_create=now,
            gmt_modified=now,
        )
    )
    session.add(
        DiagnoserModel(
            uuid="dg-bad-spec",
            space_uuid="space-1",
            agent_uuid="agent-1",
            name="dg-bad-spec",
            type="custom",
            mode="rule",
            version="v1",
            spec=["bad"],
            gmt_create=now,
            gmt_modified=now,
        )
    )
    session.add(
        JobModel(
            uuid="job-bad-dg",
            space_uuid="space-1",
            agent_uuid="agent-1",
            name="job-bad-dg",
            trigger_type="manual",
            schedule_cron=None,
            status="enabled",
            dataset_uuid="ds-valid-trigger",
            diagnoser_uuids=["dg-bad-spec"],
            spec={},
            gmt_create=now,
            gmt_modified=now,
        )
    )
    session.commit()

    response = client.post("/api/v1/job/job-bad-dg/trigger")
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "validation"
    assert session.scalars(select(TaskModel)).all() == []
