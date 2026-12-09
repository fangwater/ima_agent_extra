import copy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import pymupdf

from agent.luna_digest_v2_router import bind_quote_to_page
from agent.paths import ROOT, sha256
from agent.rating_legend_facts import exclude_legends


class RatingLegendTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(dir=ROOT / "tmp")
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "report.pdf"
        self.quote = "趋势强度取值范围为【-2,2】区间整数"
        with pymupdf.open() as doc:
            page = doc.new_page(width=600, height=800)
            page.insert_text((40, 150), "评级说明", fontname="china-s")
            page.insert_text((40, 380), "注：" + self.quote + "。", fontname="china-s")
            doc.save(self.path)
        with pymupdf.open(self.path) as doc:
            raw = doc[0].get_text("blocks")[1]
            box = [v / (800 if i % 2 else 600) for i, v in enumerate(raw[:4])]
            note = {"id": "p1-b1", "text": raw[4].strip(), "bbox": box}
        matrix = [["走势评级", "短期(1个月以内)", "中短期(1-3个月)", "中长期(3-6个月)", "长期(6个月以上)"],
                  ["", "", "", "", ""]]
        for label, value in zip(("强烈看多", "看多", "震荡", "看空", "强烈看空"),
                                ("上涨15%以上", "上涨5-15%", "振幅-5%-+5%", "下跌5-15%", "下跌15%以上")):
            matrix.append([label, *([value] * 4)])
        grid = [[{"text": text, "bbox": [.07+.15*j, .21+.025*i, .22+.15*j, .235+.025*i]}
                 for j, text in enumerate(row)] for i, row in enumerate(matrix)]
        table = {"id": "p1-table0", "bbox": [.07,.21,.82,.39], "rows": grid}
        self.pages = {1: {"page_number": 1, "blocks": [note], "tables": [table]}}
        self.fact = {"item_id": "cell", "page_number": 1, "quote": "上涨5-15%", "period_text": "短期",
                     "subject": "看多", "metric": "走势幅度评级标准", "raw_value_text": "上涨5-15%", "unit": "%",
                     "statement": "[短期] 看多 走势幅度评级标准: 上涨5-15% (%)", "review_status": "needs_code_repair",
                     "evidence": {"source_kind": "table_cell", "page_number": 1, "block_ids": ["p1-table0"],
                                  "bboxes": [grid[3][1]["bbox"]], "row": 3, "column": 1, "matched_text": "上涨5-15%"}}
        self.digest = sha256(self.path)

    def excluded(self, facts, initial=False):
        return [e["item"]["item_id"] for e in exclude_legends(
            facts, self.pages, self.path, self.digest, initial=initial)[1]]

    def test_grid_bound_to_label_and_cell(self):
        self.assertEqual(self.excluded([self.fact]), ["cell"])
        ready = {**self.fact, "review_status": "ready_for_review"}
        self.assertEqual(self.excluded([ready], initial=True), ["cell"])
        self.assertEqual(self.excluded([ready]), [])
        for update in ({"subject":"棉花"}, {"statement":"棉花走势评级为震荡"},
                       {"evidence":{**self.fact["evidence"], "column":2}}, {"review_status":"verified"}):
            self.assertEqual(self.excluded([{**self.fact, **update}]), [])
        self.pages[1]["tables"][0]["bbox"][1] = .6
        self.assertEqual(self.excluded([self.fact]), [])

    def test_same_page_real_market_row_remains(self):
        self.pages[1]["tables"][0]["rows"][3][0]["text"] = "沪铜"
        self.assertEqual(self.excluded([self.fact]), [])

    def test_range_definition_requires_literal_endpoints_and_note(self):
        quote = self.quote
        evidence = bind_quote_to_page(quote, self.pages[1], allow_elision=False)
        note = {"item_id": "note", "page_number": 1, "review_status": "needs_code_repair", "quote": quote,
                "statement": "趋势强度取值范围为-2至2的整数。", "evidence": evidence, "raw_value_text": "-2,2"}
        self.assertEqual(self.excluded([note]), ["note"])
        for update in ({"statement":"国债期货趋势强度为0。"}, {"raw_value_text":"-1,1"},
                       {"statement":"趋势强度取值范围为-2至2，预计沪铜走强。"}):
            self.assertEqual(self.excluded([{**note, **update}]), [])
        moved = copy.deepcopy(note)
        moved["evidence"]["bboxes"][0][0] += .02
        self.assertEqual(self.excluded([moved]), [])
