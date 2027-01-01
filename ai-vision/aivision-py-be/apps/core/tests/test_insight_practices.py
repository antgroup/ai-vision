from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase

from apps.core.models import Space
from apps.core.services.insight_analysis import UNMATCHED
from apps.core.services.insight_practices import consolidate
from apps.core.services.insights import AnalysisWindow, Insight

from .test_insight_analysis import _result
from .test_insight_pipeline import sample


def evidence():
    return {
        "rules": [[0, "Upper bound", 1], [1, "Rate", 2], [2, "Upper bound", 1]],
        "merges": [
            {
                "label": 1,
                "topic": "Sensors",
                "description": "Any sensor",
                "subtopic": "Compare to ceiling",
                "action": "Compare the reading to the ceiling",
            }
        ],
    }


class PracticeMergeTests(SimpleTestCase):
    def setUp(self):
        job = Insight(
            direction="positive",
            question="Which checks helped?",
            space=Space(uuid="scope"),
            model_connection_uuid="main",
            node_model_connections={"assess": "judge"},
        )
        source = [
            sample(i, f"Read {i} at tester@example.com", "Done") for i in range(121)
        ]
        self.window = AnalysisWindow(
            job, 0, 1001, None, samples=source, targets=source[:50]
        )
        self.window.stratify()
        job.categories = [
            {
                "name": name,
                "description": f"Scope of {name}",
                "subcategories": [
                    {"name": x, "action": f"Check {x}"} for x in children
                ],
            }
            for name, children in (
                ("Heat", ["Temperature limit", "Rate of change"]),
                ("Weight", ["Mass limit"]),
            )
        ]
        self.window.labels = {
            "0": ("Heat", "Temperature limit"),
            "1": ("Heat", "Rate of change"),
            "2": ("Weight", "Mass limit"),
            "3": (UNMATCHED, UNMATCHED),
        }
        self.before = deepcopy(job.categories)
        self.members = self.window.labels.copy()
        self.request = self.enterContext(
            patch("apps.core.services.insight_analysis.requests.post")
        )
        self.window.renew = self.enterContext(patch.object(self.window, "renew"))
        self.reply(evidence())

    def reply(self, proposal):
        self.request.return_value = SimpleNamespace(
            status_code=200, json=lambda: _result(**proposal)
        )

    def test_equivalent_drafts_can_span_parents_without_dropping_siblings(self):
        self.assertEqual(consolidate(self.window), 1)
        self.assertEqual(self.window.renew.call_count, 2)
        sent = [
            call.kwargs["json"]["test_input"]["spans"][0]["batch"]["practices"]
            for call in self.request.call_args_list
        ]
        self.assertEqual(
            [d["scope"] for d in sent[0]], [d["scope"] for d in reversed(sent[1])]
        )
        payload = self.request.call_args.kwargs["json"]
        self.assertEqual(payload["spec"]["model_connection_uuid"], "judge")
        batch = payload["test_input"]["spans"][0]["batch"]
        self.assertEqual(set(batch), {"practices"})
        self.assertEqual(set(batch["practices"][0]), {"index", "scope", "check"})
        self.assertNotIn("tester@example.com", str(batch))
        self.assertNotIn("Done", str(batch))
        self.assertEqual(len(batch["practices"]), 3)
        self.assertEqual(self.window.labels["0"], ("Sensors", "Compare to ceiling"))
        self.assertEqual(self.window.labels["0"], self.window.labels["2"])
        for k in ("1", "3"):
            self.assertEqual(self.window.labels[k], self.members[k])
        first, merged = self.window.job.categories
        self.assertEqual(first["subcategories"], self.before[0]["subcategories"][1:])
        self.assertEqual(merged["name"], "Sensors")
        self.assertEqual(len(merged["subcategories"]), 1)

    def test_next_window_reuses_merged_groups_and_appends_a_distinct_check(self):
        job = self.window.job
        job.interval_minutes = 1440
        self.assertEqual(consolidate(self.window), 1)
        saved = deepcopy(job.categories)
        history = self.window.labels.copy()
        rows = [
            {**sample(i, "Measure", "Checked"), "observation": "Passed"}
            for i in (10, 11, 12)
        ]
        later = AnalysisWindow(job, 1001, 2001, None, samples=rows, targets=rows)
        later.stratify()
        self.assertTrue(later.incremental)
        rule = {
            "topic": "Sensors",
            "description": "Check a lower bound",
            "subtopic": "Compare to floor",
            "action": "Inspect safety minimum",
        }
        self.reply(
            {
                "factors": [
                    [0, "New check", rule],
                    [1, "Upper bound", 2],
                    [2, "New check", rule],
                ]
            }
        )
        with patch.object(later, "renew"):
            later.process(0)
            self.assertEqual(consolidate(later), 0)
        self.assertEqual(self.request.call_count, 3)
        self.assertEqual(self.window.labels, history)
        self.assertEqual(job.categories[0], saved[0])
        self.assertEqual(
            job.categories[1]["subcategories"][:1], saved[1]["subcategories"]
        )
        self.assertEqual(len(job.categories[1]["subcategories"]), 2)
        self.assertEqual(
            sorted(later.labels.values()),
            [
                history["0"],
                ("Sensors", "Compare to floor"),
                ("Sensors", "Compare to floor"),
            ],
        )

    def test_rejects_partial_ambiguous_or_conflicting_suggestions_as_a_unit(self):
        new = evidence()["merges"][0]
        for change in (
            {"rules": [[0, "A", 1], [1, "B", 2], [2, "C", 1]]},
            {"rules": [[0, "A", 1], [1, "A", 1], [2, "A", 1]]},
            {"rules": [[0, "[redacted]", 1], [1, "B", 2], [2, "[redacted]", 1]]},
            {"rules": [[0, "A", 1], [1, "B", 2], [1, "A", 1]]},
            {"rules": [[0, "A", True], [1, "B", 2], [2, "A", 1]]},
            {"merges": [new, new]},
            {"merges": [new | {"label": 2}]},
            {"merges": [new | {"action": ""}]},
            {"merges": [new | {"topic": UNMATCHED}]},
            {"merges": [new | {"topic": "Heat", "subtopic": "Rate of change"}]},
            {"merges": []},
            {"extra": []},
        ):
            with self.subTest(change=change):
                self.reply(evidence() | change)
                self.assertEqual(consolidate(self.window), 0)
                self.assertEqual(self.window.job.categories, self.before)
                self.assertEqual(self.window.labels, self.members)

    def test_only_same_members_survive_a_different_order_and_different_ids(self):
        def response(rules, number):
            merge = evidence()["merges"][0] | {
                "label": number,
                "topic": f"Group {number}",
            }
            return SimpleNamespace(
                status_code=200, json=lambda: _result(rules=rules, merges=[merge])
            )

        first = response([[0, "A", 1], [1, "A", 1], [2, "B", 2]], 1)
        self.request.side_effect = [first, first]
        self.assertEqual(consolidate(self.window), 0)
        self.assertEqual(self.window.job.categories, self.before)
        self.assertEqual(self.window.labels, self.members)
        self.request.side_effect = [
            first,
            response([[0, "B", 1], [1, "A", 2], [2, "A", 2]], 2),
        ]
        self.assertEqual(consolidate(self.window), 1)
        self.assertEqual(self.window.labels["0"], self.window.labels["1"])
        self.assertEqual(self.window.labels["2"], self.members["2"])
        self.assertEqual(
            [t["name"] for t in self.window.job.categories], ["Heat", "Weight"]
        )
        self.assertEqual(self.window.labels["0"][0], "Heat")
        detail = self.window.job.categories[0]["subcategories"][0]["description"]
        self.assertIn("Check Temperature limit", detail)
        self.assertIn("Check Rate of change", detail)

    def test_preserve_drafts_when_conditions_do_not_fit(self):
        proposal = evidence()
        proposal["merges"][0]["description"] = "a" * 300
        self.reply(proposal)
        self.assertEqual(consolidate(self.window), 0)
        self.assertEqual(self.window.job.categories, self.before)
        self.assertEqual(self.window.labels, self.members)

    def test_failed_check_falls_back_but_revocation_stops_publication(self):
        first = self.request.return_value
        self.request.side_effect = [first, SimpleNamespace(status_code=503)]
        self.assertEqual(consolidate(self.window), 0)
        self.assertEqual(self.window.job.categories, self.before)
        self.assertEqual(self.window.labels, self.members)
        self.request.side_effect = [first]
        self.window.renew.side_effect = [None, PermissionError()]
        with self.assertRaises(PermissionError):
            consolidate(self.window)
        self.assertEqual(self.window.labels, self.members)

    def test_never_spends_a_reserved_call_or_changes_published_topics(self):
        for options in (
            {"incremental": True},
            {"samples": self.window.samples[:120]},
            {"rechecking": True},
            {"batches": [[], [], []]},
            {"batches": [[]]},
        ):
            with patch.multiple(self.window, **options):
                self.assertEqual(consolidate(self.window), 0)
        for direction in ("negative", "usage"):
            with patch.object(self.window.job, "direction", direction):
                self.assertEqual(consolidate(self.window), 0)
        self.request.assert_not_called()
        self.window.renew.assert_not_called()
