"""Printed inventory ratings remain independent of period-specific stock changes."""

from copy import deepcopy
import unittest

import pymupdf

from . import printed_inventory_review as review, printed_inventory_verdict as rule
from .luna_digest_v2_reproject import build_pages_from_route
from .paths import ROOT, local_path, read_json
from .price_read_protection import price_evidence_hold


class InventoryComparisonsTests(unittest.TestCase):
    def test_two_distinct_inventory_series_with_one_stated_period(self):
        text = "12月4日铜库存减3700至343825吨，上期所铜库存较上周减5474吨至30003吨；偏空。"
        proof = rule.parse_comparisons(text, "铜")
        self.assertEqual(proof["rating"], "偏空")
        self.assertEqual([(v["series"], v["reference"], v["direction"]) for v in proof["comparisons"]],
                         [("铜库存", None, "down"), ("上期所铜库存", "较上周", "down")])
        self.assertIsNone(rule.parse_comparisons(text, "铜精矿"))

    def test_printed_signs_and_levels_must_agree(self):
        text = "2月7日棕榈油港口库存49万吨，前值48万吨，环比+1万吨，同比-34.1%。偏多"
        self.assertEqual(rule.parse_comparisons(text, "棕榈油")["comparisons"][1]["change"], "-34.1%")
        for wrong in (text.replace("+1万吨", "-1万吨"), text.replace("+1万吨", "+3万吨"),
                      text.replace("-34.1%", "34.1%"), text.replace("48万吨", "48吨")):
            self.assertIsNone(rule.parse_comparisons(wrong, "棕榈油"))


class PrintedInventoryOriginalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        digest = "52be6ae6032ddb894a1422a0cfc418621dac85c7be6ecbacd034df36bc05705e"
        folder = ROOT / "data/digest_v2/luna-digest-v2.6-text-views-runner--rust_http-gpt-6-luna" / digest
        if not (folder / "bundle.json").is_file():
            raise unittest.SkipTest("Archived soybean meal report unavailable")
        parent = read_json(folder / "bundle.json")
        cls.row = next(v for v in parent["views"] if v["item_id"] == "v2-view-3-99ef4e15d3c721e5")
        cls.path = local_path(parent["pdf_path"])
        cls.route = read_json(folder / "route.json")
        cls.page = build_pages_from_route(cls.route)[0][3]
        cls.digest = digest

    def test_author_verdict_and_mixed_comparison_periods(self):
        with pymupdf.open(self.path) as doc:
            cover = rule.cover_source(doc[0], "2025-01-02")
            source = rule.prove(self.row, self.page, doc[2], cover)
            corrected = rule.correct(self.row, source)
            self.assertEqual(corrected["attribution_name"], "王明伟")
            self.assertEqual([e["change"] for e in source["inventory"]["comparisons"]], ["增加20.66%", "减少24.44%"])
            self.assertEqual((corrected["price_implication"], corrected["metric_direction"], corrected["direction"]),
                             ("bullish", "unknown", "unknown"))
            self.assertEqual(corrected["quote"], self.row["quote"])
            self.assertEqual(corrected["review_status"], "review_required")
            self.assertTrue(price_evidence_hold(corrected))
            scope = review.review_scope(corrected, self.page, doc[2], cover)
            self.assertEqual(scope["rule_version"], rule.VERSION)
            self.assertIsNone(review.review_scope({**corrected, "statement": "豆粕价格将上涨"}, self.page, doc[2], cover))
            with self.assertRaises(ValueError):
                review.check_context(corrected, scope, {3: {"text": doc[2].get_text(), "image_sha256": "hash"}})

    def test_reject_wrong_sign_period_product_signer_and_neighbour(self):
        with pymupdf.open(self.path) as doc:
            cover = rule.cover_source(doc[0])
            for patch in ({"price_implication": "bearish"}, {"target_product": "豆油"}, {"subject": "铜库存"}, {"attribution_name": "其他分析师"},
                          {"statement": "豆粕库存环比减少、同比增加，判断偏多。"}, {"quote": "偏多"},
                          {"statement": "豆粕库存环比增加，应买入豆粕，判断偏多。"}):
                self.assertIsNone(rule.prove({**self.row, **patch}, self.page, doc[2], cover))
            adjacent = deepcopy(self.row)
            adjacent["evidence"]["block_ids"] = ["p3-b4"]
            self.assertIsNone(rule.prove(adjacent, self.page, doc[2], cover))
            self.assertIsNone(rule.cover_source(doc[0], "2024-01-02"))

    def test_reject_overpaint_and_skipped_page(self):
        with pymupdf.open(self.path) as doc:
            cover = rule.cover_source(doc[0])
            x, y, r, b = self.row["evidence"]["bboxes"][0]
            page = doc[2]
            page.draw_rect((x*page.rect.width, y*page.rect.height, r*page.rect.width, b*page.rect.height),
                           color=None, fill=(1, 1, 1), overlay=True)
            self.assertIsNone(rule.prove(self.row, self.page, page, cover))
        route = {**self.route, "skipped_pages": [{"page_number": 3, "reason": "historical_daily_compilation_tail"}]}
        self.assertEqual(rule.reconcile([self.row], {3: self.page}, self.path, self.digest, route), [self.row])
