from copy import deepcopy
import unittest

import pymupdf

from . import numbered_inventory_block as layout, printed_inventory_verdict as rule, printed_inventory_review as review
from .luna_digest_v2_reproject import build_pages_from_route
from .paths import ROOT, local_path, read_json
from .price_read_protection import price_evidence_hold


class NumberedInventoryBlockTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sha = "51bc555d41ed39094aa2af231f886b1574bf48924bdee7ba1e7ca03625a4d80c"
        folder = ROOT / "data/digest_v2/luna-digest-v2.6-text-views-runner--rust_http-gpt-6-luna" / sha
        if not (folder / "bundle.json").exists():
            raise unittest.SkipTest("Archived dated oil report unavailable")
        bundle = read_json(folder / "bundle.json")
        cls.path = local_path(bundle["pdf_path"])
        cls.rows = [v for v in bundle["views"] if v["item_id"] in
                    {"v2-view-2-32ca4475189bc0c3", "v2-view-3-1820f7bb33fb608c"}]
        cls.pages = build_pages_from_route(read_json(folder / "route.json"))[0]
        assert len(cls.rows) == 2

    def test_opposite_printed_ratings_in_separate_product_sections(self):
        with pymupdf.open(self.path) as doc:
            self.assertIsNone(rule.cover_source(doc[0]))
            cover = rule.cover_source(doc[0], "2025-01-15", block_layout=True)
            self.assertEqual(cover["name"], "王明伟")
            self.assertIsNone(cover["publisher"])
            for row in self.rows:
                n = row["page_number"]
                proof = rule.prove(row, self.pages[n], doc[n-1], cover, block_layout=True)
                revised = rule.correct(row, proof)
                self.assertEqual(proof["rule_version"], layout.VERSION)
                self.assertEqual(proof["inventory"]["rating"], {"豆油": "偏空", "棕榈油": "偏多"}[row["target_product"]])
                self.assertNotIn("盘面", revised["evidence"]["matched_text"])
                self.assertIn("4.盘面", proof["original_binding"]["matched_text"])
                self.assertEqual(revised["review_status"], "review_required")
                self.assertEqual(revised["evidence"]["source_kind"], "physical_pdf_native_characters")
                self.assertEqual(revised["metric_direction"], "unknown")
                self.assertTrue(price_evidence_hold(revised))
                self.assertTrue(review.review_scope(revised, self.pages[n], doc[n-1], None))

    def test_broad_block_does_not_license_adjacent_labels(self):
        row = self.rows[0]
        n = row["page_number"]
        with pymupdf.open(self.path) as doc:
            cover = rule.cover_source(doc[0], block_layout=True)
            self.assertIsNone(rule.cover_source(doc[0], "2026-01-15", block_layout=True))
            for bad in ({"target_product": "菜籽油"}, {"quote": "偏多"}, {"attribution_name": "未印机构"},
                        {"price_implication": "bullish" if row["price_implication"] == "bearish" else "bearish"},
                        {"statement": row["target_product"] + "库存偏多，建议买入。"}):
                self.assertIsNone(rule.prove({**row, **bad}, self.pages[n], doc[n-1], cover, block_layout=True))
            wrong = deepcopy(row)
            wrong["evidence"]["matched_text"] = row["quote"]
            self.assertIsNone(rule.prove(wrong, self.pages[n], doc[n-1], cover, block_layout=True))

    def test_overpainted_inventory_or_duplicate_original_quote_stays_pending(self):
        row = self.rows[0]
        n = row["page_number"]
        with pymupdf.open(self.path) as doc:
            cover = rule.cover_source(doc[0], block_layout=True)
            original = doc[n-1]
            source = rule.prove(row, self.pages[n], original, cover, block_layout=True)
            x, y, right, bottom = source["selected_lines"][0]["bbox"]
            original.draw_rect((x*original.rect.width, y*original.rect.height, right*original.rect.width,
                                bottom*original.rect.height), color=None, fill=(1, 1, 1), overlay=True)
            self.assertIsNone(rule.prove(row, self.pages[n], original, cover, block_layout=True))
        with pymupdf.open(self.path) as doc:
            doc.fullcopy_page(n-1)
            self.assertIsNone(rule.prove(row, self.pages[n], doc[n-1], cover, block_layout=True))
