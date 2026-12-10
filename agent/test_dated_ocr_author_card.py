import copy
import json
from pathlib import Path
import unittest

from .dated_ocr_author_card import _card, prove
from .paths import ROOT, local_path

SCOPE = ROOT / "data/agent_improvements/byline-agent-hour-20261210/dated-ocr/combined-ready.jsonl"


@unittest.skipUnless(SCOPE.is_file(), "requires original scanned edition and OCR receipt")
class DatedOcrCardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with SCOPE.open() as file:
            cls.row = json.loads(next(file))
        r = cls.row
        cls.parse = json.loads((ROOT / "artifacts" / r["sha"] / "parse" /
                                r["ocr_evidence"]["parse_key"] / "prepared.json").read_bytes())

    def result(self, parsed):
        r = self.row
        return _card(parsed, r["sha"], r["title"], *r["new"][:2])

    def test_source_images_reproduce_pinned_signature(self):
        r = self.row
        self.assertEqual(prove(local_path(r["pdf_path"]), r["sha"], r["title"],
                               *r["new"][:2], r["ocr_evidence"]["parse_key"]), r["card_proof"])

    def test_missing_page_competing_signer_or_independent_credential(self):
        for field in ("missing", "credential", "signer", "swapped_image", "uncertain_signature"):
            with self.subTest(field=field):
                doc = copy.deepcopy(self.parse)
                page = doc["pages"][1]
                if field == "missing":
                    doc["pages"].pop()
                elif field == "swapped_image":
                    page["image_sha256"] = "0"*64
                elif field == "uncertain_signature":
                    sign_page = doc["pages"][self.row["card_proof"]["page"] - 1]
                    next(l for l in sign_page["ocr"]["lines"] if "从业资格号" in l["text"])["confidence"] = .7
                else:
                    page["ocr"]["lines"].append({"text": "Z0099999" if field == "credential" else "作者：王洋"})
                self.assertIsNone(self.result(doc))

    def test_wrong_issue_and_wrong_title(self):
        r = self.row
        for title in ("19990101_天富期货_棕油续跌.pdf", r["title"][:8] + "_天富期货_另一份报告.pdf"):
            self.assertIsNone(_card(self.parse, r["sha"], title, *r["new"][:2]))
