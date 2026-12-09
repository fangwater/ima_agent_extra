import unittest

from .luna_digest_v2_router import bind_quote_to_page
from .observation_window_fields import decision


def evaluate(source, quote, statement=None, **overrides):
    page = {"page_number": 1, "blocks": [{"id": "b1", "bbox": [.1, .1, .9, .2], "text": source}]}
    row = {
        "kind": "observed", "review_status": "needs_code_repair", "subject": "LME镍",
        "metric": "周涨跌幅", "page_number": 1, "value": "-1.13", "raw_value_text": "1.13%",
        "unit": "%", "measure_type": "relative_change", "period_text": "本周",
        "comparison_kind": "wow", "comparison_basis_text": "本周", "quote": quote,
        "statement": statement or quote, "diagnostics": ["comparison_frequency_not_explicit"],
        **overrides,
    }
    return decision(row, bind_quote_to_page(quote, page), page)


class ObservationWindowFactTests(unittest.TestCase):
    def test_period_and_subject_can_change_order_between_quote_and_statement(self):
        q = "本周LME 镍下跌1.13%"
        proof = evaluate("新能源金属方面：" + q + "、钴下跌9.15%。", q, "LME镍本周下跌1.13%。")
        self.assertEqual(proof["fields"], {"comparison_kind": "unknown", "comparison_basis_text": None})
        self.assertEqual(proof["observation_window"], "本周")
        self.assertIn("钴下跌9.15%", proof["source_span"])

    def test_week_ending_date_and_physical_stock_amount(self):
        q = "11月13日当周NAND价格上涨0.42%"
        self.assertIsNotNone(evaluate(q, q, subject="NAND", period_text="11月13日当周",
                                      comparison_basis_text=None, value=".42", raw_value_text="0.42%"))
        q = "本周（20261102-20261106）沪深300涨1.73%"
        self.assertIsNotNone(evaluate(q, q, "本周沪深300上涨1.73%。", subject="沪深300",
                                      period_text="本周（20261102-20261106）", comparison_basis_text=None,
                                      value="1.73", raw_value_text="1.73%"))
        q = "棉花本周库存减少6222张"
        self.assertIsNotNone(evaluate(q, q, subject="棉花", metric="库存变化", value="-6222",
                                      measure_type="absolute_change", raw_value_text="6222", unit="张"))

    def test_previously_passing_week_window_still_separates_observation_from_base(self):
        q = "本周沪深300指数上涨1.73%"
        for kind in ("wow", "unknown"):
            proof = evaluate(q, q, subject="沪深300指数", value="1.73", raw_value_text="1.73%",
                             review_status="ready_for_review", diagnostics=[], comparison_kind=kind)
            self.assertEqual(proof["fields"]["comparison_basis_text"], None)
        self.assertIsNone(evaluate(q, q, subject="沪深300指数", value="1.73", raw_value_text="1.73%",
                                   review_status="ready_for_review", diagnostics=[], comparison_basis_text=None))

    def test_separate_list_of_other_indicators_has_its_own_frequency(self):
        q = "11月13日当周NAND价格上涨0.42%"
        source = "本周DXI指数、DRAM价格分别上涨0.40%、0.66%，" + q
        proof = evaluate(source, q, subject="NAND", period_text="11月13日当周", comparison_basis_text="11月13日当周",
                         raw_value_text="0.42%", value="0.42")
        self.assertIsNotNone(proof)

    def test_reject_forecast_comparator_other_owner_or_incompatible_fields(self):
        q = "本周LME 镍下跌1.13%"
        for label, source, quote, fields in [
            ("explicit frequency elsewhere in the same sentence", q + "，同比降幅扩大。", q, {}),
            ("page-wide definition", "本表涨跌幅统一较前收盘计算。" + q, q, {}),
            ("benchmark in statement", q, q, {"statement": "本周LME镍同比下跌1.13%。"}),
            ("benchmark in metric", q, q, {"metric": "价格周环比变化"}),
            ("observed versus forecast", "若" + q, q, {}),
            ("same amount different owner", "本周LME镍持平，锌下跌1.13%", "本周LME镍持平，锌下跌1.13%", {}),
            ("same owner elsewhere", q + "，另一栏亦载" + q, q, {}),
            ("different sign", q, q, {"value": "1.13"}),
            ("different unit", q, q, {"unit": "百分点"}),
            ("different period", q, q, {"comparison_basis_text": "上周五"}),
            ("year-to-date with explicit yoy", "年初至今LME镍下跌1.13% y/y", "年初至今LME镍下跌1.13%",
             {"period_text": "年初至今", "comparison_basis_text": "年初至今", "comparison_kind": "yoy"}),
        ]:
            with self.subTest(label):
                self.assertIsNone(evaluate(source, quote, **fields))
