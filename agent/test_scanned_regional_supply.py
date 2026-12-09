import unittest

from .scanned_regional_supply import candidate
from .price_read_protection import UNPROVEN


class ScannedRegionalSupplyTest(unittest.TestCase):
    def setUp(self):
        self.base = {
            "topic_slot": "supply", "target_product": "白糖", "stance_type": "fundamental_driver",
            "assertion_role": "forecast_or_view", "attribution_kind": "author", "attribution_name": None,
            "metric_direction": "loose_or_build", "price_direction": "down", "price_implication": "bearish",
            "price_level": "middle", "review_status": "needs_code_repair", "diagnostics": [UNPROVEN],
            "quote": "海外供应前景偏宽", "statement": "海外白糖供应前景偏宽松。",
            "page_number": 1, "evidence": {"page_number": 1, "source_kind": "ocr_line"},
        }

    def test_only_recognizes_the_printed_regional_scope(self):
        self.assertTrue(candidate(self.base))
        for statement in (
            "国内白糖供应前景偏宽松。", "海外白糖供应偏宽松。", "海外白糖供应前景仍偏宽松。",
            "海外棕榈油供应前景偏宽松。", "海外白糖供应前景偏宽松，糖价下行。",
            "海外白糖供应前景偏紧。", "白糖海外白糖供应前景偏宽松。",
        ):
            with self.subTest(statement=statement):
                self.assertFalse(candidate({**self.base, "statement": statement}))

    def test_scope_never_supplies_a_person_horizon_or_a_direction(self):
        for update in (
            {"attribution_name": "曹剑兰"}, {"attribution_kind": "unknown"},
            {"horizon_text": "中期"}, {"metric_direction": "down"},
            {"condition_text": "配额政策不变"}, {"strategy_action": "short"},
        ):
            with self.subTest(update=update):
                self.assertFalse(candidate({**self.base, **update}))
