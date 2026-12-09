from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import pymupdf

from .historical_character_quote_binding import OriginalCharacterIndex
from .historical_quote_claim_identity import _prove_pair, _stage_outputs
from .luna_digest_initial import _hash
from .luna_digest_v2_contract import project_page_extraction
from .luna_digest_v2_router import stable_item_id
from .paths import ROOT, write_json


class QuoteClaimIdentityTest(unittest.TestCase):
    quote = "白糖现货市场报价为6500元/吨。"
    origin = "本报告第一部分讨论库存变化、市场流动性与采购策略。供应逐步改善，交易需要继续关注下游订单。"
    origin_more = "相关政策与仓储条件仍存在不确定因素，企业以保证生产安排和控制风险为主要目标。"
    digest = "a" * 64

    def rows(self):
        return {"kind": "observed", "subject": "白糖现货", "metric": "现货价格", "metric_category": "price",
                "raw_value_text": "6500", "value": "6500", "unit": "元/吨", "measure_type": "level",
                "comparison_kind": "unknown", "comparison_basis_text": None, "period_text": None, "asof": None,
                "source_name": None, "source_role": "unknown", "statement": self.quote, "quote": self.quote}

    def fixture(self, repeat=False):
        doc = pymupdf.open()
        self.addCleanup(doc.close)
        p1 = doc.new_page()
        p1.insert_text((30, 50), self.origin, fontsize=9, fontname="china-s")
        p1.insert_text((30, 70), self.origin_more, fontsize=9, fontname="china-s")
        p1.insert_text((30, 90), self.origin_more, fontsize=9, fontname="china-s")
        if repeat:
            p1.insert_text((30, 120), self.quote, fontsize=9, fontname="china-s")
        p2 = doc.new_page()
        p2.insert_text((30, 50), self.quote, fontsize=9, fontname="china-s")
        pages = {
            2: {"page_number": 2, "blocks": [{"id": "p2-b0", "bbox": [.01, .01, .9, .2], "text": self.quote}]}
        }
        raw = self.rows()
        canonical, = project_page_extraction({"facts": [raw]}, pages[2], self.digest)["facts"]
        canonical["review_status"] = "verified"
        pending = {**raw, "page_number": 1, "item_id": "pending", "diagnostics": ["quote_not_found_on_page"],
                   "review_status": "needs_code_repair", "evidence": None}
        stage = {"stage": "fixture", "source_pages": {
            1: {"page_number": 1, "blocks": [{"text": self.origin}, {"text": self.origin_more},
                                             {"text": self.origin_more}]},
            2: {"page_number": 2, "blocks": [{"text": self.quote}]},
        }, "raw_page_numbers": [1, 2]}
        raw_stages = {"pending": [(1, raw, "facts", stage)], canonical["item_id"]: [(2, raw, "facts", stage)]}
        return pending, canonical, "facts", raw_stages, doc, OriginalCharacterIndex(doc), {1, 2}, pages, self.digest

    def test_same_original_request_source_and_all_fields_can_prove_wrong_page_copy(self):
        outcome, proof = _prove_pair(*self.fixture())
        self.assertEqual(outcome, "strict_request_page_duplicate")
        self.assertEqual(proof["canonical_page"], 2)
        self.assertEqual(proof["original_declared_page"], 1)
        self.assertFalse(proof["admission"])
        self.assertIn("canonical_normal_projection_sha256", proof)
        self.assertEqual(set(proof["input_page_sha256"]), {"1", "2"})

    def test_independent_physical_repeat_does_not_deduplicate(self):
        outcome, proof = _prove_pair(*self.fixture(repeat=True))
        self.assertEqual(outcome, "unique_physical_target_anchor_unproved")
        self.assertIsNone(proof)

    def test_changed_role_and_independent_requested_page_fail(self):
        args = list(self.fixture())
        pending, canonical, _, raw_stages = args[:4]
        second_old, raw, kind, stage = raw_stages[canonical["item_id"]][0]
        raw_stages[canonical["item_id"]] = [(second_old, {**raw, "source_role": "reported_by"},
                                            kind, stage)]
        self.assertEqual(_prove_pair(*args)[0], "original_extraction_fields_differ")
        raw_stages[canonical["item_id"]] = [(second_old, raw, kind, {**stage, "stage": "another-request"})]
        self.assertEqual(_prove_pair(*args)[0], "same_original_request_or_declared_pages_unproved")
        args = list(self.fixture())
        args[3][pending["item_id"]][0][3]["source_pages"][1]["blocks"].append({"text": self.quote})
        self.assertEqual(_prove_pair(*args)[0], "quote_repeated_across_supplied_pages")

    def test_view_only_archive_request_and_receipt_hashes_are_covered(self):
        raw = self.rows()
        with TemporaryDirectory(dir=ROOT / "tmp") as temp:
            route = Path(temp) / "route.json"
            stage = route.parent / "stages" / "text-views-chunk-0"
            prompt = 'Input JSON follows:\n{"pages":[{"page_number":1,"blocks":[]}]}'
            request = {"prompt_sha256": _hash(prompt), "images": [], "simulation": False}
            digest = _hash(request)
            write_json(stage / "request.json", {**request, "prompt": prompt, "request_sha256": digest})
            response = {"status": "returned", "request_sha256": digest,
                        "response": {"pages": [{"page_number": 1, "facts": [raw]}]}}
            write_json(stage / "receipt.json", response)
            iid = stable_item_id("v2-fact", self.digest, 1, raw)
            self.assertIn(iid, _stage_outputs(route, self.digest, {iid}))
            write_json(stage / "receipt.json", {**response, "request_sha256": "0" * 64})
            self.assertEqual(_stage_outputs(route, self.digest, {iid}), {})

    def test_marked_runner_and_frozen_replay_merge_only_same_request_copy(self):
        from .historical_quote_claim_identity import FRESH_VERSION, FRESH_VERSION_KEY
        from .luna_digest_v2_reproject import reproject_bundle_dir
        from .luna_digest_v2_runner import models, run_document_v2
        from .luna_digest_v2_store import compute_run_id
        from .paths import read_json, sha256

        raw = {
            "kind": "viewpoint", "target_product": "白糖", "stance_type": "risk_watch", "subject": "糖浆政策变化",
            "contract": None, "topic_slot": "policy", "metric_direction": "unknown", "price_implication": "unknown",
            "conviction": "moderate", "strategy_action": "none", "entry_zone": None, "stop_loss": None,
            "target_zone": None, "long_leg": None, "short_leg": None, "direction": "unknown", "price_direction": None,
            "price_level": "unknown", "horizon_bucket": "unspecified", "horizon_text": None, "horizon_start": None,
            "horizon_end": None, "condition_text": None, "driver_tags": ["糖浆政策"], "assertion_role": "monitoring",
            "attribution_kind": "author", "attribution_name": "华泰期货研究院",
            "statement": "关注后期糖浆政策变动。", "quote": "关注后期糖浆政策变动。",
        }
        doc = pymupdf.open()
        self.addCleanup(doc.close)
        p1 = doc.new_page()
        for i, text in enumerate((self.origin, self.origin_more, self.origin_more)):
            p1.insert_text((30, 50 + i * 20), text, fontsize=9, fontname="china-s")
        p2 = doc.new_page()
        p2.insert_text((30, 50), raw["quote"], fontsize=9, fontname="china-s")
        doc.new_page().insert_text((30, 50), "第三页只包含另一条无关原文。", fontsize=9, fontname="china-s")
        with TemporaryDirectory(dir=ROOT/"tmp") as temp:
            root = Path(temp)
            pdf = root / "report.pdf"
            doc.save(pdf)
            checksum = sha256(pdf)
            prepared = {"pdf_path": str(pdf), "sha256": checksum, "page_count": 3, "pages": []}
            for p in doc:
                blocks = [{"id": f"p{p.number+1}-b{block[5]}", "text": block[4],
                           "bbox": [v / (p.rect.height if i % 2 else p.rect.width) for i, v in enumerate(block[:4])]}
                          for block in p.get_text("blocks")]
                text = p.get_text("text")
                # Simulate a second fallback hit in sorted page text without
                # an original or request-block occurrence on that page.
                if p.number == 2:
                    text += raw["quote"]
                prepared["pages"].append({"page_number": p.number+1, "text": text, "blocks": blocks})

            def replay_raw(prompt, schema, model, **kwargs):
                return {"pages": [{"page_number": n, "views": [raw] if n < 3 else []} for n in (1, 2, 3)]}, {}

            versions = []
            for name in ("marked", "without_copy_guard"):
                folder = root / name
                if name != "marked":
                    rules = read_json(root / "marked" / "view_repair_version.json")
                    rules.pop(FRESH_VERSION_KEY)
                    write_json(folder / "view_repair_version.json", rules)
                with patch.object(models, "structured_cli", side_effect=replay_raw):
                    result = run_document_v2(
                        pdf, folder, prepared=prepared, expected_sha256=checksum, report_products=["白糖"],
                        text_only=True, views_only=True, run_review=False,
                        enable_recall_probe=False, enable_view_patch=False,
                    )
                replay = reproject_bundle_dir(folder)
                self.assertEqual(result["views"], replay["views"])
                self.assertEqual(result.get("source_exclusions"), replay.get("source_exclusions"))
                self.assertEqual(compute_run_id(result), compute_run_id(replay))
                versions.append(result)
            marked, unmarked = versions
            self.assertEqual(marked[FRESH_VERSION_KEY], FRESH_VERSION)
            self.assertIsNone(unmarked.get(FRESH_VERSION_KEY))
            self.assertEqual([r["review_status"] for r in unmarked["views"]], ["needs_code_repair", "code_validated"])
            self.assertEqual(marked["views"], unmarked["views"][1:])
            excluded, = marked["source_exclusions"]
            self.assertEqual(excluded["rule_version"], FRESH_VERSION)
            self.assertEqual(excluded["item"], unmarked["views"][0])
            self.assertEqual(excluded["canonical_item_id"], marked["views"][0]["item_id"])
