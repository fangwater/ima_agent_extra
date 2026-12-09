import unittest

from .bound_interval_claim import VERSION, decision
from .luna_digest_v2_contract import project_page_extraction
from .page_field_evidence import V4_VERSION, V5_VERSION
from .test_luna_digest_v2_m4 import page
from .test_luna_digest_v2_m13 import _fact


class BoundIntervalClaimTests(unittest.TestCase):
    def fact(self, quote, **fields):
        return _fact(quote, **{
            "value": None, "measure_type": "range", "comparison_kind": "unknown",
            "comparison_basis_text": None, **fields,
        })

    def prove(self, raw, text):
        data = page(1, text)
        def project(row):
            return project_page_extraction({"facts": [row]}, data, "a" * 64)["facts"][0]
        original = project(raw)
        proof = decision(original, original["evidence"], data, {1: data})
        if proof:
            new = {**raw, **proof["fields"]}
            checked = project(new)
            self.assertEqual(checked["diagnostics"], ["range_requires_bound_endpoints"])
            self.assertEqual(checked["evidence"]["bboxes"], original["evidence"]["bboxes"])
            self.assertEqual(checked["raw_value_text"], raw["raw_value_text"])
            self.assertIsNone(checked["value"])
            self.assertEqual(proof["interval"]["unit"], checked["unit"])
            self.assertEqual(proof["rule_version"], VERSION)
            for version, expected in ((V4_VERSION, ["range_requires_bound_endpoints"]), (V5_VERSION, [])):
                reviewed = {**data, "extended_claim_version": version,
                            "reviewed_interval": proof["interval"], "reviewed_interval_fields": new}
                checked, = project_page_extraction({"facts": [new]}, reviewed, "a" * 64)["facts"]
                self.assertEqual(checked["diagnostics"], expected)
            self.assertEqual(
                decision(checked, checked["evidence"], data, {1: data})["interval"], proof["interval"],
            )
        return proof

    def test_chinese_count_is_a_market_expectation(self):
        quote = "主流利率期货预计到2027年年中前累计还有两到三次加息"
        prefix = "市场对美联储12月8-9日议息会议加息25基点的定价概率已超90%，"
        raw = self.fact(quote, subject="美联储政策利率", metric="2027年年中前预计累计加息次数",
                        raw_value_text="两到三次", unit="次", kind="estimate", metric_category="policy",
                        period_text="2027年年中前", source_name="主流利率期货", source_role="data_product")
        proof = self.prove(raw, prefix + quote + "。")
        self.assertEqual(proof["interval"], {
            "lower": "2", "upper": "3", "unit": "次",
            "lower_inclusive": True, "upper_inclusive": True,
        })
        self.assertEqual(proof["raw_bounds"]["lower"], "两")
        self.assertIsNone(self.prove({**raw, "source_role": "data_producer"}, prefix + quote))
        self.assertIsNone(self.prove(raw, prefix.replace("美联储", "欧洲央行") + quote))
        self.assertIsNone(self.prove({**raw, "period_text": "2027年年底前"}, prefix + quote))
        self.assertIsNone(self.prove(raw, prefix + quote + "。" + prefix + quote))

    def test_formula_preserves_model_inputs_and_unit_conversion(self):
        prefix = (
            "推导过程：基于5000-10000头规模肥猪出栏成本12.23元/公斤（向下取整12、向上取整13），"
            "按供给过剩+生产系数平稳情景测算："
        )
        quote = "旺季区间=[成本下取整, 成本上取整+1.5]=[12.0, 14.5]元/公斤（12000~14500元/吨）"
        raw = self.fact(quote, subject="生猪", metric="供给过剩、生产系数平稳、旺季情景价格区间",
                        raw_value_text="12.0, 14.5", unit="元/公斤", kind="derived",
                        statement="供给过剩、生产系数平稳的旺季情景区间为12.0—14.5元/公斤。")
        proof = self.prove(raw, prefix + quote + "。")
        self.assertIn("（向下取整12、向上取整13）", proof["source_span"])
        self.assertEqual(proof["scope_source"], "formula")
        self.assertEqual(proof["scope_key"], "生猪|旺季|供给过剩|生产系数平稳|理论价格区间|出栏成本12.23元/公斤")
        self.assertIsNone(self.prove(raw, prefix.replace("12.23", "11.23") + quote))
        wrong_conversion = quote.replace("14500元/吨", "14000元/吨")
        self.assertIsNone(self.prove({**raw, "quote": wrong_conversion}, prefix + wrong_conversion))
        self.assertIsNone(self.prove(raw, prefix.replace("生产系数平稳", "生产系数快速下滑") + quote))

    def test_summary_keeps_its_scenario_and_is_not_observed_spot(self):
        quote = "旺季理论价格波动区间=[12.0, 14.5]元/公斤"
        prefix = "理论价格区间：当前出栏成本为12.23元/公斤，依据长周期供给过剩、中期生产系数平稳，"
        suffix = "、淡季理论价格波动区间=[10.0, 13.0]元/公斤。当前现货处旺季，对应区间[12.0, 14.5]元/公斤；主力合约LH2701处淡季，对应区间[10.0, 13.0]元/公斤。"
        raw = self.fact(quote, subject="生猪现货价格", metric="旺季理论价格区间",
                        raw_value_text="[12.0, 14.5]", unit="元/公斤",
                        statement="旺季理论价格波动区间为12.0至14.5元/公斤。")
        proof = self.prove(raw, prefix + quote + suffix)
        self.assertEqual(proof["fields"]["subject"], "生猪")
        self.assertEqual(proof["fields"]["kind"], "estimate")
        self.assertEqual(proof["scope_source"], "summary")
        self.assertEqual(proof["scope_key"], "生猪|旺季|供给过剩|生产系数平稳|理论价格区间|出栏成本12.23元/公斤")
        self.assertTrue(proof["fields"]["statement"].startswith("在长周期供给过剩、中期生产系数平稳假设下"))
        self.assertIsNone(self.prove(raw, prefix + quote + suffix.replace("LH2701", "JD2701")))

    def test_index_scope_cannot_supply_a_negated_or_unstated_condition(self):
        quote = "预计IF主力合约IF2612核心运行区间3870和4048点"
        raw = self.fact(quote, subject="沪深300股指", metric="IF主力合约核心运行区间",
                        raw_value_text="3870和4048", unit="点",
                        statement="IF主力合约IF2612预计核心运行区间为3870至4048点。")
        text = "趋势策略。区间思路。" + quote + "。"
        self.assertEqual(self.prove(raw, text)["fields"], {"kind": "estimate"})
        self.assertIsNone(self.prove({**raw, "subject": "上证50股指"}, text))
        self.assertIsNone(self.prove({**raw, "statement": raw["statement"] + "仅限上涨情景。"}, text))
        self.assertIsNone(self.prove({**raw, "statement": raw["statement"].replace("区间为", "区间并非")}, text))

    def test_explicit_inequality_keeps_the_open_boundary(self):
        quote = "处于80%≤库销比<90%区间"
        raw = self.fact(quote, subject="棉花", metric="库存消费比对应区间", metric_category="inventory",
                        period_text="2026/27年度", raw_value_text="80%≤库销比<90%", unit="%",
                        statement="库存消费比处于80%至90%区间。")
        prefix = "2026/27年度国内棉花库存消费比为82.44%（年度口径），"
        proof = self.prove(raw, prefix + quote + "。")
        self.assertTrue(proof["interval"]["lower_inclusive"])
        self.assertFalse(proof["interval"]["upper_inclusive"])
        self.assertIsNone(self.prove(raw, prefix.replace("82.44%", "90%") + quote))

    def test_discards_separate_pressure_points_and_missing_unit(self):
        quote = "上方压力关注622.9和630.5"
        raw = self.fact(quote, subject="原油", metric="上方压力位",
                        raw_value_text="622.9和630.5", unit="元/桶")
        self.assertIsNone(self.prove(raw, quote + "。"))
        quote = "盘中最低9315，最高9485"
        raw = self.fact(quote, subject="生猪主力03合约", metric="生猪主力03合约盘中价格区间",
                        raw_value_text="9315，最高9485", unit=None, period_text="12月2日")
        self.assertIsNone(self.prove(raw, "截至12月2日收盘，生猪主力03合约震荡回落；" + quote + "。"))


    def test_reported_buyback_plan_is_not_an_executed_buyback(self):
        quote = "公司拟以不低于4亿元且不超过8亿元自有或自筹资金回购A股"
        raw = self.fact(quote, subject="天齐锂业回购", metric="天齐锂业回购资金规模",
                        raw_value_text="4亿元且不超过8亿元", unit="亿元", metric_category="other",
                        source_name="天齐锂业", source_role="cited_source",
                        statement="天齐锂业拟以4亿至8亿元资金回购A股。")
        proof = self.prove(raw, "天齐锂业：" + quote + "。")
        self.assertEqual(proof["fields"], {"kind": "estimate"})
        self.assertTrue(proof["interval"]["lower_inclusive"])
        self.assertTrue(proof["interval"]["upper_inclusive"])
        self.assertIsNone(self.prove(raw, "柳钢股份：" + quote + "。"))

    def test_climate_forecast_is_attributed_to_the_agency_and_period(self):
        quote = "海温指数将达到3.2℃—3.5℃"
        prefix = "国家气候中心宣布：赤道中东太平洋已形成一次有监测记录以来最强的超强厄尔尼诺事件，预计峰值出现在11月前后，"
        raw = self.fact(quote, kind="estimate", subject="厄尔尼诺", metric="海温指数峰值",
                        metric_category="other", raw_value_text="3.2℃—3.5℃", unit="℃",
                        period_text="11月前后", statement="预计" + quote + "。")
        proof = self.prove(raw, prefix + quote + "。")
        self.assertEqual(proof["fields"], {"source_name": "国家气候中心", "source_role": "cited_source"})
        self.assertIsNone(self.prove({**raw, "period_text": "12月前后"}, prefix + quote))
        self.assertIsNone(self.prove({**raw, "source_name": "世界气象组织"}, prefix + quote))
