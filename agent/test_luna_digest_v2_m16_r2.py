"""M16 Round 2 regressions (contract-v9 + fact-norm-v5 + bounded ultra-tall PDF & runner fixes).

Every positive case derives from a real Hibor live-v8 failure or Carbon High RL critic finding;
every rule includes adversarial counterexamples that must remain rejected.
"""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import subprocess

from PIL import Image
import pymupdf

from agent.luna_digest_v2_contract import (
    NON_PRICE_DIRECTION_REPAIR_VERSION, NON_PRICE_DIRECTION_REPAIR_V2,
    VERSION, project_page_extraction, repair_view_item,
)
from agent.luna_digest_v2_fact_norm import NORM_VERSION, enrich_fact_normalization
from agent.luna_digest_v2_reproject import reproject_bundle_dir
from agent.luna_digest_v2_router import bind_quote_to_page
from agent.luna_digest_v2_runner import run_document_v2
from agent.ocr import OCR
from agent.paths import ROOT
from agent.prepare import MAX_RENDER_PIXELS, _bounded_dpi
from agent.test_luna_digest_v2_m4 import page, view
from agent.test_luna_digest_v2_m13 import _fact

SHA = "d" * 64


def proj_fact(row, p, *, report_products=None):
    return project_page_extraction({"facts": [row], "views": []}, p, SHA, report_products=report_products)["facts"][0]


def proj_view(row, p, *, report_products=None):
    return project_page_extraction({"facts": [], "views": [row]}, p, SHA, report_products=report_products)["views"][0]


