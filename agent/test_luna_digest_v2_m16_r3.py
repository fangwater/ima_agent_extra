"""M16 Round 3 regressions (contract-v10 + fact-norm-v6 + OCR table unit row binding).

Every positive case derives from a real failure or normalization leak in the 814-doc live
contract-v9 Hibor backfill slice; every rule includes adversarial counterexamples that
must remain rejected.
"""
from __future__ import annotations

import unittest

from agent.luna_digest_v2_contract import VERSION, project_page_extraction
from agent.luna_digest_v2_fact_norm import NORM_VERSION, enrich_fact_normalization, standard_unit
from agent.luna_digest_v2_router import bind_quote_to_page
from agent.test_luna_digest_v2_m4 import page, view
from agent.test_luna_digest_v2_m13 import _fact

SHA = "e" * 64


def proj_fact(row, p, *, report_products=None):
    return project_page_extraction({"facts": [row], "views": []}, p, SHA, report_products=report_products)["facts"][0]


def proj_view(row, p, *, report_products=None):
    return project_page_extraction({"facts": [], "views": [row]}, p, SHA, report_products=report_products)["views"][0]


class M16Round3Tests(unittest.TestCase):
    def test_versions_bumped_to_contract_v10_and_fact_norm_v6(self):
        self.assertGreaterEqual(int(VERSION.rsplit("v", 1)[1]), 10)
        self.assertGreaterEqual(int(NORM_VERSION.rsplit("v", 1)[1]), 6)

    def test_fact_norm_v6_blocks_equity_macro_and_coal_freight_leaks_and_maps_petroleum_benzene(self):
        # 1) Equity indices / macro / tech corporates / coastal coal freight must NOT inherit commodity from statement.
        for subj, met, stmt, unit in (
            ("纳指", "单日跌幅", "美股纳指单日跌幅2%，拖累沪锡夜盘下挫", "%"),
            ("标普500指数", "跌幅", "标普500指数下跌1.3%，压制黄金与铜价", "%"),
            ("费城半导体指数", "回撤幅度", "费城半导体指数回撤42%，锡算力溢价挤出", "%"),
            ("10年期美债实际利率", "下行幅度", "10年期美债实际利率回落14bp，黄金仍跌", "bp"),
            ("海运煤炭运价指数（OCFI）", "指数", "动力煤日报：海运煤炭运价指数（OCFI）报946点", "点"),
            ("英伟达数据中心业务", "营收环比增长", "英伟达数据中心业务营收环比增长21%，铜消费叙事受关注", "%"),
        ):
            with self.subTest(subj=subj):
                norm = enrich_fact_normalization(
                    {"subject": subj, "metric": met, "statement": stmt, "value": "1", "unit": unit, "measure_type": "level"},
                    report_products=["锡", "黄金", "铜", "动力煤"],
                )
                self.assertIsNone(norm["canonical_product"])
        ocfi_norm = enrich_fact_normalization(
            {"subject": "海运煤炭运价指数（OCFI）", "metric": "指数变化", "statement": "", "value": "5", "unit": "点", "measure_type": "absolute_change"},
        )
        self.assertIsNone(ocfi_norm["canonical_metric"])

        # 2) Legitimate SCFIS欧线 -> 集运指数（欧线）, 石油苯/加氢苯 -> 纯苯 (not 原油!), and 'pp' -> pct_pt.
        ec_norm = enrich_fact_normalization(
            {"subject": "SCFIS欧线", "metric": "收盘点位", "statement": "SCFIS欧线报2150点", "value": "2150", "unit": "点", "measure_type": "level"},
        )
        self.assertEqual((ec_norm["canonical_product"], ec_norm["canonical_metric"]), ("集运指数（欧线）", "futures_close"))
        for bz_subj in ("石油苯", "华东石油苯", "加氢苯"):
            bz_norm = enrich_fact_normalization(
                {"subject": bz_subj, "metric": "现货价格", "statement": f"{bz_subj}现货报价6200元/吨", "value": "6200", "unit": "元/吨", "measure_type": "level"},
            )
            self.assertEqual((bz_norm["canonical_product"], bz_norm["canonical_metric"]), ("纯苯", "spot_price"))
        self.assertEqual(standard_unit("pp"), "pct_pt")
        f_pp = proj_fact(
            _fact("纯棉纱厂负荷46.0%（-0.8pp）", subject="纯棉纱厂", metric="负荷变化",
                  measure_type="rate_change", comparison_kind="unknown",
                  raw_value_text="0.8pp", value="-0.8", unit="pp"),
            page(1, "11-13当周纯棉纱厂负荷46.0%（-0.8pp）"),
        )
        self.assertEqual(f_pp["diagnostics"], [])

    def test_ocr_inline_unit_cell_binds_table_row_while_rejecting_prose_gutter_and_side_labels(self):
        # e6d7117a58ab: [metric_label, unit_cell, numeric_cell] on same horizontal row.
        p_tbl = {
            "page_number": 1, "text": "", "blocks": [], "tables": [],
            "ocr": {"lines": [
                {"id": "p1-ocr19", "bbox": [0.019, 0.1086, 0.1724, 0.1123], "text": "伦敦现货白银价格"},
                {"id": "p1-ocr20", "bbox": [0.2069, 0.1081, 0.2874, 0.1123], "text": "美元/盘司"},
                {"id": "p1-ocr21", "bbox": [0.3736, 0.1083, 0.4195, 0.1123], "text": "45.05"},
            ]},
        }
        ev = bind_quote_to_page("伦敦现货白银价格 美元/盘司 45.05", p_tbl)
        self.assertIsNotNone(ev)
        self.assertEqual(ev["block_ids"], ["p1-ocr19", "p1-ocr20", "p1-ocr21"])

        # Counterexample: two-column prose separated by 0.05 gutter MUST NOT splice across columns!
        p_two_col = {
            "page_number": 1, "text": "", "blocks": [], "tables": [],
            "ocr": {"lines": [
                {"id": "p1-ocr1", "bbox": [0.05, 0.20, 0.46, 0.22], "text": "供应端整体维持偏紧格局"},
                {"id": "p1-ocr2", "bbox": [0.51, 0.20, 0.92, 0.22], "text": "需求端下游采购意愿偏弱"},
            ]},
        }
        self.assertIsNone(bind_quote_to_page("供应端整体维持偏紧格局 需求端下游采购意愿偏弱", p_two_col))

    def test_semicolon_clause_isolation_for_dod_and_explicit_wow_mom_phrases(self):
        # 895f010f932f: later semicolon clause with '环比持平' must not block earlier explicit night-session dod!
        m_rb = "11 月20 日夜盘，螺纹钢主力RB2701 收报2997 元/吨，下跌0.07%（-2）；注册仓单10058 吨，环比持平。"
        f_rb_pct = proj_fact(
            _fact("下跌0.07%（-2）", subject="螺纹钢主力RB2701", metric="涨跌幅",
                  measure_type="relative_change", comparison_kind="dod", comparison_basis_text="下跌",
                  period_text="11月20日夜盘", raw_value_text="0.07%", value="-0.07", unit="%"),
            page(1, m_rb),
        )
        f_rb_abs = proj_fact(
            _fact("下跌0.07%（-2）", subject="螺纹钢主力RB2701", metric="价格变化",
                  measure_type="absolute_change", comparison_kind="dod", comparison_basis_text="下跌",
                  period_text="11月20日夜盘", raw_value_text="2", value="-2", unit="元/吨"),
            page(1, m_rb),
        )
        self.assertEqual((f_rb_pct["diagnostics"], f_rb_abs["diagnostics"]), ([], []))

        # e3768723ce47: leading semicolon clause's date/close cue ('2026-11-19，尿素主力收盘...') MUST still carry to later ';' clauses!
        m_ur_semi = "2026-11-19，尿素主力收盘1712元/吨（+7）；山东地区小颗粒报价：1740元/吨（-10）。"
        f_ur_semi = proj_fact(
            _fact("山东地区小颗粒报价：1740元/吨（-10）", subject="山东小颗粒尿素", metric="报价变化",
                  measure_type="absolute_change", comparison_kind="dod", comparison_basis_text="（-10）",
                  period_text="2026-11-19", raw_value_text="10", value="-10", unit="元/吨"),
            page(1, m_ur_semi),
        )
        self.assertEqual(f_ur_semi["diagnostics"], [])

        # 6382470fee: slash/dash date + 收于 before trailing ', 周度累计下跌...' passes dod.
        m_sn = "11-20 盘中最低下探301,530元/吨，收于309,800元/吨（-2.88%），周度累计下跌约12.5%。"
        f_sn = proj_fact(
            _fact("收于309,800元/吨（-2.88%）", subject="沪锡主力合约", metric="跌幅",
                  measure_type="relative_change", comparison_kind="dod", comparison_basis_text=None,
                  period_text="11-20", raw_value_text="-2.88%", value="-2.88", unit="%"),
            page(1, m_sn),
        )
        self.assertEqual(f_sn["diagnostics"], [])

        # Explicit wow ('周线下行', '第二周去化', '连续四周下跌') and mom ('月内累计', '单月有所下降').
        for q, mt, ck, raw, val, unit in (
            ("周线下行4.02%", "relative_change", "wow", "4.02%", "-4.02", "%"),
            ("油厂豆粕库存第二周去化", "qualitative_state", "wow", None, None, None),
            ("美盘玉米结束连续四周下跌", "qualitative_state", "wow", None, None, None),
            ("月内累计 -3.87%", "relative_change", "mom", "-3.87%", "-3.87", "%"),
            ("全国工业库存单月有所下降", "qualitative_state", "mom", None, None, None),
        ):
            with self.subTest(q=q):
                f_ok = proj_fact(
                    _fact(q, subject="美棉", metric="价格或库存变化", measure_type=mt,
                          comparison_kind=ck, comparison_basis_text=None,
                          raw_value_text=raw, value=val, unit=unit),
                    page(1, q),
                )
                self.assertEqual(f_ok["diagnostics"], [])

        # Counterexamples: leading 本周 or 环比 in the same clause MUST still reject dod!
        f_bad1 = proj_fact(
            _fact("螺纹钢主力合约下跌1.5%", subject="螺纹钢主力合约", metric="涨跌幅",
                  measure_type="relative_change", comparison_kind="dod", comparison_basis_text=None,
                  raw_value_text="1.5%", value="-1.5", unit="%"),
            page(1, "截至11月23日，本周螺纹钢主力合约下跌1.5%；夜盘持仓平稳。"),
        )
        self.assertIn("comparison_frequency_not_explicit", f_bad1["diagnostics"])
        f_bad2 = proj_fact(
            _fact("上周库存下降1.5%", subject="螺纹钢", metric="库存变化",
                  measure_type="relative_change", comparison_kind="wow", comparison_basis_text="上周",
                  raw_value_text="1.5%", value="-1.5", unit="%"),
            page(1, "上周库存下降1.5%"),
        )
        self.assertIn("comparison_frequency_not_explicit", f_bad2["diagnostics"])

    def test_decimal_ratio_negative_level_steady_list_and_parenthetical_unit_repairs(self):
        # 1) Digit-bearing unit in raw_value_text ('4,110元/500kg') & <X>:1 feed ratio ('2.82:1').
        f_egg = proj_fact(
            _fact("自11/16的4,110元/500kg", subject="河北鸡蛋", metric="现货价格",
                  measure_type="level", raw_value_text="4,110元/500kg", value="4110", unit="元/500kg"),
            page(1, "河北现货自11/16的4,110元/500kg回落"),
        )
        self.assertEqual(f_egg["diagnostics"], [])
        f_ratio = proj_fact(
            _fact("蛋料比2.82:1", subject="鸡蛋", metric="蛋料比",
                  measure_type="level", raw_value_text="2.82:1", value="2.82", unit=":1"),
            page(1, "山东蛋鸡配合料约3.3元/公斤、蛋料比2.82:1"),
        )
        self.assertEqual((f_ratio["diagnostics"], f_ratio["unit"]), ([], None))
        # Counterexamples: non-1 ratio '3:2' and clock time '9:00' MUST remain rejected!
        f_ratio_bad = proj_fact(
            _fact("多空比3:2", subject="持仓", metric="多空比",
                  measure_type="level", raw_value_text="3:2", value="3", unit=None),
            page(1, "多空比3:2"),
        )
        self.assertIn("raw_value_text_ambiguous_number", f_ratio_bad["diagnostics"])
        f_clock_bad = proj_fact(
            _fact("9:00公布数据", subject="LPR", metric="公布时间",
                  measure_type="level", raw_value_text="9:00", value="9:00", unit=None),
            page(1, "9:00公布数据"),
        )
        self.assertIn("invalid_decimal_value", f_clock_bad["diagnostics"])

        # 2) Negative accounting level ('毛利-121.42元/吨' with unsigned raw='121.42' & '缺口1.27万吨').
        f_gp = proj_fact(
            _fact("毛利\n-183.69 元/吨", subject="石油焦制玻璃", metric="毛利",
                  measure_type="level", raw_value_text="183.69", value="-183.69", unit="元/吨"),
            page(1, "石油焦工艺成本1175 元/吨，毛利\n-183.69 元/吨"),
        )
        f_def = proj_fact(
            _fact("11月预测供应35.00、需求36.27、缺口1.27万吨", subject="工业硅", metric="11月供需缺口",
                  measure_type="level", raw_value_text="1.27", value="-1.27", unit="万吨"),
            page(1, "11月预测供应35.00、需求36.27、缺口1.27万吨"),
        )
        self.assertEqual((f_gp["diagnostics"], f_def["diagnostics"]), ([], []))
        # Counterexample: positive '毛利183.69元/吨' claimed as '-183.69' MUST fail!
        f_gp_bad = proj_fact(
            _fact("毛利183.69 元/吨", subject="玻璃", metric="毛利",
                  measure_type="level", raw_value_text="183.69", value="-183.69", unit="元/吨"),
            page(1, "毛利183.69 元/吨"),
        )
        self.assertIn("decimal_differs_from_raw_value_text", f_gp_bad["diagnostics"])

        # 3) Multi-item steady qualitative_state -> level ('均持平，分别为...'), and level without comparison in quote.
        q_gpu = "较11月18日数据，H100-80G和A800-80G租赁均价均持平，分别为15.29 元/卡·时和7.15 元/卡·时"
        f_gpu = proj_fact(
            _fact(q_gpu, subject="A800-80G租赁均价", metric="租赁均价",
                  measure_type="qualitative_state", comparison_kind="dod", comparison_basis_text="较11月18日数据",
                  raw_value_text="7.15", value="7.15", unit="元/卡·时"),
            page(1, q_gpu),
        )
        self.assertEqual((f_gpu["diagnostics"], f_gpu["measure_type"], f_gpu["comparison_kind"]), ([], "level", "unknown"))
        f_ship = proj_fact(
            _fact("上周全球发运3494万吨", subject="全球铁矿石发运量", metric="周发运量",
                  measure_type="level", comparison_kind="wow", comparison_basis_text="环比增加50万吨",
                  raw_value_text="3494", value="3494", unit="万吨"),
            page(1, "上周全球发运3494万吨，环比增加50万吨，同比增加216万吨。"),
        )
        f_cu_to = proj_fact(
            _fact("2026年智利铜产量预计同比-6.6%至503万吨", subject="智利铜", metric="产量",
                  measure_type="level", comparison_kind="yoy", comparison_basis_text="同比-6.6%",
                  raw_value_text="503", value="503", unit="万吨"),
            page(1, "2026年智利铜产量预计同比-6.6%至503万吨"),
        )
        self.assertEqual((f_ship["diagnostics"], f_cu_to["diagnostics"]), ([], []))

        # 4) Full-width slash '元／吨', '、' list shared trailing unit, parallel N<unit>(±d) sentence item, and 日均 万吨/天 -> 万吨.
        f_slash = proj_fact(
            _fact("01 合约基差30 元／吨（-30）", subject="硅铁", metric="基差变化",
                  measure_type="absolute_change", raw_value_text="30", value="-30", unit="元/吨"),
            page(1, "01 合约基差30 元／吨（-30）"),
        )
        f_enum_u = proj_fact(
            _fact("山东4835（-35）", subject="山东沥青现货", metric="价格变化",
                  measure_type="absolute_change", raw_value_text="35", value="-35", unit="元/吨"),
            page(1, "沥青现货价山东4835（-35）、华东5810（±0）、华南5600（-30）元/吨"),
        )
        f_par_u = proj_fact(
            _fact("230 家焦企库存748.89（-3.77)", subject="焦煤", metric="焦企库存变化",
                  measure_type="absolute_change", raw_value_text="-3.77", value="-3.77", unit="万吨"),
            page(1, "247家钢厂库存724.45 万吨（-3.22)，230 家焦企库存748.89（-3.77)。"),
        )
        f_hm = proj_fact(
            _fact("日均铁水229.57万吨（-0.75）", subject="247家钢厂铁水", metric="日均产量变化",
                  measure_type="absolute_change", raw_value_text="0.75", value="-0.75", unit="万吨/天"),
            page(1, "日均铁水229.57万吨（-0.75）连续第六周回落。"),
        )
        self.assertEqual((f_slash["diagnostics"], f_enum_u["diagnostics"], f_par_u["diagnostics"], f_hm["diagnostics"], f_hm["unit"]),
                         ([], [], [], [], "万吨"))
        # Counterexamples: non-parallel '库存100万吨，某地变动（-2.5）' and unit mismatch '元' vs '元/吨' MUST fail!
        f_par_bad = proj_fact(
            _fact("库存100万吨，某地变动（-2.5）", subject="螺纹钢", metric="库存变化",
                  measure_type="absolute_change", raw_value_text="-2.5", value="-2.5", unit="万吨"),
            page(1, "库存100万吨，某地变动（-2.5）"),
        )
        self.assertIn("parenthetical_delta_missing_explicit_unit", f_par_bad["diagnostics"])
        f_unit_bad = proj_fact(
            _fact("上海中天螺纹3120（+10）", subject="上海螺纹", metric="价格变化",
                  measure_type="absolute_change", raw_value_text="10", value="10", unit="元/吨"),
            page(1, "现货：上海中天螺纹3120（+10）元。"),
        )
        self.assertIn("parenthetical_delta_missing_explicit_unit", f_unit_bad["diagnostics"])

    def test_view_risk_watch_price_direction_shorthand_spread_legs_and_corn_starch_feedstock(self):
        # 1) Aligned risk_watch price_direction cleared; contradictory risk_watch and fundamental_driver stay rejected!
        v_rw_up = proj_view(
            view(target_product="铜", stance_type="risk_watch", topic_slot="risk",
                 price_direction="up", price_implication="bullish", quote="上行风险：海外铜矿供给再现扰动"),
            page(1, "上行风险：海外铜矿供给再现扰动"),
        )
        self.assertEqual((v_rw_up["diagnostics"], v_rw_up["price_direction"]), ([], None))
        v_rw_contra = proj_view(
            view(target_product="铜", stance_type="risk_watch", topic_slot="risk",
                 price_direction="up", price_implication="bearish", quote="上行风险：海外铜矿供给再现扰动"),
            page(1, "上行风险：海外铜矿供给再现扰动"),
        )
        self.assertIn("non_price_topic_cannot_assert_price_direction", v_rw_contra["diagnostics"])
        v_fd_bad = proj_view(
            view(target_product="铜", stance_type="fundamental_driver", topic_slot="supply",
                 price_direction="up", price_implication="bullish", quote="铜矿供给扰动加剧"),
            page(1, "铜矿供给扰动加剧"),
        )
        self.assertIn("non_price_topic_cannot_assert_price_direction", v_fd_bad["diagnostics"])

        # 2) Shorthand spread legs ('UR01-05', 'LC1-5', '铁矿1-5', bare '1-5正套' with grounded target_product, '买进抛远').
        v_ur = proj_view(
            view(target_product="尿素", stance_type="trading_strategy", strategy_action="spread",
                 topic_slot="basis_spread", price_direction=None, long_leg="UR01", short_leg="UR05",
                 quote="UR01-05逢低正套"),
            page(1, "跨期：UR01-05逢低正套"),
        )
        v_jm = proj_view(
            view(target_product="焦煤", stance_type="trading_strategy", strategy_action="spread",
                 topic_slot="basis_spread", price_direction=None, long_leg="焦煤1", short_leg="焦煤5",
                 quote="推荐的1-5 正套策略仍可持有"),
            page(1, "焦煤：推荐的1-5 正套策略仍可持有。"),
        )
        v_cu = proj_view(
            view(target_product="铜", stance_type="trading_strategy", strategy_action="spread",
                 topic_slot="basis_spread", price_direction=None, long_leg="近月铜", short_leg="远月铜",
                 quote="操作上建议以买进抛远套利操作为宜。"),
            page(1, "操作上建议以买进抛远套利操作为宜。"),
        )
        self.assertEqual((v_ur["diagnostics"], v_jm["diagnostics"], v_cu["diagnostics"]), ([], [], []))
        # Counterexamples: wrong month ('UR09' on 'UR01-05') or wrong symbol ('MA05' on 'UR01-05') MUST fail!
        v_ur_bad1 = proj_view(
            view(target_product="尿素", stance_type="trading_strategy", strategy_action="spread",
                 topic_slot="basis_spread", price_direction=None, long_leg="UR01", short_leg="UR09",
                 quote="UR01-05逢低正套"),
            page(1, "跨期：UR01-05逢低正套"),
        )
        v_ur_bad2 = proj_view(
            view(target_product="尿素", stance_type="trading_strategy", strategy_action="spread",
                 topic_slot="basis_spread", price_direction=None, long_leg="UR01", short_leg="MA05",
                 quote="UR01-05逢低正套"),
            page(1, "跨期：UR01-05逢低正套"),
        )
        self.assertIn("spread_leg_not_in_bound_evidence", v_ur_bad1["diagnostics"])
        self.assertIn("spread_leg_not_in_bound_evidence", v_ur_bad2["diagnostics"])

        # 3) Asymmetric corn -> corn-starch feedstock: 玉米淀粉 view mentioning 玉米 passes; 玉米 view on 玉米淀粉 block fails!
        v_cs_ok = proj_view(
            view(target_product="玉米淀粉", stance_type="risk_watch", topic_slot="risk", price_direction=None,
                 quote="风险提示：宏观面出现变化、玉米市场出现重大变化。"),
            page(1, "风险提示：宏观面出现变化、玉米市场出现重大变化。"),
            report_products=["玉米", "玉米淀粉"],
        )
        v_c_bad = proj_view(
            view(target_product="玉米", topic_slot="inventory", price_direction=None,
                 quote="玉米淀粉行业库存持续累积。"),
            page(1, "玉米淀粉行业库存持续累积。"),
            report_products=["玉米", "玉米淀粉"],
        )
        self.assertEqual(v_cs_ok["diagnostics"], [])
        self.assertIn("target_product_conflicts_with_bound_block", v_c_bad["diagnostics"])
        # 4) Bauxite ('铝土矿') does not pollute detect_page_products as '铝', and 氧化铝->铝 is asymmetric!
        from agent.luna_digest_v2_router import detect_page_products
        self.assertEqual(detect_page_products({"text": "风险提示：几内亚铝土矿政策超预期。"}), [])
        v_al_ok = proj_view(
            view(target_product="铝", topic_slot="cost_profit", price_direction=None,
                 quote="氧化铝负利润（-174.3元/吨）+总库存新高，成本支撑弱化"),
            page(1, "氧化铝负利润（-174.3元/吨）+总库存新高，成本支撑弱化"),
            report_products=["氧化铝", "铝"],
        )
        v_ao_bad = proj_view(
            view(target_product="氧化铝", topic_slot="inventory", price_direction=None,
                 quote="沪铝社会库存持续去化，低库存支撑较强。"),
            page(1, "沪铝社会库存持续去化，低库存支撑较强。"),
            report_products=["氧化铝", "铝"],
        )
        self.assertEqual(v_al_ok["diagnostics"], [])
        self.assertIn("target_product_conflicts_with_bound_block", v_ao_bad["diagnostics"])

    def test_rl_critic_refinements_ocr_blank_unit_fx_spot_basis_extremum_and_tech_levels(self):
        # 1) e6d7117a58ab: index base-year unit ('1973/3=100') and blank-unit FX row ('美元兑人民币' -> '6.7118').
        p_fx = {
            "page_number": 1, "text": "", "blocks": [], "tables": [],
            "ocr": {"reading_order": "xy_cut", "lines": [
                {"id": "p1-ocr34", "bbox": [0.0563, 0.1344, 0.1351, 0.1391], "text": "美元指数"},
                {"id": "p1-ocr35", "bbox": [0.2017, 0.1347, 0.2914, 0.1385], "text": "1973/3=100"},
                {"id": "p1-ocr36", "bbox": [0.3695, 0.1347, 0.4236, 0.1386], "text": "103.79"},
                {"id": "p1-ocr37", "bbox": [0.0379, 0.1397, 0.1529, 0.1439], "text": "美元兑人民币"},
                {"id": "p1-ocr38", "bbox": [0.3695, 0.1400, 0.4236, 0.1439], "text": "6.7118"},
            ]},
        }
        ev_dxy = bind_quote_to_page("美元指数 1973/3=100 103.79", p_fx)
        ev_fx = bind_quote_to_page("美元兑人民币 6.7118", p_fx)
        self.assertIsNotNone(ev_dxy)
        self.assertEqual(ev_dxy["block_ids"], ["p1-ocr34", "p1-ocr35", "p1-ocr36"])
        self.assertIsNotNone(ev_fx)
        self.assertEqual(ev_fx["block_ids"], ["p1-ocr37", "p1-ocr38"])

        # Counterexamples: ASCII watermark ('ITG' -> '1840') and cross-gutter numeric ('bx1 > 0.48') MUST NOT splice!
        p_bad_ocr = {
            "page_number": 1, "text": "", "blocks": [], "tables": [],
            "ocr": {"lines": [
                {"id": "p1-ocr1", "bbox": [0.20, 0.30, 0.24, 0.31], "text": "ITG"},
                {"id": "p1-ocr2", "bbox": [0.37, 0.30, 0.41, 0.31], "text": "1840"},
                {"id": "p1-ocr3", "bbox": [0.35, 0.40, 0.43, 0.41], "text": "左侧均价"},
                {"id": "p1-ocr4", "bbox": [0.58, 0.40, 0.64, 0.41], "text": "3120"},
            ]},
        }
        self.assertIsNone(bind_quote_to_page("ITG 1840", p_bad_ocr))
        self.assertIsNone(bind_quote_to_page("左侧均价 3120", p_bad_ocr))

        # 2) RL critic fact_norm: industrial/end-use non-catalog subjects, FX pair macro, spot close basis, iron ore futures scope.
        for subj, stmt, rprods in (
            ("无烟煤", "无烟煤价格稳中偏弱", ["尿素"]),
            ("复合肥", "复合肥企业开工率回升", ["尿素"]),
            ("三聚氰胺", "三聚氰胺周产量持稳", ["尿素"]),
            ("光伏新增装机", "9月光伏新增装机13.64GW", ["锡", "多晶硅"]),
            ("新能源汽车", "新能源汽车销量同比增长", ["铜", "碳酸锂"]),
        ):
            with self.subTest(subj=subj):
                n = enrich_fact_normalization(
                    {"subject": subj, "metric": "指标", "statement": stmt, "value": "10", "unit": "%", "measure_type": "level"},
                    report_products=rprods,
                )
                self.assertIsNone(n["canonical_product"])
        fx_n = enrich_fact_normalization(
            {"subject": "美元兑人民币", "metric": "上一日收盘价", "statement": "美元兑人民币收于6.7118", "value": "6.7118", "unit": None, "measure_type": "level"},
            report_products=["黄金", "白银"],
        )
        self.assertEqual((fx_n["entity_domain"], fx_n["canonical_product"], fx_n["canonical_metric"]), ("macro", None, None))
        spot_au = enrich_fact_normalization(
            {"subject": "伦敦现货黄金价格", "metric": "上一日收盘价", "statement": "伦敦现货黄金收于3724.98美元/盎司", "value": "3724.98", "unit": "美元/盎司", "measure_type": "level"},
            report_products=["黄金"],
        )
        self.assertEqual((spot_au["canonical_product"], spot_au["canonical_metric"], spot_au["price_basis"], spot_au["scope_kind"]),
                         ("黄金", "spot_price", "spot", "spot_market"))
        fe_fut = enrich_fact_normalization(
            {"subject": "铁矿石主力合约I2701", "metric": "收盘价", "statement": "铁矿石主力合约收于649.5元/吨", "value": "649.5", "unit": "元/吨", "measure_type": "level"},
            report_products=["铁矿石"],
        )
        self.assertEqual((fe_fut["canonical_product"], fe_fut["canonical_metric"], fe_fut["scope_kind"]),
                         ("铁矿石", "futures_close", "futures_market"))

        # 3) 6382470fee74: lookback duration extremum ('美元指数创19个月新高') rejected; genuine inventory days preserved!
        f_ext_bad = proj_fact(
            _fact("美元指数创19个月新高", subject="美元指数", metric="指数水平",
                  measure_type="level", raw_value_text="19", value="19", unit="个月"),
            page(1, "受降息预期回撤推动，美元指数创19个月新高。"),
        )
        self.assertIn("duration_extremum_not_metric_level", f_ext_bad["diagnostics"])
        f_days_ok = proj_fact(
            _fact("电厂煤炭库存可用天数达21天", subject="沿海电厂煤炭", metric="库存可用天数",
                  measure_type="level", raw_value_text="21", value="21", unit="天"),
            page(1, "电厂煤炭库存可用天数达21天，创3个月新高"),
        )
        self.assertEqual(f_days_ok["diagnostics"], [])

        # 4) 895f010f932f & 6382470fee74: number-before-cue technical level pairs rejected; multi-sentence thesis & conditional horizon repaired!
        for q_tech in (
            "上方关注695-700 附近压力，下方关注640-650 支撑。",
            "螺纹\n关注2950-2965 元/吨附近支撑，上方压力3065-3080 元/吨。",
            "热卷关注3080-3090\n元/吨附近支撑，上方关注3200-3220 元/吨附近压力",
        ):
            with self.subTest(q_tech=q_tech):
                v_tech = proj_view(
                    view(target_product="螺纹钢", stance_type="fundamental_driver", topic_slot="price",
                         price_direction="range", price_implication="range", quote=q_tech),
                    page(1, q_tech),
                )
                self.assertIn("technical_levels_only_not_view", v_tech["diagnostics"])
        # Counterexamples: economic '成本压力' + single support level, and multi-sentence fundamental thesis MUST pass!
        v_cost_ok = proj_view(
            view(target_product="豆粕", stance_type="fundamental_driver", topic_slot="cost_profit",
                 price_direction=None, price_implication="bullish",
                 quote="养殖链的成本压力在缓解，豆粕在3050元附近的支撑值得留意。"),
            page(1, "养殖链的成本压力在缓解，豆粕在3050元附近的支撑值得留意。"),
        )
        v_multi_ok = proj_view(
            view(target_product="铁矿石", stance_type="price_outlook", topic_slot="price",
                 price_direction="range", price_implication="range",
                 quote="综合来看，铁矿石供应宽松格局延续，基本面并未反转。上方关注695-700附近压力，下方关注660-670支撑。"),
            page(1, "综合来看，铁矿石供应宽松格局延续，基本面并未反转。上方关注695-700附近压力，下方关注660-670支撑。"),
        )
        v_range_ok = proj_view(
            view(target_product="不锈钢", stance_type="price_outlook", topic_slot="price",
                 price_direction="range", price_implication="range",
                 quote="跌势主要跟随镍系与宏观情绪，下方空间有限，短期宽幅震荡，关注13,700 元/吨支撑、14,100 元/吨压力。"),
            page(1, "跌势主要跟随镍系与宏观情绪，下方空间有限，短期宽幅震荡，关注13,700 元/吨支撑、14,100 元/吨压力。"),
        )
        self.assertEqual((v_cost_ok["diagnostics"], v_multi_ok["diagnostics"], v_range_ok["diagnostics"]), ([], [], []))

        v_cond_h = proj_view(
            view(target_product="锡", stance_type="fundamental_driver", topic_slot="supply",
                 price_direction=None, horizon_bucket="short_term",
                 horizon_text="若加工费继续下行", condition_text="若加工费继续下行",
                 quote="若加工费继续下行，矿端偏紧预期将进一步修正。"),
            page(1, "若加工费继续下行，矿端偏紧预期将进一步修正。"),
        )
        self.assertEqual(
            (v_cond_h["diagnostics"], v_cond_h["horizon_text"], v_cond_h["horizon_bucket"], v_cond_h["condition_text"]),
            ([], None, "unspecified", "若加工费继续下行"),
        )

    def test_verifier_catches_pvc_process_route_spread_leg_directionality_and_level_change_guard(self):
        # 1) 电石法PVC / 兰炭法 MUST map to 聚氯乙烯, while raw 电石 / 兰炭 stay non-catalog None!
        for pvc_subj in ("PVC华东电石法", "华东地区电石法PVC", "全国电石法PVC生产企业", "PVC华东地区电石法五型现汇库提现货"):
            with self.subTest(pvc_subj=pvc_subj):
                n_pvc = enrich_fact_normalization(
                    {"subject": pvc_subj, "metric": "现货价格", "statement": f"{pvc_subj}报5180元/吨", "value": "5180", "unit": "元/吨", "measure_type": "level"},
                    report_products=["聚氯乙烯"],
                )
                self.assertEqual(n_pvc["canonical_product"], "聚氯乙烯")
        for raw_subj in ("电石", "PVC成本端电石", "乌海电石", "兰炭"):
            with self.subTest(raw_subj=raw_subj):
                n_raw = enrich_fact_normalization(
                    {"subject": raw_subj, "metric": "出厂价", "statement": f"{raw_subj}出厂价持稳", "value": "2700", "unit": "元/吨", "measure_type": "level"},
                    report_products=["聚氯乙烯"],
                )
                self.assertIsNone(n_raw["canonical_product"])

        # 2) Spread leg role-awareness: 反套 / 买远抛近 valid vs inverted 买近抛远, duplicate self-spread, and inverted 反套/正套 rejected!
        v_fan_ok = proj_view(
            view(target_product="尿素", stance_type="trading_strategy", strategy_action="spread",
                 topic_slot="basis_spread", price_direction=None, long_leg="UR05", short_leg="UR01",
                 quote="UR01-05逢高反套"),
            page(1, "跨期：UR01-05逢高反套"),
        )
        v_far_ok = proj_view(
            view(target_product="铜", stance_type="trading_strategy", strategy_action="spread",
                 topic_slot="basis_spread", price_direction=None, long_leg="远月铜", short_leg="近月铜",
                 quote="操作上建议买远抛近套利。"),
            page(1, "操作上建议买远抛近套利。"),
        )
        v_bare_ok = proj_view(
            view(target_product="集运指数（欧线）", stance_type="trading_strategy", strategy_action="spread",
                 topic_slot="basis_spread", price_direction=None, long_leg="03", short_leg="09",
                 quote="中期关注03-09正套，头寸估值合适、问题在于流动性差。"),
            page(1, "中期关注03-09正套，头寸估值合适、问题在于流动性差。"),
        )
        self.assertEqual((v_fan_ok["diagnostics"], v_far_ok["diagnostics"], v_bare_ok["diagnostics"]), ([], [], []))

        for bad_case, l_leg, s_leg, q_txt, tgt in (
            ("inverted_buy_near", "远月铜", "近月铜", "操作上建议以买近抛远套利操作为宜。", "铜"),
            ("duplicate_self_spread", "UR01", "UR01", "UR01-05逢低正套", "尿素"),
            ("inverted_fantao", "UR01", "UR05", "UR01-05逢高反套", "尿素"),
            ("inverted_bare_fantao", "7", "8", "轻仓持有7-8 反套，并做好止盈设置。", "碳酸锂"),
            ("inverted_zhengtao", "UR05", "UR01", "UR01-05逢低正套", "尿素"),
        ):
            with self.subTest(bad_case=bad_case):
                v_bad = proj_view(
                    view(target_product=tgt, stance_type="trading_strategy", strategy_action="spread",
                         topic_slot="basis_spread", price_direction=None, long_leg=l_leg, short_leg=s_leg, quote=q_txt),
                    page(1, q_txt),
                )
                self.assertIn("spread_leg_not_in_bound_evidence", v_bad["diagnostics"])

        # 3) no_comp_in_quote MUST NOT strip comparison_kind when quote carries an attached change cue ('减少12.5万吨')!
        f_chg_as_lvl = proj_fact(
            _fact("港口库存减少12.5万吨", subject="甲醇", metric="港口库存",
                  measure_type="level", comparison_kind="wow", comparison_basis_text="较上周",
                  raw_value_text="12.5", value="12.5", unit="万吨"),
            page(1, "较上周，港口库存减少12.5万吨。"),
        )
        self.assertIn("level_cannot_have_comparison_kind", f_chg_as_lvl["diagnostics"])


if __name__ == "__main__":
    unittest.main()
