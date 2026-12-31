"""直接执行列表 SQL，在多个批次间检查逻辑记录的完整性。"""

import os
import sqlite3
from contextlib import closing

import pytest

from agentlens.infra.antcollector import InMemoryAntcollectorClient
from agentlens.service import diagnosis_record_store as records


class Database:
    def __init__(self, db):
        self.db = db
        self.largest_read = 0

    def query(self, sql, *, parameters=None):
        rows = [dict(r) for r in self.db.execute(sql, parameters or {})]
        self.largest_read = max(self.largest_read, len(rows))
        return rows


def seed(db, size, revisions):
    db.row_factory = sqlite3.Row
    columns = ["name", *records._LIST_COLUMNS, "attributes.record.body"]
    db.execute("CREATE TABLE spans (" + ", ".join(f"`{c}`" for c in columns) + ")")
    insert = "INSERT INTO spans VALUES (" + ", ".join("?" for _ in columns) + ")"

    def add(n, version, job=None):
        fields = {
            "uuid": f"R{n:05}",
            "job_uuid": job or ("ja" if n % 2 else "jb"),
            "task_uuid": "t",
            "diagnoser_uuid": "d",
            "diagnoser_version": "v1",
            "target_type": "trace",
            "target_id": str(n),
            "verdict": "bad",
            "review_status": "confirmed" if version else "pending",
            "attempt": "10" if version < 2 else "9",
            "target_created_at": None if n % 3 else "2026-12-31 10:00:00",
            "record.body": "{}",
        }
        return ["diagnosis_record", f"2026-12-31 10:00:{version:02}"] + [
            fields.get(c.removeprefix("attributes.")) for c in columns[2:]
        ]

    db.executemany(insert, (add(n, 0) for n in range(1, size + 1)))
    db.executemany(insert, (add(n, 1) for n in range(1, revisions + 1)))
    db.execute("CREATE INDEX ids ON spans (`attributes.uuid`)")


def test_latest_version_across_batches(monkeypatch):
    monkeypatch.setattr(records, "_RECORD_LIST_QUERY_LIMIT", 3)
    with closing(sqlite3.connect(":memory:")) as db:
        seed(db, 11, 5)
        reader = Database(db)
        store = records.DiagnosisRecordStore(reader, InMemoryAntcollectorClient(), table="spans")
        opts = dict(job_uuid=["ja", "jb"], task_uuid="t", sort_by="target_created_at")
        for order in ("asc", "desc"):
            seen = []
            for offset in range(0, 12, 2):
                page, total = store.query_record_list(
                    **opts, sort_order=order, offset=offset, limit=2
                )
                assert total == 11
                assert 0 < len(page) <= 2
                seen.extend(x.uuid for x in page)
            assert seen == [f"R{n:05}" for n in [3, 6, 9, 1, 2, 4, 5, 7, 8, 10, 11]]
        page, total = store.query_record_list(**opts, review_status="pending")
        assert total == 6
        assert {x.uuid for x in page} == {f"R{n:05}" for n in range(6, 12)}
        assert store.query_record_list(**opts, offset=99) == ([], 11)
        assert reader.largest_read <= 3


def test_crossing_a_cutoff_inside_one_uuid(monkeypatch):
    monkeypatch.setattr(records, "_RECORD_LIST_QUERY_LIMIT", 2)
    with closing(sqlite3.connect(":memory:")) as db:
        seed(db, 3, 1)
        # 较晚写入的低 attempt 不能盖过主版本。重复行组比读取批次大。
        for _ in range(4):
            db.execute("""INSERT INTO spans SELECT * FROM spans WHERE `attributes.uuid`='R00001'""")
        db.execute("""UPDATE spans SET `attributes.attempt`='9', period='2026-12-31 12:42:00'
                      WHERE `attributes.review_status`='pending'""")
        db.execute(
            "UPDATE spans SET `attributes.job_uuid`='private' WHERE `attributes.uuid`='R00003'"
        )
        db.execute("ALTER TABLE spans DROP COLUMN `attributes.model`")

        class LegacyReader(Database):
            def query(self, sql, *, parameters=None):
                try:
                    return super().query(sql, parameters=parameters)
                except sqlite3.OperationalError as exc:
                    if "no such column: attributes.model" in str(exc):
                        raise records.SignozQueryError("unknown column attributes.model") from exc
                    raise

        reader = LegacyReader(db)
        store = records.DiagnosisRecordStore(reader, InMemoryAntcollectorClient(), table="spans")
        opts = dict(job_uuid=["ja", "jb"], task_uuid="t")
        items, total = store.query_record_list(**opts)
        assert total == 2
        assert [(x.uuid, x.review_status.value, x.model) for x in items] == [
            ("R00001", "confirmed", ""),
            ("R00002", "pending", ""),
        ]
        assert reader.largest_read == 2
        page, total = store.query_record_list(**opts, review_status="pending")
        assert total == 1 and page[0].uuid == "R00002"


