"""Independent contents fixtures plus optional archived-source regressions."""

from copy import deepcopy
import json
from pathlib import Path
import unittest

from agent.inventory_contents_reference import inventory_contents_reference_binding


ARCHIVE_PATH = (Path(__file__).resolve().parent.parent /
    "data/agent_improvements/inventory-contents-reference/source_page_findings.json")


def fixture():
    box = [0.1, 0.25, 0.8, 0.29]
    page = {"page_number": 1, "blocks": [
        {"id": "p1-heading", "text": "观点与策略", "bbox": [0.1, 0.1, 0.3, 0.13]},
        {"id": "p1-target", "text": "铅：库存减少，支撑价格\n5", "bbox": box},
        {"id": "p1-peer-a", "text": "铜：需求改善，价格偏强\n8", "bbox": [0.1, 0.3, 0.8, 0.34]},
        {"id": "p1-peer-b", "text": "锌：库存增加，价格承压\n10", "bbox": [0.1, 0.38, 0.8, 0.42]},
    ]}
    row = {"page_number": 1, "topic_slot": "inventory", "quote": "铅：库存减少，支撑价格",
           "evidence": {"source_kind": "native_block", "page_number": 1,
                        "block_ids": ["p1-target"], "bboxes": [box]}}
    return row, page


class InventoryContentsReferenceTests(unittest.TestCase):
    def test_minimal_contents_and_body_counterexample(self):
        row, page = fixture()
        proof = inventory_contents_reference_binding(row, page)
        self.assertEqual(proof["source_role"], "contents_reference")
        self.assertEqual(proof["linked_page_number"], 5)
        body = {"page_number": 5, "blocks": [{"id": "p5-b1", "text": row["quote"],
                                                 "bbox": [0.1, 0.2, 0.8, 0.3]}]}
        body_row = {**row, "page_number": 5, "evidence": {
            "source_kind": "native_block", "page_number": 5, "block_ids": ["p5-b1"],
            "bboxes": [[0.1, 0.2, 0.8, 0.3]]}}
        self.assertIsNone(inventory_contents_reference_binding(body_row, body))

    def test_peer_structure_page_link_and_unique_title_are_required(self):
        row, page = fixture()
        for mutate in (
            lambda r, p: p["blocks"].pop(),
            lambda r, p: p["blocks"][1].update(text="铅：库存减少，支撑价格"),
            lambda r, p: p["blocks"].append({**p["blocks"][1], "id": "duplicate"}),
            lambda r, p: r["evidence"].update(block_ids=["wrong-block"]),
            lambda r, p: p["blocks"][1].update(text="铅：库存减少，支撑价格\n1"),
        ):
            with self.subTest(mutate=mutate):
                changed_row, changed_page = deepcopy((row, page))
                mutate(changed_row, changed_page)
                self.assertIsNone(inventory_contents_reference_binding(changed_row, changed_page))

    def test_optional_archived_sources(self):
        if not ARCHIVE_PATH.is_file():
            self.skipTest("Archived source pages are not installed")
        archive = json.loads(ARCHIVE_PATH.read_text())
        self.assertEqual(sum(case["binding"] is not None for case in archive["cases"]), 14)
        for case in archive["cases"]:
            with self.subTest(item_id=case["item_id"]):
                self.assertEqual(inventory_contents_reference_binding(case["view"], case["page"]),
                                 case["binding"])
        for case in archive["body_counterexamples"]:
            with self.subTest(item_id=case["item_id"]):
                self.assertIsNone(inventory_contents_reference_binding(case["view"], case["page"]))


if __name__ == "__main__":
    unittest.main()
