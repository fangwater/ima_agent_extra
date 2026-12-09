import unittest
from copy import deepcopy

import pymupdf

from agent.cached_view_evidence import load_cached_view_pages
from agent.history_claim_projection import _archived_route
from agent.paths import ROOT, local_path, read_json
from agent.printed_pulp_quotes import _BOUNDS, _supports_row, eligible, price_list, prove, support_pages


class PrintedPulpQuotesTest(unittest.TestCase):
    def test_price_interval_requires_the_same_grade_brand_units_and_two_values(self):
        literal = "银星4800‑4820元/吨"
        prices = _BOUNDS.fullmatch("4800‑4820")
        row = {"quote":literal, "raw_value_text":"4800‑4820", "metric":"银星针叶浆现货价",
               "subject":"纸浆", "source_name":"卓创资讯", "statement":"银星针叶浆现货价为4800至4820元/吨。"}
        self.assertTrue(_supports_row(row, "针叶浆", "银星", prices, literal))
        for changed in ({"metric":"银星阔叶浆现货价"}, {"statement":"银星针叶浆现货价为4820至4800元/吨。"},
                        {"quote":"星4800‑4820元/吨"}, {"statement":"银星针叶浆现货价为4800至4820美元/吨。"},
                        {"raw_value_text":"4800"}):
            self.assertFalse(_supports_row({**row, **changed}, "针叶浆", "银星", prices, literal))

    def test_cited_list_in_original_pdf(self):
        root = ROOT / "data/agent_improvements/historical-range-fields-20261209"
        if not (root / "screen.json").is_file():
            self.skipTest("Local archived price lists unavailable")
        report = next(r for r in read_json(root / "screen.json")["reports"] if r["fact_ids"])
        path = local_path(report["bundle_path"])
        parent = read_json(path)
        row = next(r for r in parent["facts"] if r["item_id"] in report["fact_ids"])
        route, _, _ = _archived_route(path, parent)
        pages = load_cached_view_pages(route, parent["pdf_sha256"])
        with pymupdf.open(local_path(parent["pdf_path"])) as doc:
            n = row["page_number"]
            listing = price_list(doc, pages, issue_hint=report["report_date"])
            def project(item):
                return prove(item, listing, pages[n], doc[n-1], parent["pdf_sha256"], report["products"])
            fixed = project(row)
            self.assertEqual(fixed["review_status"], "review_required")
            self.assertEqual(support_pages(fixed["evidence"]), {1, 2})
            self.assertEqual(fixed["raw_value_text"], row["raw_value_text"])
            self.assertIsNone(fixed["value"])
            self.assertIsNone(project({**row, "source_name":"隆众资讯"}))
            self.assertIsNone(project({**row, "period_text":"昨日"}))
            self.assertFalse(eligible({**row, "review_status":"verified"}))
            self.assertIsNone(price_list(doc, {2}))
            wrong = {**row, "evidence": {**row["evidence"], "bboxes":[[.1,.1,.2,.2]]}}
            self.assertIsNone(project(wrong))
            wrong_evidence = deepcopy(fixed["evidence"])
            wrong_evidence["printed_quote_list"]["lines"][-1]["page_number"] = 4
            with self.assertRaisesRegex(ValueError, "discontinuous"):
                support_pages(wrong_evidence)
