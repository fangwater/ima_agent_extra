from copy import deepcopy
from unittest import TestCase
from unittest.mock import Mock, patch

from . import printed_operating_rate_level as operating, scanned_futures_return as scanned
from .luna_digest_v2_router import bind_quote_to_page


class PrintedOperatingRateLevelTest(TestCase):
    def check(self, *, prefix=None, quote=None, **changes):
        row = {
            "page_number": 2, "kind": "observed", "metric_category": "operating_rate", "measure_type": "rate_change",
            "unit": "%", "metric": "合成气制开工率", "canonical_product": "乙二醇", "subject": "乙二醇合成气制",
            "quote": quote or "合成气制开工率84.69（+1.65）%", "statement": "合成气制开工率为84.69%。",
            "raw_value_text": "84.69", "value": 84.69, "comparison_kind": "unknown", "comparison_basis_text": "（+1.65）",
            "source_name": "CCF", "period_text": "截止12月3日",
            "review_status": "needs_code_repair", "diagnostics": [operating.DIAGNOSTIC],
            **changes,
        }
        context = prefix if prefix is not None else "据CCF，截止12月3日，乙二醇综合开工率78.51%，预计一厂重启；"
        page = {"page_number": 2, "blocks": [{"id": "p2-b1", "bbox": [.1, .2, .9, .3],
                                           "text": context + row["quote"] + "。"}]}
        return operating.decision(row, bind_quote_to_page(row["quote"], page), page)

    def test_standalone_level_beside_a_separate_signed_note(self):
        for quote in ("合成气制开工率84.69（+1.65）%", "合成气制开工率84.69%（+1.65）"):
            with self.subTest(quote=quote):
                proof = self.check(quote=quote)
                self.assertEqual(proof["printed_level"], "84.69%")
                self.assertEqual(proof["fields"], {"measure_type": "level", "comparison_kind": "unknown",
                                                   "comparison_basis_text": None})

    def test_other_source_semantics_stay_pending(self):
        for changes in (
            {"raw_value_text": "1.65", "value": 1.65},
            {"statement": "合成气制开工率为84.69%，增加1.65个百分点。"},
            {"quote": "合成气制开工率下降1.65个百分点"},
            {"comparison_kind": "wow", "comparison_basis_text": "上周"},
            {"subject": "乙二醇油制"}, {"period_text": "截止12月15日"},
            {"prefix": "据CCF，截止12月3日，乙二醇综合开工率78.51%，预计，"},
            {"prefix": "据CCF，截止12月3日，甲醇开工率78.51%；"},
        ):
            with self.subTest(changes=changes):
                self.assertIsNone(self.check(**changes))


class ScannedFuturesReturnTest(TestCase):
    def setUp(self):
        self.header = {"id": "p1-ocr1", "bbox": [.1, .08, .2, .1], "text": "2026/11/2", "confidence": .99}
        self.review = {"id": "p1-ocr2", "bbox": [.1, .6, .9, .62], "confidence": .985,
                       "text": "（1）行情回顾：10月30日，沪金期货主力合约收跌1.65%至855.18元/克；沪银期货主力合约收跌6.39%至12093元/千克。"}
        self.page = {"page_number": 1, "status": "ocr_required", "blocks": [],
                     "ocr": {"status": "complete", "region": [0, 0, 1, 1], "lines": [self.header, self.review]}}
        parser = "pymupdf-ocr-layout-4"
        self.document = {"sha256": "fixture", "status": "prepared", "schema_version": "1.0", "page_count": 1,
                         "pages": [self.page], "parser_version": parser,
                         "parse_config": {"parser_version": parser, "dpi": 120}}
        self.pdf_page = Mock(number=0)
        self.pdf_page.parent.page_count = 1
        self.row = {
            "kind": "observed", "asof": "2026-10-30", "page_number": 1, "measure_type": "rate_change",
            "unit": "%", "metric": "沪金期货主力合约收盘涨跌幅", "metric_category": "price",
            "subject": "沪金期货主力合约", "quote": "10月30日，沪金期货主力合约收跌1.65%至855.18元/克",
            "statement": "10月30日沪金期货主力合约收跌1.65%。", "value": -1.65, "raw_value_text": "1.65%",
            "review_status": "needs_code_repair", "diagnostics": [scanned.DIAGNOSTIC],
            "comparison_basis_text": "收跌", "comparison_kind": "unknown", "period_text": "10月30日",
        }

    def check(self, rendered=True, *, routed=None, **changes):
        route = routed if routed is not None else deepcopy(self.page)
        row = {**self.row, **changes}
        row["evidence"] = bind_quote_to_page(row["quote"], route)
        render = {"sha256": "render", "dpi": 200, "pixels": [100, 200]} if rendered else None
        with patch.object(scanned, "load_scanned_basis_prepared_ref", return_value=("frozen", self.document)), \
             patch.object(scanned, "_bound_render", return_value=render):
            return scanned.proof(row, route, self.pdf_page, "fixture", {"sha256": "prepared"})

    def test_date_and_close_preserved_and_comparator_stays_unknown(self):
        proof = self.check()
        self.assertEqual(proof["observed_date"], "2026-10-30")
        self.assertEqual(proof["issue_date"], "2026-11-02")
        self.assertEqual(proof["closing_level_in_same_clause"], "855.18")
        self.assertEqual(proof["fields"]["measure_type"], "relative_change")
        self.assertIsNone(proof["fields"]["comparison_basis_text"])

    def test_holds_wrong_dates_roles_signs_or_render(self):
        for changes in ({"asof": "2026-11-02"}, {"statement": "10月31日沪金期货主力合约收跌1.65%。"},
                        {"period_text": "10月31日"}, {"value": 1.65}, {"subject": "沪银期货主力合约"},
                        {"rendered": False}, {"comparison_basis_text": "前一交易日"}):
            with self.subTest(changes=changes):
                self.assertIsNone(self.check(**changes))

    def test_holds_duplicate_header_or_shifted_routed_coordinates(self):
        route = deepcopy(self.page)
        route["ocr"]["lines"][1]["bbox"][1] += .01
        self.assertIsNone(self.check(routed=route))
        self.page["ocr"]["lines"].append({**self.header, "id": "p1-ocr3", "text": "2026/11/1"})
        self.assertIsNone(self.check())
