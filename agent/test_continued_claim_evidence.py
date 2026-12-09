import unittest

import pymupdf

from .continued_claim_evidence import locate, recover
from .luna_digest_v2_contract import project_page_extraction
from .page_field_evidence import V3_VERSION, V4_VERSION
from .prepare import _bbox


def _page(source):
    n = source.number + 1
    blocks = [
        {"id": f"p{n}-b{i}", "bbox": _bbox(block[:4], source), "text": block[4]}
        for i, block in enumerate(source.get_text("blocks", sort=True))
    ]
    return {"page_number": n, "blocks": blocks}


def _iron(separation=0):
    doc = pymupdf.open()
    page = doc.new_page(width=900, height=1000)
    page.insert_text((65, 900), "月上中旬到港将逐步修复；1-10月我国铁矿砂及其精矿累计进口10.6亿吨（同比", fontname="china-s", fontsize=12)
    page = doc.new_page(width=900, height=1000)
    page.insert_text((65 + separation, 60), "+3.1%），叠加稀土产能投放，区域市场状况仍需关注。", fontname="china-s", fontsize=12)
    return doc


def _iron_row():
    return {
        "kind": "observed", "subject": "我国铁矿砂及其精矿", "metric": "我国铁矿砂及其精矿累计进口同比变化",
        "metric_category": "supply", "raw_value_text": "3.1%", "value": "3.1", "unit": "%",
        "measure_type": "relative_change", "comparison_kind": "yoy", "comparison_basis_text": "同比",
        "period_text": "1-10月", "asof": None, "source_name": None, "source_role": "unknown",
        "statement": "1—10月我国铁矿砂及其精矿累计进口同比增长3.1%。", "quote": "累计进口10.6亿吨（同比+3.1%）",
    }


