"""Replay both observed ITG reciprocal product swaps and their score hold."""

import unittest
from copy import deepcopy
from unittest.mock import patch

from .history_claim_projection import _archived_route, build_pages_from_route
from .historical_revision_projection import replay_projection
from .itg_daily_strategy_ordinary import REFERENCE_KEY, pin
from .luna_digest_v2_contract import VIEW_GUARD_VERSION
from .luna_digest_v2_labels import compute_view_score
from .paths import ROOT, read_json
from .view_field_reconciliation import reconcile_initial_views
from .view_projection_policy import ITG_PRODUCT_HOLD_VERSION, OUTLOOK_LOGIC_VERSION

_MANIFEST = ROOT / "data/agent_improvements/itg-red-daily-grid-20261209/product-hold-manifest.json"


@unittest.skipUnless(_MANIFEST.is_file(), "Archived ITG product-hold real-source fixture absent")
class ITGProductHoldTest(unittest.TestCase):
    def test_historical_and_ordinary_replay_both_reciprocal_swaps(self):
        reciprocal = set()
        total = 0
        for entry in read_json(_MANIFEST)["runs"]:
            with self.subTest(run=entry["parent_run"]):
                path = ROOT / entry["parent_bundle"]
                parent = read_json(path)
                child = read_json(ROOT / entry["bundle_path"])
                meta = child["revision_projection"]
                selected = set(entry["item_ids"])
                total += len(selected)
                self.assertEqual(replay_projection(child), child)
                _, route, _ = _archived_route(path, parent)
                pages, _ = build_pages_from_route(route)
                prepared_path = ROOT / meta["prepared_path"]
                with patch("agent.scanned_basis_prepared.PHYSICAL_ROOT", ROOT):
                    ref = pin(read_json(prepared_path), prepared_path)
                    self.assertIsNotNone(ref)
                    pinned = {**route, REFERENCE_KEY: ref}
                    before = reconcile_initial_views(
                        deepcopy(parent["views"]), pages, ROOT / parent["pdf_path"], parent["pdf_sha256"], [],
                        VIEW_GUARD_VERSION, run_review=False, section_version=OUTLOOK_LOGIC_VERSION, route=pinned,
                    )
                    after = reconcile_initial_views(
                        deepcopy(parent["views"]), pages, ROOT / parent["pdf_path"], parent["pdf_sha256"], [],
                        VIEW_GUARD_VERSION, run_review=False, section_version=ITG_PRODUCT_HOLD_VERSION, route=pinned,
                    )
                changes = {row["item_id"]: row for old, row in zip(before, after, strict=True) if old != row}
                self.assertEqual(changes.keys(), selected)
                self.assertEqual(changes, {r["item_id"]: r for r in child["views"] if r["item_id"] in selected})
                for row in changes.values():
                    proof = row["code_repairs"][-1]["source_proof"]
                    self.assertEqual(compute_view_score(row), (None, "price_evidence_unproven_product"))
                    self.assertEqual(row["review_status"], "needs_code_repair")
                    if len(selected) == 2:
                        reciprocal.add((proof["target_product"], proof["archived_owner"]))
        self.assertEqual(total, 7)
        self.assertEqual(reciprocal, {
            ("玻璃", "纯碱"), ("纯碱", "玻璃"), ("聚氯乙烯", "聚丙烯"), ("聚丙烯", "聚氯乙烯"),
        })

    def test_original_model_responses_enter_the_hold_before_review(self):
        from .historical_quote_claim_identity import _stage_outputs
        from .itg_daily_strategy_product_hold import patch_protected
        from .luna_digest_v2_contract import project_page_extraction

        manifest = read_json(_MANIFEST)["runs"]
        for entry in manifest:
            if len(entry["item_ids"]) != 2:
                continue
            with self.subTest(run=entry["parent_run"]):
                path = ROOT / entry["parent_bundle"]
                parent = read_json(path)
                child = read_json(ROOT / entry["bundle_path"])
                route_path, route, _ = _archived_route(path, parent)
                pages, _ = build_pages_from_route(route)
                prepared_path = ROOT / child["revision_projection"]["prepared_path"]
                ids = set(entry["item_ids"])
                stages = _stage_outputs(route_path, entry["pdf_sha256"], ids)
                first = [stages[item_id][0][1] for item_id in sorted(ids)]
                fresh = project_page_extraction(
                    {"views": first}, pages[1], entry["pdf_sha256"], report_products=[],
                    view_guard_version=VIEW_GUARD_VERSION,
                )["views"]
                self.assertTrue(all(r["review_status"] == "ready_for_review" for r in fresh), fresh)
                with patch("agent.scanned_basis_prepared.PHYSICAL_ROOT", ROOT):
                    pinned = {**route, REFERENCE_KEY: pin(read_json(prepared_path), prepared_path)}
                    refreshed = reconcile_initial_views(
                        fresh, pages, ROOT / parent["pdf_path"], entry["pdf_sha256"], [],
                        VIEW_GUARD_VERSION, run_review=True, section_version=ITG_PRODUCT_HOLD_VERSION, route=pinned,
                    )
                self.assertEqual({r["item_id"] for r in refreshed if patch_protected(r)}, ids)
                self.assertTrue(all(r["review_status"] == "needs_code_repair" for r in refreshed))
