"""Regression coverage for the L/LPG mix-up on the original printed detail page."""
from copy import deepcopy
import unittest

import pymupdf

from . import printed_energy_detail as detail
from .historical_printed_outlook_logic import source_receipt
from .historical_quote_claim_identity import _stage_outputs
from .history_claim_projection import _archived_route
from .luna_digest_v2_reproject import build_pages_from_route
from .paths import ROOT, local_path, read_json
from .price_read_protection import price_evidence_hold


class PrintedEnergyDetailTests(unittest.TestCase):
    def test_exchange_codes_and_neighboring_symbols(self):
        self.assertEqual(detail.symbol_product("L"), "聚乙烯")
        self.assertEqual(detail.symbol_product("PG"), "液化石油气")
        self.assertEqual(detail.symbol_product("LPG"), "液化石油气")
        self.assertEqual(detail.symbol_product("PP"), "聚丙烯")
        self.assertIsNone(detail.symbol_product("LP"))

    def test_original_october_energy_report(self):
        source = ROOT / "data/agent_improvements/daily-energy-printed-contract-source-20261210/catalog-source-census.json"
        if not source.is_file():
            self.skipTest("Original catalog evidence unavailable")
        entry = next(e for e in read_json(source)["reports"] if e["day"] == "2026-10-09")
        bundle_path = local_path(entry["bundle_path"])
        parent = read_json(bundle_path)
        route_path, route, _ = _archived_route(bundle_path, parent)
        pages = build_pages_from_route(route)[0]
        old = next(r for r in parent["views"] if r["target_product"] == "液化石油气" and r["page_number"] == 4
                   and r["quote"] == "关注原油及煤炭价格走势、新增产能投放进度。")
        pdf = local_path(parent["pdf_path"])
        with pymupdf.open(pdf) as doc:
            proof = detail.prove(old, pages, doc, entry["day"])
            self.assertEqual((proof["symbol"], proof["owner"], proof["role"]), ("L", "聚乙烯", "risk"))
            corrected = detail.correct(old, proof)
            self.assertEqual(corrected["review_status"], "review_required")
            self.assertTrue(price_evidence_hold(corrected))
            self.assertEqual(detail.original(corrected, detail.receipt(corrected)), old)
            for field in ("attribution_name", "quote", "evidence", "conviction", "assertion_role", "driver_tags", "subject"):
                self.assertEqual(corrected[field], old[field], field)
            for change in ({"target_product": "聚乙烯"}, {"attribution_name": "李某"},
                           {"evidence": {**old["evidence"], "bboxes": [[0, 0, .4, .1]]}},
                           {"review_status": "verified"}, {"condition_text": "若油价上涨"},
                           {"quote": "空LP价差持有。"}):
                self.assertIsNone(detail.prove({**old, **change}, pages, doc, entry["day"]))
            self.assertIsNone(detail.prove(old, pages, doc, "2026-10-08"))
            self.assertFalse(detail.unique_changes([old, corrected], [(old, proof)]))
            self.assertFalse(detail.unique_changes([old], [(old, proof), ({**old, "item_id": "copy"}, proof)]))
            for v in parent["views"]:
                if v["target_product"] == "液化石油气" and detail._paper_lines(doc[v["page_number"]-1])[0]["text"].startswith("LPG："):
                    self.assertIsNone(detail.prove(v, pages, doc, entry["day"]))
            page = doc[3]
            region = pymupdf.Rect(proof["visible_detail"][0]["bbox"]) * pymupdf.Matrix(page.rect.width, page.rect.height)
            page.draw_rect(region, color=None, fill=(1, 1, 1), overlay=True)
            self.assertIsNone(detail.prove(old, pages, doc, entry["day"]))
        first = _stage_outputs(route_path, parent["pdf_sha256"], {old["item_id"]})[old["item_id"]]
        self.assertTrue(source_receipt(old, first))
        self.assertIsNone(source_receipt(old, first + first))
        self.assertIsNone(source_receipt({**old, "target_product": "聚乙烯"}, first))