class ContinuedClaimEvidenceTests(unittest.TestCase):
    def test_original_iron_ore_pattern_proves_yoy_and_two_physical_boxes(self):
        with _iron() as doc:
            pages = {n: _page(doc[n - 1]) for n in (1, 2)}
            row = _iron_row()
            fields, evidence = recover(row, "facts", pages[1], pages, lambda: doc)
            self.assertEqual(fields, {})
            self.assertEqual(evidence["page_number"], 1)
            self.assertEqual([span["page_number"] for span in evidence["page_spans"]], [1, 2])
            self.assertEqual(evidence["bboxes"], evidence["page_spans"][0]["bboxes"])
            self.assertEqual(evidence["page_spans"][0]["quote_fragment"], "累计进口10.6亿吨（同比")
            self.assertEqual(evidence["page_spans"][1]["quote_fragment"], "+3.1%）")

    def test_location_does_not_prove_source_date_product_or_direction(self):
        with _iron() as doc:
            pages = {n: _page(doc[n - 1]) for n in (1, 2)}
            original = _iron_row()
            for changes in (
                {"period_text": "10月"}, {"value": "-3.1"}, {"asof": "2026-12-04"},
                {"subject": "我国铁矿石成品"}, {"comparison_kind": "mom"}, {"source_name": "海关"},
                {"statement": original["statement"].replace("增长", "下降")},
            ):
                with self.subTest(changes=changes):
                    row = {**original, **changes}
                    self.assertIsNotNone(locate(row, "facts", pages[1], pages, lambda: doc))
                    self.assertIsNone(recover(row, "facts", pages[1], pages, lambda: doc))

    def test_projector_requires_supported_source_kind_and_frozen_rule(self):
        with _iron() as doc:
            pages = {n: _page(doc[n - 1]) for n in (1, 2)}
            raw = _iron_row()
            _, proof = recover(raw, "facts", pages[1], pages, lambda: doc)
            checked = {**pages[1], "pending_claim_review": V3_VERSION,
                       "reviewed_cell_fields": raw, "reviewed_cell_kind": "facts"}
            for version, kind, expected in (
                (V3_VERSION, "native_continued_fact", False),
                (V4_VERSION, "native_continued_quote", False),
                (V4_VERSION, "native_continued_fact", True),
            ):
                with self.subTest(version=version, kind=kind):
                    page = {**checked, "extended_claim_version": version,
                            "reviewed_cell_evidence": {**proof, "source_kind": kind}}
                    row, = project_page_extraction({"facts": [raw]}, page, "f" * 64)["facts"]
                    self.assertEqual(row["diagnostics"] == [], expected)
                    if expected:
                        self.assertEqual(row["evidence"]["page_spans"], proof["page_spans"])
                    else:
                        self.assertIn("quote_not_found_on_page", row["diagnostics"])

    def test_misaligned_columns_missing_edition_page_or_changed_boxes_rejected(self):
        with _iron(80) as doc:
            pages = {n: _page(doc[n - 1]) for n in (1, 2)}
            self.assertIsNone(locate(_iron_row(), "facts", pages[1], pages, lambda: doc))
        with _iron() as doc:
            pages = {n: _page(doc[n - 1]) for n in (1, 2)}
            self.assertIsNone(locate(_iron_row(), "facts", pages[1], {1: pages[1]}, lambda: doc))
            pages[2]["blocks"][0]["bbox"][0] += .01
            self.assertIsNone(locate(_iron_row(), "facts", pages[1], pages, lambda: doc))

    def test_ningzheng_pattern_requires_both_totals_source_and_nested_units(self):
        text = (
            "【短评-硅铁】Mysteel统计全国60家独立硅铁企业样本：全国库存量79700吨，环比减3.55%，减2930吨。"
            "其中内蒙古51400吨（减2500），宁夏9200吨（增200），甘肃7400吨（增150），陕西5100吨（减500），"
            "青海6600吨（减280），四川0吨（平）。"
        )
        row = {
            "kind": "observed", "subject": "硅铁", "metric": "甘肃硅铁库存变化", "metric_category": "inventory",
            "raw_value_text": "150", "value": "150", "unit": "吨", "measure_type": "absolute_change",
            "comparison_kind": "unknown", "comparison_basis_text": "增", "period_text": "当前统计",
            "asof": None, "source_name": "Mysteel", "source_role": "data_producer",
            "statement": "甘肃硅铁库存增加150吨。", "quote": "甘肃7400（增150）",
        }
        for body, expected in ((text, True), (text.replace("79700", "79800"), False),
                               (text.replace("减2930吨", "减2920吨"), False),
                               (text.replace("Mysteel", "Wind"), False)):
            with self.subTest(expected=expected, source=body), pymupdf.open() as doc:
                source = doc.new_page(width=2000, height=800)
                source.insert_text((75, 150), body, fontname="china-s", fontsize=6)
                page = _page(source)
                result = recover(row, "facts", page, {1: page}, lambda: doc)
                if expected:
                    self.assertEqual(result[0], {"quote": "甘肃7400吨（增150）"})
                    self.assertEqual(result[1]["page_spans"][0]["quote_fragment"], "甘肃7400吨（增150）")
                else:
                    self.assertIsNone(result)

    def test_usda_scope_keeps_export_origin_destination_and_distinct_totals(self):
        row = {
            "kind": "observed", "subject": "大豆", "metric": "中国当前年度累计出口销售大豆", "metric_category": "demand",
            "raw_value_text": "1730", "value": "1730", "unit": "万吨", "measure_type": "level",
            "comparison_kind": "unknown", "comparison_basis_text": None, "period_text": "当前年度", "asof": None,
            "source_name": "USDA", "source_role": "data_producer",
            "statement": "美国当前年度对中国累计出口销售大豆1730万吨。", "quote": "当前年度对中国累计出口销售1730万吨",
        }
        with pymupdf.open() as doc:
            first = doc.new_page(width=1000, height=1000)
            first.insert_text((75, 875), "（1）据USDA出口销售数据显示，11月12日至11月19日当周美国出口销售大豆76万吨，当前年度",
                              fontname="china-s", fontsize=10)
            first.insert_text((75, 896), "累计出口销售大豆3365万吨，同比增加1304万吨；其中当周对中国出口销售大豆8万吨，当前年度对",
                              fontname="china-s", fontsize=10)
            second = doc.new_page(width=1000, height=1000)
            second.insert_text((75, 91), "中国累计出口销售1730万吨，同比增加1479万吨。（2）据Mysteel数据显示，样本库存保持稳定。",
                               fontname="china-s", fontsize=10)
            pages = {n: _page(doc[n - 1]) for n in (1, 2)}
            fields, evidence = recover(row, "facts", pages[2], pages, lambda: doc)
            self.assertEqual(fields, {"metric": "美国当前年度对中国累计出口销售大豆"})
            self.assertEqual(evidence["bboxes"], evidence["page_spans"][1]["bboxes"])
            changed = {**row, "raw_value_text": "3365", "value": "3365",
                       "statement": "美国当前年度对中国累计出口销售大豆3365万吨。"}
            self.assertIsNone(recover(changed, "facts", pages[2], pages, lambda: doc))
