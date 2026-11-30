import copy
import unittest

from agent.luna_digest_semantic_questions import questions


class SemanticQuestionTests(unittest.TestCase):
    def test_unstated_valuation_basis_routes_question_without_rewriting_or_verdict(self):
        candidate = {"claims": [{"id": "c", "valuation": "high", "valuation_benchmark": None,
            "statement": "Inventories support oil prices at high levels.",
            "field_evidence": {"valuation": ["e"]}}]}
        before = copy.deepcopy(candidate)
        result = questions(candidate)
        self.assertEqual(result[0]["field"], "valuation")
        self.assertEqual(result[0]["evidence_ids"], ["e"])
        self.assertEqual(result[0]["semantic_status"], "pending")
        self.assertFalse(result[0]["automatic_rewrite"])
        self.assertEqual(candidate, before)

    def test_unknown_valuation_or_declared_benchmark_does_not_trigger(self):
        self.assertEqual(questions({"claims": [{"id": "a", "valuation": None},
            {"id": "b", "valuation": "unknown"},
            {"id": "c", "valuation": "low", "valuation_benchmark": "historical average"}]}), [])


if __name__ == "__main__":
    unittest.main()
