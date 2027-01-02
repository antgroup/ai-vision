"""Page promoted diagnosis attributes before fetching the winning span bodies."""

from agentlens.infra.signoz.dialect import SignozObDialect

# Only normalize local, fixed-width wall times in SQL. Offset, epoch and other
# legacy values must use the domain's datetime parser for the entire result set.
_LOCAL_TIME = "^[0-9]{4}-[0-9]{2}-[0-9]{2}[ T][0-9]{2}:[0-9]{2}:[0-9]{2}([.][0-9]{1,6})?$"


def _winner_keys(
    dialect: SignozObDialect,
    table: str,
    candidates: str,
    filter_review: bool,
    sort: str,
) -> str:
    uuid = dialect.col("attributes.uuid")
    attempt = dialect.int_col("attributes.attempt")
    period = dialect.col("period")
    review = dialect.col("attributes.review_status")
    review_where = " AND review_state = :review_state" if filter_review else ""
    return f"""
        SELECT * FROM (
            SELECT org_id AS org_key, space_id AS space_key,
                   trace_id AS trace_key, span_id AS span_key,
                   HEX({uuid}) AS logical_id, {sort} AS sort_value,
                   {review} AS review_state,
                   ROW_NUMBER() OVER (
                       PARTITION BY HEX({uuid})
                       ORDER BY COALESCE({attempt}, 0) DESC, {period} DESC,
                                space_id, trace_id, span_id
                   ) AS revision_no
            FROM {table} WHERE {candidates}
        ) versions WHERE revision_no = 1{review_where}
    """


_JOIN_KEYS = """
    ON org_id = page.org_key AND space_id = page.space_key
   AND trace_id = page.trace_key AND span_id = page.span_key
"""


def record_stream_sql(
    dialect: SignozObDialect, table: str, selected: str, candidates: str, filter_review: bool
) -> str:
    """Stream each winning row once for predicates requiring the domain layer."""
    keys = _winner_keys(dialect, table, candidates, filter_review, "NULL")
    return f"SELECT {selected} FROM {table} INNER JOIN ({keys}) page {_JOIN_KEYS}"


def record_page_sql(
    dialect: SignozObDialect,
    *,
    table: str,
    selected: str,
    candidates: str,
    filter_review: bool,
    sort_by: str,
    sort_order: str,
    datetime_sort: bool,
    limit: int,
    offset: int,
) -> str:
    """Use one statement snapshot for the count, page positions and record bodies.

    The store validates the sort field and direction. Restrict the window
    functions to the physical primary key and the fields needed for ranking.
    Avoid sorting copies of potentially large record bodies.
    """
    sort = dialect.col(f"attributes.{sort_by}")
    order = "DESC" if sort_order == "desc" else "ASC"
    # HEX compares the UTF-8 bytes, independent of the database's collation.
    sort_key = "HEX(sort_value)"
    legacy = "0"
    if datetime_sort:
        sort = f"NULLIF({dialect.nullable_text_col(f'attributes.{sort_by}')}, '')"
        sort_key = "RPAD(REPLACE(REPLACE(sort_value, 'T', ' '), '.', ''), 25, '0')"
        legacy = (
            f"MAX(CASE WHEN sort_value IS NULL OR sort_value REGEXP '{_LOCAL_TIME}'"
            " THEN 0 ELSE 1 END) OVER ()"
        )

    keys = _winner_keys(dialect, table, candidates, filter_review, sort)
    # Return one anchor for a nonempty result when the requested offset is
    # past its end. This preserves the total without a second count query.
    return f"""
        SELECT {selected}, page.record_count, page.position_no, page.legacy_time
        FROM {table}
        INNER JOIN (
            SELECT * FROM (
                SELECT org_key, space_key, trace_key, span_key,
                       COUNT(*) OVER () AS record_count, {legacy} AS legacy_time,
                       ROW_NUMBER() OVER (
                           ORDER BY sort_value IS NULL, {sort_key} {order}, logical_id
                       ) AS position_no
                FROM ({keys}) winners
            ) numbered
            WHERE position_no BETWEEN {offset + 1} AND {offset + limit}
               OR (record_count <= {offset} AND position_no = 1)
        ) page {_JOIN_KEYS}
        ORDER BY page.position_no LIMIT {limit}
    """
