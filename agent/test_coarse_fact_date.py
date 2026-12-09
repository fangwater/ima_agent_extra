import unittest

from .coarse_fact_date import DIAGNOSTIC, decision
from .luna_digest_v2_router import bind_quote_to_page


class CoarseFactDateTest(unittest.TestCase):
    def resolve(self, source, quote, **overrides):
        page = {"page_number": 3, "blocks": [{"id": "a", "bbox": [.1, .2, .9, .4], "text": source}]}
        row = {"quote": quote, "page_number": 3, "diagnostics": [DIAGNOSTIC],
               "review_status": "needs_code_repair", "kind": "observed", "measure_type": "level",
               "metric": "中国液化气月度产量", "subject": "中国液化气",
               "unit": "万吨", "raw_value_text": "420", "value": "420", "period_text": "截至2026年11月",
               "statement": "截至2026年11月，中国液化气月度产量为420万吨。", "asof": "2026-11", **overrides}
        return decision(row, bind_quote_to_page(quote, page), page)

    def test_printed_month_and_year_keep_their_precision(self):
        q = "中国液化气月度产量为420 万吨"
        month = self.resolve("截至2026 年11 月，" + q + "，环比上月+0 万吨。", q)
        self.assertEqual(month["fields"], {"asof": None})
        self.assertEqual(month["retained_period"], "截至2026年11月")
        annual = "中国年度液化气出口量为115.48万吨"
        self.assertIsNotNone(self.resolve("截至2025 年，" + annual + "。", annual, metric="中国年度液化气出口量",
                                          raw_value_text="115.48", value="115.48", statement=annual,
                                          period_text="截至2025年", asof="2025"))

    def test_refuses_another_date_estimate_mismatched_unit_or_other_entity(self):
        q = "中国液化气月度产量为420万吨"
        for source, edits in [
            ("截至2026年11月30日，" + q + "。", {}),
            ("截至2026年10月，" + q + "。", {}),
            ("据预测，截至2026年11月，" + q + "。", {}),
            ("截至2026年11月，原油价格上涨。" + q + "。", {}),
            ("截至2026年11月，" + q + "。", {"subject": "原油"}),
            ("截至2026年11月，" + q + "。", {"asof": "2026-11-30"}),
            ("截至2026年11月，" + q + "。", {"unit": "吨"}),
            ("截至2026年11月，" + q + "以上。", {}),
        ]:
            with self.subTest(source=source, edits=edits):
                self.assertIsNone(self.resolve(source, q, **edits))
