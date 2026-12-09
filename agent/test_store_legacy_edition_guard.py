"""Legacy projection replay remains reproducible but cannot newly admit old tail pages."""
from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch

from agent.luna_digest_v2_store import (
    DigestV2Store, _guard_legacy_projection_edition, _guard_legacy_projection_v9_views,
    _storage_version, compute_run_id,
)
from agent.paths import ROOT


SHA = "a" * 64


def bundle_for(parent_path, *, projection_key="view_recovery_projection", page=4, status="code_validated"):
    return {"version": "test", "model": "test", "pdf_sha256": SHA,
            "pdf_path": "tmp/original.pdf", "page_count": 4,
            "admission_mode": "partial_item_level_text_views_only_no_review",
            "facts": [], "views": [{"item_id": "v1", "page_number": page, "review_status": status}],
            "usage": {}, "counts": {},
            projection_key: {"parent_run": "parent", "parent_bundle": str(parent_path.relative_to(ROOT)),
                             "products": [], "item_ids": ["v1"]}}


class LegacyEditionImportGuardTest(unittest.TestCase):
    def test_both_old_projection_formats_refuse_tail_but_allow_current_pages(self):
        with TemporaryDirectory(dir=ROOT / "tmp") as tmp:
            parent = Path(tmp) / "parent.json"
            pdf = Path(tmp) / "original.pdf"
            pdf.write_bytes(b"test fixture")
            parent.write_text(json.dumps({"pdf_sha256": SHA, "pdf_path": str(pdf.relative_to(ROOT))}))
            for key in ("view_recovery_projection", "non_price_projection"):
                with self.subTest(key=key):
                    bundle = bundle_for(parent, projection_key=key)
                    with patch("agent.recover_pending_views._route_for", return_value=Path(tmp) / "route.json"), \
                         patch("agent.recover_pending_views._historical_edition_cutoff", return_value=3) as cutoff:
                        self.assertEqual(_guard_legacy_projection_edition(bundle, bundle[key]),
                                         "historical_daily_edition")
                        cutoff.assert_called_once()
                        bundle["views"][0]["page_number"] = 2
                        self.assertIsNone(_guard_legacy_projection_edition(bundle, bundle[key]))
                        bundle["views"][0]["review_status"] = "needs_code_repair"
                        self.assertIsNone(_guard_legacy_projection_edition(bundle, bundle[key]))
                    bundle[key]["report_edition_version"] = "pinned-rule"
                    with patch("agent.recover_pending_views._historical_edition_cutoff") as cutoff:
                        _guard_legacy_projection_edition(bundle, bundle[key])
                        cutoff.assert_not_called()

    def test_import_honors_idempotent_states_before_edition_guard(self):
        with TemporaryDirectory(dir=ROOT / "tmp") as tmp:
            parent = Path(tmp) / "parent.json"
            pdf = Path(tmp) / "original.pdf"
            pdf.write_bytes(b"test fixture")
            parent.write_text(json.dumps({"pdf_sha256": SHA, "pdf_path": str(pdf.relative_to(ROOT))}))
            for key in ("view_recovery_projection", "non_price_projection"):
                for state in ("already_published", "parent_superseded", "parent_products_changed"):
                    with self.subTest(key=key, state=state):
                        path = Path(tmp) / f"{key}-{state}.json"
                        path.write_text(json.dumps(bundle_for(parent, projection_key=key)))
                        conn = MagicMock()
                        context = MagicMock()
                        context.__enter__.return_value = conn
                        store = DigestV2Store(session_factory=lambda: context)
                        replay_module = ("agent.recover_pending_views.replay_projection" if key == "view_recovery_projection"
                                         else "agent.repair_non_price_directions.replay_projection")
                        with patch(replay_module), \
                             patch("agent.repair_non_price_directions.projection_state", return_value=state), \
                             patch("agent.luna_digest_v2_store._guard_legacy_projection_edition") as guard, \
                             patch("agent.luna_digest_v2_store._guard_legacy_projection_v9_views") as semantic_guard:
                            result = store.import_bundle(path, dry_run=True)
                        self.assertEqual(result["projection_status"], state)
                        guard.assert_not_called()
                        semantic_guard.assert_not_called()
                        conn.execute.assert_not_called()

    def test_semantic_guard_only_checks_selected_newly_validated_views(self):
        with TemporaryDirectory(dir=ROOT / "tmp") as tmp:
            parent = Path(tmp) / "parent.json"
            parent.write_text(json.dumps({"pdf_sha256": SHA, "pdf_path": "tmp/original.pdf"}))
            bundle = bundle_for(parent)
            bundle["views"][0].update({
                "topic_slot": "cost_profit", "price_implication": "bullish",
                "statement": "盈利改善", "quote": "盈利改善", "target_product": "镍"})
            self.assertEqual(_guard_legacy_projection_v9_views(bundle, bundle["view_recovery_projection"]),
                             "profit_outlook_not_target_price")
            bundle["view_recovery_projection"]["item_ids"] = []
            self.assertIsNone(_guard_legacy_projection_v9_views(bundle, bundle["view_recovery_projection"]))
            bundle["view_recovery_projection"]["item_ids"] = ["v1"]
            bundle["views"][0]["review_status"] = "needs_code_repair"
            self.assertIsNone(_guard_legacy_projection_v9_views(bundle, bundle["view_recovery_projection"]))
            bundle["views"][0].update(review_status="code_validated", topic_slot="demand",
                                       price_implication="neutral", evidence={
                                           "source_kind": "ocr_line", "page_number": 4,
                                           "block_ids": ["b1"]})
            with patch("agent.recover_pending_views._route_for") as route_for:
                self.assertIsNone(_guard_legacy_projection_v9_views(bundle, bundle["view_recovery_projection"]))
                route_for.assert_not_called()

    def test_new_unpublished_import_checks_guard_before_any_write(self):
        with TemporaryDirectory(dir=ROOT / "tmp") as tmp:
            parent = Path(tmp) / "parent.json"
            pdf = Path(tmp) / "original.pdf"
            pdf.write_bytes(b"test fixture")
            parent.write_text(json.dumps({"pdf_sha256": SHA, "pdf_path": str(pdf.relative_to(ROOT))}))
            for key in ("view_recovery_projection", "non_price_projection"):
                with self.subTest(key=key):
                    path = Path(tmp) / f"successor-{key}.json"
                    path.write_text(json.dumps(bundle_for(parent, projection_key=key)))
                    conn = MagicMock()
                    context = MagicMock()
                    context.__enter__.return_value = conn
                    store = DigestV2Store(session_factory=lambda: context)
                    replay_module = ("agent.recover_pending_views.replay_projection" if key == "view_recovery_projection"
                                     else "agent.repair_non_price_directions.replay_projection")
                    with patch(replay_module), \
                         patch("agent.repair_non_price_directions.projection_state", return_value=None), \
                         patch("agent.recover_pending_views._route_for", return_value=Path(tmp) / "route.json"), \
                         patch("agent.recover_pending_views._historical_edition_cutoff", return_value=3):
                        result = store.import_bundle(path, dry_run=True)
                    self.assertEqual(result["projection_status"], "historical_daily_edition")
                    conn.execute.assert_not_called()

    def test_report_edition_pin_changes_only_new_run_identity(self):
        base = {"version": "runner-v1", "model": "luna", "pdf_sha256": SHA,
                "view_output_schema_version": "schema-v2", "view_guard_version": "guard-v8"}
        self.assertEqual(_storage_version(base), "runner-v1+schema-v2+guard-v8")
        old_id = compute_run_id(base)
        pinned = {**base, "report_edition_version": "edition-v1"}
        self.assertEqual(_storage_version(pinned), "runner-v1+schema-v2+guard-v8+edition-v1")
        self.assertNotEqual(compute_run_id(pinned), old_id)
        self.assertEqual(compute_run_id({**base, "report_edition_version": None}), old_id)

    def test_fresh_identity_pins_view_repair_without_renumbering_archives(self):
        from agent.luna_digest_v2_contract import NON_PRICE_DIRECTION_REPAIR_VERSION, NON_PRICE_DIRECTION_REPAIR_V2

        archived = {"version": "runner", "model": "model", "pdf_sha256": "a" * 64}
        old_id = compute_run_id(archived)
        for repair in (NON_PRICE_DIRECTION_REPAIR_VERSION, NON_PRICE_DIRECTION_REPAIR_V2):
            self.assertEqual(compute_run_id({**archived, "view_repair_version": repair}), old_id)
        fresh = {**archived, "run_identity_version": 2, "view_repair_version": NON_PRICE_DIRECTION_REPAIR_V2}
        self.assertNotEqual(compute_run_id(fresh), old_id)
        self.assertNotEqual(compute_run_id(fresh), compute_run_id({**fresh, "view_repair_version": NON_PRICE_DIRECTION_REPAIR_VERSION}))


if __name__ == "__main__":
    unittest.main()
