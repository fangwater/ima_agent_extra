import unittest

from .luna_digest_v2_router import bind_quote_to_page
from .printed_quantity_percentage import DIAGNOSTIC, decision


class PrintedQuantityPercentageTest(unittest.TestCase):
    def bind(self, source=None, **changes):
        literal = "本周，五大钢材品种供应806.92万吨，周环比降幅0.6%；总库存1304.41万吨，周环比降幅2.0%。"
        row = {
            "item_id": "inventory", "page_number": 1, "kind": "observed", "subject": "钢材",
            "canonical_product": "钢材", "metric": "五大钢材品种总库存周环比变化",
            "metric_category": "inventory", "measure_type": "rate_change", "unit": "%",
            "value": "-2.0", "raw_value_text": "2.0%", "comparison_kind": "wow",
            "comparison_basis_text": "周环比", "period_text": "本周",
            "review_status": "needs_code_repair", "diagnostics": [DIAGNOSTIC],
            "quote": "总库存1304.41万吨，周环比降幅2.0%",
            "statement": "本周五大钢材品种总库存周环比下降2.0%。",
            **changes,
        }
        page = {"page_number": 1, "blocks": [{"text": literal if source is None else source,
                                            "bbox": [.1, .1, .8, .2], "id": "p1-b1"}]}
        row["evidence"] = bind_quote_to_page(row["quote"], page)
        return row, row["evidence"], page

    def test_level_and_reported_relative_change_are_distinct(self):
        proof = decision(*self.bind())
        self.assertIsNotNone(proof)
        self.assertEqual(proof["fields"], {"measure_type": "relative_change"})
        self.assertEqual(proof["quantity_level"], "1304.41万吨")
        self.assertEqual(proof["printed_comparator"], "周环比")
        self.assertEqual(proof["printed_percentage"], "2.0")
        self.assertEqual(proof["printed_direction"], "降幅")

    def test_quantity_owner_comparator_and_direction_must_agree(self):
        mutations = [
            {"subject": "铁矿石"}, {"value": "2.0"}, {"raw_value_text": "+2.0%"},
            {"comparison_basis_text": "环比"}, {"comparison_kind": "mom"},
            {"statement": "本周五大钢材品种总库存周环比增加2.0%。"},
            {"metric": "五大钢材品种产能利用率周环比变化"},
            {"source": "本周，铁矿石供应806.92万吨；总库存1304.41万吨，周环比降幅2.0%。"},
            {"source": "本周，五大钢材品种供应806.92万吨。总库存1304.41万吨，周环比降幅2.0%。"},
            {"source": "预计本周，五大钢材品种供应806.92万吨；总库存1304.41万吨，周环比降幅2.0%。"},
            {"source": "本周，五大钢材品种供应806.92万吨；总库存1304.41万吨，周环比降幅2.0个百分点。",
             "quote": "总库存1304.41万吨，周环比降幅2.0个百分点"},
            {"source": "本周，五大钢材品种供应806.92万吨；总库存占比42%，周环比降幅2.0%。",
             "quote": "总库存占比42%，周环比降幅2.0%"},
        ]
        for changes in mutations:
            with self.subTest(changes=changes):
                self.assertIsNone(decision(*self.bind(**changes)))
