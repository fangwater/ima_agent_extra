"""Recheck the observed summary L/LPG mix-up from the archived original PDF."""

from copy import deepcopy
import unittest

import pymupdf

from .historical_printed_energy_summary_product import extraction_receipt, project, replay
from .history_claim_projection import _archived_route, build_pages_from_route
from .luna_digest_v2_contract import VIEW_GUARD_V10, project_page_extraction
from .luna_digest_v2_labels import compute_view_score
from .paths import ROOT, read_json, sha256
from .printed_energy_summary_grid import locate, read_layout
from .printed_energy_summary_ordinary import reconcile
from .printed_energy_summary_product import correct, prove

_CENSUS = ROOT / "data/agent_improvements/daily-energy-printed-contract-source-20261210/catalog-source-census.json"


@unittest.skipUnless(_CENSUS.is_file(), "Archived 中辉 energy summary fixtures absent")
class PrintedEnergySummaryTest(unittest.TestCase):
    def _case(self, prefix, iid):
        example = next(e for e in read_json(_CENSUS)["reports"] if e["pdf_sha256"].startswith(prefix))
        path = ROOT / example["bundle_path"]
        parent = read_json(path)
        row = next(r for r in parent["views"] if r["item_id"] == iid)
        route_path, route, _ = _archived_route(path, parent)
        pages, _ = build_pages_from_route(route)
        return example, parent, row, route_path, pages

    def test_correct_original_L_product_and_keep_raw_price_on_hold(self):
        example, parent, row, route, pages = self._case("d54bc2e4c", "v2-view-1-3c5ee05d740769b2")
        path = ROOT / parent["pdf_path"]
        with pymupdf.open(path) as doc:
            status, layout = read_layout(doc, 1)
        self.assertEqual(status, "summary_table_proved")
        state, proof = prove(row, pages[1], layout)
        self.assertEqual(state, "polyethylene_summary_repair_proved")
        self.assertEqual(proof["row"]["product"]["text"], "L")
        self.assertIn("塑料停车比例提升至23%", proof["row"]["logic"]["text"])
        fixed = correct(row, proof)
        self.assertEqual(fixed["target_product"], "聚乙烯")
        self.assertEqual(fixed["subject"], "聚乙烯供给收缩及价格表现")
        self.assertEqual(fixed["statement"], "聚乙烯供给收缩支撑偏强，预计早盘高开，等待回调试多。")
        self.assertEqual(fixed["review_status"], "review_required")
        self.assertEqual(compute_view_score(fixed)[0], None)
        for field in ("quote", "evidence", "condition_text", "price_direction", "price_implication", "driver_tags"):
            self.assertEqual(fixed[field], row[field])
        source = extraction_receipt(row, parent, route)
        self.assertEqual(source["scoped_patch"]["original_item_id"], "v2-view-1-75ffde18141b26fc")
        self.assertEqual(source["first"]["raw"]["target_product"], "液化石油气")
        self.assertEqual(source["scoped_patch"]["proposal"]["patched_view"]["target_product"], "液化石油气")
        case, rejected = project(example["bundle_path"], example["parent_run"], [row["item_id"]])
        self.assertFalse(rejected)
        self.assertEqual(case, replay(case))
        self.assertEqual(reconcile(parent["views"], pages, path, parent["pdf_sha256"])[
            parent["views"].index(row)], fixed)
        self.assertEqual([r for r in case["views"] if r["item_id"] == row["item_id"]], [fixed])
        self.assertEqual(sha256(path), case["pdf_sha256"])

        fresh, = project_page_extraction({"views": [source["first"]["raw"]]}, pages[1], parent["pdf_sha256"],
                                         view_guard_version=VIEW_GUARD_V10)["views"]
        changed, = reconcile([fresh], pages, path, parent["pdf_sha256"])
        self.assertEqual(changed["target_product"], "聚乙烯")
        self.assertTrue(set(fresh["diagnostics"]) <= set(changed["diagnostics"]))
        if fresh["diagnostics"]:
            self.assertEqual(changed["review_status"], "needs_code_repair")

        wrong = deepcopy(row)
        wrong["evidence"]["bboxes"][0][1] += .002
        self.assertEqual(prove(wrong, pages[1], layout)[0], "archived_summary_binding_differs")

    def test_correct_LPG_and_explicit_spread_stay_untouched(self):
        cases = (
            ("00e859a1b", "v2-view-1-3dfb482b5dec60e5", "correct_LPG_cell"),
            ("17bf4eea5", "v2-view-1-a5b9e375a9399222", "L_row_has_LPG_or_spread_context"),
        )
        for prefix, iid, reason in cases:
            with self.subTest(reason=reason):
                _, parent, row, _, pages = self._case(prefix, iid)
                path = ROOT / parent["pdf_path"]
                with pymupdf.open(path) as doc:
                    _, layout = read_layout(doc, 1)
                self.assertEqual(locate(row, layout)[0], reason)
                self.assertEqual(reconcile([row], pages, path, parent["pdf_sha256"]), [row])

    def test_exact_review_pages_and_existing_same_page_PE_claim(self):
        from hashlib import sha256 as hash_bytes
        from .printed_energy_summary_product_review import check_review_scope, verify_original

        _, parent, old, route, pages = self._case("d54bc2e4c", "v2-view-1-3c5ee05d740769b2")
        path = ROOT / parent["pdf_path"]
        fixed, = reconcile([old], pages, path, parent["pdf_sha256"])
        existing = {**fixed, "item_id": "fixture-existing-PE"}
        self.assertEqual(reconcile([old, existing], pages, path, parent["pdf_sha256"]), [old, existing])
        with pymupdf.open(path) as doc:
            proof, images = verify_original(fixed, parent, route, pages[1], doc)
            context = {n: {"text": doc[n - 1].get_text(), "image_sha256": hash_bytes(data).hexdigest()}
                       for n, data in images.items()}
            self.assertEqual(check_review_scope(fixed, proof, context, parent["pdf_sha256"]), proof)
            bad_context = {n: {**c, "image_sha256": "0" * 64} for n,c in context.items()}
            with self.assertRaisesRegex(ValueError, "original page images"):
                check_review_scope(fixed, proof, bad_context, parent["pdf_sha256"])
            with self.assertRaisesRegex(ValueError, "distinct"):
                verify_original(fixed, {**parent, "views": [*parent["views"], existing]}, route, pages[1], doc)

    def test_legacy_publisher_page_must_be_in_the_active_edition(self):
        entry = next(e for e in read_json(_CENSUS)["reports"] if e["pdf_sha256"].startswith("0092e9f89"))
        with pymupdf.open(ROOT / entry["pdf_path"]) as doc:
            status, layout = read_layout(doc, 1)
            self.assertEqual(status, "summary_table_proved")
            self.assertEqual(layout["summary_source_kind"], "paired_rows_and_printed_research_credit")
            self.assertEqual(layout["cover_title"]["page_number"], 5)
            self.assertEqual(read_layout(doc, 1, active_pages={1, 2, 3, 4}),
                             ("legacy_summary_masthead_unproved", None))
            self.assertEqual(read_layout(doc, 1, active_pages={2, 3, 4, 5}),
                             ("summary_cover_or_page_outside_active_edition", None))
