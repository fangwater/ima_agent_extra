import unittest
from copy import deepcopy

import pymupdf

from .historical_quote_claim_identity import _stage_outputs
from .history_claim_projection import _archived_route
from .luna_digest_v2_reproject import build_pages_from_route
from .paths import ROOT, local_path, read_json
from .repeated_product_risk_row import original_receipt, prove


class RepeatedRiskRowsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        census = ROOT / "data/agent_improvements/side-label-risk-scope-2025-20261209/census-v1.json"
        if not census.is_file():
            raise unittest.SkipTest("Local original risk report archive unavailable")
        example = next(row for row in read_json(census)["entries"] if row["institution"] == "宏源期货"
                       and row["target_product"] == "锌" and row["quote"].startswith("【风险提示】"))
        path = local_path(example["bundle_path"])
        bundle = read_json(path)
        cls.row = next(row for row in bundle["views"] if row["item_id"] == example["item_id"])
        cls.doc = pymupdf.open(local_path(bundle["pdf_path"]))
        cls.addClassCleanup(cls.doc.close)
        route_path, route, _ = _archived_route(path, bundle)
        cls.page = build_pages_from_route(route)[0][cls.row["page_number"]]
        cls.physical = cls.doc[cls.row["page_number"] - 1]
        cls.matches = _stage_outputs(route_path, bundle["pdf_sha256"], {example["item_id"]})[example["item_id"]]

    def test_original_receipt_and_both_printed_product_cells(self):
        proof = prove(self.row, self.page, self.physical)
        self.assertEqual([r["product_label"]["text"] for r in proof["source_rows"]], ["铅", "锌"])
        self.assertNotEqual(proof["location"]["block_ids"], self.row["evidence"]["block_ids"])
        self.assertTrue(original_receipt(self.matches, self.row, proof))
        self.assertFalse(proof["admission"])
        self.assertIsNone(prove({**self.row, "evidence": proof["location"]}, self.page, self.physical))
        self.assertIsNone(prove({**self.row, "target_product": "铜"}, self.page, self.physical))

    def test_truncation_shifted_box_and_incomplete_extraction_rejected(self):
        proof = prove(self.row, self.page, self.physical)
        self.assertIsNone(prove({**self.row, "quote": "需求不及预期。"}, self.page, self.physical))
        page = deepcopy(self.page)
        block = next(b for b in page["blocks"] if b["id"] in proof["location"]["block_ids"])
        block["bbox"][2] += .025
        self.assertIsNone(prove(self.row, page, self.physical))
        matches = deepcopy(self.matches)
        number, _, _, stage = matches[0]
        blocks = stage["source_pages"][number]["blocks"]
        blocks[:] = [b for b in blocks if b["text"] != proof["location"]["matched_text"]]
        self.assertIsNone(original_receipt(matches, self.row, proof))
        self.assertIsNone(original_receipt(self.matches * 2, self.row, proof))
