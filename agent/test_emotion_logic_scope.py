"""Keep a daily outlook's sentiment statement separate from its other labelled views."""
import unittest

import pymupdf

from . import emotion_logic_scope as mood
from .luna_digest_v2_labels import compute_view_score
from .luna_digest_v2_router import bind_quote_to_page
from .test_luna_digest_v2_m4 import view
from .test_market_side_attribution import _page


class EmotionLogicScopeTest(unittest.TestCase):
    def setUp(self):
        self.doc = pymupdf.open()
        self.addCleanup(self.doc.close)
        self.product = "碳酸锂"
        cover = self.doc.new_page()
        _page(cover, [(40, 80, "碳酸锂期货早报"), (40, 140, "2026年1月5日"), (40, 200, "测试研究所胡毓秀")])
        self.doc.new_page()
        self.page = self.doc.new_page()
        self.quote = "主要逻辑：供需紧平衡下，消息面引发的情绪震荡。"
        self.meta = _page(self.page, [
            (40, 80, "每日观点"), (44, 140, "利多：进口量下行。"), (44, 200, "利空：供给高位。"),
            (44, 260, self.quote), (44, 320, "主要风险点：停产风险。"),
        ])
        self.meta["page_number"] = 3
        self.row = view(
            subject="碳酸锂价格", quote=self.quote, statement="供需处于紧平衡，消息面可能引发情绪波动。",
            target_product=self.product, strategy_action="none", horizon_bucket="unspecified",
            price_implication="two_sided", direction="range", price_direction="range", conviction="hedged",
        )
        self.row.update(evidence=bind_quote_to_page(self.quote, self.meta), review_status="code_validated",
                        item_type="view", page_number=3, diagnostics=[], horizon_text=None,
                        entry_zone=None, target_zone=None, stop_loss=None)

    def proof(self, **overrides):
        return mood.prove({**self.row, **overrides}, self.meta, self.page, [self.product], "f" * 64)

    def test_clears_price_scope_and_only_removes_a_demonstrably_added_modal(self):
        self.row["statement"] = "供需处于紧平衡，消息面可能引发情绪震荡。"
        proof = self.proof()
        self.assertIsNotNone(proof)
        result = mood.correct(self.row, proof)
        self.assertEqual(result["review_status"], "review_required")
        self.assertEqual(result["statement"], "供需紧平衡下，消息面引发的情绪震荡。")
        self.assertEqual(result["quote"], self.quote)
        self.assertEqual(result["attribution_kind"], "author")
        self.assertEqual(result["price_implication"], "unknown")
        self.assertIsNone(compute_view_score(result)[0])
        extra = {**self.row, "statement": "供需紧平衡，短期价格震荡。"}
        held = mood.correct(extra, self.proof(statement=extra["statement"]))
        self.assertEqual(held["review_status"], "needs_code_repair")
        self.assertEqual(held["statement"], extra["statement"])
        self.assertEqual(held["code_repairs"][-1]["unproved_fields"], ["statement"])

    def test_keep_price_forecast_and_mismatched_speaker_or_section(self):
        for overrides in (
            {"quote": "供需紧平衡下，价格随市场情绪震荡。"}, {"attribution_name": "另一研究所"},
            {"target_product": "工业硅"}, {"review_status": "verified"}, {"attribution_kind": "cited_source"},
        ):
            self.assertIsNone(self.proof(**overrides))
        self.page.insert_text((320, 260), "短期价格或维持震荡。", fontname="china-s")
        self.assertIsNone(self.proof())

    def test_rejects_nontext_overlay_even_with_unchanged_native_glyphs(self):
        self.page.draw_rect((350, 237, 391, 264), color=(0, 0, 0))
        self.assertIsNone(self.proof())
