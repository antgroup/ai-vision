"""Offline scheduling behavior across a sandbox policy boundary."""

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import Integer, MetaData, create_engine, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker
from structlog.testing import capture_logs

from agentlens.domain.enums import JobStatus, JobTriggerType
from agentlens.domain.job import Job
from agentlens.infra.ob.models import (
    DatasetModel,
    DiagnoserModel,
    JobModel,
    SandboxBindingModel,
    SpaceAdmissionModel,
    TaskModel,
)
from agentlens.infra.ob.tables.job_table import JobTable
from agentlens.infra.ob.tables.task_table import TaskTable
from agentlens.kernel.master.schedule_scanner import ScheduleScanner


@pytest.fixture
def schedule_session():
    engine = create_engine("sqlite://")
    metadata = MetaData()
    for model in (
        DatasetModel,
        DiagnoserModel,
        JobModel,
        SandboxBindingModel,
        SpaceAdmissionModel,
        TaskModel,
    ):
        table = model.__table__.to_metadata(metadata)
        if "id" in table.c:
            table.c.id.type = Integer()
    metadata.create_all(engine)
    with sessionmaker(engine, expire_on_commit=False)() as session:
        yield session
    engine.dispose()


def _seed_custom_schedule(session, label, baseline, *, schedule_cron: str | None = "* * * * *"):
    scope = {"space_uuid": "space-" + label, "agent_uuid": "agent"}
    audit = {"gmt_create": baseline, "gmt_modified": baseline}
    session.add(
        DatasetModel(
            uuid="dataset-" + label,
            name="dataset",
            type="signoz",
            spec={"runtime_type": "other", "query": {}},
            **scope,
            **audit,
        )
    )
    session.add(
        DiagnoserModel(
            uuid="diagnoser-" + label,
            name="rule",
            type="custom",
            mode="rule",
            version="1",
            spec={
                "metrics": [{"name": "quality"}],
                "code": 'def evaluate(trace):\n    return {"metrics": []}',
            },
            **scope,
            **audit,
        )
    )
    session.add(
        JobModel(
            uuid="job-" + label,
            name=label,
            trigger_type="schedule",
            schedule_cron=schedule_cron,
            status="enabled",
            dataset_uuid="dataset-" + label,
            diagnoser_uuids=["diagnoser-" + label],
            spec={},
            **scope,
            **audit,
        )
    )
    session.commit()


def test_required_sandbox_without_default_does_not_starve_other_spaces(schedule_session):
    session = schedule_session
    baseline = datetime(2026, 11, 2, 12, 0)
    _seed_custom_schedule(session, "requires-sandbox", baseline)
    _seed_custom_schedule(session, "healthy", baseline)
    session.add(SandboxBindingModel(space_uuid="space-requires-sandbox", require_sandbox=1))
    session.commit()
    scanner = ScheduleScanner(
        JobTable(session), TaskTable(session), now_fn=lambda: baseline + timedelta(minutes=2)
    )

    with capture_logs() as logs:
        scanner._tick_sync()
        scanner._tick_sync()

    tasks = session.scalars(select(TaskModel).order_by(TaskModel.scheduled_at)).all()
    assert [(task.job_uuid, task.scheduled_at) for task in tasks] == [
        ("job-healthy", datetime(2026, 11, 2, 12, 1)),
        ("job-healthy", datetime(2026, 11, 2, 12, 2)),
    ]
    assert all(
        task.execution_snapshot["diagnosers"][0]["spec"]["sandbox"] == {"mode": "local"}
        for task in tasks
    )
    rejected = [entry for entry in logs if entry.get("event") == "schedule.job_unavailable"]
    assert len(rejected) == 2
    assert all(
        entry["job_uuid"] == "job-requires-sandbox"
        and entry["space_uuid"] == "space-requires-sandbox"
        and entry["dataset_uuid"] == "dataset-requires-sandbox"
        and entry["error_type"] == "Validation"
        and "err" not in entry
        for entry in rejected
    )


