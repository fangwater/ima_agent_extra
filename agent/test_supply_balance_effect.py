from __future__ import annotations

import hashlib
import json
import unittest
from pathlib import Path

from agent.paths import ROOT
from agent.supply_balance_effect import (
    REPAIR_CODE, is_supply_price_pressure_claim, supply_balance_patch,
)


def row(product="纯碱", **changes):
    return {
        "page_number": 3, "target_product": product,
        "quote": "综合来看供需过剩格局压制纯碱价格",
        "statement": "供需过剩格局压制纯碱价格。",
        "subject": "纯碱供需", "topic_slot": "supply",
        "metric_direction": "loose_or_build", "price_direction": "down",
        "price_implication": "bearish", "stance_type": "fundamental_driver",
        "assertion_role": "forecast_or_view", "attribution_kind": "author",
        "strategy_action": "none", **changes,
    }


def page(text, product="纯碱"):
    return {"page_number": 3, "text": f"【{product}】\n{text}", "blocks": [
        {"id": "p3-b1", "bbox": [0.1, 0.1, 0.3, 0.13], "text": f"【{product}】"},
        {"id": "p3-b2", "bbox": [0.1, 0.15, 0.8, 0.19], "text": text},
    ]}


class SupplyBalanceEffectTests(unittest.TestCase):
    def test_real_sha_bound_2026_soda_and_2025_alumina(self):
        cases = (
            (
                "5fadb40a7f82feeace1f05d080df1c54eff8ea93744539fd997f8bd6b3319c7c",
                "data/hibor/futures-reports-realtime-20250101-20261231/files/2026-06/2026-06-23/d479611503aa5828f1318b5e902b0e60.pdf",
                3, row(), ["玻璃", "纯碱"], "p3-b39",
            ),
            (
                "5cd965080f3c0c36694d24946b45960029b926128aadc811ac42b5d4f2509d8b",
                "data/hibor/futures-reports-realtime-20250101-20261231/files/2026-06/2026-06-30/1b36593b22f31fc4eadb8601bf12a56b.pdf",
                3, row(statement="纯碱供需过剩格局压制价格。"), ["玻璃", "纯碱"], "p3-b42",
            ),
            (
                "7fcfda1fa97541b49480ef914af9972e9a40f7f96652c007751e44cff57113b9",
                "data/hibor/futures-reports-realtime-20250101-20261231/files/2025-12/2025-12-10/0939b0c61cb4b4ac1268b391ee233301.pdf", 14,
                row("氧化铝", page_number=14, quote="供需过剩格局继续压制氧化铝价格",
                    statement="供需过剩格局继续压制氧化铝价格。", subject="氧化铝供需及价格"),
                ["氧化铝"], "p14-b17",
            ),
        )
        for sha, pdf, number, record, products, block_id in cases:
            with self.subTest(sha=sha):
                if pdf:
                    source = ROOT / pdf
                    if not source.exists():
                        self.skipTest("archived source PDF unavailable")
                    self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), sha)
                artifacts = list((ROOT / "artifacts" / sha / "parse").glob("*/prepared.json"))
                if not artifacts:
                    self.skipTest("archived prepared page unavailable")
                document = json.loads(artifacts[0].read_text(encoding="utf-8"))
                self.assertEqual(document["sha256"], sha)
                original_page = document["pages"][number - 1]
                result = supply_balance_patch(record, original_page, products)
                self.assertEqual(result[0], {"price_direction": None})
                self.assertEqual(result[1]["code"], REPAIR_CODE)
                self.assertEqual(result[1]["block_ids"], [block_id])
                self.assertEqual(result[1]["scope"], "negative_fundamental_driver_only")

    def test_same_product_driver_with_opposing_overall_context(self):
        quote = "综合来看供需过剩格局压制纯碱价格"
        body = "需求疲弱。" + quote + "，而亏损后开工回落支撑纯碱价格；纯碱整体震荡。"
        result = supply_balance_patch(row(), page(body), ["玻璃", "纯碱"])
        self.assertEqual(result[0], {"price_direction": None})
        self.assertEqual(result[1]["scope"], "negative_fundamental_driver_only")
        self.assertEqual(result[1]["product"], "纯碱")

    def test_rejects_added_outlook_and_unbound_fields(self):
        quote = "综合来看供需过剩格局压制纯碱价格"
        original = page(quote)
        changes = (
            {"statement": "供需过剩格局压制纯碱价格，短期还将下跌。"},
            {"statement": "供需过剩格局持续压制纯碱价格。"},
            {"statement": "供需过剩格局压制纯碱价格上方空间。"},
            {"price_direction": "range"}, {"price_implication": "range"},
            {"contract": "SA2609"}, {"price_level": "high"},
            {"horizon_text": "短期"}, {"condition_text": "若库存累积"},
            {"attribution_kind": "cited_source"},
        )
        for change in changes:
            with self.subTest(change=change):
                self.assertIsNone(supply_balance_patch({**row(), **change}, original, ["纯碱"]))

    def test_rejects_cross_product_heading_and_duplicate_quote(self):
        quote = "综合来看供需过剩格局压制纯碱价格"
        for bad_page in (
            page(quote, "玻璃"),
            page("目录\n" + quote),
            page(quote + "。" + quote),
            {**page(quote), "blocks": page(quote)["blocks"] + [
                {"id": "p3-b3", "bbox": [0.1, 0.3, 0.8, 0.34], "text": quote}]},
        ):
            with self.subTest(bad_page=bad_page):
                self.assertIsNone(supply_balance_patch(row(), bad_page, ["玻璃", "纯碱"]))
        cross = row("菜粕", quote="短期受豆粕供应宽松压制",
                    statement="短期菜粕受豆粕供应宽松预期压制。", subject="菜粕价格")
        self.assertIsNone(supply_balance_patch(cross, page(cross["quote"], "菜粕"), ["菜粕", "豆粕"]))

    def test_new_schema_unknown_fields_and_source_boundaries(self):
        quote = "综合来看供需过剩格局压制纯碱价格"
        original = row()
        source_page = page(quote)
        for changes, expected in (
            ({"price_direction": None, "price_implication": "unknown"}, {"price_implication": "bearish"}),
            ({"price_direction": "unknown", "price_implication": "unknown"}, {"price_implication": "bearish"}),
            ({"price_direction": "down", "price_implication": "unknown"},
             {"price_direction": None, "price_implication": "bearish"}),
        ):
            record = {**original, **changes}
            with self.subTest(changes=changes):
                patch, audit = supply_balance_patch(record, source_page, ["纯碱"])
                self.assertEqual(patch, expected)
                self.assertEqual(record["quote"], quote)
                self.assertEqual(audit["matched_text"], quote)
        unchanged, audit = supply_balance_patch(
            {**original, "price_direction": None}, source_page, ["纯碱"])
        self.assertEqual(unchanged, {})
        self.assertEqual(audit["block_ids"], ["p3-b2"])

        for prefix in ("市场传闻，", "没有证据表明，", "据机构预计，", "否认，", "质疑，", "假设，"):
            with self.subTest(prefix=prefix):
                self.assertIsNone(supply_balance_patch(original, page(prefix + quote), ["纯碱"]))
        for suffix in ("的说法缺乏依据", "？", "，但上方空间有限", "，并不代表价格下跌"):
            with self.subTest(suffix=suffix):
                self.assertIsNone(supply_balance_patch(original, page(quote + suffix), ["纯碱"]))
        self.assertIsNone(supply_balance_patch(original, page(quote, "玻璃"), ["纯碱"]))
        self.assertIsNone(supply_balance_patch({**original, "attribution_name": "某证券公司"}, source_page, ["纯碱"]))
        self.assertIsNone(supply_balance_patch(original, page("据Wind数据，" + quote), ["纯碱"]))

        split_page = page(quote)
        split_page["blocks"].insert(1, {"id": "p3-bx", "bbox": [0.1, 0.132, 0.8, 0.146],
                                        "text": "如果市场传闻，"})
        self.assertIsNone(supply_balance_patch(original, split_page, ["纯碱"]))

    def test_scanned_itg_row_binds_product_trend_logic_and_publisher(self):
        sha = "b1b64bf535952ded988e19089d4e54f5f54d3b7d591ff1a7ffe89db7a72b27e9"
        artifact = next((ROOT / "artifacts" / sha / "parse").glob("*/prepared.json"), None)
        if artifact is None:
            self.skipTest("archived prepared page unavailable")
        document = json.loads(artifact.read_text(encoding="utf-8"))
        self.assertEqual(document["sha256"], sha)
        source_page = document["pages"][0]
        self.assertFalse(source_page["text"])
        quote = "国内氧化铝产能持续释放，供应过剩格局延续，价格承压。"
        record = row("氧化铝", page_number=1, quote=quote, statement=quote,
                     subject="氧化铝供需", attribution_name="李泽钜",
                     pdf_sha256=sha, direction="down", driver_tags=["产能释放", "供应过剩"])
        self.assertTrue(is_supply_price_pressure_claim(record))
        patch, audit = supply_balance_patch(record, source_page, ["氧化铝"])
        self.assertEqual(patch, {"price_direction": None, "direction": "unknown"})
        self.assertEqual(audit["block_ids"], ["p1-ocr36"])
        self.assertEqual(audit["ocr_row"]["product"]["line_id"], "p1-ocr34")
        self.assertEqual(audit["ocr_row"]["overall_trend"]["line_id"], "p1-ocr35")
        self.assertEqual(audit["publisher"]["line_id"], "p1-ocr4")
        firm_result = supply_balance_patch(
            {**record, "attribution_name": "国贸期货"}, source_page, ["氧化铝"])
        self.assertEqual(firm_result[1]["publisher"]["line_id"], "p1-ocr0")
        for altered in (
            {"statement": "氧化铝产能持续释放，供应过剩格局延续，价格承压。"},
            {"statement": "国内氧化铝产能释放，供应过剩格局延续，价格承压。"},
            {"target_product": "纯碱"},
            {"attribution_name": "某期货研究所"},
            {"attribution_name": "国贸期货研究所"},
            {"attribution_name": "国贸期货研究院"},
            {"driver_tags": ["产能释放", "行业亏损"]},
        ):
            with self.subTest(altered=altered):
                self.assertIsNone(supply_balance_patch({**record, **altered}, source_page, ["氧化铝"]))
        no_row = json.loads(json.dumps(source_page))
        no_row["ocr"]["lines"] = [line for line in no_row["ocr"]["lines"]
                                  if line["id"] != "p1-ocr34"]
        self.assertIsNone(supply_balance_patch(record, no_row, ["氧化铝"]))

    def test_scanned_itg_bounded_rephrasing_keeps_domestic_and_trend_separate(self):
        cases = (
            ("51f7f72913bc1e4c675a7922d1643683f796d7abda19883cd71aba1281f953ee",
             "国内产能持续释放，供应过剩延续，氧化铝价格承压。", None),
            ("734bf4b372e846dd4c7e042d5f63406781b80fdb111fe6d3abf487775fb9b266",
             "国内产能持续释放、供应过剩延续，氧化铝价格承压。", "国贸期货"),
        )
        quote = "国内氧化铝产能持续释放，供应过剩格局延续，价格承压。"
        for sha, statement, publisher in cases:
            with self.subTest(sha=sha):
                artifact = next((ROOT / "artifacts" / sha / "parse").glob("*/prepared.json"), None)
                if artifact is None:
                    self.skipTest("archived prepared page unavailable")
                document = json.loads(artifact.read_text(encoding="utf-8"))
                self.assertEqual(document["sha256"], sha)
                record = row("氧化铝", page_number=1, quote=quote, statement=statement,
                             subject="氧化铝供需", attribution_name=publisher)
                patch, audit = supply_balance_patch(record, document["pages"][0], ["氧化铝"])
                self.assertEqual(patch, {"price_direction": None})
                self.assertEqual(audit["ocr_row"]["overall_trend"]["text"], "震荡")
                self.assertEqual(audit["ocr_row"]["logic"]["text"], quote)
                self.assertIsNone(supply_balance_patch(
                    {**record, "statement": statement.replace("国内", "", 1)},
                    document["pages"][0], ["氧化铝"]))

    def test_real_soda_opposing_tags_and_missing_context(self):
        sources = (
            ("5fadb40a7f82feeace1f05d080df1c54eff8ea93744539fd997f8bd6b3319c7c",
             ["供需过剩", "行业亏损", "成本支撑"], ["行业亏损", "成本支撑"]),
            ("5cd965080f3c0c36694d24946b45960029b926128aadc811ac42b5d4f2509d8b",
             ["供需过剩", "行业亏损"], ["行业亏损"]),
        )
        for sha, tags, removed in sources:
            with self.subTest(sha=sha):
                artifact = next((ROOT / "artifacts" / sha / "parse").glob("*/prepared.json"), None)
                if artifact is None:
                    self.skipTest("archived prepared page unavailable")
                source_page = json.loads(artifact.read_text(encoding="utf-8"))["pages"][2]
                record = row(driver_tags=tags, direction="down")
                patch, audit = supply_balance_patch(record, source_page, ["纯碱", "玻璃"])
                self.assertEqual(patch, {"price_direction": None, "direction": "unknown",
                                         "driver_tags": ["供需过剩"]})
                self.assertEqual([x["tag"] for x in audit["removed_driver_tags"]], removed)
                shortened = {**source_page, "text": "【纯碱】\n" + record["quote"]}
                self.assertIsNone(supply_balance_patch(record, shortened, ["纯碱", "玻璃"]))
                document = json.loads(artifact.read_text(encoding="utf-8"))
                covered_page = {**source_page, "pdf_sha256": sha,
                                "publisher_page": {**document["pages"][0], "pdf_sha256": sha}}
                credited = {**record, "attribution_name": "信达期货研究所"}
                credited_result = supply_balance_patch(credited, covered_page, ["纯碱", "玻璃"])
                self.assertEqual(credited_result[1]["publisher"]["line_id"], "p1-b1")

    def test_classifier_requires_complete_same_product_clause(self):
        self.assertTrue(is_supply_price_pressure_claim(row()))
        for quote in ("供应过剩格局延续，价格承压。", "国内氧化铝产能持续释放，价格承压。",
                      "国内氧化铝产能持续释放，供应过剩格局延续，纯碱价格承压。"):
            self.assertFalse(is_supply_price_pressure_claim(row("氧化铝", quote=quote)))

    def test_later_page_publisher_requires_sha_matched_cover_proof(self):
        sha = "a" * 64
        record = row(attribution_name="国贸期货", pdf_sha256=sha)
        source_page = page(record["quote"])
        cover = {"page_number": 1, "pdf_sha256": sha, "blocks": [
            {"id": "p1-b0", "text": "ITG国贸期货", "bbox": [0.01, 0.01, 0.15, 0.03]},
        ]}
        self.assertIsNone(supply_balance_patch(record, source_page, ["纯碱"]))
        self.assertIsNone(supply_balance_patch(
            record, {**source_page, "publisher_page": {**cover, "pdf_sha256": "b" * 64}}, ["纯碱"]))
        patch, audit = supply_balance_patch(
            record, {**source_page, "publisher_page": cover}, ["纯碱"])
        self.assertEqual(patch, {"price_direction": None})
        self.assertEqual(audit["publisher"]["line_id"], "p1-b0")
        self.assertIsNone(supply_balance_patch(
            {**record, "attribution_name": "国贸期货研究所"},
            {**source_page, "publisher_page": cover}, ["纯碱"]))
        full_cover = {**cover, "blocks": [
            {"id": "p1-b0", "text": "国贸期货研究所", "bbox": [0.01, 0.01, 0.17, 0.03]},
        ]}
        full_result = supply_balance_patch(
            {**record, "attribution_name": "国贸期货研究所"},
            {**source_page, "publisher_page": full_cover}, ["纯碱"])
        self.assertEqual(full_result[1]["publisher"]["text"], "国贸期货研究所")
        no_record_sha = {**record, "pdf_sha256": None}
        self.assertEqual(supply_balance_patch(
            no_record_sha, {**source_page, "pdf_sha256": sha, "publisher_page": cover},
            ["纯碱"])[1]["publisher"]["line_id"], "p1-b0")
        self.assertIsNone(supply_balance_patch(
            record, {**source_page, "pdf_sha256": "b" * 64, "publisher_page": cover},
            ["纯碱"]))
        source_credit = {**cover, "blocks": [
            {"id": "p1-b0", "text": "资料来源：国贸期货", "bbox": [0.01, 0.01, 0.17, 0.03]},
        ]}
        self.assertIsNone(supply_balance_patch(
            record, {**source_page, "publisher_page": source_credit}, ["纯碱"]))


if __name__ == "__main__":
    unittest.main()
