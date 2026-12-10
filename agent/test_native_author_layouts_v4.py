import gzip
import json
import unittest

import pymupdf

from .native_author_layouts_v4 import VERSION, prove
from .native_original_context_v4 import prove_byline
from .paths import ROOT, local_path, read_json, sha256


class NativeAuthorLayoutsV4Tests(unittest.TestCase):
    def test_original_repeated_writer_and_continued_cover(self):
        census = ROOT / "data/agent_improvements/native-driver-relations-2025-20261210/rows.jsonl.gz"
        if not census.is_file():
            self.skipTest("Original claim census unavailable")
        fixtures = {
            "v2-view-1-980e6ef895200f09": ("matching_writer_and_researcher_credits", [1], "陈思嘉"),
            "v2-view-1-9bd161ea696f25db": ("matching_writer_and_researcher_credits", [1], "陈思嘉"),
            "v2-view-2-e358330cc7bddab9": ("credentialed_author_on_continued_strategy_summary", [1, 2], "方正中期"),
            "v2-view-1-01812fde735df888": (None, [1], None),
            "v2-view-2-cf159b007b64bb41": (None, [1, 2], None),
        }
        found = set()
        with gzip.open(census, "rt", encoding="utf-8") as source:
            for line in source:
                item = json.loads(line)
                iid = item["claim"]["item_id"]
                if iid not in fixtures:
                    continue
                found.add(iid)
                rule, pages, other = fixtures[iid]
                with self.subTest(item=iid):
                    path = local_path(item["pdf_path"])
                    self.assertEqual(sha256(path), item["pdf_sha256"])
                    parent = read_json(local_path(item["bundle_path"]))
                    row = next(view for view in parent["views"] if view["item_id"] == iid)
                    with pymupdf.open(path) as document:
                        physical = document[row["page_number"] - 1]
                        active = set(pages)
                        proof = prove(row, physical, active)
                        if rule is None:
                            self.assertIsNone(proof)
                            continue
                        self.assertIsNone(prove_byline(row, physical, active))
                        self.assertIsNotNone(proof)
                        self.assertEqual(proof["version"], VERSION)
                        self.assertEqual(proof["rule"], rule)
                        self.assertEqual(proof["name"], row["attribution_name"])
                        self.assertEqual(proof["support_pages"], pages)
                        self.assertEqual({anchor["page_number"] for anchor in proof["lines"]}, active)
                        self.assertIsNone(prove({**row, "attribution_name": other}, physical, active))
                        self.assertIsNone(prove({**row, "attribution_kind": "cited_source"}, physical, active))
                        self.assertIsNone(prove(row, physical, active - {1}))
                if found == fixtures.keys():
                    break
        self.assertEqual(found, fixtures.keys())
