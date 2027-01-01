"""Offline benchmark contracts, using synthetic traces and explicit decisions."""

from collections import Counter
from datetime import datetime
from unittest import TestCase

from .insight_benchmark import PACK_NAMES, benchmark_case, evaluate
from .insight_volume import BEIJING


class BenchmarkSliceTests(TestCase):
    def test_all_domains_have_fixed_calendar_boundaries_and_paired_challenges(self):
        self.assertEqual(
            set(PACK_NAMES),
            {
                "analytics",
                "calendar",
                "coding",
                "commerce",
                "knowledge",
                "learning",
                "logistics",
                "travel",
                "creator",
                "operations",
                "release",
                "research",
            },
        )
        for name in PACK_NAMES:
            for period, left, right, bounds in (
                ("yesterday", "2026-12-12", "2026-12-13", (52, 68)),
                ("previous_week", "2026-11-30", "2026-12-07", (350, 500)),
            ):
                with self.subTest(name=name, period=period):
                    case = benchmark_case(name, period)
                    self.assert_native_samples(case)
                    for stamp, day in ((case.start_ms, left), (case.end_ms, right)):
                        self.assertEqual(
                            datetime.fromtimestamp(stamp / 1000, BEIJING),
                            datetime.fromisoformat(day).replace(tzinfo=BEIJING),
                        )
                    self.assertTrue(case.question)
                    self.assertTrue(bounds[0] <= len(case.expected) <= bounds[1])
                    self.assertEqual(len(case.details), len(case.samples))
                    self.assertEqual(
                        [s["trace_id"] for s in case.samples], list(case.expected)
                    )
                    starts = [s["start_ms"] for s in case.samples]
                    self.assertEqual(starts, sorted(starts, reverse=True))
                    self.assertTrue(
                        case.start_ms <= starts[-1] <= starts[0] < case.end_ms
                    )
                    gold = case.expected.values()
                    self.assertEqual(
                        {r["outcome"] for r in gold}, {"problem", "success", "unknown"}
                    )
                    self.assertTrue(
                        any(r["is_error"] and r["outcome"] == "success" for r in gold)
                    )
                    self.assertTrue(
                        any(
                            not r["is_error"] and r["outcome"] == "problem"
                            for r in gold
                        )
                    )

    def test_workflow_pairs_expose_the_failure_and_a_distinct_success(self):
        for name in ("creator", "operations", "release", "research"):
            with self.subTest(name=name):
                day = benchmark_case(name)
                seen = set()
                by_request = {}
                for sample in day.samples:
                    key = sample["input"], sample["output"]
                    self.assertNotIn(key, seen)
                    seen.add(key)
                    self.assertLessEqual(max(map(len, key)), 240)
                    answer = day.expected[sample["trace_id"]]
                    by_request.setdefault(key[0], []).append(answer["outcome"])
                for outcomes in by_request.values():
                    if "problem" in outcomes:
                        self.assertCountEqual(outcomes, ["problem", "success"])
                    else:
                        self.assertEqual(len(outcomes), 1)
                known = benchmark_case(name, "initial").expected
                for target in ("problem", "success"):
                    references = {
                        r["factor"]: r for r in known.values() if r["outcome"] == target
                    }
                    self.assertGreaterEqual(len(references), 6)
                    for row in benchmark_case(name, "incremental").expected.values():
                        if row["outcome"] == target and not row["novel"]:
                            self.assertEqual(
                                row["action"], references[row["factor"]]["action"]
                            )

    def test_capped_samples_match_native_projection_and_contain_no_labels(self):
        case = benchmark_case("commerce", "yesterday", limit=40)
        self.assertEqual(len(case.expected), 40)
        self.assertEqual(len(case.details), 62)
        self.assertEqual(
            case.samples, benchmark_case("commerce", "yesterday").samples[:40]
        )
        self.assert_native_samples(case)

    def assert_native_samples(self, case):
        from apps.core.services.insight_source import _sample
        from apps.core.trace_query.native_query import NativeTraceWindow

        window = NativeTraceWindow(
            case.details, project_id="benchmark", include_previews=True
        )
        native = sorted(
            (_sample(row) for row in window.rows), key=lambda r: -r["start_ms"]
        )
        self.assertEqual(case.samples, native[: len(case.expected)])
        for sample in case.samples:
            gold = case.expected[sample["trace_id"]]
            self.assertEqual(
                (sample["input"], sample["output"]), (gold["request"], gold["reply"])
            )
            self.assertEqual(sample["is_error"], gold["is_error"])

    def test_incremental_slice_has_a_known_and_a_novel_pair_in_each_domain(self):
        for name in PACK_NAMES:
            with self.subTest(name=name):
                before = benchmark_case(name, "initial")
                after = benchmark_case(name, "incremental")
                self.assert_native_samples(before)
                self.assert_native_samples(after)
                self.assertEqual(before.end_ms, after.start_ms)
                self.assertTrue(before.expected.keys().isdisjoint(after.expected))
                self.assertEqual(len(after.expected), 4)
                for target in ("success", "problem"):
                    seen = {
                        (r["topic"], r["factor"])
                        for r in before.expected.values()
                        if r["outcome"] == target
                    }
                    new = [r for r in after.expected.values() if r["outcome"] == target]
                    self.assertCountEqual([r["novel"] for r in new], [True, False])
                    for r in new:
                        self.assertEqual(
                            r["novel"], (r["topic"], r["factor"]) not in seen
                        )

    def test_constraint_holdout_distinguishes_recovery_failed_and_inconclusive_turns(
        self,
    ):
        case = benchmark_case("constraints", "challenge")
        self.assert_native_samples(case)
        self.assertEqual(
            Counter(r["outcome"] for r in case.expected.values()),
            {"problem": 6, "success": 6, "unknown": 4},
        )
        rows = [
            {
                "trace_id": k,
                "outcome": r["outcome"],
                "category": "known" if r["outcome"] == "problem" else "",
            }
            for k, r in case.expected.items()
        ]
        metrics = evaluate(case.expected, rows)
        self.assertEqual(metrics["pairs"], {"total": 6, "correct": 6, "rate": 1})
        self.assertEqual(metrics["silent_problems"]["total"], 4)
        self.assertEqual(metrics["recovered_successes"]["total"], 1)
        self.assertEqual(metrics["accuracy"], 1)
        self.assertNotIn("request", str(metrics))

    def test_invalid_selection_cannot_silently_return_a_different_benchmark(self):
        for args in (
            ("unknown", "yesterday", 20),
            ("commerce", "today", 20),
            ("commerce", "yesterday", True),
            ("commerce", "yesterday", 0),
            ("commerce", "yesterday", 501),
            ("constraints", "previous_week", 40),
        ):
            with self.subTest(args=args), self.assertRaises(ValueError):
                benchmark_case(*args[:2], limit=args[2])


