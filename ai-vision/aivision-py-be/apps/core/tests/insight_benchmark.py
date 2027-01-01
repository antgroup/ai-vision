"""Deterministic, offline Insights evaluation for the existing OTLP demo packs.

Use benchmark_case("commerce", "yesterday", limit=40) to get an unlabelled
sample list and its separate answer key. Pass only samples to analysis. Pass
the resulting report's traces and the answer key to evaluate(case.expected,
report["traces"], direction="negative"). Combine the initial and incremental
answer keys for a cumulative report. Frozen times use Asia/Shanghai.

This measures synthetic decisions, not semantic agreement with model-written
topic names. All scores are proportions in [0, 1] or None without a denominator.
"""

import json
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path

from apps.core.trace_query.native_projection import message_content
from apps.core.trace_query.native_query import NativeTraceWindow

from .insight_packs import HOUR, PACKS, build_pack, details
from .insight_volume import BEIJING, build_day

PACK_NAMES = tuple(sorted(p.stem for p in PACKS.glob("*.json")))
OUTCOMES = ("problem", "success", "unknown")
TARGET = {"negative": "problem", "positive": "success"}
AS_OF = date(2026, 12, 13)


@dataclass
class BenchmarkCase:
    question: str
    start_ms: int
    end_ms: int
    details: list[dict]
    samples: list[dict]
    expected: dict[str, dict]


def _midnight(day):
    return int(datetime.combine(day, time.min, BEIJING).timestamp() * 1000)


def _sample(row):
    # The fixtures have short, plain-text messages. Keep this offline reader
    # usable without a Django session or any data source credentials. Tests
    # compare every field against the production preview and sample reader.
    return {
        "trace_id": row["trace_id"],
        "start_ms": int(row["start_time_unix_nano"]) // 1_000_000,
        "end_ms": int(row["end_time_unix_nano"]) // 1_000_000,
        "duration_ms": row["duration_ms"],
        "input": message_content(row["attributes.gen_ai.input.messages"]),
        "output": message_content(row["attributes.gen_ai.output.messages"]),
        "truncated": False,
        "is_error": row["status_code"] == 2,
        "total_tokens": row["total_tokens"],
    }


def benchmark_case(
    pack: str, period: str = "yesterday", *, limit: int | None = None
) -> BenchmarkCase:
    """Native details cover the whole window. Samples and expected honor limit."""
    if limit is not None and (type(limit) is not int or not 1 <= limit <= 500):
        raise ValueError("limit must be an integer from 1 to 500")
    if (pack, period) == ("constraints", "challenge"):
        path = Path(__file__).with_name("insight_benchmark_constraints.json")
    elif pack in PACK_NAMES and period in (
        "yesterday",
        "previous_week",
        "initial",
        "incremental",
    ):
        path = PACKS / (pack + ".json")
    else:
        raise ValueError("unknown benchmark pack or period")

    raw = []
    answers = {}
    if period in ("yesterday", "previous_week"):
        stop = (
            AS_OF if period == "yesterday" else AS_OF - timedelta(days=AS_OF.weekday())
        )
        days = 1 if period == "yesterday" else 7
        start, end = _midnight(stop - timedelta(days=days)), _midnight(stop)
        for offset in range(1, days + 1):
            payload, truth = build_day(path, stop - timedelta(days=offset))
            raw.extend(details(payload))
            answers.update(truth)
    else:
        end = _midnight(AS_OF)
        if period == "challenge":
            start = end - 24 * HOUR
            payloads, answers = build_pack(path, end, hours=20)
            raw = [row for payload in payloads.values() for row in details(payload)]
        else:
            payloads, answers = build_pack(path, end)
            raw = details(payloads[period])
            if period == "initial":
                end -= HOUR
                start = end - 7 * 24 * HOUR
            else:
                start = end - HOUR
                seen = {
                    (r["outcome"], r.get("topic"), r.get("factor"))
                    for r in answers.values()
                    if r["phase"] == "initial"
                }
                for item in answers.values():
                    if item["phase"] == "incremental":
                        item["novel"] = (
                            item["outcome"],
                            item["topic"],
                            item["factor"],
                        ) not in seen

    raw.sort(key=lambda row: int(row["spans"][0]["start_time_unix_nano"]), reverse=True)
    window = NativeTraceWindow(raw[:limit], project_id="benchmark")
    samples = [_sample(row) for row in window.rows]
    expected = {}
    for sample in samples:
        trace_id = sample["trace_id"]
        if trace_id in expected or not start <= sample["start_ms"] < end:
            raise ValueError("duplicate or out-of-window benchmark trace")
        expected[trace_id] = dict(answers[trace_id], pack=pack, period=period)
    return BenchmarkCase(
        json.loads(path.read_text(encoding="utf-8"))["focus"],
        start,
        end,
        raw,
        samples,
        expected,
    )


