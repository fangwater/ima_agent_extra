"""Original dated contract ratings, conflicting columns, and historical signer scope."""

from copy import deepcopy
import unittest

import pymupdf

from . import signed_period_rating as rating
from .luna_digest_v2_reproject import build_pages_from_route
from .paths import ROOT, local_path, read_json, sha256
from .price_read_protection import price_evidence_hold


class SignedPeriodRatingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        digest = "5afedb9db11f8f53e70451d3a8399c6acccfd329989b328e8fb0110681ff070b"
        folder = ROOT / "data/digest_v2/luna-digest-v2.6-text-views-runner--rust_http-gpt-6-luna" / digest
        if not (folder / "bundle.json").is_file():
            raise unittest.SkipTest("Archived oilseeds report unavailable")
        source = read_json(folder / "bundle.json")
        cls.pages, _ = build_pages_from_route(read_json(folder / "route.json"))
        cls.page = cls.pages[1]
        cls.path = local_path(source["pdf_path"])
        assert sha256(cls.path) == digest
        cls.rows = [r for r in source["views"] if r.get("contract") == "棕榈2505"]
        with pymupdf.open(cls.path) as doc:
            cls.issue = rating.signed_issue(doc, "2025-02-27")

    def test_two_horizons_bind_distinct_cells_to_the_signed_report(self):
        self.assertEqual(self.issue["signer"]["name"], "毕慧")
        self.assertEqual(self.issue["signer"]["qualification_codes"], ["F0268536", "Z0011311"])
        self.assertEqual(len(self.rows), 2)
        with pymupdf.open(self.path) as doc:
            for row in self.rows:
                proof = rating.prove(row, self.page, doc, self.issue)
                self.assertEqual(proof["rating"], {"中期": "震荡", "日内": "震荡偏弱"}[row["horizon_text"]])
                self.assertEqual(proof["product_heading"]["page_number"], 2)
                revised = rating.correct(row, proof)
                self.assertEqual((revised["contract"], revised["attribution_name"]), ("P2505", "毕慧"))
                self.assertEqual(rating.review_source(revised), proof)
                self.assertTrue(price_evidence_hold(revised))
                self.assertEqual(revised["review_status"], "review_required")
                self.assertEqual(row["contract"], "棕榈2505")
                self.assertFalse(rating.review_source({**revised, "contract": "P2509"}))
                self.assertFalse(rating.permitted_support(proof, [{"page_number": 2, "reason": "historical_daily_compilation_tail"}]))
                self.assertTrue(rating.permitted_support(proof, [{"page_number": 3, "reason": "disclaimer_or_legal_boilerplate"}]))

    def test_rejects_competing_analyst_issue_month_column_or_direction(self):
        row = next(r for r in self.rows if r["horizon_text"] == "中期")
        with pymupdf.open(self.path) as doc:
            self.assertIsNone(rating.signed_issue(doc, "2025-03-27"))
            for changes in ({"attribution_name": "其他分析师"}, {"contract": "棕榈2513"}, {"target_product": "豆油"},
                            {"horizon_text": "日内", "horizon_bucket": "daily"}, {"price_direction": "up"},
                            {"statement": "棕榈油中期震荡，建议买入。"}):
                with self.subTest(changes=changes):
                    self.assertIsNone(rating.prove({**row, **changes}, self.page, doc, self.issue))
            page = deepcopy(self.page)
            original, = (b for b in page["blocks"] if b["id"] in row["evidence"]["block_ids"])
            original["bbox"] = [0, 0, .1, .1]
            self.assertIsNone(rating.prove(row, page, doc, self.issue))

    def test_duplicate_page_and_hidden_signature_break_the_issue(self):
        with pymupdf.open(self.path) as doc:
            doc.fullcopy_page(1)
            self.assertIsNone(rating.signed_issue(doc))

        with pymupdf.open(self.path) as doc:
            page = doc[-1]
            x, y, r, b = self.issue["signer"]["signature"][0]["bbox"]
            page.draw_rect((x * page.rect.width, y * page.rect.height, r * page.rect.width, b * page.rect.height),
                           color=None, fill=(1, 1, 1), overlay=True)
            self.assertIsNone(rating.signed_issue(doc))

    def test_previously_normalized_contract_requires_the_matching_field_receipt(self):
        from .period_rating_table import decision

        row = next(r for r in self.rows if r["horizon_text"] == "中期")
        with pymupdf.open(self.path) as doc:
            proof = decision(row, row["evidence"], self.page, self.pages, doc[0])
            self.assertEqual(proof["contract_heading"]["page"], 2)
            change = {"code": "source_checked_claim_recovery", "rule_version": "page-field-evidence-v8",
                      "steps": [{"from": {"contract": row["contract"]}, "to": proof["fields"],
                                 "source_proof": {k: v for k, v in proof.items() if k != "fields"}}]}
            prior = {**row, **proof["fields"], "diagnostics": [], "review_status": "ready_for_review",
                     "code_repairs": [change], "evidence": {**row["evidence"], "code_repairs": [change]}}
            recovered = rating.prove(prior, self.page, doc, self.issue)
            self.assertEqual(recovered["issue"]["signer"]["name"], "毕慧")
            self.assertFalse(rating.prove({**prior, "code_repairs": []}, self.page, doc, self.issue))
            self.assertFalse(rating.prove({**prior, "contract": "P2509"}, self.page, doc, self.issue))