@pytest.mark.skipif(os.getenv("RUN_RECORD_SCALE") != "1", reason="opt-in 100k scan")
def test_complete_record_traversal():
    with closing(sqlite3.connect(":memory:")) as db:
        seed(db, 60_000, 40_000)
        reader = Database(db)
        store = records.DiagnosisRecordStore(reader, InMemoryAntcollectorClient(), table="spans")
        opts = dict(job_uuid=["ja", "jb"], task_uuid="t", sort_by="target_created_at")
        seen = []
        for offset in range(0, 60_000, 10_000):
            items, total = store.query_record_list(**opts, offset=offset, limit=10_000)
            assert total == 60_000 and len(items) == 10_000
            seen.extend(x.uuid for x in items)
            assert all(
                (x.review_status.value == "confirmed") == (int(x.uuid[1:]) <= 40_000) for x in items
            )
        assert seen == [
            f"R{n:05}"
            for divisible in (True, False)
            for n in range(1, 60_001)
            if (n % 3 == 0) == divisible
        ]
        items, total = store.query_record_list(**opts, review_status="pending", limit=200)
        assert total == 20_000 and all(int(x.uuid[1:]) > 40_000 for x in items)
        assert reader.largest_read <= records._RECORD_LIST_QUERY_LIMIT


def test_batch_cursor_retains_tenant_filter(monkeypatch):
    from agentlens.infra.signoz.dialect import SignozObDialect

    monkeypatch.setattr(records, "_RECORD_LIST_QUERY_LIMIT", 2)
    with closing(sqlite3.connect(":memory:")) as db:
        seed(db, 7, 4)
        columns = [entry[1] for entry in db.execute("PRAGMA table_info(spans)")]
        db.execute(
            "CREATE TABLE physical (org_id TEXT, span_name TEXT, timestamp INT, attributes TEXT)"
        )
        import json

        for row in db.execute("SELECT * FROM spans"):
            attrs = {k.removeprefix("attributes."): row[k] for k in columns[2:]}
            for org in ["own", "other"]:
                if org == "other":
                    attrs["uuid"] += "_foreign"
                db.execute(
                    "INSERT INTO physical VALUES (?,?,?,?)",
                    (org, "diagnosis_record", int(row["period"][-2:]), json.dumps(attrs)),
                )
        db.create_function("JSON_UNQUOTE", 1, lambda x: x)
        db.create_function("JSON_VALUE", 2, lambda data, key: json.loads(data).get(key[3:-1]))
        reader = Database(db)
        store = records.DiagnosisRecordStore(
            reader,
            InMemoryAntcollectorClient(),
            table="physical",
            dialect=SignozObDialect(org_id="own"),
        )
        items, total = store.query_record_list(
            job_uuid=["ja", "jb"], task_uuid="t", sort_by="uuid", sort_order="asc"
        )
        assert total == 7 and [x.uuid for x in items] == [f"R{n:05}" for n in range(1, 8)]
        assert reader.largest_read == 2


@pytest.mark.parametrize("physical", [False, True], ids=["flat", "oceanbase"])
@pytest.mark.parametrize("direction", ["ASC", "DESC"])
def test_tied_versions_are_resolved_before_limit(monkeypatch, physical, direction):
    import json

    from agentlens.infra.signoz.dialect import FlatColumnDialect, SignozObDialect

    monkeypatch.setattr(records, "_RECORD_LIST_QUERY_LIMIT", 1)
    with closing(sqlite3.connect(":memory:")) as db:
        seed(db, 3, 1)
        db.execute("UPDATE spans SET period='2026-12-31 10:00:00'")
        table = "spans"
        dialect = FlatColumnDialect()
        if physical:
            db.execute(
                "CREATE TABLE physical (org_id TEXT, span_name TEXT, "
                "timestamp INT, attributes TEXT)"
            )
            db.create_function("JSON_UNQUOTE", 1, lambda x: x, deterministic=True)
            db.create_function("JSON_VALUE", 2, lambda data, key: json.loads(data).get(key[3:-1]))
            for row in db.execute("SELECT * FROM spans"):
                attrs = {k.removeprefix("attributes."): row[k] for k in row.keys()[2:]}
                db.execute(
                    "INSERT INTO physical VALUES (?,?,?,?)",
                    ("own", "diagnosis_record", 1, json.dumps(attrs)),
                )
            table = "physical"
            dialect = SignozObDialect(org_id="own")
        identity = dialect.col("attributes.uuid")
        attempt = dialect.col("attributes.attempt")
        period = dialect.col("period")
        status = dialect.col("attributes.review_status")
        db.execute(
            f"CREATE INDEX tie ON {table} ({identity}, CAST({attempt} AS SIGNED) DESC, "
            f"{period} DESC, {status} {direction})"
        )

        # 强制两次查询按相反的索引顺序取出同版本候选，避免依赖优化器选路。
        class IndexReader(Database):
            def query(self, sql, *, parameters=None):
                sql = sql.replace(f"FROM {table} ", f"FROM {table} INDEXED BY tie ")
                return super().query(sql, parameters=parameters)

        reader = IndexReader(db)
        store = records.DiagnosisRecordStore(
            reader, InMemoryAntcollectorClient(), table=table, dialect=dialect
        )
        opts = dict(job_uuid=["ja", "jb"], task_uuid="t", sort_by="uuid", sort_order="asc")
        items, total = store.query_record_list(**opts)
        assert total == 3
        assert [(x.uuid, x.review_status.value) for x in items] == [
            ("R00001", "confirmed"),
            ("R00002", "pending"),
            ("R00003", "pending"),
        ]
        for offset, uuid in enumerate(("R00002", "R00003")):
            page, total = store.query_record_list(
                **opts, review_status="pending", offset=offset, limit=1
            )
            assert total == 2
            assert [x.uuid for x in page] == [uuid]
        assert reader.largest_read == 1
