"""Read-side client for the SigNoz OceanBase telemetry store.

执行由 :class:`~agentlens.infra.signoz.dialect.SignozObDialect` 渲染好的 SQL，
并把 ``signoz_traces`` 的物理行展平回 store / Projector 期望的逻辑列形状：

* ``span_name`` → ``name``，``span_kind`` → ``kind``，``timestamp`` → ``period``（本地时间文本）；
* JSON 列 ``attributes`` / ``resource_attributes`` 展开为 ``attributes.<k>`` /
  ``resource.attributes.<k>``，标量统一转成字符串（与 SigNoz STRING 列一致）；
* Other columns retain their values, except database dates become ISO-8601 text.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Generator, Iterator, Mapping
from contextlib import closing, contextmanager
from datetime import date
from typing import Any

from sqlalchemy import Connection, CursorResult, Engine, Select, text
from sqlalchemy.exc import DBAPIError, SQLAlchemyError

from agentlens.infra.ob.engine import make_engine
from agentlens.infra.signoz.client import SignozQueryError
from agentlens.infra.signoz.dialect import (
    ATTRIBUTES_PREFIX,
    PHYSICAL_TO_LOGICAL,
    RESOURCE_ATTRIBUTES_PREFIX,
    unix_nano_to_period,
)
from agentlens.logging import get_logger

_JSON_COLUMNS: dict[str, str] = {
    "attributes": ATTRIBUTES_PREFIX,
    "resource_attributes": RESOURCE_ATTRIBUTES_PREFIX,
    "scope_attributes": "scope.attributes.",
}
_PERIOD_KEYS = frozenset({"timestamp", "period"})


def _scalar_text(value: Any) -> Any:
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return str(value)


def _load_json_object(raw: Any) -> dict[str, Any]:
    if raw is None or raw == "":
        return {}
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="replace")
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except ValueError:
            return {}
    else:
        parsed = raw
    return parsed if isinstance(parsed, dict) else {}


def _period_text(value: Any) -> Any:
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
        return _period_text(int(value)) if value.isdigit() else value
    try:
        return unix_nano_to_period(value)
    except (TypeError, ValueError, OverflowError, OSError):
        return str(value)


def flatten_signoz_row(
    row: Mapping[str, Any], *, preserve_attribute_types: tuple[str, ...] = ()
) -> dict[str, Any]:
    """Flatten one ``signoz_traces`` row into the SigNoz-shaped logical row."""
    flat: dict[str, Any] = {}
    for key, value in row.items():
        prefix = _JSON_COLUMNS.get(key)
        if prefix is not None:
            for attr_key, attr_value in _load_json_object(value).items():
                flat[f"{prefix}{attr_key}"] = (
                    attr_value
                    if key == "attributes" and attr_key in preserve_attribute_types
                    else _scalar_text(attr_value)
                )
            continue
        if key in _PERIOD_KEYS:
            flat["period"] = _period_text(value)
            continue
        if isinstance(value, bytes):
            value = value.decode("utf-8", errors="replace")
        elif isinstance(value, date):
            value = value.isoformat()
        flat[PHYSICAL_TO_LOGICAL.get(key, key)] = value
    return flat


class SignozObClient:
    """Production reader: SigNoz telemetry stored in OceanBase (MySQL protocol)."""

    def __init__(
        self,
        url: str,
        *,
        timeout_sec: float = 30.0,
        sql_log_enabled: bool = False,
        engine: Engine | None = None,
    ) -> None:
        self._log = get_logger("signoz.ob")
        self._timeout_sec = max(1.0, timeout_sec)
        connect_args = {"read_timeout": int(self._timeout_sec)} if engine is None else None
        self._engine = engine or make_engine(
            url,
            sql_log_enabled=sql_log_enabled,
            connect_args=connect_args or {},
        )

    @property
    def engine(self) -> Engine:
        return self._engine

    def query(
        self,
        sql: str,
        *,
        log_sql: bool = True,
        parameters: dict[str, Any] | None = None,
        preserve_attribute_types: tuple[str, ...] = (),
    ) -> list[dict[str, Any]]:
        def execute(conn: Connection) -> CursorResult[Any]:
            if parameters is None:
                return conn.exec_driver_sql(sql)
            return conn.execute(text(sql), parameters)

        return self._fetch_rows(
            execute,
            visible_sql=sql if log_sql else None,
            preserve_attribute_types=preserve_attribute_types,
        )

    def query_select(
        self,
        statement: Select[Any],
        *,
        log_sql: bool = True,
        preserve_attribute_types: tuple[str, ...] = (),
    ) -> list[dict[str, Any]]:
        return self._fetch_rows(
            lambda conn: conn.execute(statement),
            visible_sql=str(statement) if log_sql else None,
            preserve_attribute_types=preserve_attribute_types,
        )

    def iter_query(
        self,
        sql: str,
        *,
        parameters: dict[str, Any] | None = None,
        batch_size: int = 500,
        log_sql: bool = True,
    ) -> Generator[dict[str, Any], None, None]:
        """Stream rows server-side; the connection stays open while the generator lives.

        The statement runs under ``timeout_sec`` on the server instead of the session's
        ``ob_query_timeout`` (10 s by default); a hint after the first ``SELECT`` covers
        the whole ``WITH`` statement.
        """
        hint = f"/*+ QUERY_TIMEOUT({int(self._timeout_sec * 1_000_000)}) */"
        sql = sql.replace("SELECT", f"SELECT {hint}", 1)
        with self._query_connection(sql if log_sql else None) as conn:
            conn.execution_options(stream_results=True, max_row_buffer=batch_size)
            with closing(conn.execute(text(sql), parameters or {})) as result:
                for partition in result.mappings().partitions(batch_size):
                    for row in partition:
                        yield flatten_signoz_row(row)

    def _fetch_rows(
        self,
        execute: Callable[[Connection], CursorResult[Any]],
        *,
        visible_sql: str | None,
        preserve_attribute_types: tuple[str, ...],
    ) -> list[dict[str, Any]]:
        with self._query_connection(visible_sql) as conn:
            rows = execute(conn).mappings().all()
        return [
            flatten_signoz_row(row, preserve_attribute_types=preserve_attribute_types)
            for row in rows
        ]

    @contextmanager
    def _query_connection(self, visible_sql: str | None) -> Iterator[Connection]:
        logged_sql = visible_sql if visible_sql is not None else "<redacted>"
        self._log.info("signoz.query", sql=logged_sql)
        try:
            with self._engine.connect() as conn:
                yield conn
        except DBAPIError as exc:
            message = str(exc.orig) if exc.orig is not None else str(exc)
            self._log.warning(
                "signoz.query_fail",
                sql=logged_sql,
                msg=message if visible_sql is not None else "<redacted>",
            )
            raise SignozQueryError(message) from exc
        except SQLAlchemyError as exc:
            raise SignozQueryError(str(exc)) from exc

    def close(self) -> None:
        self._engine.dispose()


__all__ = ["SignozObClient", "flatten_signoz_row"]
