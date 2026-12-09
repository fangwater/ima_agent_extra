from copy import deepcopy
import unittest

import pymupdf

from agent import paired_risk_scope
from agent.cached_view_evidence import load_cached_view_pages
from agent.paths import ROOT, local_path, read_json
from agent.view_field_reconciliation import reconcile_initial_views
from agent.view_projection_policy import CONTRACT_OUTLOOK_VERSION, PAIRED_RISK_VERSION


class PairedRiskScopeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        manifest = ROOT / "data/agent_improvements/paired-risk-release-20261209/manifest.json"
        if not manifest.is_file():
            raise unittest.SkipTest("Original paired-risk release archive is unavailable")
        cls.samples = []
        for entry in read_json(manifest)["runs"]:
            child = read_json(local_path(entry["bundle_path"]))
            meta = child["revision_projection"]
            parent = read_json(local_path(meta["parent_bundle"]))
            cls.samples.extend((meta, row, parent["pdf_path"]) for row in parent["views"]
                               if row["item_id"] in meta["item_ids"])
        cls.meta, cls.row, cls.pdf = cls.samples[0]
        cls.number = cls.row["page_number"]
        cls.pages = load_cached_view_pages(local_path(cls.meta["route_path"]), cls.meta["pdf_sha256"],
                                          page_numbers={cls.number})

    def test_both_printed_risk_scenarios_preserve_quote_and_withhold_admission(self):
        for meta, row, path in self.samples:
            with self.subTest(item_id=row["item_id"]):
                pages = load_cached_view_pages(local_path(meta["route_path"]), meta["pdf_sha256"],
                                              page_numbers={row["page_number"]})
                with pymupdf.open(local_path(path)) as pdf:
                    source = paired_risk_scope.prove(row, pages[row["page_number"]], pdf[row["page_number"] - 1])
                self.assertTrue(source)
                result = paired_risk_scope.correct(row, source)
                self.assertEqual(row["quote"], result["quote"])
                self.assertEqual(row["evidence"], result["evidence"])
                self.assertEqual("review_required", result["review_status"])
                self.assertIsNone(result["price_direction"])
                self.assertEqual("unknown", result["price_implication"])
                self.assertEqual("unknown", result["direction"])
                self.assertIn(source["risk_label"], result["statement"])
                self.assertNotRegex(result["template_statement"], "偏多|偏空")

    def test_v9_replay_does_not_pick_up_new_rule(self):
        for version, status in ((CONTRACT_OUTLOOK_VERSION, "needs_code_repair"),
                                (PAIRED_RISK_VERSION, "review_required")):
            result, = reconcile_initial_views([deepcopy(self.row)], self.pages, self.pdf, self.meta["pdf_sha256"],
                                               self.meta["products"], "bound-view-guards-v10", run_review=False,
                                               section_version=version)
            self.assertEqual(status, result["review_status"])

    def test_cases_with_unproved_role_or_price_stance_remain_pending(self):
        cases = [
            {"quote": "中期仍有下行风险。"},
            {"quote": "上行风险：煤炭价格"},
            {"attribution_name": "研究院"},
            {"price_direction": "up"},
            {"condition_text": "若天气好转"},
            {"target_product": "玻璃"},
            {"evidence": {**self.row["evidence"], "source_kind": "ocr_line"}},
        ]
        with pymupdf.open(local_path(self.pdf)) as pdf:
            for case in cases:
                with self.subTest(case=case):
                    self.assertIsNone(paired_risk_scope.prove({**self.row, **case}, self.pages[self.number],
                                                             pdf[self.number - 1]))
            page = deepcopy(self.pages[self.number])
            heading = next(b for b in page["blocks"] if b["text"].startswith("核心观点"))
            heading["bbox"] = [.06, .15, .20, .20]
            self.assertIsNone(paired_risk_scope.prove(self.row, page, pdf[self.number - 1]))