class M16Round2ImageAndBindingTests(unittest.TestCase):
    def test_versions_bumped_to_v9_and_fact_norm_v5(self):
        self.assertGreaterEqual(int(VERSION.rsplit("v", 1)[1]), 9)
        self.assertGreaterEqual(int(NORM_VERSION.rsplit("v", 1)[1]), 5)

    def test_ultra_tall_pdf_bounded_dpi_prevents_decompression_bomb_without_changing_normal_a4(self):
        with pymupdf.open() as doc:
            a4 = doc.new_page(width=595, height=842)
            self.assertEqual(_bounded_dpi(a4, 200), 200)
            self.assertEqual(_bounded_dpi(a4, 240), 240)
            # Real Hibor ultra-tall 1-page image PDF shape: 2936.88 x 8183.52 pt (185.4M px at 200 DPI).
            tall = doc.new_page(width=2936.88, height=8183.52)
            eff = _bounded_dpi(tall, 200)
            self.assertLess(eff, 200)
            self.assertGreaterEqual(eff, 100)
            w_px = int(tall.rect.width * eff / 72.0)
            h_px = int(tall.rect.height * eff / 72.0)
            self.assertLessEqual(w_px * h_px, MAX_RENDER_PIXELS)
            self.assertLess(w_px * h_px, Image.MAX_IMAGE_PIXELS)

    def test_seam_line_dedup_and_ocr_decompression_bomb_caught_cleanly(self):
        worker_dir = str(Path(__file__).resolve().parent)
        out = subprocess.check_output(
            [
                str(ROOT / ".venv-ocr/bin/python"),
                "-c",
                f"import json, sys; sys.path.insert(0, {worker_dir!r}); from ocr_worker import _dedup_seam_lines; "
                "a=[[[100,3980],[500,3980],[500,4010],[100,4010]],'铁矿石发运环比回升',0.91]; "
                "b=[[[102,3982],[502,3982],[502,4011],[102,4011]],'铁矿石发运环比回升。',0.96]; "
                "c=[[[100,4050],[500,4050],[500,4080],[100,4080]],'港口库存小幅去化',0.95]; "
                "print(json.dumps([x[1] for x in _dedup_seam_lines([a,b,c])], ensure_ascii=False))",
            ],
            text=True,
        )
        self.assertEqual(json.loads(out.strip()), ["铁矿石发运环比回升。", "港口库存小幅去化"])

        ocr = OCR(ROOT)
        with patch.object(ocr, "_start", return_value=True), patch(
            "PIL.Image.open", side_effect=Image.DecompressionBombError("too large"),
        ):
            res = ocr.recognize("fake.png", "0" * 64, 1)
        self.assertEqual(res["status"], "failed")
        self.assertIn("too large", res["error"])

    def test_native_column_flow_skips_tiled_watermarks_and_chart_ticks_but_rejects_two_col_splice(self):
        # Tiled broker watermark ('南华期货' x3, h=0.138) interleaved into wrapped paragraph blocks.
        blocks = [
            {"id": "p5-b5", "bbox": [0.0647, 0.0601, 0.2601, 0.1982], "text": "南华期货"},
            {"id": "p5-b3", "bbox": [0.1210, 0.1513, 0.8447, 0.1638], "text": "【南华观点】欧线短期呈现期货走强与现货承接偏弱的背离，反弹持续性仍需实际成交改善支"},
            {"id": "p5-b4", "bbox": [0.1210, 0.1755, 0.8625, 0.1881], "text": "撑。船公司报价分化，部分航次提价尚不能代表全市场转强；欧洲即期运价回落与此前欧线结算"},
            {"id": "p5-b6", "bbox": [0.4007, 0.0601, 0.5961, 0.1982], "text": "南华期货"},
            {"id": "p5-b7", "bbox": [0.7366, 0.0601, 0.9320, 0.1982], "text": "南华期货"},
            {"id": "p5-b8", "bbox": [0.1210, 0.1998, 0.8625, 0.2123], "text": "运价指数回升也存在统计时点差异，不宜混同。"},
        ]
        pg = {"page_number": 5, "blocks": blocks, "tables": [], "ocr": {"lines": []}, "text": ""}
        q = ("【南华观点】欧线短期呈现期货走强与现货承接偏弱的背离，反弹持续性仍需实际成交改善支撑。"
             "船公司报价分化，部分航次提价尚不能代表全市场转强；欧洲即期运价回落与此前欧线结算运价指数回升也存在统计时点差异，不宜混同。")
        ev = bind_quote_to_page(q, pg)
        self.assertIsNotNone(ev)
        self.assertEqual(ev["block_ids"], ["p5-b3", "p5-b4", "p5-b8"])

        # Right-hand commentary bullet interrupted in global y-sort by left-hand chart x-axis date ticks.
        slide_blocks = [
            {"id": "p27-b84", "bbox": [0.6705, 0.7602, 0.9970, 0.7905], "text": "• 国内四大植物油合计库存仍在历史高位，现实供需压力很"},
            {"id": "p27-b86", "bbox": [0.0079, 0.7580, 0.0291, 0.7958], "text": "2023-01-06"},
            {"id": "p27-b87", "bbox": [0.0476, 0.7580, 0.0689, 0.7958], "text": "2023-07-06"},
            {"id": "p27-b85", "bbox": [0.6850, 0.7915, 0.7400, 0.8180], "text": "大。"},
        ]
        pg_slide = {"page_number": 27, "blocks": slide_blocks, "tables": [], "ocr": {"lines": []}, "text": ""}
        ev_slide = bind_quote_to_page("国内四大植物油合计库存仍在历史高位，现实供需压力很大。", pg_slide)
        self.assertIsNotNone(ev_slide)
        self.assertEqual(ev_slide["block_ids"], ["p27-b84", "p27-b85"])
        # Counterexample: splicing left chart tick into right commentary or 2-column prose stays rejected.
        self.assertIsNone(bind_quote_to_page("2023-07-06大。", pg_slide))
        pg_2col = {
            "page_number": 1, "tables": [], "ocr": {"lines": []},
            "text": "左栏铁矿发运回升\n右栏纯碱高库存压制",
            "blocks": [
                {"id": "p1-b0", "bbox": [0.06, 0.20, 0.45, 0.24], "text": "左栏铁矿发运回升"},
                {"id": "p1-b1", "bbox": [0.55, 0.25, 0.94, 0.29], "text": "右栏纯碱高库存压制"},
            ],
        }
        self.assertIsNone(bind_quote_to_page("发运回升右栏纯碱", pg_2col))
        # Chinese 2-em first-line indent wrapping onto a 2-char unindented tail ('手。', bx1 == ax0) binds cleanly.
        pg_indent_tail = {
            "page_number": 3, "tables": [], "ocr": {"lines": []}, "text": "",
            "blocks": [
                {"id": "p3-b5", "bbox": [0.111867, 0.239173, 0.928597, 0.254024],
                 "text": "【原木】原木2701 主力合约，周五开盘8015、最低796、最高809.5、收盘805，日减仓571"},
                {"id": "p3-b6", "bbox": [0.071555, 0.268133, 0.111867, 0.282985], "text": "手。"},
            ],
        }
        self.assertIsNotNone(bind_quote_to_page("日减仓571\n手。", pg_indent_tail))


