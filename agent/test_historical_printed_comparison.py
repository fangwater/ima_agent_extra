import unittest

from .historical_printed_comparison import DIAGNOSTIC, VERSION, analyze
from .luna_digest_v2_contract import project_page_extraction
from .luna_digest_v2_router import bind_quote_to_page
from .test_luna_digest_v2_m4 import page
from .test_luna_digest_v2_m13 import _fact


class HistoricalPrintedComparisonTests(unittest.TestCase):
    def prove(self, text, quote, **overrides):
        row = _fact(
            quote,
            subject="纯碱", metric="产量变化", metric_category="production",
            statement="本周纯碱产量环比增加0.59万吨。", raw_value_text="0.59", value="0.59",
            unit="万吨", measure_type="absolute_change", comparison_kind="wow",
            comparison_basis_text="环比", period_text="本周",
        )
        row.update(overrides)
        source = page(1, text)
        evidence = bind_quote_to_page(quote, source)
        reason, proof = analyze({**row, "diagnostics": [DIAGNOSTIC]}, evidence, source, {1: source})
        if proof:
            proposed = {**row, **proof["fields"]}
            projected, = project_page_extraction({"facts": [proposed]}, source, "a" * 64)["facts"]
            self.assertEqual(projected["diagnostics"], [])
            self.assertEqual(projected["evidence"]["bboxes"], proof["evidence"]["bboxes"])
            self.assertEqual(proof["rule_version"], VERSION)
        return reason, proof

    def test_actual_crown_linked_level_and_generic_comparison(self):
        text = "纯碱本周产量70.83 万吨，环比增加0.59 万吨。"
        reason, proof = self.prove(text, "环比增加0.59 万吨")
        self.assertEqual(reason, "proved")
        self.assertEqual(proof["fields"], {
            "comparison_kind": "explicit_reference",
            "comparison_basis_text": "环比",
            "quote": text.rstrip("。"),
        })

    def test_prior_period_wording_is_literal(self):
        for phrase in ("较上期", "环比上期", "环比较上期"):
            with self.subTest(phrase=phrase):
                quote = phrase + "增加0.59万吨"
                reason, proof = self.prove(
                    "本周纯碱产量" + quote + "。", quote,
                    statement="本周纯碱产量" + quote + "。", comparison_basis_text=None,
                )
                self.assertEqual(reason, "proved")
                self.assertEqual(proof["fields"]["comparison_basis_text"], phrase)

    def test_actual_prior_period_with_observation_date_and_attribution(self):
        quote = "环比上期减少0.9 万吨"
        text = "据隆众资讯统计，截至2026 年11 月15 日，青岛地区天胶保税和一般贸易合计库存量53.85 万吨，" + quote
        fields = {
            "subject": "青岛地区天胶保税和一般贸易合计库存",
            "metric": "库存变化", "metric_category": "inventory",
            "statement": "青岛地区天胶保税和一般贸易合计库存环比上期减少0.9万吨。",
            "raw_value_text": "0.9", "value": "-0.9", "comparison_basis_text": "环比上期",
            "period_text": "截至2026年11月15日", "asof": "2026-11-15",
            "source_name": "隆众资讯", "source_role": "data_producer",
        }
        reason, proof = self.prove(text + "，降幅1.65%。", quote, **fields)
        self.assertEqual(reason, "proved")
        self.assertEqual(proof["fields"]["quote"], text)
        self.assertEqual(proof["fields"]["comparison_basis_text"], "环比上期")
        fields["source_name"] = "钢联"
        self.assertIsNone(self.prove(text + "，降幅1.65%。", quote, **fields)[1])

    def test_frequency_in_metric_is_also_removed(self):
        quote = "环比增加0.59万吨"
        reason, proof = self.prove(
            "周五纯碱产量" + quote + "。", quote,
            period_text="周五", metric="产量周度变化", statement="周五纯碱产量" + quote + "。",
        )
        self.assertEqual(reason, "proved")
        self.assertEqual(proof["fields"]["metric"], "产量变化")

    def test_rejects_precise_reference_and_unrelated_comma_level(self):
        quote = "环比增加0.59万吨"
        for text in (
            "本周纯碱产量周" + quote + "。",
            "本周纯碱产量70.83万吨，较上周" + quote + "。",
            "预计本周纯碱产量70.83万吨，" + quote + "。",
            "本周纯碱产量70.83万吨，玻璃产量" + quote + "。",
            "纯碱产量70.83万吨，" + quote + "。",
            "本周纯碱库存70.83万吨，" + quote + "。",
        ):
            with self.subTest(text=text):
                self.assertIsNone(self.prove(text, quote)[1])

    def test_rejects_missing_unit_direction_and_ambiguous_rate(self):
        for quote in ("环比增加0.59", "环比0.59万吨", "变动0.59万吨"):
            with self.subTest(quote=quote):
                self.assertIsNone(self.prove("本周纯碱产量" + quote + "。", quote)[1])
        quote = "环比下降0.59%"
        reason, proof = self.prove(
            "本周纯碱开工率70.83%，" + quote + "。", quote,
            metric="开工率变化", unit="%", value="-0.59", measure_type="relative_change",
            statement="本周纯碱开工率" + quote + "。",
        )
        self.assertEqual(reason, "rate_percent_could_be_percentage_points")
        self.assertIsNone(proof)
