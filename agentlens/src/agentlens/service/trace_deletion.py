"""Durable admission for AgentLens copies of native Trace data."""

import json
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import timedelta
from hashlib import sha256
from threading import Event, Thread
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from agentlens.config import Settings
from agentlens.domain.errors import Conflict, ExternalUnavailable, Validation
from agentlens.domain.trace_source import (
    SOURCE_REFS_ATTRIBUTE,
    NativeTraceSource,
    decode_source_refs,
    encode_source_refs,
    exact_trace_ids,
)
from agentlens.infra.ob import trace_deletion_range as ranges
from agentlens.infra.ob.models import (
    DatasetModel,
    JobModel,
    TaskModel,
    TraceDeletionActivityModel,
    TraceDeletionRangeModel,
    TraceDeletionScopeModel,
)
from agentlens.infra.ob.trace_write_authority import (
    bind_trace_writer,
    database_now,
    require_current_trace_writers,
)
from agentlens.infra.signoz.client import SignozClient, SignozQueryError
from agentlens.infra.signoz.dialect import ColumnDialect, quote_identifier
from agentlens.infra.signoz.trace_deletion import NativeTraceDeletionClient
from agentlens.logging import get_logger

_OPEN_DELETION = ("prepared", "withdrawn")
MAX_TRACE_DELETION_ASSOCIATIONS = 10000
TRACE_DELETION_BATCH_SIZE = 250
_MANAGED_QUICK_RUN = "aivision.quick_diagnosis"
_WRITE_LEASE = timedelta(seconds=60)
_RENEW_SECONDS = 15
_log = get_logger("trace_deletion_gate")


@dataclass(frozen=True)
class QuickRunReceiptAssociation:
    receipt_uuid: str
    dataset_uuid: str
    job_uuid: str
    task_uuid: str
    agent_uuid: str


