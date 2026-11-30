"""M11 Track 2 regressions: fact normalization, strict Point-in-Time, 1-institution-1-vote, recovery & NHCI deadband."""
from __future__ import annotations

from decimal import Decimal, localcontext
import unittest
from unittest.mock import patch

from agent.luna_digest_v2_fact_norm import NORM_FIELDS, NORM_VERSION, enrich_fact_normalization
from agent.luna_digest_v2_labels import (
    PRODUCT_CATALOG,
    _build_cert_to_institution_map,
    _parse_author_from_text,
    _parse_cover_report_date,
    aggregate_bucket_quant_metrics,
    compute_effective_trading_day,
    enrich_view_labels,
    expand_compound_view_rows,
    resolve_institution_from_cert,
    resolve_view_product,
)
from agent.luna_digest_v2_web import group_views_by_product_date
from agent.nhci_backtest import ACTIVE_NEUTRAL_DEADBAND, compute_nhci_backtest, load_nhci_weights


class M11FactNormalizationTests(unittest.TestCase):
    def normalize(self, **overrides):
        row = dict(
            subject="黄金", metric="收盘价", statement="", value="615.5",
            unit="元/克", measure_type="level",
        )
        row.update(overrides)
        out = enrich_fact_normalization(row)
        self.assertEqual(tuple(out), NORM_FIELDS)
        self.assertEqual(out["norm_rule_version"], NORM_VERSION)
        return out

    def test_new_commodity_units_exact_decimal_no_fx_guessing(self):
        cases = (
            ("615.5", "元/克", "615.5", "CNY/g"),
            ("15.25", "元/公斤", "15250", "CNY/t"),
            ("7.85", "元/千克", "7850", "CNY/t"),
            ("105.4", "万桶/日", "1054000", "bbl/d"),
            ("250000", "桶/日", "250000", "bbl/d"),
            ("2650.5", "美元/盎司", "2650.5", "USD/oz"),
            ("425.75", "美分/磅", "425.75", "USc/lb"),
            ("1120", "元/立方米", "1120", "CNY/m3"),
            ("9450.25", "美元/吨", "9450.25", "USD/t"),
            ("102.5", "美元/干吨", "102.5", "USD/dmt"),
            ("785", "元/湿吨", "785", "CNY/wmt"),
            ("231.87", "万吨/日", "2318700", "t/d"),
            ("1.2", "亿吨", "120000000", "t"),
            ("4500", "张", "4500", "sheets"),
            ("12.5", "万重箱", "125000", "weight_box"),
            ("15", "个基点", "15", "bp"),
        )
        for value, unit, expected_val, expected_unit in cases:
            with self.subTest(value=value, unit=unit):
                out = self.normalize(value=value, unit=unit)
                self.assertEqual((out["value_std"], out["unit_std"]), (expected_val, expected_unit))
        # Exact Decimal preservation under low context precision (no float / FX rounding).
        with localcontext() as ctx:
            ctx.prec = 3
            out = self.normalize(value="1234567890.12345", unit="元/公斤")
        self.assertEqual(Decimal(out["value_std"]), Decimal("1234567890123.45"))
        self.assertEqual(out["unit_std"], "CNY/t")
        # Round 0 Finding #16: 247家钢厂日均铁水 with 万吨 preserves daily-rate unit t/d.
        hot_metal = self.normalize(
            subject="247家钢厂日均铁水", metric="产量", value="231.87", unit="万吨", products=["铁矿石"],
        )
        self.assertEqual((hot_metal["value_std"], hot_metal["unit_std"]), ("2318700", "t/d"))

    def test_joint_subject_metric_resolution_and_equity_macro_isolation(self):
        joint_cases = (
            ("中国原油表观消费", "同比变化", "apparent_demand", None),
            ("沪铜社会库存", "周变化", "inventory", None),
            ("螺纹钢", "库存", "inventory", None),
            ("电解铝", "产量", "production", None),
            ("沪铜主力", "收盘价", "futures_close", "futures_close"),
            ("沪铜主力", "涨跌幅", "price_change", None),
            ("沪铜现货", "升贴水", "basis_spread", "basis"),
            ("螺纹钢", "基差", "basis_spread", "basis"),
            ("烧碱", "开工率", "operating_rate", None),
            ("螺纹钢", "利润", "profit_margin", None),
            ("沪铜", "进口利润", "import_profit_or_parity", "import_profit_or_parity"),
            ("豆粕", "持仓量", "open_interest", None),
            ("豆粕", "成交量", "trading_volume", None),
            ("沪铜主力收盘价", "涨跌幅", "futures_close", "futures_close"),
        )
        for subject, metric, expected_metric, expected_basis in joint_cases:
            with self.subTest(subject=subject, metric=metric):
                out = self.normalize(subject=subject, metric=metric, unit="元/吨", value="100")
                self.assertEqual(out["entity_domain"], "commodity")
                self.assertEqual((out["canonical_metric"], out["price_basis"]), (expected_metric, expected_basis))

        # Counterexamples: equity & macro rows must NEVER receive commodity canonical_metric or canonical_product.
        for subject, metric, unit, expected_domain in (
            ("铜陵有色", "涨跌幅", "%", "equity"),
            ("工业硅板块A股", "涨跌幅", "%", "equity"),
            ("紫金矿业", "净利润", "元/股", "equity"),
            ("美元指数", "涨跌幅", "%", "macro"),
            ("美国非农就业", "同比变化", "%", "macro"),
            ("TF2612", "收盘价", "点", "macro"),
            ("国债期货", "涨跌幅", "%", "macro"),
        ):
            with self.subTest(counter=subject, metric=metric):
                # Force equity marker for stock pick where unit isn't 元/股
                subj = f"{subject}股价" if subject == "铜陵有色" else subject
                out = self.normalize(subject=subj, metric=metric, unit=unit, products=["铜", "股指期货"])
                self.assertEqual(out["entity_domain"], expected_domain)
                self.assertIsNone(out["canonical_metric"])
                self.assertIsNone(out["canonical_product"])

    def test_no_blind_fallback_for_non_catalog_minerals_and_companies(self):
        # Round 0 Finding #1 (00da1e57a721): report_products=["黄金"] must NOT hijack 氢氧化锂/钴/稀土/个股.
        for subject, stmt in (
            ("氢氧化锂", "氢氧化锂价格7.1万元/吨"),
            ("金属钴", "国内电解钴价格回升"),
            ("氧化镨钕", "稀土现货报价平稳"),
            ("赣锋锂业", "公司发布产能公告"),
        ):
            with self.subTest(subject=subject):
                out = self.normalize(subject=subject, metric="价格", statement=stmt, unit="万元/吨", value="7.1", products=["黄金"])
                self.assertIsNone(out["canonical_product"])


