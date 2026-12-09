"""Store CAS and review preservation for report-edition projections."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock

from agent.luna_digest_v2_store import _edition_projection_state, compute_run_id
from agent.repair_non_price_directions import VIEW_FIELDS
from agent.paths import ROOT, sha256


class ReportEditionStoreTests(unittest.TestCase):
    def test_idempotent_and_superseded_return_before_parent_read(self):
        bundle = {"pdf_sha256": "a" * 64, "report_edition_projection": {
            "parent_run": "parent", "parent_bundle": "missing.json", "parent_sha256": "bad"}}
        conn = MagicMock()
        conn.execute.return_value.fetchone.return_value = {"run_id": "new", "products": []}
        self.assertEqual(_edition_projection_state(conn, bundle, "new", lock=False), "already_published")
        self.assertEqual(_edition_projection_state(conn, bundle, "other", lock=False), "parent_superseded")

    def test_rejects_parent_review_change(self):
        with TemporaryDirectory(dir=ROOT / "tmp") as tmp:
            path = Path(tmp) / "parent.json"
            parent_view = {key: None for key in VIEW_FIELDS}
            parent_view.update(item_id="v1", page_number=1, template_statement=None,
                               review_status="code_validated", review_reason=None,
                               diagnostics=[], evidence={}, driver_tags=[],
                               horizon_start="null", horizon_end="null")
            parent = {"version": "v1", "model": "test", "pdf_sha256": "a" * 64,
                      "facts": [], "views": [parent_view]}
            path.write_text(json.dumps(parent))
            parent_run = compute_run_id(parent)
            bundle = {"pdf_sha256": parent["pdf_sha256"], "report_edition_projection": {
                "parent_run": parent_run, "parent_bundle": str(path.relative_to(ROOT)),
                "parent_sha256": sha256(path)}}
            conn = MagicMock()
            conn.execute.return_value.fetchone.return_value = {"run_id": parent_run, "products": []}
            stored = {**parent_view, "review_status": "verified", "horizon_start": None,
                      "horizon_end": None}
            conn.execute.return_value.fetchall.side_effect = [[], [stored]]
            with self.assertRaisesRegex(ValueError, "review_status"):
                _edition_projection_state(conn, bundle, "successor", lock=False)
            stored["review_status"] = "code_validated"
            conn.execute.return_value.fetchall.side_effect = [[], [stored]]
            self.assertIsNone(_edition_projection_state(conn, bundle, "successor", lock=False))
            stored["horizon_start"] = "2025-12-11"
            conn.execute.return_value.fetchall.side_effect = [[], [stored]]
            with self.assertRaisesRegex(ValueError, "horizon_start"):
                _edition_projection_state(conn, bundle, "successor", lock=False)


if __name__ == "__main__":
    unittest.main()
