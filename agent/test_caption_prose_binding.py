from copy import deepcopy
import unittest

import pymupdf

from agent.caption_prose_binding import DIAGNOSTIC, PENDING, analyze, correct
from agent.historical_revision_projection import replay_projection
from agent.luna_digest_v2_labels import compute_view_score
from agent.luna_digest_v2_router import bind_quote_to_page
from agent.paths import ROOT, local_path, read_json


class CaptionProseBindingTest(unittest.TestCase):
    def checked(self, quote, body, *, heading="玻璃：供需及库存", action="none", table=False, **fields):
        with pymupdf.open() as document:
            physical = document.new_page()
            physical.insert_text((72,90),heading,fontname="china-s")
            physical.insert_text((72,154),"资料来源：Wind、某期货研究院\n"+body,fontname="china-s")
            width,height=physical.rect.width,physical.rect.height
            blocks = [
                {"id":f"p1-b{i}","text":b[4],"bbox":[b[0]/width,b[1]/height,b[2]/width,b[3]/height]}
                for i,b in enumerate(physical.get_text("blocks"))
            ]
            page = {"page_number":1,"blocks":blocks}
            if table:
                page["tables"] = [{"bbox":blocks[-1]["bbox"]}]
            row = {
                "item_id":"v2-view-1-cb1","page_number":1,"attribution_kind":"author",
                "target_product":"玻璃","subject":"玻璃供需","diagnostics":[DIAGNOSTIC],
                "review_status":"needs_code_repair","stance_type":"fundamental_driver",
                "strategy_action":action,"quote":quote,"statement":quote,
                "price_direction":"up","price_implication":"bullish","direction":"up",
                "evidence":bind_quote_to_page(quote,page),**fields,
            }
            old = deepcopy(row)
            outcome,proof = analyze(row,page,{1:page},physical)
            self.assertEqual(old,row)
            return outcome,proof,row

    def test_cut_original_glyphs_keeps_repair_and_score_hold(self):
        quote="玻璃库存继续小幅累积。"
        outcome,proof,row=self.checked(quote,"基本逻辑\n"+quote+"产量维持平稳。")
        self.assertEqual(outcome,"caption_body_location_only")
        self.assertEqual(proof["location"]["matched_text"],quote)
        self.assertNotEqual(proof["location"]["bboxes"],row["evidence"]["bboxes"])
        revised = correct(row,proof)
        for key in ("quote","statement","direction","price_direction","price_implication","review_status"):
            self.assertEqual(revised[key],row[key])
        self.assertEqual(revised["diagnostics"],[PENDING])
        self.assertEqual(compute_view_score(revised),(None,"price_evidence_caption_body_review_pending"))

    def test_reject_related_but_unproved_author_and_sentence_scopes(self):
        q="玻璃库存继续小幅累积。"
        options = (
            (q,"基本逻辑\n若需求下降，"+q,{}),
            (q,"基本逻辑\n"+q+"但是后续供应有变。",{}),
            (q,"基本逻辑\n（隆众）"+q,{}),
            (q,"基本逻辑\n据称库存正在上升。"+q,{}),
            (q,"行情回顾\n"+q,{}),
            (q,"基本逻辑\n"+q,{"heading":"纯碱：供需及库存"}),
            (q,"基本逻辑\n"+q,{"table":True}),
            ("玻璃减仓后可试多。","策略建议\n玻璃减仓后可试多。",{"stance_type":"trading_strategy"}),
            ("玻璃高位做空，回调试多。","策略建议\n玻璃高位做空，回调试多。",{"stance_type":"trading_strategy"}),
            ("玻璃库存小幅累积，建议做多。","基本逻辑\n玻璃库存小幅累积，建议做多。",{}),
            ("玻璃库存先增加。需求随后下降。","基本逻辑\n玻璃库存先增加。需求随后下降。",{}),
        )
        for quote,body,fields in options:
            with self.subTest(quote=quote,body=body,fields=fields):
                self.assertIsNone(self.checked(quote,body,**fields)[1])

    def test_actual_archived_children_replay_without_field_changes(self):
        folder=ROOT/"data/agent_improvements/caption-body-location-20261209"
        if not (folder/"screening.json").is_file():
            self.skipTest("Frozen caption-body worklist unavailable")
        result=read_json(folder/"screening.json")
        selection={}
        for entry in result["previews"]:
            child=read_json(local_path(entry["bundle_path"]))
            for row in child["views"]:
                if row["item_id"] in entry["item_ids"]:
                    selection.setdefault(row["stance_type"],child)
        self.assertTrue({"trading_strategy","fundamental_driver","price_outlook"} <= selection.keys())
        for child in selection.values():
            self.assertEqual(replay_projection(child),child)
            meta=child["revision_projection"]
            before=read_json(local_path(meta["parent_bundle"]))
            orig={r["item_id"]:r for r in before["views"]}
            for row in child["views"]:
                iid=row["item_id"]
                if iid in meta["item_ids"]:
                    expected=orig[iid]
                    self.assertEqual({key for key in row.keys() | expected.keys()
                                      if row.get(key)!=expected.get(key)},
                                     {"evidence","diagnostics","review_reason","code_repairs"})
                    self.assertIsNone(compute_view_score(row)[0])
                else:
                    self.assertEqual(row,orig[iid])
            self.assertEqual(before["facts"],child["facts"])
