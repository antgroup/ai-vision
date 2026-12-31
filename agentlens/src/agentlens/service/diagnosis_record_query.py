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

    @property
    def local_time_sort(self) -> bool:
        # On DST hosts a single UTC offset cannot interpret historic local
        # timestamps. Stream keys in UUID order and use the domain parser.
        return bool(time.daylight) and self.time_sort


def _time_key() -> str:
    # The writer uses local ISO timestamps. Older attributes can contain an explicit
    # offset or Unix seconds, milliseconds, microseconds or nanoseconds. Do not use
    # the database session timezone to interpret the service's local wall clock.
    local_offset = -time.timezone
    return f"""CASE
        WHEN sort_value IS NULL OR sort_value = '' THEN NULL
        WHEN SUBSTR(sort_value, 5, 1) <> '-' AND sort_value REGEXP '^[0-9]+$' THEN
            CAST(sort_value AS DECIMAL(24, 0)) * CASE
                WHEN CHAR_LENGTH(sort_value) >= 18 THEN 0.001
                WHEN CHAR_LENGTH(sort_value) >= 15 THEN 1
                WHEN CHAR_LENGTH(sort_value) >= 12 THEN 1000
                ELSE 1000000 END
        ELSE TIMESTAMPDIFF(MICROSECOND, '1970-01-01', CAST(sort_value AS DATETIME(6)))
            - 1000000 * CASE
                WHEN RIGHT(sort_value, 1) = 'Z' THEN 0
                WHEN SUBSTR(sort_value, -6, 1) = '+' THEN TIME_TO_SEC(RIGHT(sort_value, 5))
                WHEN SUBSTR(sort_value, -6, 1) = '-' THEN -TIME_TO_SEC(RIGHT(sort_value, 5))
                ELSE {local_offset} END
        END"""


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
    uuid = dialect.col("attributes.uuid")
    attempt = dialect.int_col("attributes.attempt")
    period = dialect.col("period")
    review = dialect.col("attributes.review_status")
    reviewed = dialect.nullable_text_col("attributes.reviewed_at")
    sort_column = f"attributes.{page.sort_by}"
    sort_order = page.sort_order
    if page.local_time_sort:
        sort_value, sort_key, sort_order = uuid, "record_uuid", "asc"
    elif page.time_sort:
        sort_value, sort_key = dialect.nullable_text_col(sort_column), _time_key()
    else:
        sort_value, sort_key = dialect.col(sort_column), "CAST(sort_value AS BINARY)"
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
    # Without an explicit projection boundary, OceanBase can carry the entire
    # attributes JSON (including the Trace snapshot) through the partition sort.
    return f"""
        WITH candidates AS (
            SELECT /*+ NO_MERGE NO_PULLUP_EXPR */
                   org_id, space_id, trace_id, span_id,
                   {uuid} AS record_uuid, {sort_value} AS sort_value,
                   {review} AS review_state, {reviewed} AS review_time,
                   COALESCE({attempt}, 0) AS attempt_number, {period} AS write_time
            FROM {table}
            WHERE {" AND ".join(where)}
        ), versions AS (
            SELECT org_id, space_id, trace_id, span_id, record_uuid, sort_value, review_state,
                   ROW_NUMBER() OVER (
                       PARTITION BY record_uuid
                       ORDER BY attempt_number DESC, write_time DESC,
                                (review_state <> 'pending') DESC, review_time DESC,
                                space_id, trace_id, span_id
                   ) AS version_number
            FROM candidates
        ), winners AS (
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
        FROM page_keys AS p JOIN {table} AS s
          ON s.org_id = p.org_id AND s.space_id = p.space_id
         AND s.trace_id = p.trace_id AND s.span_id = p.span_id
        ORDER BY page_position
    """
