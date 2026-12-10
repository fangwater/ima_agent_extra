import gzip
import json
import unittest

import pymupdf

from .historical_view_fields import _text
from .history_claim_projection import _archived_route, adapt_route, build_pages_from_route
from .native_family_paragraphs_v3 import quoted_paragraph
from .paths import ROOT, local_path, read_json, sha256


class NativeFamilyParagraphTests(unittest.TestCase):
    def test_original_logic_cell_title_and_same_column_body(self):
        census = ROOT / "data/agent_improvements/native-driver-families-2025-20261210/rows.jsonl.gz"
        if not census.is_file():
            self.skipTest("Original claim census unavailable")
        cell = "v2-view-4-2b679edb13c417ef"
        cases = {
            cell: "complete_ruled_logic_cell",
            "v2-view-1-71cf2a7348f7f0bb": "isolated_product_digest_title",
            "v2-view-2-60d9e396eb230931": "closed_same_column_sentence",
            "v2-view-5-317c34946722c64b": "closed_same_column_sentence",  # 正文后紧接图表4
        }
        holds = {
            "v2-view-17-b6e0eb839a6b8d72",  # A comma separates the following clause of the same sentence.
            "v2-view-4-36deb84094589dbb",  # The printed clause continues into a transaction suggestion.
            "v2-view-1-e3547bacb6df511a",  # The list entry ends with an uncompleted 维持 predicate.
            "v2-view-43-b733ce2747519bb4",  # The line begins with the continuation of a previous paragraph.
        }
        found = set()
        with gzip.open(census, "rt", encoding="utf-8") as source:
            for line in source:
                report = json.loads(line)
                iid = report["claim"]["item_id"]
                if iid not in cases and iid not in holds:
                    continue
                found.add(iid)
                with self.subTest(iid=iid):
                    parent_path = local_path(report["bundle_path"])
                    parent = read_json(parent_path)
                    row = next(view for view in parent["views"] if view["item_id"] == iid)
                    pdf = local_path(report["pdf_path"])
                    self.assertEqual(sha256(pdf), report["pdf_sha256"])
                    _, route, _ = _archived_route(parent_path, parent)
                    effective, _ = adapt_route(route, pdf, parent)
                    pages, _ = build_pages_from_route(effective)
                    n, target = row["page_number"], row["target_product"]
                    with pymupdf.open(pdf) as document:
                        page = document[n - 1]
                        window = quoted_paragraph(row, pages[n], page, target)
                        if iid in holds:
                            self.assertIsNone(window)
                            continue
                        raw, bound, archive, geometry = window
                        self.assertIn(_text(row["quote"]), _text(raw))
                        self.assertEqual(geometry["kind"], cases[iid])
                        self.assertEqual(geometry["page_number"], n)
                        self.assertTrue(geometry["quote_lines"])
                        self.assertTrue(set(bound["block_ids"]) & set(archive["block_ids"]))
                        if iid == cell:
                            self.assertEqual(geometry["product"], target)
                            self.assertEqual(geometry["lines"][-1]["text"], "铁矿")
                            self.assertIsNone(quoted_paragraph(row, pages[n], page, "棉花"))
                            for glyph in geometry["quote_lines"]:
                                b = glyph["bbox"]
                                page.draw_rect(pymupdf.Rect(b[0] * page.rect.width - 1, b[1] * page.rect.height - 1,
                                                           b[2] * page.rect.width + 1, b[3] * page.rect.height + 1),
                                               color=None, fill=(1, 1, 1), overlay=True)
                            self.assertIsNone(quoted_paragraph(row, pages[n], page, target))
                if found == cases.keys() | holds:
                    break
        self.assertEqual(found, cases.keys() | holds)
