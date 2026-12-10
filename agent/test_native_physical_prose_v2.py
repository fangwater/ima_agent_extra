import gzip
import json
import unittest

import pymupdf

from .historical_named_supply_price_support import extraction_receipt
from .historical_view_fields import _text
from .history_claim_projection import _archived_route, adapt_route, build_pages_from_route
from .luna_digest_v2_contract import VIEW_GUARD_V10, page_extraction_schema, project_page_extraction
from .native_physical_prose_v2 import analyze, surface, _reading, _sentence
from .paths import ROOT, local_path, read_json, sha256


class NativePhysicalProseTests(unittest.TestCase):
    def test_scope_conditions_and_unknown_aggregate(self):
        quote = "若物流受阻，焦炭供应继续减少，港口库存也可能下降。"
        reading = _reading(quote, "supply", "焦炭", {"condition_text": "若物流受阻"})
        self.assertEqual(reading["condition"], "若物流受阻")
        self.assertEqual(reading["direction"], "down")
        conflicting = "瓶片装置恢复生产，后期产量可能增加；若减产仍在延续，则部分产量可能下降。"
        self.assertIsNone(_reading(conflicting, "supply", "瓶片", {}))
        different_metrics = "短纤进口成本回落，部分企业加工利润回升。"
        self.assertEqual(_reading(different_metrics, "cost_profit", "短纤", {})["direction"], "unknown")
        for invalid, topic, target in (
            (quote + "焦炭价格或有支撑。", "supply", "焦炭"),
            ("市场预估焦炭近期供应将继续收缩，库存继续下降。", "inventory", "焦炭"),
            ("月开始棕油将大量到港，二季度库存回升。", "inventory", "棕榈油"),
            ("电解铝产业链中铝箔开工上升，电池箔需求稳定。", "demand", "电解铝"),
            ("玻璃去库进一步加速，将打开玻璃上行空间。", "inventory", "玻璃"),
            ("原油供应增加，燃料油出口需求持续改善。", "supply", "原油"),
        ):
            with self.subTest(invalid=invalid):
                self.assertIsNone(_reading(invalid, topic, target, {}))
        self.assertIsNone(_sentence("库存增加，供应充足", "库存增加"))
        self.assertIsNone(_sentence("库存增加。库存增加。", "库存增加"))
        self.assertEqual(_sentence("此前出库较慢。焦炭供应减少，\n库存下降。后续再观察。", "库存下降"),
                         ("焦炭供应减少，\n库存下降。", "此前出库较慢。", "后续再观察。"))

    def test_original_report_sentences_and_source_geometry(self):
        source = ROOT / "data/agent_improvements/native-driver-claims-2025-20261210/rows.jsonl.gz"
        if not source.is_file():
            self.skipTest("Original claim census unavailable")
        expected = {
            "v2-view-2-714fa7a567fc2421": ("需求下降", "down"),  # 国联期货，原油
            "v2-view-1-863b30cc61df28bb": ("产能利用率", "down"),  # 瑞达期货，聚氯乙烯
            "v2-view-5-789a3eeede5a5fbb": ("菜粕库存持续去化", "tight_or_draw"),  # 东海期货
            "v2-view-2-180cd845573d3ebc": ("累库预期", "loose_or_build"),  # 长江期货，苯乙烯
            "v2-view-9-754aafe3a9de4a67": ("加工费持续承压", "unknown"),  # 中泰期货，短纤
            "v2-view-33-ca1fe2db0c568fc4": ("加工费下行压力", "unknown"),  # 国泰君安期货，PTA
        }
        holds = {
            "v2-view-4-0faff2dbfccf667c",  # 弘业期货，原话明确包含菜油走势
            "v2-view-1-b9261f65627070d1",  # 方正中期期货，原话明确包含玻璃上行空间
            "v2-view-1-cf8ee4bb1e998d15",  # 国元期货，原话含市场预估
        }
        cases = {}
        with gzip.open(source, "rt", encoding="utf-8") as census:
            for line in census:
                report = json.loads(line)
                item_id = report["claim"]["item_id"]
                if item_id in expected or item_id in holds:
                    cases[item_id] = report
        self.assertEqual(set(cases), expected.keys() | holds)
        fields = page_extraction_schema()["properties"]["views"]["items"]["required"]
        for item_id, report in cases.items():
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
                    self.assertIsNone(surface(row, report["products"])[1])
                    self.assertIsNone(proof)
                    continue
                self.assertEqual(reason, "native_physical_prose_pending_review")
                self.assertFalse(proof["admission"])
                self.assertTrue(proof["native_lines"])
                receipt = extraction_receipt(row, route_path, digest, {"source_section": {}}, set(edition["active_pages"]))
                self.assertIsNotNone(receipt)
                literal, metric_direction = expected[item_id]
                raw = {**{key: row.get(key) for key in fields}, **proof["fields"]}
                self.assertIn(literal, raw["statement"])
                self.assertIn(_text(row["quote"]), raw["statement"])
                self.assertEqual(raw["metric_direction"], metric_direction)
                self.assertIsNone(raw["price_direction"])
                self.assertEqual(raw["price_implication"], "unknown")
                self.assertEqual(raw["direction"], "unknown")
                projected, = project_page_extraction({"views": [raw]}, pages[page], digest,
                                                      report_products=report["products"], view_guard_version=VIEW_GUARD_V10,
                                                      apply_evidence_repairs=False)["views"]
                self.assertFalse(projected["diagnostics"])
                self.assertEqual(projected["evidence"], proof["source_evidence"])
