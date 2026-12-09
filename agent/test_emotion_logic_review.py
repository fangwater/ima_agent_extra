import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

import pymupdf

from agent import emotion_logic_review, emotion_logic_scope
from agent.independent_review_v10 import EMOTION_LOGIC_VERSION, TABLE_VERSION, prepare_review, validate_review
from agent.luna_digest_v2_contract import page_extraction_schema
from agent.luna_digest_v2_labels import enrich_view_labels
from agent.paths import ROOT, sha256
from agent.price_read_protection import PHYSICAL_ONLY


class EmotionLogicReviewTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / "tmp")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.pdf = self.root / "sample.pdf"
        self.logic = "主要逻辑：供需紧平衡下，消息面引发的情绪震荡。"
        with pymupdf.open() as doc:
            cover = doc.new_page()
            for y, value in ((60, "碳酸锂日报"), (100, "2026年5月26日"), (140, "大越研究所张三")):
                cover.insert_text((40, y), value, fontname="china-s")
            for _ in range(2):
                doc.new_page()
            panel = doc.new_page()
            for y, value in ((60, "每日观点"), (100, "利多：进口量环比下行。"), (140, "利空：供给高位。"),
                             (180, self.logic), (220, "主要风险点：检修计划冲击。")):
                panel.insert_text((40, y), value, fontname="china-s")
            doc.save(self.pdf)
        self.digest = sha256(self.pdf)
        with pymupdf.open(self.pdf) as doc:
            panel = doc[3]
            box = emotion_logic_scope._cell(panel, emotion_logic_scope._blocks(panel)[3])["bbox"]
            evidence = {"source_kind": "native_block", "page_number": 4, "block_ids": ["p4-b4"],
                        "matched_text": self.logic, "bboxes": [box]}
            cover = emotion_logic_scope._cover(doc, "碳酸锂", None, 4)
            self.proof = {**cover, **emotion_logic_scope._panel(panel, evidence), "admission": False,
                          "product": "碳酸锂", "pdf_sha256": self.digest, "rule_version": emotion_logic_scope.VERSION}
        fields = page_extraction_schema()["properties"]["views"]["items"]["required"]
        row = dict.fromkeys(fields)
        row.update(
            item_type="view", item_id="view-logic", page_number=4, evidence=evidence, review_status="code_validated",
            diagnostics=[], quote=self.logic, statement=self.logic, subject="碳酸锂",
            kind="viewpoint", target_product="碳酸锂", stance_type="price_outlook", topic_slot="price",
            metric_direction="range", price_implication="range", conviction="unknown",
            strategy_action="none", direction="range", price_direction="range", price_level="unknown",
            horizon_bucket="unspecified", assertion_role="forecast_or_view", attribution_kind="author", driver_tags=[],
        )
        self.row = emotion_logic_scope.correct(row, self.proof)
        self.deps = {"pdf_sha256": self.digest, "route_sha256": "2"*64, "parent_bundle_sha256": "3"*64,
                     "rule_sha256": {"projection": "4"*64}}
        self.sources, self.pages, self.images, blockers = emotion_logic_review.ordinary_review_inputs(
            [self.row], self.pdf, self.digest, self.root / "originals",
        )
        self.assertFalse(blockers)
        self.assertEqual(self.sources, {"view-logic": self.proof})

    def request(self, *, row=None, pages=None, images=None, proof=None):
        return prepare_review(
            [self.row if row is None else row], list((self.pages if pages is None else pages).values()),
            dependencies=self.deps, reviewer="gpt-6-luna", table_aware=True,
            images=self.images if images is None else images,
            emotion_logic_scopes={"view-logic": self.proof if proof is None else proof},
        )

    def test_both_original_pages_and_no_price_score_after_review(self):
        request = self.request()
        self.assertEqual(request["version"], EMOTION_LOGIC_VERSION)
        self.assertEqual(request["context"]["items"]["view-logic"]["emotion_logic_source"], self.proof)
        self.assertEqual(
            {page["page_number"]: page["image_sha256"] for page in request["context"]["pages"]},
            {n: sha256(path) for n, path in self.images.items()},
        )
        raw = json.dumps({"decisions": {"view-logic": {"decision": "verified", "reason": "原文一致。",
                                                       "revision_fields": []}}, "omissions": []})
        self.assertFalse(validate_review(request, raw, expected_request_sha256=request["request_sha256"])["admission"])
        for status in ("review_required", "verified"):
            projected = enrich_view_labels({**self.row, "review_status": status})
            self.assertEqual(projected["effective_price_implication"], "unknown")
            self.assertIsNone(projected["view_score"])
            self.assertFalse(projected["is_actionable_signal"])
        self.assertEqual(self.row["diagnostics"], [PHYSICAL_ONLY])

    def test_reject_missing_original_page_duplicate_text_and_stale_fields(self):
        with self.assertRaisesRegex(ValueError, "cover_title"):
            self.request(images={4: self.images[4]})
        pages = deepcopy(self.pages)
        pages[4]["text"] += self.logic
        with self.assertRaisesRegex(ValueError, "logic"):
            self.request(pages=pages)
        for row in ({**self.row, "price_implication": "range"}, {**self.row, "derived_implication_v1": "range"},
                    {**self.row, "review_status": "needs_code_repair"}):
            with self.subTest(row=row["review_status"]):
                with self.assertRaisesRegex(ValueError, "non-price pending"):
                    self.request(row=row)

    def test_reject_moved_crop_and_leave_ordinary_version_unchanged(self):
        moved = deepcopy(self.proof)
        moved["logic"]["bbox"] = moved["risk"]["bbox"]
        with pymupdf.open(self.pdf) as doc:
            with self.assertRaisesRegex(ValueError, "coordinates"):
                emotion_logic_review.verify_original(self.row, moved, doc, self.digest)
        old_style = prepare_review(
            [{**self.row, "review_reason": "ordinary_pending", "diagnostics": []}], [self.pages[4]],
            dependencies=self.deps, reviewer="gpt-6-luna", table_aware=True, images={4: self.images[4]},
        )
        self.assertEqual(old_style["version"], TABLE_VERSION)
        self.assertNotIn("emotion_logic_source", old_style["context"]["items"]["view-logic"])


if __name__ == "__main__":
    unittest.main()