def test_corrupt_dataset_spec_does_not_starve_other_spaces_and_recovers(schedule_session):
    session = schedule_session
    baseline = datetime(2026, 11, 2, 12, 0)
    _seed_custom_schedule(session, "corrupt-dataset", baseline)
    _seed_custom_schedule(session, "healthy", baseline)
    bad_dataset = session.scalar(
        select(DatasetModel).where(DatasetModel.uuid == "dataset-corrupt-dataset")
    )
    bad_dataset.spec = None
    session.commit()

    scanner = ScheduleScanner(
        JobTable(session),
        TaskTable(session),
        now_fn=lambda: baseline + timedelta(minutes=1),
    )

    with capture_logs() as logs:
        scanner._tick_sync()
        scanner.now_fn = lambda: baseline + timedelta(minutes=2)
        scanner._tick_sync()

    tasks = session.scalars(select(TaskModel).order_by(TaskModel.scheduled_at)).all()
    assert [(task.job_uuid, task.scheduled_at) for task in tasks] == [
        ("job-healthy", datetime(2026, 11, 2, 12, 1)),
        ("job-healthy", datetime(2026, 11, 2, 12, 2)),
    ]
    rejected = [entry for entry in logs if entry.get("event") == "schedule.job_unavailable"]
    assert len(rejected) == 2
    assert all(
        entry["job_uuid"] == "job-corrupt-dataset"
        and entry["space_uuid"] == "space-corrupt-dataset"
        and entry["dataset_uuid"] == "dataset-corrupt-dataset"
        and entry["error_type"] == "Validation"
        and "err" not in entry
        for entry in rejected
    )

    bad_dataset.spec = {"runtime_type": "other", "query": {"table": "trace"}}
    session.commit()
    scanner._tick_sync()
    recovered = session.scalars(
        select(TaskModel)
        .where(TaskModel.job_uuid == "job-corrupt-dataset")
        .order_by(TaskModel.scheduled_at)
    ).all()
    assert [task.scheduled_at for task in recovered] == [
        datetime(2026, 11, 2, 12, 1),
        datetime(2026, 11, 2, 12, 2),
    ]


def test_invalid_selector_and_invalid_cron_do_not_starve_other_spaces(schedule_session):
    session = schedule_session
    baseline = datetime(2026, 11, 2, 12, 0)
    _seed_custom_schedule(session, "bad-selector", baseline)
    _seed_custom_schedule(session, "bad-cron", baseline)
    _seed_custom_schedule(session, "healthy", baseline)

    bad_selector_ds = session.scalar(
        select(DatasetModel).where(DatasetModel.uuid == "dataset-bad-selector")
    )
    bad_selector_ds.spec = {
        "runtime_type": "other",
        "query": {"table": "trace"},
        "selector": {"type": "retired_selector"},
    }
    bad_cron_job = session.scalar(select(JobModel).where(JobModel.uuid == "job-bad-cron"))
    bad_cron_job.schedule_cron = "not a cron"
    session.commit()

    scanner = ScheduleScanner(
        JobTable(session),
        TaskTable(session),
        now_fn=lambda: baseline + timedelta(minutes=1),
    )

    with capture_logs() as logs:
        scanner._tick_sync()

    tasks = session.scalars(select(TaskModel)).all()
    assert [(task.job_uuid, task.scheduled_at) for task in tasks] == [
        ("job-healthy", datetime(2026, 11, 2, 12, 1)),
    ]
    rejected = {
        entry["job_uuid"]: entry
        for entry in logs
        if entry.get("event") == "schedule.job_unavailable"
    }
    assert set(rejected) == {"job-bad-selector", "job-bad-cron"}
    assert rejected["job-bad-selector"]["space_uuid"] == "space-bad-selector"
    assert rejected["job-bad-selector"]["dataset_uuid"] == "dataset-bad-selector"
    assert rejected["job-bad-selector"]["error_type"] == "Validation"
    assert "err" not in rejected["job-bad-selector"]
    assert rejected["job-bad-cron"]["space_uuid"] == "space-bad-cron"
    assert rejected["job-bad-cron"]["dataset_uuid"] == "dataset-bad-cron"
    assert rejected["job-bad-cron"]["error_type"] == "Validation"
    assert "err" not in rejected["job-bad-cron"]


