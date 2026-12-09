from copy import deepcopy
import json
import unittest

import pymupdf

from agent import morning_outlook_rows as morning
from agent.historical_revision_projection import replay_projection
from agent.paths import ROOT, local_path, read_json
from agent.price_read_protection import OUTLOOK_ROW_PENDING, price_evidence_hold


class MorningOutlookRowsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = ROOT / "data/agent_improvements/neighbor-view-2025-readonly-20261209"
        source = directory / "candidates.jsonl"
        if not source.is_file():
            raise unittest.SkipTest("Original morning outlook sources are not installed")
        with source.open() as stream:
            rows = [json.loads(line) for line in stream]
        cls.merged = next(r for r in rows if r["title"].startswith("20250730_格林大华")
                          and r["view"]["quote"] == "偏多" and r["view"]["target_product"] == "焦煤")
        cls.neighbor = next(r for r in rows if r["title"].startswith("20250307_格林大华")
                            and r["view"]["quote"] == "偏空" and r["view"]["target_product"] == "鸡蛋")

    def assert_pending(self, sample, expected_products):
        original = sample["view"]
        with pymupdf.open(local_path(sample["pdf_path"])) as doc:
            proof = morning.analyze(original, doc[original["page_number"] - 1], expected_issue=sample["report_date"])
        self.assertEqual(expected_products, proof["printed_products"])
        projected = morning.correct(original, proof)
        self.assertEqual("review_required", projected["review_status"])
        self.assertEqual([OUTLOOK_ROW_PENDING], projected["diagnostics"])
        self.assertEqual("outlook_rating_row_review_pending", price_evidence_hold(projected))
        for field in ("quote", "target_product", "subject", "statement", "price_direction", "price_implication", "horizon_bucket"):
            self.assertEqual(original[field], projected[field])
        self.assertNotEqual(original["evidence"]["bboxes"], projected["evidence"]["bboxes"])
        self.assertTrue(all(c["page_number"] == original["page_number"]
                            for c in projected["evidence"]["table_cells"].values()))
        return proof

    def test_printed_group_applies_to_each_explicit_product(self):
        proof = self.assert_pending(self.merged, ["焦煤", "焦炭"])
        self.assertEqual("焦煤、焦炭", proof["cells"]["product"]["text"])

    def test_identical_ratings_on_two_rows_keep_the_named_owner(self):
        proof = self.assert_pending(self.neighbor, ["鸡蛋"])
        self.assertEqual("生猪\n偏空", proof["original_binding"]["matched_text"])
        self.assertEqual(1, proof["cells"]["product_header"]["page_number"])
        self.assertEqual(2, proof["cells"]["product"]["page_number"])

    def test_old_binding_alone_does_not_prove_another_owner_or_issue(self):
        original = self.neighbor["view"]
        with pymupdf.open(local_path(self.neighbor["pdf_path"])) as doc:
            physical = doc[original["page_number"] - 1]
            self.assertIsNone(morning.analyze({**original, "target_product": "玉米"}, physical))
            self.assertIsNone(morning.analyze({**original, "price_direction": "up"}, physical))
            self.assertIsNone(morning.analyze({**original, "attribution_name": "他人"}, physical))
            self.assertIsNone(morning.analyze(original, physical, expected_issue="2025-03-06"))
            bad = deepcopy(original)
            bad["evidence"]["bboxes"][0][0] += .03
            self.assertIsNone(morning.analyze(bad, physical))

    def test_immutable_replay_preserves_unselected_rows(self):
        path = ROOT / "data/agent_improvements/morning-outlook-v11-screening-20261209/manifest.json"
        if not path.is_file():
            self.skipTest("Historical morning outlook replay data not available")
        run = read_json(path)["runs"][0]
        record = read_json(local_path(run["bundle_path"]))
        self.assertEqual(record, replay_projection(record))
        original = read_json(local_path(record["revision_projection"]["parent_bundle"]))
        self.assertEqual(original["facts"], record["facts"])
        self.assertEqual([r for r in original["views"] if r["item_id"] not in run["item_ids"]],
                         [r for r in record["views"] if r["item_id"] not in run["item_ids"]])
