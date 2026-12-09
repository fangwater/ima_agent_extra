import unittest

from .luna_digest_v2_router import bind_quote_to_page
from .printed_percent_return import DIAGNOSTIC, decision


class PrintedPercentReturnTest(unittest.TestCase):
    def resolve(self, quote, source=None, **changes):
        page = {"page_number": 2, "blocks": [{"id": "p2-b9", "bbox": [.1, .1, .9, .4],
                                             "text": source or (quote + "。")}]}
        row = {"page_number": 2, "review_status": "needs_code_repair", "diagnostics": [DIAGNOSTIC],
               "kind": "observed", "measure_type": "relative_change", "metric_category": "price", "unit": "%",
               "subject": "中证500股指", "metric": "中证500股指期货主力合约涨跌幅",
               "statement": "中证500股指期货主力合约上涨4.85%。", "value": "4.85%", "raw_value_text": "4.85%",
               "quote": quote, **changes}
        return decision(row, bind_quote_to_page(quote, page), page)

    def test_preserves_percent_points_as_printed_and_sign(self):
        result = self.resolve("中证500 股指期货（IC）主力合约涨4.85%")
        self.assertEqual(result["fields"], {"value": "4.85"})
        result = self.resolve("豆粕期货−1.62%", subject="豆粕", metric="豆粕期货跌幅",
                              statement="豆粕期货下跌1.62%。", value="-1.62%", raw_value_text="1.62%")
        self.assertEqual(result["fields"], {"value": "-1.62"})

    def test_rejects_unproved_type_scope_boundaries_precision_and_sign(self):
        q = "中证500股指期货（IC）主力合约涨4.85%"
        for quote, source, changes in [
            (q.replace("IC", "IM"), None, {}), (q, None, {"value": "-4.85%"}),
            (q, None, {"value": "0.0485%"}), (q, None, {"value": "4.85"}),
            (q, None, {"raw_value_text": "4.8%"}), (q, None, {"unit": "个百分点"}),
            (q, None, {"statement": "中证1000股指期货主力合约上涨4.85%。"}),
            (q.replace("涨4", "涨超4"), None, {}), (q, q + "以上。", {}),
            (q, "假设：" + q + "。", {}), (q, q + "。" + q + "。", {}),
            ("铜+1.25%", "精铜+1.25%。", {"subject": "铜", "value": "1.25%", "raw_value_text": "1.25%",
                                          "metric": "铜涨幅", "statement": "铜上涨1.25%。"}),
        ]:
            with self.subTest(quote=quote, source=source, changes=changes):
                self.assertIsNone(self.resolve(quote, source, **changes))