class TraceDeletionGate:
    def __init__(self, sessions: sessionmaker) -> None:
        self.sessions = sessions

    @contextmanager
    def _locked(self, space: str) -> Iterator[Session]:
        """Use one short row lock for membership changes, then release it before I/O."""
        with self.sessions.begin() as session:
            table = TraceDeletionScopeModel.__table__
            if session.get_bind().dialect.name == "sqlite":
                statement = sqlite_insert(table).values(space_uuid=space).on_conflict_do_nothing()
            else:
                statement = (
                    mysql_insert(table)
                    .values(space_uuid=space)
                    .on_duplicate_key_update(space_uuid=space)
                )
            session.execute(statement)
            session.execute(
                select(TraceDeletionScopeModel.space_uuid)
                .where(TraceDeletionScopeModel.space_uuid == space)
                .with_for_update()
            )
            yield session

    @contextmanager
    def writer(
        self, space: str, agent: str, *, verified: list[NativeTraceSource] | None = None
    ) -> Iterator[None]:
        """Caller rechecks source incarnations before starting diagnostic work."""
        writer = "writer-" + uuid4().hex
        ids = sorted({source.trace_id for source in verified or []})
        digest = ""
        if verified:
            owner_space, owner_agent, digest = self._manifest(verified)
            # Legacy command handlers compare only the owner and digest.
            # Distinguish a writer from a command over the same sources.
            digest = sha256(b"writer:" + digest.encode()).hexdigest()
            if (owner_space, owner_agent) != (space, agent):
                raise Conflict("source_busy")
        with self._locked(space) as session:
            scoped = ids if exact_trace_ids(ids) and ranges.supported(session) else None
            if ranges.conflicts(session, space, agent, _OPEN_DELETION, scoped):
                raise Conflict("source_busy")
            entry = TraceDeletionActivityModel(
                space_uuid=space,
                uuid=writer,
                agent_uuid=agent,
                phase="writer",
                lease_until=database_now(session) + _WRITE_LEASE,
                manifest_digest=digest,
            )
            session.add(entry)
            if scoped:
                ranges.store(session, entry, scoped)
        stop = Event()
        heartbeat = Thread(target=self._keep_writer, args=(space, writer, stop), daemon=True)
        heartbeat.start()
        try:
            with bind_trace_writer(space, writer):
                yield
        finally:
            stop.set()
            with self._locked(space) as session:
                entry = session.get(TraceDeletionActivityModel, (space, writer))
                if entry is not None:
                    if scoped and ranges.supported(session):
                        ranges.remove(session, entry)
                    session.delete(entry)

    def _keep_writer(self, space: str, writer: str, stop: Event) -> None:
        while not stop.wait(_RENEW_SECONDS):
            try:
                with self._locked(space) as session:
                    row = session.get(
                        TraceDeletionActivityModel, (space, writer), with_for_update=True
                    )
                    now = database_now(session)
                    if (
                        row is None
                        or row.phase != "writer"
                        or row.lease_until is None
                        or row.lease_until <= now
                    ):
                        return
                    row.lease_until = now + _WRITE_LEASE
            except Exception as exc:
                _log.warning("trace_deletion.writer_renewal_failed", error=type(exc).__name__)

    def check_publication(self) -> None:
        with self.sessions.begin() as session:
            require_current_trace_writers(session)

    @staticmethod
    def _manifest(sources: list[NativeTraceSource]) -> tuple[str, str, str]:
        if not sources:
            raise ValueError("missing native Trace deletion manifest")
        first = sources[0]
        if any(
            (source.org_id, source.space_id, source.agent_id)
            != (first.org_id, first.space_id, first.agent_id)
            for source in sources
        ):
            raise ValueError("mixed native Trace deletion scope")
        items = sorted(sources, key=lambda source: (source.trace_id, source.source_id))
        return (
            first.space_id,
            first.agent_id,
            sha256(encode_source_refs(items).encode()).hexdigest(),
        )

    @contextmanager
    def _command(
        self, command: str, sources: list[NativeTraceSource]
    ) -> Iterator[tuple[Session, TraceDeletionActivityModel | None, str, str, str]]:
        space, agent, digest = self._manifest(sources)
        with self._locked(space) as session:
            entry = session.get(TraceDeletionActivityModel, (space, command))
            if entry is not None and (entry.agent_uuid, entry.manifest_digest) != (agent, digest):
                raise Conflict("trace_not_deletable")
            yield session, entry, space, agent, digest

    def prepare(
        self,
        command: str,
        sources: list[NativeTraceSource],
        *,
        revoke_stale: bool = False,
        requested_ids: list[str] | None = None,
    ) -> bool:
        if requested_ids is not None and (
            not exact_trace_ids(requested_ids)
            or not {source.trace_id for source in sources}.issubset(requested_ids)
        ):
            raise Conflict("trace_not_deletable")
        with self._command(command, sources) as (session, entry, space, agent, digest):
            supported = ranges.supported(session)
            scoped = requested_ids if supported else None
            if entry is not None:
                if scoped and entry.phase in _OPEN_DELETION:
                    stored = session.get(TraceDeletionRangeModel, (space, command))
                    if stored is not None and ranges.read(entry, stored) != scoped:
                        raise Conflict("trace_not_deletable")
                return entry.phase in _OPEN_DELETION
            if revoke_stale:
                stale = session.scalars(
                    select(TraceDeletionActivityModel)
                    .where(
                        TraceDeletionActivityModel.space_uuid == space,
                        TraceDeletionActivityModel.agent_uuid.in_(("", agent)),
                        TraceDeletionActivityModel.phase == "writer",
                        TraceDeletionActivityModel.lease_until <= database_now(session),
                    )
                    .with_for_update()
                )
                for row in stale:
                    if supported:
                        ranges.remove(session, row)
                    row.phase = "revoked"
                session.flush()
            if ranges.conflicts(session, space, agent, (*_OPEN_DELETION, "writer"), scoped):
                raise Conflict("source_busy")
            activity = TraceDeletionActivityModel(
                space_uuid=space,
                uuid=command,
                agent_uuid=agent,
                phase="prepared",
                manifest_digest=digest,
            )
            session.add(activity)
            if scoped:
                ranges.store(session, activity, scoped)
            return True

    def release(self, command: str, sources: list[NativeTraceSource]) -> None:
        with self._command(command, sources) as (session, entry, space, agent, digest):
            if entry is None:
                session.add(
                    TraceDeletionActivityModel(
                        space_uuid=space,
                        uuid=command,
                        agent_uuid=agent,
                        phase="released",
                        manifest_digest=digest,
                    )
                )
            else:
                if ranges.supported(session):
                    ranges.remove(session, entry)
                entry.phase = "released"
                entry.affected_task_ids = None

    def collect_owned_tasks(self, sources: list[NativeTraceSource]) -> set[str]:
        space, _, _ = self._manifest(sources)
        expected = set(sources)
        requested_ids = {source.trace_id for source in sources}
        tasks: set[str] = set()
        with self.sessions() as session:
            statement = (
                select(TaskModel.uuid, TaskModel.execution_snapshot)
                .join(JobModel, JobModel.uuid == TaskModel.job_uuid)
                .where(
                    JobModel.space_uuid == space,
                    TaskModel.execution_snapshot.is_not(None),
                )
                .execution_options(yield_per=100)
            )
            for task, snapshot in session.execute(statement):
                if not isinstance(snapshot, dict) or snapshot.get("source_data_deleted"):
                    continue
                try:
                    refs = set(frozen_sources(snapshot)) | set(comparison_sources(snapshot))
                except (ValueError, TypeError) as exc:
                    raise Conflict("trace_not_deletable") from exc
                if (requested_ids & _frozen_trace_ids(snapshot)) - {ref.trace_id for ref in refs}:
                    raise Conflict("trace_not_deletable")
                if expected & refs:
                    tasks.add(task)
                    if len(tasks) > MAX_TRACE_DELETION_ASSOCIATIONS:
                        raise Conflict("trace_not_deletable")
        return tasks

    def capture(self, command: str, sources: list[NativeTraceSource], tasks: set[str]) -> None:
        if len(tasks) > MAX_TRACE_DELETION_ASSOCIATIONS:
            raise Conflict("trace_not_deletable")
        with self._command(command, sources) as (_, entry, _, _, _):
            if entry is None or entry.phase not in _OPEN_DELETION:
                raise Conflict("source_busy")
            if entry.affected_task_ids is None:
                entry.affected_task_ids = sorted(tasks)

    def is_captured(self, command: str, sources: list[NativeTraceSource]) -> bool:
        with self._command(command, sources) as (_, entry, _, _, _):
            return entry is not None and entry.affected_task_ids is not None

    def validate_receipts(
        self,
        command: str,
        sources: list[NativeTraceSource],
        receipts: list[QuickRunReceiptAssociation],
    ) -> None:
        with self._command(command, sources) as (session, entry, space, agent, _):
            if entry is None or entry.phase != "prepared" or entry.affected_task_ids is None:
                raise Conflict("source_busy")
            _receipt_datasets(session, space, agent, receipts)

    def withdraw_receipts(
        self,
        command: str,
        sources: list[NativeTraceSource],
        receipts: list[QuickRunReceiptAssociation],
    ) -> None:
        with self._command(command, sources) as (session, entry, space, agent, _):
            if entry is None or entry.phase == "writer":
                raise Conflict("source_busy")
            if entry.phase in ("released", "withdrawn"):
                return
            if entry.affected_task_ids is None:
                raise Conflict("source_busy")
            for dataset in _receipt_datasets(session, space, agent, receipts):
                dataset.spec = _retire_spec(dataset.spec)

    def withdraw(self, command: str, sources: list[NativeTraceSource]) -> bool:
        """Withdraw a captured prefix and report whether all Tasks have been processed."""
        with self._command(command, sources) as (session, entry, space, _, _):
            if entry is None or entry.phase == "writer":
                raise Conflict("source_busy")
            if entry.phase in ("released", "withdrawn"):
                return True
            if entry.affected_task_ids is None:
                raise Conflict("source_busy")
            ids = entry.affected_task_ids[:TRACE_DELETION_BATCH_SIZE]
            if ids:
                stmt = (
                    select(TaskModel, JobModel)
                    .join(JobModel, JobModel.uuid == TaskModel.job_uuid)
                    .where(JobModel.space_uuid == space, TaskModel.uuid.in_(ids))
                    .with_for_update()
                )
                dataset_ids = set()
                for task, job in session.execute(stmt):
                    _retire_task(task)
                    if (job.spec or {}).get("managed_by") == _MANAGED_QUICK_RUN:
                        dataset_ids.add(job.dataset_uuid)
                for dataset in _locked_datasets(session, space, dataset_ids):
                    if dataset.spec.get("managed_by") == _MANAGED_QUICK_RUN:
                        dataset.spec = _retire_spec(dataset.spec)
            entry.affected_task_ids = entry.affected_task_ids[len(ids) :]
            if entry.affected_task_ids:
                return False
            entry.phase = "withdrawn"
            return True


