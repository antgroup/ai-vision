import json
import re
import time
from collections.abc import Iterator
from contextlib import nullcontext
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from heapq import nlargest, nsmallest
from itertools import groupby
from typing import Any, TypeVar

from agentlens.domain.diagnosis_record import (
    DiagnosisRecord,
    DiagnosisRecordListItem,
    Execution,
    Metric,
    normalize_record_datetime,
)
from agentlens.domain.enums import ExecutionStatus, ReviewStatus, TargetType, Verdict
from agentlens.domain.errors import ExternalUnavailable, InvalidTimeRange, NotFound
from agentlens.domain.trace_source import (
    SOURCE_REFS_ATTRIBUTE,
    NativeTraceSource,
    encode_source_refs,
)
from agentlens.infra.antcollector import AntcollectorClient
from agentlens.infra.signoz.client import SignozClient, SignozQueryError
from agentlens.infra.signoz.dialect import ColumnDialect, FlatColumnDialect, SignozObDialect
from agentlens.service.diagnosis_record_query import RecordPage, record_detail_sql, record_page_sql
from agentlens.service.trace_deletion import NativeTraceDeletion


def _strip_prefix(row: dict[str, Any]) -> dict[str, Any]:
    """去掉 SigNoz 返回列名中的 'attributes.' 前缀。"""
    return {k.removeprefix("attributes."): v for k, v in row.items()}


def _dict_from_record(r: DiagnosisRecord) -> dict[str, Any]:
    d = asdict(r)
    if r.source is None:
        d.pop("source")
    snapshot = d.get("trace_snapshot") or {}
    context = snapshot.pop("context", None)
    if isinstance(context, dict) and context:
        d["context"] = context
    d["trace_snapshot"] = snapshot
    d["target_type"] = r.target_type.value
    d["review_status"] = r.review_status.value
    d["metrics"] = [{**asdict(metric), "verdict": metric.verdict.value} for metric in r.metrics]
    d["execution"] = {
        **asdict(r.execution),
        "status": r.execution.status.value,
    }
    for field_name in ("reviewed_at", "diagnosed_at", "target_created_at"):
        value = normalize_record_datetime(d.get(field_name))
        d[field_name] = value.isoformat() if value is not None else None
    return d


def _promoted_target_created_at(value: Any) -> str:
    target_created_at = normalize_record_datetime(value)
    if target_created_at is not None and target_created_at.tzinfo is not None:
        target_created_at = target_created_at.astimezone().replace(tzinfo=None)
    return (
        target_created_at.isoformat(sep=" ", timespec="microseconds")
        if target_created_at is not None
        else ""
    )


def _promoted_attributes(record: dict[str, Any]) -> dict[str, Any]:
    metrics = [
        Metric(
            name=item["name"],
            verdict=Verdict(item["verdict"]),
            reason=item.get("reason", ""),
            evidence=item.get("evidence") or {},
        )
        for item in record.get("metrics") or []
    ]
    execution_data = record.get("execution") or {}
    execution = Execution(
        status=ExecutionStatus(execution_data["status"]),
        code=str(execution_data.get("code") or ""),
        msg=str(execution_data.get("msg") or ""),
        evidence=execution_data.get("evidence") or {},
    )
    from agentlens.domain.diagnosis_record import DiagnosisResult, derive_summary, derive_verdict

    result = DiagnosisResult(metrics=metrics, execution=execution)
    attributes = {
        # Collector 按 span 属性 space_id 关联到遥测库 space_id 列。
        "space_id": str(record.get("space_uuid") or ""),
        "uuid": str(record.get("uuid", "")),
        "job_uuid": str(record.get("job_uuid", "")),
        "task_uuid": str(record.get("task_uuid", "")),
        "diagnoser_uuid": str(record.get("diagnoser_uuid", "")),
        "diagnoser_version": str(record.get("diagnoser_version", "")),
        "target_type": str(record.get("target_type", "")),
        "target_id": str(record.get("target_id", "")),
        "owner_id": str(record.get("owner_id") or ""),
        "exp_ver_id": str(record.get("exp_ver_id") or ""),
        "model": str(record.get("model") or ""),
        "verdict": derive_verdict(metrics).value,
        "review_status": str(record.get("review_status", "")),
        "summary": derive_summary(result),
        "attempt": int(record.get("attempt", 0)),
        "reviewed_at": record.get("reviewed_at") or "",
        "diagnosed_at": record.get("diagnosed_at") or "",
        "target_created_at": _promoted_target_created_at(record.get("target_created_at")),
    }
    if "source" in record:
        attributes[SOURCE_REFS_ATTRIBUTE] = encode_source_refs(
            [NativeTraceSource(**record["source"])]
        )
    return attributes


def _legacy_result_metric(result: Any, *, legacy_summary: str) -> Metric:
    if not isinstance(result, dict):
        raise ValueError("legacy diagnosis result must be an object")
    status = result.get("status")
    if status == "failed":
        verdict = Verdict.FAILED
    elif status == "evaluated":
        passed = result.get("passed")
        if passed is True:
            verdict = Verdict.GOOD
        elif passed is False:
            verdict = Verdict.BAD
        else:
            raise ValueError("legacy evaluated result requires passed")
    else:
        raise ValueError(f"invalid legacy diagnosis result status: {status!r}")

    reason = str(result.get("reason") or "")
    if verdict == Verdict.BAD and not reason.strip():
        reason = legacy_summary or "历史诊断项未通过"
    evidence = result.get("evidence")
    return Metric(
        name=str(result.get("name") or ""),
        verdict=verdict,
        reason=reason,
        evidence=evidence if isinstance(evidence, dict) else {},
    )