class M16Round2FactNormAndContractTests(unittest.TestCase):
    def test_gpu_model_freight_index_and_futures_close_quote_normalization(self):
        # 1) GPU model A800-80G / H100 must NOT match DCE symbol 'A' (豆一) or fallback to report_products.
        for gpu in ("A800-80G", "NVIDIA A100", "V100-32G", "RTX 4090-24G"):
            with self.subTest(gpu=gpu):
                n = enrich_fact_normalization(
                    {"subject": gpu, "metric": "租赁价格", "statement": f"{gpu}租赁价格上涨", "value": "1.93", "unit": "元/时", "measure_type": "level"},
                    report_products=["豆一"],
                )
                self.assertIsNone(n["canonical_product"])
        # Real futures contracts with valid months 01..12 still resolve.
        self.assertEqual(
            enrich_fact_normalization({"subject": "A2701", "metric": "收盘价", "statement": "", "value": "4000", "unit": "元/吨", "measure_type": "level"})["canonical_product"],
            "豆一",
        )
        self.assertEqual(
            enrich_fact_normalization({"subject": "TA701", "metric": "收盘价", "statement": "", "value": "4800", "unit": "元/吨", "measure_type": "level"})["canonical_product"],
            "PTA",
        )
        self.assertEqual(
            enrich_fact_normalization(
                {"subject": "齐鲁石化BR9000", "metric": "出厂价", "statement": "", "value": "16100", "unit": "元/吨", "measure_type": "level"},
                report_products=["天然橡胶"],
            )["canonical_product"],
            "合成橡胶",
        )
        # 2) Tanker/bulk freight index (波罗的海原油运价指数) must NOT become 原油 price_change.
        n_bdt = enrich_fact_normalization(
            {"subject": "波罗的海原油运价指数", "metric": "指数涨幅", "statement": "上周波罗的海原油运价指数涨幅14.32%", "value": "14.32", "unit": "%", "measure_type": "relative_change"},
            report_products=["原油"],
        )
        self.assertIsNone(n_bdt["canonical_product"])
        self.assertIsNone(n_bdt["canonical_metric"])
        # 3) Futures contract 收报价 maps to futures_close (while 现货报价 stays spot_price).
        n_rb = enrich_fact_normalization(
            {"subject": "rb2701", "metric": "收报价", "statement": "rb2701收报价3310元/吨", "value": "3310", "unit": "元/吨", "measure_type": "level"},
        )
        self.assertEqual((n_rb["canonical_product"], n_rb["canonical_metric"], n_rb["price_basis"], n_rb["scope_kind"]),
                         ("螺纹钢", "futures_close", "futures_close", "futures_market"))
        n_spot = enrich_fact_normalization(
            {"subject": "螺纹钢", "metric": "现货报价", "statement": "", "value": "3350", "unit": "元/吨", "measure_type": "level"},
        )
        self.assertEqual((n_spot["canonical_metric"], n_spot["price_basis"]), ("spot_price", "spot"))

    def test_target_product_conflict_scopes_to_competing_report_products_and_crush_chain(self):
        # Covered product mentioning uncovered macro/cost driver ('原油走势') or feedstock ('大豆'/'菜籽') passes.
        strat_blk = "交易策略\n单边：逢低做多\n套利：1-5正套\n风险关注：政策、南美天气、汇率、原油走势"
        v_m = proj_view(view(target_product="豆粕", stance_type="trading_strategy", strategy_action="long",
                             quote="单边：逢低做多"), page(1, strat_blk), report_products=["豆粕", "菜粕"])
        self.assertEqual(v_m["diagnostics"], [])
        crush_blk = "近期雷亚尔快速贬值，近月大豆买船榨利急剧恶化，成本端对盘面下方预期形成一定支撑；进口菜籽榨利亏损。"
        v_m2 = proj_view(view(target_product="豆粕", topic_slot="cost_profit", price_direction=None,
                              quote="近月大豆买船榨利急剧恶化，成本端对盘面下方预期形成一定支撑"),
                         page(1, crush_blk), report_products=["豆粕", "菜粕"])
        v_rm = proj_view(view(target_product="菜粕", topic_slot="cost_profit", price_direction=None,
                              quote="进口菜籽榨利亏损。"),
                         page(1, crush_blk), report_products=["豆粕", "菜粕"])
        self.assertEqual((v_m2["diagnostics"], v_rm["diagnostics"]), ([], []))
        eb_blk = "供应方面，浙石化和弘润检修，盛腾，海南炼化重启，目前利润回暖明显，预计12月开工率回升。"
        v_eb = proj_view(view(target_product="苯乙烯", topic_slot="supply", price_direction=None,
                              quote="目前利润回暖明显，预计12月开工率回升。"),
                         page(1, eb_blk), report_products=["纯苯", "苯乙烯"])
        self.assertEqual(v_eb["diagnostics"], [])

        # Counterexamples: competing report_product in bound block MUST still be rejected!
        v_bad1 = proj_view(view(target_product="黄金", stance_type="risk_watch", topic_slot="risk", price_direction=None,
                                quote="可观察沪银全合约持仓是否续增。"),
                           page(1, "可观察沪银全合约持仓是否续增。"), report_products=["黄金", "白银"])
        self.assertIn("target_product_conflicts_with_bound_block", v_bad1["diagnostics"])
        v_bad2 = proj_view(view(target_product="豆粕", topic_slot="inventory", price_direction=None,
                                quote="菜粕库存回升，下游拿货谨慎。"),
                           page(1, "菜粕库存回升，下游拿货谨慎。"), report_products=["豆粕", "菜粕"])
        self.assertIn("target_product_conflicts_with_bound_block", v_bad2["diagnostics"])
        # RL critic P0 #10: even if大豆 is absent from report_products, quote naming 大豆/豆油 conflicts with 白糖!
        v_bad3 = proj_view(view(target_product="白糖", stance_type="risk_watch", topic_slot="risk", price_direction=None,
                                quote="观察巴西大豆升贴水与豆油进口利润变化。"),
                           page(1, "观察巴西大豆升贴水与豆油进口利润变化。"), report_products=["原油", "白糖"])
        self.assertIn("target_product_conflicts_with_bound_block", v_bad3["diagnostics"])
        # Asymmetric upstream expansion (#153): sibling crush products (豆粕<-豆油, 菜粕<-菜油) and reverse chain (原油<-苯乙烯) MUST conflict!
        v_sib1 = proj_view(view(target_product="豆粕", topic_slot="inventory", price_direction=None,
                                quote="豆油库存持续去化，支撑油脂偏强运行。"),
                           page(1, "豆油库存持续去化，支撑油脂偏强运行。"), report_products=["豆粕", "豆油"])
        self.assertIn("target_product_conflicts_with_bound_block", v_sib1["diagnostics"])
        v_sib2 = proj_view(view(target_product="菜粕", topic_slot="inventory", price_direction=None,
                                quote="菜油库存持续去化，油脂偏强。"),
                           page(1, "菜油库存持续去化，油脂偏强。"), report_products=["菜粕", "菜油"])
        self.assertIn("target_product_conflicts_with_bound_block", v_sib2["diagnostics"])
        v_rev = proj_view(view(target_product="原油", topic_slot="inventory", price_direction=None,
                               quote="苯乙烯港口库存持续去化。"),
                          page(1, "苯乙烯港口库存持续去化。"), report_products=["原油", "苯乙烯"])
        self.assertIn("target_product_conflicts_with_bound_block", v_rev["diagnostics"])
        # Moving-average & hardware codes (MA60, MA120, A800) must not pollute detect_page_products, while UR01/MA2701/BR9000 match.
        from agent.luna_digest_v2_router import detect_page_products
        self.assertEqual(detect_page_products({"text": "技术面关注下方MA60与MA120支撑，A800算力卡紧缺"}), [])
        self.assertEqual(detect_page_products({"text": "UR01、MA2701、A2701与齐鲁石化BR9000报价"}), ["尿素", "甲醇", "豆一", "合成橡胶"])
        # RL critic P0 #1: 铸造铝合金 with bare '2701合约' repairs al2701 -> ad2701.
        ad_txt = "铸造铝合金：精废价差扩大。预计2701 合约跟随沪铝震荡运行。"
        v_ad = proj_view(view(target_product="铸造铝合金", contract="al2701", quote=ad_txt), page(1, ad_txt))
        self.assertEqual((v_ad["diagnostics"], v_ad["contract"]), ([], "ad2701"))
        # RL critic P0 #9: meta-absence placeholder statement rejected.
        v_meta = proj_view(view(target_product="不锈钢", stance_type="risk_watch", topic_slot="risk",
                                price_direction=None, statement="不锈钢段落未给出对应的独立观察结论。",
                                quote="观察今日建材成交与表需数据。"), page(1, "观察今日建材成交与表需数据。"))
        self.assertIn("placeholder_meta_statement_not_view", v_meta["diagnostics"])
        # RL critic P0 #11: adversative '...但...偏利空' inverted to bullish rejected.
        eua_q = "欧洲低库存与天气转冷是主要支撑因素，但挪威供应恢复和欧盟甲烷监管延期对中长期供应预期偏利空。"
        v_eua = proj_view(view(target_product="原油", topic_slot="supply", price_direction=None,
                               metric_direction="tight_or_draw", price_implication="bullish", quote=eua_q),
                          page(1, eua_q))
        self.assertIn("negated_direction_contradicts_quote", v_eua["diagnostics"])
        # RL critic P0 #8: '沪金全合约增1.34%下跌' (OI +1.34%, price down) misread as price -1.34% rejected.
        oi_q = "沪金全合约增1.34%下跌"
        f_oi_bad = proj_fact(_fact(oi_q, subject="沪金", metric="价格变化", metric_category="price",
                                   measure_type="relative_change", comparison_kind="dod",
                                   raw_value_text="1.34%", value="-1.34", unit="%"), page(1, oi_q))
        self.assertIn("signed_change_contradicts_bound_evidence", f_oi_bad["diagnostics"])

    def test_deterministic_v9_fact_and_view_repairs_plus_counterexamples(self):
        # 1) Exchange-wrapped Chinese contract name -> canonical symbol+digits.
        self.assertEqual(repair_view_item(view(target_product="红枣", contract="郑商所红枣期货2701"))["contract"], "cj2701")
        # 2) String literal "null" in qualitative_state value -> None.
        q_null = "港口库存在连续三期累库后出现去库"
        f_null = proj_fact(_fact(q_null, subject="港口铁矿库存", metric="库存状态", measure_type="qualitative_state",
                                 raw_value_text="三", value="null", unit="null"), page(1, q_null))
        self.assertEqual((f_null["diagnostics"], f_null["value"], f_null["unit"]), ([], None, None))
        # 3) OCR space around decimal point ("3. 37%" standalone cell or inline "上涨 3. 37%") -> matches 3.37,
        # while "3 37%", enumerated list markers ("1. 37%的钢厂计划检修"), and cross-line "1.\n37%" MUST fail (#153).
        q_sp = "涨跌幅 (%)\n3. 37%"
        f_sp = proj_fact(_fact(q_sp, subject="CCER", metric="涨跌幅", measure_type="relative_change",
                               comparison_kind="unknown", raw_value_text="3. 37%", value="3.37", unit="%"), page(1, q_sp))
        self.assertEqual(f_sp["diagnostics"], [])
        q_sp_inline = "今日沪金上涨 3. 37%，持仓增加"
        f_sp_inline = proj_fact(_fact(q_sp_inline, subject="沪金", metric="涨跌幅", measure_type="relative_change",
                                      comparison_kind="dod", raw_value_text="3. 37%", value="3.37", unit="%"),
                                page(1, q_sp_inline))
        self.assertEqual(f_sp_inline["diagnostics"], [])
        f_sp_bad = proj_fact(_fact("3 37%", measure_type="level", raw_value_text="3 37", value="3.37", unit=None),
                             page(1, "3 37%"))
        self.assertIn("raw_value_text_ambiguous_number", f_sp_bad["diagnostics"])
        f_enum_bad1 = proj_fact(_fact("1. 37%的钢厂计划检修", subject="钢厂", metric="计划检修比例",
                                      measure_type="level", raw_value_text="1. 37%", value="1.37", unit="%"),
                                page(1, "1. 37%的钢厂计划检修"))
        self.assertIn("decimal_differs_from_raw_value_text", f_enum_bad1["diagnostics"])
        f_enum_bad2 = proj_fact(_fact("1. 37%的钢厂计划检修", subject="钢厂", metric="计划检修比例",
                                      measure_type="level", raw_value_text="1. 37%", value="1.37", unit="%"),
                                page(1, "要点如下：1. 37%的钢厂计划检修；2. 15万吨库存去化"))
        self.assertIn("decimal_differs_from_raw_value_text", f_enum_bad2["diagnostics"])
        f_enum_nl = proj_fact(_fact("1.\n37%", subject="钢厂", metric="比例",
                                    measure_type="level", raw_value_text="1. 37%", value="1.37", unit="%"),
                              page(1, "1.\n37%"))
        self.assertIn("decimal_differs_from_raw_value_text", f_enum_nl["diagnostics"])
        # 4) PCE 月率 rate_change -> level (while operating-rate change in '%' stays rejected).
        q_pce = "预期美国10月PCE物价指数月率为0.3%"
        f_pce = proj_fact(_fact(q_pce, subject="美国10月PCE物价指数月率", metric="预期值",
                                measure_type="rate_change", comparison_kind="unknown",
                                raw_value_text="0.3%", value="0.3", unit="%"), page(1, q_pce))
        self.assertEqual((f_pce["diagnostics"], f_pce["measure_type"]), ([], "level"))
        # Counterexample: operating-rate change in '%' (not pct_pt) still fails rate_change_requires_percentage_points_or_bp.
        f_op_bad = proj_fact(_fact("开工率上升1.2%", subject="PTA", metric="开工率变化",
                                   measure_type="rate_change", comparison_kind="unknown",
                                   raw_value_text="1.2%", value="1.2", unit="%"), page(1, "开工率上升1.2%"))
        self.assertIn("rate_change_requires_percentage_points_or_bp", f_op_bad["diagnostics"])
        # 5) Trailing-clause comparison on level cleared; leading comparison on level still rejected.
        q_lvl = "2026年12月国内地方炼厂沥青排产计划总量为90.5万吨，环比11月计划量基本持平"
        f_lvl = proj_fact(_fact(q_lvl, subject="沥青", metric="排产计划总量", measure_type="level",
                                comparison_kind="mom", comparison_basis_text="环比11月计划",
                                raw_value_text="90.5", value="90.5", unit="万吨"), page(1, q_lvl))
        self.assertEqual((f_lvl["diagnostics"], f_lvl["comparison_kind"], f_lvl["comparison_basis_text"]),
                         ([], "unknown", None))
        f_lvl_bad = proj_fact(_fact("较19日日盘12,150元", subject="锡价差", metric="较19日日盘价差变化",
                                    measure_type="level", comparison_kind="explicit_reference",
                                    comparison_basis_text="较19日日盘", raw_value_text="12,150",
                                    value="12150", unit="元"), page(1, "较19日日盘12,150元"))
        self.assertIn("level_cannot_have_comparison_kind", f_lvl_bad["diagnostics"])
        # 6) Concrete livestock/macro metrics qualify 周变化/环比变化; bare metric="环比" still rejected.
        f_hog = proj_fact(_fact("较上周下调0.10 公斤", subject="全国外三元生猪出栏均重", metric="周变化",
                                measure_type="absolute_change", comparison_kind="wow", comparison_basis_text="较上周",
                                raw_value_text="0.10", value="-0.10", unit="公斤"), page(1, "较上周下调0.10 公斤"))
        self.assertEqual(f_hog["diagnostics"], [])
        f_strict_bad = proj_fact(_fact("中国10月城镇固定资产投资环比-2.93%", subject="中国城镇固定资产投资",
                                       metric="环比", measure_type="relative_change", comparison_kind="mom",
                                       comparison_basis_text="环比", raw_value_text="-2.93%",
                                       value="-2.93", unit="%"), page(1, "中国10月城镇固定资产投资环比-2.93%"))
        self.assertIn("invalid_bare_comparison_metric", f_strict_bad["diagnostics"])