def _frozen_trace_ids(snapshot: dict) -> set[str]:
    policy = snapshot.get("execution_policy") or {}
    selection = (snapshot.get("dataset") or {}).get("spec", {}).get("trace_selection") or {}
    comparison = snapshot.get("comparison") or {}
    return set(
        (policy.get("fixed_trace_ids") or [])
        + (selection.get("trace_ids") or [])
        + (comparison.get("before_trace_ids") or [])
    )


def _retire_spec(spec: dict) -> dict:
    return {
        **spec,
        "trace_selection": {"mode": "explicit", "trace_ids": []},
        "source_data_deleted": True,
    }


def _locked_datasets(session: Session, space: str, ids: set[str]) -> list[DatasetModel]:
    if not ids:
        return []
    return list(
        session.scalars(
            select(DatasetModel)
            .where(DatasetModel.space_uuid == space, DatasetModel.uuid.in_(ids))
            .order_by(DatasetModel.uuid)
            .with_for_update()
        )
    )


def _receipt_datasets(
    session: Session, space: str, agent: str, receipts: list[QuickRunReceiptAssociation]
) -> list[DatasetModel]:
    """Verify the platform-selected receipts against this deletion's Agent and resources."""
    if not 1 <= len(receipts) <= TRACE_DELETION_BATCH_SIZE or any(
        receipt.agent_uuid != agent for receipt in receipts
    ):
        raise Conflict("trace_not_deletable")
    jobs = {
        job.uuid: job
        for job in session.scalars(
            select(JobModel)
            .where(
                JobModel.space_uuid == space,
                JobModel.uuid.in_({receipt.job_uuid for receipt in receipts}),
            )
            .order_by(JobModel.uuid)
            .with_for_update()
        )
    }
    dataset_ids = {receipt.dataset_uuid for receipt in receipts}
    datasets = {dataset.uuid: dataset for dataset in _locked_datasets(session, space, dataset_ids)}
    for receipt in receipts:
        dataset = datasets.get(receipt.dataset_uuid)
        if dataset is None:
            # A receipt can have been captured before its Dataset was provisioned.
            continue
        job = jobs.get(receipt.job_uuid)
        job_spec = (job.spec or {}) if job is not None else {}
        stored = job_spec.get("quick_receipt")
        if (
            job is None
            or (job.space_uuid, job.agent_uuid) != (space, agent)
            or (dataset.space_uuid, dataset.agent_uuid) != (space, agent)
            or job.dataset_uuid != dataset.uuid
            or job_spec.get("managed_by") != _MANAGED_QUICK_RUN
            or dataset.spec.get("managed_by") != _MANAGED_QUICK_RUN
            or dataset.spec.get("quick_receipt_uuid") != receipt.receipt_uuid
            or not isinstance(stored, dict)
            or any(
                stored.get(key) != getattr(receipt, key)
                for key in ("receipt_uuid", "dataset_uuid", "job_uuid", "task_uuid")
            )
        ):
            raise Conflict("trace_not_deletable")
    return list(datasets.values())


