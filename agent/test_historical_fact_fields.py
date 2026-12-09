import unittest

from .historical_fact_fields import VERSION, decision
from .luna_digest_v2_contract import project_page_extraction
from .test_luna_digest_v2_m4 import page
from .test_luna_digest_v2_m13 import _fact


class HistoricalFactFieldsTests(unittest.TestCase):
    def proof(self, raw, text, diagnostic):
        source = page(1, text)
        projected, = project_page_extraction({"facts": [raw]}, source, "b" * 64)["facts"]
        found = decision({**raw, "diagnostics": [diagnostic]}, projected["evidence"], source, {1: source})
        if found:
            self.assertEqual(found["rule_version"], VERSION)
            self.assertTrue(found["evidence"]["bboxes"])
            repaired, = project_page_extraction(
                {"facts": [{**raw, **found["fields"]}]}, source, "b" * 64,
            )["facts"]
            self.assertFalse(set(repaired["diagnostics"]) - set(found["diagnostic_overrides"]))
            self.assertEqual(repaired["evidence"]["bboxes"], projected["evidence"]["bboxes"])
        return found

    def test_previous_working_day_sign_and_unit_are_literal(self):
        quote = "较上一工作日下调6元/吨"
        raw = _fact(quote, subject="石油焦", metric="石油焦均价变化",
                    statement="石油焦均价较上一工作日下调6元/吨。", raw_value_text="6",
                    value="-6", unit="元/吨", measure_type="absolute_change",
                    comparison_kind="dod", comparison_basis_text="较上一工作日")
        diag = "comparison_frequency_not_explicit"
        proof = self.proof(raw, "石油焦均价" + quote + "。", diag)
        self.assertEqual(proof["comparison_frequency"], {"kind": "dod", "reference": "较上一工作日"})
        self.assertEqual(proof["fields"], {})
        self.assertIsNone(self.proof(raw, "煅后焦均价" + quote + "。", diag))
        self.assertIsNone(self.proof(raw, "石油焦成交量" + quote + "。", diag))
        self.assertIsNone(self.proof({**raw, "value": "6"}, "石油焦均价" + quote + "。", diag))
        self.assertIsNone(self.proof({**raw, "comparison_basis_text": "较上一交易日"},
                                     "石油焦均价" + quote + "。", diag))
        self.assertIsNone(self.proof({**raw, "asof": "2024-12-03"}, "石油焦均价" + quote + "。", diag))

    def test_weekday_reference_does_not_infer_week_over_week(self):
        quote = "较上周四减少0.20万吨"
        raw = _fact(quote, subject="铝锭", metric="铝锭库存变化",
                    statement="铝锭库存较上周四减少0.20万吨。", raw_value_text="0.20",
                    value="-0.20", unit="万吨", measure_type="absolute_change", metric_category="inventory",
                    comparison_kind="wow", comparison_basis_text="较上周四")
        diag = "comparison_frequency_not_explicit"
        proof = self.proof(raw, "铝锭库存" + quote + "。", diag)
        self.assertEqual(proof["fields"], {"comparison_kind": "explicit_reference"})
        self.assertNotIn("comparison_frequency", proof)
        self.assertIsNone(self.proof(raw, "如果需求回升，铝锭库存" + quote + "。", diag))

    def test_current_level_can_coexist_with_unchanged_separate_comparison(self):
        quote = "玉米库存为120万吨，较上周增加2.50%。"
        raw = _fact(quote, subject="玉米", metric="玉米库存", metric_category="inventory",
                    value="120", raw_value_text="120", unit="万吨", measure_type="level",
                    comparison_kind="wow", comparison_basis_text="较上周")
        diag = "level_cannot_have_comparison_kind"
        proof = self.proof(raw, quote, diag)
        self.assertEqual(proof["fields"], {"comparison_kind": "unknown", "comparison_basis_text": None})
        self.assertIsNone(self.proof({**raw, "statement": quote.replace("2.50%", "2.40%")}, quote, diag))
        self.assertIsNone(self.proof({**raw, "statement": "玉米库存较上周增加120万吨。"}, quote, diag))
        self.assertIsNone(self.proof(raw, quote + quote, diag))

    def test_hyphenated_price_band_and_repeated_percent_unit(self):
        quote = "本周铅价低位反弹至16000‑16400元/吨"
        raw = _fact(quote, subject="铅", metric="本周铅价", unit="元/吨",
                    value=None, raw_value_text="16000‑16400", measure_type="range", period_text="本周",
                    statement="本周铅价反弹至16000至16400元/吨。")
        diag = "range_requires_bound_endpoints"
        proof = self.proof(raw, quote + "。", diag)
        self.assertEqual(proof["interval"], {
            "lower": "16000", "upper": "16400", "unit": "元/吨",
            "lower_inclusive": None, "upper_inclusive": None,
        })
        self.assertEqual(proof["fields"], {})
        self.assertIsNone(self.proof({**raw, "period_text": "上周"}, quote + "。", diag))
        self.assertIsNone(self.proof(raw, "若需求回升，" + quote + "。", diag))
        q = "聚酯负荷回升至75.94%-79.7%"
        rate = _fact(q, subject="聚酯", metric="负荷", unit="%", metric_category="operating_rate",
                     value=None, raw_value_text="75.94%-79.7%", measure_type="range")
        self.assertEqual(self.proof(rate, q + "。", diag)["interval"]["upper"], "79.7")
        alternatives = q.replace("-", "或")
        self.assertIsNone(self.proof({**rate, "quote": alternatives, "statement": alternatives,
                                      "raw_value_text": "75.94%或79.7%"}, alternatives + "。", diag))
