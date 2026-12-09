from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import pymupdf

from . import dated_inventory_review as review, dated_inventory_summary as rule, inventory_summary_amounts as amounts
from . import printed_inventory_verdict as inventory
from .luna_digest_v2_reproject import build_pages_from_route
from .paths import ROOT, local_path, read_json
from .price_read_protection import price_evidence_hold


class DatedInventorySummaryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sha = "34124967cbfcb0280e29916edb6a8ab874eb217a24dde3285777703b235eb2d1"
        folder = ROOT / "data/digest_v2/luna-digest-v2.6-text-views-runner--rust_http-gpt-6-luna" / sha
        if not (folder / "bundle.json").exists():
            raise unittest.SkipTest("Frozen copper report unavailable")
        cls.bundle = read_json(folder / "bundle.json")
        cls.pdf = local_path(cls.bundle["pdf_path"])
        cls.row = next(v for v in cls.bundle["views"] if v["item_id"] == "v2-view-2-312c5b6ef9c18f84")
        cls.route = read_json(folder / "route.json")
        cls.pages = build_pages_from_route(cls.route)[0]

    def test_whole_source_amounts_signs_and_different_periods(self):
        with pymupdf.open(self.pdf) as doc:
            cover = rule._cover(doc[0], "2025-01-15")
            proof = rule.prove(self.row, self.pages[2], doc, cover)
            self.assertEqual([cell["printed"] for cell in proof["summary"]["cells"]],
                             ["261,900.00", "-1550", "78,678.00", "-4496", "75,525.00"])
            self.assertEqual(proof["dated_observation"], "1月14日")
            revised = inventory.correct(self.row, proof)
            self.assertEqual((revised["attribution_name"], revised["metric_direction"],
                              revised["price_implication"], revised["review_status"]),
                             ("祝森林", "tight_or_draw", "bearish", "review_required"))
            self.assertEqual([c["reference"] for c in proof["inventory"]["comparisons"]], [None, "较上周"])
            self.assertTrue(price_evidence_hold(revised))

    def test_changed_amounts_timing_or_price_inference_stay_pending(self):
        with pymupdf.open(self.pdf) as doc:
            cover = rule._cover(doc[0], "2025-01-15")
            self.assertIsNone(rule._cover(doc[0], "2025-01-14"))
            self.assertIsNone(rule.prove(self.row, self.pages[2], doc, {**cover, "date": "2025-01-17"}))
            for bad in ({"statement":"铜库存下降，因此建议做空。"}, {"statement":"铜库存上升，但库存判断偏空。"},
                        {"target_product": "沪铜"}, {"attribution_name": "其他分析师"}):
                self.assertIsNone(rule.prove({**self.row, **bad}, self.pages[2], doc, cover))
            quantities = rule.prove(self.row, self.pages[2], doc, cover)["inventory"]["comparisons"]
            for i, fields in ((0, {"magnitude": "155"}), (1, {"direction": "up"}), (1, {"level": "78678万吨"})):
                wrong = deepcopy(quantities)
                wrong[i].update(fields)
                self.assertIsNone(amounts.check_summary(doc[3], wrong))

    def test_missing_page_entry_and_source_exclusions_are_held(self):
        self.assertTrue(rule.eligible_route(self.route))
        for n in (1, 2, 4):
            self.assertFalse(rule.eligible_route({**self.route, "skipped_pages":[{"page_number":n, "reason":"prior_issue"}]}))
            self.assertFalse(rule.eligible_route(self.route, {"skipped_pages":[{"page_number":n}]}))
            self.assertFalse(rule.eligible_route({**self.route, "page_tasks":[t for t in self.route["page_tasks"] if t["page_number"] != n]}))

    def test_march_report_has_a_real_disagreement_between_prose_and_summary(self):
        sha = "be1567389e78444ab31d4ea531d074bb47966606eafdcbd7b13790d528be4cc5"
        folder = ROOT / "data/digest_v2/luna-digest-v2.6-text-views-runner--rust_http-gpt-6-luna" / sha
        if not (folder / "bundle.json").exists():
            self.skipTest("Archived March copper report unavailable")
        bundle = read_json(folder / "bundle.json")
        row = next(v for v in bundle["views"] if v["item_id"] == "v2-view-2-6c81a0c5d5610091")
        with pymupdf.open(local_path(bundle["pdf_path"])) as doc:
            lines = rule._paper_lines(doc[1])
            body = next(l["text"] for l in lines if l["text"].startswith("3、库存：")).split("：", 1)[1]
            comparisons = inventory.parse_comparisons(body, "铜")["comparisons"]
            self.assertEqual(comparisons[0]["change"], "减3850")
            self.assertIsNone(amounts.check_summary(doc[3], comparisons))
            table_values = [{**comparisons[0], "change": "减3125", "magnitude": "3125"}, comparisons[1]]
            self.assertEqual(amounts.check_summary(doc[3], table_values)["cells"][1]["printed"], "-3125")
            page = build_pages_from_route(read_json(folder / "route.json"))[0][2]
            self.assertIsNone(rule.prove(row, page, doc, rule._cover(doc[0], "2025-03-14")))

    def test_hidden_sign_and_different_or_repeated_pages_cannot_prove_an_issue(self):
        with pymupdf.open(self.pdf) as doc:
            cover = rule._cover(doc[0], "2025-01-15")
            proof = rule.prove(self.row, self.pages[2], doc, cover)
            cell = proof["summary"]["cells"][1]
            box = next(p["bbox"] for p in doc[3].get_image_info(xrefs=True) if p["xref"] == cell["image_xref"])
            left, top, right, bottom = box
            doc[3].draw_rect((left, top, left + .36*(right-left), bottom), color=None, fill=(1,1,1))
            self.assertIsNone(rule.prove(self.row, self.pages[2], doc, cover))
        with pymupdf.open(self.pdf) as doc:
            doc.fullcopy_page(1)
            self.assertIsNone(rule.prove(self.row, self.pages[2], doc, rule._cover(doc[0], "2025-01-15")))

    def test_independent_review_requires_three_original_images(self):
        with pymupdf.open(self.pdf) as doc:
            proof = rule.prove(self.row, self.pages[2], doc, rule._cover(doc[0], None))
            revised = inventory.correct(self.row, proof)
        with TemporaryDirectory(dir=ROOT / "tmp") as temp:
            sources, contexts, images = review.review_inputs([revised], self.pages, self.pdf, self.bundle["pdf_sha256"], Path(temp))
            self.assertEqual(set(images), {1,2,4})
            bound = sources[self.row["item_id"]]
            for n in (1,2,4):
                with self.assertRaises(ValueError):
                    review.check_context(revised, bound, {k: v for k,v in contexts.items() if k != n})
            altered = {**contexts, 4: {**contexts[4], "image_sha256": contexts[2]["image_sha256"]}}
            with self.assertRaises(ValueError):
                review.check_context(revised, bound, altered)
            with self.assertRaises(ValueError):
                review.check_context({**revised, "attribution_name":"别的人"}, bound, contexts)
