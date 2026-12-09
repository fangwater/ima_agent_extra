from copy import deepcopy
import unittest

import pymupdf

from agent.contract_outlook_grid import (
    UNPROVED_STATEMENT, UNPROVED_TAGS, _contract, _detect_issue, _instrument, correct, proof, proof_short_term,
)
from agent.paths import ROOT, local_path, read_json
from agent.price_read_protection import OUTLOOK_ROW_PENDING, PRODUCT_CONFLICT, price_evidence_hold


class ContractOutlookGridTests(unittest.TestCase):
    def setUp(self):
        p = ROOT / "data/agent_improvements/historical-copper-product-conflict-audit-20261209/source-and-receipt-readback.json"
        if not p.is_file():
            self.skipTest("Original copper conflict audit unavailable")
        self.items = {r["item_id"]: r for r in read_json(p)["records"]}

    def real_case(self, iid):
        entry = self.items[iid]
        parent = read_json(local_path(entry["bundle_path"]))
        row = next(r for r in parent["views"] if r["item_id"] == iid)
        return entry, parent, row

    def test_main_contract_and_daily_horizon_use_own_rating_cell(self):
        for iid, header, printed, day in (
            ("v2-view-1-cce2f73ea3234278", "趋势", "CU2606", "2026-05-06"),
            ("v2-view-1-2ef43775d2f79f83", "日内", "CU2510", "2025-09-16"),
        ):
            with self.subTest(header=header):
                _, bundle, row = self.real_case(iid)
                original = deepcopy(row)
                with pymupdf.open(local_path(bundle["pdf_path"])) as doc:
                    result = proof(row, doc[0], expected_issue=day)
                    self.assertEqual(result["cells"]["rating_header"]["text"], header)
                    self.assertEqual(result["contract_from_source"], printed)
                    self.assertIsNone(result["raw_contract"])
                    self.assertFalse(result["admission"])
                    self.assertEqual(result["issue"]["day"], day)
                    self.assertEqual(result["original_binding"], original["evidence"])
                self.assertEqual(row, original)

    def test_contract_other_month_date_horizon_and_material_are_rejected(self):
        _, bundle, row = self.real_case("v2-view-1-cce2f73ea3234278")
        with pymupdf.open(local_path(bundle["pdf_path"])) as doc:
            source = doc[0]
            for changes in (
                {"contract": "CU2610"}, {"contract": "AL2606"}, {"horizon_text": "中期"},
                {"target_product": "铜矿", "subject": "铜矿"},
                {"target_product": "铜精矿", "subject": "铜精矿"},
                {"target_product": "精铜", "subject": "精铜"},
                {"target_product": "锗", "subject": "锗"},
                {"price_direction": "down", "price_implication": "bearish"},
            ):
                self.assertIsNone(proof({**row, **changes}, source, expected_issue="2026-05-06"))
            self.assertIsNone(proof(row, source, expected_issue="2026-05-07"))

    def test_short_term_rating_requires_own_row_and_cover_issue(self):
        for iid in ("v2-view-4-baabc4779082f886", "v2-view-4-0efc354278c6496b", "v2-view-4-e760111e4abbab13"):
            entry, bundle, row = self.real_case(iid)
            with self.subTest(iid=iid), pymupdf.open(local_path(bundle["pdf_path"])) as doc:
                result = proof_short_term(row, doc[entry["page_number"] - 1], expected_issue=entry["report_date"])
                self.assertEqual(result["cells"]["product"]["text"], "铜")
                self.assertEqual(result["cells"]["rating"]["text"], "震荡")
                self.assertEqual(result["cells"]["rating_header"]["text"], "短期判断")
                self.assertFalse(result["admission"])
                revised = correct(row, result, run_review=True)
                self.assertNotIn(PRODUCT_CONFLICT, revised["diagnostics"])
                self.assertIn(OUTLOOK_ROW_PENDING, revised["diagnostics"])
                self.assertEqual(revised["quote"], row["quote"])
                self.assertEqual(revised["target_product"], row["target_product"])
                self.assertEqual(revised["evidence"]["table_cells"]["rating"]["text"], "震荡")
                self.assertEqual(price_evidence_hold(revised), "outlook_rating_row_review_pending")
                if result["unverified_driver_tags"] or result["statement_needs_review"]:
                    self.assertEqual(revised["review_status"], "needs_code_repair")
                self.assertEqual(UNPROVED_TAGS in revised["diagnostics"], bool(result["unverified_driver_tags"]))
                self.assertEqual(UNPROVED_STATEMENT in revised["diagnostics"], result["statement_needs_review"])
                self.assertIsNone(proof_short_term(row, doc[entry["page_number"] - 1], expected_issue="2026-01-01"))
        entry, bundle, row = self.real_case("v2-view-4-07270610a3cfa893")
        with pymupdf.open(local_path(bundle["pdf_path"])) as doc:
            self.assertIsNone(proof_short_term(row, doc[entry["page_number"] - 1], expected_issue=entry["report_date"]))

    def test_another_printed_date_invalidates_single_issue(self):
        with pymupdf.open() as doc:
            source = doc.new_page()
            source.insert_text((74, 110), "2026年5月6日", fontname="china-s")
            self.assertEqual(_detect_issue(source, separate_day=True)[0]["day"], "2026-05-06")
            source.insert_text((74, 137), "2026年5月7日", fontname="china-s")
            self.assertIsNone(_detect_issue(source, separate_day=True))

    def test_other_traded_alias_and_invalid_codes(self):
        self.assertEqual(_instrument("沪铝"), "铝")
        self.assertEqual(_contract("铝", "沪铝2606", embedded=True), "AL2606")
        self.assertEqual(_contract("铜", "CU2606", embedded=False), "CU2606")
        self.assertIsNone(_contract("铜", "AL2606", embedded=False))
        self.assertIsNone(_contract("铜", "CU2613", embedded=False))
        self.assertIsNone(_contract("铜", "铜精矿2606", embedded=True))
