"""Deterministic tests for the boundary between outcome evidence and topic labels."""

from collections import Counter
from types import SimpleNamespace

from django.test import SimpleTestCase

from apps.core.services import insights


def sample(index, question, answer, *, truncated=False):
    return {
        "trace_id": str(index),
        "input": question,
        "output": answer,
        "truncated": truncated,
        "start_ms": 1000 - index,
        "end_ms": 1001 - index,
        "duration_ms": 1,
        "total_tokens": None,
        "is_error": False,
    }


class DiscoveryTests(SimpleTestCase):
    def test_success_discovery_balances_repeated_templates_without_dropping_rows(self):
        rows = []
        for i in range(100):
            if i % 5 == 3:
                rows.append(sample(i, f"Read scale {i}", "Mass recorded"))
            elif i % 5 == 4:
                rows.append(sample(i, f"Translate notice {i}", "Translation sent"))
            else:
                rows.append(sample(i, f"Reset scanner {i}", "Scanner ready"))
        job = insights.Insight(direction="positive", categories=[])
        window = insights.AnalysisWindow(job, 0, 1001, None, targets=rows)
        window.stratify()
        first, *rest = window.batches
        counts = Counter(r["input"].split()[0] for r in first)
        self.assertEqual(len(window.batches), 3)
        self.assertEqual(len(first), 20)
        self.assertEqual(len(counts), 3)
        self.assertLessEqual(max(counts.values()) - min(counts.values()), 1)
        self.assertCountEqual([r for b in window.batches for r in b], rows)
        window.stratify()
        self.assertEqual(window.batches, [first, *rest])

    def test_problem_neighbors_keep_evidence_distinct_and_restore_trace_order(self):
        from unittest.mock import patch

        rows = [
            sample(0, "Route 12 tickets to the night shift", "Sent 9 tickets"),
            sample(1, "Check scanner", "Cannot connect"),
            sample(2, "Route 14 tickets to the night shift", "Sent 8 tickets"),
            sample(3, "Check scanner", "Sensor jam"),
        ]
        job = insights.Insight(
            direction="negative",
            categories=[
                {
                    "name": "Support",
                    "subcategories": [
                        {"name": k} for k in ("missing", "offline", "jam")
                    ],
                }
            ],
            space_id=1,
        )
        window = insights.AnalysisWindow(job, 0, 1001, None, samples=rows)
        window.keys = {r["trace_id"]: r["trace_id"] for r in rows}
        window.decisions = {
            k: {"outcome": "problem", "reason": f"observation {k}"} for k in window.keys
        }
        window.focus()
        window.stratify()
        (batch,) = window.batches
        self.assertEqual([r["trace_id"] for r in batch], ["0", "2", "1", "3"])
        self.assertEqual(
            [r["output"] for r in batch[:2]], ["Sent 9 tickets", "Sent 8 tickets"]
        )
        self.assertEqual(batch[1]["observation"], "observation 2")
        result = {
            "summary": "Incomplete routing and unavailable scanners.",
            "categories": [
                {
                    "name": "Support",
                    "description": "Support issues",
                    "subcategories": [
                        {"name": k, "action": "Check logs", "indices": indices}
                        for k, indices in [
                            ("missing", [0, 1]),
                            ("offline", [2]),
                            ("jam", [3]),
                        ]
                    ],
                }
            ],
        }
        with (
            patch.object(window, "renew"),
            patch.object(insights.Insight, "space"),
            patch.object(insights, "analyze_traces", return_value=result),
        ):
            window.process(0)
        window.aggregate()
        self.assertEqual(
            [(r.trace_id, r.subcategory, r.reason) for r in window.evidence],
            [
                ("0", "missing", "observation 0"),
                ("1", "offline", "observation 1"),
                ("2", "missing", "observation 2"),
                ("3", "jam", "observation 3"),
            ],
        )

    def test_problem_ordering_preserves_sample_selection_and_call_budget(self):
        rows = [sample(i, f"Inspect door {i}", f"Unlatched {i}") for i in range(500)]
        rows[25] = sample(25, "Dry run", "Unexpected write")
        for direction in ("negative", "positive", "usage"):
            for saved in ([], [{"name": "Existing"}]):
                job = insights.Insight(direction=direction, categories=saved)
                window = insights.AnalysisWindow(
                    job, 0, 1001, None, samples=rows, targets=rows
                )
                window.stratify()
                original = list(insights._batches(rows, discover=not saved))
                self.assertEqual(len(window.batches), 13)
                if direction != "usage" and not saved:
                    self.assertLess(len(window.batches[0]), 40)
                    self.assertIn(rows[25], window.batches[0])
                    self.assertCountEqual(
                        [s["trace_id"] for b in window.batches for s in b],
                        [s["trace_id"] for s in rows],
                    )
                    continue
                for before, after in zip(original, window.batches, strict=True):
                    self.assertCountEqual(
                        [s["trace_id"] for s in before], [s["trace_id"] for s in after]
                    )
                    if direction == "usage":
                        self.assertEqual(before, after)

    def test_contrasting_replies_stay_together_across_page_boundaries(self):
        first = [sample(i, f"Find flight {i}", "Only checked.") for i in range(40)]
        second = [sample(40 + i, f"Find flight {i}", "Booked.") for i in range(40)]
        for discover in (True, False):
            with self.subTest(discover=discover):
                batches = list(insights._batches(first + second, discover=discover))
                self.assertEqual([len(b) for b in batches], [40, 40])
                for b in batches:
                    self.assertEqual(set(Counter(r["input"] for r in b).values()), {2})

    def test_template_volume_cannot_crowd_out_a_rare_intent(self):
        rows = [
            sample(i, f"Check balance of account {i}", f"Balance is {i}")
            for i in range(200)
        ]
        rows[0] = sample(0, "Reissue travel invoice", "Invoice attached")
        rows[1] = sample(1, "Revoke delegated access", "No permissions changed")
        batches = list(insights._batches(rows, discover=True))
        initial = [r["trace_id"] for r in batches[0]]
        self.assertIn("0", initial)
        self.assertIn("1", initial)
        self.assertTrue(any(int(i) >= 190 for i in initial))

    def test_last_pair_can_use_a_short_batch_without_an_extra_request(self):
        rows = [sample(i, f"task {i}", "done") for i in range(39)]
        rows.extend(
            [sample(39, "schedule", "reserved"), sample(40, "schedule", "declined")]
        )
        batches = list(insights._batches(rows, False))
        self.assertEqual([len(batch) for batch in batches], [39, 2])
        self.assertEqual([r["input"] for r in batches[-1]], ["schedule", "schedule"])

    def test_partial_and_odd_groups_preserve_all_inputs_within_call_budget(self):
        for size in (1, 39, 40, 41, 79, 81, 441, 499, 500):
            rows = [
                sample(i, f"task {i % 9}", str(i % 5), truncated=i % 7 == 0)
                for i in range(size)
            ]
            for discover in (True, False):
                batches = list(insights._batches(rows, discover))
                self.assertEqual(len(batches), (size + 39) // 40)
                self.assertTrue(all(0 < len(batch) <= 40 for batch in batches))
                self.assertCountEqual(
                    [r["trace_id"] for b in batches for r in b],
                    [str(i) for i in range(size)],
                )
                self.assertEqual(batches, list(insights._batches(rows, discover)))

    def test_compact_discovery_keeps_pairs_together_even_at_odd_boundaries(self):
        for n in (41, 59, 61, 77, 79, 80, 81, 100, 498, 499, 500):
            samples = [sample(i, f"Move box {i // 2}", f"Moved {i}") for i in range(n)]
            job = insights.Insight(direction="negative", categories=[])
            window = insights.AnalysisWindow(
                job, 0, 1001, None, samples=samples, targets=samples
            )
            window.stratify()
            self.assertEqual(len(window.batches), (n + 39) // 40)
            self.assertCountEqual(
                [s["trace_id"] for b in window.batches for s in b],
                [s["trace_id"] for s in samples],
            )
            for b in window.batches:
                self.assertLessEqual(len(b), 40)
                for name, count in Counter(s["input"] for s in b).items():
                    self.assertEqual(
                        count, 1 if n % 2 and name == samples[-1]["input"] else 2
                    )


class EvidenceBoundaryTests(SimpleTestCase):
    def test_building_trace_rows_does_not_destroy_the_validated_membership(self):
        keys = {"0": "key"}
        decisions = {"key": {"outcome": "problem", "reason": "omitted discount"}}
        labels = {"0": ("price", "discount")}
        job = insights.Insight(direction="negative")
        rows = insights._build_evidence(
            job, [sample(0, "apply discount", "full price")], keys, decisions, labels
        )
        self.assertEqual((rows[0].category, rows[0].subcategory), ("price", "discount"))
        self.assertEqual(rows[0].reason, "omitted discount")
        self.assertEqual(labels["0"], ("price", "discount"))
        self.assertEqual(
            decisions["key"], {"outcome": "problem", "reason": "omitted discount"}
        )

    def test_same_input_and_identical_answer_are_not_a_counterexample(self):
        samples = [
            sample(0, "check delivery", "pending"),
            sample(1, "check delivery", "pending"),
            sample(2, "check delivery", "arrived"),
        ]
        rows = [
            SimpleNamespace(
                trace_id=str(i),
                outcome="problem" if not i else "success",
                category="Delivery" if not i else "",
                truncated=False,
                comparison_id="",
            )
            for i in range(3)
        ]
        insights._link_comparisons(samples, rows)
        self.assertEqual(rows[0].comparison_id, "2")

    def test_missing_either_side_is_not_a_contrast(self):
        samples = [
            sample(0, "check delivery", "pending"),
            sample(1, "check delivery", " "),
        ]
        rows = [
            SimpleNamespace(
                trace_id=str(i),
                outcome="problem" if not i else "success",
                category="Delivery" if not i else "",
                truncated=False,
                comparison_id="",
            )
            for i in range(2)
        ]
        insights._link_comparisons(samples, rows)
        self.assertEqual(rows[0].comparison_id, "")

    def test_redacted_differences_are_never_used_for_a_published_comparison(self):
        samples = [
            sample(0, "copy mail", "a@example.com"),
            sample(1, "copy mail", "b@example.com"),
        ]
        rows = [
            SimpleNamespace(
                trace_id=str(i),
                outcome="problem" if not i else "success",
                category="Mail" if not i else "",
                truncated=False,
                comparison_id="",
            )
            for i in range(2)
        ]
        insights._link_comparisons(samples, rows)
        self.assertEqual(rows[0].comparison_id, "")

    def test_independent_judgment_spreads_same_request_replies_across_batches(self):
        from apps.core.services.insight_cohort import assessment_batches

        for n in (39, 41, 80, 81, 500):
            samples = [sample(i, str(i // 2), str(i)) for i in range(n)]
            batches = assessment_batches(samples)
            self.assertEqual(len(batches), (n + 39) // 40)
            self.assertCountEqual([s for batch in batches for s in batch], samples)
            if n > 40:
                for batch in batches:
                    self.assertEqual(len(batch), len({r["input"] for r in batch}))
