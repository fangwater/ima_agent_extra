import unittest

from . import printed_percentage_intervals as rule
from .historical_percentage_change import text


class PrintedPercentageIntervalTests(unittest.TestCase):
    def setUp(self):
        self.source = text("3） 10 月美联储议息会议以10：2 投票结果将联邦基金利率目标区间维持在3.75%至4%不变。")
        self.statement = text("10月美联储议息会议以10：2投票结果维持联邦基金利率目标区间在3.75%至4%不变。")
        self.row = {
            "subject": "美联储联邦基金利率目标区间", "metric": "利率区间",
            "quote": self.source[2:-1], "statement": self.statement,
            "review_status": "needs_code_repair", "diagnostics": [rule.DIAGNOSTIC],
            "kind": "observed", "measure_type": "range", "unit": "%", "raw_value_text": "3.75%至4%",
            "value": None, "comparison_kind": "unknown", "comparison_basis_text": None,
            "evidence": {"source_kind": "native_block"},
        }

    def test_literal_policy_rate_after_vote(self):
        self.assertTrue(rule.plausible(self.row))
        proof = rule._candidate(self.row, self.source, self.statement, (2, len(self.source) - 1))
        self.assertTrue(proof[0].endswith("联邦基金利率目标区间维持在"))

    def test_reject_forecast_wrong_policy_and_incomplete_range(self):
        for altered in ("预计美联储将联邦基金利率目标区间维持在3.75%至4%",
                        "若美联储将联邦基金利率目标区间维持在3.75%至4%",
                        "欧洲央行将联邦基金利率目标区间维持在3.75%至4%",
                        self.source.replace("至4%", "至4.5%")):
            with self.subTest(altered=altered):
                self.assertIsNone(rule._candidate(self.row, altered, self.statement, (0, len(altered))))
        lower = self.source.index("3.75%")
        self.assertIsNone(rule._candidate(self.row, self.source, self.statement, (0, lower + 5)))
