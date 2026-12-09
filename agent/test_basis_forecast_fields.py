"""Real-PDF regressions and counterexamples for named basis forecasts."""

import json
from pathlib import Path
import unittest
from unittest.mock import patch

import pymupdf

from agent.basis_forecast_fields import VERSION, _header_dates, decision, project_candidate, surface
from agent.cached_view_evidence import load_cached_view_pages
from agent.historical_view_fields import _text
from agent.luna_digest_v2_store import compute_run_id


ROOT = Path(__file__).resolve().parent.parent
SAMPLES = ROOT / "data/agent_improvements/historical-direction-origin-20261209/basis-source-samples.json"


class BasisForecastFieldTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = []
        if not SAMPLES.is_file():
            return
        for sample in json.loads(SAMPLES.read_text()):
            if sample["page_number"] != 13:
                continue
            bundles = list((ROOT / "data/digest_v2").glob("*/" + sample["pdf_sha256"] + "/bundle.json"))
            if not bundles:
                continue
            records = [(p, json.loads(p.read_text())) for p in bundles]
            matches = [(p, b) for p, b in records if compute_run_id(b) == sample["run_id"]]
            if not matches:
                continue
            bundle_path, bundle = matches[0]
            row = next(v for v in bundle["views"] if v["item_id"] == sample["item_id"])
            page = load_cached_view_pages(bundle_path.with_name("route.json"), sample["pdf_sha256"], page_numbers={13})[13]
            cls.rows.append((row, page, ROOT / bundle["pdf_path"]))

    def test_three_original_pdf_pages(self):
        if len(self.rows) != 3:
            self.skipTest("Original archived PDF bundles are unavailable")
        for row, page, pdf in self.rows:
            with self.subTest(pdf=pdf):
                with pymupdf.open(pdf) as document:
                    result = decision(row, page, document[12])
                self.assertIsNotNone(result)
                patch, proof = result
                self.assertEqual(patch, {"price_direction": None, "price_implication": "unknown"})
                self.assertEqual(proof["rule_version"], VERSION)
                self.assertEqual(proof["report_date"], proof["page_header_date"])
                self.assertEqual(proof["block_ids"], row["evidence"]["block_ids"])
                self.assertEqual(row["direction"], "down")

    def test_statement_and_scope_counterexamples(self):
        if not self.rows:
            self.skipTest("Original archived PDF bundles are unavailable")
        row, page, pdf = self.rows[0]
        for changed in (
            {"statement": "豆粕现货基差短期偏弱，豆粕价格也将下跌。"},
            {"statement": "豆粕现货基差短期偏强。"},
            {"statement": "豆粕现货基差长期震荡偏弱。"},
            {"quote": "预计豆粕现货和基差仍将进一步下行。"},
            {"quote": "预计豆粕现货基差短期震荡偏弱"},
            {"attribution_kind": "cited_source"},
            {"condition_text": "若到港增加"},
        ):
            with self.subTest(changed=changed):
                self.assertFalse(surface({**row, **changed}))
        with pymupdf.open(pdf) as document:
            self.assertEqual(project_candidate(row, page, document[12]),
                             {"price_direction": None, "price_implication": "unknown"})
            self.assertIsNone(decision(row, page, document[12], report_date="2025-01-01"))
            self.assertIsNone(decision({**row, "page_number": 12}, page, document[12]))
            wrong = {**row, "evidence": {**row["evidence"], "block_ids": ["p13-other"]}}
            self.assertIsNone(decision(wrong, page, document[12]))

    def test_adjacent_price_claim_and_prior_condition_are_not_cleared(self):
        if not self.rows:
            self.skipTest("Original archived PDF bundles are unavailable")
        row, page, pdf = self.rows[0]
        with pymupdf.open(pdf) as document:
            # A source block with an immediate derived price conclusion has a
            # different claim scope even though the basis sentence is intact.
            block = next(b for b in page["blocks"] if b["id"] == row["evidence"]["block_ids"][0])
            changed = {**page, "blocks": [{**b, "text": b["text"] + "因此豆粕价格将下跌。"}
                                            if b["id"] == block["id"] else b for b in page["blocks"]]}
            self.assertIsNone(decision(row, changed, document[12]))

    def test_semantic_surface_without_archived_sources(self):
        row = {"topic_slot": "basis_spread", "stance_type": "fundamental_driver",
               "assertion_role": "forecast_or_view", "attribution_kind": "author",
               "strategy_action": "none", "price_level": "unknown", "target_product": "豆粕",
               "subject": "豆粕现货基差", "horizon_text": "短期",
               "quote": "预计豆粕现货基差短期震荡偏弱格局不变。",
               "statement": "豆粕现货基差短期预计维持震荡偏弱。",
               "price_direction": "down", "price_implication": "bearish"}
        self.assertTrue(surface(row))
        for changed in (
            {"quote": "预计豆粕现货和基差仍将进一步下行。"},
            {"statement": "豆粕现货基差短期偏弱，豆粕价格也将下跌。"},
            {"statement": "豆粕现货基差短期震荡偏强。"},
            {"statement": "豆粕现货基差长期震荡偏弱。"},
            {"quote": "预计豆粕现货基差短期震荡偏弱"},
            {"condition_text": "若到港增加"},
            {"attribution_kind": "cited_source"},
        ):
            with self.subTest(changed=changed):
                self.assertFalse(surface({**row, **changed}))

    def test_header_requires_top_standalone_line_and_one_date(self):
        page = object()
        good = {"text": "2025 年4 月11 日星期五", "box": [.72, .05, .93, .07]}
        with patch("agent.basis_forecast_fields.native_lines", return_value=[good]):
            self.assertEqual(_header_dates(page)[0][1], good)
        for lines in (
            [{**good, "text": "2025年4月11日以来，基差偏弱"}],
            [{**good, "box": [.72, .91, .93, .93]}],
            [good, {**good, "text": "2025年4月10日星期四"}],
        ):
            with self.subTest(lines=lines), patch("agent.basis_forecast_fields.native_lines", return_value=lines):
                self.assertIsNone(_header_dates(page))

    def test_physical_neighbors_outside_cached_box_are_checked(self):
        if not self.rows:
            self.skipTest("Original archived PDF bundles are unavailable")
        row, page, pdf = self.rows[0]

        class PageProxy:
            def __init__(self, original, changed):
                self.original, self.changed = original, changed
                self.parent, self.number, self.rotation, self.rect = (
                    original.parent, original.number, original.rotation, original.rect)

            def get_text(self, *args, **kwargs):
                if not args and not kwargs:
                    return self.changed
                return self.original.get_text(*args, **kwargs)

            def get_textbox(self, *args, **kwargs):
                return self.original.get_textbox(*args, **kwargs)

        with pymupdf.open(pdf) as document:
            original = document[12]
            text = _text(original.get_text())
            quote = row["quote"]
            self.assertEqual(text.count(quote), 1)
            normalized = text.replace("。" + quote, "。若库存下降。" + quote)
            self.assertIsNone(decision(row, page, PageProxy(original, normalized)))
            later = text.replace(quote, quote + "因此豆粕价格将下跌。")
            self.assertIsNone(decision(row, page, PageProxy(original, later)))


if __name__ == "__main__":
    unittest.main()