@pytest.mark.parametrize(
    ("field", "bad_value"),
    [
        ("spec", "bad"),
        ("spec", ["bad"]),
        ("spec", ["ab"]),
        ("spec", 123),
        ("spec", []),
        ("diagnoser_uuids", "bad"),
        ("diagnoser_uuids", 123),
        ("diagnoser_uuids", [123]),
    ],
)
def test_malformed_job_row_does_not_starve_other_spaces_across_ticks(
    schedule_session, field, bad_value
):
    session = schedule_session
    baseline = datetime(2026, 11, 2, 12, 0)
    _seed_custom_schedule(session, "malformed", baseline)
    _seed_custom_schedule(session, "healthy", baseline)
    bad_job = session.scalar(select(JobModel).where(JobModel.uuid == "job-malformed"))
    setattr(bad_job, field, bad_value)
    session.commit()

    jobs = JobTable(session)
    with pytest.raises(ValueError):
        jobs.list_enabled_schedule_jobs()

    scanner = ScheduleScanner(
        jobs,
        TaskTable(session),
        now_fn=lambda: baseline + timedelta(minutes=1),
    )

    with capture_logs() as logs:
        scanner._tick_sync()
        scanner.now_fn = lambda: baseline + timedelta(minutes=2)
        scanner._tick_sync()

    tasks = session.scalars(select(TaskModel).order_by(TaskModel.scheduled_at)).all()
    assert [(task.job_uuid, task.scheduled_at) for task in tasks] == [
        ("job-healthy", datetime(2026, 11, 2, 12, 1)),
        ("job-healthy", datetime(2026, 11, 2, 12, 2)),
    ]
    rejected = [entry for entry in logs if entry.get("event") == "schedule.job_unavailable"]
    assert len(rejected) == 2
    assert all(
        entry["job_uuid"] == "job-malformed"
        and entry["space_uuid"] == "space-malformed"
        and entry["dataset_uuid"] == "dataset-malformed"
        and entry["error_type"] == "ValueError"
        and "err" not in entry
        for entry in rejected
    )


def test_malformed_job_during_emit_reload_does_not_starve_other_spaces(
    schedule_session, monkeypatch
):
    session = schedule_session
    baseline = datetime(2026, 11, 2, 12, 0)
    _seed_custom_schedule(session, "corrupt-reload", baseline)
    _seed_custom_schedule(session, "healthy", baseline)
    jobs = JobTable(session)
    original_reload = jobs.get_by_uuid_for_update

    def corrupt_before_reload(uuid):
        if uuid == "job-corrupt-reload":
            row = session.scalar(select(JobModel).where(JobModel.uuid == uuid))
            row.spec = "bad"
            session.flush()
        return original_reload(uuid)

    monkeypatch.setattr(jobs, "get_by_uuid_for_update", corrupt_before_reload)
    scanner = ScheduleScanner(
        jobs,
        TaskTable(session),
        now_fn=lambda: baseline + timedelta(minutes=1),
    )

    with capture_logs() as logs:
        scanner._tick_sync()

    tasks = session.scalars(select(TaskModel)).all()
    assert [(task.job_uuid, task.scheduled_at) for task in tasks] == [
        ("job-healthy", datetime(2026, 11, 2, 12, 1)),
    ]
    rejected = [entry for entry in logs if entry.get("event") == "schedule.job_unavailable"]
    assert len(rejected) == 1
    assert rejected[0]["job_uuid"] == "job-corrupt-reload"
    assert rejected[0]["space_uuid"] == "space-corrupt-reload"
    assert rejected[0]["dataset_uuid"] == "dataset-corrupt-reload"
    assert rejected[0]["error_type"] == "ValueError"
    assert "err" not in rejected[0]


def test_invalid_six_field_and_empty_persisted_crons_do_not_emit_or_starve(schedule_session):
    session = schedule_session
    baseline = datetime(2026, 11, 2, 12, 0)
    bad_crons = {
        "six-field": "* * * * * *",
        "empty-cron": "",
        "blank-cron": "   ",
        "null-cron": None,
    }
    for label, cron in bad_crons.items():
        _seed_custom_schedule(session, label, baseline, schedule_cron=cron)
    _seed_custom_schedule(session, "padded-valid", baseline, schedule_cron="  *  * * * *  ")
    _seed_custom_schedule(session, "healthy", baseline)

    scanner = ScheduleScanner(
        JobTable(session),
        TaskTable(session),
        now_fn=lambda: baseline + timedelta(minutes=2),
    )

    with capture_logs() as logs:
        scanner._tick_sync()

    tasks = session.scalars(
        select(TaskModel).order_by(TaskModel.job_uuid, TaskModel.scheduled_at)
    ).all()
    assert [(task.job_uuid, task.scheduled_at) for task in tasks] == [
        ("job-healthy", datetime(2026, 11, 2, 12, 1)),
        ("job-healthy", datetime(2026, 11, 2, 12, 2)),
        ("job-padded-valid", datetime(2026, 11, 2, 12, 1)),
        ("job-padded-valid", datetime(2026, 11, 2, 12, 2)),
    ]
    rejected = {
        entry["job_uuid"]: entry
        for entry in logs
        if entry.get("event") == "schedule.job_unavailable"
    }
    assert set(rejected) == {f"job-{label}" for label in bad_crons}
    for label in bad_crons:
        entry = rejected[f"job-{label}"]
        assert entry["space_uuid"] == f"space-{label}"
        assert entry["dataset_uuid"] == f"dataset-{label}"
        assert entry["error_type"] == "Validation"
        assert "err" not in entry


