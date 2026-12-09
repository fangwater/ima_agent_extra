from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import pymupdf

from agent.cached_view_evidence import load_cached_view_pages
from agent.historical_price_field_correction import DIAGNOSTIC, PENDING, analyze, reconcile_initial_views, surface
from agent.historical_price_field_revision import replay_price_field_revisions
from agent.history_claim_projection import _archived_route
from agent.luna_digest_v2_contract import NON_PRICE_DIRECTION_REPAIR_VERSION, NON_PRICE_DIRECTION_REPAIR_V2, page_extraction_schema
from agent.luna_digest_v2_reproject import reproject_bundle_dir
from agent.luna_digest_v2_runner import run_document_v2
from agent.luna_digest_v2_store import compute_run_id
from agent.paths import ROOT, local_path, read_json, write_json
from agent.view_projection_policy import LEGACY_VERSION, VERSION_KEY

DATA = ROOT / "data/agent_improvements/historical-physical-price-field-v1"


class PriceFieldCorrectionTest(unittest.TestCase):
    def setUp(self):
        if not (DATA / "price-field-correction-physical-replay.json").is_file():
            self.skipTest("Physical price field correction archive unavailable")
        self.record = next(
            item for item in read_json(DATA / "price-field-correction-physical-replay.json")
            if item["result"] == "partial_correction" and item["row"]["target_product"] == "苹果"
        )
        self.row = self.record["row"]
        self.bundle_path = local_path(self.row["bundle_path"])
        self.source = read_json(self.bundle_path)
        self.pdf = local_path(self.source["pdf_path"])
        self.number = self.row["page_number"]
        route, _, _ = _archived_route(self.bundle_path, self.source)
        self.pages = load_cached_view_pages(
            route, self.record["pdf_sha256"], page_numbers={self.number}, include_table_geometry=True,
        )

    def test_partial_correction_retains_evidence_and_other_fields(self):
        row = self.row
        original = deepcopy(row)
        rows = reconcile_initial_views([row], self.pages, self.pdf, self.record["pdf_sha256"],
                                       {"report_products": row["products"]})
        repaired, = rows
        self.assertEqual(row, original)
        self.assertEqual(repaired["review_status"], "needs_code_repair")
        self.assertEqual(repaired["diagnostics"], [PENDING])
        self.assertIsNone(repaired["price_direction"])
        self.assertEqual(repaired["code_repairs"][-1], self.record["proof"])
        self.assertEqual({key for key in row if repaired[key] != row[key]},
                         {"price_direction", "diagnostics", "review_reason"})

    def test_market_meaning_scope_and_mixed_predicates_remain_pending(self):
        baseline = self.row["quote"].rstrip("。")
        for quote in (baseline + "，盘面短期偏弱。", baseline + "，首轮提降开启。",
                      "若供应回升，" + baseline + "。", "据机构称，" + baseline + "。",
                      "苹果基本面偏弱，短期仍有上方空间。", "苹果需求萎缩，苹果走弱。"):
            with self.subTest(quote=quote):
                self.assertIsNone(surface({**self.row, "quote": quote, "statement": quote})[1])
        self.assertIsNone(surface({**self.row, "statement": baseline.replace("偏弱", "改善")})[1])
        self.assertIsNone(surface({**self.row, "diagnostics": [DIAGNOSTIC, "other"]})[1])

    def test_legacy_article_price_shortcuts_do_not_clear(self):
        cases = DATA / "existing-rule-comparison.json"
        if not cases.is_file():
            self.skipTest("Historical comparison cases unavailable")
        for item in read_json(cases)["invalid_blanket_clearance_examples"]:
            with self.subTest(quote=item["quote"]):
                bundle = read_json(local_path(item["bundle_path"]))
                row = next(row for row in bundle["views"] if row["item_id"] == item["item_id"])
                self.assertEqual(row["quote"], item["quote"])
                self.assertEqual(row["diagnostics"], [DIAGNOSTIC])
                self.assertIsNone(surface(row)[1])

    def test_table_overlap_and_false_native_block_fail(self):
        page = self.pages[self.number]
        bbox = self.row["evidence"]["bboxes"][0]
        tables = [{"bbox": list(bbox)}]
        with pymupdf.open(self.pdf) as physical:
            normal, proof = analyze(self.row, page, self.row["products"], physical[self.number - 1])
            self.assertEqual(normal, "partial_correction")
            self.assertIsNotNone(proof)
            self.assertEqual(analyze(self.row, {**page, "tables": tables}, self.row["products"],
                                     physical[self.number - 1])[0], "table_or_rating_context")
            wrong = deepcopy(self.row)
            wrong["evidence"]["matched_text"] += "苹果期价下跌。"
            self.assertEqual(analyze(wrong, page, self.row["products"], physical[self.number - 1])[0],
                             "original_context_changed")

    def test_first_projection_preserves_old_v2_replay_and_rejects_its_false_positive(self):
        comparison = DATA / "existing-rule-comparison.json"
        if not comparison.is_file():
            self.skipTest("Historical comparison cases unavailable")
        counterexample = next(item for item in read_json(comparison)["invalid_blanket_clearance_examples"]
                              if "玉米仍会走强" in item["quote"])
        examples = [
            ({"bundle_path": self.row["bundle_path"], "item_id": self.row["item_id"], "products": self.row["products"]}, True),
            ({**counterexample, "products": ["玉米"]}, False),
        ]
        fields = page_extraction_schema()["properties"]["views"]["items"]["required"]
        for example, correction_expected in examples:
            path = local_path(example["bundle_path"])
            original = read_json(path)
            row = next(row for row in original["views"] if row["item_id"] == example["item_id"])
            pdf = local_path(original["pdf_path"])
            digest = original["pdf_sha256"]
            route, _, _ = _archived_route(path, original)
            number = row["page_number"]
            selected = load_cached_view_pages(route, digest, page_numbers={number}, include_table_geometry=True)
            pages = [{"page_number": n, "text": "", "blocks": []} for n in range(1, original["page_count"] + 1)]
            pages[number - 1] = selected[number]
            prepared = {"sha256": digest, "pdf_path": str(pdf), "page_count": len(pages), "pages": pages}

            def extraction(prompt, schema, model, **_kwargs):
                return {"pages": [{"page_number": number, "page_role": "viewpoint_summary",
                                    "views": [{key: row.get(key) for key in fields}]}]}, {}

            with self.subTest(quote=row["quote"]), TemporaryDirectory(dir=ROOT / "tmp") as folder:
                fresh, frozen = Path(folder) / "fresh", Path(folder) / "frozen"
                run_options = dict(prepared=prepared, expected_sha256=digest, transport=extraction,
                                   run_review=False, text_only=True, views_only=True, enable_recall_probe=False,
                                   enable_view_patch=False, report_products=example["products"])
                current = run_document_v2(pdf, fresh, **run_options)
                config = read_json(fresh / "view_repair_version.json")
                write_json(frozen / "view_repair_version.json", {
                    **config, VERSION_KEY: LEGACY_VERSION, "view_repair_version": NON_PRICE_DIRECTION_REPAIR_V2,
                })
                legacy = run_document_v2(pdf, frozen, **run_options)
                self.assertEqual(current["view_repair_version"], NON_PRICE_DIRECTION_REPAIR_VERSION)
                self.assertEqual(legacy["view_repair_version"], NON_PRICE_DIRECTION_REPAIR_V2)
                for directory, run in ((fresh, current), (frozen, legacy)):
                    replay = reproject_bundle_dir(directory)
                    self.assertEqual(replay["views"], run["views"])
                    self.assertEqual(compute_run_id(replay), compute_run_id(run))
                self.assertEqual(len(current["views"]), 1, (current["stage_failures"], current["skipped_pages"], current["views_prefiltered_pages"]))
                actual, = current["views"]
                frozen_row, = legacy["views"]
                self.assertEqual(actual["diagnostics"], [PENDING if correction_expected else DIAGNOSTIC])
                self.assertEqual(actual["price_direction"], None if correction_expected else row["price_direction"])
                self.assertEqual(frozen_row["diagnostics"], [DIAGNOSTIC if correction_expected else PENDING])
                self.assertEqual(frozen_row["price_direction"], row["price_direction"] if correction_expected else None)

    def test_child_replays_and_rejects_tampered_proof(self):
        if not (DATA / "candidates.json").is_file():
            self.skipTest("Partial price revision archive unavailable")
        candidate = next(row for row in read_json(DATA / "candidates.json")
                         if row["run_id"] and self.row["item_id"] in row["item_ids"])
        bundle = read_json(local_path(candidate["path"]))
        self.assertEqual(replay_price_field_revisions(bundle), bundle)
        altered = deepcopy(bundle)
        altered["revision_projection"]["proofs"][self.row["item_id"]]["remaining_checks"] = []
        with self.assertRaisesRegex(ValueError, "does not reproduce"):
            replay_price_field_revisions(altered)
