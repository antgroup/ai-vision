import sqlite3
import time
from contextlib import closing
from datetime import UTC, datetime

import pytest

from agentlens.domain.diagnosis_record import normalize_record_datetime
from agentlens.infra.signoz.dialect import FlatColumnDialect, SignozObDialect

# Shared with the native parity test. Values differ by 1 µs where ordering matters.
DATETIME_CORPUS = (
    "2026-12-30T10:00:00Z",
    "2026-12-30T10:00:00.000001Z",
    "2026-12-30 18:00:00+08:00",
    "2026-12-30T18:00:00.5+08:00",
    "2026-12-30T05:00:00-05:00",
    "2026-12-30 18:00:00",
    "2026-12-30T18:00:00.123456",
    "2026-12-30T18:00:00.123457",
    "2026-12-30T18:00:00.12",
    "1767088800",
    "1767088800123",
    "1767088800123456",
    "1767088800123456000",
    "1767088800123456879",
    "10000000000000000000",
    "",
    None,
    "garbage",
    "2026-02-30T10:00:00",
    "2026-12-30T25:00:00",
    "2026-12-31T24:00:00Z",
    "2026-12-31T10:00:00+25:00",
    "2026-12-31T10:00:00-99:00",
    "0000-01-01T10:00:00",
)


def python_sort_key(value):
    """Microseconds since the epoch as ``_datetime_rank`` orders the value."""
    normalized = normalize_record_datetime(value)
    if normalized is None:
        return None
    if normalized.tzinfo is None:
        normalized = normalized.astimezone()
    return (normalized - datetime(1970, 1, 1, tzinfo=UTC)) // normalized.resolution


def local_offset_us():
    return int(datetime.now().astimezone().utcoffset().total_seconds() * 1_000_000)


def assert_sort_keys_match(values, keys):
    for value, key in zip(values, keys, strict=True):
        assert key == python_sort_key(value), value


@pytest.fixture
def fixed_offset_tz(monkeypatch):
    monkeypatch.setenv("TZ", "Asia/Shanghai")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def _sqlite_values(expression, values, parameters=None):
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE t (i, `v`)")
        db.executemany("INSERT INTO t VALUES (?, ?)", list(enumerate(values)))
        return [
            row[0] for row in db.execute(f"SELECT {expression} FROM t ORDER BY i", parameters or {})
        ]


def test_flat_datetime_sort_key_matches_python_rank(fixed_offset_tz):
    expression = FlatColumnDialect().datetime_sort_key("`v`", offset_param="offset")

    keys = _sqlite_values(expression, DATETIME_CORPUS, {"offset": local_offset_us()})

    assert_sort_keys_match(DATETIME_CORPUS, keys)


def test_flat_write_period_orders_both_iso_separators():
    expression = FlatColumnDialect().period_sort_key("`v`")
    older, newer = _sqlite_values(
        expression, ["2026-12-31T10:00:00.100000", "2026-12-31 10:00:00.100001"]
    )
    assert older < newer


def test_int_or_zero_treats_missing_empty_and_non_numeric_as_zero():
    expression = FlatColumnDialect().int_or_zero("v")

    invalid = [None, "", "x", "15oops", "1.2", "2147483648", "999999999999999999999"]
    assert _sqlite_values(expression, invalid) == [0] * len(invalid)
    assert _sqlite_values(expression, ["3", 4, "2147483647"]) == [3, 4, 2147483647]


def test_oceanbase_datetime_sort_key_avoids_backslashes():
    rendered = SignozObDialect(org_id="org").datetime_sort_key("x", offset_param="offset")

    assert "\\" not in rendered
