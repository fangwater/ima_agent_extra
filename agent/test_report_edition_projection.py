"""Replay and source-proof guards for the zero-call edition projection."""
from copy import deepcopy
from datetime import date
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agent import report_edition_projection as edition
from agent.paths import ROOT, sha256


class EditionProjectionTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory(dir=ROOT / "tmp")
        self.addCleanup(self.directory.cleanup)
        self.folder = Path(self.directory.name)
        self.pdf = self.folder / "source.pdf"
        self.pdf.write_bytes(b"original source")
        self.pdf_sha = sha256(self.pdf)
        self.parent_path = self.folder / "bundle.json"
        self.route_path = self.folder / "route.json"
        self.route_path.write_text(json.dumps({"pdf_sha256": self.pdf_sha, "page_count": 3}))
        self.current = {"item_id": "current", "page_number": 1,
                        "review_status": "needs_revision", "review_reason": "source ambiguity",
                        "evidence": {"quote": "original"}, "diagnostics": ["pending"]}
        self.old = {"item_id": "old", "page_number": 2, "review_status": "verified",
                    "review_reason": None, "evidence": {"quote": "older"}, "diagnostics": []}
        self.parent = {"version": "test", "model": "archived-test", "pdf_sha256": self.pdf_sha,
                       "pdf_path": str(self.pdf), "page_count": 3, "facts": [],
                       "views": [self.current, self.old], "repair_needed": [self.current],
                       "review_omissions": ["historical unresolved omission"],
                       "counts": {"views_total": 2, "views_verified": 1,
                                  "views_code_validated": 0, "repair_needed": 1,
                                  "review_omissions": 1},
                       "skipped_pages": [], "usage": {"model_calls": 3, "input_tokens": 100}}
        self.write_parent()
        self.proof = {"cutoff_page": 2, "cover_issue_date": "2026-11-05",
                      "cover_masthead_template": "daily", "cover_products": ["rubber"],
                      "cover_page_text_sha256": "cover-hash",
                      "excluded_page_proofs": [{"page_number": 2, "issue_date": "2026-11-04",
                                                "masthead_template": "daily", "same_product": ["rubber"],
                                                "page_text_sha256": "old-hash"}],
                      "excluded_pages": {2}}

    def write_parent(self):
        self.parent_path.write_text(json.dumps(self.parent, ensure_ascii=False))

    def project(self, proof=None):
        with patch.object(edition, "_source_proofs", return_value=deepcopy(self.proof if proof is None else proof)):
            return edition.project_edition(self.parent_path, expected_sha=self.pdf_sha)

    def test_retains_exact_current_view_and_replays(self):
        child = self.project()
        self.assertEqual(child["views"], [self.current])
        self.assertEqual(child["repair_needed"], [self.current])
        self.assertEqual(child["report_edition_projection"]["excluded_item_ids"], ["old"])
        self.assertEqual(child["counts"]["views_total"], 1)
        self.assertEqual(child["counts"]["views_verified"], 0)
        self.assertEqual(child["counts"]["repair_needed"], 1)
        self.assertEqual(child["review_omissions"], self.parent["review_omissions"])
        self.assertEqual(child["counts"]["review_omissions"], 1)
        self.assertEqual(child["usage"]["model_calls"], 0)
        self.assertEqual(child["usage"]["source_extraction_usage"], self.parent["usage"])
        self.assertEqual(child["report_edition_projection"]["parent_sha256"], sha256(self.parent_path))
        with patch.object(edition, "_source_proofs", side_effect=lambda *_: deepcopy(self.proof)):
            self.assertEqual(edition.replay_projection(child), child)
            tampered = deepcopy(child)
            tampered["views"][0]["review_status"] = "verified"
            with self.assertRaisesRegex(ValueError, "replay differs"):
                edition.replay_projection(tampered)
            self.parent_path.write_text(self.parent_path.read_text() + " ")
            with self.assertRaisesRegex(ValueError, "parent bundle checksum differs"):
                edition.replay_projection(child)

    def test_no_old_view_pages_is_noop(self):
        self.parent["views"] = [self.current]
        self.parent["counts"]["views_total"] = 1
        self.parent["counts"]["views_verified"] = 0
        self.write_parent()
        self.assertIsNone(self.project())

    def test_expected_pdf_checksum_must_match(self):
        with self.assertRaisesRegex(ValueError, "Expected original PDF SHA differs"):
            edition.project_edition(self.parent_path, expected_sha="0" * 64)

    def test_later_view_without_proof_is_rejected(self):
        self.parent["views"].append({"item_id": "unproven", "page_number": 3,
                                     "review_status": "verified"})
        self.write_parent()
        with self.assertRaisesRegex(ValueError, "Later view lacks older-issue proof"):
            self.project()

    def test_source_proof_rejects_unproven_view_bearing_pages(self):
        class Page:
            def __init__(self, value):
                self.value = value
            def get_text(self, kind):
                return self.value

        class Document:
            def __enter__(self):
                return self
            def __exit__(self, *_):
                return False
            def __len__(self):
                return 3
            def __getitem__(self, index):
                return Page(["cover", "old", "unproven"][index])

        def header(page):
            text = page["text"]
            return {"cover": (date(2026, 11, 5), "daily"),
                    "old": (date(2026, 11, 4), "daily"),
                    "unproven": self.unproven_header}[text]

        def products(page):
            return ["rubber"] if page["text"] != "unproven" else self.unproven_products

        for label, header_value, product_value in (
            ("undated", (None, "daily"), ["rubber"]),
            ("later", (date(2026, 11, 6), "daily"), ["rubber"]),
            ("different product", (date(2026, 11, 3), "daily"), ["copper"]),
        ):
            with self.subTest(label=label):
                self.unproven_header = header_value
                self.unproven_products = product_value
                with patch.object(edition.pymupdf, "open", return_value=Document()), \
                     patch.object(edition, "_extract_header_date_and_masthead", side_effect=header), \
                     patch.object(edition, "_DAILY_MASTHEAD_CUE") as cue, \
                     patch.object(edition, "_detect_historical_daily_rolloff", return_value=2), \
                     patch.object(edition, "detect_page_products", side_effect=products), \
                     patch.object(edition, "_masthead_matches", return_value=True):
                    cue.search.return_value = True
                    with self.assertRaisesRegex(ValueError, "Unproven view-bearing page"):
                        edition._source_proofs(self.pdf, self.pdf_sha, 3, {2, 3})


if __name__ == "__main__":
    unittest.main()
