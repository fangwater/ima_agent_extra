from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import pymupdf

from agent.historical_outlook_review import support_pages, verified_outlooks
from agent.historical_contract_outlook_revision import project_contract_outlook
from agent.history_claim_projection import _archived_route
from agent.independent_review_v10 import OUTLOOK_ROW_VERSION, prepare_review, validate_review
from agent.luna_digest_v2_store import compute_run_id
from agent.paths import ROOT, local_path, read_json, sha256, write_json
from agent.price_read_protection import OUTLOOK_ROW_PENDING


class HistoricalOutlookReviewTests(unittest.TestCase):
    def setUp(self):
        root = ROOT / "data/agent_improvements/historical-contract-outlook-projection-20261209-final"
        if not (root / "manifest.json").exists():
            self.skipTest("Original outlook case archive unavailable")
        for entry in read_json(root / "manifest.json")["runs"]:
            path = local_path(entry["bundle_path"])
            bundle = read_json(path)
            matching = [row for row in bundle["views"] if row["item_id"] in entry["item_ids"]
                        and row.get("diagnostics") == [OUTLOOK_ROW_PENDING]
                        and row["page_number"] > 1]
            if matching:
                break
        else:
            self.skipTest("No short-term outlook awaiting independent review")
        self.row = matching[0]
        route_path, route, route_sha = _archived_route(path, bundle)
        pdf = local_path(bundle["pdf_path"])
        self.deps = {"pdf_sha256": bundle["pdf_sha256"], "route_sha256": route_sha,
                     "parent_bundle_sha256": sha256(path), "rule_sha256": {"test": sha256(path)}}
        temp = TemporaryDirectory(dir=ROOT / "tmp")
        self.addCleanup(temp.cleanup)
        with pymupdf.open(pdf) as document:
            scopes = verified_outlooks([self.row], path, bundle, route_path, route, route_sha,
                                       bundle["pdf_sha256"], document)
            self.scope = scopes[self.row["item_id"]]
            self.pages, self.images = [], {}
            for n in support_pages(self.scope):
                self.pages.append({"page_number": n, "text": document[n - 1].get_text("text")})
                target = Path(temp.name) / f"{n}.png"
                document[n - 1].get_pixmap().save(target)
                self.images[n] = target

    def prepare(self, row=None, scope=None, images=None):
        row = self.row if row is None else row
        scope = self.scope if scope is None else scope
        return prepare_review([row], self.pages, dependencies=self.deps, reviewer="local-review-test",
                              images=self.images if images is None else images, table_aware=True,
                              outlook_scopes={row["item_id"]: scope})

    def test_real_outlook_enters_independent_review_with_original_issue_and_receipt(self):
        packet = self.prepare()
        self.assertEqual(packet["version"], OUTLOOK_ROW_VERSION)
        self.assertEqual(len(packet["context"]["pages"]), 2)
        item = packet["context"]["items"][self.row["item_id"]]
        self.assertEqual(item["outlook_rating_source"]["source_proof"]["target"], self.row["target_product"])
        self.assertEqual(item["original_evidence"], self.row["evidence"])
        response = {"decisions": {self.row["item_id"]: {"decision": "verified", "reason": "isolated test",
                                                        "revision_fields": []}}, "omissions": []}
        result = validate_review(packet, json.dumps(response), expected_request_sha256=packet["request_sha256"])
        self.assertFalse(result["admission"])
        self.assertEqual(self.row["review_status"], "review_required")

    def test_reject_substantive_diagnostic_incomplete_scope_mismatched_receipt_and_missing_cover(self):
        other = {**self.row, "diagnostics": [OUTLOOK_ROW_PENDING, "outlook_row_driver_tags_unproved"]}
        tampered = deepcopy(self.scope)
        tampered["extraction_receipt"]["receipt_file_sha256"] = "f" * 64
        incomplete = deepcopy(self.scope)
        incomplete["source_proof"]["cells"].pop("rating")
        for args in ({"row": other}, {"scope": tampered}, {"scope": incomplete},
                     {"row": {**self.row, "target_product": "铜精矿"}},
                     {"images": {self.row["page_number"]:self.images[self.row["page_number"]]}}):
            with self.subTest(case=list(args)), self.assertRaises(ValueError):
                self.prepare(**args)

    def test_real_rating_remains_reviewable_after_another_item_is_projected(self):
        path = ROOT / "data/agent_improvements/historical-contract-outlook-projection-20261209-final/manifest.json"
        entry = next(e for e in read_json(path)["runs"] if len(e["item_ids"]) > 2)
        recorded = read_json(local_path(entry["bundle_path"]))
        meta = recorded["revision_projection"]
        first, second = entry["item_ids"][:2]
        options = {"report_date": entry["report_date"]}
        with TemporaryDirectory(dir=ROOT / "tmp") as folder:
            root = Path(folder)
            first_path = root / "first" / "bundle.json"
            first_bundle = project_contract_outlook(meta["parent_bundle"], meta["parent_run"], meta["products"], [first], **options)
            write_json(first_path, first_bundle)
            second_path = root / "second" / "bundle.json"
            second_bundle = project_contract_outlook(first_path, compute_run_id(first_bundle), meta["products"], [second], **options)
            write_json(second_path, second_bundle)
            route_path, route, route_sha = _archived_route(second_path, second_bundle)
            rows = [r for r in second_bundle["views"] if r["item_id"] in {first, second}]
            with pymupdf.open(local_path(second_bundle["pdf_path"])) as document:
                scopes = verified_outlooks(rows, second_path, second_bundle, route_path, route, route_sha,
                                           second_bundle["pdf_sha256"], document)
            self.assertEqual(scopes[first], first_bundle["revision_projection"]["proofs"][first])
            self.assertEqual(scopes[second], second_bundle["revision_projection"]["proofs"][second])
