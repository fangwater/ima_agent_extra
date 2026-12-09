import unittest

from .luna_digest_v2_contract import project_page_extraction
from .page_field_evidence import V4_VERSION
from .test_luna_digest_v2_m4 import page
from .test_luna_digest_v2_m13 import _fact
from .verbatim_fact_fields import decision, recover


class VerbatimFactFieldsTests(unittest.TestCase):
    def check(self, raw, text, cover=None):
        source = page(2, text)
        pages = {1: page(1, cover or "周报"), 2: source}
        source_row, = project_page_extraction({"facts": [raw]}, source, "a" * 64)["facts"]
        proof = decision(source_row, source_row.get("evidence"), source, pages)
        if proof:
            self.assertEqual(recover(source_row, source_row["evidence"], source, pages), proof["fields"])
            self.assertTrue(proof["evidence"]["bboxes"])
            projection, = project_page_extraction(
                {"facts": [{**raw, **proof["fields"]}]}, {**source, "extended_claim_version": V4_VERSION}, "a" * 64,
            )["facts"]
            self.assertEqual(projection["diagnostics"], [])
            self.assertEqual(projection["evidence"]["bboxes"], source_row["evidence"]["bboxes"])
        return proof

    def test_dated_futures_percentage_and_wrong_year(self):
        quote = "截至12月4日，玻璃主力2705合约下跌1.29%"
        raw = _fact(quote, subject="玻璃2705合约", metric="玻璃2705合约价格变化",
                    raw_value_text="1.29%", value="-1.29", measure_type="qualitative_state",
                    period_text="截至12月4日", asof="2026-12-04")
        cover = "玻璃周报\n发布日期：2026年12月4日"
        proof = self.check(raw, "玻璃：" + quote + "。", cover)
        self.assertEqual(proof["fields"], {"measure_type": "relative_change"})
        anchor, = proof["metadata_anchors"]
        self.assertEqual((anchor["kind"], anchor["value"], anchor["evidence"]["page_number"]),
                         ("edition_date", "2026-12-04", 1))
        self.assertIsNone(self.check({**raw, "asof": "2024-12-04"}, quote, cover))
        self.assertIsNone(self.check({**raw, "subject": "焦炭2705合约"}, quote, cover))
        self.assertIsNone(self.check({**raw, "statement": quote.replace("下跌", "上涨")}, quote, cover))
        self.assertIsNone(self.check(raw, quote + "。" + quote + "。", cover))

    def test_duration_requires_an_explicit_actor_and_continuous_quantity(self):
        quote = "我国央行连续25个月购金"
        raw = _fact(quote, subject="我国央行购金", metric="我国央行连续购金时长",
                    raw_value_text="25", value="25", unit="个月", measure_type="qualitative_state")
        self.assertEqual(self.check(raw, "央行购金形成支撑，" + quote + "。")["fields"],
                         {"measure_type": "level"})
        self.assertIsNone(self.check(raw, "如果金价继续走高，" + quote + "。"))
        expired = quote.replace("连续25个月购金", "25个月前购金")
        self.assertIsNone(self.check({**raw, "quote": expired, "statement": expired}, expired))

    def test_named_survey_retains_the_previous_month_and_forecast(self):
        quote = "马来西亚11月毛棕榈油产量预计较前月下降12%"
        source = (
            "据路透对九位交易商、种植园主和分析师的调查预估中值显示，"
            "马来西亚11月棕榈油库存预计较10月增长1.35%至367万吨。调查中值显示，" + quote + "至190万吨。"
        )
        raw = _fact(quote, subject="棕榈油", metric="马来西亚毛棕榈油产量", kind="estimate",
                    raw_value_text="12%", value="-12", measure_type="relative_change",
                    comparison_kind="mom", comparison_basis_text="较前月", period_text="11月",
                    source_name="路透", source_role="cited_source")
        proof = self.check(raw, source)
        self.assertEqual(proof["fields"], {})
        self.assertIn("据路透对九位交易商", proof["source_span"])
        self.assertIsNone(self.check(raw, source.replace("调查中值显示，" + quote, "另据钢联，" + quote)))
        self.assertIsNone(self.check(raw, source.replace("马来西亚11月棕榈油库存", "印度11月棕榈油库存")))

    def test_endpoint_rate_is_a_level_and_retains_type_of_rate(self):
        quote = "平均时薪同比增速放缓至3%"
        source = "美国11月非农就业人数减少6000人；失业率降至4%；" + quote + "。"
        raw = _fact(quote, subject="美国平均时薪", metric="平均时薪增速", metric_category="other",
                    raw_value_text="3%", value="3", measure_type="level", comparison_kind="yoy",
                    comparison_basis_text="同比", period_text="11月")
        self.assertEqual(self.check(raw, source)["fields"], {
            "metric": "美国平均时薪同比增速", "comparison_kind": "unknown", "comparison_basis_text": None,
        })
        self.assertIsNone(self.check(raw, source.replace("美国", "加拿大")))
        self.assertIsNone(self.check({**raw, "asof": "2026-12-07"}, source))

    def test_explicit_factory_rate_scope_is_required(self):
        quote = "C3 PDH装置开工率降至59.98%"
        source = "需求端：根据钢联数据，截至12月3日，需求端有所分化，" + quote + "，环比上周-3.20pct。"
        raw = _fact(quote, subject="液化气", metric="C3 PDH装置开工率", metric_category="operating_rate",
                    raw_value_text="59.98%", value="59.98", measure_type="level", comparison_kind="wow",
                    comparison_basis_text="环比上周", period_text="截至12月3日",
                    source_name="钢联", source_role="data_producer")
        self.assertEqual(self.check(raw, source)["fields"], {
            "subject": "C3 PDH装置", "comparison_kind": "unknown", "comparison_basis_text": None,
        })
        self.assertIsNone(self.check(raw, source.replace("钢联数据", "隆众资讯数据")))
        self.assertIsNone(self.check(raw, source.replace("，环比上周-3.20pct", "，同比-3.20pct")))

    def test_warrants_zero_does_not_encode_an_approximation(self):
        quote = "截至上周末，郑州白砂糖仓单为0张"
        raw = _fact(quote, subject="白糖仓单", metric="郑州白砂糖仓单", metric_category="inventory",
                    raw_value_text="0", value="0", unit="张", measure_type="qualitative_state",
                    period_text="截至上周末")
        self.assertEqual(self.check(raw, "仓单：" + quote + "。")["fields"], {"measure_type": "level"})
        self.assertIsNone(self.check({**raw, "asof": "2026-12-06"}, quote))
        qualifier = quote.replace("为0", "接近0")
        self.assertIsNone(self.check({**raw, "quote": qualifier, "statement": qualifier}, qualifier))

    def test_endpoint_difference_is_not_a_literal_scalar(self):
        quote = "伦敦10月黄金库存从9820吨增至9849吨"
        raw = _fact(quote, subject="黄金", metric="伦敦黄金库存变化", metric_category="inventory",
                    raw_value_text="从9820吨增至9849吨", value="29", unit="吨",
                    measure_type="absolute_change", comparison_kind="explicit_reference",
                    comparison_basis_text="从9820吨增至9849吨", asof="2026-12-07",
                    period_text="10月", source_name="伦敦")
        self.assertIsNone(self.check(raw, quote, "商品期货早班车\n发布日期：2026年12月7日"))