class M11PointInTimeAndLabelsTests(unittest.TestCase):
    def test_cover_report_date_skips_weekly_coverage_ranges(self):
        # Weekly report coverage range must NOT be mistaken for publication date.
        self.assertIsNone(
            _parse_cover_report_date(
                "招商期货基本金属铝产业链周报（2026年11月16日-2026年11月22日）",
                "2026-11-23",
            )
        )
        self.assertIsNone(
            _parse_cover_report_date(
                "有色金属周报 2026/11/16-11/22",
                "2026-11-23",
            )
        )
        self.assertIsNone(
            _parse_cover_report_date(
                "黑色周报 2026年11月16日至22日",
                "2026-11-23",
            )
        )
        # When an explicit publication date appears on a separate line, extract ONLY the publication date.
        self.assertEqual(
            _parse_cover_report_date(
                "招商期货铝产业链周报（2026年11月16日-2026年11月22日）\n发布日期：2026年11月23日",
                "2026-11-23",
            ),
            "2026-11-23",
        )
        # Single hyphenated title date (not a range) still parses cleanly.
        self.assertEqual(
            _parse_cover_report_date("钢材日报-2026-11-17", "2026-11-18"),
            "2026-11-17",
        )

    def test_strict_2055_night_session_point_in_time(self):
        # Real P0-4 case: Monday 10:12 AM report with Friday cover date 2026-11-20 CANNOT trade Monday 2026-11-23!
        huabao = {
            "report_date": "2026-11-20",
            "doc_report_date": "2026-11-20",
            "pdf_created_at": "2026-11-23T10:12:27+08:00",
        }
        self.assertEqual(compute_effective_trading_day(huabao), "2026-11-24")
        enriched_hb = enrich_view_labels({**huabao, "target_product": "焦煤", "stance_type": "price_outlook"})
        self.assertEqual(enriched_hb["effective_trading_day"], "2026-11-24")
        self.assertTrue(enriched_hb["after_0900_cutoff"])
        self.assertTrue(enriched_hb["before_2100_night_cutoff"])

        # Boundary around 20:55 Asia/Shanghai on Monday 2026-11-23:
        before_cut = {"report_date": "2026-11-23", "pdf_created_at": "2026-11-23T20:54:59+08:00"}
        at_cut = {"report_date": "2026-11-23", "pdf_created_at": "2026-11-23T20:55:00+08:00"}
        after_cut = {"report_date": "2026-11-23", "pdf_created_at": "2026-11-23T21:10:00+08:00"}
        self.assertEqual(compute_effective_trading_day(before_cut), "2026-11-24")
        self.assertEqual(compute_effective_trading_day(at_cut), "2026-11-25")
        self.assertEqual(compute_effective_trading_day(after_cut), "2026-11-25")
        self.assertTrue(enrich_view_labels({**before_cut, "target_product": "铜"})["before_2100_night_cutoff"])
        self.assertFalse(enrich_view_labels({**at_cut, "target_product": "铜"})["before_2100_night_cutoff"])

        # Friday 18:30 (<20:55) can enter Monday's session; Friday 21:05 or Saturday/Sunday cannot enter Monday!
        self.assertEqual(compute_effective_trading_day({"pdf_created_at": "2026-11-20T18:30:00+08:00"}), "2026-11-23")
        self.assertEqual(compute_effective_trading_day({"pdf_created_at": "2026-11-20T21:05:00+08:00"}), "2026-11-24")
        self.assertEqual(compute_effective_trading_day({"pdf_created_at": "2026-11-21T14:00:00+08:00"}), "2026-11-24")
        self.assertEqual(compute_effective_trading_day({"pdf_created_at": "2026-11-22T18:00:00+08:00"}), "2026-11-24")

        # Stale template pdf_created_at earlier than valid non-future cover date is floored to cover date.
        stale = {
            "doc_report_date": "2026-11-23",
            "pdf_created_at": "2026-11-10T10:00:00+08:00",
            "first_seen_at": "2026-11-23T18:00:00+08:00",
        }
        self.assertEqual(compute_effective_trading_day(stale), "2026-11-24")

    def test_one_institution_one_vote_specialist_preference_and_shrinkage(self):
        def make_view(sha: str, inst: str, products: list[str], imp: str, conv: str = "moderate"):
            return enrich_view_labels({
                "item_id": f"id-{sha}",
                "pdf_sha256": sha,
                "report_date": "2026-11-20",
                "institution": inst,
                "target_product": "铜",
                "products": products,
                "stance_type": "price_outlook",
                "topic_slot": "price",
                "price_implication": imp,
                "conviction": conv,
                "horizon_bucket": "short_term",
                "attribution_kind": "author",
                "review_status": "verified",
                "statement": f"{inst}铜观点",
            })

        # 永安期货 publishes 1 single-product specialist (+2.0) AND 2 multi-product briefs (-1.0 each).
        # 建信期货 publishes 1 single-product specialist (-1.0).
        # 未知机构 publishes 1 anonymous report (+1.0, downweighted to 0.5).
        items = [
            make_view("y1", "永安期货", ["铜"], "bullish", "strong"),
            make_view("y2", "永安期货", ["铜", "铝", "锌"], "bearish", "moderate"),
            make_view("y3", "永安期货", ["铜", "铝"], "bearish", "moderate"),
            make_view("j1", "建信期货", ["铜"], "bearish", "moderate"),
            make_view("u1", "未知机构", ["铜"], "bullish", "moderate"),
        ]
        quant = aggregate_bucket_quant_metrics(items)
        # All 5 reports preserved in report_events for UI/lineage.
        self.assertEqual(len(quant["report_events"]), 5)
        # Per-report raw mean was (+2 - 1 - 1 - 1 + 1)/5 = 0.0, whereas 1-inst-1-vote is:
        # 永安期货 specialist (+2.0, w=1.0), 建信期货 (-1.0, w=1.0), 未知机构 (+1.0, w=0.5)
        # -> (2.0 - 1.0 + 0.5) / 2.5 = 0.6; shrink = 2.5 / 4.5 = 0.5556 -> shrunk = 0.3333.
        self.assertEqual(quant["report_mean_raw"], 0.0)
        self.assertAlmostEqual(quant["conclusion_score"], 0.6, places=4)
        self.assertAlmostEqual(quant["rating_mean"], 0.6, places=4)
        self.assertEqual(quant["n_institutions_voting"], 3)
        self.assertAlmostEqual(quant["n_institutions_effective"], 2.5, places=4)
        self.assertAlmostEqual(quant["shrink_factor"], round(2.5 / 4.5, 4), places=4)
        self.assertAlmostEqual(quant["conclusion_score_shrunk"], round(0.6 * (2.5 / 4.5), 4), places=4)

    def test_product_and_institution_recovery(self):
        # New catalog product & P1-4 synonyms
        self.assertIn("双胶纸", PRODUCT_CATALOG)
        self.assertEqual(PRODUCT_CATALOG["双胶纸"]["symbol"], "OP")
        for raw_tp, expected in (
            ("铝合金", "铸造铝合金"),
            ("锂", "碳酸锂"),
            ("合成胶", "合成橡胶"),
            ("沪胶", "天然橡胶"),
            ("欧线集运", "集运指数（欧线）"),
            ("NR09", "20号胶"),
            ("双胶纸", "双胶纸"),
            ("丁二烯", "合成橡胶"),
            ("涤纶长丝", "PTA"),
            ("TF", "国债期货"),
            ("T2612", "国债期货"),
            ("国债期货", "国债期货"),
        ):
            with self.subTest(raw_tp=raw_tp):
                self.assertEqual(resolve_view_product({"target_product": raw_tp, "products": ["股指期货"]}), expected)

        # Generic sector collapse on single-product reports
        self.assertEqual(resolve_view_product({"target_product": "贵金属", "products": ["黄金"]}), "黄金")
        self.assertEqual(resolve_view_product({"target_product": "油脂", "products": ["棕榈油"]}), "棕榈油")
        self.assertEqual(resolve_view_product({"target_product": "聚烯烃", "products": ["聚丙烯"]}), "聚丙烯")
        self.assertEqual(resolve_view_product({"target_product": "聚酯", "products": ["PTA"]}), "PTA")

        # Compound delimiter expansion (及 / & / 、 / 与)
        for compound_tp, expected_legs in (
            ("天然橡胶及20号胶", ["天然橡胶", "20号胶"]),
            ("工业硅&多晶硅", ["工业硅", "多晶硅"]),
            ("铜、铝、锌", ["铜", "铝", "锌"]),
            ("焦煤与焦炭", ["焦煤", "焦炭"]),
        ):
            with self.subTest(compound_tp=compound_tp):
                expanded = expand_compound_view_rows(
                    enrich_view_labels({"target_product": compound_tp, "stance_type": "price_outlook"})
                )
                self.assertEqual([r["resolved_product"] for r in expanded], expected_legs)

        # Expanded futures broker & brokerage institute recognition
        for text, expected_inst in (
            ("招商期货研究所有色周报", "招商期货"),
            ("华宝期货晨讯", "华宝期货"),
            ("中粮期货农产品早报", "中粮期货"),
            ("东海期货黑色日报", "东海期货"),
            ("中国银河证券有色行业周报", "银河证券"),
            ("平安证券研究报告", "平安证券"),
            ("申万宏源研究", "申万宏源证券"),
        ):
            with self.subTest(text=text):
                inst, _, _ = _parse_author_from_text(text, "", [])
                self.assertEqual(inst, expected_inst)

        # Deterministic Z00/F0 certificate -> institution lookup (rejects ambiguous multi-institution certs)
        cert_map = _build_cert_to_institution_map({
            "sha1": {"institution": "华宝期货", "analyst_cert": "F03012345/Z0019999"},
            "sha2": {"institution": "招商期货", "analyst_cert": "Z0018888"},
            "sha3": {"institution": "永安期货", "analyst_cert": "Z0017777"},
            "sha4": {"institution": "南华期货", "analyst_cert": "Z0017777"},  # ambiguous
        })
        self.assertEqual(resolve_institution_from_cert("Z0019999", cert_map=cert_map), "华宝期货")
        self.assertEqual(resolve_institution_from_cert("F03012345", cert_map=cert_map), "华宝期货")
        self.assertIsNone(resolve_institution_from_cert("Z0017777", cert_map=cert_map))


