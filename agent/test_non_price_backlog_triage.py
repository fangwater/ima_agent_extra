from __future__ import annotations

import copy
import json
from pathlib import Path
import unittest

from agent.non_price_backlog_triage import pending_price_field_correction
from agent.luna_digest_v2_contract import (
    NON_PRICE_DIRECTION_REPAIR_VERSION, NON_PRICE_DIRECTION_REPAIR_V2,
    VIEW_GUARD_VERSION, project_page_extraction,
)
from agent.repair_non_price_directions import VIEW_FIELDS

ROOT = Path(__file__).resolve().parents[1]


def cached(sha: str, item_id: str):
    bundle = next(ROOT.glob(f"data/digest_v2/**/{sha}*/bundle.json"), None)
    if bundle is None:
        raise unittest.SkipTest("Historical bundle absent")
    payload = json.loads(bundle.read_text())
    row = next(v for v in payload["views"] if v["item_id"] == item_id)
    row = {**row, "pdf_sha256": payload["pdf_sha256"]}
    prepared = next((ROOT / "artifacts" / row["pdf_sha256"] / "parse").glob("*/prepared.json"), None)
    if prepared is None:
        raise unittest.SkipTest("Historical prepared source absent")
    page = json.loads(prepared.read_text())["pages"][row["page_number"] - 1]
    return row, page


class NonPriceBacklogTriageTest(unittest.TestCase):
    def test_projection_v2_corrects_fields_but_keeps_semantic_review_pending(self):
        row, page = cached("01396b3508a5", "v2-view-6-fb6ca6297ac2afea")
        raw = {key: row.get(key) for key in VIEW_FIELDS}
        def project(version, *, apply=True, value=None):
            source = {**raw, **(value or {})}
            return project_page_extraction(
                {"views": [source]}, page, row["pdf_sha256"],
                report_products=[],
                view_repair_version=version, view_guard_version=VIEW_GUARD_VERSION,
                apply_evidence_repairs=apply,
            )["views"][0]
        old = project(NON_PRICE_DIRECTION_REPAIR_VERSION)
        self.assertEqual(old["diagnostics"], ["non_price_topic_cannot_assert_price_direction"])
        self.assertEqual(old["price_direction"], "down")
        repaired = project(NON_PRICE_DIRECTION_REPAIR_V2)
        self.assertIsNone(repaired["price_direction"])
        self.assertEqual(repaired["price_implication"], "bearish")
        self.assertEqual(repaired["diagnostics"], ["non_price_direction_cleared_pending_semantic_review"])
        self.assertEqual(repaired["review_status"], "needs_code_repair")
        self.assertEqual(len(repaired["code_repairs"]), 1)
        self.assertTrue(all(r["rule_version"] == NON_PRICE_DIRECTION_REPAIR_V2
                            for r in repaired["code_repairs"]))
        no_apply = project(NON_PRICE_DIRECTION_REPAIR_V2, apply=False)
        self.assertEqual(no_apply["price_direction"], "down")
        self.assertEqual(no_apply["diagnostics"], old["diagnostics"])
        unsupported = project(NON_PRICE_DIRECTION_REPAIR_V2,
                              value={"statement": raw["statement"] + "利空价格。"})
        self.assertEqual(unsupported["price_direction"], "down")
        self.assertIn("non_price_topic_cannot_assert_price_direction", unsupported["diagnostics"])

    def test_real_source_bound_field_corrections_stay_pending(self):
        cases = (
            ("01396b3508a5", "v2-view-6-fb6ca6297ac2afea", []),
        )
        for sha, item_id, products in cases:
            with self.subTest(sha=sha):
                row, page = cached(sha, item_id)
                original = copy.deepcopy(row)
                proposal = pending_price_field_correction(row, page, products)
                self.assertEqual(proposal["status"], "pending_only")
                self.assertEqual(proposal["changes"], {"price_direction": None})
                self.assertEqual(proposal["binding"]["page_number"], row["page_number"])
                self.assertEqual(row, original)

    def test_cross_product_summary_is_never_admitted_by_this_rule(self):
        row, page = cached("4389d143", "v2-view-1-22228f12e9b64622")
        self.assertIsNone(pending_price_field_correction(row, page, ["硅锰", "硅铁"]))

    def test_adjacent_table_rating_cannot_be_cleared(self):
        row, page = cached("06f6b5ac", "v2-view-3-e8bae1fdf115b558")
        self.assertIsNone(pending_price_field_correction(row, page, []))

    def test_conditional_citation_duplicate_and_table_are_rejected(self):
        row, page = cached("01396b3508a5", "v2-view-6-fb6ca6297ac2afea")
        for prefix in ("若", "据某机构预计，"):
            altered = copy.deepcopy(page)
            block = next(b for b in altered["blocks"] if b["id"] == "p6-b22")
            block["text"] = prefix + row["quote"]
            self.assertIsNone(pending_price_field_correction(row, altered, []))
        duplicate = copy.deepcopy(page)
        block = next(b for b in duplicate["blocks"] if b["id"] == "p6-b22")
        duplicate["blocks"].append({**block, "id": "p6-duplicate", "bbox": [0.1, 0.8, 0.9, 0.83]})
        self.assertIsNone(pending_price_field_correction(row, duplicate, []))
        table = copy.deepcopy(page)
        table["blocks"] = [b for b in table["blocks"] if b["id"] != "p6-b22"]
        self.assertIsNone(pending_price_field_correction(row, table, []))
        old, old_page = cached("a10b79a5", "v2-view-3-dfa40439b5b16c4f")
        self.assertIsNone(pending_price_field_correction(old, old_page, ["纯苯", "苯乙烯"]))


if __name__ == "__main__":
    unittest.main()
