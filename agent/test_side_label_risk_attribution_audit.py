import unittest
from copy import deepcopy

import pymupdf

from .numbered_risk_product_scope import _paper_lines
from .paths import ROOT, local_path, read_json
from .side_label_risk_attribution_audit import LEGACY_VERSION, classify

_AUDIT = ROOT / "data/agent_improvements/side-label-risk-scope-2025-20261209/attribution-audit-v1.json"


@unittest.skipUnless(_AUDIT.is_file(), "requires archived risk attribution examples")
class SideLabelRiskAttributionTests(unittest.TestCase):
    def test_personal_opinion_declaration_preserves_institution_and_legacy_distinction(self):
        archive = ROOT / "data/agent_improvements/side-label-risk-scope-2026-20261209/attribution-audit-v1.json"
        if not archive.is_file():
            self.skipTest("requires original personal-opinion declaration")
        row = next(r for r in read_json(archive)["entries"] if r["attribution_result"] == "layout_unproved"
                   and r["attribution_name"] == "陈嘉昕")
        with pymupdf.open(local_path(read_json(row["bundle_path"])["pdf_path"])) as document:
            paper = [_paper_lines(page) for page in document]
        args = (row["attribution_name"], row["target_product"], row["page_number"])
        self.assertEqual(classify(*args, paper, version=LEGACY_VERSION), ("layout_unproved", None))
        status, proof = classify(*args, paper)
        self.assertEqual(status, "matches_unique_report_signatory")
        self.assertEqual(self.check(row, paper, proof["institute"])[0],
                         "signed_report_with_institutional_or_other_attribution")
        page_credit = next(line for line in paper[row["page_number"] - 1] if line["text"].startswith("资料来源："))
        label = page_credit["text"].removeprefix("资料来源：")
        status, credit_proof = self.check(row, paper, label)
        self.assertEqual(status, "signed_report_with_institutional_or_other_attribution")
        self.assertEqual(credit_proof["matching_page_source_credit"], {"page_number": row["page_number"], **page_credit})
        self.assertNotIn("matching_page_source_credit", self.check(row, paper, label + "所")[1])
        evidence = proof["declaration"]["author_and_institution_lines"]
        evidence[1]["text"] = evidence[1]["text"].replace("并不代表", "代表")
        self.assertEqual(classify(*args, paper), ("layout_unproved", None))

    def example(self, status, *, split_date=False):
        row = next(row for row in read_json(_AUDIT)["entries"]
                   if row["attribution_result"] == status
                   and (not split_date or row["report_byline_proof"]["date_anchor"]
                        != row["report_byline_proof"]["signature"]))
        parent = read_json(row["bundle_path"])
        with pymupdf.open(local_path(parent["pdf_path"])) as document:
            return row, [_paper_lines(page) for page in document]

    def check(self, row, paper, attribution=None):
        return classify(attribution or row["attribution_name"], row["target_product"], row["page_number"], paper)

    def test_cover_signatory_and_institutional_data_credit_remain_distinct(self):
        row, paper = self.example("matches_unique_report_signatory")
        status, proof = self.check(row, paper)
        self.assertEqual(status, "matches_unique_report_signatory")
        self.assertEqual(proof, row["report_byline_proof"])
        self.assertEqual(len(proof["product_headings"]), 2)
        row, paper = self.example("signed_report_with_institutional_or_other_attribution")
        self.assertEqual(self.check(row, paper)[0], "signed_report_with_institutional_or_other_attribution")
        self.assertEqual(self.check(row, paper, "资料来源：" + row["attribution_name"])[0],
                         "signed_report_with_institutional_or_other_attribution")

    def test_distinct_analyst_and_contact_columns_and_collective_signature(self):
        row, paper = self.example("team_report_analyst_without_section_signature")
        status, proof = self.check(row, paper)
        self.assertEqual(status, "team_report_analyst_without_section_signature")
        self.assertEqual(proof["analyst"]["name"]["text"], row["attribution_name"])
        self.assertEqual(self.check(row, paper, proof["contact"]["name"]["text"])[0], "contact_is_not_analyst")
        self.assertNotEqual(proof["analyst"]["credential"], proof["contact"]["credential"])
        row, paper = self.example("matches_collective_report_signature", split_date=True)
        self.assertEqual(self.check(row, paper)[0], "matches_collective_report_signature")
        row, paper = self.example("team_report_with_truncated_or_other_attribution")
        self.assertEqual(self.check(row, paper)[0], "team_report_with_truncated_or_other_attribution")

    def test_competing_section_author_or_disconnected_cover_credential_rejected(self):
        row, paper = self.example("matches_unique_report_signatory")
        wrong = deepcopy(paper)
        proof = row["report_byline_proof"]
        wrong[row["page_number"] - 1].append({"text": "分析师：赵某", "bbox": [.2, .2, .27, .23]})
        self.assertEqual(self.check(row, wrong), ("other_signature_or_role_present", None))
        missing = [*paper]
        missing[-1] = []
        self.assertEqual(self.check(row, missing), ("native_page_coverage_incomplete", None))
        wrong = deepcopy(paper)
        credential = next(line for line in wrong[0] if line == proof["credential"])
        credential["bbox"][0] += .3
        self.assertEqual(self.check(row, wrong), ("layout_unproved", None))