class M11NHCIBacktestTests(unittest.TestCase):
    def test_active_neutral_deadband_separates_from_norm_under_full_coverage(self):
        day = "2026-11-24"
        cfg = load_nhci_weights()
        constituents = cfg["constituents"]
        # Give ALL 20 constituents non-zero EMA signals (typical bearish market drift around -0.20),
        # with most within deadband (|z_i| < 0.10) and only 3 genuine cross-sectional outliers!
        returns = {}
        points = {}
        for idx, c in enumerate(constituents):
            sym = c["symbol"]
            prod = "菜油" if sym == "OI" else c["name"]
            returns[sym] = {day: {"ret": -0.02 if sym == "AU" else (0.015 if sym == "CU" else -0.005)}}
            if sym == "AU":
                sig, gate = 0.25, 1.125   # strong positive outlier vs bearish pack
            elif sym == "CU":
                sig, gate = -0.60, 0.58   # strong negative outlier
            elif sym == "SC":
                sig, gate = -0.55, 0.615  # strong negative outlier
            else:
                # Cluster tightly around -0.20 so |z_i| < 0.10 (must stay deadbanded!)
                sig = -0.20 + (idx % 3 - 1) * 0.01
                gate = round(1.0 - 0.7 * abs(sig), 3)
            points[prod] = [{"report_date": "2026-11-23", "norm_signal": sig, "gate_long": gate}]

        with patch("agent.nhci_backtest.load_roll_adjusted_returns", return_value=([day], returns)):
            res = compute_nhci_backtest({"factor_series": points}, {})

        # Previously active_neutral degenerated 100% into norm when all 20 had |norm_signal| >= 1e-6.
        self.assertGreater(ACTIVE_NEUTRAL_DEADBAND, 0.05)
        self.assertGreater(res["daily"][0]["n_active_deadbanded"], 10)
        self.assertGreaterEqual(res["daily"][0]["n_active_tilted"], 3)
        self.assertNotEqual(res["daily"][0]["active_neutral_ret"], res["daily"][0]["norm_ret"])
        # Deadbanded constituents (e.g. RB, I, AL) must have EXACT 0.0 active_neutral_excess_contrib!
        by_sym = {c["symbol"]: c for c in res["constituents"]}
        for sym in ("RB", "I", "AL"):
            self.assertEqual(by_sym[sym]["active_neutral_excess_contrib"], 0.0)
            self.assertNotEqual(by_sym[sym]["norm_excess_contrib"], 0.0)
        self.assertEqual(res["summary_active_neutral"]["avg_exposure"], 1.0)

    def test_nhci_point_in_time_blocks_monday_morning_report_from_trading_monday(self):
        days = ["2026-11-20", "2026-11-23", "2026-11-24"]
        symbols = {c["symbol"] for c in load_nhci_weights()["constituents"]}
        prices = {s: {d: {"ret": 0.02 if s == "CU" else 0.0} for d in days} for s in symbols}

        # Report printed with Friday 2026-11-20 cover date, actually created Monday 2026-11-23 10:12 AM.
        # Under old `report_date < trading_day`, it leaked into Monday 2026-11-23!
        leaking_pt = {
            "report_date": "2026-11-20",
            "effective_trading_day": compute_effective_trading_day({
                "report_date": "2026-11-20",
                "doc_report_date": "2026-11-20",
                "pdf_created_at": "2026-11-23T10:12:27+08:00",
            }),
            "pdf_created_at": "2026-11-23T10:12:27+08:00",
            "norm_signal": 0.8,
            "gate_long": 1.4,
        }
        self.assertEqual(leaking_pt["effective_trading_day"], "2026-11-24")

        with patch("agent.nhci_backtest.load_roll_adjusted_returns", return_value=(days, prices)):
            res = compute_nhci_backtest({"factor_series": {"铜": [leaking_pt]}}, {}, window_days=3)

        by_day = {r["trading_day"]: r for r in res["daily"]}
        # Friday & Monday MUST NOT see the Monday 10:12 AM signal (0 active weight, gross exposure 1.0).
        self.assertEqual(by_day["2026-11-20"]["active_weight"], 0.0)
        self.assertEqual(by_day["2026-11-23"]["active_weight"], 0.0)
        self.assertEqual(by_day["2026-11-23"]["raw_excess"], 0.0)
        # Tuesday 2026-11-24 DOES legitimately see it!
        self.assertGreater(by_day["2026-11-24"]["active_weight"], 0.0)
        self.assertGreater(by_day["2026-11-24"]["raw_excess"], 0.0)

        # Also verify raw timestamp gating even when effective_trading_day is omitted on the point.
        ts_only_pt = {
            "report_date": "2026-11-20",
            "pdf_created_at": "2026-11-20T21:00:00+08:00",  # >= 20:55 Friday night cutoff!
            "norm_signal": 0.8,
            "gate_long": 1.4,
        }
        with patch("agent.nhci_backtest.load_roll_adjusted_returns", return_value=(days, prices)):
            res_ts = compute_nhci_backtest({"factor_series": {"铜": [ts_only_pt]}}, {}, window_days=3)
        by_day_ts = {r["trading_day"]: r for r in res_ts["daily"]}
        self.assertEqual(by_day_ts["2026-11-23"]["active_weight"], 0.0)
        self.assertGreater(by_day_ts["2026-11-24"]["active_weight"], 0.0)

    def test_end_to_end_group_views_propagates_pit_and_shrinkage(self):
        rows = [
            {
                "item_id": f"e{i}",
                "pdf_sha256": f"sha{i}",
                "report_date": d,
                "doc_report_date": d,
                "pdf_created_at": ts,
                "institution": "招商期货",
                "target_product": "沪胶",
                "products": ["天然橡胶"],
                "stance_type": "price_outlook",
                "topic_slot": "price",
                "price_implication": "bullish",
                "conviction": "moderate",
                "horizon_bucket": "short_term",
                "attribution_kind": "author",
                "review_status": "code_validated",
                "statement": "沪胶短期偏强",
            }
            for i, (d, ts) in enumerate((
                ("2026-11-18", "2026-11-18T17:00:00+08:00"),
                ("2026-11-19", "2026-11-19T18:00:00+08:00"),
                ("2026-11-20", "2026-11-23T10:12:00+08:00"),
            ))
        ]
        mat = group_views_by_product_date(rows)
        self.assertIn("天然橡胶", mat["factor_series"])
        pts = mat["factor_series"]["天然橡胶"]
        self.assertEqual([p["effective_trading_day"] for p in pts], ["2026-11-19", "2026-11-20", "2026-11-24"])
        self.assertAlmostEqual(pts[0]["shrink_factor"], round(1.0 / 3.0, 4), places=4)
        self.assertAlmostEqual(pts[0]["rating_mean_shrunk"], round(1.0 / 3.0, 4), places=4)


if __name__ == "__main__":
    unittest.main()
