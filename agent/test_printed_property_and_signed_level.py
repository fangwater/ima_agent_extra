import unittest

from . import printed_negative_level_tokens as level
from . import printed_property_parallel_yoy as property_yoy


class PrintedFactFieldTests(unittest.TestCase):
    def test_parallel_yoy_requires_same_period_comparator_and_metric(self):
        printed = "1-9 月房地产开发投资同比−20.6%、新\n开工面积−24.9%、施工面积−12.8%、销售额−13.9%"
        row = {
            "subject": "房地产新开工面积", "metric": "同比变化",
            "quote": "新\n开工面积−24.9%", "statement": "1-9月房地产新开工面积同比下降24.9%。",
            "value": "-24.9", "raw_value_text": "−24.9%", "unit": "%", "period_text": "1-9月",
            "asof": None, "kind": "observed", "measure_type": "relative_change", "comparison_kind": "yoy",
            "comparison_basis_text": "同比", "review_status": "needs_code_repair",
            "diagnostics": [property_yoy.DIAGNOSTIC],
            "evidence": {"source_kind": "native_block", "matched_text": f"宏观层面，{printed}；基建投资同比−4.2%。"},
        }
        self.assertEqual(property_yoy.decide(row)[0], printed)
        for wrong in (printed.replace("同比", "环比"), printed.replace("1-9", "1-8"),
                      printed.replace("−24.9%", "−24.8%"), "预计" + printed):
            with self.subTest(wrong=wrong):
                row["evidence"]["matched_text"] = wrong
                self.assertIsNone(property_yoy.decide(row))

    def test_signed_level_requires_exact_negative_scalar_and_unit(self):
        row = {
            "subject": "巴西11月盘面榨利", "metric": "榨利", "quote": "巴西11 月盘面榨利-303 元/吨",
            "statement": "巴西11月盘面榨利为-303元/吨。", "value": "-303", "raw_value_text": "303",
            "unit": "元/吨", "period_text": "11月", "asof": None, "kind": "observed",
            "measure_type": "level", "comparison_kind": "unknown", "comparison_basis_text": None,
            "review_status": "needs_code_repair", "diagnostics": [level.DIAGNOSTIC],
            "evidence": {"source_kind": "native_block"},
        }
        self.assertTrue(level.plausible(row))
        for wrong in ("巴西11月盘面榨利303元/吨", "巴西11月盘面榨利约-303元/吨",
                      "巴西11月盘面榨利-303美元/吨", "巴西11月盘面榨利-303元/吨至-288元/吨"):
            with self.subTest(wrong=wrong):
                self.assertFalse(level.plausible({**row, "quote": wrong}))
