from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import pymupdf

from agent.caption_prose_binding import DIAGNOSTIC, PENDING, analyze, correct
from agent.cached_view_evidence import load_cached_view_pages
from agent.historical_direction_origin import _source_stage
from agent.historical_revision_projection import replay_projection
from agent.luna_digest_v2_labels import compute_view_score
from agent.luna_digest_v2_reproject import reproject_bundle_dir
from agent.luna_digest_v2_router import bind_quote_to_page, stable_item_id
from agent.luna_digest_v2_runner import run_document_v2
from agent.luna_digest_v2_store import compute_run_id
from agent.paths import ROOT, local_path, read_json, write_json
from agent.view_projection_policy import CAPTION_BODY_VERSION, MORNING_OUTLOOK_VERSION, VERSION_KEY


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

    def test_default_entry_and_frozen_versions_with_original_return(self):
        folder = ROOT / "data/agent_improvements/caption-body-location-20261209"
        index = folder / "ordinary-v11-v12.json"
        if not index.is_file():
            self.skipTest("Native ordinary projection fixtures unavailable")
        first = read_json(index)["cases"][0]["item_id"]
        entry = next(e for e in read_json(folder/"preview-manifest.json")["runs"] if first in e["item_ids"])
        archived = read_json(local_path(entry["bundle_path"]))
        row = next(r for r in archived["views"] if r["item_id"] == first)
        meta = archived["revision_projection"]
        receipt, _, _ = _source_stage(local_path(meta["proofs"][first]["extraction_receipt"]["stage"],must_exist=False))
        number, digest = row["page_number"], archived["pdf_sha256"]
        raw, = [v for p in receipt["pages"] for v in p.get("views", ())
                if stable_item_id("v2-view",digest,number,v) == first]
        numbers = {int(n) for n in meta["cached_sources"]}
        pages = load_cached_view_pages(local_path(meta["route_path"]),digest,page_numbers=numbers,
                                       include_table_geometry=True,pinned_sources=meta["cached_sources"])
        pdf = local_path(archived["pdf_path"])
        prepared = {
            "sha256":digest,"pdf_path":str(pdf),"page_count":archived["page_count"],
            "pages":[pages.get(n,{"page_number":n,"text":"","blocks":[]})
                     for n in range(1,archived["page_count"]+1)],
        }

        def frozen_return(prompt, schema, model, **kwargs):
            self.assertNotIn("decisions",schema.get("properties",{}))
            return {"pages":[{"page_number":number,"page_role":"viewpoint_summary","views":[raw]}]}, {}

        with TemporaryDirectory(dir=ROOT/"tmp") as directory:
            default_dir = Path(directory)/"default"
            actual = {}
            for name,version in (("default",CAPTION_BODY_VERSION),("frozen-v11",MORNING_OUTLOOK_VERSION),
                                 ("frozen-v12",CAPTION_BODY_VERSION)):
                stage = Path(directory)/name
                if name != "default":
                    pin = read_json(default_dir/"view_repair_version.json")
                    write_json(stage/"view_repair_version.json",{**pin,VERSION_KEY:version})
                bundle = run_document_v2(
                    pdf,stage,prepared=prepared,expected_sha256=digest,transport=frozen_return,run_review=False,
                    report_products=[row["target_product"]],enable_recall_probe=False,enable_view_patch=False,
                    text_only=True,views_only=True,
                )
                self.assertEqual(bundle[VERSION_KEY],version)
                rebuilt = reproject_bundle_dir(stage)
                self.assertEqual(compute_run_id(bundle),compute_run_id(rebuilt))
                self.assertEqual(bundle["views"],rebuilt["views"])
                actual[name], = [r for r in bundle["views"] if r["item_id"] == first]
        self.assertEqual(actual["default"],actual["frozen-v12"])
        self.assertEqual(actual["default"]["evidence"],row["evidence"])
        self.assertEqual(actual["default"]["review_status"],"needs_code_repair")
        self.assertEqual(set(actual["default"]["diagnostics"]),set(actual["frozen-v11"]["diagnostics"]) | {PENDING})
        self.assertTrue(all(actual["default"].get(k)==actual["frozen-v11"].get(k) for k in raw))
