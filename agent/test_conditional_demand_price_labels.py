import unittest

import pymupdf

from . import conditional_input_projection as rule
from .historical_conditional_input_demand import first_receipt
from .historical_quote_claim_identity import _stage_outputs
from .paths import ROOT, local_path, read_json


class ConditionalPriceLabelTests(unittest.TestCase):
    def test_scoped_price_fields_on_a_real_report(self):
        folder = ROOT / "data/agent_improvements/historical-conditional-demand-price-scope-v2-20261210"
        if not (folder / "manifest.json").is_file():
            self.skipTest("Pinned original report unavailable")
        edge = read_json(folder / "manifest.json")["runs"][0]
        child = read_json(local_path(edge["bundle_path"]))
        meta = child["revision_projection"]
        parent = read_json(local_path(meta["parent_bundle"]))
        iid, = edge["item_ids"]
        original = next(row for row in parent["views"] if row["item_id"] == iid)
        selected = next(row for row in child["views"] if row["item_id"] == iid)
        with pymupdf.open(local_path(parent["pdf_path"])) as doc:
            self.assertIsNone(rule.prove(original, doc, edge["report_date"]))
            proof = rule.prove(original, doc, edge["report_date"], price_labels=True)
            self.assertEqual(rule.correct(original, proof), selected)
            scope = proof["adjacent_price_scope"]
            self.assertIn("价格较高", scope["price_and_strategy_sentence"])
            self.assertEqual(scope["conditional_demand_sentence"], original["quote"])
            self.assertEqual(selected["price_level"], "unknown")
            self.assertIsNone(selected["price_direction"])
            self.assertEqual(selected["review_status"], "review_required")
            self.assertEqual(rule.receipt(selected)["previous"]["price_level"], "low")
            for change in ({"price_level": "high"}, {"subject": "甲醇需求与价格"},
                           {"statement": "尿素现货价格很低，预计上涨。"},
                           {"quote": scope["price_and_strategy_sentence"] + original["quote"]}):
                self.assertIsNone(rule.prove({**original, **change}, doc, edge["report_date"], price_labels=True))
        preceding = scope["price_and_strategy_sentence"]
        for wrong in (preceding.replace("本身价格较高", "本身价格较低"),
                      "此前机构表示价格较高。", preceding + "另外还有其他风险。"):
            different = {**proof, "strategy_paragraph": [{"text": wrong + original["quote"]}]}
            self.assertIsNone(rule._adjacent_price_clause(original, different))
        matches = _stage_outputs(local_path(meta["route_path"]), edge["pdf_sha256"], {iid})[iid]
        self.assertTrue(first_receipt(original, matches, price_labels=True))
        self.assertIsNone(first_receipt({**original, "price_level": "high"}, matches, price_labels=True))
