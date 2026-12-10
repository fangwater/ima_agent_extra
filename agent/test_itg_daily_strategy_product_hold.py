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
