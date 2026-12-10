import gzip
import json
import unittest

import pymupdf

from .historical_named_supply_price_support import extraction_receipt
from .historical_quote_claim_identity import _norm, _source_hits, _stage_outputs
from .historical_view_fields import _text
from .history_claim_projection import _archived_route, adapt_route, build_pages_from_route
from .luna_digest_v2_contract import VIEW_GUARD_V10, page_extraction_schema, project_page_extraction
from .native_metric_clause_v2 import _reading, analyze
from .paths import ROOT, local_path, read_json, sha256


class NativeMetricClauseTests(unittest.TestCase):
    def test_related_product_can_only_be_the_explicit_premise(self):
        quote = "若棕榈油到港量增加，豆油商业库存可能回升。"
        reading = _reading(quote, "inventory", "豆油", {})
        self.assertEqual(reading["premise_products"], ["棕榈油"])
        self.assertEqual(reading["condition"], "若棕榈油到港量增加")
        self.assertEqual(reading["direction"], "up")
        quote = "由于原油供应预期增加，沥青炼厂加工成本继续回落。"
        reading = _reading(quote, "cost_profit", "沥青", {})
        self.assertEqual(reading["premise_products"], ["原油"])
        self.assertIsNone(reading["condition"])
        for invalid, topic, product in (
            ("若棕榈油到港量增加，豆油及菜油商业库存可能回升。", "inventory", "豆油"),
            ("若棕榈油到港量增加，商业库存可能回升。", "inventory", "豆油"),
            ("豆油商业库存增加，棕榈油库存同样回升。", "inventory", "豆油"),
            ("市场预计，若棕榈油到港量增加，豆油商业库存可能回升。", "inventory", "豆油"),
            ("玻璃：供应增加，考虑保留空单", "supply", "玻璃"),
            ("工业硅：库存转累库，预计后期将会", "inventory", "工业硅"),
            ("略收窄。短期企业库存仍有增加的可能；中期在反内卷", "inventory", "烧碱"),
        ):
            with self.subTest(text=invalid):
                self.assertIsNone(_reading(invalid, topic, product, {}))

    def test_boundaries_on_original_pdfs(self):
        source = ROOT / "data/agent_improvements/native-driver-claims-2025-20261210/rows.jsonl.gz"
        if not source.is_file():
            self.skipTest("Original claim census unavailable")
        expected = {
            "v2-view-18-65f10a210433d80b": "尿素开工：短期延续下行，预计8月重新走高",
            "v2-view-1-6ea452fb250d9d93": "工业硅：库存转累库，供需存走弱预期",
            "v2-view-6-dba08595b369f368": "国内进口大豆到港总量12月维持偏高位",
            "v2-view-23-bbe14f8c092bf02c": "国内豆油后续累库预期较强",
            "v2-view-8-1e3e50650e2b18f3": "国内豆油后期或将逐渐小幅去库",
        }
        linked = {"v2-view-23-bbe14f8c092bf02c", "v2-view-8-1e3e50650e2b18f3"}
        holds = {
            "v2-view-20-06b049bad8cc1029",  # Original block mentions a short position.
            "v2-view-34-f324ae1ccb59bed2",  # Archived line cuts off a continuation.
            "v2-view-33-f12d4a25f4e850a4",  # Adjacent product subjects in one heading.
            "v2-view-11-1531dbb7e911cd77",  # A printed investment-advice heading changes the scope.
        }
        tested = set()
        fields = page_extraction_schema()["properties"]["views"]["items"]["required"]
        with gzip.open(source, "rt", encoding="utf-8") as census:
            for line in census:
                report = json.loads(line)
                item_id = report["claim"]["item_id"]
                if item_id not in expected and item_id not in holds:
                    continue
                tested.add(item_id)
                with self.subTest(item_id=item_id, institution=report["institution"]):
                    path = local_path(report["bundle_path"])
                    parent = read_json(path)
                    row = next(view for view in parent["views"] if view["item_id"] == item_id)
                    pdf = local_path(report["pdf_path"])
                    digest = report["pdf_sha256"]
                    self.assertEqual(sha256(pdf), digest)
                    route_path, route, _ = _archived_route(path, parent)
                    effective, edition = adapt_route(route, pdf, parent)
                    pages, _ = build_pages_from_route(effective)
                    page = row["page_number"]
                    with pymupdf.open(pdf) as document:
                        reason, proof = analyze(row, pages[page], document[page - 1], report["products"])
                    if item_id in holds:
                        self.assertIsNone(proof)
                        continue
                    self.assertEqual(reason, "native_metric_clause_pending_review")
                    self.assertFalse(proof["admission"])
                    if item_id in linked:
                        self.assertEqual(proof["reading"]["premise_products"], ["大豆"])
                        self.assertEqual(proof["product_scope"]["product"], "豆油")
                    else:
                        self.assertTrue(proof["layout_boundary"]["following_block_bbox"])
                    self.assertIn(expected[item_id], proof["fields"]["statement"])
                    self.assertIn(_text(row["quote"]), proof["fields"]["statement"])
                    receipt = extraction_receipt(row, route_path, digest, {"source_section": {}}, set(edition["active_pages"]))
                    self.assertIsNotNone(receipt)
                    raw = {**{key: row.get(key) for key in fields}, **proof["fields"]}
                    if _norm(raw["quote"]) != _norm(row["quote"]):
                        original, = _stage_outputs(route_path, digest, {item_id})[item_id]
                        self.assertEqual(_source_hits(original[3], _norm(raw["quote"])).get(page), 1)
                    self.assertEqual(raw["direction"], "unknown")
                    self.assertIsNone(raw["price_direction"])
                    self.assertEqual(raw["price_implication"], "unknown")
                    projected, = project_page_extraction({"views": [raw]}, pages[page], digest,
                                                          report_products=report["products"], view_guard_version=VIEW_GUARD_V10,
                                                          apply_evidence_repairs=False)["views"]
                    self.assertFalse(projected["diagnostics"])
                    self.assertEqual(projected["evidence"], proof["source_evidence"])
                if tested == expected.keys() | holds:
                    break
        self.assertEqual(tested, expected.keys() | holds)
