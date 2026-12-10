from types import SimpleNamespace
import unittest
from unittest.mock import patch

from . import native_cited_families_v3 as rules
from .test_native_market_prose_v2 import _row


def _cited(quote, name, target="原油", **overrides):
    return _row(quote, target=target, attribution_kind="cited_source",
                attribution_name=name, page_number=1, **overrides)


class NativeCitedFamiliesTest(unittest.TestCase):
    def test_real_goldman_physical_surplus_keeps_cited_speaker(self):
        quote = ("高盛预测，2026年的石油供应过剩将从之前估计的每天170万桶增加到每天190万桶，"
                 "增长主要来自巴西、加拿大和圭亚那。")
        row = _cited(quote, "高盛", horizon_text="2026年")
        page = SimpleNamespace(number=0, get_text=lambda: quote)
        line = {"text": "高盛预测", "bbox": [.1, .2, .3, .22], "page_number": 1}
        with (patch.object(rules, "_proven_quote", return_value=row["evidence"]),
              patch.object(rules, "native_literal_lines", return_value=[line]),
              patch.object(rules, "_visible", return_value=[line])):
            status, proof = rules.analyze(row, {}, page)
        self.assertEqual(status, "source_bound_candidate")
        self.assertEqual(proof["speaker_proof"]["name"], "高盛")
        self.assertEqual(proof["speaker_proof"]["role"], "cited_source")
        self.assertEqual(proof["fields"]["metric_direction"], "loose_or_build")
        self.assertEqual(proof["fields"]["price_implication"], "unknown")
        self.assertIsNone(proof["fields"]["price_direction"])

    def test_real_iea_source_name_and_future_horizon_stay_literal(self):
        quote = "国际能源署（IEA）预计，明年全球原油供应将比需求高出近400万桶/日。"
        row = _cited(quote, "国际能源署（IEA）", horizon_text="明年")
        _, parsed = rules.surface(row)
        self.assertEqual(parsed["reporting_span"], "国际能源署（IEA）预计")
        self.assertEqual(parsed["period"], "明年")

    def test_report_label_and_named_all_caps_source_do_not_change_counterparty(self):
        quote = "Ø8月EIA预测，今年全球石油供应日均1.0536亿桶，需求日均1.0372亿桶，日均过剩量达164万桶，较上月的过剩量继续增加。"
        parsed = rules._read(quote, "原油", "EIA")
        self.assertEqual(parsed["speaker_span"], "EIA")
        self.assertEqual(parsed["reporting_span"], "8月EIA预测")
        self.assertEqual(parsed["metric_direction"], "loose_or_build")

    def test_unbound_or_distinct_roles_cannot_supply_an_outlook(self):
        cases = (
            ("预计供应过剩。数据来源：EIA", "EIA"),
            ("交易员预计原油供应过剩。", "交易员"),
            ("EIA预测石油供应过剩，因此我们认为原油价格将下跌。", "EIA"),
            ("EIA预测石油供应过剩，路透调查预计供需出现缺口。", "EIA"),
            ("EIA预测天然气供应过剩。", "EIA"),
            ("高盛预计原油供应过剩。", "EIA"),
            ("国泰君安期货周报预计原油供应过剩。", "国泰君安期货周报"),
        )
        for quote, name in cases:
            with self.subTest(quote=quote):
                self.assertIsNone(rules.surface(_cited(quote, name))[1])


if __name__ == "__main__":
    unittest.main()
