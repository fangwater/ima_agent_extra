"""A repeated rating belongs to its actual row in the ruled original."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import pymupdf

from agent.luna_digest_v2_contract import VIEW_GUARD_V10, page_extraction_schema
from agent.luna_digest_v2_reproject import build_pages_from_route, reproject_bundle_dir
from agent.luna_digest_v2_runner import run_document_v2
from agent.luna_digest_v2_store import compute_run_id
from agent.paths import ROOT, read_json, sha256, write_json
from agent.product_outlook_grid import project_candidate, read_grid
from agent.view_projection_policy import LEGACY_VERSION, VERSION_KEY


class ProductOutlookGridTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        digest = "0e7bd84bec06b5dbf37d7ff3dbd4d003886cb2d5e142fe10ab731ca51f86c632"
        directory = ROOT / "data/digest_v2/luna-digest-v2.6-text-views-runner--rust_http-gpt-6-luna" / digest
        if not (directory / "bundle.json").exists():
            raise unittest.SkipTest("Original multi-product report fixture unavailable")
        parent = read_json(directory / "bundle.json")
        cls.pdf = ROOT / parent["pdf_path"]
        cls.digest = digest
        assert sha256(cls.pdf) == digest
        cls.row = next(v for v in parent["views"] if v["subject"] == "集运欧线" and v["page_number"] == 4)
        cls.page = build_pages_from_route(read_json(directory / "route.json"))[0][4]
        cls.options = {"report_products": ["氧化铝", "焦煤"], "view_guard_version": VIEW_GUARD_V10}
        with pymupdf.open(cls.pdf) as doc:
            cls.length = len(doc)
            cls.grid = read_grid(doc[3])

    def candidate(self, row, grid=None):
        return project_candidate(row, self.page, self.grid if grid is None else grid, self.digest, self.options)

    def test_original_rating_and_signed_research_source(self):
        self.assertIn("股指期货", self.row["evidence"]["matched_text"])
        item, proof = self.candidate(self.row)
        cells = item["evidence"]["table_cells"]
        self.assertEqual((cells["product"]["text"], cells["rating"]["text"]), ("集运欧线", "震荡"))
        self.assertIn("旺季转淡", cells["logic"]["text"])
        self.assertEqual(proof["source_proof"]["cover_owner"]["text"], self.row["attribution_name"])
        self.assertEqual(item["price_direction"], "range")
        self.assertEqual(item["horizon_bucket"], "short_term")

    def test_same_label_cannot_bind_another_product_time_or_forecast(self):
        for delta in ({"target_product": "铜"}, {"driver_tags": ["光伏需求"]}, {"attribution_name": "张晓君"},
                      {"statement": "集运欧线短期震荡，之后走强。"}, {"horizon_text": "长期"},
                      {"quote": "震荡上涨"}, {"target_zone": "1300"}, {"diagnostics": ["quote_not_found_on_page"]}):
            with self.subTest(delta=delta):
                self.assertIsNone(self.candidate({**self.row, **delta}))
        grid = deepcopy(self.grid)
        grid["rows"][self.row["target_product"]] *= 2
        self.assertIsNone(self.candidate(self.row, grid))

    def test_morning_summary_rating_requires_a_single_authored_row(self):
        digest = "88919e49d2d99ea0622004c85cb4a1f14fbb668bf74681e43eb147a3be5a4707"
        directory = ROOT / "data/digest_v2/luna-digest-v2.6-text-views-runner--rust_http-gpt-6-luna" / digest
        if not (directory / "bundle.json").is_file():
            self.skipTest("Original morning-summary fixture unavailable")
        parent = read_json(directory / "bundle.json")
        page = build_pages_from_route(read_json(directory / "route.json"))[0][2]
        pdf = ROOT / parent["pdf_path"]
        self.assertEqual(sha256(pdf), digest)
        with pymupdf.open(pdf) as source:
            for row in parent["views"]:
                if row["item_id"] not in {"v2-view-2-a029f99893c72868", "v2-view-2-5515177adc7acc43"}:
                    continue
                result = project_candidate(row, page, None, digest, self.options, physical=source[1])
                if row["subject"] == "焦炭":
                    self.assertIsNone(result)  # The rating cannot establish the separate driver tags.
                else:
                    recovered, proof = result
                    self.assertEqual(recovered["evidence"]["table_cells"]["product"]["text"], row["target_product"])
                    self.assertIn("表", proof["source_proof"]["table_title"]["text"])

    def test_fresh_and_frozen_views_follow_their_own_grid_policy(self):
        page_no = self.row["page_number"]
        pages = [{"page_number": n, "text": "", "blocks": []} for n in range(1, self.length + 1)]
        pages[page_no - 1] = self.page
        prepared = {"sha256": self.digest, "pdf_path": str(self.pdf), "page_count": len(pages), "pages": pages}
        keys = page_extraction_schema()["properties"]["views"]["items"]["required"]
        raw = {k: self.row.get(k) for k in keys}

        def extraction(prompt, schema, model, **kwargs):
            return {"pages": [{"page_number": page_no, "page_role": "viewpoint_summary", "views": [raw]}]}, {}

        with TemporaryDirectory(dir=ROOT / "tmp") as temp:
            root = Path(temp)
            runs = []
            for name in ("new", "original"):
                directory = root / name
                if name == "original":
                    pinned = read_json(root / "new/view_repair_version.json")
                    write_json(directory / "view_repair_version.json", {**pinned, VERSION_KEY: LEGACY_VERSION})
                bundle = run_document_v2(self.pdf, directory, prepared=prepared, expected_sha256=self.digest,
                                         transport=extraction, run_review=False, views_only=True,
                                         enable_recall_probe=False, enable_view_patch=False,
                                         report_products=self.options["report_products"])
                supplied = {} if name == "new" else {"report_products": self.options["report_products"]}
                replay = reproject_bundle_dir(directory, **supplied)
                if name == "new":
                    with self.assertRaisesRegex(ValueError, "frozen extraction context"):
                        reproject_bundle_dir(directory, report_products=["生猪"])
                self.assertEqual(bundle["views"], replay["views"])
                self.assertEqual(compute_run_id(bundle), compute_run_id(replay))
                runs.append(bundle)
            new, old = runs
            self.assertEqual(new["views"][0]["review_status"], "review_required")
            self.assertEqual(new["views"][0]["evidence"]["table_cells"]["product"]["text"], "集运欧线")
            self.assertIn("股指期货", old["views"][0]["evidence"]["matched_text"])
            self.assertEqual(old["views"][0]["review_status"], "needs_code_repair")
            self.assertNotEqual(compute_run_id(new), compute_run_id(old))
