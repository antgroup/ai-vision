from copy import deepcopy

from django.test import SimpleTestCase

from apps.core.services.insight_analysis import (
    UNMATCHED,
    InsightAnalysisError,
    extend_topics,
)


def topic(name, *children):
    return {
        "name": name,
        "description": f"Original scope of {name}",
        "subcategories": [
            {"name": child, "action": f"Verify {child}", "indices": []}
            for child in children
        ],
    }


def addition(label, parent="Delivery", name="Late dispatch"):
    return {
        "label": label,
        "topic": parent,
        "description": f"Scope of {name}",
        "subtopic": name,
        "action": f"Inspect {name}",
    }


def response(ids, *additions):
    return {
        "factors": [[i, "Transient observation", label] for i, label in enumerate(ids)],
        "additions": list(additions),
    }


class IncrementalTopicsTests(SimpleTestCase):
    def setUp(self):
        self.saved = [topic("Delivery", "Wrong address"), topic("Billing", "No refund")]

    def test_interleaved_siblings_preserve_old_assignments_and_actions(self):
        original = deepcopy(self.saved)
        evidence = response(
            [2, 3, 4, 5, 3, 0],
            addition(3),
            addition(4, "Support", "Missing callback"),
            addition(5, "Delivery", "Broken seal"),
        )
        a, b, c, other = extend_topics(self.saved, evidence, "negative", 6)
        self.assertEqual(self.saved, original)
        self.assertEqual(a["description"], original[0]["description"])
        self.assertEqual(a["subcategories"][0], original[0]["subcategories"][0])
        self.assertEqual(a["subcategories"][1]["indices"], [1, 4])
        self.assertEqual(a["subcategories"][1]["description"], "Scope of Late dispatch")
        self.assertEqual(a["subcategories"][2]["indices"], [3])
        self.assertEqual(b["subcategories"][0]["indices"], [0])
        self.assertEqual(b["subcategories"][0]["action"], "Verify No refund")
        self.assertEqual(c["name"], "Support")
        self.assertEqual(c["subcategories"][0]["indices"], [2])
        self.assertEqual(other["name"], UNMATCHED)
        self.assertEqual(other["subcategories"][0]["indices"], [5])
        self.assertNotIn("Transient observation", str([a, b, c, other]))

    def test_no_additions_and_zero_are_supported_without_rewriting_saved_groups(self):
        for direction in ("positive", "negative"):
            result = extend_topics(self.saved, response([0, 1]), direction, 2)
            self.assertEqual(result[0]["subcategories"][0]["indices"], [1])
            self.assertEqual(result[-1]["name"], UNMATCHED)
            self.assertEqual(result[1], self.saved[1])

    def test_later_batch_uses_new_numbering_without_carrying_forward_membership(self):
        first = extend_topics(
            self.saved, response([3, 2, 0], addition(3)), "negative", 3
        )
        # Only the named taxonomy is persisted. Its first parent gained
        # a sibling, so the second parent's ID changes from 2 to 3.
        second = extend_topics(first[:-1], response([3, 2]), "negative", 2)
        delivery, billing = second
        self.assertEqual(delivery["subcategories"][0]["indices"], [])
        self.assertEqual(delivery["subcategories"][1]["indices"], [1])
        self.assertEqual(billing["subcategories"][0]["indices"], [0])
        self.assertEqual(first[1]["subcategories"][0]["indices"], [1])

    def test_invalid_extensions_are_rejected_without_partial_mutation(self):
        original = deepcopy(self.saved)
        for bad in (
            response([3]),
            response([1], addition(3)),
            response([2], addition(2)),
            response([4], addition(4)),
            response([3, 4], addition(3), addition(3, name="Other")),
            response([3], addition(3, name=" Wrong address ")),
            response([3], addition(3, parent="Support", name="No refund")),
            response([3], addition(3, parent=UNMATCHED)),
            response([3], addition(3, name=UNMATCHED)),
            response([3], addition(3) | {"action": " "}),
            response([3], addition(3) | {"description": "x" * 301}),
            response([3], addition(3) | {"indices": [0]}),
            response([3], {}),
            response([3], None),
            response([True]),
            response([-1]),
            response([1]) | {"categories": []},
            response([1]) | {"factors": [[0, "", 1]]},
            response([1]) | {"factors": [[1, "Text", 1]]},
            response([1]) | {"additions": None},
        ):
            with self.subTest(bad=bad), self.assertRaises(InsightAnalysisError):
                extend_topics(self.saved, bad, "negative", len(bad["factors"]))
            self.assertEqual(self.saved, original)

    def test_capacity_is_shared_by_the_existing_and_new_topics(self):
        full = [topic(f"Area {i}", f"Issue {i}") for i in range(10)]
        evidence = response([11], addition(11, "Area 1"))
        result = extend_topics(full, evidence, "negative", 1)
        self.assertEqual(result[1]["subcategories"][1]["indices"], [0])
        with self.assertRaises(InsightAnalysisError):
            extend_topics(full, response([11], addition(11)), "negative", 1)
        full = [topic("Delivery", *(f"Issue {i}" for i in range(30)))]
        with self.assertRaises(InsightAnalysisError):
            extend_topics(full, response([31], addition(31)), "negative", 1)
        result = extend_topics(full, response([30, 0]), "negative", 2)
        self.assertEqual(result[0]["subcategories"][-1]["indices"], [0])
        self.assertEqual(result[1]["name"], UNMATCHED)