class M16Round2RunnerAndReprojectTests(unittest.TestCase):
    def test_cross_chunk_adjacent_page_rehoming_and_views_only_probe_gating(self):
        from agent.luna_digest_v2_contract import multi_page_views_schema

        v_props = set(multi_page_views_schema()["properties"]["pages"]["items"]["properties"]["views"]["items"]["properties"])
        raw_v = {k: val for k, val in view(
            target_product="锌", subject="锌", statement="锌趋势强度维持偏多格局，建议逢低布局多单。",
            quote="锌趋势强度维持偏多格局，建议逢低布局多单。",
        ).items() if k in v_props}

        prepared = {
            "sha256": "c" * 64,
            "pdf_path": "dummy.pdf",
            "page_count": 14,
            "pages": [
                {
                    "page_number": i, "image_path": f"p{i}.png", "tables": [], "regions": [],
                    "ocr": {"lines": []},
                    "blocks": [{"id": f"p{i}-b0", "bbox": [0.1, 0.1, 0.9, 0.2],
                                "text": (
                                    "核心观点：锌趋势强度维持偏多格局，建议逢低布局多单。"
                                    if i == 11 else
                                    f"第{i}页历史库存数据回顾，整体库存小幅回落但无前瞻观点，仅供历史统计参考。" * 6
                                )}],
                    "text": "",
                }
                for i in range(1, 15)
            ],
        }

        def fake_transport(prompt, schema, images=None, **kwargs):
            if '"page_number":10' in prompt:
                # Chunk 0 covers pages 1..10; model off-by-one emits page 11's quote under page_number=10!
                return (
                    {"pages": [{"page_number": 10, "page_role": "viewpoint_summary", "views": [raw_v]}]},
                    {"input_tokens": 100, "output_tokens": 50},
                )
            return {"pages": []}, {"input_tokens": 100, "output_tokens": 10}

        with tempfile.TemporaryDirectory(dir=ROOT / "tmp") as td:
            dummy_pdf = Path(td) / "dummy.pdf"
            dummy_pdf.write_bytes(b"%PDF-1.4\n")
            bundle = run_document_v2(
                dummy_pdf, Path(td) / "out", prepared=prepared, views_only=True, run_review=False,
                transport=fake_transport,
            )
            self.assertEqual(bundle["stage_failures"], [])
            self.assertEqual(bundle["view_repair_version"], NON_PRICE_DIRECTION_REPAIR_V2)
            # 1) Cross-chunk off-by-one page 10 -> page 11 rehomed cleanly; 2) views_only skipped blackout recall-p*!
            self.assertEqual(bundle["counts"]["views_code_validated"], 1)
            self.assertEqual(bundle["views"][0]["page_number"], 11)
            self.assertFalse(any((Path(td) / "out" / "stages").glob("recall-p*")))

            # Re-projector also rehomes across +-1 chunk boundary and preserves views_only schema.
            reproj = reproject_bundle_dir(Path(td) / "out")
            self.assertNotIn("fact_contract_version", reproj)
            self.assertEqual(reproj["counts"]["views_code_validated"], 1)
            self.assertEqual(reproj["views"][0]["page_number"], 11)


if __name__ == "__main__":
    unittest.main()
