import hashlib
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pymupdf

from agent.luna_digest_tools import PdfEvidenceError, PdfEvidenceTools, PROJECT_ROOT


class PdfEvidenceToolsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(PROJECT_ROOT / "tmp/luna_digest_tools_tests")
        cls.tmp.mkdir(parents=True, exist_ok=True)
        cls.pdf_path = cls.tmp / "synthetic_two_column.pdf"
        doc = pymupdf.open()
        page1 = doc.new_page(width=612, height=792)
        page1.insert_text((55, 70), "Left column: aluminum demand outlook")
        page1.insert_text((55, 100), "Contact telephone 021-5555-0101")
        page1.insert_text((55, 130), "Left column continuation")
        page1.insert_text((330, 70), "Right column: inventory remained stable")
        page1.insert_text((330, 100), "Right column continuation")
        page2 = doc.new_page(width=612, height=792)
        page2.insert_text((55, 70), "Second physical page, separate evidence")
        doc.save(cls.pdf_path)
        doc.close()
        cls.digest = hashlib.sha256(cls.pdf_path.read_bytes()).hexdigest()
        cls.out = cls.tmp / "resources"

    def make_tools(self):
        return PdfEvidenceTools(self.pdf_path, self.digest, self.out)

    def test_manifest_lists_all_physical_pages_and_readability(self):
        manifest = self.make_tools().manifest()
        self.assertEqual(manifest["physical_page_count"], 2)
        self.assertEqual([p["page"] for p in manifest["pages"]], [1, 2])
        self.assertTrue(all(p["readability"] == "readable_text" for p in manifest["pages"]))
        self.assertEqual(manifest["source_sha256"], self.digest)

    def test_exact_text_search_and_page_bounds(self):
        found = self.make_tools().find_text("021-5555-0101", page_range=[1, 1])
        self.assertEqual(found["match_count"], 1)
        self.assertIn("Contact telephone 021-5555-0101", found["matches"][0]["quote"])
        self.assertFalse(found["matches"][0]["quote_is_exact_native_literal"])
        self.assertEqual(found["matches"][0]["quote_kind"], "native_layout_block_reconstruction")
        self.assertEqual(self.make_tools().find_text("021-5555-0101", [2, 2])["match_count"], 0)

    def test_find_text_limit_truncates_only_when_an_extra_match_exists(self):
        tools = self.make_tools()
        exact = tools.find_text("separate evidence", [2, 2], limit=1)
        self.assertFalse(exact["truncated"])
        self.assertFalse(exact["results_truncated"])
        more = tools.find_text("column", [1, 1], limit=1)
        self.assertTrue(more["truncated"])
        self.assertTrue(more["results_truncated"])

    def test_stable_evidence_ids(self):
        one = self.make_tools().page_info(1)
        two = self.make_tools().page_info(1)
        self.assertEqual([b["evidence_id"] for b in one["text_blocks"]],
                         [b["evidence_id"] for b in two["text_blocks"]])

    def test_region_returns_context_and_full_page_image(self):
        tools = self.make_tools()
        result = tools.get_region(1, [0.04, 0.09, 0.4, 0.15], context_blocks=1)
        self.assertGreaterEqual(result["image"]["width_px"], 1200)
        self.assertEqual(result["image"]["render_scope"], "complete_physical_page_fallback")
        self.assertTrue((tools.output_dir / result["image"]["path"]).is_file())
        quotes = [b["quote"] for b in result["context_blocks_returned"]]
        self.assertTrue(any("Contact telephone" in q for q in quotes))
        self.assertFalse(any("Right column" in q for q in quotes))
        self.assertFalse(result["column_identity_verified"])
        self.assertIn("not certified continuous literal", result["coverage_note"])

    def test_adjacent_column_context_is_separated_by_page_geometry(self):
        path = self.tmp / "adjacent_columns.pdf"
        doc = pymupdf.open()
        page = doc.new_page(width=612, height=792)
        page.insert_text((45, 80), "LEFT selected paragraph")
        page.insert_text((45, 110), "LEFT next paragraph")
        page.insert_text((285, 80), "RIGHT adjacent column")
        page.insert_text((285, 110), "RIGHT next paragraph")
        doc.save(path)
        doc.close()
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        result = PdfEvidenceTools(path, digest, self.out).get_region(1, [0.05, 0.07, 0.42, 0.13], context_blocks=2)
        quotes = [item["quote"] for item in result["context_blocks_returned"]]
        self.assertTrue(any("LEFT" in q for q in quotes))
        self.assertFalse(any("RIGHT" in q for q in quotes))
        self.assertFalse(result["column_identity_verified"])

    def test_rejects_forged_hash_unsafe_paths_and_bad_parameters(self):
        with self.assertRaises(PdfEvidenceError):
            PdfEvidenceTools(self.pdf_path, "0" * 64, self.out)
        with self.assertRaises(PdfEvidenceError):
            PdfEvidenceTools("/etc/passwd", hashlib.sha256(b"").hexdigest(), self.out)
        outside_link = self.tmp / "outside_output_link"
        outside_link.unlink(missing_ok=True)
        outside_link.symlink_to("/tmp", target_is_directory=True)
        with self.assertRaises(PdfEvidenceError):
            PdfEvidenceTools(self.pdf_path, self.digest, outside_link)
        tools = self.make_tools()
        for call in (
            lambda: tools.page_info(True),
            lambda: tools.get_region(1, [0, 0, float("nan"), 1]),
            lambda: tools.get_region(1, [0, 0, 1, 1], True),
            lambda: tools.find_text("x", page_range=[1, 2], limit=True),
            lambda: tools.dispatch("shell", {"cmd": "whoami"}),
            lambda: tools.dispatch("page_info", {"page": 1, "path": "/etc/passwd"}),
        ):
            with self.assertRaises(PdfEvidenceError):
                call()

    def test_rechecks_source_hash_and_enforces_manifest_page_budget(self):
        path = self.tmp / "mutable.pdf"
        path.write_bytes(self.pdf_path.read_bytes())
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        tools = PdfEvidenceTools(path, digest, self.out)
        path.write_bytes(path.read_bytes() + b"changed")
        with self.assertRaisesRegex(PdfEvidenceError, "changed after initialization"):
            tools.page_info(1)

        bounded = self.make_tools()
        bounded._pages = 301
        with self.assertRaisesRegex(PdfEvidenceError, "manifest page budget exceeded"):
            bounded.manifest()

    def test_render_rejects_extreme_aspect_ratio(self):
        path = self.tmp / "extreme_aspect.pdf"
        doc = pymupdf.open()
        doc.new_page(width=4000, height=300)
        doc.save(path)
        doc.close()
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        tools = PdfEvidenceTools(path, digest, self.out)
        with self.assertRaisesRegex(PdfEvidenceError, "aspect ratio"):
            tools.get_region(1, [0, 0, 1, 1])

    def test_table_candidates_return_bounded_native_layout_cells(self):
        path = self.tmp / "synthetic_table.pdf"
        doc = pymupdf.open()
        page = doc.new_page(width=612, height=792)
        xs, ys = [50, 200, 350], [100, 140, 180]
        for x in xs:
            page.draw_line((x, ys[0]), (x, ys[-1]), width=1)
        for y in ys:
            page.draw_line((xs[0], y), (xs[-1], y), width=1)
        page.insert_text((60, 125), "PLATINUM")
        page.insert_text((210, 125), "SPOT PRICE")
        page.insert_text((60, 165), "PALLADIUM")
        page.insert_text((210, 165), "1500 USD/OZ")
        doc.save(path)
        doc.close()
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        tools = PdfEvidenceTools(path, digest, self.out)
        result = tools.dispatch("table_candidates", {"page": 1})
        self.assertEqual(result["status"], "candidates_found")
        candidate = result["tables"][0]
        self.assertTrue(candidate["candidate_only"])
        self.assertGreaterEqual(candidate["row_count"], 2)
        self.assertGreaterEqual(candidate["column_count"], 2)
        self.assertTrue(any(cell["text"] for cell in candidate["cells"]))
        self.assertTrue(all("bbox_pt" in cell for cell in candidate["cells"]))
        with self.assertRaises(PdfEvidenceError):
            tools.dispatch("table_candidates", {"page": 1, "path": "/tmp/x"})

    def test_table_candidates_empty_is_explicit_for_plain_page(self):
        result = self.make_tools().table_candidates(2)
        self.assertEqual(result["status"], "no_candidates")
        self.assertEqual(result["tables"], [])

    def test_table_candidate_cell_budget_is_explicitly_truncated(self):
        tools = self.make_tools()
        too_large = SimpleNamespace(row_count=601, col_count=1, bbox=(0, 0, 10, 10))
        fake_page = SimpleNamespace(find_tables=lambda: SimpleNamespace(tables=[too_large]))
        with patch.object(tools, "_page", return_value=fake_page):
            result = tools.table_candidates(1)
        self.assertTrue(result["truncated"])
        self.assertTrue(result["tables"][0]["truncated"])
        self.assertEqual(result["tables"][0]["truncation_reason"], "cell_count_budget")
        self.assertEqual(result["tables"][0]["cells"], [])

    def test_text_and_render_budgets_reject_without_partial_content(self):
        tools = self.make_tools()
        fake_blocks = [{"text": "x" * 50_001}]
        with patch.object(tools, "_blocks", return_value=fake_blocks):
            with self.assertRaisesRegex(PdfEvidenceError, "text output budget"):
                tools.page_info(1)

        path = self.tmp / "oversize_page.pdf"
        doc = pymupdf.open()
        doc.new_page(width=5000, height=5000)
        doc.save(path)
        doc.close()
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        oversized = PdfEvidenceTools(path, digest, self.out)
        rendered = oversized.get_region(1, [0, 0, 1, 1])
        self.assertLessEqual(rendered["image"]["width_px"] * rendered["image"]["height_px"], 16_000_000)
        self.assertLessEqual(max(rendered["image"]["width_px"], rendered["image"]["height_px"]), 12_000)


if __name__ == "__main__":
    unittest.main()