def _legacy_body_result(body: dict[str, Any]) -> tuple[list[Metric], Execution]:
    # Temporary read compatibility. Remove on or after 2026-09-23 once all
    # pre-migration DiagnosisRecord bodies have expired from storage.
    legacy_summary = str(body.get("summary") or "")
    raw_results = body.get("results")
    if not isinstance(raw_results, list) or not raw_results:
        raise ValueError("legacy diagnosis record requires results")
    metrics = [
        _legacy_result_metric(result, legacy_summary=legacy_summary) for result in raw_results
    ]
    raw_evidence = body.get("evidence")
    execution_evidence = raw_evidence if isinstance(raw_evidence, dict) else {}
    if all(metric.verdict == Verdict.FAILED for metric in metrics):
        msg = legacy_summary or "；".join(dict.fromkeys(metric.reason for metric in metrics))
        execution = Execution.failed(
            "legacy_execution_failed",
            msg or "历史诊断执行失败",
            execution_evidence,
        )
    else:
        execution = Execution.succeeded(execution_evidence)
    return metrics, execution


def _body_result(body: dict[str, Any]) -> tuple[list[Metric], Execution]:
    if "metrics" not in body and "execution" not in body and "results" in body:
        return _legacy_body_result(body)

    metrics = [
        Metric(
            name=metric["name"],
            verdict=Verdict(metric["verdict"]),
            reason=metric.get("reason", ""),
            evidence=metric.get("evidence") or {},
        )
        for metric in body.get("metrics") or []
    ]
    execution_data = body.get("execution") or {}
    execution = Execution(
        status=ExecutionStatus(execution_data["status"]),
        code=str(execution_data.get("code") or ""),
        msg=str(execution_data.get("msg") or ""),
        evidence=execution_data.get("evidence") or {},
    )
    return metrics, execution


def _record_from_row(row: dict[str, Any]) -> DiagnosisRecord:
    """Deserialize complete detail from record.body.

    Compact list reads use promoted attributes and never call this function.
    """
    stripped = _strip_prefix(row)
    body_raw = stripped.get("record.body")
    if not isinstance(body_raw, str) or not body_raw:
        raise ValueError("diagnosis record detail row is missing record.body")
    d = json.loads(body_raw)
    if not isinstance(d, dict):
        raise ValueError("diagnosis record body must be an object")
    metrics, execution = _body_result(d)

    trace_snapshot = d.get("trace_snapshot") or {}
    if isinstance(d.get("context"), dict):
        trace_snapshot["context"] = d["context"]
    rec = DiagnosisRecord(
        uuid=d["uuid"],
        task_uuid=d["task_uuid"],
        job_uuid=d["job_uuid"],
        diagnoser_uuid=d["diagnoser_uuid"],
        diagnoser_version=d["diagnoser_version"],
        target_type=TargetType(d["target_type"]),
        target_id=d["target_id"],
        metrics=metrics,
        execution=execution,
        trace_snapshot=trace_snapshot,
        review_status=ReviewStatus(d["review_status"]),
        feedback=d.get("feedback"),
        reviewed_by=d.get("reviewed_by"),
        reviewed_at=normalize_record_datetime(d.get("reviewed_at")),
        diagnosed_at=normalize_record_datetime(d.get("diagnosed_at")),
        target_created_at=normalize_record_datetime(d.get("target_created_at")),
        owner_id=d.get("owner_id"),
        exp_ver_id=str(d.get("exp_ver_id") or ""),
        model=str(d.get("model") or ""),
        space_uuid=str(d.get("space_uuid") or ""),
        source=NativeTraceSource(**d["source"]) if "source" in d else None,
    )
    # Attempt is envelope metadata, not a Domain field.
    rec._attempt = stripped.get("attempt", d.get("attempt", 0))  # type: ignore[attr-defined]
    rec._period = stripped.get("period")  # type: ignore[attr-defined]
    return rec


def _history_record(row, check_identities, trace_id, space_uuid):
    """Verify the winning canonical detail against its envelope and the authorized check."""
    if any(row.get(key) not in (None, "", space_uuid) for key in ("space_id", "span_space")):
        return None
    try:
        record = _record_from_row(row)
        identity = (
            record.job_uuid,
            record.task_uuid,
            int(record._attempt or 0),
            record.diagnoser_uuid,
        )
        if (
            identity not in check_identities
            or record.target_type != TargetType.TRACE
            or record.target_id != trace_id
            or record.space_uuid not in ("", space_uuid)
            or not _SAFE_ID.fullmatch(record.uuid)
            or any(
                row.get("attributes." + key) != getattr(record, key)
                for key in (
                    "uuid",
                    "job_uuid",
                    "task_uuid",
                    "diagnoser_uuid",
                    "target_id",
                    "target_type",
                    "verdict",
                )
            )
        ):
            return None
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError, OSError):
        # A missing or invalid canonical body cannot open standard detail.
        return None
    return identity, record


def _list_item_from_row(row: dict[str, Any]) -> DiagnosisRecordListItem:
    d = _strip_prefix(row)
    from agentlens.service.execution_snapshot import record_snapshot_definition

    try:
        body = json.loads(d.get("record.body", ""))
    except (ValueError, TypeError):
        body = {}
    if not isinstance(body, dict) or any(
        body.get(key) != d.get(key)
        for key in (
            "uuid",
            "job_uuid",
            "task_uuid",
            "diagnoser_uuid",
            "diagnoser_version",
            "target_type",
            "target_id",
        )
    ):
        body = {}
    definition = record_snapshot_definition(
        body.get("trace_snapshot", {}), d["diagnoser_uuid"], d["diagnoser_version"]
    )
    return DiagnosisRecordListItem(
        space_uuid=str(body.get("space_uuid") or ""),
        diagnoser_definition=definition,
        uuid=str(d["uuid"]),
        task_uuid=str(d["task_uuid"]),
        job_uuid=str(d["job_uuid"]),
        diagnoser_uuid=str(d["diagnoser_uuid"]),
        diagnoser_version=str(d["diagnoser_version"]),
        target_type=TargetType(d["target_type"]),
        target_id=str(d["target_id"]),
        verdict=Verdict(d["verdict"]),
        review_status=ReviewStatus(d["review_status"]),
        summary=str(d.get("summary") or ""),
        reviewed_at=d.get("reviewed_at"),
        diagnosed_at=d.get("diagnosed_at"),
        target_created_at=d.get("target_created_at"),
        owner_id=str(d["owner_id"]) if d.get("owner_id") not in (None, "") else None,
        exp_ver_id=str(d.get("exp_ver_id") or ""),
        model=str(d.get("model") or ""),
    )


