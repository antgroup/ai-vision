"""Rank lightweight SigNoz span keys before projecting diagnosis record bodies."""

import time
from dataclasses import dataclass

from agentlens.infra.signoz.dialect import SignozObDialect

_TIME_FIELDS = {"reviewed_at", "diagnosed_at", "target_created_at"}
_SORT_FIELDS = _TIME_FIELDS | {"uuid", "target_id", "verdict", "review_status"}


@dataclass(frozen=True)
class RecordPage:
    sort_by: str
    sort_order: str
    offset: int
    limit: int

    def __post_init__(self) -> None:
        if self.sort_by not in _SORT_FIELDS:
            raise ValueError(f"unsupported record list sort field: {self.sort_by!r}")
        if self.sort_order not in {"asc", "desc"}:
            raise ValueError(f"unsupported record list sort order: {self.sort_order!r}")

    @property
    def time_sort(self) -> bool:
        return self.sort_by in _TIME_FIELDS


def _time_key(value: str) -> str:
    # The writer uses local ISO timestamps. Older attributes can contain an explicit
    # offset or Unix seconds, milliseconds, microseconds or nanoseconds. Strip the
    # suffix before CAST so the database cannot also apply a session timezone.
    local_offset = -time.timezone
    wall_time = f"""CASE
        WHEN RIGHT({value}, 1) = 'Z' THEN LEFT({value}, CHAR_LENGTH({value}) - 1)
        WHEN SUBSTR({value}, -6, 1) IN ('+', '-') THEN LEFT({value}, CHAR_LENGTH({value}) - 6)
        ELSE {value} END"""
    return f"""CASE
        WHEN {value} IS NULL OR {value} = '' THEN NULL
        WHEN SUBSTR({value}, 5, 1) <> '-' AND {value} REGEXP '^[0-9]+$' THEN
            CAST({value} AS DECIMAL(24, 0)) * CASE
                WHEN CHAR_LENGTH({value}) >= 18 THEN 0.001
                WHEN CHAR_LENGTH({value}) >= 15 THEN 1
                WHEN CHAR_LENGTH({value}) >= 12 THEN 1000
                ELSE 1000000 END
        ELSE TIMESTAMPDIFF(MICROSECOND, '1970-01-01', CAST({wall_time} AS DATETIME(6)))
            - 1000000 * CASE
                WHEN RIGHT({value}, 1) = 'Z' THEN 0
                WHEN SUBSTR({value}, -6, 1) = '+' THEN TIME_TO_SEC(RIGHT({value}, 5))
                WHEN SUBSTR({value}, -6, 1) = '-' THEN -TIME_TO_SEC(RIGHT({value}, 5))
                ELSE {local_offset} END
        END"""


def _record_versions(dialect: SignozObDialect, table: str, where: list[str], fields: str) -> str:
    # A fixed UTC offset cannot interpret historical local reviews on DST hosts.
    # Keep only top attempt/write ties there, in physical key order for Python.
    rank = "RANK()" if time.daylight else "ROW_NUMBER()"
    order = "attempt_number DESC, write_time DESC"
    if not time.daylight:
        order += f""", (review_state <> 'pending') DESC, {_time_key("review_time")} DESC,
                     (review_state IN ('confirmed', 'falsePositive')) DESC, review_state DESC,
                     space_id, trace_id, span_id"""
    # The projection boundary keeps the Trace JSON out of the list's partition sort.
    return f"""
        WITH candidates AS (
            SELECT /*+ NO_MERGE NO_PULLUP_EXPR */ {fields},
                   {dialect.col("attributes.uuid")} AS record_uuid,
                   {dialect.col("attributes.review_status")} AS review_state,
                   {dialect.nullable_text_col("attributes.reviewed_at")} AS review_time,
                   COALESCE({dialect.int_col("attributes.attempt")}, 0) AS attempt_number,
                   {dialect.col("period")} AS write_time
            FROM {table}
            WHERE {" AND ".join(where)}
        ), versions AS (
            SELECT candidates.*,
                   {rank} OVER (PARTITION BY record_uuid ORDER BY {order}) AS version_number
            FROM candidates
        )"""


def record_detail_sql(dialect: SignozObDialect, table: str, where: list[str]) -> str:
    versions = _record_versions(dialect, table, where, "*")
    suffix = "ORDER BY space_id, trace_id, span_id" if time.daylight else "LIMIT 1"
    return f"{versions} SELECT * FROM versions WHERE version_number = 1 {suffix}"


def record_page_sql(
    dialect: SignozObDialect,
    table: str,
    where: list[str],
    selected: str,
    page: RecordPage,
    *,
    filter_review: bool,
    paginate: bool,
) -> str:
    """Order a single snapshot of winners, projecting only the required fields."""
    keys = "org_id, space_id, trace_id, span_id"
    join = f"""JOIN {table} AS s
          ON s.org_id = p.org_id AND s.space_id = p.space_id
         AND s.trace_id = p.trace_id AND s.span_id = p.span_id"""
    if time.daylight:
        versions = _record_versions(dialect, table, where, keys)
        return f"""{versions}
            SELECT p.space_id, p.trace_id, p.span_id, {selected}
            FROM versions AS p {join}
            WHERE p.version_number = 1
            ORDER BY p.record_uuid, p.space_id, p.trace_id, p.span_id"""
    sort_column = f"attributes.{page.sort_by}"
    sort_order = page.sort_order
    if page.time_sort:
        sort_value, sort_key = dialect.nullable_text_col(sort_column), _time_key("sort_value")
    else:
        sort_value, sort_key = dialect.col(sort_column), "CAST(sort_value AS BINARY)"
    versions = _record_versions(dialect, table, where, f"{keys}, {sort_value} AS sort_value")
    review_filter = "AND review_state = :review_status" if filter_review else ""
    # A deep empty page needs one count carrier. It cannot coincide with a nonempty
    # page, so the database always returns at most the requested limit.
    page_filter = ""
    result_fields = "p.space_id, p.trace_id, p.span_id"
    if paginate:
        result_fields = "p.record_count"
        page_filter = """
            WHERE (page_position > :page_start AND page_position <= :page_end)
               OR (page_position = 1 AND record_count <= :page_start)
            LIMIT :page_size"""
    return f"""{versions}, winners AS (
            SELECT org_id, space_id, trace_id, span_id, record_uuid, {sort_key} AS sort_key
            FROM versions
            WHERE version_number = 1 {review_filter}
        ), numbered AS (
            SELECT org_id, space_id, trace_id, span_id, COUNT(*) OVER () AS record_count,
                   ROW_NUMBER() OVER (
                       ORDER BY sort_key IS NULL, sort_key {sort_order}, record_uuid ASC
                   ) AS page_position
            FROM winners
        ), page_keys AS (
            SELECT * FROM numbered {page_filter}
        )
        SELECT {result_fields}, {selected}
        FROM page_keys AS p {join}
        ORDER BY page_position
    """
