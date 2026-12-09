import unittest

from .fact_claim_recovery import recover, supported_metadata
from .luna_digest_v2_contract import project_page_extraction
from .test_luna_digest_v2_m4 import page
from .test_luna_digest_v2_m13 import _fact


class FactClaimRecoveryTests(unittest.TestCase):
    def check(self, row, text=None):
        source = page(1, text or row["quote"])
        before, = project_page_extraction({"facts": [row]}, source, "b" * 64)["facts"]
        patch = recover(before, before["evidence"], source, before["diagnostics"])
        if patch:
            checked, = project_page_extraction({"facts": [{**row, **patch}]}, source, "b" * 64)["facts"]
            self.assertEqual(checked["diagnostics"], [])
            self.assertEqual(checked["evidence"]["bboxes"], before["evidence"]["bboxes"])
        return patch

    def test_percentage_return_and_rate_ambiguity(self):
        raw = _fact("玻璃主力2705 合约下跌1.29%", subject="玻璃", metric="玻璃主力2705合约涨跌幅",
                    raw_value_text="1.29%", value="-1.29", measure_type="rate_change")
        self.assertEqual(self.check(raw), {"measure_type": "relative_change"})

        repeated = raw["quote"] + "。" + raw["quote"] + "。"
        self.assertEqual(self.check(raw, repeated), {})
        self.assertEqual(self.check({**raw, "statement": "玻璃主力2705合约下跌2.29%"}), {})
        report = "马来西亚棕榈油出油率上升0.04%"
        self.assertEqual(self.check(_fact(
            report, subject="马来西亚棕榈油", metric="马来西亚棕榈油出油率",
            raw_value_text="0.04%", value="0.04", measure_type="rate_change",
        )), {})

    def test_physical_delta_preserves_verbatim_benchmark(self):
        raw = _fact("较周四下跌4,400元/吨", subject="1号锡", metric="1号锡均价变化",
                    statement="1号锡均价较周四下跌4,400元/吨。", raw_value_text="4,400",
                    value="-4400", unit="元/吨", measure_type="absolute_change",
                    comparison_kind="dod", comparison_basis_text="较周四")
        self.assertEqual(self.check(raw, "1号锡均价300000元/吨，较周四下跌4,400元/吨。"),
                         {"comparison_kind": "explicit_reference"})

    def test_point_delta_with_incorrectly_copied_level(self):
        raw = _fact("上周屠宰企业开工率32.89%，较前周下降0.09 个百分点",
                    subject="生猪屠宰企业", metric="屠宰企业开工率", metric_category="operating_rate",
                    statement="上周屠宰企业开工率为32.89%，较前周下降0.09个百分点。",
                    raw_value_text="0.09 个百分点", value="32.89", measure_type="rate_change",
                    comparison_kind="wow", comparison_basis_text="较前周", period_text="上周")
        self.assertEqual(self.check(raw), {
            "raw_value_text": "0.09个百分点", "unit": "个百分点", "value": "-0.09",
        })
        self.assertEqual(self.check({**raw, "value": "99.99"}), {})
        self.assertEqual(self.check({**raw, "statement": raw["statement"].replace("下降", "上升")}), {})

    def test_technical_level_with_other_role_and_explicit_contract(self):
        raw = _fact("压力位10500 元/吨", subject="生猪", metric="LH2701合约压力位",
                    statement="短期LH2701合约压力位为10500元/吨。",
                    raw_value_text="10500", value="10500", unit="元/吨", measure_type="range")
        self.assertEqual(self.check(raw, "LH2701 合约支撑位9000 元/吨，压力位10500 元/吨。"),
                         {"measure_type": "level", "kind": "estimate"})
        self.assertEqual(self.check(raw, "PP2701 合约支撑位9000 元/吨，压力位10500 元/吨。"), {})

    def test_qualitative_spread_keeps_both_delivery_months(self):
        raw = _fact("1-5 价差有所收缩", subject="棉花", metric="郑棉1-5价差走势",
                    statement="郑棉1-5价差有所收缩。",
                    measure_type="range", raw_value_text=None, value=None, unit=None)
        self.assertEqual(self.check(raw, "加速向CF705 移仓。1-5 价差有所收缩。郑棉核心压制来自商业库存"),
                         {"measure_type": "qualitative_state", "raw_value_text": "1-5价差有所收缩"})
        self.assertEqual(self.check(raw, "预计郑棉1-5价差有所收缩。"), {})
        self.assertEqual(self.check(raw, "白糖1-5价差有所收缩。"), {})

    def test_date_requires_a_full_unambiguous_literal(self):
        quote = "2026年12月4日玻璃主力2705合约下跌1.29%"
        raw = _fact(quote, subject="玻璃", metric="玻璃主力2705合约涨跌幅",
                    raw_value_text="1.29%", value="-1.29", asof="20261204")
        self.assertEqual(self.check(raw), {"asof": "2026-12-04"})
        self.assertEqual(self.check({**raw, "asof": "2026年12月"}), {})


    def metadata(self, raw, body, cover):
        first = page(1, cover)
        first["blocks"][0]["bbox"] = [0.08, 0.08, 0.8, 0.15]
        source = page(2, body)
        row, = project_page_extraction({"facts": [raw]}, source, "b" * 64)["facts"]
        return supported_metadata(row, source, {1: first, 2: source})

    def test_metadata_ties_partial_observation_date_to_edition_year(self):
        body = "截至12月3日，浮法玻璃库存总量5991万重量箱，较上周四库存减少54万重量箱。"
        raw = _fact(
            "较上周四库存减少54万重量箱", subject="浮法玻璃", metric="浮法玻璃库存变化",
            statement="浮法玻璃库存较上周四减少54万重量箱。", unit="万重量箱", value="-54",
            raw_value_text="54", measure_type="absolute_change", comparison_kind="explicit_reference",
            comparison_basis_text="较上周四", period_text="截至12月3日", asof="2026-12-03",
        )
        cover = "玻璃周报\n2026年12月7日"
        self.assertTrue(self.metadata(raw, body, cover))
        self.assertFalse(self.metadata({**raw, "asof": "2024-12-03"}, body, cover))
        self.assertFalse(self.metadata(raw, body, "玻璃库存走势\n2026年12月7日"))
        self.assertFalse(self.metadata(raw, body.replace("12月3日", "12月"), cover))
        self.assertFalse(self.metadata(raw, body.replace("截至12月3日", "2024年截至12月3日"), cover))

    def test_metadata_requires_owner_and_attribution_for_selected_value(self):
        raw = _fact(
            "库存减少54万吨", subject="甲公司", metric="甲公司库存变化",
            statement="甲公司库存减少54万吨。", value="-54", raw_value_text="54",
            unit="万吨", measure_type="absolute_change",
        )
        cover = "铁矿石周报\n2026年12月7日"
        self.assertTrue(self.metadata(raw, "甲公司库存减少54万吨。", cover))
        self.assertFalse(self.metadata(raw, "乙公司库存减少54万吨。", cover))
        self.assertFalse(self.metadata(raw, "甲公司库存增加2万吨，乙公司库存减少54万吨。", cover))
        attributed = {**raw, "source_name": "甲协会", "source_role": "data_producer"}
        self.assertTrue(self.metadata(attributed, "甲协会数据显示，甲公司库存减少54万吨。", cover))
        self.assertFalse(self.metadata(attributed, "甲协会召开会议。乙协会数据显示，甲公司库存减少54万吨。", cover))
        self.assertFalse(self.metadata(attributed, "甲协会召开会议，乙协会数据显示，甲公司库存减少54万吨。", cover))
        self.assertFalse(self.metadata(attributed, "甲协会数据显示，乙协会数据显示，甲公司库存减少54万吨。", cover))
        self.assertFalse(self.metadata(attributed, "甲协会认为甲公司库存减少54万吨。", cover))
        self.assertFalse(self.metadata(raw, "如果需求回升，甲公司库存减少54万吨。", cover))

    def test_metadata_never_uses_a_comparison_date_as_observation_date(self):
        raw = _fact(
            "玻璃库存减少54万吨", subject="玻璃", metric="玻璃库存变化",
            statement="玻璃库存减少54万吨。", value="-54", raw_value_text="54", unit="万吨",
            measure_type="absolute_change", asof="2026-12-03",
        )
        cover = "玻璃周报\n2026年12月7日"
        self.assertFalse(self.metadata(raw, "较2026年12月3日玻璃库存减少54万吨。", cover))
        self.assertTrue(self.metadata(raw, "截至2026年12月3日，玻璃库存减少54万吨。", cover))
