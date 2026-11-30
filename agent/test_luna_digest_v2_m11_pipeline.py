"""M11 Track 1 regressions: router, contract validators/repairs, chunking, re-homing, recall probe & decoupled patch."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from agent.luna_digest_v2_contract import (
    project_page_extraction,
    repair_fact_item,
    repair_view_item,
)
from agent.luna_digest_v2_router import (
    bind_quote_to_page,
    detect_page_products,
    detect_page_section_hints,
    has_subjective_cue,
    page_has_subjective_signal,
    route_document,
)
from agent.luna_digest_v2_runner import (
    CallBudgetExhausted,
    PAGE_EXTRACT_PROMPT,
    MULTI_PAGE_VIEWS_ONLY_PROMPT,
    TRADE_VIEW_PROMPT,
    run_document_v2,
)
from agent.paths import ROOT
from agent.test_luna_digest_v2_m4 import BOX, QUOTE, page, prompt_body, view
from agent.test_luna_digest_v2_m5 import _fact


def _raw_fact(quote: str, **overrides):
    base = {
        "kind": "observed",
        "subject": "豆粕",
        "metric": "收盘价涨跌",
        "metric_category": "price",
        "raw_value_text": "0.1%",
        "value": "-0.1",
        "unit": "%",
        "measure_type": "relative_change",
        "comparison_kind": "dod",
        "comparison_basis_text": None,
        "period_text": None,
        "asof": None,
        "source_name": None,
        "source_role": "unknown",
        "statement": quote,
        "quote": quote,
    }
    base.update(overrides)
    return base


class M11RouterTests(unittest.TestCase):
    def test_rolling_diary_truncation_vs_morning_brief_counterexamples(self):
        # Rolling daily compilation (Galaxy rubber style): P1 is 2026-11-20, P2..P4 repeat masthead with earlier dates.
        rolling_pages = [
            page(1, "【银河期货】早盘观察-20261120\n天然橡胶及20号胶核心观点：短期偏强。"),
            page(2, "早盘观察-20261119\n天然橡胶及20号胶昨日回顾：震荡整理。"),
            page(3, "早盘观察-20261109\n天然橡胶主力合约小幅回落。"),
            page(4, "每日早盘观察（26-04-13）\n天然橡胶RU09偏弱。"),
        ]
        plan = route_document({"sha256": "1" * 64, "page_count": 4, "pages": rolling_pages})
        self.assertEqual([t["page_number"] for t in plan["page_tasks"]], [1])
        self.assertEqual(
            plan["skipped_pages"],
            [
                {"page_number": 2, "reason": "historical_daily_compilation_tail"},
                {"page_number": 3, "reason": "historical_daily_compilation_tail"},
                {"page_number": 4, "reason": "historical_daily_compilation_tail"},
            ],
        )

        # Counterexample 1: Multi-commodity morning brief with same date must NOT be truncated.
        morning_same_date = [
            page(1, "中信期货晨报 2026-11-20\n铜核心观点：震荡偏强。"),
            page(2, "中信期货晨报 2026-11-20\n铝核心观点：供需平衡。"),
            page(3, "中信期货晨报 2026-11-20\n螺纹钢核心观点：低位震荡。"),
        ]
        plan_morning = route_document({"sha256": "2" * 64, "page_count": 3, "pages": morning_same_date})
        self.assertEqual([t["page_number"] for t in plan_morning["page_tasks"]], [1, 2, 3])
        self.assertEqual(plan_morning["skipped_pages"], [])

        # Counterexample 2: Multi-commodity brief switching commodities even if P2 mentions an earlier date.
        morning_switch = [
            page(1, "中信期货晨报 2026-11-20\n铜核心观点：震荡偏强。"),
            page(2, "中信期货晨报 2026-11-19\n原油核心观点：区间震荡。"),
        ]
        plan_switch = route_document({"sha256": "3" * 64, "page_count": 2, "pages": morning_switch})
        self.assertEqual([t["page_number"] for t in plan_switch["page_tasks"]], [1, 2])
        self.assertEqual(plan_switch["skipped_pages"], [])

        # Counterexample 3: Weekly report with date range header must NOT be truncated.
        weekly_pages = [
            page(1, "招商期货铝产业链周报（2026年11月16日-2026年11月22日）\n铝短期震荡。"),
            page(2, "招商期货铝产业链周报（2026年11月09日-2026年11月15日）\n上周回顾。"),
        ]
        plan_weekly = route_document({"sha256": "4" * 64, "page_count": 2, "pages": weekly_pages})
        self.assertEqual([t["page_number"] for t in plan_weekly["page_tasks"]], [1, 2])

    def test_expanded_subjective_cues_keep_concise_trading_strategy_pages(self):
        for text in (
            "单边：RU01择机试多，止损16500",
            "逢高做空，轻仓空单持有",
            "近远月正套继续持有，适度止盈减仓",
            "下游企业逢低套保建仓，暂时观望",
        ):
            with self.subTest(text=text):
                self.assertTrue(has_subjective_cue(text))
                keep, reason = page_has_subjective_signal(page(6, text), page_count=20)
                self.assertTrue(keep)
                self.assertEqual(reason, "subjective_cue")

        # Counterexample: pure chart fragment still filtered out.
        chart = "每周研究报告\n图12 港口螺纹库存（万吨）\n资料来源：Mysteel\n230 240 230"
        self.assertEqual(page_has_subjective_signal(page(6, chart), page_count=20), (False, "chart_or_data_fragments"))

    def test_section_hints_and_page_products_detection(self):
        p = page(
            2,
            "【核心观点】\n【镍与不锈钢】减产预期主导反弹。\n"
            "单边：UR01逢低试多，关注⻩⾦与⾖粕走势。\n"
            "风险提示：宏观波动。\np1 p2 数据表见附录。",
        )
        self.assertEqual(detect_page_section_hints(p), ["核心观点", "单边", "风险提示"])
        prods = detect_page_products(p)
        self.assertEqual(prods, ["镍", "不锈钢", "尿素", "黄金", "豆粕"])
        # Counterexample: p1/p2 must NOT map to 棕榈油 (P) and mid-sentence 单边下跌 must NOT trigger 单边 hint.
        p_neg = page(3, "p1 p2 本周原油单边下跌，无明显反弹。")
        self.assertEqual(detect_page_section_hints(p_neg), [])
        self.assertEqual(detect_page_products(p_neg), ["原油"])

    def test_punctuation_and_kangxi_normalized_binding_preserves_native_bboxes(self):
        p = {
            "page_number": 2,
            "text": "铜价在「10500—10800」震荡；⻩⾦环⽐走强，⽣产平稳。",
            "blocks": [
                {"id": "p2-b1", "bbox": [0.1, 0.2, 0.8, 0.3], "text": "铜价在「10500—10800」震荡；"},
                {"id": "p2-b2", "bbox": [0.1, 0.32, 0.8, 0.42], "text": "⻩⾦环⽐走强，⽣产平稳。"},
            ],
            "tables": [],
            "ocr": {"lines": []},
        }
        hit_punct = bind_quote_to_page('铜价在“10500-10800”震荡；', p)
        self.assertIsNotNone(hit_punct)
        self.assertEqual(hit_punct["source_kind"], "native_block")
        self.assertEqual(hit_punct["block_ids"], ["p2-b1"])
        self.assertEqual(hit_punct["bboxes"], [[0.1, 0.2, 0.8, 0.3]])

        hit_kangxi = bind_quote_to_page("黄金环比走强，生产平稳。", p)
        self.assertIsNotNone(hit_kangxi)
        self.assertEqual(hit_kangxi["block_ids"], ["p2-b2"])
        self.assertEqual(hit_kangxi["bboxes"], [[0.1, 0.32, 0.8, 0.42]])

        # Counterexamples: altered digits or missing minus sign MUST still fail.
        p_sign = {"page_number": 1, "blocks": [{"id": "b1", "bbox": BOX, "text": "变化-12.5"}], "tables": [], "ocr": {"lines": []}}
        self.assertIsNone(bind_quote_to_page("变化12.5", p_sign))
        self.assertIsNone(bind_quote_to_page("变化-125", p_sign))
        self.assertIsNone(bind_quote_to_page("铜价在“10500-10900”震荡；", p))


class M11ContractTests(unittest.TestCase):
    def _proj_fact(self, row, matched_text=None):
        p = page(1, matched_text or row["quote"])
        return project_page_extraction({"facts": [row], "views": []}, p, "a" * 64)["facts"][0]

    def _proj_view(self, row, matched_text=None, report_products=None):
        p = page(1, matched_text or row["quote"])
        return project_page_extraction(
            {"facts": [], "views": [row]}, p, "a" * 64, report_products=report_products,
        )["views"][0]

    def test_wow_dod_mom_lexicons_sentence_proof_and_counterexamples(self):
        # Positive P0-1 & Round 0 cases:
        positives = [
            ("较上周下调0.10公斤", "wow", "较上周", "0.10", "-0.10", "公斤", "absolute_change"),
            ("DCE豆粕主力2701合约最终收盘价较上个交易日下降0.1%", "dod", "较上个交易日", "0.1%", "-0.1", "%", "relative_change"),
            ("电子 | 周度涨跌幅 | 1.99%", "wow", "周度涨跌幅", "1.99%", "1.99", "%", "relative_change"),
            ("港口库存周回落3.2万吨", "wow", "周回落", "3.2", "-3.2", "万吨", "absolute_change"),
            ("社会库存周累库1.5万吨", "wow", "周累库", "1.5", "1.5", "万吨", "absolute_change"),
            ("单周产量增加2.0万吨", "wow", "单周", "2.0", "2.0", "万吨", "absolute_change"),
            ("较上期增加4.5万吨", "wow", "较上期", "4.5", "4.5", "万吨", "absolute_change"),
            ("LME铜单日下跌1.2%", "dod", "单日", "1.2%", "-1.2", "%", "relative_change"),
            ("美国CPI月率上涨0.3%", "mom", "月率", "0.3%", "0.3", "%", "relative_change"),
            ("周度：环比+1.23万吨", "wow", "环比", "+1.23", "1.23", "万吨", "absolute_change"),
        ]
        for q, kind, basis, raw, val, unit, mtype in positives:
            with self.subTest(quote=q, kind=kind):
                res = self._proj_fact(
                    _raw_fact(q, comparison_kind=kind, comparison_basis_text=basis, raw_value_text=raw, value=val, unit=unit, measure_type=mtype)
                )
                self.assertEqual(res["diagnostics"], [])

        # Sentence-bounded proof: short quote binds comparison_basis_text from the same sentence, NOT across sentences.
        same_sent = "（1）LC2701合约昨日收盘价88900元，相较前日收盘上涨820元，上涨0.63%。"
        res_same = self._proj_fact(
            _raw_fact("上涨0.63%", comparison_kind="dod", comparison_basis_text="相较前日收盘", raw_value_text="0.63%", value="0.63"),
            matched_text=same_sent,
        )
        self.assertEqual(res_same["diagnostics"], [])

        diff_sent = "（1）LC2701相较前日收盘上涨820元。另一合约上涨0.63%。"
        res_diff = self._proj_fact(
            _raw_fact("上涨0.63%", comparison_kind="dod", comparison_basis_text="相较前日收盘", raw_value_text="0.63%", value="0.63"),
            matched_text=diff_sent,
        )
        self.assertIn("comparison_basis_text_not_in_bound_evidence", res_diff["diagnostics"])

        # Counterexamples: bare 环比, 较上周四, 周一, 本周下跌 must still be rejected!
        negatives = [
            ("库存环比下降1.5%", "wow", "环比"),
            ("库存较上周四下降1.5%", "wow", "较上周四"),
            ("螺纹2701合约周一减仓下降1.5%", "dod", "周一"),
            ("本周下跌1.5%", "wow", "本周"),
        ]
        for q, kind, basis in negatives:
            with self.subTest(neg=q):
                res = self._proj_fact(
                    _raw_fact(q, comparison_kind=kind, comparison_basis_text=basis, raw_value_text="1.5%", value="-1.5")
                )
                self.assertIn("comparison_frequency_not_explicit", res["diagnostics"])

    def test_repair_fact_level_basis_and_range_comma_premium_fixes(self):
        # Spurious comparison_basis_text on level fact without comparison phrase is cleared.
        lvl = _raw_fact(
            "截至11月20日当周，库存100万吨",
            measure_type="level", comparison_kind="unknown", comparison_basis_text="截至11月20日当周",
            raw_value_text="100", value="100", unit="万吨",
        )
        res_lvl = self._proj_fact(lvl)
        self.assertIsNone(res_lvl["comparison_basis_text"])
        self.assertEqual(res_lvl["diagnostics"], [])

        # Em-dash percent range, unit-slash range, fullwidth comma thousands, trailing unit, 贴水 negative sign.
        self.assertEqual(
            self._proj_fact(_raw_fact("利率区间3.75%—4%", measure_type="range", comparison_kind="unknown", raw_value_text="3.75%—4%", value=None, unit="%"))["diagnostics"],
            [],
        )
        self.assertEqual(
            self._proj_fact(_raw_fact("进口价83-143美元/吨", measure_type="range", comparison_kind="unknown", raw_value_text="83-143美元/吨", value=None, unit="美元/吨"))["diagnostics"],
            [],
        )
        self.assertEqual(
            self._proj_fact(_raw_fact("出口检验量为810，283吨", measure_type="level", comparison_kind="unknown", raw_value_text="810，283", value="810283", unit="吨"))["diagnostics"],
            [],
        )
        self.assertEqual(
            self._proj_fact(_raw_fact("开工率64.03%（+1.52pct）", measure_type="rate_change", comparison_kind="unknown", raw_value_text="+1.52pct", value="1.52", unit="百分点"))["diagnostics"],
            [],
        )
        self.assertEqual(
            self._proj_fact(_raw_fact("镍贴水185美元", measure_type="level", comparison_kind="unknown", raw_value_text="185", value="-185", unit="美元/吨"))["diagnostics"],
            [],
        )

    def test_repair_view_item_trade_levels_contracts_and_condition_denoise(self):
        # 1) Newline after minus sign (-4930), thousands comma (10,500), range spacing (19000 -20000), qualitative 前低.
        q_neg = "BR2609-RU2609（1 手对2 手）报收-4810 点持有，宜在-4930 点近日低位处设置止损。"
        m_neg = "BR2609-RU2609（1 手对2 手）报收-4810 点持有，宜在-\n4930 点近日低位处设置止损。"
        v_neg = view(stance_type="trading_strategy", strategy_action="spread", stop_loss="-4930 点近日低位处", entry_zone="null", quote=q_neg)
        res_neg = self._proj_view(v_neg, matched_text=m_neg)
        self.assertIsNone(res_neg["entry_zone"])
        self.assertEqual(res_neg["diagnostics"], [])

        q_comma = "建议在10,500入场做多，目标19000 -20000。"
        v_comma = view(stance_type="trading_strategy", strategy_action="long", entry_zone="10500", target_zone="19000-20000", quote=q_comma)
        self.assertEqual(self._proj_view(v_comma)["diagnostics"], [])

        q_qual = "抄底需设好前低止损，建议逢高套保。"
        v_qual = view(stance_type="trading_strategy", strategy_action="long", stop_loss="前低", entry_zone="逢高", quote=q_qual)
        self.assertEqual(self._proj_view(v_qual)["diagnostics"], [])

        # Counterexamples: hallucinated qualitative phrase or wrong number STILL rejected.
        v_bad_qual = view(stance_type="trading_strategy", strategy_action="long", stop_loss="前高", quote=q_qual)
        self.assertIn("trade_level_not_in_bound_evidence", self._proj_view(v_bad_qual)["diagnostics"])
        v_bad_num = view(stance_type="trading_strategy", strategy_action="long", stop_loss="9999", quote=q_comma)
        self.assertIn("trade_level_not_in_bound_evidence", self._proj_view(v_bad_num)["diagnostics"])

        # 2) Contract normalization: 2-digit month UR01/NR09, Chinese prefix 热卷2701 -> hc2701, bare RU/08 -> None.
        res_ur = self._proj_view(view(target_product="尿素", contract="UR01", quote="UR01合约择机试多。"))
        self.assertEqual(res_ur["contract"], "UR01")
        self.assertEqual(res_ur["diagnostics"], [])

        res_hc = self._proj_view(view(target_product="热轧卷板", contract="热卷2701", quote="热卷2701合约偏强运行。"))
        self.assertEqual(res_hc["contract"], "hc2701")
        self.assertEqual(res_hc["diagnostics"], [])

        res_bare_code = self._proj_view(view(target_product="天然橡胶", contract="RU", quote="天然橡胶多单持有。"))
        self.assertIsNone(res_bare_code["contract"])
        self.assertEqual(res_bare_code["diagnostics"], [])

        res_bare_month = self._proj_view(view(target_product="天然橡胶", contract="08", quote="天然橡胶多单持有。"))
        self.assertIsNone(res_bare_month["contract"])
        self.assertEqual(res_bare_month["diagnostics"], [])

        # Counterexample: UR09 absent from quote is never admitted. contract-v8 clears the optional
        # field (repair recorded) when statement does not assert it, and rejects when statement asserts UR09.
        res_bad_c = self._proj_view(view(target_product="尿素", contract="UR09", quote="UR01合约择机试多。"))
        self.assertIsNone(res_bad_c["contract"])
        self.assertEqual(res_bad_c["code_repairs"][0]["from"], "UR09")
        res_bad_s = self._proj_view(view(target_product="尿素", contract="UR09", quote="UR01合约择机试多。",
                                         statement="UR09合约择机试多。"))
        self.assertIn("contract_not_in_bound_evidence", res_bad_s["diagnostics"])

        # 3) condition_text de-noise: factual background cleared; real hypothetical preserved.
        for bg in ("短期缺乏实质性利好", "由于下游需求疲软", "在宏观情绪偏暖背景下", "随着检修结束"):
            repaired = repair_view_item(view(condition_text=bg))
            self.assertIsNone(repaired["condition_text"])
        for hyp in ("若下游复产超预期", "在成本无大幅度下挫的前提下", "由于缺乏利好，若跌破3000则转弱"):
            repaired = repair_view_item(view(condition_text=hyp))
            self.assertEqual(repaired["condition_text"], hyp)

    def test_cross_product_contamination_and_polarity_domain_guards(self):
        # Cross-product contamination on multi-product report:
        m_log = "原木：保持偏空思路，主力合约反弹新建空单轻仓持有，日内操作为宜"
        v_wrong = view(
            target_product="苹果",
            stance_type="trading_strategy",
            strategy_action="short",
            price_implication="bearish",
            price_direction="down",
            quote="保持偏空思路，主力合约反弹新建空单轻仓持有，日内操作为宜",
        )
        res_conflict = self._proj_view(v_wrong, matched_text=m_log, report_products=["苹果", "原木"])
        self.assertIn("target_product_conflicts_with_bound_block", res_conflict["diagnostics"])

        # Counterexamples: single-product report, chain node (铝土矿 -> 氧化铝), generic block -> NOT flagged.
        res_single = self._proj_view(v_wrong, matched_text=m_log, report_products=["苹果"])
        self.assertNotIn("target_product_conflicts_with_bound_block", res_single["diagnostics"])

        v_chain = view(target_product="氧化铝", topic_slot="supply", price_direction=None, quote="铝土矿供应偏紧，支撑价格。")
        res_chain = self._proj_view(v_chain, matched_text="铝土矿供应偏紧，支撑价格。", report_products=["氧化铝", "铜"])
        self.assertNotIn("target_product_conflicts_with_bound_block", res_chain["diagnostics"])

        # Polarity & domain guards from Round 0:
        v_two = view(price_implication="two_sided", price_direction="up", quote="多空因素交织，追高需谨慎。")
        self.assertIn("price_implication_contradicts_price_direction", self._proj_view(v_two)["diagnostics"])

        v_sup_bad = view(
            topic_slot="supply", stance_type="fundamental_driver", price_direction=None,
            metric_direction="loose_or_build", price_implication="bullish",
            quote="厄尔尼诺对农产品产量的影响值得关注。",
        )
        self.assertIn("supply_inventory_polarity_contradiction", self._proj_view(v_sup_bad)["diagnostics"])

        v_sup_rev = dict(v_sup_bad, quote="虽然短期累库压力偏大，但宏观预期支撑价格偏强。")
        self.assertNotIn("supply_inventory_polarity_contradiction", self._proj_view(v_sup_rev)["diagnostics"])

        v_neg_up = view(
            topic_slot="cost_profit", stance_type="fundamental_driver", price_direction=None,
            metric_direction="up", price_implication="neutral",
            quote="预焙阳极价格持续上行的动力不足。",
        )
        self.assertIn("negated_direction_contradicts_quote", self._proj_view(v_neg_up)["diagnostics"])

        v_eq = view(
            target_product="铜", stance_type="trading_strategy", strategy_action="long",
            quote="我们建议继续重点关注铜矿龙头企业紫金矿业(601899.SH)。",
        )
        self.assertIn("equity_stock_not_futures_view", self._proj_view(v_eq)["diagnostics"])

        # Counterexample: stock-index futures is NOT flagged as A-share equity stock pick.
        v_idx = view(
            target_product="沪深300股指", stance_type="price_outlook",
            quote="A股股指期货IF2612短期偏强运行。",
        )
        self.assertNotIn("equity_stock_not_futures_view", self._proj_view(v_idx)["diagnostics"])


class M11RunnerTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory(dir=ROOT / "tmp")
        self.addCleanup(td.cleanup)
        self.tmp = Path(td.name)
        self.pdf = self.tmp / "sample.pdf"
        self.pdf.touch()

    def _prepared(self, pages):
        return {"sha256": "d" * 64, "pdf_path": str(self.pdf), "page_count": len(pages), "pages": pages}

    def test_prompts_contain_m11_boundary_rules(self):
        self.assertIn("comparison_basis_text", PAGE_EXTRACT_PROMPT)
        self.assertIn("在19000-20000震荡", TRADE_VIEW_PROMPT)
        self.assertIn("居高不下", PAGE_EXTRACT_PROMPT)
        self.assertIn("page_products", PAGE_EXTRACT_PROMPT)
        self.assertIn("page_products", MULTI_PAGE_VIEWS_ONLY_PROMPT)
        self.assertIn("ONLY explicit hypothetical triggers", PAGE_EXTRACT_PROMPT)

    def test_dense_multi_product_chunk_cap_vs_single_product_unchanged(self):
        # 5 dense multi-product pages (each mentions >=3 products) -> capped at 2 pages/chunk: [[1,2],[3,4],[5]]
        dense_pages = [
            page(i, f"第{i}页：铜、铝、锌、镍与不锈钢品种早报要点。")
            for i in range(1, 6)
        ]
        seen_dense = []

        def dense_transport(prompt, schema, model, **kwargs):
            data = prompt_body(prompt)
            seen_dense.append([p["page_number"] for p in data["pages"]])
            self.assertIn("page_products", data["pages"][0])
            return {"pages": [
                {"page_number": p["page_number"], "page_role": "mixed", "facts": [], "views": [], "visual_gaps": []}
                for p in data["pages"]
            ]}, {}

        run_document_v2(
            self.pdf, self.tmp / "dense", text_only=True, run_review=False, enable_recall_probe=False,
            prepared=self._prepared(dense_pages), transport=dense_transport,
        )
        self.assertEqual(seen_dense, [[1, 2], [3, 4], [5]])

        # Counterexample: single-product 6p report stays 1 chunk [[1,2,3,4,5,6]].
        single_pages = [page(i, f"第{i}页：螺纹钢短期偏强运行。") for i in range(1, 7)]
        seen_single = []

        def single_transport(prompt, schema, model, **kwargs):
            seen_single.append([p["page_number"] for p in prompt_body(prompt)["pages"]])
            return {"pages": []}, {}

        run_document_v2(
            self.pdf, self.tmp / "single", text_only=True, run_review=False, enable_recall_probe=False,
            prepared=self._prepared(single_pages), transport=single_transport,
        )
        self.assertEqual(seen_single, [[1, 2, 3, 4, 5, 6]])

    def test_unique_page_rehoming_accepts_unique_hit_and_rejects_ambiguous_footer(self):
        p1 = page(1, "第1页行情表格摘要。\n本报告仅供参考不构成投资建议。")
        p2 = page(2, "在成本无大幅度下挫的前提下，预计乙二醇价格表现相对偏强。\n本报告仅供参考不构成投资建议。")
        rehomed_quote = "在成本无大幅度下挫的前提下，预计乙二醇价格表现相对偏强。"
        ambiguous_quote = "本报告仅供参考不构成投资建议。"

        def transport(prompt, schema, model, **kwargs):
            return {
                "pages": [{
                    "page_number": 1,  # Model mis-paged P2 quote onto P1!
                    "page_role": "mixed",
                    "facts": [],
                    "views": [
                        view(target_product="乙二醇", subject="乙二醇", quote=rehomed_quote, condition_text="在成本无大幅度下挫的前提下"),
                        view(target_product="乙二醇", subject="乙二醇", quote=ambiguous_quote, stance_type="risk_watch", topic_slot="risk", price_direction=None),
                    ],
                    "visual_gaps": [],
                }]
            }, {}

        bundle = run_document_v2(
            self.pdf, self.tmp / "rehome", text_only=True, run_review=False,
            enable_recall_probe=False, enable_view_patch=False,
            prepared=self._prepared([p1, p2]), transport=transport,
        )
        by_q = {v["quote"]: v for v in bundle["views"]}
        # Unique P2 quote re-homed cleanly to page 2 with exact P2 bbox and code_validated!
        self.assertEqual(by_q[rehomed_quote]["page_number"], 2)
        self.assertEqual(by_q[rehomed_quote]["evidence"]["page_number"], 2)
        self.assertEqual(by_q[rehomed_quote]["evidence"]["block_ids"], ["p2-b1"])
        self.assertEqual(by_q[rehomed_quote]["review_status"], "code_validated")

        # Ambiguous footer (present on both P1 and P2): declared P1 binds on P1; test truly absent from P1 but on P2+P3!
        p3 = page(3, "第3页免责页脚。\n重复出现的风险提示语句。")
        p2b = page(2, "第2页内容。\n重复出现的风险提示语句。")
        p1b = page(1, "第1页纯标题。")

        def ambig_transport(prompt, schema, model, **kwargs):
            return {
                "pages": [{
                    "page_number": 1,
                    "page_role": "mixed",
                    "facts": [],
                    "views": [view(quote="重复出现的风险提示语句。", stance_type="risk_watch", topic_slot="risk", price_direction=None)],
                    "visual_gaps": [],
                }]
            }, {}

        bundle_ambig = run_document_v2(
            self.pdf, self.tmp / "ambig", text_only=True, run_review=False,
            enable_recall_probe=False, enable_view_patch=False,
            prepared=self._prepared([p1b, p2b, p3]), transport=ambig_transport,
        )
        self.assertEqual(bundle_ambig["views"][0]["page_number"], 1)
        self.assertIn("quote_not_found_on_page", bundle_ambig["views"][0]["diagnostics"])

    def test_strategy_recall_probe_bounded_and_replayable(self):
        p1 = page(1, "【核心观点】螺纹钢短期偏强运行。")
        p2 = page(2, "【策略建议】热轧卷板建议逢低试多。")
        p3 = page(3, "【操作建议】铁矿石逢高试空。")  # Must be capped at max 2 probe pages!
        calls = []

        def transport(prompt, schema, model, **kwargs):
            data = prompt_body(prompt)
            if "FOCUSED SINGLE-PAGE VIEW RECALL PROBE" in prompt:
                pno = data["pages"][0]["page_number"]
                calls.append(f"recall-{pno}")
                q = "【核心观点】螺纹钢短期偏强运行。" if pno == 1 else "【策略建议】热轧卷板建议逢低试多。"
                tp = "螺纹钢" if pno == 1 else "热轧卷板"
                return {"pages": [{"page_number": pno, "page_role": "viewpoint_summary", "views": [view(target_product=tp, subject=tp, quote=q)]}]}, {}
            calls.append("chunk")
            return {"pages": []}, {}

        out = self.tmp / "recall"
        bundle = run_document_v2(
            self.pdf, out, text_only=True, run_review=False, enable_view_patch=False,
            prepared=self._prepared([p1, p2, p3]), transport=transport,
        )
        self.assertEqual(calls, ["chunk", "recall-1", "recall-2"])
        self.assertEqual(bundle["counts"]["views_code_validated"], 2)
        self.assertEqual(sorted(p.name for p in (out / "stages").iterdir()), ["recall-p1", "recall-p2", "text-chunk-0"])

        # 0-call replay must reuse recall receipts cleanly.
        never = Mock(side_effect=AssertionError("replay must make 0 calls"))
        replay = run_document_v2(
            self.pdf, out, text_only=True, run_review=False, enable_view_patch=False,
            prepared=self._prepared([p1, p2, p3]), transport=never,
        )
        self.assertEqual(replay["usage"]["calls"], 0)
        self.assertEqual(replay["usage"]["reused_stages"], 3)
        self.assertEqual(replay["counts"]["views_code_validated"], 2)

        # CallBudgetExhausted respected before recall probe.
        budget_hits = {"n": 0}

        def stop_before_recall():
            budget_hits["n"] += 1
            if budget_hits["n"] > 1:
                raise CallBudgetExhausted("stop before recall")

        with self.assertRaises(CallBudgetExhausted):
            run_document_v2(
                self.pdf, self.tmp / "recall-budget", text_only=True, run_review=False,
                before_model_call=stop_before_recall,
                prepared=self._prepared([p1, p2]), transport=transport,
            )

    def test_decoupled_scoped_view_patch_under_no_review(self):
        broken_strategy = view(
            stance_type="trading_strategy",
            strategy_action="none",  # Triggers trading_strategy_missing_action -> needs_code_repair
        )
        clean_driver = view(
            stance_type="fundamental_driver", topic_slot="supply", price_direction=None,
            metric_direction="tight_or_draw", price_implication="bullish",
        )
        fixed_strategy = view(
            stance_type="trading_strategy",
            strategy_action="long",
            entry_zone="3050-3080",
            stop_loss="3000",
            target_zone="3200-3250",
        )
        calls = []

        def transport(prompt, schema, model, **kwargs):
            self.assertNotIn("Independent review pass", prompt)
            data = prompt_body(prompt)
            if "Fix only the supplied flagged views" in prompt:
                calls.append("patch")
                self.assertEqual(len(data["items"]), 1)
                return {"patches": [{"item_id": data["items"][0]["item_id"], "patched_view": fixed_strategy}]}, {}
            calls.append("extract")
            return {
                "pages": [{
                    "page_number": 1, "page_role": "mixed", "facts": [],
                    "views": [broken_strategy, clean_driver], "visual_gaps": [],
                }]
            }, {}

        out = self.tmp / "decoupled-patch"
        bundle = run_document_v2(
            self.pdf, out, text_only=True, run_review=False, enable_view_patch=True,
            prepared=self._prepared([page(1)]), transport=transport,
        )
        self.assertEqual(calls, ["extract", "patch"])
        self.assertEqual(bundle["counts"]["views_verified"], 0)
        self.assertEqual(bundle["counts"]["views_code_validated"], 2)
        patched_v = next(v for v in bundle["views"] if v["stance_type"] == "trading_strategy")
        self.assertEqual(patched_v["review_status"], "code_validated")
        self.assertEqual(patched_v["review_reason"], "code_validated_after_scoped_patch")
        self.assertEqual(bundle["view_patch_outcomes"][0]["status"], "code_validated")

        # Zero-call replay preserves code_validated_after_scoped_patch.
        never = Mock(side_effect=AssertionError("replay must make 0 calls"))
        replay = run_document_v2(
            self.pdf, out, text_only=True, run_review=False, enable_view_patch=True,
            prepared=self._prepared([page(1)]), transport=never,
        )
        self.assertEqual(replay["usage"]["calls"], 0)
        self.assertEqual(replay["counts"]["views_code_validated"], 2)


if __name__ == "__main__":
    unittest.main()
