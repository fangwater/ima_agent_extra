import unittest

from .luna_digest_v2_contract import project_page_extraction
from .quarterly_fact_comparison import VERSION, comparison_proof, printed_quarterly_header
from .test_luna_digest_v2_m4 import page
from .test_luna_digest_v2_m13 import _fact

_SOURCE = (
    "伊朗袭巴林美军雷达、美军空袭格什姆岛导弹设施、霍尔木兹两船触雷；IEA：三季度霍尔木兹外\n"
    "运910万桶/日环比+7%（去年同期2,140万桶）、四国10月出口1,553万桶/日环比+10%"
)
_QUOTE = "三季度霍尔木兹外运910万桶/日环比+7%"


def _raw(**overrides):
    return {**_fact(
        _QUOTE, subject="IEA统计的霍尔木兹外运", metric="三季度日均供应量变化",
        metric_category="supply", value="7", raw_value_text="7%", unit="%",
        comparison_kind="mom", comparison_basis_text="环比", period_text="三季度",
        measure_type="relative_change", source_name="IEA", source_role="cited_source",
        statement="三季度霍尔木兹外运环比增长7%。",
    ), **overrides}


def _evidence(text=_SOURCE):
    return {"page_number": 7, "matched_text": text, "bboxes": [[.1, .2, .9, .3]]}


class QuarterlyFactComparisonTest(unittest.TestCase):
    def test_bound_hormuz_rate_excludes_adjacent_month_and_prior_year(self):
        row = {**_raw(), "page_number": 7}
        result = comparison_proof(row, _evidence())
        self.assertEqual(result["printed_period"], "三季度")
        self.assertEqual(result["comparison_literal"], "环比")
        self.assertEqual(result["numeric_carrier"], "环比+7%")
        self.assertEqual(result["printed_frequency"], "unspecified")
        self.assertIsNone(result["named_reference_period"])
        self.assertNotIn("四国", result["bound_assertion"])
        self.assertNotIn("去年同期", result["bound_assertion"])
        for override in (
            {"value": "10"}, {"subject": "四国出口"}, {"metric": "三季度价格变化"},
            {"period_text": "二季度"}, {"comparison_basis_text": "10月"},
        ):
            with self.subTest(override=override):
                self.assertIsNone(comparison_proof({**row, **override}, _evidence()))

    def test_monthly_neighbor_and_month_within_quarter_stays_monthly(self):
        row = {**_raw(quote="四国10月出口1,553万桶/日环比+10%", subject="四国出口", metric="出口变化",
                      value="10", raw_value_text="10%", period_text="10月"), "page_number": 7}
        self.assertIsNone(comparison_proof(row, _evidence()))
        quote = "三季度10月外运环比+7%"
        row = {**_raw(quote=quote, subject="霍尔木兹外运"), "page_number": 7}
        self.assertIsNone(comparison_proof(row, _evidence("霍尔木兹" + quote)))

    def test_metric_cannot_cross_clause_or_named_comma(self):
        for text in ("三季度铁矿石外运910万桶/日；铜库存环比+7%",
                     "三季度铁矿石外运910万桶/日，铜库存环比+7%"):
            with self.subTest(text=text):
                row = {**_raw(quote="环比+7%", subject="铜库存", metric="铜库存变化"), "page_number": 7}
                self.assertIsNone(comparison_proof(row, _evidence(text)))
        row = {**_raw(), "page_number": 7}
        self.assertIsNone(comparison_proof(row, _evidence(_SOURCE + "；" + _SOURCE)))

    def test_explicit_quarter_label_is_retained_as_literal(self):
        text = "美三季度GDP年化季环比增速大幅上修至4.3%；10月耐用品订单环比增长初值0.2%"
        row = {**_raw(quote=text.split("；")[0], subject="美国GDP", metric="年化季环比增速",
                      value="4.3", raw_value_text="4.3%", comparison_basis_text="季环比"), "page_number": 7}
        self.assertEqual(comparison_proof(row, _evidence(text))["printed_frequency"], "quarterly")
        self.assertIsNone(comparison_proof({**row, "subject": "中国GDP"}, _evidence(text)))
        self.assertEqual(printed_quarterly_header("季度环比（%）"), "季度环比")
        self.assertIsNone(printed_quarterly_header("2026年10月与三季度环比"))

    def test_versioned_normal_projector_retains_monthly_neighbor(self):
        source = page(7, _SOURCE)
        versioned = {**source, "quarterly_fact_comparison_version": VERSION}
        adjacent = _raw(quote="四国10月出口1,553万桶/日环比+10%", subject="四国出口",
                        metric="出口变化", value="10", raw_value_text="10%", period_text="10月", source_name=None,
                        source_role="unknown", statement="四国10月出口环比增长10%。")
        raw = {"facts": [_raw(), adjacent]}
        old = project_page_extraction(raw, source, "2" * 64)["facts"]
        fixed = project_page_extraction(raw, versioned, "2" * 64)["facts"]
        self.assertEqual(old[0]["comparison_kind"], "mom")
        self.assertEqual(fixed[0]["comparison_kind"], "unknown")
        self.assertEqual(fixed[0]["comparison_basis_text"], "环比")
        self.assertEqual(fixed[0]["evidence"]["bboxes"], old[0]["evidence"]["bboxes"])
        self.assertEqual(fixed[1], old[1])
        contradictory = project_page_extraction({"facts": [_raw(period_text="10月")]}, versioned, "2" * 64)["facts"][0]
        self.assertEqual(contradictory["comparison_kind"], "unknown")
        self.assertIn("quarterly_comparison_scope_conflict", contradictory["diagnostics"])


if __name__ == "__main__":
    unittest.main()
