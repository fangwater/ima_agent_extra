"""Regression tests using the original signed and unsigned releases of one paragraph."""

from copy import deepcopy
import gzip
import json
import unittest


from agent.paths import ROOT, read_json
from agent.prepare_tail_section_bylines import replay
from agent.tail_section_bylines import VERSION, prove_archived_report

_SIGNED = "306dbfa7dc1e6402607dc895dee63753492f02a1d68cada85f9b7017d96d9e82"
_UNSIGNED = "219a5d88c7c080dfbf2aeb443dea3b9159b305cbb727faff0717fab2f1d3e3b4"


class TailSectionBylineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        snapshot = ROOT / "data/agent_improvements/tail-section-byline-readonly-20261209/candidates.jsonl.gz"
        if not snapshot.is_file():
            raise unittest.SkipTest("Original tail-section PDF and receipt snapshot not installed")
        with gzip.open(snapshot, "rt", encoding="utf-8") as stream:
            cls.samples = {row["pdf_sha256"]: row for row in map(json.loads, stream)
                           if row["pdf_sha256"] in {_SIGNED, _UNSIGNED} and row["target_product"] == "铅"}

    def test_signed_continuation_proves_role_without_changing_review(self):
        original = self.samples[_SIGNED]
        addition, = prove_archived_report([original])
        self.assertEqual(addition["annotation"]["version"], VERSION)
        self.assertEqual(addition["annotation"]["signature_page"], 5)
        self.assertEqual(addition["annotation"]["heading_page"], 4)
        self.assertEqual(addition["annotation"]["name"], "张世骄")
        self.assertEqual(addition["annotation"]["cert"], "Z0023261")
        self.assertEqual(addition["before"]["quote"], original["quote"])
        self.assertEqual(addition["review_status"], "needs_code_repair")
        self.assertEqual(addition["effective_price_hold"], "disputed")
        self.assertIsNone(addition["view_score"])

    def test_cover_roster_and_identical_quote_do_not_supply_section_signer(self):
        original = self.samples[_UNSIGNED]
        self.assertEqual(original["quote"], self.samples[_SIGNED]["quote"])
        self.assertEqual(prove_archived_report([original]), [])

    def test_wrong_issue_product_article_role_or_evidence_stays_unassigned(self):
        original = self.samples[_SIGNED]
        for changed in (
            {"report_date": "2026-08-27"}, {"target_product": "锌"}, {"attribution_name": "另一研究员"},
            {"attribution_kind": "cited_source"}, {"review_status": "verified"},
            {"section_byline_v1": {"version": "prior", "name": "已有署名"}},
            {"evidence": {**original["evidence"], "bboxes": [[0.0, 0.0, 0.1, 0.1]]}},
        ):
            with self.subTest(changed=changed):
                self.assertEqual(prove_archived_report([{**original, **changed}]), [])

    def test_frozen_manifest_rejects_mismatched_signature_receipt_or_prior(self):
        path = ROOT / "data/agent_improvements/tail-section-byline-v1-preview-20261209/manifest.json"
        if not path.is_file():
            self.skipTest("Frozen annotation manifest is not installed")
        entry = next(r for r in read_json(path)["items"] if r["pdf_sha256"] == _SIGNED
                     and r["before"]["target_product"] == "铅")
        self.assertEqual(replay([entry]), [entry])
        for parent, field, tamper in (
            ("annotation", "cert", "Z0000000"), ("extraction_receipt", "receipt_file_sha256", "0" * 64),
            ("before", "review_status", "review_required"),
        ):
            with self.subTest(field=field):
                changed = deepcopy(entry)
                changed[parent][field] = tamper
                with self.assertRaises(ValueError):
                    replay([changed])


class TailBylineDdlTests(unittest.TestCase):
    def test_fresh_schema_and_versioned_credit_definition_match(self):
        sql = (ROOT / "db/digest_v2_tail_byline_v1.sql").read_text()
        base = (ROOT / "db/digest_v2_scale_schema.sql").read_text()
        start = "CREATE OR REPLACE VIEW ima_reports.digest_v2_analyst_credits AS"
        self.assertIn(start + sql.split(start, 1)[1], base)
        self.assertIn("v.review_status IN ('verified','code_validated')", sql)
