"""Tests for luna_digest_v2 read-only web server and API queries."""
from datetime import date, timedelta
import json
import threading
import unittest
from urllib.request import ProxyHandler, build_opener

from http.server import ThreadingHTTPServer

from agent.luna_digest_v2_labels import _parse_author_from_text
from agent.luna_digest_v2_web import (
    _apply_section_credit,
    DigestV2Handler,
    fetch_overview,
    fetch_report_detail,
    fetch_reports,
    group_views_by_product_date,
    resolve_view_product,
    ro_db,
)


class DigestV2WebTests(unittest.TestCase):
    def test_section_author_without_cert_does_not_inherit_report_cert(self):
        view = {"institution": "示例期货", "analyst_name": "报告作者", "analyst_cert": "F0000001",
                "author_display": "示例期货 · 报告作者",
                "section_byline_v1": {"name": "章节作者", "cert": None}}
        _apply_section_credit(view)
        self.assertEqual((view["analyst_name"], view["analyst_cert"], view["author_display"]),
                         ("章节作者", None, "示例期货 · 章节作者"))

    def test_author_signature_parser_and_conclusion_vs_driver_separation(self):
        self.assertEqual(
            _parse_author_from_text("申银万国期货研究所 陆甲明 （从业编号F3079531 投资咨询号Z0015919）", "", []),
            ("申银万国期货", "陆甲明", "F3079531/Z0015919"),
        )
        self.assertEqual(
            _parse_author_from_text("【冠通期货研究报告】", "冠通期货夏书文\n执业资格证书编号：F03094861/Z0020085", []),
            ("冠通期货", "夏书文", "F03094861/Z0020085"),
        )
        self.assertEqual(
            _parse_author_from_text("宝城期货螺纹钢早报", "姓名：涂伟华\n从业资格证号：F3060359\n投资咨询证号：Z0011688", []),
            ("宝城期货", "涂伟华", "F3060359/Z0011688"),
        )
        self.assertEqual(
            _parse_author_from_text(
                "研究员：李捷,CFA（原油沥青）\n期货从业资格号：F3031215\n研究员：潘馨天（工业硅多晶硅）\n期货从业资格号：F03157668",
                "",
                [],
                products=["工业硅"],
            ),
            (None, "潘馨天", "F03157668"),
        )
        # Regression: disclaimer phrase "均与国信期货及分析师无关" must NOT extract "无关" as person name!
        self.assertEqual(
            _parse_author_from_text("国信期货研究所", "均与国信期货及分析师无关。", []),
            ("国信期货", None, None),
        )
        self.assertEqual(
            _parse_author_from_text("——山金期货螺纹热卷周报\n曹有明\n从业资格号：F3038998\n交易咨询号：Z0013162", "", []),
            ("山金期货", "曹有明", "F3038998/Z0013162"),
        )
        self.assertEqual(
            _parse_author_from_text("长江期货股份有限公司\n姜玉龙 执业编号：F3022468 投资咨询号：Z0013681", "", []),
            ("长江期货", "姜玉龙", "F3022468/Z0013681"),
        )
        self.assertEqual(
            _parse_author_from_text("华龙期货\n黑色板块研究员：魏云\n期货从业资格证号：F3024460", "", []),
            ("华龙期货", "魏云", "F3024460"),
        )
        self.assertEqual(
            _parse_author_from_text(
                "华创期货",
                "交易咨询业务资格：渝证监许可（2017）1号\n\n本期分析研究员\n\n陈长宏\n\n 期货交易咨询号：Z0017587",
                [],
            ),
            ("华创期货", "陈长宏", "Z0017587"),
        )
        self.assertEqual(
            _parse_author_from_text(
                "如引用、刊发，需注明出处为宏源期货。研究所 白净  ：期货从业资格\n号F03097282   投资咨询号 Z0018999",
                "",
                [],
            ),
            ("宏源期货", "白净", "F03097282/Z0018999"),
        )
        self.assertEqual(
            _parse_author_from_text("南华期货锡产业周报\n傅小燕 （投资咨询证号：Z0002675）\n研究助理 林嘉玮 (从业资格证号：F03145451)", "", []),
            ("南华期货", "傅小燕", "Z0002675"),
        )
        self.assertEqual(
            _parse_author_from_text("从业资格号：F03130746\n交易咨询号：Z0024134\n刘显杰（有色金属组）", "五矿期货微服务公众号", []),
            ("五矿期货", "刘显杰", "F03130746/Z0024134"),
        )
        self.assertEqual(
            _parse_author_from_text("银河期货", "", ["研究员：\n袁正\nF03151476\nZ0023508"]),
            ("银河期货", "袁正", "F03151476/Z0023508"),
        )
        self.assertEqual(
            _parse_author_from_text("信达期货有限公司\n刘熙—黑色研究员\n从业资格证号：F3005649\n投资咨询证号：Z0012171", "", []),
            ("信达期货", "刘熙", "F3005649/Z0012171"),
        )
        self.assertEqual(
            _parse_author_from_text("山金期货黑色板块日报", "作者：曹有明\n期货从业资格证号：F3038998\n交易咨询从业资格证号：Z0013162", []),
            ("山金期货", "曹有明", "F3038998/Z0013162"),
        )
        # Generic sector aliases collapse cleanly on single-product and dual-product steel reports.
        self.assertEqual(resolve_view_product({"target_product": "黑色系", "products": ["螺纹钢"]}), "螺纹钢")
        self.assertEqual(resolve_view_product({"target_product": "有色金属", "products": ["锡"]}), "有色金属")
        self.assertEqual(resolve_view_product({"target_product": "硅锰", "products": ["锰硅"]}), "锰硅")
        self.assertEqual(resolve_view_product({"target_product": "黑色板块", "products": ["热轧卷板", "螺纹钢"]}), "钢材")
        # Short-term bearish conclusion takes priority over medium-term range in bucket net_stance.
        st_vs_mt = group_views_by_product_date([
            {
                "item_id": "st1", "pdf_sha256": "9" * 64, "report_date": "2026-11-12",
                "target_product": "螺纹钢", "products": ["螺纹钢"], "stance_type": "price_outlook",
                "horizon_bucket": "short_term", "price_implication": "bearish", "review_status": "verified",
                "attribution_kind": "author", "statement": "短期震荡偏弱",
            },
            {
                "item_id": "mt1", "pdf_sha256": "9" * 64, "report_date": "2026-11-12",
                "target_product": "螺纹钢", "products": ["螺纹钢"], "stance_type": "price_outlook",
                "horizon_bucket": "medium_term", "price_implication": "range", "review_status": "verified",
                "attribution_kind": "author", "statement": "中期震荡",
            },
        ])
        self.assertEqual(st_vs_mt["buckets"][0]["net_stance"], "bearish")

        # Descriptive drivers must NEVER flip or substitute for Final Conclusion.
        grouped = group_views_by_product_date([
            {
                "item_id": "d1",
                "pdf_sha256": "e" * 64,
                "report_date": "2026-11-13",
                "target_product": "螺纹钢",
                "products": ["螺纹钢"],
                "publishers": ["冠通期货"],
                "stance_type": "fundamental_driver",
                "topic_slot": "inventory",
                "price_implication": "bullish",
                "conviction": "moderate",
                "attribution_kind": "author",
                "review_status": "verified",
                "statement": "库存去化",
            },
            {
                "item_id": "d2",
                "pdf_sha256": "e" * 64,
                "report_date": "2026-11-13",
                "target_product": "螺纹钢",
                "products": ["螺纹钢"],
                "publishers": ["冠通期货"],
                "stance_type": "fundamental_driver",
                "topic_slot": "demand",
                "price_implication": "bearish",
                "conviction": "moderate",
                "attribution_kind": "author",
                "review_status": "verified",
                "statement": "内需偏弱",
            },
        ])
        b = grouped["buckets"][0]
        self.assertEqual(b["net_stance"], "descriptive_only")
        self.assertIsNone(b["quant"]["conclusion_score"])
        self.assertEqual(b["quant"]["n_actionable"], 0)
        self.assertEqual(b["quant"]["bull_drivers"], 1)
        self.assertEqual(b["quant"]["bear_drivers"], 1)
        self.assertTrue(b["quant"]["has_two_sided_drivers"])
        self.assertEqual(b["items"][0]["signal_eligibility"], "descriptive_driver")

        spread_g = group_views_by_product_date([{
            "item_id": "s1",
            "pdf_sha256": "f" * 64,
            "report_date": "2026-10-30",
            "target_product": "玻璃",
            "products": ["玻璃"],
            "stance_type": "trading_strategy",
            "strategy_action": "spread",
            "price_implication": "two_sided",
            "review_status": "verified",
            "statement": "多玻璃空纯碱",
        }])
        self.assertEqual(spread_g["buckets"][0]["net_stance"], "mixed")

        # A report tag alone cannot attach an unscoped P2 summary to the P1 rebar contract.
        rb1117 = group_views_by_product_date([
            {
                "item_id": "rb-p1-range",
                "pdf_sha256": "1" * 64,
                "report_date": "2026-11-17",
                "page_number": 1,
                "target_product": "螺纹钢",
                "products": ["螺纹钢"],
                "stance_type": "price_outlook",
                "topic_slot": "price",
                "price_implication": "range",
                "horizon_bucket": "unspecified",
                "attribution_kind": "author",
                "review_status": "verified",
                "statement": "下方支撑约2930，上方压力约2990。",
                "quote": "下方支撑2930 附近，上方压力2990 附近",
                "template_statement": "【价格判断 · 震荡】螺纹钢：下方支撑约2930，上方压力约2990。",
            },
            {
                "item_id": "rb-p2-summary",
                "pdf_sha256": "1" * 64,
                "report_date": "2026-11-17",
                "page_number": 2,
                "target_product": "macro_or_sector",
                "products": ["螺纹钢"],
                "stance_type": "price_outlook",
                "topic_slot": "price",
                "price_implication": "bearish",
                "horizon_bucket": "short_term",
                "conviction": "moderate",
                "attribution_kind": "author",
                "review_status": "verified",
                "statement": "供需双弱，短期预计震荡偏弱运行。",
                "quote": "短期震荡偏弱运行",
                "template_statement": "【短期 · 价格判断 · 偏空】macro_or_sector：供需双弱，短期预计震荡偏弱运行。",
            },
        ])
        self.assertEqual(rb1117["summary"]["product_count"], 1)
        rb_bucket = rb1117["buckets"][0]
        self.assertEqual(rb_bucket["product"], "螺纹钢")
        self.assertEqual(rb_bucket["net_stance"], "descriptive_only")
        self.assertIsNone(rb_bucket["quant"]["conclusion_score"])
        self.assertEqual([item["item_id"] for item in rb_bucket["items"]], ["rb-p1-range"])
        items_by_id = {x["item_id"]: x for x in rb_bucket["items"]}
        self.assertEqual(items_by_id["rb-p1-range"]["view_role"], "technical_level")
        self.assertEqual(items_by_id["rb-p1-range"]["signal_eligibility"], "technical_range_not_conclusion")

        # Real-report regressions from 锡 18-PDF audit:
        # 1) 2026-11-15: P32 A-share stock recap must NOT hijack P2 区间震荡 conclusion on a 34-page weekly.
        sn1115 = group_views_by_product_date([
            {
                "item_id": "sn-p2", "pdf_sha256": "2" * 64, "report_date": "2026-11-15",
                "page_number": 2, "page_count": 34, "target_product": "锡", "products": ["锡"],
                "stance_type": "price_outlook", "topic_slot": "price", "price_implication": "range",
                "horizon_bucket": "unspecified", "attribution_kind": "author", "review_status": "verified",
                "statement": "报告判断宏观波动有限时，锡价更多回归基本面定价，区间震荡。",
            },
            {
                "item_id": "sn-p32-equity", "pdf_sha256": "2" * 64, "report_date": "2026-11-15",
                "page_number": 32, "page_count": 34, "target_product": "锡", "products": ["锡"],
                "stance_type": "price_outlook", "topic_slot": "price", "price_implication": "bearish",
                "horizon_bucket": "short_term", "attribution_kind": "author", "review_status": "verified",
                "statement": "本周A股相关上市公司股价小幅下跌。",
            },
        ])
        self.assertEqual(sn1115["buckets"][0]["net_stance"], "range")
        self.assertIn("区间震荡", sn1115["buckets"][0]["headline"])
        sn15_map = {x["item_id"]: x for x in sn1115["buckets"][0]["items"]}
        self.assertEqual(sn15_map["sn-p32-equity"]["view_role"], "historical_recap")
        self.assertEqual(sn15_map["sn-p32-equity"]["signal_eligibility"], "historical_recap_not_conclusion")

        # 2) 2026-11-08: basis_spread outlook & conditional trading-volume outlook must NOT flip unconditional 预计下周沪锡震荡偏弱.
        sn1108 = group_views_by_product_date([
            {
                "item_id": "sn-p2-bear", "pdf_sha256": "3" * 64, "report_date": "2026-11-08",
                "page_number": 2, "page_count": 8, "target_product": "锡", "products": ["锡"],
                "stance_type": "price_outlook", "topic_slot": "price", "price_implication": "bearish",
                "horizon_bucket": "short_term", "attribution_kind": "author", "review_status": "verified",
                "statement": "预计下周沪锡震荡偏弱。",
            },
            {
                "item_id": "sn-p3-spread", "pdf_sha256": "3" * 64, "report_date": "2026-11-08",
                "page_number": 3, "page_count": 8, "target_product": "沪锡", "products": ["锡"],
                "stance_type": "price_outlook", "topic_slot": "basis_spread", "price_implication": "bullish",
                "horizon_bucket": "short_term", "attribution_kind": "author", "review_status": "verified",
                "statement": "预计短期现货升水和近月价差维持偏强。",
            },
            {
                "item_id": "sn-p20-cond", "pdf_sha256": "4" * 64, "report_date": "2026-11-08",
                "page_number": 20, "page_count": 35, "target_product": "锡", "products": ["锡"],
                "stance_type": "price_outlook", "topic_slot": "price", "price_implication": "bullish",
                "horizon_bucket": "short_term", "condition_text": "若锡价近期出现企稳迹象",
                "attribution_kind": "author", "review_status": "verified",
                "statement": "若锡价近期出现企稳迹象，预计成交仍有释放空间。",
            },
        ])
        self.assertEqual(sn1108["buckets"][0]["net_stance"], "bearish")
        self.assertIn("预计下周沪锡震荡偏弱", sn1108["buckets"][0]["headline"])
        sn08_map = {x["item_id"]: x for x in sn1108["buckets"][0]["items"]}
        self.assertEqual(sn08_map["sn-p3-spread"]["view_role"], "fundamental_driver")

        # 3) Single-report single-horizon deduplication (1 report = 1 vote):
        # Report A repeats bearish conclusion on P1 & P6 (2x same horizon); Report B says bullish once -> equal-weight mean must be 0.0 (not -0.33)!
        dedup_g = group_views_by_product_date([
            {
                "item_id": "dup-a1", "pdf_sha256": "a1" * 32, "report_date": "2026-11-18",
                "page_number": 1, "page_count": 8, "target_product": "螺纹钢", "products": ["螺纹钢"],
                "stance_type": "price_outlook", "topic_slot": "price", "price_implication": "bearish",
                "horizon_bucket": "short_term", "attribution_kind": "author", "review_status": "verified",
                "statement": "预计短期钢价继续承压下行。",
            },
            {
                "item_id": "dup-a2", "pdf_sha256": "a1" * 32, "report_date": "2026-11-18",
                "page_number": 6, "page_count": 8, "target_product": "螺纹钢", "products": ["螺纹钢"],
                "stance_type": "price_outlook", "topic_slot": "price", "price_implication": "bearish",
                "horizon_bucket": "short_term", "attribution_kind": "author", "review_status": "verified",
                "statement": "预计短期螺纹钢价格承压下行。",
            },
            {
                "item_id": "dup-b1", "pdf_sha256": "b2" * 32, "report_date": "2026-11-18",
                "page_number": 1, "page_count": 2, "target_product": "螺纹钢", "products": ["螺纹钢"],
                "stance_type": "price_outlook", "topic_slot": "price", "price_implication": "bullish",
                "horizon_bucket": "short_term", "attribution_kind": "author", "review_status": "verified",
                "statement": "预计短期反弹偏强。",
            },
        ])
        db = dedup_g["buckets"][0]
        self.assertEqual(db["quant"]["n_raw_conclusions"], 3)
        self.assertEqual(db["quant"]["n_conclusions"], 2)
        self.assertEqual(db["quant"]["n_dup_collapsed"], 1)
        self.assertEqual(db["quant"]["conclusion_score"], 0.0)
        self.assertEqual(len(db["quant"]["report_events"]), 2)
        self.assertIn("螺纹钢", dedup_g["factor_series"])
        self.assertEqual(len(dedup_g["factor_series"]["螺纹钢"]), 1)

        # 4) PDF date metadata, cover date, and publish date resolution
        from agent.luna_digest_v2_labels import _parse_cover_report_date, _parse_pdf_date_str, resolve_publish_date
        self.assertEqual(_parse_pdf_date_str("D:20261117224408+08'00'"), "2026-11-17T22:44:08+08:00")
        self.assertEqual(
            _parse_cover_report_date("证监许可[2011]1428号\n钢材日报\n2026年11月17日", "2026-11-18"),
            "2026-11-17",
        )
        self.assertEqual(resolve_publish_date("2026-11-17", "2026-11-17T22:44:08+08:00", "2026-11-18"), ("2026-11-17", "doc_report_date"))
        self.assertEqual(resolve_publish_date(None, "2026-11-17T22:44:08+08:00", "2026-11-18"), ("2026-11-17", "pdf_created_date"))
        self.assertEqual(resolve_publish_date("2026-10-23", "2026-10-23T18:00:00+08:00", "2026-11-09"), ("2026-10-23", "doc_report_date"))
    def test_product_date_grouping_and_synonym_resolution(self):
        self.assertEqual(resolve_view_product({"target_product": "热卷", "products": ["热轧卷板"]}), "热轧卷板")
        self.assertEqual(
            resolve_view_product({"target_product": None, "products": ["铜", "铝"], "subject": "铜价", "statement": "短期铜价增仓下行"}),
            "铜",
        )
        self.assertEqual(
            resolve_view_product({"target_product": None, "products": ["玻璃", "纯碱"], "subject": "纯碱库存", "statement": "去库停滞"}),
            "纯碱",
        )
        grouped = group_views_by_product_date([
            {
                "item_id": "v1",
                "pdf_sha256": "a" * 64,
                "report_date": "2026-11-18",
                "target_product": "热卷",
                "products": ["热轧卷板"],
                "publishers": ["建信期货"],
                "price_implication": "bearish",
                "stance_type": "price_outlook",
                "review_status": "verified",
                "statement": "热卷短期偏弱震荡",
                "template_statement": "【短期 · 价格判断 · 偏空】热轧卷板：偏弱震荡。",
            },
            {
                "item_id": "v2",
                "pdf_sha256": "b" * 64,
                "report_date": "2026-11-18",
                "target_product": None,
                "products": ["铜", "铝"],
                "publishers": ["永安期货"],
                "price_direction": "up",
                "topic_slot": "price",
                "review_status": "verified",
                "subject": "铝价",
                "statement": "铝价维持强势",
            },
            {
                "item_id": "v3",
                "pdf_sha256": "c" * 64,
                "report_date": "2026-11-17",
                "target_product": "工业硅",
                "products": ["工业硅"],
                "publishers": ["建信期货"],
                "price_implication": "range",
                "stance_type": "price_outlook",
                "topic_slot": "price",
                "review_status": "verified",
                "statement": "预计短期区间震荡",
                "template_statement": "【短期 · 价格判断 · 震荡】工业硅：预计短期区间震荡。",
            },
            {
                "item_id": "v4",
                "pdf_sha256": "c" * 64,
                "report_date": "2026-11-17",
                "target_product": "工业硅",
                "products": ["工业硅"],
                "publishers": ["建信期货"],
                "price_implication": "bearish",
                "stance_type": "risk_watch",
                "topic_slot": "risk",
                "review_status": "verified",
                "statement": "关注成本下调风险",
                "template_statement": "【风险关注 · 偏空】工业硅：关注成本下调风险。",
            },
        ])
        self.assertEqual(grouped["summary"]["product_count"], 3)
        self.assertEqual(grouped["summary"]["bucket_count"], 3)
        self.assertEqual(grouped["dates"], ["2026-11-18", "2026-11-17"])
        bucket_map = {(b["product"], b["report_date"]): b for b in grouped["buckets"]}
        self.assertEqual(bucket_map[("热轧卷板", "2026-11-18")]["net_stance"], "bearish")
        self.assertEqual(bucket_map[("铝", "2026-11-18")]["net_stance"], "bullish")
        self.assertEqual(bucket_map[("工业硅", "2026-11-17")]["net_stance"], "range")
        # Gao quantitative factor labels: rating_mean, actionable gate, quant_slot
        rb_b = bucket_map[("热轧卷板", "2026-11-18")]
        self.assertEqual(rb_b["quant"]["rating_mean"], -1.0)
        si_b = bucket_map[("工业硅", "2026-11-17")]
        self.assertEqual(si_b["quant"]["n_actionable"], 0)  # missing attribution_kind='author' + risk item blocked
        si_items = {it["item_id"]: it for it in si_b["items"]}
        self.assertEqual(si_items["v3"]["view_score"], 0.0)
        self.assertEqual(si_items["v4"]["quant_slot"], "risk")
        self.assertEqual(si_items["v4"]["signal_eligibility"], "third_party_cited")
    def test_read_only_db_queries_and_live_http_endpoints(self):
        with ro_db() as con:
            ov = fetch_overview(con)
            reports = fetch_reports(con, {"sort": "date_desc"})
            first_sha = None
            if ov["stats"]["runs"]:
                self.assertTrue(reports)
                first_sha = reports[0]["pdf_sha256"]
                detail = fetch_report_detail(con, first_sha)
                self.assertEqual(detail["run"]["pdf_sha256"], first_sha)
                self.assertGreaterEqual(len(detail["page_texts"]), 1)
            else:
                self.assertEqual(reports, [])

        server = ThreadingHTTPServer(("127.0.0.1", 0), DigestV2Handler)
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        opener = build_opener(ProxyHandler({}))
        try:
            with opener.open(f"http://127.0.0.1:{port}/") as resp:
                self.assertEqual(resp.status, 200)
                html = resp.read().decode("utf-8")
                self.assertIn("研报抽取预览台", html)
            with opener.open(f"http://127.0.0.1:{port}/api/v2/overview") as resp:
                self.assertEqual(resp.status, 200)
                data = json.loads(resp.read().decode("utf-8"))
                self.assertIn("stats", data)
            if first_sha:
                with opener.open(f"http://127.0.0.1:{port}/api/v2/report?sha={first_sha}") as resp:
                    self.assertEqual(resp.status, 200)
                    rep = json.loads(resp.read().decode("utf-8"))
                    self.assertIn("facts", rep)
                    self.assertIn("views", rep)
                with opener.open(f"http://127.0.0.1:{port}/api/v2/page-image?sha={first_sha}&page=1") as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertTrue(resp.read().startswith(b"\x89PNG"))
                with opener.open(f"http://127.0.0.1:{port}/api/v2/crop-image?sha={first_sha}&page=1&bbox=0.1,0.1,0.5,0.3") as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertTrue(resp.read().startswith(b"\x89PNG"))
            with opener.open(f"http://127.0.0.1:{port}/api/v2/product-matrix") as resp:
                self.assertEqual(resp.status, 200)
                mat = json.loads(resp.read().decode("utf-8"))
                self.assertIn("views", mat)
                self.assertIn("buckets", mat)
                self.assertIn("products", mat)
                self.assertIn("dates", mat)
                self.assertEqual(len(mat["views"]), mat["summary"]["total_views"])
                # A request without any filter covers recent days only and says so.
                window = mat["window"]
                self.assertTrue(window["defaulted"])
                self.assertEqual(
                    resp.headers["X-Digest-Default-Window"], f"{window['date_from']}/{window['date_to']}")
                self.assertTrue(mat["buckets"])
                self.assertEqual(date.fromisoformat(window["date_to"]) - date.fromisoformat(window["date_from"]), timedelta(days=6))
            span = f"date_from={window['date_from']}&date_to={window['date_to']}"
            with opener.open(f"http://127.0.0.1:{port}/api/v2/product-matrix?{span}") as resp:
                explicit = json.loads(resp.read().decode("utf-8"))
                self.assertNotIn("window", explicit)
                self.assertIsNone(resp.headers["X-Digest-Default-Window"])
                self.assertEqual(explicit["summary"], mat["summary"])
                if mat["buckets"]:
                    b0 = mat["buckets"][0]
                    self.assertIn("product", b0)
                    self.assertIn("report_date", b0)
                    self.assertIn("net_stance", b0)
                    self.assertIn("quant", b0)
                    self.assertIn("coverage", b0)
                    self.assertIn("catalog_total", b0["coverage"])
                    self.assertIn("processed_count", b0["coverage"])
                    self.assertIn("institution_count", b0["coverage"])
                    self.assertIn("items", b0)
                if mat["products"]:
                    self.assertIn("coverage", mat["products"][0])
            with opener.open(f"http://127.0.0.1:{port}/api/v2/subjective-export?format=daily_csv") as resp:
                self.assertEqual(resp.status, 200)
                csv_txt = resp.read().decode("utf-8-sig")
                hdr = csv_txt.splitlines()[0]
                self.assertIn("conclusion_score", hdr)
                self.assertIn("driver_balance_score", hdr)
                self.assertIn("authors", hdr)
            with opener.open(f"http://127.0.0.1:{port}/api/v2/subjective-export?format=events_csv") as resp:
                self.assertEqual(resp.status, 200)
                self.assertIn(window["date_to"], resp.headers["Content-Disposition"])
                ev_txt = resp.read().decode("utf-8-sig")
                ev_hdr = ev_txt.splitlines()[0]
                self.assertIn("signal_eligibility", ev_hdr)
                self.assertIn("analyst_name", ev_hdr)
                self.assertIn("view_role", ev_hdr)
            # Protobuf binary endpoints + cross-language Node.js PbCodec verification
            from agent import digest_v2_pb2 as pb
            import subprocess

            with opener.open(f"http://127.0.0.1:{port}/api/v2/schema.proto") as resp:
                self.assertEqual(resp.status, 200)
                self.assertIn('syntax = "proto3";', resp.read().decode("utf-8"))
            with opener.open(f"http://127.0.0.1:{port}/api/v2/overview.pb") as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.headers.get("Content-Type"), "application/x-protobuf")
                ov_bytes = resp.read()
                ov_pb = pb.OverviewResponse()
                ov_pb.ParseFromString(ov_bytes)
                self.assertGreaterEqual(ov_pb.stats.runs, data["stats"]["runs"])
            with opener.open(f"http://127.0.0.1:{port}/api/v2/product-matrix.pb?slim=1&lite=1") as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.headers.get("Content-Type"), "application/x-protobuf")
                mat_bytes = resp.read()
                mat_pb = pb.ProductMatrixResponse()
                mat_pb.ParseFromString(mat_bytes)
                self.assertGreaterEqual(mat_pb.summary.total_views, mat["summary"]["total_views"])
                self.assertGreaterEqual(len(mat_pb.buckets), len(mat["buckets"]))
                # Verify browser/Node PbCodec decodes the exact Python-encoded PB bytes faithfully
                js_check = subprocess.run(
                    [
                        "node",
                        "-e",
                        "const fs=require('fs'),c=require('./frontend/digest_v2/pb_codec.js');"
                        "const d=c.decodeProductMatrix(fs.readFileSync(0));"
                        "console.log(JSON.stringify({total:d.summary.total_views,buckets:d.buckets.length,prods:d.products.length,has_rb:Boolean(d.factor_series['螺纹钢']),rb_len:(d.factor_series['螺纹钢']||[]).length}));",
                    ],
                    input=mat_bytes,
                    capture_output=True,
                    check=True,
                )
                decoded = json.loads(js_check.stdout.decode("utf-8"))
                self.assertEqual(decoded["total"], mat_pb.summary.total_views)
                self.assertEqual(decoded["buckets"], len(mat_pb.buckets))
                self.assertEqual(decoded["prods"], len(mat_pb.products))
            with opener.open(f"http://127.0.0.1:{port}/api/v2/reports.pb?sort=date_desc") as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.headers.get("Content-Type"), "application/x-protobuf")
                rep_list_pb = pb.ReportsListResponse()
                rep_list_pb.ParseFromString(resp.read())
                self.assertEqual(bool(rep_list_pb.reports), bool(first_sha))
            if first_sha:
                with opener.open(f"http://127.0.0.1:{port}/api/v2/report.pb?sha={first_sha}") as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertEqual(resp.headers.get("Content-Type"), "application/x-protobuf")
                    rep_det_pb = pb.ReportDetailResponse()
                    rep_det_pb.ParseFromString(resp.read())
                    self.assertEqual(rep_det_pb.run.pdf_sha256, first_sha)
            with opener.open(f"http://127.0.0.1:{port}/nhci") as resp:
                self.assertEqual(resp.status, 200)
                self.assertIn("南华商品指数", resp.read().decode("utf-8"))
            with opener.open(f"http://127.0.0.1:{port}/api/v2/nhci-backtest?window=20") as resp:
                self.assertEqual(resp.status, 200)
                bt = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(bt["index_meta"]["constituent_count"], 20)
                self.assertAlmostEqual(bt["index_meta"]["weight_sum"], 1.0, places=4)
                self.assertEqual(bt["window"]["actual_days"], 20)
                self.assertEqual(len(bt["daily"]), 20)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