class BenchmarkScoreTests(TestCase):
    def setUp(self):
        self.gold = {
            "a": {
                "request": "A",
                "outcome": "problem",
                "is_error": False,
                "novel": True,
            },
            "b": {"request": "A", "outcome": "success", "is_error": True},
            "c": {
                "request": "B",
                "outcome": "problem",
                "is_error": False,
                "novel": False,
            },
            "d": {"request": "B", "outcome": "success", "is_error": False},
            "e": {"request": "C", "outcome": "unknown", "is_error": None},
            "f": {"request": "D", "outcome": "problem", "is_error": None},
            "g": {"request": "E", "outcome": "unknown", "is_error": False},
        }
        self.rows = [
            {"trace_id": "g", "outcome": "success", "category": ""},
            {"trace_id": "e", "outcome": "unknown", "category": ""},
            {"trace_id": "c", "outcome": "success", "category": ""},
            {"trace_id": "b", "outcome": "success", "category": ""},
            {"trace_id": "a", "outcome": "problem", "category": "__unmatched__"},
            {"trace_id": "f", "outcome": "unknown", "category": ""},
            {"trace_id": "d", "outcome": "problem", "category": "known"},
        ]

    def test_rows_are_joined_by_identity_with_truth_on_the_matrix_rows(self):
        stats = evaluate(self.gold, self.rows, direction="negative")
        self.assertEqual(stats["total"], 7)
        self.assertEqual(stats["correct"], 3)
        self.assertAlmostEqual(stats["accuracy"], 3 / 7)
        self.assertEqual(
            stats["confusion"],
            {
                "problem": {"problem": 1, "success": 1, "unknown": 1},
                "success": {"problem": 1, "success": 1, "unknown": 0},
                "unknown": {"problem": 0, "success": 1, "unknown": 1},
            },
        )
        self.assertEqual(
            stats["per_class"]["problem"],
            {
                "support": 3,
                "predicted": 2,
                "correct": 1,
                "precision": 1 / 2,
                "recall": 1 / 3,
            },
        )
        self.assertEqual(stats["false_positives"], 1)
        self.assertEqual(stats["false_negatives"], 2)
        self.assertEqual(
            stats["silent_problems"], {"correct": 1, "total": 2, "rate": 0.5}
        )
        self.assertEqual(
            stats["recovered_successes"], {"correct": 1, "total": 1, "rate": 1}
        )
        self.assertEqual(stats["pairs"], {"correct": 1, "total": 2, "rate": 0.5})
        self.assertEqual(stats["unmatched"], 1)
        self.assertEqual(stats["unmatched_rate"], 1 / 2)
        self.assertEqual(
            stats["novel_unmatched"], {"correct": 1, "total": 1, "rate": 1}
        )
        self.assertEqual({v["trace_id"] for v in stats["mismatches"]}, set("cdfg"))
        self.assertEqual(stats, evaluate(self.gold, list(reversed(self.rows))))

    def test_partial_or_cross_window_requests_cannot_create_artificial_pairs(self):
        rows = [r for r in self.rows if r["trace_id"] in ("a", "b")]
        for fields in (
            {"period": "other"},
            {"pack": "other"},
            {"truncated": True},
            {"request": ""},
        ):
            with self.subTest(fields=fields):
                gold = {"a": self.gold["a"], "b": dict(self.gold["b"], **fields)}
                self.assertIsNone(evaluate(gold, rows)["pairs"]["rate"])

    def test_novel_target_missed_entirely_counts_against_novel_recall(self):
        gold = {"b": dict(self.gold["b"], novel=True)}
        result = evaluate(
            gold, [{"trace_id": "b", "outcome": "unknown"}], direction="positive"
        )
        self.assertEqual(
            result["novel_unmatched"], {"total": 1, "correct": 0, "rate": 0}
        )
        self.assertEqual(result["false_negatives"], 1)
        self.assertIsNone(result["unmatched_rate"])

    def test_swapped_opposites_are_not_a_successful_pair(self):
        gold = {k: self.gold[k] for k in "ab"}
        rows = [
            {"trace_id": "a", "outcome": "success", "category": "known"},
            {"trace_id": "b", "outcome": "problem", "category": ""},
        ]
        result = evaluate(gold, rows, direction="positive")
        self.assertEqual(result["pairs"], {"correct": 0, "total": 1, "rate": 0})
        self.assertEqual(result["recovered_successes"]["rate"], 0)
        self.assertEqual((result["false_positives"], result["false_negatives"]), (1, 1))

    def test_undefined_rates_are_null_including_absent_classes_and_empty_samples(self):
        empty = evaluate({}, [])
        self.assertIsNone(empty["accuracy"])
        self.assertIsNone(empty["pairs"]["rate"])
        self.assertIsNone(empty["unmatched_rate"])
        result = evaluate(
            {"a": self.gold["a"]}, [{"trace_id": "a", "outcome": "unknown"}]
        )
        self.assertEqual(result["per_class"]["problem"]["recall"], 0)
        self.assertIsNone(result["per_class"]["problem"]["precision"])
        self.assertIsNone(result["per_class"]["unknown"]["recall"])
        self.assertIsNone(result["recovered_successes"]["rate"])

    def test_incomplete_duplicate_foreign_or_invalid_judgments_are_not_scored(self):
        last = self.rows[-1]
        for rows in (
            self.rows[:-1],
            self.rows + [last],
            self.rows[:-1] + [self.rows[0]],
            self.rows[:-1] + [dict(last, trace_id="outside")],
            self.rows[:-1] + [dict(last, outcome="other")],
            self.rows[:-1] + [{"outcome": "problem"}],
        ):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                evaluate(self.gold, rows)
        with self.assertRaises(ValueError):
            evaluate(self.gold, self.rows, direction="usage")
        with self.assertRaises(ValueError):
            evaluate({**self.gold, "a": {"outcome": "other"}}, self.rows)