def _rate(numerator, denominator):
    return numerator / denominator if denominator else None


def _score(flags):
    flags = list(flags)
    n = sum(flags)
    return {"total": len(flags), "correct": n, "rate": _rate(n, len(flags))}


def _by_id(expected, traces):
    for key, ref in expected.items():
        if (
            not isinstance(key, str)
            or not key.strip()
            or not isinstance(ref, dict)
            or ref.get("outcome") not in OUTCOMES
        ):
            raise ValueError("invalid benchmark answer")
    rows = {}
    for item in traces:
        key = item.get("trace_id") if isinstance(item, dict) else None
        if not isinstance(key, str) or key not in expected:
            raise ValueError("missing or foreign trace ID")
        if key in rows:
            raise ValueError("duplicate trace ID")
        if item.get("outcome") not in OUTCOMES:
            raise ValueError("invalid predicted outcome")
        rows[key] = item
    if rows.keys() != expected.keys():
        raise ValueError("missing predictions")
    return rows


def evaluate(
    expected: dict[str, dict], traces: list[dict], direction: str = "negative"
) -> dict:
    """Require one decision per expected ID, independent of response order.

    Matrix rows are ground truth. Columns are predictions. False positives
    and negatives use the requested target class versus both other classes.
    Unmatched rate uses predicted targets. Novel recall uses annotated new
    targets, including misses. Pair accuracy counts one request per window
    and requires both outcomes to be correct, not just different.
    """
    if direction not in TARGET:
        raise ValueError("only negative and positive reports have outcomes")
    target = TARGET[direction]
    rows = _by_id(expected, traces)
    matrix = {actual: dict.fromkeys(OUTCOMES, 0) for actual in OUTCOMES}
    errors = []
    silent, recovered, novel = [], [], []
    pairs = defaultdict(dict)
    unmatched = 0
    for key, ref in expected.items():
        truth = ref["outcome"]
        predicted = rows[key]["outcome"]
        matrix[truth][predicted] += 1
        correct = truth == predicted
        if not correct:
            errors.append({"trace_id": key, "expected": truth, "predicted": predicted})
        if truth == "problem" and ref.get("is_error") is False:
            silent.append(correct)
        if truth == "success" and ref.get("is_error") is True:
            recovered.append(correct)
        fallback = predicted == target and rows[key].get("category") == "__unmatched__"
        unmatched += fallback
        if truth == target and ref.get("novel") is True:
            novel.append(fallback)
        request = ref.get("request", "")
        if truth != "unknown" and request.strip() and not ref.get("truncated"):
            group = pairs[ref.get("pack"), ref.get("period"), request]
            group[truth] = group.get(truth, True) and correct

    classes = {}
    for outcome in OUTCOMES:
        hits = matrix[outcome][outcome]
        support = sum(matrix[outcome].values())
        predictions = sum(row[outcome] for row in matrix.values())
        classes[outcome] = {
            "support": support,
            "predicted": predictions,
            "correct": hits,
            "precision": _rate(hits, predictions),
            "recall": _rate(hits, support),
        }
    correct = len(rows) - len(errors)
    focus = classes[target]
    return {
        "total": len(rows),
        "correct": correct,
        "accuracy": _rate(correct, len(rows)),
        "confusion": matrix,
        "per_class": classes,
        "false_positives": focus["predicted"] - focus["correct"],
        "false_negatives": focus["support"] - focus["correct"],
        "unmatched": unmatched,
        "unmatched_rate": _rate(unmatched, focus["predicted"]),
        "novel_unmatched": _score(novel),
        "silent_problems": _score(silent),
        "recovered_successes": _score(recovered),
        "pairs": _score(
            all(group.values()) for group in pairs.values() if len(group) == 2
        ),
        "mismatches": errors,
    }
