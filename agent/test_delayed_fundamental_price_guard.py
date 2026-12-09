"""Real-source regression and counterexamples for delayed balance claims."""
import json
from pathlib import Path
import unittest

from agent.cached_view_evidence import load_cached_view_pages
from agent.delayed_fundamental_price_guard import (
    VERSION, delayed_fundamental_price_binding, is_delayed_fundamental_price_candidate,
)
from agent.luna_digest_v2_router import bind_quote_to_page


_SOURCE = (Path(__file__).resolve().parent.parent / "data/agent_improvements/full-library-readiness"
           "/general-v9/bundles/v2-5c166fe3009b192a83a28dd457128b9e/bundle.json")


class DelayedFundamentalPriceTests(unittest.TestCase):
    def setUp(self):
        quote = "豆粕添加比例已处低位，需求减量的实质兑现仍需等待2027年二季度。"
        box = [0.1, 0.2, 0.8, 0.3]
        self.row = {"item_id": "fixture-view", "page_number": 3, "stance_type": "fundamental_driver",
                    "topic_slot": "demand", "price_implication": "bearish",
                    "assertion_role": "forecast_or_view", "attribution_kind": "author",
                    "target_product": "豆粕", "quote": quote, "statement": quote,
                    "evidence": {"source_kind": "native_block", "page_number": 3,
                                 "block_ids": ["p3-b1"], "bboxes": [box]}}
        self.page = {"page_number": 3, "blocks": [{"id": "p3-b1", "text": quote, "bbox": box}],
                     "ocr": {"lines": []}}

    def test_real_pdf_claim_is_bound_and_marked_pending(self):
        self.assertTrue(is_delayed_fundamental_price_candidate(self.row))
        proof = delayed_fundamental_price_binding(self.row, self.page)
        self.assertEqual(proof["rule_version"], VERSION)
        self.assertEqual(proof["block_ids"], self.row["evidence"]["block_ids"])
        self.assertEqual(proof["target_product"], "豆粕")

    def test_optional_archived_pdf_claim(self):
        if not _SOURCE.is_file():
            self.skipTest("Archived candidate bundle is not installed")
        bundle = json.loads(_SOURCE.read_text())
        row = next(v for v in bundle["views"] if v.get("subject") == "豆粕需求减量兑现时间")
        route = Path(bundle["view_recovery_projection"]["parent_bundle"]).parent / "route.json"
        if not route.is_file():
            self.skipTest("Archived route is not installed")
        page = load_cached_view_pages(route, bundle["pdf_sha256"], page_numbers={3})[3]
        self.assertEqual(delayed_fundamental_price_binding(row, page)["block_ids"],
                         row["evidence"]["block_ids"])

    def test_explicit_price_effect_is_not_flagged(self):
        row = {**self.row, "quote": "豆粕需求减量仍需等待2027年二季度兑现，但短期豆粕价格承压。",
               "statement": "豆粕需求减量仍需等待2027年二季度兑现，但短期豆粕价格承压。"}
        self.assertFalse(is_delayed_fundamental_price_candidate(row))
        self.assertIsNone(delayed_fundamental_price_binding(row, self.page))

    def test_negative_and_source_counterexamples(self):
        for changed in (
            {"price_implication": "unknown"},
            {"topic_slot": "inventory"},
            {"attribution_kind": "cited_source"},
            {"statement": "2027年二季度豆粕价格下跌。"},
            {"quote": "豆粕需求减量已兑现。"},
        ):
            with self.subTest(changed=changed):
                self.assertFalse(is_delayed_fundamental_price_candidate({**self.row, **changed}))
        self.assertIsNone(delayed_fundamental_price_binding({**self.row, "page_number": 4}, self.page))
        evidence = {**self.row["evidence"], "block_ids": ["p3-other"]}
        self.assertIsNone(delayed_fundamental_price_binding({**self.row, "evidence": evidence}, self.page))

    def test_duplicate_on_another_native_block_is_not_unique(self):
        repeated = {"id": "p3-b999", "text": self.row["quote"],
                    "bbox": [0.1, 0.91, 0.8, 0.93]}
        page = {**self.page, "blocks": [*self.page["blocks"], repeated]}
        self.assertIsNone(delayed_fundamental_price_binding(self.row, page))

    def test_clipped_prefix_before_explicit_price_effect_is_not_complete(self):
        prefix = self.row["quote"].rstrip("。")
        row = {**self.row, "quote": prefix, "statement": prefix, "evidence": {}}
        page = {"page_number": 3, "blocks": [{"id": "p3-b1",
                 "text": prefix + "，因此压制豆粕价格。", "bbox": [0.1, 0.2, 0.8, 0.3]}],
                "ocr": {"lines": []}}
        # The original source still has a matching prefix; it is not a whole
        # sentence and cannot justify stripping its later explicit price clause.
        self.assertTrue(is_delayed_fundamental_price_candidate(row))
        self.assertIsNotNone(bind_quote_to_page(prefix, page))
        self.assertIsNone(delayed_fundamental_price_binding(row, page))


if __name__ == "__main__":
    unittest.main()
