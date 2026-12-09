import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

import pymupdf

from .luna_digest_v2_contract import VIEW_GUARD_V10, project_page_extraction
from .luna_digest_v2_router import stable_item_id
from .page_field_evidence import VERSION, attach_field_pages
from .paths import ROOT
from .prepare import _bbox
from .test_luna_digest_v2_m4 import page, view
from .triage_page_quotes import near_ocr_lines


class PageFieldTests(unittest.TestCase):
    def test_crop_locator_distinguishes_han_substitution_from_number_or_missing_words(self):
        q = "但仍需警惕地缘不确定性及美联储12月加息即将到来的扰动"
        line = {"ocr_id": "p1-ocr183", "bbox": [0.1, 0.64, 0.95, 0.65]}
        (hit,) = near_ocr_lines(q, [{**line, "text": "综上，" + q.replace("到来", "到未") + "。"}])
        self.assertEqual((hit["cached_character"], hit["quote_character"]), ("未", "来"))
        for text in [q, q.replace("12", "11"), q.replace("地缘", ""), q.replace("地缘", "利率")]:
            self.assertEqual(near_ocr_lines(q, [{**line, "text": text}]), [])

    def test_same_row_same_column_and_conservative_replay(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "tmp") as tmp:
            path = Path(tmp) / "layout.pdf"
            with pymupdf.open() as doc:
                sheet = doc.new_page()
                for x, y, label in [
                    (45, 55, "品种"),
                    (250, 55, "周观点"),
                    (465, 55, "中线展望"),
                    (45, 155, "集运"),
                    (465, 155, "震荡"),
                ]:
                    sheet.insert_text((x, y), label, fontname="china-s")
                doc.save(path)
                blocks = [
                    {"id": f"p1-b{i}", "text": b[4], "bbox": _bbox(b[:4], sheet)}
                    for i, b in enumerate(sheet.get_text("words"))
                ]
            source = {1: {"page_number": 1, "blocks": blocks}}
            p = attach_field_pages(source, path, VERSION)[1]
        raw = view(
            subject="集运指数（欧线）",
            target_product="集运指数（欧线）",
            quote="震荡",
            kind="forecast",
            statement="中线展望震荡。",
            horizon_bucket="medium_term",
            horizon_text="中线",
            price_direction="range",
            price_implication="range",
            driver_tags=["市场分歧"],
            price_level="high",
        )

        def project(data, item):
            return project_page_extraction(
                {"views": [item]}, data, "a" * 64, view_guard_version=VIEW_GUARD_V10
            )["views"][0]

        good = project(p, raw)
        self.assertEqual(good["diagnostics"], [])
        self.assertEqual(good["item_id"], stable_item_id("v2-view", "a" * 64, 1, raw))
        self.assertEqual(good["subject"], "集运")
        self.assertEqual(good["evidence"]["table_cells"]["horizon_header"]["text"], "中线展望")
        self.assertEqual(good["conviction"], "unknown")
        self.assertEqual(good["driver_tags"], [])
        self.assertEqual(good["price_level"], "unknown")
        for candidate, item in [
            (source[1], raw),
            (p, {**raw, "subject": "铜", "target_product": "铜"}),
            (p, {**raw, "condition_text": "如果运价上涨"}),
            (p, {**raw, "statement": "高位承压，建议做空。"}),
        ]:
            self.assertIn("price_label_without_view_context", project(candidate, item)["diagnostics"])
        for index in [1, 3]:
            other = deepcopy(p)
            word = other["outlook_words"][index]
            other["outlook_words"].append({**word, "id": "other"})
            self.assertIn("price_label_without_view_context", project(other, raw)["diagnostics"])

    def test_technical_level_retains_qualifier_and_semantic_role(self):
        raw = {
            "subject": "铁矿石",
            "metric": "铁矿石期货短期支撑位",
            "kind": "observed",
            "metric_category": "price",
            "raw_value_text": "660",
            "value": None,
            "unit": None,
            "measure_type": "range",
            "comparison_kind": "unknown",
            "comparison_basis_text": None,
            "source_name": None,
            "source_role": "unknown",
            "asof": None,
            "period_text": "短期",
            "quote": "下方短期支撑660 附近",
            "statement": "铁矿石期货下方短期支撑位在660附近。",
        }

        def project(text, item, version=VERSION):
            return project_page_extraction(
                {"facts": [item]}, {**page(1, text), "page_field_version": version}, "b" * 64
            )["facts"][0]

        text = "铁矿石期货主力。上方短期压力690附近，下方短期支撑660附近，短期反弹。"
        good = project(text, raw)
        self.assertEqual((good["measure_type"], good["kind"], good["value"]), ("level", "estimate", "660"))
        self.assertEqual(good["diagnostics"], [])
        self.assertEqual(good["quote"], raw["quote"])
        for text_version, item, version in [
            (text, raw, None),
            (text, {**raw, "metric": "铁矿石压力位"}, VERSION),
            (text.replace("上方", "若后续下跌，上方"), raw, VERSION),
            ("铁矿石偏强，焦炭下方短期支撑660附近。", raw, VERSION),
            (text, {**raw, "raw_value_text": "66"}, VERSION),
            (text.replace("660附近", "660至680附近"), raw, VERSION),
        ]:
            self.assertTrue(project(text_version, item, version)["diagnostics"])

    def test_rate_reaching_a_level_differs_from_change_in_rate(self):
        q = "根据SMM数据，11月27日至12月3日四省再生铅开工率回升至40.10%"
        raw = {
            "subject": "再生铅炼厂",
            "metric": "四省再生铅开工率变化",
            "kind": "observed",
            "metric_category": "operating_rate",
            "raw_value_text": "40.10%",
            "value": "40.10",
            "unit": "%",
            "measure_type": "rate_change",
            "comparison_kind": "explicit_reference",
            "comparison_basis_text": "较前周",
            "source_name": "SMM",
            "source_role": "data_producer",
            "asof": None,
            "period_text": "11月27日至12月3日",
            "quote": q,
            "statement": "四省再生铅开工率回升至40.10%。",
        }
        for cue, expected in [("回升至", "level"), ("上升了", "rate_change"), ("可能回升至", "rate_change")]:
            quoted = q.replace("回升至", cue)
            projected = project_page_extraction(
                {"facts": [{**raw, "quote": quoted, "statement": raw["statement"].replace("回升至", cue)}]},
                {**page(1, quoted), "page_field_version": VERSION},
                "a" * 64,
            )["facts"][0]
            self.assertEqual(projected["measure_type"], expected)
            self.assertEqual(bool(projected["diagnostics"]), expected == "rate_change")


