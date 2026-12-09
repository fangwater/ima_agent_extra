from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np
import pymupdf
from PIL import Image

from .historical_edition_identity_preflight import inspect
from .luna_digest_tools import PdfEvidenceTools
from .paths import ROOT, local_path, read_json
from .raster_masthead_date import _alphabet, _decode, read_cover


class RasterMastheadDateTests(unittest.TestCase):
    def test_exact_alphabets_separate_every_digit_and_date_marker(self):
        for name, cell in (("raster_masthead_date_glyphs.png", 128), ("raster_masthead_date_visible.png", 96)):
            with self.subTest(atlas=name), Image.open(Path(__file__).with_name(name)) as atlas:
                pixels = np.asarray(atlas.convert("L")) < 128
                lookup = _alphabet(name, cell)
                for i, letter in enumerate("0123456789年月日"):
                    mask = pixels[i*cell:(i+1)*cell, :cell]
                    self.assertEqual(_decode(mask, lookup), letter)
                    wrong = mask.copy()
                    wrong[0, 0] = True
                    self.assertIsNone(_decode(wrong, lookup))


class OriginalCopperCoverTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.digest = "34124967cbfcb0280e29916edb6a8ab874eb217a24dde3285777703b235eb2d1"
        folder = ROOT / "data/digest_v2/luna-digest-v2.6-text-views-runner--rust_http-gpt-6-luna"
        bundle = folder / cls.digest / "bundle.json"
        if not bundle.is_file():
            raise unittest.SkipTest("Archived dated copper report unavailable")
        cls.path = local_path(read_json(bundle)["pdf_path"])

    def test_hash_pinned_page_tool_reads_the_visible_edition(self):
        with TemporaryDirectory(dir=ROOT / "tmp") as tmp:
            tool = PdfEvidenceTools(self.path, self.digest, tmp)
            entry = tool.page_info(1)
            self.assertEqual(entry["source_sha256"], self.digest)
            cover = entry["printed_cover_issue"]
            self.assertEqual((cover["date"], cover["printed"]), ("2025-01-15", "2025年1月15日"))
            self.assertEqual([i["text"] for i in cover["tokens"]], ["2025", "年", "1", "月", "15", "日"])
            self.assertNotIn("printed_cover_issue", tool.page_info(2))

    def test_body_membership_and_catalog_conflicts_remain_separate(self):
        for reason, day, expected in (
            ("historical_edition_unproved", "2025-01-15", "no_exact_header_pair_or_continuous_pagination"),
            ("historical_edition_unproved", "2025-01-16", "cover_issue_conflicts_with_catalog"),
            ("historical_daily_compilation_tail", "2025-01-15", "explicit_archived_older_edition_exclusion"),
        ):
            item = {"pdf_sha256": self.digest, "report_date": day, "page_number": 2,
                    "reason": reason, "item_id": "frozen", "run_id": "fixture", "kind": "views"}
            record, = inspect((self.path, [item]))
            self.assertEqual(record["disposition"], expected)
            self.assertIsNone(record["proof"])
            self.assertEqual(record["printed_cover_issue"]["date"], "2025-01-15")

    def test_occluded_appended_or_conflicting_text_is_rejected(self):
        for change in ("cover_day", "append_note", "other_issue", "rotate"):
            with self.subTest(change=change), pymupdf.open(self.path) as doc:
                page = doc[0]
                proof = read_cover(page)
                day = pymupdf.Rect(proof["tokens"][4]["bbox"]) * pymupdf.Matrix(page.rect.width, page.rect.height)
                if change == "cover_day":
                    page.draw_rect(day, color=None, fill=(1, 1, 1))
                elif change == "append_note":
                    page.insert_text((day.x1 + 65, day.y1 - 2), "-2025", fontsize=18)
                elif change == "other_issue":
                    page.insert_text((20, 80), "2024-12-31", fontsize=14)
                else:
                    page.set_rotation(90)
                self.assertIsNone(read_cover(page))

    def test_broken_optional_image_keeps_the_native_page_readable(self):
        with TemporaryDirectory(dir=ROOT / "tmp") as tmp:
            tool = PdfEvidenceTools(self.path, self.digest, tmp)
            with patch.object(pymupdf.Page, "get_image_info", side_effect=RuntimeError("broken PDF image")):
                page = tool.page_info(1)
            self.assertTrue(page["text_blocks"])
            self.assertNotIn("printed_cover_issue", page)
