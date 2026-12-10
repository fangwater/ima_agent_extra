import unittest
from copy import deepcopy

import pymupdf

from . import conditional_input_demand as demand
from .paths import ROOT, local_path, read_json


class ConditionalInputDemandTests(unittest.TestCase):
    def test_condition_and_possible_recipe_change_are_both_required(self):
        q = "当尿素替代性估值达到极致时，或出现大量复合肥企业调整配方增加尿素用量，则见尿素短期需求边际利多给予的支撑。"
        parsed = demand.conditional_use(q, "尿素")
        self.assertEqual(parsed["modal"], "或出现")
        self.assertEqual(parsed["period"], "短期")
        self.assertIsNone(demand.conditional_use(q.split("，", 1)[1], "尿素"))
        self.assertIsNone(demand.conditional_use(q.replace("或出现", "已出现"), "尿素"))
        self.assertIsNone(demand.conditional_use(q.replace("尿素用量", "甲醇用量"), "尿素"))

    def test_original_section_has_product_issue_and_separate_trading_advice(self):
        folder = ROOT / "data/agent_improvements/conditional-input-demand-source-audit-20261210"
        if not (folder / "printed-source-screen.json").is_file():
            self.skipTest("Pinned source audit is unavailable")
        records = read_json(folder / "printed-source-screen.json")["items"]
        ds = read_json(folder / "selection.json")["rows"]
        for n in (1, 12):
            row = next(r for r in ds if "source_proof" in records[r["item_id"]] and r["page_number"] == n)
            bundle = read_json(local_path(row["bundle_path"]))
            original = next(r for r in bundle["views"] if r["item_id"] == row["item_id"])
            with pymupdf.open(local_path(bundle["pdf_path"])) as doc:
                page = doc[n-1]
                proof = demand.prove(original, page, row["day"])
                self.assertEqual(proof, records[row["item_id"]]["source_proof"])
                self.assertIn("逢高空配", "".join(l["text"] for l in proof["strategy_paragraph"]))
                self.assertNotIn("逢高空配", original["quote"])
                self.assertIsNone(demand.prove(original, page, "2019-01-01"))
                self.assertIsNone(demand.prove({**original, "target_product": "甲醇"}, page, row["day"]))
                wrong = deepcopy(original)
                wrong["evidence"]["bboxes"][0] = proof["analysis_header"]["bbox"]
                self.assertIsNone(demand.prove(wrong, page, row["day"]))
                rect = pymupdf.Rect(proof["product"]["bbox"]) * pymupdf.Matrix(page.rect.width, page.rect.height)
                page.draw_rect(rect, color=None, fill=(1, 1, 1), overlay=True)
                self.assertIsNone(demand.prove(original, page, row["day"]))
