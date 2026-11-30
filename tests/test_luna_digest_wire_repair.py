import hashlib
import json
import tempfile
import unittest
from pathlib import Path

import pymupdf

from agent.luna_digest_wire_repair import PROJECT_ROOT, repair


class WireRepairTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="wire-repair-", dir=PROJECT_ROOT / "tmp"))
        self.pdf = self.tmp / "fixture.pdf"

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp)

    def bind_pdf(self, text):
        doc = pymupdf.open()
        page = doc.new_page()
        page.insert_text((72, 72), text)
        doc.save(self.pdf)
        doc.close()
        digest = hashlib.sha256(self.pdf.read_bytes()).hexdigest()
        return {"pdf_path": str(self.pdf), "sha256": digest, "page_count": 1}

    @staticmethod
    def task(quote):
        return {"page_number": 1, "quotes": [quote]}

    def test_whitespace_restore_duplicate_and_conflicting_rows(self):
        doc = self.bind_pdf("A B kg")
        response = {"evidence": [{"key": "e1", "page_number": 1, "quote": "A B kg"}],
                    "mentions": [], "claims": [{"key": "c1", "evidence_ids": ["e1"],
                    "statement": "AB", "fields": [
                        {"name": "unit", "value": "kg", "evidence_ids": ["e1"]},
                        {"name": "unit", "value": "kg", "evidence_ids": ["e1"]},
                        {"name": "unit", "value": "ton", "evidence_ids": ["e1"]}],
                    "field_proofs": []}]}
        out = repair(response, doc, self.task("untrusted altered task quote"))
        claim = out["response"]["claims"][0]
        self.assertEqual(claim["statement"], "A B")
        self.assertEqual(len(claim["fields"]), 2)
        self.assertIn("conflicting_duplicate_field", [d["code"] for d in out["diagnostics"]])
        proof = next(c["proof"] for c in out["changes"] if c["location"].endswith(":statement"))
        self.assertEqual(proof["pdf_sha256"], doc["sha256"])
        self.assertEqual(proof["page_number"], 1)
        self.assertEqual(proof["span"], [0, 3])
        self.assertEqual(response["claims"][0]["statement"], "AB")

    def test_numeric_and_enum_fields_are_byte_preserved(self):
        doc = self.bind_pdf("value 12 and direction down")
        response = {"evidence": [{"key": "e1", "page_number": 1, "quote": "value 12 and direction down"}],
                    "mentions": [], "claims": [{"key": "c", "evidence_ids": ["e1"], "statement": "value 12",
                    "fields": [{"name": "value", "value": "12", "evidence_ids": ["e1"]},
                               {"name": "direction", "value": "down", "evidence_ids": ["e1"]},
                               {"name": "measure_type", "value": "level", "evidence_ids": ["e1"]},
                               {"name": "comparison_kind", "value": "wow", "evidence_ids": ["e1"]}],
                    "field_proofs": []}]}
        out = repair(response, doc, self.task("value 12 and direction down"))
        self.assertEqual([r["value"] for r in out["response"]["claims"][0]["fields"]], ["12", "down", "level", "wow"])
        self.assertEqual(response["claims"][0]["fields"], out["response"]["claims"][0]["fields"])

    def test_existing_exact_support_has_no_ambiguity_noise(self):
        doc = self.bind_pdf("AB")
        response = {"evidence": [{"key": "e1", "page_number": 1, "quote": "AB"}],
                    "mentions": [], "claims": [{"key": "c", "evidence_ids": ["e1"], "statement": "AB",
                                "fields": [], "field_proofs": []}]}
        out = repair(response, doc, self.task("AB"))
        self.assertEqual(out["diagnostics"], [])
        self.assertEqual(out["changes"], [])

    def test_multiple_native_whitespace_matches_are_ambiguous(self):
        doc = self.bind_pdf("A B A B")
        response = {"evidence": [{"key": "e1", "page_number": 1, "quote": "A B A B"}], "mentions": [],
                    "claims": [{"key": "c", "evidence_ids": ["e1"], "statement": "AB",
                                "fields": [], "field_proofs": []}]}
        out = repair(response, doc, self.task("A B A B"))
        self.assertEqual(out["response"]["claims"][0]["statement"], "AB")
        self.assertIn("whitespace_source_ambiguous", [d["code"] for d in out["diagnostics"]])

    def test_wrong_pdf_hash_and_mutated_evidence_quote_rejected(self):
        doc = self.bind_pdf("A B")
        response = {"evidence": [{"key": "e1", "page_number": 1, "quote": "A C"}], "mentions": [],
                    "claims": [{"key": "c", "evidence_ids": ["e1"], "statement": "AB",
                                "fields": [], "field_proofs": []}]}
        bad_doc = dict(doc, sha256="0" * 64)
        rejected = repair(response, bad_doc, self.task("A B"))
        self.assertEqual(rejected["response"], response)
        self.assertEqual(rejected["diagnostics"][0]["code"], "document_binding_invalid")
        out = repair(response, doc, self.task("A B"))
        self.assertEqual(out["response"]["claims"][0]["statement"], "AB")
        self.assertIn("evidence_quote_not_native_page_text", [d["code"] for d in out["diagnostics"]])

    def test_repeated_scalar_same_text_preserves_all_spans_and_real_period(self):
        base = PROJECT_ROOT / 'data/agent_improvements/20261114-initial-batch/runs/alumina/pages/0001'
        raw = json.loads((base/'extract/response.json').read_text())['response']
        out = repair(raw, json.loads((base/'document.json').read_text()), json.loads((base/'task.json').read_text()))
        for key in ('c1', 'c2'):
            change = next(x for x in out['changes'] if x['location'] == f'claim:{key}:field:period_text')
            self.assertEqual(change['after'], '中国8 月')
            self.assertEqual(len(change['proof']['spans']), 2)
            self.assertFalse(change['proof']['unique_occurrence'])
        doc = self.bind_pdf('AB C A BC')
        response = {'evidence':[{'key':'e','page_number':1,'quote':'AB C A BC'}], 'mentions':[],
                    'claims':[{'key':'c','evidence_ids':['e'],'fields':[{'name':'period_text','value':'ABC','evidence_ids':['e']}], 'field_proofs':[]}]}
        rejected = repair(response, doc, self.task('AB C A BC'))
        self.assertEqual(rejected['response']['claims'][0]['fields'][0]['value'], 'ABC')
        self.assertIn('whitespace_source_ambiguous', {d['code'] for d in rejected['diagnostics']})

    def test_duplicate_raw_keys_are_reported_without_silent_map_overwrite(self):
        doc = self.bind_pdf("甲乙")
        response = {"evidence": [{"key": "e1", "page_number": 1, "quote": "甲乙"},
                                {"key": "e1", "page_number": 1, "quote": "甲乙"}],
                    "mentions": [{"key": "m", "literal": "甲", "evidence_ids": ["e1"]},
                                 {"key": "m", "literal": "甲", "evidence_ids": ["e1"]}],
                    "claims": []}
        out = repair(response, doc, self.task("甲乙"))
        self.assertEqual({d["code"] for d in out["diagnostics"]}, {"duplicate_evidence_key", "duplicate_mention_key"})

    def test_explicit_native_field_evidence_closes_claim_scope_only(self):
        doc = self.bind_pdf("primary selected")
        response = {"evidence": [
                        {"key": "e1", "page_number": 1, "quote": "primary selected"},
                        {"key": "e2", "page_number": 1, "quote": "primary selected"},
                        {"key": "bad_quote", "page_number": 1, "quote": "fabricated"},
                        {"key": "cross_page", "page_number": 2, "quote": "primary selected"}],
                    "mentions": [], "claims": [{"key": "c", "evidence_ids": ["e1"],
                        "field_proofs": [{"name": "subject_mention_ids", "evidence_ids": ["e2", "bad_quote", "cross_page"]}],
                        "fields": [{"name": "unit", "value": "kg", "evidence_ids": ["e2", "bad_quote", "cross_page"]}]}]}
        out = repair(response, doc, self.task("primary selected"))
        self.assertEqual(out["response"]["claims"][0]["evidence_ids"], ["e1", "e2"])
        closure = [change for change in out["changes"] if change["location"] == "claim:c:evidence_ids"]
        self.assertEqual(len(closure), 1)
        self.assertEqual(closure[0]["after"], "e2")
        self.assertIn("evidence_quote_not_native_page_text", [d["code"] for d in out["diagnostics"]])
        self.assertEqual(response["claims"][0]["evidence_ids"], ["e1"])

    def test_real_response_replays(self):
        root = PROJECT_ROOT / "data/agent_improvements/20261114-initial-batch/runs"
        cases = [("alumina", "0001"), ("silicon", "0002"), ("oil", "0001")]
        self.__class__.replay_totals = {"responses": 0, "changes": 0, "diagnostics": 0}
        for commodity, page in cases:
            base = root / commodity / "pages" / page
            response = json.loads((base / "extract/response.json").read_text())["response"]
            document = json.loads((base / "document.json").read_text())
            task = json.loads((base / "task.json").read_text())
            out = repair(response, document, task)
            self.assertNotIn("evidence_quote_not_native_page_text", {d["code"] for d in out["diagnostics"]})
            self.assertEqual(out["original_response_sha256"], repair(response, document, task)["original_response_sha256"])
            self.assertEqual(response["claims"], json.loads((base / "extract/response.json").read_text())["response"]["claims"])
            self.__class__.replay_totals["responses"] += 1
            self.__class__.replay_totals["changes"] += len(out["changes"])
            self.__class__.replay_totals["diagnostics"] += len(out["diagnostics"])
        self.assertEqual(self.__class__.replay_totals["responses"], 3)

    def test_real_alumina_page_two_field_scope_closure(self):
        base = PROJECT_ROOT / "data/agent_improvements/20261114-comprehensive-repair/new-pages/alumina-p2-p3/pages/0002"
        response = json.loads((base / "extract/response.json").read_text())["response"]
        document = json.loads((base / "document.json").read_text())
        task = json.loads((base / "task.json").read_text())
        out = repair(response, document, task)
        claims = {claim["key"]: claim for claim in out["response"]["claims"]}
        for key in ("c4", "c5", "c6"):
            self.assertIn("ev4", claims[key]["evidence_ids"])
        additions = {(change["location"], change["after"]) for change in out["changes"]
                     if change["location"].endswith(":evidence_ids")}
        self.assertIn(("claim:c4:evidence_ids", "ev4"), additions)
        self.assertIn(("claim:c5:evidence_ids", "ev4"), additions)
        self.assertIn(("claim:c6:evidence_ids", "ev4"), additions)


if __name__ == "__main__":
    unittest.main()
