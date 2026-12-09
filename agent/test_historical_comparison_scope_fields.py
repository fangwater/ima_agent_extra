import unittest

from .historical_comparison_scope_fields import decision
from .luna_digest_v2_router import bind_quote_to_page


_QUALITATIVE = {
    "kind": "observed", "page_number": 5, "subject": "欧洲三港ARA煤炭价格指数", "metric": "指数变动",
    "measure_type": "qualitative_state", "value": None, "unit": "美元/吨", "raw_value_text": None,
    "comparison_kind": "wow", "comparison_basis_text": "环比", "period_text": "截至10月23日",
    "quote": "欧洲三港ARA煤炭价格指数环比持平", "statement": "欧洲三港ARA煤炭价格指数环比持平，报收95.88美元/吨。",
    "diagnostics": ["comparison_frequency_not_explicit"],
}
_COAL = "欧洲三港ARA 煤炭价格指\n数环比持平，报收95.88 美元/吨。"
_YTD = {
    "kind": "observed", "page_number": 3, "subject": "农牧板块", "metric": "年初至今累计涨跌幅",
    "measure_type": "relative_change", "value": "-13.99", "unit": "%", "raw_value_text": "13.99%",
    "comparison_kind": "yoy", "comparison_basis_text": "年初至今", "period_text": "年初至今",
    "quote": "年初至今农牧板块累计下跌\n13.99%，在申万31个一级行业中排名第15位",
    "statement": "年初至今农牧板块累计下跌13.99%，在申万31个一级行业中排名第15位。",
    "diagnostics": ["comparison_frequency_not_explicit"],
}
_YTD_TEXT = (
    "年初至今农牧板块累计涨跌幅为-13.99%，跑输大盘。"
    "年初至今农牧板块累计下跌\n13.99%，在申万31个一级行业中排名第15位；同期沪深300指数下跌12.43%。"
)


def _proposal(row, literal):
    page = {"page_number": row["page_number"], "blocks": [{"id": "b1", "text": literal, "bbox": [.1, .1, .9, .2]}]}
    return decision(row, bind_quote_to_page(row["quote"], page), page)


class HistoricalComparisonScopeFieldsTests(unittest.TestCase):
    def test_generic_comparison_keeps_only_previous_period_relation(self):
        proof = _proposal(_QUALITATIVE, _COAL)
        self.assertEqual(proof["fields"], {"comparison_kind": "explicit_reference", "comparison_basis_text": "环比"})
        self.assertEqual(proof["diagnostics"], _QUALITATIVE["diagnostics"])
        self.assertEqual(proof["source_span"], "欧洲三港ARA 煤炭价格指\n数环比持平")

    def test_ytd_window_has_no_yoy_benchmark(self):
        proof = _proposal(_YTD, _YTD_TEXT)
        self.assertEqual(proof["fields"], {"comparison_kind": "unknown", "comparison_basis_text": None})
        self.assertEqual(proof["diagnostics"], _YTD["diagnostics"])
        self.assertEqual(proof["source_span"], "年初至今农牧板块累计下跌\n13.99%")

    def test_reference_cannot_be_taken_from_another_metric_or_statement(self):
        for label, fields, text in (
            ("other entity", {"subject": "理查德煤炭价格指数"}, _COAL),
            ("other metric", {"metric": "库存变动"}, _COAL),
            ("explicit benchmark", {}, _COAL.replace("，报收", "，较上周持平，报收")),
            ("conditional context", {}, "若" + _COAL),
            ("other measure", {"measure_type": "rate_change"}, _COAL),
        ):
            with self.subTest(label):
                self.assertIsNone(_proposal({**_QUALITATIVE, **fields}, text))

    def test_cumulative_value_benchmark_and_statement_ownership(self):
        for label, fields, text in (
            ("past year", {}, _YTD_TEXT.replace("，在申万", "，在申万", 1).replace("位；", "位，较去年同期下降；")),
            ("value mismatch", {"value": "13.99"}, _YTD_TEXT),
            ("another owner", {"subject": "有色板块"}, _YTD_TEXT),
            ("extra statement", {"statement": "农牧板块年初至今同比下降13.99%。"}, _YTD_TEXT),
            ("attached day reference", {"comparison_basis_text": "较上年同期"}, _YTD_TEXT),
        ):
            with self.subTest(label):
                self.assertIsNone(_proposal({**_YTD, **fields}, text))