class FactReconciliationTests(unittest.TestCase):
    def setUp(self):
        from .fact_page_reconciliation import VERSION as rule

        self.rule = rule
        self.quote = "玻璃主力2705合约下跌1.29%"
        self.raw = {
            "kind": "observed",
            "subject": "玻璃",
            "metric": "玻璃主力2705合约涨跌幅",
            "metric_category": "price",
            "value": "-1.29",
            "raw_value_text": "1.29%",
            "unit": "%",
            "measure_type": "rate_change",
            "comparison_kind": "unknown",
            "source_role": "unknown",
            "quote": self.quote,
            "statement": self.quote + "。",
        }

    def project(self, raw, page_text, number=1, version=None):
        data = {**page(number, page_text), "page_field_version": version}
        return project_page_extraction({"facts": [raw]}, data, "a" * 64)["facts"][0]

    def test_return_uses_observed_contract_percent_and_preserves_signed_value(self):
        new = self.project(self.raw, self.quote, version=self.rule)
        old = self.project(self.raw, self.quote, version=VERSION)
        self.assertEqual(old["diagnostics"], ["rate_change_requires_percentage_points_or_bp"])
        self.assertEqual(
            (new["item_id"], new["measure_type"], new["value"], new["diagnostics"]),
            (old["item_id"], "relative_change", "-1.29", []),
        )
        for item, text in [
            ({**self.raw, "subject": "铜"}, self.quote),
            ({**self.raw, "value": "-1.28"}, self.quote),
            ({**self.raw, "unit": "bp"}, self.quote),
            (self.raw, "预计" + self.quote),
            ({**self.raw, "statement": "玻璃主力2706合约下跌1.29%。"}, self.quote),
            ({**self.raw, "metric": "玻璃主力2705合约波动率"}, self.quote),
            ({**self.raw, "metric": "玻璃主力2705合约波动率涨幅"}, self.quote),
            ({**self.raw, "metric": "玻璃主力2705合约涨幅"}, self.quote),
            ({**self.raw, "metric": "玻璃主力2705合约期现基差跌幅"}, self.quote),
            ({**self.raw, "metric_category": "operating_rate"}, self.quote),
        ]:
            self.assertNotEqual(
                self.project(item, text, version=self.rule)["measure_type"], "relative_change"
            )

    def test_drop_only_an_unbound_fact_with_a_unique_adjacent_admitted_twin(self):
        from .fact_page_reconciliation import reconcile_facts

        raw = {**self.raw, "measure_type": "relative_change"}
        pages = {1: page(1, "研报封面。"), 2: page(2, self.quote)}
        missing = self.project(raw, "研报封面。")
        good = {**self.project(raw, self.quote, 2), "review_status": "code_validated"}
        kept, links = reconcile_facts([missing, good], pages, self.rule, native_hits={self.quote: [[2, 1]]})
        self.assertEqual(kept, [good])
        self.assertEqual(links[0]["item"], missing)
        self.assertEqual(links[0]["canonical_item_id"], good["item_id"])
        other_match = {**good, "item_id": "another-admitted-item"}
        self.assertFalse(
            reconcile_facts(
                [missing, good, other_match], pages, self.rule, native_hits={self.quote: [[2, 1]]}
            )[1]
        )
        for hits in ({}, {self.quote: [[2, 1], [4, 1]]}, {self.quote: [[2, 2]]}):
            self.assertEqual(reconcile_facts([missing, good], pages, self.rule, native_hits=hits)[1], [])
        for other, source in [
            ({**good, "value": "-1.28"}, pages),
            ({**good, "source_name": "其他来源"}, pages),
            ({**good, "evidence": {**good["evidence"], "bboxes": [[0, 0, 0.1, 0.1]]}}, pages),
            ({**good, "review_status": "needs_code_repair"}, pages),
            (good, {**pages, 3: page(3, self.quote)}),
            (good, {**pages, 1: page(1, self.quote)}),
            (good, {2: pages[2]}),
            (good, {**pages, 2: page(2, self.quote + "；" + self.quote)}),
        ]:
            self.assertEqual(
                reconcile_facts([missing, other], source, self.rule, native_hits={self.quote: [[2, 1]]})[1],
                [],
            )
        self.assertEqual(reconcile_facts([missing, good], pages, VERSION, native_hits={})[0], [missing, good])

    def test_parent_numeric_check_matches_actual_storage_conversion(self):
        from .repair_non_price_directions import (
            PARENT_FACT_FIELDS,
            _check_parent_fact_rows,
        )

        source = dict.fromkeys(PARENT_FACT_FIELDS)
        source.update(item_id="fact", value=">80", evidence={}, diagnostics=["invalid_decimal_value"])
        stored = {**source, "value": None}
        _check_parent_fact_rows([stored], [source])
        with self.assertRaisesRegex(ValueError, "differs on value"):
            _check_parent_fact_rows([{**stored, "value": 80}], [source])
