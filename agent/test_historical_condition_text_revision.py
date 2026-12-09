import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import pymupdf

from .historical_condition_text_revision import _risk_scope, propose_condition_revision
from .luna_digest_initial import _hash
from .luna_digest_v2_router import bind_quote_to_page
from .paths import ROOT, sha256, write_json
from .prepare import _bbox
from .test_independent_review_v10 import _rows


_REASON = "“重点关注进口到港节奏”是监测事项，不是价格判断的前提条件。"


class HistoricalConditionRevisionTest(unittest.TestCase):
    def _review(self, *, source=None, tampered=False, reason=_REASON, inactive=False):
        source = source or "短期铜价格预计震荡，重点关注进口到港节奏。"
        row = {**_rows()[1], "item_id":"old", "page_number":1, "target_product":"铜", "subject":"铜价格",
               "stance_type":"price_outlook", "topic_slot":"price", "statement":source, "quote":source,
               "review_status":"needs_revision", "review_reason":reason, "condition_text":"重点关注进口到港节奏",
               "price_implication":"range","price_direction":"range","metric_direction":"unknown","direction":"range",
               "horizon_bucket":"short_term","horizon_text":"短期"}
        with pymupdf.open() as doc, TemporaryDirectory(dir=ROOT/"tmp") as folder:
            page = doc.new_page()
            page.insert_text((40,70),source,fontsize=8,fontname="china-s")
            actual = page.get_text("blocks")[0]
            spec={"page_number":1,"blocks":[{"id":"p1-b0","bbox":_bbox(actual[:4],page), "text":actual[4]}]}
            row["evidence"] = bind_quote_to_page(source,spec)
            stage=Path(folder)
            request={"stage":"review_batch_0","version":"legacy","simulation":False}
            requested={**row,"matched_text":row["evidence"]["matched_text"]}
            prompt=json.dumps({"pages":[],"items":[requested]},ensure_ascii=False,separators=(",",":"))
            request["prompt_sha256"]=_hash(prompt)
            request_sha=_hash(request)
            write_json(stage/"request.json",{**request,"prompt":prompt,"request_sha256":request_sha})
            write_json(stage/"receipt.json",{"stage":request["stage"],"version":request["version"],
                       "request_sha256":request_sha,"status":"returned","response":{"decisions":[{
                           "item_id":"old","decision":"needs_revision","reason":reason,"revision_fields":["condition_text"],
                       }]}})
            return propose_condition_revision(row,spec,{} if inactive else {1:spec},page,"a"*64,{},
                stage_path=stage,expected_request_sha256=request_sha if not tampered else "0"*64,
                expected_receipt_file_sha256=sha256(stage/"receipt.json"))

    def test_clear_standalone_monitoring_and_keep_review_pending(self):
        proof=self._review()
        self.assertEqual(proof["changed_fields"],{"condition_text":{"before":"重点关注进口到港节奏","after":None}})
        self.assertEqual(proof["candidate"]["review_status"],"review_required")
        self.assertFalse(proof["admission"])
        self.assertEqual(proof["source_scope"]["kind"],"standalone_monitoring_clause")

    def test_reject_explicit_condition_inactive_issue_and_hash_mismatch(self):
        self.assertIsNone(self._review(source="若进口不足，短期铜价格预计震荡，重点关注进口到港节奏。"))
        self.assertIsNone(self._review(tampered=True))
        self.assertIsNone(self._review(inactive=True))
        self.assertIsNone(self._review(reason="应补充库存增长这一条件，原关注事项需调整。"))

    def test_standalone_risk_label_does_not_borrow_other_product(self):
        quote="短期铜价格预计震荡"
        self.assertEqual(_risk_scope("进口扰动",quote,quote+"。风险提示：进口扰动。",quote)["kind"],"labelled_risk_notice")
        self.assertIsNone(_risk_scope("进口扰动",quote,quote+"。纯碱：风险提示：进口扰动。",quote))
