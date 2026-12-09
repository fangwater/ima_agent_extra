import unittest

from .historical_parenthetical_delta import DIAGNOSTIC, VERSION, decision
from .luna_digest_v2_router import bind_quote_to_page
from .test_luna_digest_v2_m4 import page
from .test_luna_digest_v2_m13 import _fact


class HistoricalParentheticalDeltaTests(unittest.TestCase):
    def prove(self, wording, quote=None, **overrides):
        row = _fact(
            quote or wording.rstrip("。"),
            subject="华东主流地区甲醇",
            metric="现货价格变化",
            statement="华东主流地区甲醇现货价格上涨23元/吨。",
            raw_value_text="23",
            value="23",
            unit="元/吨",
            measure_type="absolute_change",
            diagnostics=[DIAGNOSTIC],
        )
        row.update(overrides)
        source = page(1, wording)
        evidence = bind_quote_to_page(row["quote"], source)
        return decision(row, evidence, source, {1: source})

    def test_original_methanol_quote_and_trailing_unit_variant(self):
        for amount, position in (
            ("3628 元/吨（+23）", "before_delta"),
            ("3628（+23）元/吨", "after_delta"),
        ):
            with self.subTest(amount=amount):
                source = "华东主流地区甲醇现货价格" + amount
                proof = self.prove(source + "。", "价格" + amount)
                self.assertEqual(proof["rule_version"], VERSION)
                self.assertEqual(proof["source_span"], source)
                self.assertTrue(proof["evidence"]["bboxes"])
                self.assertEqual(proof["fields"], {})
                self.assertEqual(proof["parenthetical_delta_unit"], {
                    "level_text": "3628", "delta_text": "+23", "unit": "元/吨",
                    "unit_position": position,
                })

    def test_original_urea_exchange_symbol(self):
        proof = self.prove(
            "3.库存：UR厂内库存187.9万吨（+5.2），港口库存74.0万吨（-11.6），偏空；",
            "UR厂内库存187.9万吨（+5.2）",
            subject="尿素厂内库存", metric="库存变化",
            statement="尿素厂内库存增加5.2万吨。", raw_value_text="5.2", value="5.2", unit="万吨",
        )
        self.assertEqual(proof["parenthetical_delta_unit"]["delta_text"], "+5.2")

    def test_rejects_conflicting_unit_sign_owner_and_metadata(self):
        original = "华东主流地区甲醇现货价格3628 元/吨（+23）"
        cases = (
            {"unit": "元"},
            {"value": "-23"},
            {"raw_value_text": "-23"},
            {"statement": "华东主流地区甲醇现货价格下跌23元/吨。"},
            {"statement": "华东主流地区甲醇现货价格上涨22元/吨。"},
            {"statement": "华东主流地区甲醇现货价格上涨23元。"},
            {"subject": "华东主流地区纯苯"},
            {"comparison_kind": "dod", "comparison_basis_text": "较昨日"},
            {"period_text": "本周"},
            {"source_name": "隆众资讯", "source_role": "data_producer"},
            {"diagnostics": [DIAGNOSTIC, "decimal_differs_from_raw_value_text"]},
        )
        for overrides in cases:
            with self.subTest(overrides=overrides):
                self.assertIsNone(self.prove(original, **overrides))

    def test_rejects_unattached_uncertain_or_repeated_delta(self):
        original = "华东主流地区甲醇现货价格3628 元/吨（+23）"
        for wording in (
            "华东主流地区甲醇现货价格3628 元/吨，纯苯价格7100（+23）",
            "华东主流地区甲醇现货价格3628 元/吨（±23）",
            "如果供应收紧，" + original,
            original + "误差说明",
            original + "。" + original,
        ):
            with self.subTest(wording=wording):
                self.assertIsNone(self.prove(wording, "（+23）"))
        self.assertIsNone(self.prove(
            "港口库存142.1万吨（-3.97）", subject="港口", metric="焦炭库存变化",
            statement="港口焦炭库存减少3.97万吨。", raw_value_text="3.97", value="-3.97", unit="万吨",
        ))
