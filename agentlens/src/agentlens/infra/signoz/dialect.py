"""Column dialects that render SigNoz-style logical columns into physical SQL.

AgentLens 的 store 层（TraceStore / DiagnosisRecordStore / TaskStatsStore）以及
Projector 都按 SigNoz 时代的"扁平行"形状工作：

* ``name`` / ``period`` / ``trace_id`` / ``start_time_unix_nano`` ... 为顶层列；
* span 属性以 ``attributes.<key>`` 列出现，资源属性以 ``resource.attributes.<key>`` 出现。

SigNoz 改造后的 OceanBase ``signoz_traces`` 表则把属性收敛进 JSON 列。为了让 store
与 Projector 不感知存储差异，所有 SQL 中的列引用统一经 :class:`ColumnDialect`
渲染，读出的行再由 client 层（见 ``ob_client.py``）展平回逻辑列形状。

* :class:`FlatColumnDialect` —— 逻辑列即物理列（内存测试 client 使用）。
* :class:`SignozObDialect` —— OceanBase ``signoz_traces`` 物理表。
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Protocol

from sqlalchemy import ColumnElement, column, func
from sqlalchemy.sql import quoted_name

_BACKTICK_IDENT = re.compile(r"`((?:[^`]|``)+)`")

ATTRIBUTES_PREFIX = "attributes."
RESOURCE_ATTRIBUTES_PREFIX = "resource.attributes."

# 逻辑列 -> signoz_traces 物理列
LOGICAL_TO_PHYSICAL: dict[str, str] = {
    "name": "span_name",
    "period": "timestamp",
    "kind": "span_kind",
}
PHYSICAL_TO_LOGICAL: dict[str, str] = {v: k for k, v in LOGICAL_TO_PHYSICAL.items()}

_PERIOD_FORMATS = (
    "%Y-%m-%dT%H:%M:%S.%f%z",
    "%Y-%m-%dT%H:%M:%S%z",
    "%Y-%m-%d %H:%M:%S.%f%z",
    "%Y-%m-%dT%H:%M:%S.%f",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%d %H:%M:%S.%f",
    "%Y-%m-%d %H:%M:%S",
)


def quote_identifier(value: str) -> str:
    if not value:
        raise ValueError("SQL identifier must not be empty")
    return f"`{value.replace('`', '``')}`"


def quote_literal(value: str) -> str:
    return "'" + value.replace("\\", "\\\\").replace("'", "''") + "'"


def _parse_period_raw(value: str) -> datetime:
    text = value.strip()
    for fmt in _PERIOD_FORMATS:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    raise ValueError(f"cannot parse period: {value!r}")


def parse_period(value: str) -> datetime:
    """Parse a SigNoz-style period literal into a naive local datetime."""
    parsed = _parse_period_raw(value)
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone().replace(tzinfo=None)
    return parsed


def period_to_unix_nano(value: str) -> int:
    """Convert a period literal (aware ISO or local naive) into epoch nanoseconds."""
    parsed = _parse_period_raw(value)
    return int(parsed.timestamp()) * 1_000_000_000 + parsed.microsecond * 1_000


def source_period_nanos(value: str | int) -> int:
    """Normalize an OceanBase nanosecond timestamp or flat-store period to one instant."""
    if isinstance(value, int) or str(value).isdigit():
        return int(value)
    return period_to_unix_nano(str(value))


def unix_nano_to_period(value: int | float) -> str:
    """Render epoch nanoseconds as the period text shape the stores expect."""
    nanos = int(value)
    seconds, remainder = divmod(nanos, 1_000_000_000)
    parsed = datetime.fromtimestamp(seconds).replace(microsecond=remainder // 1_000)
    return parsed.isoformat(sep=" ", timespec="microseconds")


def _epoch_sort_key(expression: str, integer_type: str) -> str:
    # Match datetime.fromtimestamp(float(...)): round the fractional second, preserving
    # microseconds even when the input nanoseconds exceed a signed BIGINT.
    number = f"({expression} * 1e0)"
    seconds = (
        f"({number} / CASE WHEN {number} >= 1e17 THEN 1e9 WHEN {number} >= 1e14 THEN 1e6 "
        f"WHEN {number} >= 1e11 THEN 1e3 ELSE 1e0 END)"
    )
    whole = f"CAST({seconds} AS {integer_type})"
    return (
        f"CASE WHEN {number} < 253402300800e9 THEN {whole} * 1000000 "
        f"+ CAST(ROUND(({seconds} - {whole}) * 1000000) AS {integer_type}) END"
    )


class ColumnDialect(Protocol):
    def column(self, name: str) -> ColumnElement[Any]:
        """Build a SQLAlchemy expression for a logical column."""

    def tenant_conditions(self) -> tuple[ColumnElement[bool], ...]:
        """Build the tenant predicates for a SQLAlchemy query."""

    def col(self, name: str, *, parameters: dict[str, Any] | None = None) -> str:
        """Render one logical column as a SQL expression usable in WHERE / ORDER BY."""

    def select_col(self, name: str, *, parameters: dict[str, Any] | None = None) -> str:
        """Render one logical column for a SELECT list (aliased back to its logical name)."""

    def nullable_text_col(self, name: str) -> str:
        """Read a scalar text value, preserving SQL and JSON null as SQL NULL."""

    def int_col(self, name: str) -> str:
        """Render one logical column as an integer-typed expression (for ORDER BY / compare)."""

    def int_or_zero(self, name: str) -> str:
        """Read a nonnegative Task INT, treating missing or malformed values as zero."""

    def exact_text(self, expression: str) -> str:
        """Wrap a rendered text expression so =, IN, LIKE, ORDER BY and PARTITION BY are
        codepoint-exact."""

    def datetime_sort_key(self, expression: str, *, offset_param: str) -> str:
        """Render a text timestamp as UTC epoch microseconds, or NULL when it is not accepted.

        Accepted text is ``YYYY-MM-DD[ T]HH:MM:SS[.f{1,6}][Z|+HH:MM|-HH:MM]`` or all digits
        (epoch seconds, ms, µs or ns by magnitude). Naive values subtract the bound integer
        parameter ``offset_param``: the host's current UTC offset in microseconds.
        """

    def period_sort_key(self, expression: str) -> str:
        """Order physical writes using the storage representation of period."""

    def time_ge(self, name: str, period: str) -> str:
        """Render ``<time column> >= <period literal>``."""

    def time_lt(self, name: str, period: str) -> str:
        """Render ``<time column> < <period literal>``."""

    def period_value(self, period: str) -> str | int:
        """Convert a logical period to the column's parameter type."""

    def rewrite_where(self, where: str) -> str:
        """Rewrite a caller-provided WHERE fragment whose identifiers are backtick-quoted."""

    def base_predicates(self, *, parameters: dict[str, Any] | None = None) -> tuple[str, ...]:
        """Predicates that must be appended to every query (tenant isolation etc.)."""


