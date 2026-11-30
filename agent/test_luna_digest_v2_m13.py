"""M13 regressions: deterministic fact admission boost (contract-v7) with strict anti-hallucination counterexamples."""
from __future__ import annotations

import unittest

from agent.luna_digest_v2_contract import VERSION, project_page_extraction
from agent.test_luna_digest_v2_m4 import BOX, page


def _fact(quote: str, **overrides):
    row = {
        "kind": "observed",
        "subject": "螺纹钢主力合约",
        "metric": "收盘价涨跌幅",
        "metric_category": "price",
        "raw_value_text": "1.5%",
        "value": "1.5",
        "unit": "%",
        "measure_type": "relative_change",
        "comparison_kind": "unknown",
        "comparison_basis_text": None,
        "period_text": None,
        "asof": None,
        "source_name": None,
        "source_role": "unknown",
        "statement": quote,
        "quote": quote,
    }
    row.update(overrides)
    return row


def _multi_block_page(texts: list[str], *, tables=None):
    return {
        "page_number": 1,
        "text": "\n".join(texts),
        "blocks": [{"id": f"p1-b{i}", "bbox": BOX, "text": t} for i, t in enumerate(texts)],
        "tables": tables or [],
        "regions": [],
        "ocr": {"lines": []},
        "image_path": "p1.png",
    }