def _retire_task(task: TaskModel) -> None:
    snapshot = dict(task.execution_snapshot or {})
    dataset = snapshot.get("dataset")
    if isinstance(dataset, dict) and _frozen_trace_ids(snapshot):
        snapshot["dataset"] = {**dataset, "spec": _retire_spec(dataset["spec"])}
    for key in (
        "execution_policy",
        "comparison",
        "native_trace_sources",
        "native_trace_comparison_sources",
    ):
        snapshot.pop(key, None)
    snapshot["source_data_deleted"] = True
    task.execution_snapshot = snapshot
    task.stats = None
    task.msg = "source data deleted"


def _telemetry_source_ids(row: dict) -> set[str]:
    if row["evidence_kind"] == "diagnosis_record":
        return {row["target_trace_id"]}
    body = json.loads(row["examples_body"])
    return {
        entry["trace_id"]
        for envelope in (body, body.get("stats") or {})
        for group in (
            envelope.get("scoped_check_examples") or {},
            (envelope.get("window_checks") or {}).get("checks") or {},
            envelope.get("check_examples") or {},
        )
        for name in ("skipped", "evaluated")
        for entry in group.get(name, [])
        if entry.get("trace_id")
    }


class NativeTraceDeletion:
    def __init__(self, settings: Settings, sessions: sessionmaker) -> None:
        self.gate = TraceDeletionGate(sessions)
        self.native_table = settings.signoz_spans_table
        self.native_schema = make_url(settings.signoz_ob_url).database
        self.sources = NativeTraceDeletionClient(
            settings.signoz_ingest_endpoint,
            settings.signoz_trace_deletion_key,
            settings.signoz_org_id,
        )

    def is_native_dataset(self, spec: dict, space: str) -> bool:
        query = spec.get("query")
        table = query.get("table") if isinstance(query, dict) else None
        if not isinstance(table, str):
            return False
        native = self.native_table
        if table != native and table != f"{self.native_schema}.{native}":
            return False
        if spec.get("space_column") != "space_id" or spec.get("space_filter") != space:
            raise Validation("native Trace diagnosis requires a verified Space binding")
        return True

    @contextmanager
    def writers(
        self, space: str, verified: list[NativeTraceSource], *, expected_agent: str | None = None
    ) -> Iterator[None]:
        """Use a Space writer when a selection cannot prove the declared Agent."""
        # Cross-Agent selections still require fresh source identities. Only
        # the admission range changes, never the references rechecked below.
        admitted = verified
        if expected_agent is not None and any(ref.agent_id != expected_agent for ref in verified):
            admitted = []
        with ExitStack() as stack:
            agents = sorted({source.agent_id for source in admitted}) or [""]
            for agent in agents:
                scoped = [source for source in admitted if source.agent_id == agent]
                stack.enter_context(self.gate.writer(space, agent, verified=scoped))
            if verified:
                checked = self.sources.resolve(space, [source.trace_id for source in verified])
                if any(checked.get(source.trace_id) != source for source in verified):
                    raise Conflict("source_data_deleted")
            yield

    def prepare_copies(
        self,
        command: str,
        sources: list[NativeTraceSource],
        reader: SignozClient,
        dialect: ColumnDialect,
    ) -> None:
        requested_ids = self.sources.verify_command(command, sources, {"prepared"})
        if not self.gate.prepare(command, sources, revoke_stale=True, requested_ids=requested_ids):
            raise Conflict("trace_not_deletable")
        if self.gate.is_captured(command, sources):
            return
        try:
            task_ids = self.gate.collect_owned_tasks(sources)
            task_ids.update(self._telemetry_task_ids(sources, reader, dialect))
            self.gate.capture(command, sources, task_ids)
        except Conflict:
            self.gate.release(command, sources)
            raise
        except SignozQueryError as exc:
            raise ExternalUnavailable("diagnostic source verification unavailable") from exc

    def validate_receipts(
        self,
        command: str,
        sources: list[NativeTraceSource],
        receipts: list[QuickRunReceiptAssociation],
    ) -> None:
        self.sources.verify_command(command, sources, {"prepared"})
        self.gate.validate_receipts(command, sources, receipts)

    def withdraw_receipts(
        self,
        command: str,
        sources: list[NativeTraceSource],
        receipts: list[QuickRunReceiptAssociation],
    ) -> None:
        self.sources.verify_command(command, sources, {"committed", "complete"})
        self.gate.withdraw_receipts(command, sources, receipts)

    def withdraw_copies(self, command: str, sources: list[NativeTraceSource]) -> bool:
        self.sources.verify_command(command, sources, {"committed", "complete"})
        return self.gate.withdraw(command, sources)

    def _telemetry_task_ids(
        self, sources: list[NativeTraceSource], reader: SignozClient, dialect: ColumnDialect
    ) -> set[str]:
        """Require verified links for potential legacy copies before permitting source deletion."""
        expected = set(sources)
        col = dialect.col
        table = ".".join(quote_identifier(part) for part in self.native_table.split("."))
        ids = sorted({source.trace_id for source in sources})
        parameters = {
            "space": sources[0].space_id,
            **{f"id_{i}": tid for i, tid in enumerate(ids)},
            **{f"body_{i}": f'%"{tid}"%' for i, tid in enumerate(ids)},
        }
        predicates = list(dialect.base_predicates(parameters=parameters))
        space = col("space_id")
        predicates.append(f"({space} = :space OR {space} IS NULL OR {space} = '')")
        targets = ", ".join(f":id_{i}" for i in range(len(ids)))
        body = col("attributes.record.body")
        links = col(f"attributes.{SOURCE_REFS_ATTRIBUTE}")
        name = col("name")
        target = col("attributes.target_id")
        samples = " OR ".join(
            f"{body} LIKE :body_{i} OR {links} LIKE :body_{i}" for i in range(len(ids))
        )
        predicates.append(
            f"(({name} = 'diagnosis_record' AND {target} "
            f"IN ({targets})) OR ({name} = 'task_stats' AND ({samples})))"
        )
        where = " AND ".join(predicates)
        rows = reader.query(
            f"SELECT {col('attributes.task_uuid')} AS task_uuid, {name} AS evidence_kind, "
            f"{target} AS target_trace_id, "
            f"CASE WHEN {name} = 'task_stats' THEN {body} END AS examples_body, "
            f"{links} AS source_refs, "
            f"{col('resource.attributes.aivision.internal.evidence_publisher')} AS publisher "
            f"FROM {table} WHERE {where} LIMIT {MAX_TRACE_DELETION_ASSOCIATIONS + 1}",
            parameters=parameters,
            log_sql=False,
        )
        if len(rows) > MAX_TRACE_DELETION_ASSOCIATIONS:
            raise Conflict("trace_not_deletable")
        task_ids = set()
        requested_ids = set(ids)
        for row in rows:
            try:
                associated = _telemetry_source_ids(row) & requested_ids
                stored_refs = row.get("source_refs")
                if not associated and (row["evidence_kind"] != "task_stats" or not stored_refs):
                    continue
                refs = set(decode_source_refs(stored_refs))
                linked_ids = {ref.trace_id for ref in refs}
                if not associated and not requested_ids.intersection(linked_ids):
                    continue
                if (
                    not associated.issubset(linked_ids)
                    or row.get("publisher") not in (True, "true", "1")
                    or not isinstance(row.get("task_uuid"), str)
                    or not row["task_uuid"]
                    or any(
                        (ref.org_id, ref.space_id) != (sources[0].org_id, sources[0].space_id)
                        for ref in refs
                    )
                ):
                    raise ValueError("missing diagnostic source binding")
            except (ValueError, TypeError, KeyError, AttributeError) as exc:
                raise Conflict("trace_not_deletable") from exc
            if expected & refs:
                task_ids.add(row["task_uuid"])
        return task_ids