def test_missing_baseline_timestamps_does_not_starve_other_spaces(schedule_session):
    session = schedule_session
    baseline = datetime(2026, 11, 2, 12, 0)
    _seed_custom_schedule(session, "healthy", baseline)
    real_jobs = JobTable(session)
    healthy = real_jobs.get_by_uuid("job-healthy")
    missing_ts = Job(
        uuid="job-missing-ts",
        space_uuid="space-missing-ts",
        agent_uuid="agent",
        name="missing-ts",
        description="",
        trigger_type=JobTriggerType.SCHEDULE,
        schedule_cron="* * * * *",
        status=JobStatus.ENABLED,
        dataset_uuid="dataset-missing-ts",
        diagnoser_uuids=["diagnoser-missing-ts"],
        gmt_create=None,
        gmt_modified=None,
        creator=None,
        modifier=None,
        spec={},
    )
    fake_jobs = SimpleNamespace(
        s=session,
        list_enabled_schedule_jobs=lambda: [missing_ts, healthy],
        get_by_uuid_for_update=real_jobs.get_by_uuid_for_update,
    )
    scanner = ScheduleScanner(
        fake_jobs,
        TaskTable(session),
        now_fn=lambda: baseline + timedelta(minutes=1),
    )

    with capture_logs() as logs:
        scanner._tick_sync()

    tasks = session.scalars(select(TaskModel)).all()
    assert [(task.job_uuid, task.scheduled_at) for task in tasks] == [
        ("job-healthy", datetime(2026, 11, 2, 12, 1)),
    ]
    rejected = [entry for entry in logs if entry.get("event") == "schedule.job_unavailable"]
    assert len(rejected) == 1
    assert rejected[0]["job_uuid"] == "job-missing-ts"
    assert rejected[0]["space_uuid"] == "space-missing-ts"
    assert rejected[0]["dataset_uuid"] == "dataset-missing-ts"
    assert rejected[0]["error_type"] == "Validation"
    assert "err" not in rejected[0]


def test_unexpected_database_failure_during_job_listing_still_aborts_scan(
    schedule_session, monkeypatch
):
    baseline = datetime(2026, 11, 2, 12, 0)
    _seed_custom_schedule(schedule_session, "healthy", baseline)
    scanner = ScheduleScanner(
        JobTable(schedule_session),
        TaskTable(schedule_session),
        now_fn=lambda: baseline + timedelta(minutes=1),
    )
    failure = OperationalError("SELECT ...", {}, RuntimeError("database unavailable"))

    def unavailable(*args, **kwargs):
        raise failure

    monkeypatch.setattr(schedule_session, "scalars", unavailable)
    with capture_logs() as logs:
        with pytest.raises(OperationalError) as raised:
            scanner._tick_sync()
    assert raised.value is failure
    assert [entry for entry in logs if entry.get("event") == "schedule.job_unavailable"] == []


def test_unexpected_database_failure_still_aborts_scan(schedule_session, monkeypatch):
    baseline = datetime(2026, 11, 2, 12, 0)
    _seed_custom_schedule(schedule_session, "healthy", baseline)
    scanner = ScheduleScanner(
        JobTable(schedule_session),
        TaskTable(schedule_session),
        now_fn=lambda: baseline + timedelta(minutes=1),
    )
    failure = OperationalError("SELECT ...", {}, RuntimeError("database unavailable"))

    def unavailable(*args, **kwargs):
        raise failure

    monkeypatch.setattr(scanner, "_emit_task", unavailable)
    with pytest.raises(OperationalError) as raised:
        scanner._tick_sync()
    assert raised.value is failure
