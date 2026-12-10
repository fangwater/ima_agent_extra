import unittest
from tempfile import TemporaryDirectory
from pathlib import Path
import json
import pymupdf

from .interior_report_byline import VERSION, PUBLISHER, enrich, prove
from .byline_credentials import identity_cache_versions
from .luna_digest_v2_labels import _clean_person_name
from .ocr_single_credential_byline import cache_is_current
from .paths import ROOT, local_path, sha256
from .report_identity import extract_report_identity

CASES = ROOT / "data/agent_improvements/byline-agent-hour-20261210/interior-ready.jsonl"


@unittest.skipUnless(CASES.is_file(), "requires original daily report and signed declaration")
class InteriorBylineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with CASES.open() as f:
            cls.row = next(r for line in f if (r := json.loads(line))["title"].endswith("鸡蛋日报.pdf"))
        cls.pdf = local_path(cls.row["pdf_path"])

    def test_original_and_cache_preserve_declaration(self):
        r = self.row
        with TemporaryDirectory(dir=ROOT/"tmp") as folder:
            params = dict(title=r["title"], products=r["products"], db_publishers=[PUBLISHER],
                          cache_path=Path(folder)/"identity.json")
            result = extract_report_identity(str(self.pdf), r["sha"], **params)
            self.assertEqual(result["byline_evidence"], r["source_proof"])
            self.assertEqual(result["analyst_name"], r["new"][0])
            self.assertTrue(cache_is_current(result, identity_cache_versions(r["products"]), str(self.pdf), r["sha"]))
            self.assertEqual(extract_report_identity(str(self.pdf), r["sha"], **params), result)
            self.assertEqual(json.loads(params["cache_path"].read_text())[r["sha"]], result)

    def test_wrong_report_or_existing_identity(self):
        r = self.row
        base = {"institution": PUBLISHER, "author_display": PUBLISHER}
        self.assertIs(enrich(base, self.pdf, "0"*64, r["products"], r["title"]), base)
        self.assertIs(enrich(base, self.pdf, r["sha"], r["products"], "白糖日报"), base)
        for extra in ({"analyst_name":"原作者"}, {"doc_report_date":"2015-01-01"},
                      {"byline_evidence":{"status":"multiple"}}, {"author_display":PUBLISHER+" · 研究团队"}):
            prior = {**base, **extra}
            self.assertIs(enrich(prior, self.pdf, r["sha"], r["products"], r["title"]), prior)

    def test_hidden_signature_cannot_establish_a_person(self):
        with pymupdf.open(self.pdf) as doc:
            proof = prove(doc, _clean_person_name)
            self.assertEqual(proof["rule_version"], VERSION)
            signature = proof["signatures"][0]
            page = doc[signature["page"]-1]
            line = next(a for a in signature["declaration"] if a["text"].startswith("研究员"))
            page.draw_rect(pymupdf.Rect(line["bbox"])*pymupdf.Matrix(page.rect.width,page.rect.height),
                           fill=(1,1,1), color=None, overlay=True)
            self.assertIsNone(prove(doc, _clean_person_name))

    def test_competing_qualification_and_mixed_edition_rejected(self):
        with pymupdf.open(self.pdf) as doc:
            doc[1].insert_text((50, 230), "Z0099999")
            self.assertIsNone(prove(doc, _clean_person_name))
        with pymupdf.open(self.pdf) as doc:
            doc.new_page().insert_text((50,50),"2025-12-10")
            self.assertIsNone(prove(doc, _clean_person_name))

APPENDIX_CASES = CASES.parent / "bc-wrapped-proved.jsonl"


@unittest.skipUnless(APPENDIX_CASES.is_file(), "requires original report and its signed appendix")
class SignedAppendixTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with APPENDIX_CASES.open() as rows:
            cls.row = next(row for line in rows if (row := json.loads(line))
                           and len(row["appendix_proof"]["cover"]) == 2)

    def test_same_column_wrapped_referral_and_declared_signature(self):
        from .repair_report_bylines import bind_appendix
        self.assertEqual(bind_appendix(self.row, self.row["pdf_path"]), self.row["appendix_proof"])
        with self.assertRaises(ValueError):
            bind_appendix({**self.row, "sha": "0"*64}, self.row["pdf_path"])

    def test_hidden_continuation_moved_column_and_competing_certificate(self):
        from unittest.mock import patch
        from . import printed_author_appendix as appendix
        row = self.row
        for problem in ("hidden", "other_column", "competing_certificate"):
            with self.subTest(problem=problem), pymupdf.open(local_path(row["pdf_path"])) as doc:
                line = row["appendix_proof"]["cover"][1]
                native_lines = appendix._paper_lines
                def page_lines(page):
                    lines = native_lines(page)
                    if problem == "other_column" and page.number == 0:
                        for candidate in lines:
                            if candidate["text"] == line["text"]:
                                candidate["bbox"][0] += .15
                    return lines
                if problem == "hidden":
                    page = doc[0]
                    box = pymupdf.Rect(line["bbox"]) * pymupdf.Matrix(page.rect.width, page.rect.height)
                    page.draw_rect(box, fill=(1,1,1), color=None, overlay=True)
                if problem == "competing_certificate":
                    doc[1].insert_text((20, 20), "Z0099999")
                with patch.object(appendix, "_paper_lines", page_lines):
                    self.assertIsNone(appendix.prove(doc, *row["new"][:2]))
