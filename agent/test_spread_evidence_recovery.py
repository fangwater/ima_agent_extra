import unittest

import pymupdf

from .historical_spread_evidence_revision import _edition_date
from .luna_digest_v2_contract import project_page_extraction
from .spread_evidence_projection import project_candidate
from .spread_evidence_recovery import DIAGNOSTIC, recovery, supported_strategy
from .test_luna_digest_v2_m4 import page, view


class SpreadEvidenceRecoveryTests(unittest.TestCase):
    def project(self, source, quote, statement, **overrides):
        native = page(1, source)
        row = view(**{
            "quote": quote, "statement": statement, "topic_slot": "basis_spread",
            "subject": "跨期价差", "target_product": "纯碱", "price_direction": None,
            "direction": "unknown", "metric_direction": "unknown",
            "price_implication": "unknown", "strategy_action": "spread",
            "stance_type": "trading_strategy", "long_leg": "纯碱05", "short_leg": "纯碱01",
            **overrides,
        })
        row = project_page_extraction({"views": [row]}, native, "a" * 64)["views"][0]
        return row, native

    def patch(self, row, native, **kwargs):
        return recovery(row, row["evidence"], native, [DIAGNOSTIC], **kwargs)

    def test_same_cell_product_and_explicit_month_direction(self):
        quote = "空01 多05 套利"
        row, native = self.project("◆纯碱：\n" + quote, quote, "纯碱做空01、做多05套利。")
        self.assertEqual(row["diagnostics"], [DIAGNOSTIC])
        patch = self.patch(row, native)
        self.assertEqual(patch, {"long_leg": "05", "short_leg": "01"})
        self.assertTrue(supported_strategy({**row, **patch}, row["evidence"], native))
        self.assertFalse(supported_strategy({**row, "long_leg": "01", "short_leg": "05"}, row["evidence"], native))
        self.assertFalse(supported_strategy({**row, "long_leg": "SA2605", "short_leg": "SA2601"}, row["evidence"], native))

    def test_months_are_signed_and_instrument_scope_must_agree(self):
        quote = "2.套利：空11 月多12 月合约。"
        statement = "做空鸡蛋11月合约、做多12月合约。"
        row, native = self.project(quote, quote, statement, target_product="鸡蛋")
        self.assertFalse(self.patch(row, native))
        self.assertEqual(self.patch(row, native, report_products=["鸡蛋"]),
                         {"long_leg": "12月", "short_leg": "11月"})
        for wrong_statement in (
            "做多鸡蛋11月合约、做空12月合约。",
            "做空鸡蛋11月合约、做多13月合约。",
            "做空鸡蛋11月合约、做空12月合约。",
            "做空鸡蛋2511合约、做多2512合约。",
        ):
            with self.subTest(wrong_statement=wrong_statement):
                self.assertFalse(self.patch({**row, "statement": wrong_statement}, native, report_products=["鸡蛋"]))

        native["blocks"].insert(0, {"id": "instrument", "bbox": [0.1, 0.1, 0.9, 0.2], "text": "苹果：短期观点"})
        self.assertFalse(self.patch(row, native, report_products=["鸡蛋"]))

    def test_weighted_formula_is_signed_and_keeps_source_coefficient(self):
        quote = "逢低多PP2609-3*MA2609跨品种价差"
        source = "单边：无\n跨期：无\n跨品种：" + quote
        row, native = self.project(
            source, quote, "建议逢低做多PP2609－3×MA2609跨品种价差。",
            target_product="聚丙烯/甲醇", long_leg="PP2609", short_leg="MA2609",
        )
        self.assertEqual(row["diagnostics"], [DIAGNOSTIC])
        self.assertEqual(self.patch(row, native), {"short_leg": "3*MA2609"})
        self.assertFalse(self.patch({**row, "statement": row["statement"].replace("－3×", "－2×")}, native))
        self.assertFalse(self.patch({**row, "condition_text": "跌破2000"}, native))

        quote = "逢高空PP2609-3*MA2609跨品种价差"
        row, native = self.project(quote, quote, quote, target_product="聚丙烯/甲醇")
        self.assertEqual(self.patch(row, native), {"long_leg": "3*MA2609", "short_leg": "PP2609"})

    def test_outlook_clears_trade_fields_with_unchanged_comparison(self):
        quote = "LP 价差预计走扩。"
        source = "PP震荡偏弱，关注6900-7200，" + quote + "重点关注：需求情况"
        row, native = self.project(
            source, quote, "聚乙烯与聚丙烯价差预计走扩。",
            target_product="聚乙烯/聚丙烯", stance_type="fundamental_driver", strategy_action="none",
            long_leg="L", short_leg="PP",
        )
        self.assertEqual(row["diagnostics"], [DIAGNOSTIC])
        self.assertEqual(self.patch(row, native), {"long_leg": None, "short_leg": None})
        self.assertFalse(self.patch({**row, "statement": "玻璃与纯碱价差预计走扩。"}, native))

    def test_truncated_trade_quotation_or_chart_does_not_establish_legs(self):
        quote = "空11月多12月合约"
        for source in (
            "若触及预期价差，" + quote,
            quote + "组合达到目标价位，建议获利平仓。",
            "图11：" + quote,
        ):
            with self.subTest(source=source):
                row, native = self.project(source, quote, quote, target_product="鸡蛋")
                self.assertFalse(self.patch(row, native, report_products=["鸡蛋"]))
        quote = "LP价差预计走阔"
        row, native = self.project(
            quote + "，建议买入L合约、卖出PP合约。",
            quote, quote, stance_type="fundamental_driver", strategy_action="none",
        )
        self.assertFalse(self.patch(row, native))

    def test_relative_maturity_and_ocr_refusal(self):
        quote = "月间套利以多近空远为主。"
        row, native = self.project(quote, quote, "月间套利以做多近月、做空远月为主。", target_product="苹果")
        self.assertEqual(self.patch(row, native, report_products=["苹果"]),
                         {"long_leg": "近月苹果", "short_leg": "远月苹果"})
        row["evidence"]["source_kind"] = "ocr_adjacent_lines"
        self.assertFalse(self.patch(row, native, report_products=["苹果"]))

    def test_physical_projection_waits_for_review_and_neutralizes_outright_price(self):
        quote = "LP价差预计走阔。"
        row, _ = self.project(
            quote, quote, quote, target_product="聚丙烯", subject="LP价差",
            stance_type="fundamental_driver", strategy_action="none", long_leg="L", short_leg="PP",
            price_implication="bullish", horizon_bucket="unspecified",
        )
        with pymupdf.open() as doc:
            physical = doc.new_page()
            physical.insert_text((45, 80), quote, fontname="china-s", fontsize=12)
            x0, y0, x1, y1, native_text, *_ = physical.get_text("blocks")[0]
            source = page(1, native_text.strip())
            width, height = physical.rect.width, physical.rect.height
            source["blocks"][0]["bbox"] = [x0 / width, y0 / height, x1 / width, y1 / height]
            row = {**row, "evidence": {**row["evidence"], "bboxes": [source["blocks"][0]["bbox"]]}}
            revised, proof = project_candidate(row, source, physical, "a" * 64, {})
            self.assertEqual(revised["review_status"], "review_required")
            self.assertEqual(revised["diagnostics"], [])
            self.assertEqual(revised["price_implication"], "unknown")
            self.assertEqual((revised["long_leg"], revised["short_leg"]), (None, None))
            self.assertEqual(revised["evidence"], row["evidence"])
            self.assertIn("source_proof", proof)
            held, _ = project_candidate({**row, "driver_tags": ["产能扩张"]}, source, physical, "a" * 64, {})
            self.assertEqual(held["review_status"], "needs_code_repair")
            self.assertEqual(held["diagnostics"], ["spread_source_context_unproved"])
            self.assertIsNone(held["long_leg"])
            self.assertIsNone(project_candidate({**row, "subject": "纯碱"}, source, physical, "a" * 64, {}))
            missing = {**source, "blocks": [{**source["blocks"][0], "bbox": [.1, .2, .3, .4]}]}
            self.assertIsNone(project_candidate(row, missing, physical, "a" * 64, {}))

    def test_standalone_masthead_date_requires_geometric_binding_and_catalog_match(self):
        with pymupdf.open() as doc:
            cover = doc.new_page()
            cover.insert_text((120, 80), "期货市场交易指引", fontname="china-s", fontsize=20)
            cover.insert_text((120, 100), "2025 年09 月04 日", fontname="china-s", fontsize=12)
            proof = _edition_date(cover, cover, "2025-09-04")
            self.assertEqual(proof["cover_issue_date"], "2025-09-04")
            self.assertEqual(len(proof["cover_masthead"]), 1)
            self.assertIsNone(_edition_date(cover, cover, "2025-09-05"))
