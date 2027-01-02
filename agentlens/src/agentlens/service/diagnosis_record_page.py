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
    review = dialect.col("attributes.review_status") if filter_review else "NULL"
    # Keep every top peer when attempt and write time collide. In particular,
    # a review filter must not hide the peer that supersedes a matching row.
    window = f"PARTITION BY HEX({uuid}) ORDER BY COALESCE({attempt}, 0) DESC, {period} DESC"
    review_where = "WHERE peers > 1 OR review_state = :review_state" if filter_review else ""
    return f"""
        SELECT * FROM (
            SELECT versions.*, COUNT(*) OVER (PARTITION BY logical_id) AS peers
            FROM (
                SELECT org_id AS org_key, space_id AS space_key,
                       trace_id AS trace_key, span_id AS span_key,
                       HEX({uuid}) AS logical_id, {sort} AS sort_value,
                       {review} AS review_state,
                       RANK() OVER ({window}) AS revision_no
                FROM {table} WHERE {candidates}
            ) versions WHERE revision_no = 1
        ) latest {review_where}
    """


_JOIN_KEYS = """
    ON org_id = page.org_key AND space_id = page.space_key
   AND trace_id = page.trace_key AND span_id = page.span_key
"""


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
    limit: int | None,
    offset: int,
) -> str:
    """Use one statement snapshot for the count, page positions and record bodies.

    The store validates the sort field and direction. Restrict the window
    functions to the physical primary key and the fields needed for ranking.
    Ordinary application predicates stream rows in final order. If there
    are tied revisions, keep each UUID together for the store to resolve.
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
    window = cap = ""
    # Group colliding peers even if they have different user-facing sort keys.
    # An ordinary stream retains final page order, including the UUID tie break.
    group = "CASE WHEN peers > 1 THEN logical_id END, " if limit is None else ""
    # Return one anchor for a nonempty result when the requested offset is
    # past its end. This preserves the total without a second count query.
    if limit is not None:
        window = (
            f"WHERE position_no BETWEEN {offset + 1} AND {offset + limit}"
            f" OR (record_count <= {offset} AND position_no = 1)"
        )
        cap = f" LIMIT {limit}"
    return f"""
        SELECT {selected}, page.record_count, page.position_no, page.legacy_time,
               page.max_peers, page.space_key AS space_id,
               page.trace_key AS trace_id, page.span_key AS span_id
        FROM {table}
        INNER JOIN (
            SELECT * FROM (
                SELECT org_key, space_key, trace_key, span_key,
                       MAX(peers) OVER () AS max_peers, {legacy} AS legacy_time,
                       COUNT(*) OVER () AS record_count,
                       ROW_NUMBER() OVER (
                           ORDER BY {group}sort_value IS NULL, {sort_key} {order}, logical_id
                       ) AS position_no
                FROM ({keys}) winners
            ) numbered
            {window}
        ) page {_JOIN_KEYS}
        ORDER BY page.position_no{cap}
    """
