"""Exercise conditional versus current demand, visible authors and independent review scope."""

from copy import deepcopy
from tempfile import TemporaryDirectory
from pathlib import Path
import unittest

import pymupdf

from . import conditional_input_projection as rule, conditional_input_demand_review as review
from .historical_conditional_input_demand import first_receipt
from .historical_quote_claim_identity import _stage_outputs
from .paths import ROOT, local_path, read_json
from .price_read_protection import price_evidence_hold


class ConditionalProjectionTests(unittest.TestCase):
    def test_link_each_credential_to_its_printed_signer(self):
        value = "（分析师：张正华，交易咨询号：Z0003000；严梓桑，从业资格号：F03149203）"
        entries = rule.signatories(value)
        self.assertEqual([(s["name"], s["credential"]) for s in entries],
                         [("张正华","Z0003000"), ("严梓桑","F03149203")])
        for wrong in (value.replace("Z0003000","F0003000"), value.replace("严梓桑","张正华"),
                      value.replace("分析师","联系人"), value.replace("从业资格号","其他")):
            self.assertIsNone(rule.signatories(wrong))

    def test_actual_signed_condition_and_geometry(self):
        d = ROOT / "data/agent_improvements/historical-conditional-input-demand-v1-20261210"
        if not (d / "manifest.json").is_file():
            self.skipTest("Pinned source reports unavailable")
        for entry in read_json(d/"manifest.json")["runs"]:
            child = read_json(local_path(entry["bundle_path"]))
            iid, = entry["item_ids"]
            revised = next(v for v in child["views"] if v["item_id"] == iid)
            if revised["attribution_name"]:
                break
        else:
            self.fail("Expected a signed source section")
        meta = child["revision_projection"]
        parent = read_json(local_path(meta["parent_bundle"]))
        row = next(v for v in parent["views"] if v["item_id"] == iid)
        report = local_path(parent["pdf_path"])
        with pymupdf.open(report) as doc:
            proof = rule.prove(row, doc, entry["report_date"])
            self.assertEqual(rule.correct(row, proof), revised)
            self.assertIn("或出现", revised["statement"])
            self.assertEqual(revised["metric_direction"], "up")
            self.assertEqual(revised["price_direction"], None)
            self.assertEqual(price_evidence_hold(revised), "no_price_evidence")
            self.assertEqual(revised["conviction"], "hedged")
            self.assertIsNone(rule.prove({**row, "statement": "供给紧张，盘面上涨。"}, doc, entry["report_date"]))
            self.assertIsNone(rule.prove({**row, "attribution_name": "王俊"}, doc, entry["report_date"]))
            self.assertIsNone(rule.prove(row, doc, "2025-01-01"))
            sig = proof["signature"]
            page = doc[row["page_number"]-1]
            box = pymupdf.Rect(sig["bbox"]) * pymupdf.Matrix(page.rect.width, page.rect.height)
            page.draw_rect(box, color=None, fill=(1,1,1), overlay=True)
            self.assertIsNone(rule.prove(row, doc, entry["report_date"]))
        matches = _stage_outputs(local_path(meta["route_path"]), parent["pdf_sha256"], {iid})[iid]
        self.assertTrue(first_receipt(row, matches))
        self.assertFalse(first_receipt(row, matches+matches))
        self.assertFalse(first_receipt({**row, "attribution_name":"王俊"},matches))
        with TemporaryDirectory(dir=ROOT/"tmp") as tmp:
            scope, ctx, images = review.review_inputs([revised], {1,row["page_number"]}, report, parent["pdf_sha256"], Path(tmp))
            wrapped = {**revised,"item_type":"view"}
            self.assertEqual(set(images), {1,row["page_number"]})
            self.assertEqual(review.check_scope(wrapped, scope[iid], ctx, parent["pdf_sha256"]), scope[iid])
            historical = {**scope[iid], "extraction_receipt": first_receipt(row, matches)}
            self.assertEqual(review.check_scope(wrapped, historical, ctx, parent["pdf_sha256"],
                                                route_sha256=meta["route_sha256"]), historical)
            altered = deepcopy(historical)
            altered["extraction_receipt"]["raw_row"]["condition_text"] = "无条件"
            for bad, checksum in ((scope[iid], meta["route_sha256"]), (altered, meta["route_sha256"]),
                                  (historical, "0"*64)):
                with self.assertRaises(ValueError):
                    review.check_scope(wrapped, bad, ctx, parent["pdf_sha256"], route_sha256=checksum)
            with self.assertRaises(ValueError):
                review.check_scope({**wrapped,"metric_direction":"down"},scope[iid],ctx,parent["pdf_sha256"])
            original = deepcopy(ctx)
            original[1]["image_sha256"] = "0"*64
            with self.assertRaises(ValueError):
                review.check_scope(wrapped,scope[iid],original,parent["pdf_sha256"])