_SAFE_ID = re.compile(r"^[a-zA-Z0-9_-]{1,128}$")
_SAFE_TS = re.compile(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?$")
_SAFE_QUERY_TS = re.compile(
    r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:[Zz]|[+-]\d{2}:\d{2})?$"
)
_SAFE_VERSION_TS = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:[+-]\d{2}:\d{2})?$"
)
_RECORD_VISIBILITY_FLUSH_TIMEOUT_MILLIS = 3_000
_RECORD_VISIBILITY_TIMEOUT_SECONDS = 5.0
_RECORD_VISIBILITY_POLL_INTERVAL_SECONDS = 0.2


def _esc(val: str, pattern: re.Pattern = _SAFE_ID) -> str:
    if not pattern.match(val):
        raise ValueError(f"unsafe SQL literal: {val!r}")
    return val


def _is_ambiguous_local_time(local_dt: datetime) -> bool:
    naive = local_dt.replace(tzinfo=None)
    first = naive.replace(fold=0).astimezone()
    second = naive.replace(fold=1).astimezone()
    return first.utcoffset() != second.utcoffset()


def _parse_query_time(val: str) -> tuple[datetime, str]:
    text = val.strip() if isinstance(val, str) else ""
    if not _SAFE_QUERY_TS.fullmatch(text):
        raise ValueError(f"unsafe SQL literal: {val!r}")
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is not None:
        local = parsed.astimezone()
        if _is_ambiguous_local_time(local):
            raise InvalidTimeRange(
                "time range falls in an ambiguous repeated local DST hour; "
                "run AgentLens in UTC or a fixed-offset timezone"
            )
        naive = local.replace(tzinfo=None)
        aware_utc = parsed.astimezone(UTC)
    else:
        naive = parsed
        aware_utc = parsed.astimezone(UTC)
    formatted = (
        naive.isoformat(sep=" ", timespec="microseconds")
        if naive.microsecond
        else naive.strftime("%Y-%m-%d %H:%M:%S")
    )
    return aware_utc, _esc(formatted, _SAFE_TS)


def _normalize_query_bounds(start_time: str, end_time: str) -> tuple[str, str]:
    start_utc, start_literal = _parse_query_time(start_time)
    end_utc, end_literal = _parse_query_time(end_time)
    if start_utc < end_utc and start_literal >= end_literal:
        raise InvalidTimeRange(
            "time range cannot be represented unambiguously in server-local naive time "
            "across a DST transition; run AgentLens in UTC or a fixed-offset timezone"
        )
    return start_literal, end_literal


def _dedup_latest(records: list[DiagnosisRecord]) -> list[DiagnosisRecord]:
    """按 uuid 去重,保留最新版本。

    优先级：相同 uuid → 最高 attempt 优先 → 同 attempt 内列表序号靠前
    （列表已按 period DESC 排序,首次出现即该 attempt 的最新物理写入）。
    """
    best: dict[str, DiagnosisRecord] = {}
    best_rank: dict[str, tuple[int, float]] = {}
    for record in records:
        rank = (
            int(getattr(record, "_attempt", 0) or 0),
            _datetime_rank(getattr(record, "_period", None)),
        )
        if record.uuid not in best or rank > best_rank[record.uuid]:
            best[record.uuid] = record
            best_rank[record.uuid] = rank
    return list(best.values())


_LIST_COLUMNS = (
    "period",
    "attributes.uuid",
    "attributes.task_uuid",
    "attributes.job_uuid",
    "attributes.diagnoser_uuid",
    "attributes.diagnoser_version",
    "attributes.target_type",
    "attributes.target_id",
    "attributes.owner_id",
    "attributes.exp_ver_id",
    "attributes.model",
    "attributes.verdict",
    "attributes.review_status",
    "attributes.summary",
    "attributes.reviewed_at",
    "attributes.diagnosed_at",
    "attributes.target_created_at",
    "attributes.attempt",
)

_OPTIONAL_LIST_COLUMNS = ("attributes.owner_id", "attributes.exp_ver_id", "attributes.model")
_MISSING_FIELD_PATTERNS = (
    re.compile(r'no field named\s+["`]([^"`]+)["`]', re.IGNORECASE),
    re.compile(r'unknown column\s+["`]?([a-zA-Z0-9_.]+)["`]?', re.IGNORECASE),
    re.compile(r'invalid column\s+["`]?([a-zA-Z0-9_.]+)["`]?', re.IGNORECASE),
    re.compile(
        r'(?:query validation failed for|column)\s+["`]?([a-zA-Z0-9_.]+)["`]?',
        re.IGNORECASE,
    ),
)


def _missing_optional_column(error: SignozQueryError) -> str | None:
    # Only inspect the field identified by the error prefix. SigNoz often
    # appends a complete list of valid fields; scanning the whole message can
    # therefore mistake a valid field (for example owner_id) for the missing
    # one when attributes.model is absent.
    message = str(error)
    for pattern in _MISSING_FIELD_PATTERNS:
        match = pattern.search(message)
        if not match:
            continue
        candidate = match.group(1)
        for column in _OPTIONAL_LIST_COLUMNS:
            if candidate.casefold() == column.casefold():
                return column
        return None
    return None


