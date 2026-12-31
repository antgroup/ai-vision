"""Full traversal on the same disposable databases as the smaller list contracts."""

from datetime import datetime, timedelta
from time import perf_counter

from tests.unit.service.test_diagnosis_record_pages import _insert, _span
from tests.unit.service.test_diagnosis_record_pages import list_records as list_records
from tests.unit.service.test_diagnosis_record_pages import native_store as native_store


def test_null_write_time_does_not_change_exact_task_membership(engine, list_records):
    created = (datetime.now() - timedelta(days=40)).replace(microsecond=0)
    # The last physical write time is missing. Every display timestamp ties.
    rows = [_span(2 * i + 1, created, diagnosed_at=created.isoformat()) for i in range(5_001)]
    rows[-1]["ts"] = None
    for start in range(0, len(rows), 500):
        _insert(engine, rows[start : start + 500])

    for sort_by in ("diagnosed_at", "uuid"):
        seen = []
        for offset in range(0, len(rows), 200):
            page = list_records(task_uuid="task-1", sort_by=sort_by, offset=offset, limit=200)
            assert page["total"] == len(rows)
            seen.extend(item["uuid"] for item in page["items"])
        assert seen == sorted((row["trace"] for row in rows), reverse=sort_by == "uuid")


def test_complete_cross_job_traversal(engine, list_records):
    created = (datetime.now() - timedelta(days=1)).replace(microsecond=0)
    for reviewed, count in ((False, 60_000), (True, 40_000)):
        for start in range(1, count + 1, 500):
            _insert(
                engine, [_span(n, created, reviewed=reviewed) for n in range(start, start + 500)]
            )

    size = 200
    expected = sorted(range(1, 60_001), key=lambda n: (n % 5 == 0, f"R{n:03d}"))
    seen = set()
    started = perf_counter()
    for offset in range(0, len(expected), size):
        data = list_records(offset=offset, limit=size)
        assert data["total"] == 60_000
        assert len(data["items"]) == size
        for item, number in zip(data["items"], expected[offset : offset + size], strict=True):
            assert item["uuid"] == f"R{number:03d}"
            assert item["job_uuid"] == f"job-{number % 2}"
            assert item["review_status"] == ("confirmed" if number <= 40_000 else "pending")
            assert item["uuid"] not in seen
            seen.add(item["uuid"])
    assert len(seen) == 60_000
    print(f"300 pages, {len(seen)} unique records in {perf_counter() - started:.2f}s")
    assert list_records(offset=60_000, limit=size) == {"items": [], "total": 60_000}
    pending = list_records(review_status="pending", sort_by="uuid", sort_order="asc")
    assert pending["total"] == 20_000
    assert pending["items"][0]["uuid"] == "R40001"