class M13ContractV7Tests(unittest.TestCase):
    def _proj(self, row, matched_text=None, *, page_obj=None):
        p = page_obj or page(1, matched_text or row["quote"])
        return project_page_extraction({"facts": [row], "views": []}, p, "d" * 64)["facts"][0]

    def test_contract_version_is_v7(self):
        self.assertGreaterEqual(int(VERSION.rsplit("v", 1)[1]), 7)

    # --- Fix 1: Daily close/session dod, explicit wow/yoy/mom lexicons & bare-date basis cleanup ---

    def test_fix1_explicit_daily_close_and_frequency_lexicons(self):
        positives = [
            # Explicit daily close verbs
            ("沪银期货主力合约收跌8.34%至9438元/千克", "dod", "收跌", "8.34%", "-8.34", "%", "relative_change", None),
            ("主力合约收涨0.75%", "dod", "收涨", "0.75%", "0.75", "%", "relative_change", None),
            ("中证500 指数收6713 点，涨67 点，涨幅1.01%", "dod", "涨幅", "1.01%", "1.01", "%", "relative_change", None),
            ("短纤：涤纶短纤主力期货价格跌2至7538", "dod", "跌", "2", "-2", "元/吨", "absolute_change", None),
            ("棕榈油期货主力合约较前\n一个交易日结算价涨62 元/吨", "dod", "较前一个交易日结算价", "62", "62", "元/吨", "absolute_change", None),
            ("11 月19 日，上证综指涨跌幅-0.28%，收于3577.62 点", "dod", "11 月19 日", "-0.28%", "-0.28", "%", "relative_change", "11 月19 日"),
            ("日增仓-10388 手", "dod", "日增仓", "-10388", "-10388", "手", "absolute_change", None),
            ("较上一日+0.00%", "dod", "较上一日", "+0.00%", "0.00", "%", "relative_change", None),
            # Explicit yoy
            ("21个城市钢材社会库存比上年同期减少63 万吨", "yoy", "比上年同期", "63", "-63", "万吨", "absolute_change", None),
            ("2026年1-9月份光伏玻璃出口量较2025年同期增长了13.3%", "yoy", "较2025年同期", "13.3%", "13.3", "%", "relative_change", None),
            ("市场规模冲至468 亿美元（年增91%）", "yoy", "年增", "91%", "91", "%", "relative_change", None),
            # Explicit wow
            ("截至11 月25 日我国尿素企业库存177.66 万吨，周-10.2 万吨", "wow", "周", "-10.2", "-10.2", "万吨", "absolute_change", None),
            ("镀锌结构件成品库存周内增1.7 万吨", "wow", "周内增", "1.7", "1.7", "万吨", "absolute_change", None),
            ("交割库存较此前一周的1,087.9万蒲式耳减少6.81%", "wow", "较此前一周", "6.81%", "-6.81", "%", "relative_change", None),
            ("11月13 日当周硅片价格下跌3.46%", "wow", "11月13日当周", "3.46%", "-3.46", "%", "relative_change", "11月13日当周"),
            ("本周（11.09-11.13）大盘下跌1.54%", "wow", "本周（11.09-11.13）", "1.54%", "-1.54", "%", "relative_change", None),
            ("猪肉冻品库容率为30.72%，环比下跌0.04pct", "wow", "环比", "0.04pct", "-0.04", "pct", "rate_change", "第47周"),
            ("本周全球陆上库存累库", "wow", "本周", None, None, None, "qualitative_state", "本周"),
            ("上周全球黄金ETF 持仓量明显减少", "wow", "上周", None, None, None, "qualitative_state", "上周"),
            # Explicit consecutive-month mom
            ("11 月消费者调查终值，一年期通胀预期较10 月下降1 个百分点", "mom", "较10 月", "1", "-1", "个百分点", "rate_change", "11月"),
            ("OPEC原油产量较9月增加196.5万桶/日", "mom", "较9月", "196.5", "196.5", "万桶/日", "absolute_change", "10月份"),
            ("11月价格与10 月持平", "mom", "与10 月", None, None, None, "qualitative_state", "11月"),
        ]
        for q, ck, basis, raw, val, unit, mt, period in positives:
            with self.subTest(quote=q, ck=ck):
                res = self._proj(_fact(
                    q, comparison_kind=ck, comparison_basis_text=basis,
                    raw_value_text=raw, value=val, unit=unit, measure_type=mt, period_text=period,
                ))
                self.assertEqual(res["diagnostics"], [])

    def test_fix1_counterexamples_still_rejected(self):
        negatives = [
            ("库存环比下降1.5%", "wow", "环比", None),
            ("库存环比下降1.5%", "mom", "环比", None),
            ("库存环比下降1.5%", "dod", "环比", None),
            ("螺纹2701合约周一减仓下降1.5%", "dod", "周一", None),
            ("本周下跌1.5%", "wow", "本周", None),
            ("本周下跌1.5%", "dod", "本周", None),
            ("库存较上周四下降1.5%", "wow", "较上周四", None),
            ("11月产量较8月增加1.5%", "mom", "较8月", "11月"),
        ]
        for q, ck, basis, period in negatives:
            with self.subTest(neg=q, ck=ck):
                res = self._proj(_fact(
                    q, comparison_kind=ck, comparison_basis_text=basis,
                    raw_value_text="1.5%", value="-1.5", unit="%", measure_type="relative_change", period_text=period,
                ))
                self.assertIn("comparison_frequency_not_explicit", res["diagnostics"])

    def test_fix1_spurious_bare_date_basis_cleared_only_when_frequency_explicit(self):
        # Bare date basis without comparison prefix cleared when quote already proves dod via 收涨/收跌.
        for basis in ("11月23日", "2026-11-23", "隔夜", "当日"):
            with self.subTest(basis=basis):
                res = self._proj(_fact(
                    "WTI主力合约收涨0.1%",
                    comparison_kind="dod", comparison_basis_text=basis,
                    raw_value_text="0.1%", value="0.1", unit="%", measure_type="relative_change",
                ))
                self.assertIsNone(res["comparison_basis_text"])
                self.assertEqual(res["diagnostics"], [])

        # Counterexample 1: basis with comparison prefix (较/相比) MUST NOT be cleared -> still fails!
        res_cmp = self._proj(_fact(
            "WTI主力合约收涨0.1%",
            comparison_kind="dod", comparison_basis_text="较前收盘价",
            raw_value_text="0.1%", value="0.1", unit="%", measure_type="relative_change",
        ))
        self.assertEqual(res_cmp["comparison_basis_text"], "较前收盘价")
        self.assertIn("comparison_basis_text_not_in_bound_evidence", res_cmp["diagnostics"])

        # Counterexample 2: bare date basis when frequency is NOT explicit in quote -> MUST NOT pass!
        res_unexplicit = self._proj(_fact(
            "某商品价格上涨0.1%",
            comparison_kind="dod", comparison_basis_text="11月23日",
            raw_value_text="0.1%", value="0.1", unit="%", measure_type="relative_change",
        ))
        self.assertIn("comparison_basis_text_not_in_bound_evidence", res_unexplicit["diagnostics"])

    # --- Fix 2: Same-block paragraph-header comparison inheritance & unwrapped line-blocks ---

    def test_fix2_same_block_header_and_unwrapped_line_inheritance(self):
        # 1) Opening colon header within SAME block
        blk_colon = "10月同比：工业+4.8%、社零仅+0.4%、出口+28.7%。"
        res_colon = self._proj(
            _fact("社零仅+0.4%", comparison_kind="yoy", comparison_basis_text="同比", raw_value_text="+0.4%", value="0.4"),
            matched_text=blk_colon,
        )
        self.assertEqual(res_colon["diagnostics"], [])

        # 2) Opening summary sentence within SAME block
        blk_lead = "今日A股三大指数集体走弱。上证指数跌2.03%，深证成指跌3.24%，创业板指跌4.19%。"
        res_lead = self._proj(
            _fact("深证成指跌3.24%", subject="深证成指", comparison_kind="dod", comparison_basis_text="今日",
                  raw_value_text="3.24%", value="-3.24"),
            matched_text=blk_lead,
        )
        self.assertEqual(res_lead["diagnostics"], [])

        # 3) Breakdown continuation (分产品看 / 其中) within SAME block
        blk_brk = "规模以上工业增加值同比增长5.3%。分产品看，汽车产量下降7.7%，新能源汽车增长17.1%。"
        res_brk = self._proj(
            _fact("汽车产量下降7.7%", subject="汽车产量", comparison_kind="yoy", comparison_basis_text="同比",
                  raw_value_text="7.7%", value="-7.7"),
            matched_text=blk_brk,
        )
        self.assertEqual(res_brk["diagnostics"], [])

        # 4) Physically line-wrapped sentence across two adjacent native blocks (no sentence terminator)
        p_wrap = _multi_block_page([
            "21个城市5大品种钢材社会库存比上",
            "年同期减少63 万吨，下降7.2%。截至11月20日，螺纹厂库150.15万吨。",
        ])
        res_wrap = self._proj(
            _fact("下降7.2%", subject="钢材社会库存", comparison_kind="yoy", comparison_basis_text="比上年同期",
                  raw_value_text="7.2%", value="-7.2"),
            page_obj=p_wrap,
        )
        self.assertEqual(res_wrap["diagnostics"], [])

        # 5) Fullwidth/ASCII parens and compound 周度环比 in same sentence
        res_paren = self._proj(
            _fact("MSK开舱3000（+0）", metric="开舱价变化", measure_type="absolute_change",
                  comparison_kind="unknown", comparison_basis_text="(+0)",
                  raw_value_text="0", value="0", unit="美金"),
            matched_text="Week47：均值2880美金。其中，MSK开舱3000（+0）美金。",
        )
        self.assertEqual(res_paren["diagnostics"], [])

        res_zhb = self._proj(
            _fact("消费环比+2.2%", metric="消费变化", comparison_kind="wow", comparison_basis_text="周度环比",
                  raw_value_text="+2.2%", value="2.2"),
            matched_text="热卷周度产量环比+0.4%，消费环比+2.2%，库存-2.0%。",
        )
        self.assertEqual(res_zhb["diagnostics"], [])

    def test_fix2_counterexamples_do_not_inherit_across_unrelated_sentences_or_blocks(self):
        # Contrasting entity in different sentence MUST still fail!
        diff_sent = "（1）LC2701相较前日收盘上涨820元。另一合约上涨0.63%。"
        res_diff = self._proj(
            _fact("上涨0.63%", comparison_kind="dod", comparison_basis_text="相较前日收盘",
                  raw_value_text="0.63%", value="0.63"),
            matched_text=diff_sent,
        )
        self.assertIn("comparison_basis_text_not_in_bound_evidence", res_diff["diagnostics"])

        # Separate blocks terminated by 。 MUST NOT inherit!
        p_sep = _multi_block_page([
            "昨日螺纹钢主力合约相较前日收盘上涨50元。",
            "某指标上涨0.63%。",
        ])
        res_sep = self._proj(
            _fact("某指标上涨0.63%", comparison_kind="dod", comparison_basis_text="相较前日收盘",
                  raw_value_text="0.63%", value="0.63"),
            page_obj=p_sep,
        )
        self.assertIn("comparison_basis_text_not_in_bound_evidence", res_sep["diagnostics"])

    # --- Fix 3: Single-point approximation repair & extended range syntax ---

    def test_fix3_single_point_approx_repair_and_extended_ranges(self):
        # Single-point approx with value=None and approx cue in raw_value_text -> repaired to level!
        r1 = self._proj(_fact(
            "支撑位2000 附近", metric="支撑位", measure_type="range",
            raw_value_text="2000 附近", value=None, unit=None,
        ))
        self.assertEqual(r1["measure_type"], "level")
        self.assertEqual(r1["value"], "2000")
        self.assertEqual(r1["raw_value_text"], "2000")
        self.assertEqual(r1["diagnostics"], [])

        # Single-point approx with scalar value set -> repaired to level!
        r2 = self._proj(_fact(
            "上方压力位关注8530 附近", metric="上方压力位", measure_type="range",
            raw_value_text="8530", value="8530", unit=None,
        ))
        self.assertEqual(r2["measure_type"], "level")
        self.assertEqual(r2["value"], "8530")
        self.assertEqual(r2["diagnostics"], [])

        # Extended real-world 2-endpoint ranges
        for q, raw, unit in (
            ("每兆瓦定价正在上涨至2000 万到2500 万美元", "2000 万到2500 万美元", "美元/MW"),
            ("整体均值落定在500 车至650 车的低位区间内", "500 车至650 车", "车"),
            ("印度或需进口约250 万-350 万吨食糖", "250 万-350 万", "万吨"),
            ("铁矿石产量指导目标（3.35 亿吨-3.45 亿吨）", "3.35 亿吨-3.45 亿吨", "亿吨"),
            ("现货成交：3610-3670，基差01+620~+650", "01+620~+650", "元/吨"),
            ("小牌对12月升水8000-升水8500元/吨左右", "8000-升水8500", "元/吨"),
            ("自12月14日起征收750/1500美元/FEU", "750/1500", "美元/FEU"),
            ("compared to 67.8%/68.6% in Oct", "67.8%/68.6%", "%"),
        ):
            with self.subTest(raw=raw):
                res = self._proj(_fact(q, measure_type="range", raw_value_text=raw, value=None, unit=unit))
                self.assertEqual(res["diagnostics"], [])

        # Counterexamples: genuinely missing endpoints & calendar slashes MUST still fail!
        for q, raw in (
            ("马士基50周开舱提涨300至3600美元/FEU", "3600"),
            ("仍在2万吨以下", "2万吨"),
            ("2026年11月16日-20日", "2026 年11 月16 日-20 日"),
            ("日期11/25", "11/25"),
        ):
            with self.subTest(neg=raw):
                res = self._proj(_fact(q, measure_type="range", raw_value_text=raw, value=None, unit=None))
                self.assertIn("range_requires_bound_endpoints", res["diagnostics"])

    # --- Fix 4: Truncated-quote adjacent number recovery & signed raw cleanup ---

    def test_fix4_truncated_quote_recovery_and_counterexamples(self):
        # Case A: immediate adjacent number in SAME bound block
        res_same = self._proj(
            _fact("港口焦炭库存为", subject="港口焦炭库存", metric="库存", measure_type="level",
                  raw_value_text="183.13", value="183.13", unit="万吨"),
            matched_text="独立焦企库存为68.48万吨。港口焦炭库存为183.13万吨，处于偏低水平。",
        )
        self.assertEqual(res_same["diagnostics"], [])
        self.assertIn("183.13", res_same["quote"])

        # Case B: wrapped across adjacent native block on same page
        p_next = _multi_block_page([
            "独立焦企焦炭库存为68.48万吨，处于偏低水平。港口焦炭库存为",
            "183.13万吨，同比偏低。",
        ])
        res_next = self._proj(
            _fact("港口焦炭库存为", subject="港口焦炭库存", metric="库存", measure_type="level",
                  raw_value_text="183.13", value="183.13", unit="万吨"),
            page_obj=p_next,
        )
        self.assertEqual(res_next["diagnostics"], [])
        self.assertIn("183.13", res_next["quote"])

        # Signed raw_value_text on explicit negative verb (下跌0.15% with raw="-0.15%")
        res_signed = self._proj(_fact(
            "铁矿主力合约今日下跌0.15%", subject="铁矿石", metric="主力合约涨幅",
            measure_type="relative_change", comparison_kind="dod", comparison_basis_text="今日",
            raw_value_text="-0.15%", value="-0.15", unit="%",
        ))
        self.assertEqual(res_signed["raw_value_text"], "0.15%")
        self.assertEqual(res_signed["diagnostics"], [])

        # Counterexample 1a: same-block number after 。 MUST NOT extend quote across sentence terminator!
        res_cross = self._proj(
            _fact("港口焦炭库存偏低。", subject="港口焦炭库存", metric="库存", measure_type="level",
                  raw_value_text="183.13", value="183.13", unit="万吨"),
            matched_text="港口焦炭库存偏低。另一港口焦炭库存为183.13万吨。",
        )
        self.assertEqual(res_cross["quote"], "港口焦炭库存偏低。")

        # Counterexample 1b: next-block number after 。 MUST NOT extend across sentence terminator -> fails binding!
        p_cross = _multi_block_page([
            "港口焦炭库存偏低。",
            "183.13万吨，另一港口库存。",
        ])
        res_cross_blk = self._proj(
            _fact("港口焦炭库存偏低。", subject="港口焦炭库存", metric="库存", measure_type="level",
                  raw_value_text="183.13", value="183.13", unit="万吨"),
            page_obj=p_cross,
        )
        self.assertEqual(res_cross_blk["quote"], "港口焦炭库存偏低。")
        self.assertIn("raw_value_text_not_in_bound_evidence", res_cross_blk["diagnostics"])

        # Counterexample 2: fabricated number NOT on page MUST still fail!
        res_fab = self._proj(
            _fact("港口焦炭库存为", subject="港口焦炭库存", metric="库存", measure_type="level",
                  raw_value_text="999.99", value="999.99", unit="万吨"),
            matched_text="港口焦炭库存为183.13万吨。",
        )
        self.assertIn("raw_value_text_not_in_bound_evidence", res_fab["diagnostics"])

    # --- Fix 5: Physical-unit bare metric, parenthetical level ambiguity & pure-false-positive bugfixes ---

    def test_fix5_bare_metric_parenthetical_level_and_false_positive_bugfixes(self):
        # 1) Concrete physical entity unit on qualifiable change metric
        res_unit = self._proj(_fact(
            "截至11月23日仍停产的山西炼焦煤矿山共计49座，周环比增加8座",
            subject="山西炼焦煤矿山停产数量", metric="周变化",
            measure_type="absolute_change", comparison_kind="wow", comparison_basis_text="周环比",
            raw_value_text="8", value="8", unit="座",
        ))
        self.assertEqual(res_unit["diagnostics"], [])

        # Counterexample: strict bare metric="环比" STILL rejected even with physical unit!
        res_bare = self._proj(_fact(
            "周环比增加8座", subject="山西炼焦煤矿山停产数量", metric="环比",
            measure_type="absolute_change", comparison_kind="wow", comparison_basis_text="周环比",
            raw_value_text="8", value="8", unit="座",
        ))
        self.assertIn("invalid_bare_comparison_metric", res_bare["diagnostics"])

        # 2) Parenthetical level ambiguity: level=16.0 outside parens, delta=(-2.5) inside parens
        res_plevel = self._proj(_fact(
            "乙二醇华东主港库存16.0（-2.5）万吨",
            subject="乙二醇华东主港", metric="库存", measure_type="level",
            raw_value_text="16.0（-2.5）万吨", value="16.0", unit="万吨",
        ))
        self.assertEqual(res_plevel["diagnostics"], [])

        # Counterexample: parenthetical level with wrong value (-2.5 instead of 16.0) MUST still fail!
        res_plevel_bad = self._proj(_fact(
            "乙二醇华东主港库存16.0（-2.5）万吨",
            subject="乙二醇华东主港", metric="库存", measure_type="level",
            raw_value_text="16.0（-2.5）万吨", value="-2.5", unit="万吨",
        ))
        self.assertIn("raw_value_text_ambiguous_number", res_plevel_bad["diagnostics"])

        # 3) _change_sign explicit minus precedence over positive word prefix (日增仓-10388 / 上涨-7.42)
        res_neg = self._proj(_fact(
            "上证50 较前收盘价上涨-7.42 点",
            subject="上证50", metric="较前收盘价变动", measure_type="absolute_change",
            comparison_kind="explicit_reference", comparison_basis_text="较前收盘价",
            raw_value_text="-7.42", value="-7.42", unit="点",
        ))
        self.assertEqual(res_neg["diagnostics"], [])

        # 4) unit="pct" accepted for rate_change (while bare unit="%" on rate_change still fails!)
        res_pct = self._proj(_fact(
            "精铜杆开工率降至65.1%（周环比-1.31pct）",
            subject="精铜杆开工率", metric="开工率变化", measure_type="rate_change",
            comparison_kind="wow", comparison_basis_text="周环比",
            raw_value_text="-1.31pct", value="-1.31", unit="pct",
        ))
        self.assertEqual(res_pct["diagnostics"], [])

        res_pct_bad = self._proj(_fact(
            "开工率周环比下降1.5%",
            subject="精铜杆开工率", metric="开工率变化", measure_type="rate_change",
            comparison_kind="wow", comparison_basis_text="周环比",
            raw_value_text="1.5%", value="-1.5", unit="%",
        ))
        self.assertIn("rate_change_requires_percentage_points_or_bp", res_pct_bad["diagnostics"])

        # 5) Thousands-comma decimal value cleanup (while dates like 2026.12.1 still fail!)
        res_comma = self._proj(_fact(
            "样本碳酸锂周度库存为91,980 吨",
            subject="碳酸锂", metric="样本周度库存", measure_type="level",
            raw_value_text="91,980", value="91,980", unit="吨",
        ))
        self.assertEqual(res_comma["value"], "91980")
        self.assertEqual(res_comma["diagnostics"], [])

        res_date_bad = self._proj(_fact(
            "将在2026.12.1 开始正式实施",
            subject="方案", metric="实施日期", measure_type="level",
            raw_value_text="2026.12.1", value="2026.12.1", unit=None,
        ))
        self.assertIn("invalid_decimal_value", res_date_bad["diagnostics"])

        # 6) Steady numeric level mislabelled as qualitative_state (while calendar year still fails!)
        res_steady = self._proj(_fact(
            "BC 铜仓单维持327 吨",
            subject="BC铜仓单", metric="仓单", measure_type="qualitative_state",
            raw_value_text="327", value="327", unit="吨",
        ))
        self.assertEqual(res_steady["measure_type"], "level")
        self.assertEqual(res_steady["diagnostics"], [])

        res_qyear_bad = self._proj(_fact(
            "铂2026年预计延续缺口状态",
            subject="铂", metric="供需状态", measure_type="qualitative_state",
            raw_value_text="2026", value="2026", unit="年",
        ))
        self.assertIn("qualitative_state_cannot_have_scalar_value", res_qyear_bad["diagnostics"])

        # 7) Prior-period reference level vs true yoy level contradiction
        res_ref = self._proj(_fact(
            "较上月同期的1,303,703吨",
            subject="棕榈油", metric="马来西亚棕榈油出口量上月同期", measure_type="level",
            comparison_kind="explicit_reference", comparison_basis_text="较上月同期的",
            raw_value_text="1,303,703", value="1303703", unit="吨",
        ))
        self.assertEqual(res_ref["comparison_kind"], "unknown")
        self.assertEqual(res_ref["diagnostics"], [])

        # 8) Price + % move + parenthetical delta inherits unit (元/吨)
        res_pdelta = self._proj(_fact(
            "下跌0.72%（-7）",
            subject="纯碱主力SA2701", metric="夜盘价格变动", measure_type="absolute_change",
            raw_value_text="-7", value="-7", unit="元/吨",
        ), matched_text="11月25日夜盘，纯碱主力SA2701收报963元/吨，下跌0.72%（-7）。")
        self.assertEqual(res_pdelta["diagnostics"], [])

        # 9) Index % move mislabelled as absolute_change -> relative_change (rate metric still fails!)
        res_idx_pct = self._proj(_fact(
            "11月13日，沪深300指数跌0.68%",
            subject="沪深300指数", metric="涨跌幅", measure_type="absolute_change",
            comparison_kind="dod", comparison_basis_text="11月13日",
            raw_value_text="0.68%", value="-0.68", unit="%",
        ))
        self.assertEqual(res_idx_pct["measure_type"], "relative_change")
        self.assertEqual(res_idx_pct["diagnostics"], [])

        res_rate_pct_bad = self._proj(_fact(
            "流拍率17%，较昨日减少9%",
            subject="炼焦煤竞拍流拍率", metric="流拍率变化", measure_type="absolute_change",
            comparison_kind="dod", comparison_basis_text="较昨日",
            raw_value_text="9%", value="-9", unit="%",
        ))
        self.assertIn("absolute_change_requires_level_unit", res_rate_pct_bad["diagnostics"])

    def test_verifier_adversarial_anti_hallucination_guards(self):
        # 1a) Bare 环比 + 截至MM月DD日 as-of cutoff date MUST NOT pass as dod!
        for q in (
            "截至11月25日，螺纹钢仓单环比减少1.5%",
            "截至11月25日，螺纹钢现货均价环比上涨1.5%",
            "截至2026年11月25日，螺纹钢仓单环比减少1.5%",
        ):
            with self.subTest(asof_hb=q):
                res = self._proj(_fact(
                    q, subject="螺纹钢", metric="仓单变化",
                    measure_type="relative_change", comparison_kind="dod", comparison_basis_text="环比",
                    raw_value_text="1.5%", value="-1.5", unit="%",
                ))
                self.assertIn("comparison_frequency_not_explicit", res["diagnostics"])

        # 1b) sentence_proof conflict: 本周 in same sentence MUST block dod even when quote omits 本周!
        res_sent_conflict = self._proj(
            _fact("螺纹钢主力合约下跌1.5%", subject="螺纹钢主力合约", metric="涨跌幅",
                  measure_type="relative_change", comparison_kind="dod", comparison_basis_text=None,
                  raw_value_text="1.5%", value="-1.5", unit="%"),
            matched_text="截至11月23日，本周螺纹钢主力合约下跌1.5%。",
        )
        self.assertIn("comparison_frequency_not_explicit", res_sent_conflict["diagnostics"])

        # 2) Same-block 同比 MUST NOT leak across competing comparison/period cues (另外 / 环比)!
        res_yoy_leak = self._proj(
            _fact("国内炼厂库存环比下降1.5%", subject="国内炼厂库存", metric="库存变化",
                  measure_type="relative_change", comparison_kind="yoy", comparison_basis_text="同比",
                  raw_value_text="1.5%", value="-1.5", unit="%"),
            matched_text="10月原油进口量同比增长5%。另外，国内炼厂库存环比下降1.5%。",
        )
        self.assertIn("comparison_basis_text_not_in_bound_evidence", res_yoy_leak["diagnostics"])

        # 3) Unrelated policy sentence with date MUST NOT inject dod into a later sentence!
        res_date_leak = self._proj(
            _fact("华东现货上涨1.5%", subject="华东现货", metric="现货价涨跌幅",
                  measure_type="relative_change", comparison_kind="dod", comparison_basis_text=None,
                  raw_value_text="1.5%", value="1.5", unit="%"),
            matched_text="11月25日，宏观政策保持稳健。华东现货上涨1.5%。",
        )
        self.assertIn("comparison_frequency_not_explicit", res_date_leak["diagnostics"])

        # 4) 上周 quantitative relative_change without index/sector/factor cue MUST fail wow (symmetric with 本周)!
        res_last_wk = self._proj(_fact(
            "上周库存下降1.5%", subject="螺纹钢库存", metric="库存变化",
            measure_type="relative_change", comparison_kind="wow", comparison_basis_text="上周",
            raw_value_text="1.5%", value="-1.5", unit="%",
        ))
        self.assertIn("comparison_frequency_not_explicit", res_last_wk["diagnostics"])

        # 5a) Crop year 2026/2027 MUST NOT pass as range!
        res_crop = self._proj(_fact(
            "于2026/2027年度交付", subject="大豆", metric="交付年度",
            measure_type="range", raw_value_text="2026/2027", value=None, unit=None,
        ))
        self.assertIn("range_requires_bound_endpoints", res_crop["diagnostics"])

        # 5b) Cross-frequency bare basis (本周 on dod) MUST NOT be silently cleared!
        res_cross_ck = self._proj(_fact(
            "WTI主力合约收涨0.1%", subject="WTI原油", metric="收盘涨跌幅",
            measure_type="relative_change", comparison_kind="dod", comparison_basis_text="本周",
            raw_value_text="0.1%", value="0.1", unit="%",
        ))
        self.assertEqual(res_cross_ck["comparison_basis_text"], "本周")
        self.assertIn("comparison_basis_text_not_in_bound_evidence", res_cross_ck["diagnostics"])

        # 6) Borderless table header scan MUST stop at prose sentence boundary (。)!
        p_tbl_stop = _multi_block_page([
            "本周 近一月 近三月",
            "以上为上期市场回顾总结。",
            "沪深300 -1.54% -4.76% -13.90%",
        ])
        res_tbl_stop = self._proj(
            _fact("沪深300 -1.54% -4.76% -13.90%", subject="沪深300", metric="涨跌幅",
                  measure_type="relative_change", comparison_kind="explicit_reference", comparison_basis_text="本周",
                  raw_value_text="-1.54%", value="-1.54", unit="%"),
            page_obj=p_tbl_stop,
        )
        self.assertIn("comparison_basis_text_not_in_bound_evidence", res_tbl_stop["diagnostics"])


if __name__ == "__main__":
    unittest.main()