_FLAT_RECORD_BATCH_SIZE = 2_048
_RECORD_FILTER_BATCH_SIZE = 64
_PageValue = TypeVar("_PageValue")


def _datetime_rank(value: Any) -> float:
    normalized = normalize_record_datetime(value)
    return normalized.timestamp() if normalized is not None else float("-inf")


def _normalize_exp_ver_ids(values: list[str] | None) -> list[str]:
    normalized: list[str] = []
    for raw in values or []:
        value = raw.strip() if isinstance(raw, str) else ""
        if not value.isascii() or not value.isdigit():
            raise ValueError("exp_ver_id must contain digits only")
        if value not in normalized:
            normalized.append(value)
    return normalized


def _review_rank(row: dict[str, Any]) -> tuple:
    status = row.get("attributes.review_status") or "pending"
    return (
        status != ReviewStatus.PENDING,
        _datetime_rank(row.get("attributes.reviewed_at")),
        status in (ReviewStatus.CONFIRMED, ReviewStatus.FALSE_POSITIVE),
        status,
    )


def _flat_version_rank(row: dict[str, Any]) -> tuple:
    return (
        int(row.get("attributes.attempt") or 0),
        _datetime_rank(row.get("period")),
        *_review_rank(row),
        str(row.get("attributes.record.body") or ""),
    )


def _flat_winners(
    reader: SignozClient, sql: str, parameters: dict[str, Any]
) -> Iterator[dict[str, Any]]:
    # Flat/local readers have no native span key. Keep a UUID group open across
    # batch boundaries, including when one Record has more versions than a batch.
    def batches() -> Iterator[dict[str, Any]]:
        start = 0
        while True:
            query = (
                f"{sql} ORDER BY `attributes.uuid` ASC, `attributes.attempt` DESC, `period` DESC, "
                "`attributes.review_status`, `attributes.reviewed_at`, `attributes.record.body` "
                f"LIMIT {_FLAT_RECORD_BATCH_SIZE} OFFSET {start}"
            )
            rows = reader.query(query, parameters=parameters) if parameters else reader.query(query)
            yield from rows
            if len(rows) < _FLAT_RECORD_BATCH_SIZE:
                return
            start += len(rows)

    for _, versions in groupby(batches(), key=lambda row: row["attributes.uuid"]):
        yield max(versions, key=_flat_version_rank)


def _span_key(row: dict[str, Any]) -> tuple[str, str, str]:
    return row["space_id"], row["trace_id"], row["span_id"]


def _list_column(dialect: ColumnDialect, name: str) -> str:
    if name == "attributes.exp_ver_id":
        # JSON_UNQUOTE returns text for a JSON null. Canonical experiment strings
        # may exceed JSON_VALUE's default 512-character return width.
        return f"NULLIF({dialect.col(name)}, 'null') AS `{name}`"
    if name in ("attributes.model", "attributes.owner_id"):
        return f"{dialect.nullable_text_col(name)} AS `{name}`"
    return dialect.select_col(name)


@dataclass(frozen=True)
class _RecordFilters:
    """Predicates requiring Python case folding or historical definition validation."""

    keyword: str
    category: str | None
    frozen_by_task: dict[str, list[str]] | None
    legacy_diagnosers: list[str]

    def columns(self, page: RecordPage) -> list[str]:
        columns = []
        if time.daylight:
            columns.extend(
                [
                    "attributes.uuid",
                    "attributes.review_status",
                    "attributes.reviewed_at",
                    f"attributes.{page.sort_by}",
                ]
            )
        if self.keyword:
            columns.extend(["attributes.target_id", "attributes.summary"])
        if self.category is not None or self.frozen_by_task is not None:
            columns.extend(["attributes.task_uuid", "attributes.diagnoser_uuid"])
        if self.category is not None:
            columns.extend(["attributes.uuid", "attributes.job_uuid", "attributes.record.body"])
        return list(dict.fromkeys(columns))

    def matches(self, row: dict[str, Any]) -> bool:
        if self.keyword and not any(
            self.keyword in str(row.get(key) or "").casefold()
            for key in ("attributes.target_id", "attributes.summary")
        ):
            return False
        if self.category is not None:
            return _matches_record_category(
                row, self.category, self.frozen_by_task or {}, self.legacy_diagnosers
            )
        if self.frozen_by_task is not None:
            return row["attributes.diagnoser_uuid"] in self.frozen_by_task.get(
                row["attributes.task_uuid"], []
            )
        return True


def _matches_record_category(
    row: dict[str, Any],
    category: str,
    frozen_diagnoser_by_task: dict[str, list[str]],
    legacy_diagnoser_uuids: list[str],
) -> bool:
    d = _strip_prefix(row)
    try:
        body = json.loads(d.get("record.body", ""))
    except (ValueError, TypeError):
        return False
    if not isinstance(body, dict) or any(
        body.get(key) != d.get(key) for key in ("uuid", "job_uuid", "task_uuid", "diagnoser_uuid")
    ):
        return False
    snapshot = body.get("trace_snapshot", {})
    if not isinstance(snapshot, dict):
        return False
    if "schema_version" in snapshot and (
        type(snapshot["schema_version"]) is not int or snapshot["schema_version"] != 3
    ):
        return False
    if "score_policy_version" in snapshot and snapshot["score_policy_version"] != "lightweight-v1":
        return False
    if "diagnoser_definition" in snapshot:
        definition = snapshot["diagnoser_definition"]
        return (
            isinstance(definition, dict)
            and definition.get("uuid") == d["diagnoser_uuid"]
            and isinstance(definition.get("category"), str)
            and definition.get("category") in {"outcome", "process", "safety", "system"}
            and definition["category"] == category
        )
    if d["task_uuid"] in frozen_diagnoser_by_task:
        return d["diagnoser_uuid"] in frozen_diagnoser_by_task[d["task_uuid"]]
    # Only unstamped legacy records may use today's category. Modern missing
    # metadata cannot be reconstructed once its independent Task row expires.
    if "schema_version" in snapshot or "score_policy_version" in snapshot:
        return False
    return d["diagnoser_uuid"] in legacy_diagnoser_uuids


