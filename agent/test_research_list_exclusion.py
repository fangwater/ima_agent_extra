from copy import deepcopy
import unittest

from .luna_digest_v2_router import bind_quote_to_page
from .research_list_exclusion import decision


class ResearchListExclusionTests(unittest.TestCase):
    def setUp(self):
        rows = [
            "中信期货国际化研究系列报告",
            "20260709 Delayed Imports Recovery Expectation Strengthens Methanol Price 进口恢复预期放缓支撑甲醇价格",
            "20260708 Heavy Maintenance Lifts Benzene Prices 高检修支撑纯苯价格",
            "20260609 Inventory Decline Expectation Strengthens Methanol Price 去库预期支撑甲醇价格",
        ]
        self.page = {"page_number": 12, "blocks": [
            {"id": f"b{i}", "bbox": [.1, .20 + i*.02, .8, .21 + i*.02], "text": t}
            for i, t in enumerate(rows)]}
        self.row = {"quote": "去库预期支撑甲醇价格", "page_number": 12,
                    "review_status": "needs_code_repair", "diagnostics": ["non_price_topic_cannot_assert_price_direction"]}
        self.row["evidence"] = bind_quote_to_page(self.row["quote"], self.page)

    def test_single_reference_in_bilingual_list(self):
        got = decision(self.row, self.row["evidence"], self.page, {12: self.page})
        self.assertEqual(got["entry"]["entry_date"], "20260609")
        self.assertEqual(got["entry"]["entry_block_ids"], ["b3"])
        self.assertEqual(got["list_heading"]["id"], "b0")

    def test_body_repeat_or_missing_list_title_remains_pending(self):
        page = deepcopy(self.page)
        page["blocks"].append({"id": "b4", "bbox": [.1, .5, .8, .52], "text": self.row["quote"]})
        self.assertIsNone(decision(self.row, self.row["evidence"], page, {12: page}))
        page["blocks"] = page["blocks"][1:-1]
        self.assertIsNone(decision(self.row, self.row["evidence"], page, {12: page}))
