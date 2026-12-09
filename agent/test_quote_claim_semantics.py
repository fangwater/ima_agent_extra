import unittest

from .quote_claim_semantics import supported


def page(text):
    return {"page_number": 8, "blocks": [{"id": "p8-b1", "bbox": (.1, .2, .8, .4), "text": text}]}


class QuoteClaimSemanticsTests(unittest.TestCase):
    def test_bidding_value_must_match_month_year_and_instrument(self):
        quote = "1、2 月招标规模分别为4.69GW、2.38GW"
        source = page("截至2026 年11 月29 日，2026 年国内风电累计招标量约110.61GW。其中，" + quote + "。")
        row = {
            "quote": quote, "subject": "国内风电", "metric": "2026年2月风电招标规模",
            "statement": "2026年2月风电招标规模为2.38GW。", "period_text": "2026年2月",
            "value": "2.38", "raw_value_text": "2.38", "unit": "GW", "metric_category": "demand",
            "kind": "observed", "measure_type": "level", "comparison_kind": "unknown", "source_role": "unknown",
        }
        self.assertTrue(supported(row, source, "facts"))
        self.assertFalse(supported({**row, "value": "4.69", "raw_value_text": "4.69",
                                    "statement": "2026年2月风电招标规模为4.69GW。"}, source, "facts"))
        for changes in (
            {"subject": "海外风电"}, {"period_text": "2027年2月"}, {"unit": "MW"}, {"source_name": "某机构"},
            {"kind": "forecast"}, {"comparison_kind": "yoy"}, {"asof": "2026-12-08"},
            {"statement": "2026年2月风电招标规模为2.38GW，同比增长40%。"},
        ):
            with self.subTest(changes=changes):
                self.assertFalse(supported({**row, **changes}, source, "facts"))

    def test_project_name_power_and_energy_have_distinct_proofs(self):
        quote = "配置100MW 光伏和\n100MW/500MWh 构网型储能"
        source = page("11 月30 日，西藏日喀则朱诺铜矿配套光储项目并网发电，" + quote + "。")
        row = {
            "quote": quote, "subject": "朱诺铜矿配套光储项目", "metric": "朱诺铜矿配套储能容量",
            "statement": "项目配置500MWh构网型储能容量。", "period_text": "11月30日",
            "value": "500", "raw_value_text": "500", "unit": "MWh", "metric_category": "production",
            "kind": "observed", "measure_type": "level", "comparison_kind": "unknown", "source_role": "unknown",
        }
        self.assertTrue(supported(row, source, "facts"))
        for changes in (
            {"metric": "朱诺铜矿配套储能功率"}, {"unit": "MW"}, {"period_text": "12月1日"},
            {"subject": "其他铜矿配套光储项目"}, {"statement": "项目预计配置500MWh构网型储能容量。"},
        ):
            with self.subTest(changes=changes):
                self.assertFalse(supported({**row, **changes}, source, "facts"))
        conditional = page("11月30日，若朱诺铜矿配套光储项目并网发电，" + quote + "。")
        self.assertFalse(supported(row, conditional, "facts"))

    def test_demand_quote_cannot_assert_coal_price_recovery(self):
        quote = "需求沿海与内陆分化，后续连续降温将推动电煤消耗回升；"
        row = {
            "quote": quote, "statement": "后续连续降温将推动电煤消耗回升，支撑煤价修复。",
            "price_implication": "bullish", "target_product": "动力煤", "assertion_role": "forecast_or_view",
        }
        self.assertFalse(supported(row, page(quote), "views"))

    def test_observed_installation_keeps_original_source_and_month(self):
        quote = "9 月新增\n装机7.40GW"
        context = (
            "2026 年以来国内风电新增装机节奏阶段性承压。根据国家能源局统计，"
            "2026 年1-5 月累计装机25.05GW，yoy-46%；" + quote + "，1-9 月累计装机达到60.66GW。"
        )
        row = {
            "quote": quote, "subject": "国内风电", "metric": "2026年9月国内风电新增装机量",
            "statement": "2026年9月国内风电新增装机7.40GW。", "period_text": "2026年9月",
            "value": "7.40", "raw_value_text": "7.40", "unit": "GW", "metric_category": "demand",
            "kind": "observed", "measure_type": "level", "comparison_kind": "unknown",
            "source_name": "国家能源局", "source_role": "data_producer",
        }
        self.assertTrue(supported(row, page(context), "facts"))
        for changes in (
            {"source_role": "cited_source"}, {"source_name": "国家统计局"},
            {"period_text": "2025年9月"}, {"statement": "2026年9月国内光伏新增装机7.40GW。"},
        ):
            with self.subTest(changes=changes):
                self.assertFalse(supported({**row, **changes}, page(context), "facts"))
        self.assertFalse(supported(row, page(context.replace("统计", "预测")), "facts"))

    def test_bidding_continuation_keeps_named_scope(self):
        quote = "8月进一步回升至18.09GW"
        context = (
            "2026年国内风电累计招标量约110.61GW。其中，1、2月招标规模分别为4.69GW、2.38GW。"
            "随后5-6月招标规模分别回落至7.46GW、4.77GW，7月重新升至9.72GW，" + quote + "。"
        )
        row = {
            "quote": quote, "subject": "国内风电", "metric": "2026年8月风电招标规模",
            "statement": "2026年8月风电招标规模为18.09GW。", "period_text": "2026年8月",
            "value": "18.09", "raw_value_text": "18.09", "unit": "GW", "metric_category": "demand",
            "kind": "observed", "measure_type": "level", "comparison_kind": "unknown", "source_role": "unknown",
        }
        self.assertTrue(supported(row, page(context), "facts"))
        for replacement in ("随后海上风电5-6月", "随后5-6月装机规模", "随后5-6月可能"):
            with self.subTest(replacement=replacement):
                updated = context.replace("随后5-6月招标规模", replacement)
                self.assertFalse(supported(row, page(updated), "facts"))