class FlatColumnDialect:
    """Logical columns are physical columns (SigNoz-shaped flat tables)."""

    def column(self, name: str) -> ColumnElement[Any]:
        return column(quoted_name(name, True))

    def tenant_conditions(self) -> tuple[ColumnElement[bool], ...]:
        return ()

    def col(self, name: str, *, parameters: dict[str, Any] | None = None) -> str:
        return quote_identifier(name)

    def select_col(self, name: str, *, parameters: dict[str, Any] | None = None) -> str:
        return quote_identifier(name)

    def nullable_text_col(self, name: str) -> str:
        return self.col(name)

    def int_col(self, name: str) -> str:
        return quote_identifier(name)

    def int_or_zero(self, name: str) -> str:
        value = self.col(name)
        number = f"CAST({value} AS INTEGER)"
        return (
            f"CASE WHEN {value} NOT GLOB '*[^0-9]*' AND {number} <= 2147483647 "
            f"THEN {number} ELSE 0 END"
        )

    def exact_text(self, expression: str) -> str:
        # SQLite's default collation is BINARY.
        return expression

    def period_sort_key(self, expression: str) -> str:
        # The flat writer emits naive local ISO periods, with T or a space as separator.
        return f"REPLACE({expression}, 'T', ' ')"

    def datetime_sort_key(self, expression: str, *, offset_param: str) -> str:
        # SQLite (test-only) rendering with microsecond precision.
        e = f"CAST({expression} AS TEXT)"
        n = f"LENGTH({e})"
        tz_len = (
            f"(CASE WHEN {e} GLOB '*Z' THEN 1 "
            f"WHEN {n} >= 25 AND {e} GLOB '*[+-][0-9][0-9]:[0-9][0-9]' THEN 6 ELSE 0 END)"
        )
        fraction = f"SUBSTR({e}, 20, {n} - 19 - {tz_len})"
        iso = (
            f"{e} GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9][ T]"
            "[0-9][0-9]:[0-9][0-9]:[0-9][0-9]*' "
            f"AND SUBSTR({e}, 1, 4) <> '0000' "
            f"AND DATE(SUBSTR({e}, 1, 10), '+0 days') = SUBSTR({e}, 1, 10) "
            f"AND TIME(SUBSTR({e}, 12, 8), '+0 seconds') = SUBSTR({e}, 12, 8) "
            f"AND ({tz_len} <> 6 OR (SUBSTR({e}, -5, 2) < '24' AND SUBSTR({e}, -2) < '60')) "
            f"AND ({fraction} = '' OR ({fraction} GLOB '.[0-9]*' "
            f"AND SUBSTR({fraction}, 2) NOT GLOB '*[^0-9]*' AND LENGTH({fraction}) <= 7))"
        )
        wall = (
            f"CAST(STRFTIME('%s', SUBSTR({e}, 1, 10) || ' ' || SUBSTR({e}, 12, 8)) AS INTEGER)"
            f" * 1000000 + CAST(SUBSTR({fraction} || '000000', 2, 6) AS INTEGER)"
        )
        offset = (
            f"(CASE {tz_len} WHEN 1 THEN 0 "
            f"WHEN 6 THEN (CASE WHEN SUBSTR({e}, -6, 1) = '-' THEN -1 ELSE 1 END)"
            f" * (CAST(SUBSTR({e}, -5, 2) AS INTEGER) * 3600"
            f" + CAST(SUBSTR({e}, -2, 2) AS INTEGER) * 60) * 1000000 "
            f"ELSE :{offset_param} END)"
        )
        return (
            f"(CASE WHEN {n} BETWEEN 1 AND 21 AND {e} NOT GLOB '*[^0-9]*' "
            f"THEN {_epoch_sort_key(e, 'INTEGER')} "
            f"WHEN {iso} THEN {wall} - {offset} END)"
        )

    def time_ge(self, name: str, period: str) -> str:
        return f"{self.col(name)} >= {quote_literal(period)}"

    def time_lt(self, name: str, period: str) -> str:
        return f"{self.col(name)} < {quote_literal(period)}"

    def period_value(self, period: str) -> str:
        return period

    def rewrite_where(self, where: str) -> str:
        return where

    def base_predicates(self, *, parameters: dict[str, Any] | None = None) -> tuple[str, ...]:
        return ()


