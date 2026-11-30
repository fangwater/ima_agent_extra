"""M12 regressions: call efficiency, fact_norm-v4 priority fixes, validator false positives, continuation tables & prompts."""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from agent.luna_digest_v2_contract import project_page_extraction
from agent.luna_digest_v2_fact_norm import NORM_VERSION, enrich_fact_normalization
from agent.luna_digest_v2_router import is_numeric_fact_table, route_document
from agent.luna_digest_v2_runner import (
    MULTI_PAGE_TEXT_EXTRACT_PROMPT,
    MULTI_PAGE_VIEWS_ONLY_PROMPT,
    PAGE_EXTRACT_PROMPT,
    run_document_v2,
)
from agent.paths import ROOT
from agent.test_luna_digest_v2_m4 import BOX, page, prompt_body, view


def _fact(quote: str, **overrides):
    row = {
        "kind": "observed",
        "subject": "工业硅",
        "metric": "库存变化",
        "metric_category": "inventory",
        "raw_value_text": "-2.5",
        "value": "-2.5",
        "unit": "万吨",
        "measure_type": "absolute_change",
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


class M12CallEfficiencyTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory(dir=ROOT / "tmp")
        self.addCleanup(td.cleanup)
        self.tmp = Path(td.name)
        self.pdf = self.tmp / "sample.pdf"
        self.pdf.touch()

    def _prepared(self, pages):
        return {"sha256": "e" * 64, "pdf_path": str(self.pdf), "page_count": len(pages), "pages": pages}

    def test_views_only_keeps_10p_chunk_budget_for_dense_multi_product_reports(self):
        # 16 dense multi-product pages (each mentions >=4 products):
        # views_only MUST keep 10p / 18000c (2 chunks: 10p + 6p), NOT splinter into 8 chunks of 2p!
        dense_pages = [
            page(i, f"第{i}页：农产品策略专题分析，涉及棕榈油、白糖、小麦、玉米与大豆核心观点偏强。")
            for i in range(1, 17)
        ]
        seen_views_only = []

        def views_transport(prompt, schema, model, **kwargs):
            data = prompt_body(prompt)
            seen_views_only.append([p["page_number"] for p in data["pages"]])
            return {"pages": [
                {"page_number": p["page_number"], "page_role": "mixed", "views": []}
                for p in data["pages"]
            ]}, {}

        run_document_v2(
            self.pdf, self.tmp / "views-only-long", views_only=True, run_review=False, enable_recall_probe=False,
            prepared=self._prepared(dense_pages), transport=views_transport,
        )
        self.assertEqual(seen_views_only, [list(range(1, 11)), list(range(11, 17))])

        # Counterexample: non-views_only text_only MUST still enforce the 2p dense multi-product cap.
        seen_facts_views = []

        def fv_transport(prompt, schema, model, **kwargs):
            data = prompt_body(prompt)
            seen_facts_views.append([p["page_number"] for p in data["pages"]])
            return {"pages": [
                {"page_number": p["page_number"], "page_role": "mixed", "facts": [], "views": [], "visual_gaps": []}
                for p in data["pages"]
            ]}, {}

        run_document_v2(
            self.pdf, self.tmp / "text-only-dense", text_only=True, views_only=False, run_review=False,
            enable_recall_probe=False, prepared=self._prepared(dense_pages[:5]), transport=fv_transport,
        )
        self.assertEqual(seen_facts_views, [[1, 2], [3, 4], [5]])

    def test_recall_probe_skips_disclaimers_and_toc_but_keeps_content_with_footer(self):
        # P1: substantive page that already gets a view on first pass.
        # P2: real content page with 【核心观点】 + trailing 重要事项 disclaimer footer -> MUST still be probed!
        # P3: TOC page with dot leaders -> MUST be skipped by recall-p*!
        # P4: Disclaimer page (免责声明 / 南京证券 style, even with visual region so router keeps it) -> MUST be skipped!
        # P5: Copyright/legal tail page (中信期货 P9 style, no heading) -> MUST be skipped!
        # P6: 注意事项 disclaimer page (华鑫期货 P7 style) -> MUST be skipped!
        p1 = page(1, "【核心观点】铜价短期震荡偏强。")
        p2 = page(
            2,
            "现货市场，昨日鸡蛋价格主线稳定，主产区均价4.08元/斤，库存天数下降。\n"
            "【核心观点】近月合约交易基差修复逻辑；远月合约关注淘鸡节奏和力度。\n"
            "重要事项：\n本报告中的信息均源于公开资料，对信息的准确性及完备性不作任何保证。",
        )
        p3 = {
            **page(
                3,
                "内容目录\n"
                "1、农产品：未来供给侧仍是关键变量 ........................................ 4\n"
                "1.1 历史复盘与后市展望 .................................................... 7\n"
                "2、核心观点与策略建议 .................................................... 12\n"
                "3、风险提示 .............................................................. 20\n"
                + "补充说明目录条目关于农产品价格展望与风险提示的详细章节安排。" * 4,
            ),
            "regions": [{"kind": "image_or_chart", "bbox": [0.1, 0.1, 0.3, 0.3]}],
        }
        p4 = {
            **page(
                4,
                "- 9 -\n仅供内部参考，请勿外传\n南京证券股份有限公司\n免责声明\n"
                "本报告仅供南京证券股份有限公司客户使用。本公司对信息的准确性及完整性不作任何保证。"
                "本报告所载的意见、评估及预测仅反映报告发布当日的观点和判断，投资者应当自行关注风险提示。" * 3,
            ),
            "regions": [{"kind": "image_or_chart", "bbox": [0.1, 0.1, 0.3, 0.3]}],
        }
        p5 = {
            **page(
                5,
                "中信期货研究 | 晨报\n"
                "除非另有说明，中信期货有限公司拥有本报告的版权和/或其他相关知识产权。"
                "未经中信期货有\n限公司事先书面许可，任何单位或个人不得以任何方式复制或修改此报告内容。"
                "本报告所载的意见、评估及预测不构成对任何人的投资建议，投资者应当自行承担交易风险。" * 3,
            ),
            "tables": [{
                "id": "p5-contact",
                "bbox": [0.1, 0.8, 0.9, 0.95],
                "rows": [
                    [{"text": "深圳总部"}, {"text": "地址：深圳市福田区中心三路"}],
                    [{"text": "网址"}, {"text": "http://www.citicsf.com"}],
                ],
            }],
            "regions": [{"kind": "image_or_chart", "bbox": [0.1, 0.1, 0.3, 0.3]}],
        }
        p6 = {
            **page(
                6,
                "注意事项\n"
                "本文中的信息均来源于公开资料，研究所力求准确可靠，但对这些信息的准确性及完整性不作任何保证。"
                "文章中的观点与建议不构成期货买卖的出价或询价依据，对依据本文所造成的一切后果均不承担任何法律责任。" * 3,
            ),
            "regions": [{"kind": "image_or_chart", "bbox": [0.1, 0.1, 0.3, 0.3]}],
        }

        recalled_pages = []

        def transport(prompt, schema, model, **kwargs):
            data = prompt_body(prompt)
            if "FOCUSED SINGLE-PAGE VIEW RECALL PROBE" in prompt:
                pno = data["pages"][0]["page_number"]
                recalled_pages.append(pno)
                return {"pages": [{"page_number": pno, "page_role": "viewpoint_summary", "views": []}]}, {}
            return {
                "pages": [{
                    "page_number": 1,
                    "page_role": "viewpoint_summary",
                    "facts": [],
                    "views": [view(target_product="铜", subject="铜", quote="【核心观点】铜价短期震荡偏强。")],
                    "visual_gaps": [],
                }]
            }, {}

        run_document_v2(
            self.pdf, self.tmp / "recall-filter", text_only=True, run_review=False, enable_view_patch=False,
            prepared=self._prepared([p1, p2, p3, p4, p5, p6]), transport=transport,
        )
        # Only P2 (substantive content with trailing footer) should be probed; P3/P4/P5/P6 must ALL be skipped!
        self.assertEqual(recalled_pages, [2])


class M12FactNormV4Tests(unittest.TestCase):
    def test_norm_version_is_v4(self):
        self.assertGreaterEqual(int(NORM_VERSION.rsplit("v", 1)[1]), 4)

    def test_price_terms_beat_trading_volume_while_volume_still_maps(self):
        # Round 1 finding (52796c22cc1e): 蛇口港成交价 MUST map to spot_price, NOT trading_volume!
        for subject, metric, expected_metric, expected_basis in (
            ("玉米现货", "蛇口港玉米成交价", "spot_price", "spot"),
            ("玉米现货", "蛇口港玉米成交价日变化", "spot_price", "spot"),
            ("生猪", "全国外三元均价", "spot_price", "spot"),
            ("沪铜主力", "结算价", "futures_settle", "futures_settle"),
            ("螺纹钢", "出厂价", "spot_price", "spot"),
            ("氧化铝", "市场价", "spot_price", "spot"),
            ("鸡蛋", "主产区报价", "spot_price", "spot"),
            ("沪铜", "期货成交价", "price", None),
        ):
            with self.subTest(metric=metric):
                norm = enrich_fact_normalization({"subject": subject, "metric": metric, "unit": "元/吨", "value": "2310"})
                self.assertEqual(norm["entity_domain"], "commodity")
                self.assertEqual((norm["canonical_metric"], norm["price_basis"]), (expected_metric, expected_basis))

        # Counterexamples: actual trading volume / turnover MUST still map to trading_volume.
        for subject, metric in (("玉米", "成交量"), ("沪铜", "日成交额"), ("螺纹钢", "现货成交量"), ("沪铜", "成交变化")):
            with self.subTest(vol=metric):
                norm = enrich_fact_normalization({"subject": subject, "metric": metric, "unit": "万手", "value": "12"})
                self.assertEqual(norm["canonical_metric"], "trading_volume")

    def test_corporate_epc_and_listed_company_blocked_from_commodity(self):
        # Round 1 P0 findings (00da1e57a721):
        # 1) EPC 合同价格65.5557亿元 must NEVER map to 氧化铝 / price.
        # 2) 金力永磁 H股回购总交易金额1562.19万港元 must NEVER map to 黄金.
        # 3) 紫金矿业 / 赤峰黄金 / 营业收入 / 净利润 / 中标金额 / 项目总投资 must stay equity & None product/metric.
        blocked = [
            dict(subject="EPC总承包合同", metric="预计合同价格", unit="亿元", value="65.5557",
                 statement="中国铝业几内亚氧化铝项目EPC总承包合同价格预计约为人民币65.5557亿元", products=["氧化铝"]),
            dict(subject="金力永磁", metric="总交易金额", unit="万港元", value="1562.19",
                 statement="金力永磁回购H股总交易金额约为1562.19万港元", products=["黄金"]),
            dict(subject="金力永磁", metric="价格", unit="元", value="20",
                 statement="金力永磁相关公告", products=["黄金"]),
            dict(subject="赤峰黄金", metric="营业收入", unit="亿元", value="45.2",
                 statement="赤峰黄金实现营业收入45.2亿元", products=["黄金"]),
            dict(subject="紫金矿业", metric="净利润", unit="亿元", value="120",
                 statement="紫金矿业归母净利润120亿元", products=["铜", "黄金"]),
            dict(subject="某工程项目", metric="中标金额", unit="亿元", value="12.5",
                 statement="中标氧化铝项目总投资12.5亿元", products=["氧化铝"]),
            dict(subject="某矿山项目", metric="项目总投资", unit="亿元", value="30",
                 statement="铜矿项目总投资30亿元", products=["铜"]),
        ]
        for rec in blocked:
            with self.subTest(subject=rec["subject"], metric=rec["metric"]):
                norm = enrich_fact_normalization(rec, report_products=rec.get("products"))
                self.assertEqual(norm["entity_domain"], "equity")
                self.assertIsNone(norm["canonical_product"])
                self.assertIsNone(norm["canonical_metric"])
                self.assertIsNone(norm["series_candidate_key"])

        # Counterexample: central bank gold reserve accumulation (我国央行购金 连续增持) is NOT equity!
        cb = enrich_fact_normalization(
            {"subject": "我国央行黄金储备", "metric": "连续增持时长", "unit": "个月", "value": "24",
             "statement": "我国央行连续24个月增持黄金储备"},
            report_products=["黄金"],
        )
        self.assertEqual(cb["entity_domain"], "commodity")
        self.assertEqual(cb["canonical_product"], "黄金")


class M12ContractValidatorTests(unittest.TestCase):
    def _proj_fact(self, row, matched_text=None):
        p = page(1, matched_text or row["quote"])
        return project_page_extraction({"facts": [row], "views": []}, p, "f" * 64)["facts"][0]

    def _proj_view(self, row, matched_text=None):
        p = page(1, matched_text or row["quote"])
        return project_page_extraction({"facts": [], "views": [row]}, p, "f" * 64)["views"][0]

    def test_parenthetical_inherited_units_accepted_and_naked_rejected(self):
        positives = [
            # Unit immediately AFTER closing paren (0677eee83864 P2):
            ("据CCF，截止11月16日，乙二醇华东主港库存16.0（-2.5）万吨", "-2.5", "-2.5", "万吨", "absolute_change"),
            ("库存240.5 (+1.2) 万吨", "+1.2", "1.2", "万吨", "absolute_change"),
            # Unit immediately BEFORE opening paren (927a25c49739 P2/P3):
            ("澳巴2753.7万吨（-227.9）", "-227.9", "-227.9", "万吨", "absolute_change"),
            ("青岛港PB粉648元/湿吨（-5）", "-5", "-5", "元/湿吨", "absolute_change"),
            ("普氏62%指数91.65美元（+0.60）", "+0.60", "0.60", "美元", "absolute_change"),
            # Percentage point parenthetical:
            ("开工率12.5%（-0.3pct）", "-0.3pct", "-0.3", "百分点", "rate_change"),
        ]
        for q, raw, val, unit, mtype in positives:
            with self.subTest(quote=q):
                res = self._proj_fact(_fact(q, raw_value_text=raw, value=val, unit=unit, measure_type=mtype))
                self.assertEqual(res["diagnostics"], [])

        # Short parenthetical quote with adjacent unit in the same bound sentence (927a25c49739 P5/P6):
        res_sent = self._proj_fact(
            _fact("（+31.94）", raw_value_text="31.94", value="31.94", unit="万吨", measure_type="absolute_change"),
            matched_text="45港16467.07万吨（+31.94），港口重新累库。",
        )
        self.assertEqual(res_sent["diagnostics"], [])

        # Counterexamples: truly missing unit OR wrong unit MUST still be rejected!
        for q, unit in (
            ("库存100（-2.5）", "万吨"),
            ("库存100吨（-2.5）", "万吨"),
            ("库存100万吨，某地变动（-2.5）", "万吨"),
        ):
            with self.subTest(neg=q):
                res = self._proj_fact(_fact(q, raw_value_text="-2.5", value="-2.5", unit=unit, measure_type="absolute_change"))
                self.assertIn("parenthetical_delta_missing_explicit_unit", res["diagnostics"])

    def test_bp_rate_change_and_qualified_frequency_metrics_vs_bare_counterexamples(self):
        # bp / BP / 基点 / 个基点 accepted cleanly as rate_change (and absolute_change+bp repaired to rate_change).
        for unit, mt, q, raw, val, ck in (
            ("bp", "rate_change", "美债收益率单日下行16bp", "16", "-16", "dod"),
            ("BP", "rate_change", "美债收益率单日下行16BP", "16", "-16", "dod"),
            ("基点", "rate_change", "美债收益率单日下行16基点", "16", "-16", "dod"),
            ("个基点", "absolute_change", "全周看，10年期累计回落13.7个基点", "13.7", "-13.7", "wow"),
        ):
            with self.subTest(unit=unit, mt=mt):
                res = self._proj_fact(_fact(
                    q, subject="美国10年期国债收益率", metric="周变化" if ck == "wow" else "单日变化",
                    raw_value_text=raw, value=val, unit=unit, measure_type=mt, comparison_kind=ck,
                ))
                self.assertEqual(res["measure_type"], "rate_change")
                self.assertEqual(res["diagnostics"], [])

        # 周变化 / 日变化 / 月变化 / 环比变化 ALLOWED when subject or quote names concrete underlying metric!
        for subj, metric, q, raw, val, unit, mt, ck in (
            ("LME铜库存", "周变化", "LME铜单周+4.83万吨", "+4.83", "4.83", "万吨", "absolute_change", "wow"),
            ("LME铜价", "周变化", "周回落3.4%", "3.4%", "-3.4", "%", "relative_change", "wow"),
            ("沪铜", "日变化", "沪铜基差较前一日+20元/吨", "+20", "20", "元/吨", "absolute_change", "dod"),
            ("铁矿石", "月变化", "铁矿石月度产量环比+5.2%", "+5.2%", "5.2", "%", "relative_change", "mom"),
            ("焦炭", "环比变化", "焦炭开工率周环比-1.2pct", "-1.2pct", "-1.2", "百分点", "rate_change", "wow"),
            ("铁矿石期货", "主力合约周涨跌幅", "主力周跌约0.7%至667.3元/吨", "0.7%", "-0.7", "%", "relative_change", "wow"),
        ):
            with self.subTest(subj=subj, metric=metric):
                res = self._proj_fact(_fact(
                    q, subject=subj, metric=metric, raw_value_text=raw, value=val, unit=unit,
                    measure_type=mt, comparison_kind=ck,
                ))
                self.assertEqual(res["diagnostics"], [])

        # Counterexamples: truly bare 环比 / 同比 OR 周变化/环比变化 with NO underlying metric MUST still fail!
        for subj, metric, q in (
            ("工业硅", "同比", "工业硅库存同比下降1.5%"),
            ("工业硅", "环比", "工业硅库存周环比下降1.5%"),
            ("工业硅", "周变化", "工业硅周跌1.5%"),
            ("工业硅", "环比变化", "工业硅周环比-1.5%"),
        ):
            with self.subTest(neg_metric=metric, neg_q=q):
                res = self._proj_fact(_fact(
                    q, subject=subj, metric=metric, raw_value_text="1.5%", value="-1.5", unit="%",
                    measure_type="relative_change", comparison_kind="yoy" if metric == "同比" else "wow",
                ))
                self.assertIn("invalid_bare_comparison_metric", res["diagnostics"])

    def test_risk_watch_footnote_support_resistance_and_hist_recap_loopholes_closed(self):
        # 1) Pure table/chart footnotes rejected in risk_watch & price_outlook.
        for q in ("注：LME铜库存中约62%位于美国仓库。", "资料来源：Wind，Mysteel", "数据来源：SMM", "备注：截至10月23日。"):
            with self.subTest(footnote=q):
                res = self._proj_view(view(stance_type="risk_watch", topic_slot="risk", price_direction=None, quote=q))
                self.assertIn("footnote_not_analyst_view", res["diagnostics"])

        # Block starts with 注： and quote is purely factual inside it -> rejected.
        res_fn_blk = self._proj_view(
            view(stance_type="risk_watch", topic_slot="inventory", price_direction=None, quote="LME铜库存中约62%位于美国仓库"),
            matched_text="注：COMEX库存折合72.4万公吨，LME铜库存中约62%位于美国仓库。",
        )
        self.assertIn("footnote_not_analyst_view", res_fn_blk["diagnostics"])

        # 2) Pure technical support/resistance-only quotes rejected in risk_watch & price_outlook!
        tech_q = "2701合约压力关注9800-10000，支撑关注9000附近；2703合约压力关注9500-9800，支撑关注9000附近。"
        for st in ("risk_watch", "price_outlook"):
            with self.subTest(st=st):
                res = self._proj_view(view(
                    stance_type=st,
                    topic_slot="risk" if st == "risk_watch" else "price",
                    price_direction=None if st == "risk_watch" else "range",
                    quote=tech_q,
                ))
                self.assertIn("technical_levels_only_not_view", res["diagnostics"])

        # Counterexample: support/resistance WITH explicit forward strategy action MUST be allowed!
        res_strat = self._proj_view(view(
            stance_type="trading_strategy", strategy_action="long",
            quote="建议在支撑2930附近逢低试多，上方压力看2990。",
        ))
        self.assertNotIn("technical_levels_only_not_view", res_strat["diagnostics"])

        # Counterexample: directional outlook mentioning 压力/支撑 without numeric levels MUST be allowed!
        res_dir = self._proj_view(view(
            stance_type="price_outlook", price_implication="bearish", price_direction="down",
            quote="盘面短线压力显现，继续向下寻找支撑。",
        ))
        self.assertNotIn("technical_levels_only_not_view", res_dir["diagnostics"])

        # 3) Pure historical weekly price recap in fundamental_driver + topic_slot="price" rejected!
        for q in ("本周贵金属价格小幅回暖", "铅、锌本周延续低位震荡走势", "镍价本周延续震荡走势"):
            with self.subTest(recap=q):
                res = self._proj_view(view(stance_type="fundamental_driver", topic_slot="price", price_direction="range", quote=q))
                self.assertIn("historical_price_recap_not_view", res["diagnostics"])

        # Counterexample: forward-looking driver MUST NOT be flagged as historical recap!
        res_fwd = self._proj_view(view(
            stance_type="fundamental_driver", topic_slot="price", price_direction="up",
            quote="8月下旬开始淘汰有加速迹象，对应明年下半年猪价预期向好。",
        ))
        self.assertNotIn("historical_price_recap_not_view", res_fwd["diagnostics"])


class M12RouterContinuationTableTests(unittest.TestCase):
    def test_qualitative_morning_brief_table_stays_inline_even_with_month_digits_and_inherits_p2_to_p3_to_p4(self):
        # Models 14498fd18b42: P2 has 7 raw cols (5 non-empty headers + 2 empty cols) and prose mentioning "12月"/"11月".
        # P3 continues with 5 cols and data first row; P4 continues with 7 raw cols and data first row.
        p2_rows = [
            [{"text": ""}, {"text": "图表 1：晨会汇总"}, {"text": ""}, {"text": ""}, {"text": ""}, {"text": ""}, {"text": ""}],
            [{"text": "板块及观点"}, {"text": ""}, {"text": "品种"}, {"text": "近期市场逻辑"}, {"text": "关注要点"}, {"text": "短期判断"}, {"text": ""}],
            [{"text": ""}, {"text": ""}, {"text": "黄金"}, {"text": "美国核心通胀高位运行，市场保持对12月联储加息计价"}, {"text": "美联储货币政策、地缘冲突走势"}, {"text": "震荡偏强"}, {"text": ""}],
            [{"text": "航运：11月开舱价不及旺季预期，12合约回吐升水"}, {"text": ""}, {"text": "集运欧线"}, {"text": "11月开舱不及宣涨高度，关注马士基开舱是否继续下行"}, {"text": "班轮公司运价调整"}, {"text": "震荡偏弱"}, {"text": ""}],
        ]
        p3_rows = [
            [{"text": ""}, {"text": ""}, {"text": ""}, {"text": "国内光伏政策变动；供应端超预期减产"}, {"text": ""}],
            [{"text": ""}, {"text": "多晶硅"}, {"text": "供应压力暂缓，多晶硅震荡运行"}, {"text": ""}, {"text": "震荡"}],
            [{"text": ""}, {"text": "豆粕"}, {"text": "低位买盘助推反弹，豆粕关注3200-3220元/吨表现"}, {"text": "南美天气"}, {"text": "震荡"}],
        ]
        p4_rows = [
            [{"text": ""}, {"text": ""}, {"text": ""}, {"text": "盘面计价现货价格下跌较为充分，成本端提供强支撑"}, {"text": ""}, {"text": ""}, {"text": ""}],
            [{"text": ""}, {"text": ""}, {"text": "原木"}, {"text": ""}, {"text": "外商发运量、CFR报价、国内库存"}, {"text": "震荡偏强"}, {"text": ""}],
        ]
        p4_numeric_rows = [
            [{"text": "品种"}, {"text": "现价"}, {"text": "日涨跌幅"}],
            [{"text": "沪深300期货"}, {"text": "3974.8"}, {"text": "0.94"}],
            [{"text": "上证50期货"}, {"text": "2723.6"}, {"text": "0.77"}],
        ]
        self.assertFalse(is_numeric_fact_table({"rows": p2_rows}))
        self.assertFalse(is_numeric_fact_table({"rows": p3_rows}))
        self.assertFalse(is_numeric_fact_table({"rows": p4_rows}))
        self.assertTrue(is_numeric_fact_table({"rows": p4_numeric_rows}))

        def _tbl_page(pno: int, tables: list[dict]):
            return {
                "page_number": pno,
                "text": f"第{pno}页晨会内容",
                "blocks": [{"id": f"p{pno}-b1", "bbox": BOX, "text": f"第{pno}页晨会内容"}],
                "tables": tables,
                "regions": [],
                "ocr": {"lines": []},
                "image_path": f"p{pno}.png",
            }

        prepared = {
            "sha256": "c" * 64,
            "page_count": 4,
            "pages": [
                _tbl_page(1, []),
                _tbl_page(2, [{"id": "p2-table0", "bbox": [0.05, 0.08, 0.95, 0.89], "rows": p2_rows}]),
                _tbl_page(3, [{"id": "p3-table0", "bbox": [0.05, 0.08, 0.95, 0.90], "rows": p3_rows}]),
                _tbl_page(4, [
                    {"id": "p4-table0", "bbox": [0.05, 0.08, 0.95, 0.14], "rows": p4_rows},
                    {"id": "p4-table1", "bbox": [0.05, 0.15, 0.95, 0.70], "rows": p4_numeric_rows},
                ]),
            ],
        }
        plan = route_document(prepared)
        by_pno = {t["page_number"]: t for t in plan["page_tasks"]}

        # P2 晨会汇总 stays in inline_view_tables (NOT numeric table_tasks)!
        self.assertEqual([t["table_id"] for t in plan["table_tasks"]], ["p4-table1"])
        self.assertEqual(len(by_pno[2]["inline_view_tables"]), 1)
        self.assertNotIn("inherited_headers", by_pno[2]["inline_view_tables"][0][0])

        # P3 inherits 5 compact headers cleanly aligned to its 5 columns!
        p3_hdr = by_pno[3]["inline_view_tables"][0][0]
        self.assertEqual(p3_hdr["row"], -1)
        self.assertEqual(p3_hdr["inherited_headers"], ["板块及观点", "品种", "近期市场逻辑", "关注要点", "短期判断"])
        self.assertEqual([c["text"] for c in p3_hdr["cells"]], ["板块及观点", "品种", "近期市场逻辑", "关注要点", "短期判断"])

        # P4 inherits the 7-column layout cleanly aligned to cols 0,2,3,4,5!
        p4_hdr = by_pno[4]["inline_view_tables"][0][0]
        self.assertEqual(p4_hdr["row"], -1)
        self.assertEqual(p4_hdr["inherited_headers"], ["板块及观点", "品种", "近期市场逻辑", "关注要点", "短期判断"])
        self.assertEqual(len(p4_hdr["cells"]), 7)
        self.assertEqual(p4_hdr["cells"][2]["text"], "品种")
        self.assertEqual(p4_hdr["cells"][5]["text"], "短期判断")

    def test_continuation_does_not_inherit_when_own_header_or_column_mismatch(self):
        p1_rows = [
            [{"text": "品种"}, {"text": "短期判断"}, {"text": "核心逻辑"}],
            [{"text": "铜"}, {"text": "震荡偏强"}, {"text": "库存去化"}],
        ]
        # Counterexample 1: P2 already has its own header row -> no inherited_headers prepended.
        p2_own_hdr = [
            [{"text": "品种"}, {"text": "短期判断"}, {"text": "核心逻辑"}],
            [{"text": "铝"}, {"text": "震荡"}, {"text": "供给平稳"}],
        ]
        # Counterexample 2: P3 has different column count (2 != 3) -> no inherited_headers prepended.
        p3_mismatch = [
            [{"text": "锌"}, {"text": "偏弱"}],
            [{"text": "铅"}, {"text": "震荡"}],
        ]
        pages = [
            {"page_number": 1, "text": "p1", "blocks": [{"id": "p1-b1", "bbox": BOX, "text": "p1"}],
             "tables": [{"id": "t1", "bbox": BOX, "rows": p1_rows}], "regions": [], "ocr": {"lines": []}, "image_path": "1.png"},
            {"page_number": 2, "text": "p2", "blocks": [{"id": "p2-b1", "bbox": BOX, "text": "p2"}],
             "tables": [{"id": "t2", "bbox": BOX, "rows": p2_own_hdr}], "regions": [], "ocr": {"lines": []}, "image_path": "2.png"},
            {"page_number": 3, "text": "p3", "blocks": [{"id": "p3-b1", "bbox": BOX, "text": "p3"}],
             "tables": [{"id": "t3", "bbox": BOX, "rows": p3_mismatch}], "regions": [], "ocr": {"lines": []}, "image_path": "3.png"},
        ]
        plan = route_document({"sha256": "b" * 64, "page_count": 3, "pages": pages})
        by_pno = {t["page_number"]: t for t in plan["page_tasks"]}
        self.assertNotIn("inherited_headers", by_pno[2]["inline_view_tables"][0][0])
        self.assertNotIn("inherited_headers", by_pno[3]["inline_view_tables"][0][0])


class M12PromptPolishTests(unittest.TestCase):
    def test_prompts_include_all_4_m12_rules(self):
        for prompt in (PAGE_EXTRACT_PROMPT, MULTI_PAGE_VIEWS_ONLY_PROMPT):
            self.assertIn("fundamental_driver", prompt)
            self.assertIn("risk_watch", prompt)
            self.assertIn("震荡偏弱", prompt)
            self.assertIn("双刃", prompt)
            self.assertIn("注：...", prompt)
        self.assertIn("由贴水150美元转为升水300美元", PAGE_EXTRACT_PROMPT)
        self.assertIn("生猪/鸡蛋/港口现货价", MULTI_PAGE_TEXT_EXTRACT_PROMPT)


if __name__ == "__main__":
    unittest.main()