def _local_page(
    entries: Iterator[tuple[Any, _PageValue]],
    page: RecordPage,
) -> tuple[list[_PageValue], int]:
    # Winners arrive in UUID order. Stable heap selection preserves that order
    # for ties and retains only the requested prefix of keys or compact items.
    descending = page.sort_order == "desc"
    total = 0

    def counted() -> Iterator[tuple[Any, _PageValue]]:
        nonlocal total
        for entry in entries:
            total += 1
            yield entry

    def rank(entry: tuple[Any, _PageValue]) -> tuple:
        value = entry[0]
        if page.time_sort:
            instant = normalize_record_datetime(value)
            return (instant is not None if descending else instant is None, _datetime_rank(instant))
        return (value,)

    select = nlargest if descending else nsmallest
    prefix = select(page.offset + page.limit, counted(), key=rank)
    return [item for _, item in prefix[page.offset :]], total


class DiagnosisRecordStore:
    def __init__(
        self,
        reader: SignozClient,
        writer: AntcollectorClient,
        *,
        table: str,
        dialect: ColumnDialect | None = None,
        trace_deletion: NativeTraceDeletion | None = None,
    ) -> None:
        self.reader = reader
        self.writer = writer
        self.table = table
        self.dialect = dialect or FlatColumnDialect()
        self.trace_deletion = trace_deletion

    def _c(self, name: str) -> str:
        return self.dialect.col(name)

    def _base_where(self, *, parameters: dict[str, str] | None = None) -> list[str]:
        name_col = self._c("name")
        return [
            *self.dialect.base_predicates(parameters=parameters),
            f"{name_col} = 'diagnosis_record'",
        ]

    def _time_where(
        self, start_time: str | None, end_time: str | None, default_days: int = 7
    ) -> list[str]:
        if not end_time:
            end_time = datetime.now().isoformat(sep=" ", timespec="microseconds")
        if not start_time:
            start_time = (datetime.now() - timedelta(days=default_days)).strftime(
                "%Y-%m-%d %H:%M:%S"
            )
        start_literal, end_literal = _normalize_query_bounds(start_time, end_time)
        return [
            self.dialect.time_ge("period", start_literal),
            self.dialect.time_lt("period", end_literal),
        ]

    def _target_time_where(
        self,
        start_time: str | None,
        end_time: str | None,
        default_days: int = 7,
    ) -> list[str]:
        if not end_time:
            end_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if not start_time:
            start_time = (datetime.now() - timedelta(days=default_days)).strftime(
                "%Y-%m-%d %H:%M:%S"
            )
        start_literal, end_literal = _normalize_query_bounds(start_time, end_time)
        target_created_at = self._c("attributes.target_created_at")
        return [
            f"{target_created_at} >= '{start_literal}'",
            f"{target_created_at} < '{end_literal}'",
        ]

    def _record_time_where(
        self,
        start_time: str | None,
        end_time: str | None,
        default_days: int = 7,
        *,
        task_uuid: str | None = None,
    ) -> list[str]:
        # An exact Task identifies its retained batch, including old source Traces.
        if task_uuid and start_time is None and end_time is None:
            return []
        # Windowed reads also bound the physical scan. Use now as its upper bound
        # so delayed writes and later feedback versions remain visible.
        return self._time_where(start_time, None, default_days) + self._target_time_where(
            start_time, end_time, default_days
        )

    def query_records(
        self,
        job_uuid: str,
        verdict: str | list[str] | None = None,
        start_time: str | None = None,
        end_time: str | None = None,
        task_uuid: str | None = None,
    ) -> list[DiagnosisRecord]:
        job_col = self._c("attributes.job_uuid")
        verdict_col = self._c("attributes.verdict")
        task_col = self._c("attributes.task_uuid")
        where = [*self._base_where(), f"{job_col} = '{_esc(job_uuid)}'"]
        if isinstance(verdict, list):
            values = ",".join(f"'{_esc(value)}'" for value in verdict)
            where.append(f"{verdict_col} IN ({values})")
        elif verdict:
            where.append(f"{verdict_col} = '{_esc(verdict)}'")
        if task_uuid:
            where.append(f"{task_col} = '{_esc(task_uuid)}'")
        where += self._record_time_where(start_time, end_time, task_uuid=task_uuid)
        sql = self._select_all(where) + self._order_by_period_desc()
        rows = self.reader.query(sql)
        return _dedup_latest([_record_from_row(r) for r in rows])

    def _select_all(self, where: list[str]) -> str:
        return f"SELECT * FROM {self.table} WHERE " + " AND ".join(where)

    def _order_by_period_desc(self) -> str:
        return f" ORDER BY {self._c('period')} DESC"

    def trace_history_records(self, check_identities, *, trace_id: str, space_uuid: str) -> dict:
        """Latest visible Record per authorized (Job, Task, attempt, Diagnoser) identity."""
        task_uuids = sorted({identity[1] for identity in check_identities})
        if not task_uuids:
            return {}
        parameters = {f"task_{i}": value for i, value in enumerate(task_uuids)}
        tasks = ", ".join(":" + key for key in parameters)
        parameters.update(trace_id=trace_id, space_uuid=space_uuid)
        where = self._detail_where(parameters)
        uuid = self._c("attributes.uuid")
        space = self._c("space_id")
        candidates = (
            f"SELECT {uuid} FROM {self.table} WHERE {where} "
            f"AND {self._c('attributes.task_uuid')} IN ({tasks}) "
            f"AND {self._c('attributes.target_type')} = 'trace' "
            f"AND {self._c('attributes.target_id')} = :trace_id "
            f"AND ({space} = :space_uuid OR {space} IS NULL OR {space} = '')"
        )
        # A UUID link opens the global latest detail version, even when that
        # version no longer matches the original task, trace, or recorded Space.
        attempt = self.dialect.int_col("attributes.attempt")
        period = self._c("period")
        span_space = self.dialect.nullable_text_col("attributes.space_id")
        versions = (
            # Preserve the detail envelope, including absent legacy attributes.
            f"SELECT *, {span_space} AS span_space, "
            f"RANK() OVER (PARTITION BY {uuid} ORDER BY {self._detail_order()}) AS version_rank, "
            f"COUNT(*) OVER (PARTITION BY {uuid}, {attempt}, {period}) AS version_count "
            f"FROM {self.table} WHERE {where} AND {uuid} IN ({candidates})"
        )
        rows = self.reader.query(
            f"SELECT * FROM ({versions}) versions WHERE version_rank = 1 AND version_count = 1 "
            "AND (space_id = :space_uuid OR space_id IS NULL OR space_id = '') "
            "AND (span_space = :space_uuid OR span_space IS NULL OR span_space = '')",
            parameters=parameters,
        )
        matches: dict[tuple[str, str, int, str], tuple[tuple[float, str], DiagnosisRecord]] = {}
        for row in rows:
            match = _history_record(row, check_identities, trace_id, space_uuid)
            if match is None:
                continue
            identity, record = match
            rank = (_datetime_rank(row["period"]), record.uuid)
            if identity not in matches or matches[identity][0] < rank:
                matches[identity] = (rank, record)
        return {identity: record for identity, (_, record) in matches.items()}

    def query_trace_records(
        self,
        *,
        job_uuid: str,
        task_uuid: str,
        trace_id: str,
    ) -> list[DiagnosisRecord]:
        job_col = self._c("attributes.job_uuid")
        task_col = self._c("attributes.task_uuid")
        target_col = self._c("attributes.target_id")
        where = [
            *self._base_where(),
            f"{job_col} = '{_esc(job_uuid)}'",
            f"{task_col} = '{_esc(task_uuid)}'",
            f"{target_col} = '{_esc(trace_id)}'",
        ]
        sql = self._select_all(where) + self._order_by_period_desc()
        rows = self.reader.query(sql)
        return _dedup_latest([_record_from_row(row) for row in rows])

    def _filtered_record_page(
        self,
        sql: str,
        bindings: dict[str, Any],
        conditions: list[str],
        selected: str,
        filters: _RecordFilters,
        page: RecordPage,
    ) -> tuple[list[DiagnosisRecordListItem], int]:
        # Count and collect keys from one ordered snapshot. Appended reviews get
        # their own span IDs and cannot replace the selected bodies on hydration.
        rows = self.reader.iter_query(
            sql, parameters=bindings, batch_size=_RECORD_FILTER_BATCH_SIZE
        )
        if time.daylight:
            # RANK retains exact write ties in ascending physical key order.
            groups = groupby(rows, key=lambda row: row["attributes.uuid"])
            winners = (max(group, key=_review_rank) for _, group in groups)
            review = bindings.get("review_status")
            entries = (
                (row[f"attributes.{page.sort_by}"], _span_key(row))
                for row in winners
                if (review is None or row["attributes.review_status"] == review)
                and filters.matches(row)
            )
            keys, total = _local_page(entries, page)
        else:
            keys = []
            total = 0
            for row in rows:
                if not filters.matches(row):
                    continue
                if page.offset <= total < page.offset + page.limit:
                    keys.append(_span_key(row))
                total += 1
        if not keys:
            return [], total

        placeholders = []
        for index, (space, trace, span) in enumerate(keys):
            placeholders.append(f"(:space{index}, :trace{index}, :span{index})")
            bindings[f"space{index}"] = space
            bindings[f"trace{index}"] = trace
            bindings[f"span{index}"] = span
        by_key = self.reader.query(
            f"SELECT space_id, trace_id, span_id, {selected} FROM {self.table} "
            f"WHERE {' AND '.join(conditions)} "
            f"AND (space_id, trace_id, span_id) IN ({', '.join(placeholders)})",
            parameters=bindings,
            log_sql=False,
        )
        records = {_span_key(row): row for row in by_key}
        if records.keys() != set(keys):
            raise SignozQueryError("Diagnosis record page changed during the read")
        return [_list_item_from_row(records[key]) for key in keys], total

    def query_record_list(
        self,
        job_uuid: str | list[str],
        verdict: str | list[str] | None = None,
        start_time: str | None = None,
        end_time: str | None = None,
        task_uuid: str | None = None,
        owner_id: str | None = None,
        review_status: str | None = None,
        diagnoser_uuid: str | list[str] | None = None,
        exp_ver_id: list[str] | None = None,
        model: str | list[str] | None = None,
        keyword: str | None = None,
        limit: int = 50,
        offset: int = 0,
        sort_by: str = "diagnosed_at",
        sort_order: str = "desc",
        frozen_diagnoser_by_task: dict[str, list[str]] | None = None,
        category: str | None = None,
        legacy_diagnoser_uuids: list[str] | None = None,
    ) -> tuple[list[DiagnosisRecordListItem], int]:
        job_uuids = [job_uuid] if isinstance(job_uuid, str) else list(dict.fromkeys(job_uuid))
        if not job_uuids:
            return [], 0
        page = RecordPage(sort_by, sort_order, offset, limit)
        native = isinstance(self.dialect, SignozObDialect)
        parameters: dict[str, Any] = {}
        job_col = self._c("attributes.job_uuid")
        verdict_col = self._c("attributes.verdict")
        diagnoser_col = self._c("attributes.diagnoser_uuid")
        task_col = self._c("attributes.task_uuid")
        exp_ver_col = self._c("attributes.exp_ver_id")
        where = self._base_where(parameters=parameters)
        if len(job_uuids) == 1:
            where.append(f"{job_col} = '{_esc(job_uuids[0])}'")
        else:
            values = ",".join(f"'{_esc(value)}'" for value in job_uuids)
            where.append(f"{job_col} IN ({values})")
        verdicts: set[str] | None = None
        if isinstance(verdict, list):
            verdicts = {_esc(value) for value in verdict}
            if not verdicts:
                return [], 0
        elif verdict:
            verdicts = {_esc(verdict)}
        if verdicts is not None:
            values = ",".join(f"'{value}'" for value in sorted(verdicts))
            where.append(f"{verdict_col} IN ({values})")
        if owner_id:
            owner_id = _esc(owner_id)
            owner_col = self.dialect.nullable_text_col("attributes.owner_id")
            if native:
                owner_col = f"CAST({owner_col} AS BINARY)"
            where.append(f"{owner_col} = '{owner_id}'")
        if isinstance(diagnoser_uuid, list):
            diagnoser_uuids = list(dict.fromkeys(diagnoser_uuid))
            if not diagnoser_uuids:
                return [], 0
            if len(diagnoser_uuids) == 1:
                where.append(f"{diagnoser_col} = '{_esc(diagnoser_uuids[0])}'")
            else:
                values = ",".join(f"'{_esc(value)}'" for value in diagnoser_uuids)
                where.append(f"{diagnoser_col} IN ({values})")
        elif diagnoser_uuid:
            where.append(f"{diagnoser_col} = '{_esc(diagnoser_uuid)}'")
        if task_uuid:
            where.append(f"{task_col} = '{_esc(task_uuid)}'")
        exp_ver_ids = _normalize_exp_ver_ids(exp_ver_id)
        if exp_ver_ids:
            clauses = [f"{exp_ver_col} LIKE '%|{value}|%'" for value in exp_ver_ids]
            where.append("(" + " OR ".join(clauses) + ")")
        model_values = [model] if isinstance(model, str) else model or []
        models = {value.strip() for value in model_values if value.strip()}
        if "missing_model" in models:
            models.remove("missing_model")
            models.add("")
        where += self._record_time_where(start_time, end_time, task_uuid=task_uuid)

        filters = _RecordFilters(
            (keyword or "").casefold(),
            category,
            frozen_diagnoser_by_task,
            legacy_diagnoser_uuids or [],
        )

        def matches_flat_row(row: dict[str, Any]) -> bool:
            # The local flat adapter only implements simple predicates.
            if owner_id and row.get("attributes.owner_id") != owner_id:
                return False
            if review_status is not None and row["attributes.review_status"] != review_status:
                return False
            if models and (row.get("attributes.model") or "") not in models:
                return False
            if exp_ver_ids and not any(
                f"|{value}|" in (row.get("attributes.exp_ver_id") or "") for value in exp_ver_ids
            ):
                return False
            return filters.matches(row)

        def read_page(columns: list[str]) -> tuple[list[DiagnosisRecordListItem], int]:
            conditions = where.copy()
            bindings = parameters.copy()
            if models and "attributes.model" in columns:
                model_col = self.dialect.nullable_text_col("attributes.model")
                if native:
                    # JSON_VALUE inherits the connection collation. Model IDs are exact.
                    model_col = f"CAST({model_col} AS BINARY)"
                model_params = {f"model_{i}": value for i, value in enumerate(sorted(models))}
                placeholders = ", ".join(f":{key}" for key in model_params)
                predicate = f"{model_col} IN ({placeholders})"
                if "" in models:
                    predicate = f"({predicate} OR {model_col} IS NULL)"
                conditions.append(predicate)
                bindings.update(model_params)
            selected = ", ".join(_list_column(self.dialect, column) for column in columns)
            if isinstance(self.dialect, SignozObDialect):
                projection = ", ".join(
                    self.dialect.select_col(key) for key in filters.columns(page)
                )
                sql = record_page_sql(
                    self.dialect,
                    self.table,
                    conditions,
                    projection or selected,
                    page,
                    filter_review=review_status is not None,
                    paginate=not projection,
                )
                if review_status is not None:
                    bindings["review_status"] = review_status
                if projection:
                    return self._filtered_record_page(
                        sql, bindings, conditions, selected, filters, page
                    )
                bindings.update(page_start=offset, page_end=offset + limit, page_size=limit)
                rows = self.reader.query(sql, parameters=bindings, log_sql=False)
                total = int(rows[0]["record_count"]) if rows else 0
                if offset >= total:
                    return [], total
                return [_list_item_from_row(row) for row in rows], total

            sql = f"SELECT {selected} FROM {self.table} WHERE " + " AND ".join(conditions)
            winners = _flat_winners(self.reader, sql, bindings)
            items = (_list_item_from_row(row) for row in winners if matches_flat_row(row))
            entries = ((getattr(item, sort_by), item) for item in items)
            return _local_page(entries, page)

        columns = [*_LIST_COLUMNS, "attributes.record.body"]
        while True:
            try:
                return read_page(columns)
            except SignozQueryError as error:
                missing = _missing_optional_column(error)
                if missing is None or missing not in columns:
                    raise
                if owner_id and missing == "attributes.owner_id":
                    return [], 0
                if exp_ver_ids and missing == "attributes.exp_ver_id":
                    return [], 0
                if models and "" not in models and missing == "attributes.model":
                    return [], 0
                columns.remove(missing)

    def query_records_multi(
        self,
        job_uuids: list[str],
        verdict: str | list[str] | None = None,
        start_time: str | None = None,
        end_time: str | None = None,
        task_uuid: str | None = None,
    ) -> list[DiagnosisRecord]:
        if not job_uuids:
            return []
        esc_jobs = ",".join(f"'{_esc(j)}'" for j in job_uuids)
        job_col = self._c("attributes.job_uuid")
        verdict_col = self._c("attributes.verdict")
        task_col = self._c("attributes.task_uuid")
        where = [*self._base_where(), f"{job_col} IN ({esc_jobs})"]
        if isinstance(verdict, list):
            values = ",".join(f"'{_esc(value)}'" for value in verdict)
            where.append(f"{verdict_col} IN ({values})")
        elif verdict:
            where.append(f"{verdict_col} = '{_esc(verdict)}'")
        if task_uuid:
            where.append(f"{task_col} = '{_esc(task_uuid)}'")
        where += self._record_time_where(start_time, end_time, task_uuid=task_uuid)
        sql = self._select_all(where) + self._order_by_period_desc()
        rows = self.reader.query(sql)
        return _dedup_latest([_record_from_row(r) for r in rows])

    def _record_detail_window(self) -> list[str]:
        now = datetime.now()
        start = (now - timedelta(days=90)).strftime("%Y-%m-%d %H:%M:%S")
        return [
            self.dialect.time_ge("period", start),
            self.dialect.time_lt("period", now.isoformat(timespec="microseconds")),
        ]

    def _detail_where(self, parameters):
        return " AND ".join(
            [*self._base_where(parameters=parameters), *self._record_detail_window()]
        )

    def _detail_order(self):
        return f"{self.dialect.int_col('attributes.attempt')} DESC, {self._c('period')} DESC"

    def get_record(self, uuid: str) -> DiagnosisRecord | None:
        parameters = {"record_uuid": _esc(uuid)}
        where = [self._detail_where(parameters), f"{self._c('attributes.uuid')} = :record_uuid"]
        if isinstance(self.dialect, SignozObDialect):
            sql = record_detail_sql(self.dialect, self.table, where)
            if time.daylight:
                ties = self.reader.iter_query(
                    sql, parameters=parameters, batch_size=_RECORD_FILTER_BATCH_SIZE
                )
                row = max(ties, key=_review_rank, default=None)
            else:
                rows = self.reader.query(sql, parameters=parameters)
                row = rows[0] if rows else None
        else:
            row = next(_flat_winners(self.reader, self._select_all(where), parameters), None)
        return _record_from_row(row) if row is not None else None

    def get_record_version(
        self,
        uuid: str,
        *,
        attempt: int,
        reviewed_at: datetime | None,
    ) -> DiagnosisRecord | None:
        normalized_reviewed_at = normalize_record_datetime(reviewed_at)
        if normalized_reviewed_at is None:
            return None
        reviewed_at_literal = normalized_reviewed_at.isoformat(timespec="microseconds")
        start = (normalized_reviewed_at - timedelta(minutes=1)).strftime("%Y-%m-%d %H:%M:%S")
        end = (datetime.now() + timedelta(minutes=1)).strftime("%Y-%m-%d %H:%M:%S")
        uuid_col = self._c("attributes.uuid")
        attempt_col = self.dialect.int_col("attributes.attempt")
        reviewed_col = self._c("attributes.reviewed_at")
        where = [
            *self._base_where(),
            f"{uuid_col} = '{_esc(uuid)}'",
            f"{attempt_col} = {int(attempt)}",
            f"{reviewed_col} = '{_esc(reviewed_at_literal, _SAFE_VERSION_TS)}'",
            self.dialect.time_ge("period", _esc(start, _SAFE_TS)),
            self.dialect.time_lt("period", _esc(end, _SAFE_TS)),
        ]
        sql = self._select_all(where) + self._order_by_period_desc() + " LIMIT 1"
        rows = self.reader.query(sql)
        return _record_from_row(rows[0]) if rows else None

    def write_record(self, record: DiagnosisRecord, *, attempt: int = 0) -> str:
        if self.trace_deletion:
            self.trace_deletion.gate.check_publication()
        d = _dict_from_record(record)
        d["attempt"] = attempt
        self.writer.write_span(
            self.table,
            "diagnosis_record",
            _promoted_attributes(d),
            d,
        )
        return record.uuid

    def write_record_and_wait_visible(
        self,
        record: DiagnosisRecord,
        *,
        attempt: int = 0,
        visibility_timeout_seconds: float = _RECORD_VISIBILITY_TIMEOUT_SECONDS,
        poll_interval_seconds: float = _RECORD_VISIBILITY_POLL_INTERVAL_SECONDS,
    ) -> DiagnosisRecord | None:
        """Write one feedback version and wait until SigNoz returns it."""
        deletion = self.trace_deletion
        admission = (
            deletion.writers(record.space_uuid, [record.source] if record.source else [])
            if deletion is not None and record.space_uuid
            else nullcontext()
        )
        with admission:
            if deletion is not None and self.get_record(record.uuid) is None:
                raise NotFound("diagnosis record source deleted")
            return self._write_feedback_version(
                record,
                attempt=attempt,
                visibility_timeout_seconds=visibility_timeout_seconds,
                poll_interval_seconds=poll_interval_seconds,
            )

    def _write_feedback_version(
        self,
        record: DiagnosisRecord,
        *,
        attempt: int,
        visibility_timeout_seconds: float,
        poll_interval_seconds: float,
    ) -> DiagnosisRecord | None:
        self.write_record(record, attempt=attempt)
        try:
            flushed = self.writer.force_flush(
                timeout_millis=_RECORD_VISIBILITY_FLUSH_TIMEOUT_MILLIS
            )
        except Exception as exc:
            raise ExternalUnavailable("failed to flush diagnosis record") from exc
        if not flushed:
            raise ExternalUnavailable("failed to flush diagnosis record")

        deadline = time.monotonic() + max(0.0, visibility_timeout_seconds)
        while True:
            visible = self.get_record_version(
                record.uuid,
                attempt=attempt,
                reviewed_at=record.reviewed_at,
            )
            if visible is not None:
                return visible
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            time.sleep(min(max(0.0, poll_interval_seconds), remaining))
