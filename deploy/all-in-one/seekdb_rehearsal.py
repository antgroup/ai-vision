#!/usr/bin/env python3
"""Exercise the actual logical transfer with two pinned Python environments and synthetic records."""

import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import platform
import secrets
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

DATABASES = ("aivision", "signoz", "agentlens")
RECORDS = [("a" * 32, "lookup", "OK"), ("b" * 32, "checkout", "ERROR"), ("c" * 32, "confirm", "OK")]


def check(condition):
    if not condition:
        raise RuntimeError("Unexpected migration evidence.")


def probe(mode, data):
    import pylibseekdb
    import pymysql

    if mode == "seed":
        (data / "signoz").mkdir()
        (data / "signoz/signoz.db").write_bytes(b"fixture")
        (data / "settings.json").write_text(json.dumps({"key": secrets.token_hex()}))
        (data / "seekdb").mkdir()
    with ExitStack() as stack:
        engine = pylibseekdb.open(str(data / "seekdb"))
        stack.callback(engine.close)
        conn = stack.enter_context(pymysql.connect(**engine.connection_options(), autocommit=True,
                                                   binary_prefix=True, charset="utf8mb4"))
        c = stack.enter_context(conn.cursor())
        key = json.loads((data / "settings.json").read_text())["key"]
        if mode == "seed":
            for schema in DATABASES:
                c.execute("CREATE DATABASE " + schema)
            c.execute("CREATE TABLE aivision.resources (id int PRIMARY KEY AUTO_INCREMENT, "
                      "account varchar(50), project varchar(50), agent varchar(30), space_key varchar(80), "
                      "bytes_ varbinary(32), length_ int AS (LENGTH(agent)) STORED)")
            c.execute("INSERT INTO aivision.resources(account,project,agent,space_key,bytes_) "
                      "VALUES('demo','one','配置',%s,%s)", (key, bytes.fromhex("00ff27")))
            c.execute("CREATE TABLE signoz.traces (trace_id char(32) PRIMARY KEY, operation varchar(64), "
                      "status varchar(20), KEY operation_index(operation))")
            c.executemany("INSERT INTO signoz.traces VALUES (%s,%s,%s)", RECORDS[:2])
            c.execute("CREATE TABLE agentlens.jobs (id int PRIMARY KEY, note text, score decimal(26,9))")
            c.executemany("INSERT INTO agentlens.jobs VALUES (%s,NULL,1234567890123.123456789)",
                          [(i,) for i in range(113)])
            c.execute("CREATE TABLE agentlens.empty_table (id int PRIMARY KEY)")
        check((data / "signoz/signoz.db").read_bytes() == b"fixture")
        c.execute("SELECT account,project,agent,bytes_,length_ FROM aivision.resources WHERE space_key=%s", (key,))
        check(c.fetchall() == (("demo", "one", "配置", bytes.fromhex("00ff27"), 6),))
        c.execute("SELECT COUNT(*) FROM agentlens.jobs WHERE note IS NULL AND score=1234567890123.123456789")
        check(c.fetchone()[0] == 113)
        if mode == "recover":
            c.execute("INSERT INTO agentlens.jobs (id) VALUES (114)")
            check(c.execute("DELETE FROM agentlens.jobs WHERE id=114") == 1)
        if mode == "append":
            c.execute("INSERT INTO signoz.traces VALUES (%s,%s,%s)", RECORDS[2])
        c.execute("SELECT trace_id,operation,status FROM signoz.traces ORDER BY trace_id")
        rows = list(c.fetchall())
        check(rows == RECORDS[:3 if mode in ("append", "restart") else 2])
        print(json.dumps(rows), flush=True)
        if mode == "append":
            # 模拟写入确认后进程突然退出，随后仅重新打开目标目录。
            os._exit(23)


def rehearse(old, new):
    started = time.monotonic()
    result = {"host": [platform.system(), platform.machine(), platform.release()], "events": []}

    def run(python, *args, expected=0):
        process = subprocess.run([python, "-I", __file__, "--worker", *args], capture_output=True, text=True, timeout=300)
        if process.returncode != expected:
            raise RuntimeError(f"Unexpected exit for {args[0]}: {process.returncode}.")
        record = {"phase": args[0], "elapsed_seconds": round(time.monotonic() - started, 2)}
        record["verified"] = json.loads(process.stdout.splitlines()[-1])
        if expected == 23:
            record["unclean_exit"] = 23
        result["events"].append(record)
        return record.get("verified")

    with TemporaryDirectory(prefix="seekdb-") as directory:
        root = Path(directory).resolve()
        original, failed, exchange, target = [root / name for name in ("original", "failed", "exchange", "target")]
        for path in (original, failed, exchange, target):
            path.mkdir()
        run(old, "seed", original)
        before = run(old, "export", original, exchange)
        dump = exchange / "logical.jsonl.gz"
        # 截断压缩尾部，确保新引擎在已开始导入后报告失败。
        with dump.open("r+b") as stream:
            stream.truncate(dump.stat().st_size - 8)
        check(run(new, "import", exchange, failed, expected=4) == "truncated archive")
        check((failed / "seekdb").is_dir())
        run(old, "recover", original)
        fresh = root / "fresh"
        fresh.mkdir()
        exported = run(old, "export", original, fresh)
        check(before == exported)
        check(run(new, "import", fresh, failed, expected=5) == "nonempty target")
        after = run(new, "import", fresh, target)
        check(before["tables"] == after["tables"] and set(before["tables"]) == set(DATABASES))
        run(new, "validate", target)
        result["cutover_seconds"] = round(time.monotonic() - started, 2)
        run(new, "append", target, expected=23)
        run(new, "restart", target)
        check((original / "seekdb").is_dir())
        result["original_retained_through_restart"] = True
    return result


def main():
    from runpy import run_path

    if sys.argv[1:2] == ["--worker"]:
        mode = sys.argv[2]
        if mode in ("export", "import"):
            transfer = run_path(str(Path(__file__).with_name("install-all-in-one.py")))["transfer_seekdb"]
            try:
                print(json.dumps(transfer(*sys.argv[2:])))
            except EOFError:
                print(json.dumps("truncated archive"))
                raise SystemExit(4)
            except ValueError as error:
                if str(error) != "Expected an empty, dedicated destination.":
                    raise
                print(json.dumps("nonempty target"))
                raise SystemExit(5)
        else:
            probe(mode, Path(sys.argv[3]))
        return

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--old-python", type=Path, required=True)
    parser.add_argument("--new-python", type=Path, required=True)
    parser.add_argument("--receipt", type=Path, required=True)
    args = parser.parse_args()
    result = rehearse(args.old_python, args.new_python)
    with args.receipt.open("x") as output:
        json.dump(result, output, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
