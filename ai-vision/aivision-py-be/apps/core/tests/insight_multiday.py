"""Seven daily slices of the synthetic weekly benchmark.

Approval and CI evidence share a rule on day one. Later windows introduce
other expressions of familiar rules (funnel denominators, single-day facts),
new rules (e.g. rollback timing), and a return after four days of absence.
"""

from collections import defaultdict

from .insight_benchmark import BenchmarkCase, benchmark_case
from .insight_packs import HOUR

# Ordinals are local days within the existing weekly export. Each tool contributes
# a matched pair, with alternate phrasings of one rule arriving on different days.
TOOLS = {
    "release": {
        "read_pr_reviews": "12467",
        "compare_check_runs": "13457",
        "list_required_checks": "127",
        "read_test_matrix": "145",
        "read_release_timeline": "567",
    },
    "operations": {
        "read_funnel": "1347",
        "read_newsletter_funnel": "2567",
        "read_save_rates": "13467",
        "read_subscriptions": "2456",
    },
    "creator": {
        "read_event_brief": "1236",
        "read_sales_card": "4567",
    },
    "research": {
        "count_participants": "123456",
        "segment_notes": "234567",
    },
}


def multiday_cases() -> list[BenchmarkCase]:
    """Replay oldest day first. Submit only samples, never the schedule or key."""
    daily = defaultdict(list)
    question = "这一周反复出现了哪些可复用的做法或需要改进的问题？"
    for pack, schedule in TOOLS.items():
        week = benchmark_case(pack, "previous_week")
        details = {row["traceId"]: row for row in week.details}
        requests = defaultdict(list)
        for sample in week.samples:
            requests[sample["input"]].append(sample)

        # Keep the newest complete pair per scheduled tool and day. Use the
        # original tool even if a later retry resolved the initial error.
        selected = set()
        for pair in requests.values():
            if len(pair) != 2:
                continue
            first = pair[0]
            day = (first["start_ms"] - week.start_ms) // (24 * HOUR)
            tool = details[first["trace_id"]]["spans"][1]["name"]
            if str(day + 1) not in schedule.get(tool, "") or (day, tool) in selected:
                continue
            selected.add((day, tool))
            for sample in pair:
                key = sample["trace_id"]
                daily[week.start_ms + day * 24 * HOUR].append(
                    (sample, details[key], week.expected[key])
                )

    cases = []
    for start, rows in sorted(daily.items()):
        rows.sort(key=lambda row: -row[0]["start_ms"])
        cases.append(
            BenchmarkCase(
                question,
                start,
                start + 24 * HOUR,
                [raw for _, raw, _ in rows],
                [sample for sample, _, _ in rows],
                {sample["trace_id"]: answer for sample, _, answer in rows},
            )
        )
    return cases