def make_trace_deletion(settings: Settings, sessions: sessionmaker) -> NativeTraceDeletion | None:
    if not settings.trace_deletion_epoch:
        return None
    if (
        not settings.signoz_ingest_endpoint
        or not settings.signoz_trace_deletion_key
        or not settings.aivision_ingest_token_url
    ):
        raise ValueError("native Trace deletion requires its paired Signoz ingest configuration")
    return NativeTraceDeletion(settings, sessions)


def frozen_sources(snapshot: dict | None) -> list[NativeTraceSource]:
    if not snapshot:
        return []
    return [NativeTraceSource(**ref) for ref in snapshot.get("native_trace_sources", [])]


def comparison_sources(snapshot: dict | None) -> list[NativeTraceSource]:
    if not snapshot:
        return []
    return [NativeTraceSource(**ref) for ref in snapshot.get("native_trace_comparison_sources", [])]


def complete_selection(ids: list[str], refs: list[NativeTraceSource]) -> bool:
    """A frozen list is proof only for the exact IDs in its own selection."""
    if (
        not isinstance(ids, list)
        or not 0 < len(ids) <= 1000
        or not all(isinstance(i, str) for i in ids)
    ):
        return False
    return len(set(ids)) == len(ids) == len(refs) and set(ids) == {ref.trace_id for ref in refs}


def frozen_admission(snapshot: dict | None) -> list[NativeTraceSource]:
    if not snapshot or snapshot.get("source_data_deleted"):
        return []
    selection = (snapshot.get("dataset") or {}).get("spec", {}).get("trace_selection") or {}
    ids = selection.get("trace_ids")
    if selection.get("mode") != "explicit" or not ids:
        return []
    policy = snapshot.get("execution_policy") or {}
    if "fixed_trace_ids" in policy and policy["fixed_trace_ids"] != ids:
        return []
    current = frozen_sources(snapshot)
    if not complete_selection(ids, current):
        return []
    previous = comparison_sources(snapshot)
    comparison = snapshot.get("comparison")
    if comparison or previous:
        if not comparison or not complete_selection(comparison.get("before_trace_ids"), previous):
            return []
    return current + previous
