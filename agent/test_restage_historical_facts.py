import unittest

from .restage_historical_facts import ordered_revisions


class RestageHistoricalFactsTest(unittest.TestCase):
    def test_unordered_linear_chain(self):
        first = {"parent_run": "a", "child_run": "b"}
        second = {"parent_run": "b", "child_run": "c"}
        self.assertEqual(ordered_revisions([second, first]), [first, second])

    def test_ambiguous_or_disconnected_chains(self):
        for edges in ([("a", "b"), ("a", "c")], [("a", "b"), ("c", "b")],
                      [("a", "b"), ("a", "b")], [("a", "b"), ("b", "a")],
                      [("a", "b"), ("c", "d")], [("a", "b"), ("c", "d"), ("d", "c")]):
            with self.subTest(edges=edges), self.assertRaises(ValueError):
                ordered_revisions([{"parent_run": p, "child_run": c} for p, c in edges])
