"""Check the cross-day benchmark independently of a model or its labels."""

from collections import Counter, defaultdict
from unittest import TestCase

from .insight_multiday import multiday_cases
from .insight_packs import HOUR


class MultidayBenchmarkTests(TestCase):
    def test_windows_keep_whole_pairs_and_separate_recurrence_from_novelty(self):
        days = multiday_cases()
        self.assertEqual(len(days), 7)
        start = days[0].start_ms
        seen = set()
        for day in days:
            self.assertEqual((day.start_ms, day.end_ms), (start, start + 24 * HOUR))
            start = day.end_ms
            ids = [sample["trace_id"] for sample in day.samples]
            self.assertEqual(ids, [raw["traceId"] for raw in day.details])
            self.assertEqual(ids, list(day.expected))
            self.assertTrue(seen.isdisjoint(ids))
            seen.update(ids)
            requests = defaultdict(list)
            for sample in day.samples:
                self.assertTrue(day.start_ms <= sample["start_ms"] < day.end_ms)
                self.assertTrue(
                    {"factor", "topic", "outcome", "pack"}.isdisjoint(sample)
                )
                answer = day.expected[sample["trace_id"]]
                requests[sample["input"]].append(answer["outcome"])
            for pair in requests.values():
                self.assertCountEqual(pair, ["problem", "success"])
        self.assertEqual(len(seen), 112)

        for outcome in ("problem", "success"):
            factors = Counter()
            arrivals = []
            appearances = defaultdict(list)
            for number, day in enumerate(days, 1):
                counts = Counter(
                    row["factor"]
                    for row in day.expected.values()
                    if row["outcome"] == outcome
                )
                arrivals.append(len(counts.keys() - factors.keys()))
                factors.update(counts)
                for factor in counts:
                    appearances[factor].append(number)
            self.assertEqual(arrivals, [7, 2, 0, 0, 1, 0, 0])
            self.assertIn([1, 2, 7], appearances.values())
            self.assertEqual(sum(n * (n - 1) // 2 for n in factors.values()), 156)