class SignozObDialect:
    """OceanBase ``signoz_traces`` physical table.

    * ``name`` → ``span_name``，``kind`` → ``span_kind``；
    * ``period`` → ``timestamp``（epoch 纳秒 BIGINT），时间边界在 Python 侧换算；
    * ``attributes.<k>`` → ``JSON_UNQUOTE(JSON_EXTRACT(`attributes`, '$."<k>"'))``；
    * ``resource.attributes.<k>`` → 同上，取 ``resource_attributes`` 列；
    * 每条查询追加 ``org_id = <SIGNOZ_ORG_ID>``。

    ``rewrite_where`` 只改写反引号包裹的标识符；Dataset 里裸写的列名不做处理。
    """

    def __init__(self, *, org_id: str) -> None:
        if not org_id:
            raise ValueError("SIGNOZ_ORG_ID must not be empty")
        self.org_id = org_id

    # ── 列渲染 ──────────────────────────────────────────────────────────────
    @staticmethod
    def _resolve_column(name: str) -> tuple[str, str | None]:
        if name.startswith(RESOURCE_ATTRIBUTES_PREFIX):
            physical_name = "resource_attributes"
            key = name[len(RESOURCE_ATTRIBUTES_PREFIX) :]
        elif name.startswith(ATTRIBUTES_PREFIX):
            physical_name = "attributes"
            key = name[len(ATTRIBUTES_PREFIX) :]
        else:
            return LOGICAL_TO_PHYSICAL.get(name, name), None
        escaped = key.replace("\\", "\\\\").replace('"', '\\"')
        return physical_name, f'$."{escaped}"'

    def column(self, name: str) -> ColumnElement[Any]:
        physical_name, path = self._resolve_column(name)
        physical_column = column(quoted_name(physical_name, True))
        if path is None:
            return physical_column
        return func.JSON_UNQUOTE(func.JSON_EXTRACT(physical_column, path))

    def tenant_conditions(self) -> tuple[ColumnElement[bool], ...]:
        return (self.column("org_id") == self.org_id,)

    def col(self, name: str, *, parameters: dict[str, Any] | None = None) -> str:
        physical_name, path = self._resolve_column(name)
        physical_column = quote_identifier(physical_name)
        if path is None:
            return physical_column
        if parameters is None:
            expression = quote_literal(path)
        else:
            name = f"attribute_path_{len(parameters)}"
            parameters[name] = path
            expression = f":{name}"
        return f"JSON_UNQUOTE(JSON_EXTRACT({physical_column}, {expression}))"

    def select_col(self, name: str, *, parameters: dict[str, Any] | None = None) -> str:
        rendered = self.col(name, parameters=parameters)
        quoted = quote_identifier(name)
        if rendered == quoted:
            return rendered
        return f"{rendered} AS {quoted}"

    def nullable_text_col(self, name: str) -> str:
        physical, path = self._resolve_column(name)
        if path is None:
            return quote_identifier(physical)
        return f"JSON_VALUE({quote_identifier(physical)}, {quote_literal(path)})"

    def int_col(self, name: str) -> str:
        rendered = self.col(name)
        if name.startswith((ATTRIBUTES_PREFIX, RESOURCE_ATTRIBUTES_PREFIX)):
            return f"CAST({rendered} AS SIGNED)"
        return rendered

    def int_or_zero(self, name: str) -> str:
        value = self.nullable_text_col(name)
        number = f"CAST({value} AS SIGNED)"
        return (
            f"CASE WHEN {value} REGEXP '^[0-9]{{1,10}}$' AND {number} <= 2147483647 "
            f"THEN {number} ELSE 0 END"
        )

    def exact_text(self, expression: str) -> str:
        # Text columns use case- and accent-insensitive collations by default.
        return f"CAST({expression} AS BINARY)"

    def period_sort_key(self, expression: str) -> str:
        return expression

    def datetime_sort_key(self, expression: str, *, offset_param: str) -> str:
        # No backslashes: literal escaping depends on NO_BACKSLASH_ESCAPES.
        e = expression
        tz_len = (
            f"(CASE WHEN {e} LIKE '%Z' THEN 1 "
            f"WHEN {e} REGEXP '[+-][0-9]{{2}}:[0-9]{{2}}$' THEN 6 ELSE 0 END)"
        )
        fraction = f"SUBSTRING({e}, 20, CHAR_LENGTH({e}) - 19 - {tz_len})"
        wall = (
            "TIMESTAMPDIFF(MICROSECOND, '1970-01-01 00:00:00', CAST(CONCAT("
            f"SUBSTRING({e}, 1, 10), ' ', SUBSTRING({e}, 12, 8), "
            f"RPAD(IF({fraction} = '', '.', {fraction}), 7, '0')) AS DATETIME(6)))"
        )
        offset = (
            f"(CASE {tz_len} WHEN 1 THEN 0 "
            f"WHEN 6 THEN (CASE WHEN SUBSTRING({e}, -6, 1) = '-' THEN -1 ELSE 1 END)"
            f" * (CAST(SUBSTRING({e}, -5, 2) AS SIGNED) * 3600"
            f" + CAST(SUBSTRING({e}, -2, 2) AS SIGNED) * 60) * 1000000 "
            f"ELSE :{offset_param} END)"
        )
        hour = "([01][0-9]|2[0-3])"
        iso = (
            "'^[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])[ T]"
            f"{hour}:[0-5][0-9]:[0-5][0-9]([.][0-9]{{1,6}})?(Z|[+-]{hour}:[0-5][0-9])?$'"
        )
        return (
            f"(CASE WHEN {e} REGEXP '^[0-9]{{1,21}}$' THEN {_epoch_sort_key(e, 'SIGNED')} "
            f"WHEN {e} REGEXP {iso} AND SUBSTRING({e}, 1, 4) <> '0000' "
            f"AND SUBSTRING({e}, 9, 2) <= DAY(LAST_DAY(CONCAT(SUBSTRING({e}, 1, 7), '-01'))) "
            f"THEN {wall} - {offset} END)"
        )

    def time_ge(self, name: str, period: str) -> str:
        return f"{self.col(name)} >= {period_to_unix_nano(period)}"

    def time_lt(self, name: str, period: str) -> str:
        return f"{self.col(name)} < {period_to_unix_nano(period)}"

    def period_value(self, period: str) -> int:
        return period_to_unix_nano(period)

    def rewrite_where(self, where: str) -> str:
        if not where:
            return where

        def _replace(match: re.Match[str]) -> str:
            identifier = match.group(1).replace("``", "`")
            return self.col(identifier)

        return _BACKTICK_IDENT.sub(_replace, where)

    def base_predicates(self, *, parameters: dict[str, Any] | None = None) -> tuple[str, ...]:
        if parameters is not None:
            parameters["org_id"] = self.org_id
            return ("`org_id` = :org_id",)
        return (f"`org_id` = {quote_literal(self.org_id)}",)


__all__ = [
    "ATTRIBUTES_PREFIX",
    "ColumnDialect",
    "FlatColumnDialect",
    "LOGICAL_TO_PHYSICAL",
    "PHYSICAL_TO_LOGICAL",
    "RESOURCE_ATTRIBUTES_PREFIX",
    "SignozObDialect",
    "parse_period",
    "period_to_unix_nano",
    "quote_identifier",
    "quote_literal",
    "source_period_nanos",
    "unix_nano_to_period",
]
