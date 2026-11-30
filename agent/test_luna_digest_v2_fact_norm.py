"""Regression coverage for additive facts, bound evidence repairs, and catalog alignment."""
from copy import deepcopy
from decimal import Decimal, localcontext
import unittest

from agent.luna_digest_v2_contract import (
    materialize_table_facts,
    project_page_extraction,
    project_visual_table_facts,
    repair_fact_item,
)
from agent.luna_digest_v2_fact_norm import NORM_FIELDS, NORM_VERSION, enrich_fact_normalization, resolve_fact_asof


class FactNormalizationTests(unittest.TestCase):
    def normalize(self, **overrides):
        row = dict(
            subject="工业硅", metric="周度库存", statement="", value="32.8",
            unit="万吨", measure_type="level",
        )
        row.update(overrides)
        original = row.copy()
        normalized = enrich_fact_normalization(row)
        self.assertEqual(row, original)
        self.assertEqual(tuple(normalized), NORM_FIELDS)
        self.assertEqual(normalized["norm_rule_version"], NORM_VERSION)
        return normalized

    def test_product_alias_contract_and_metadata_ambiguity(self):
        for surface, expected in (
            ("SI2612主力", "工业硅"), ("沪铜", "铜"), ("氧化铝", "氧化铝"),
            ("硅铁", "硅铁"), ("聚氯乙烯", "聚氯乙烯"), ("焦煤焦炭", None), ("铜和铝", None),
        ):
            with self.subTest(surface=surface):
                row = self.normalize(subject=surface, products=["工业硅"])
                self.assertEqual(row["canonical_product"], expected)
        self.assertEqual(self.normalize(subject="主力", statement="伦铝收盘")["canonical_product"], "铝")
        self.assertEqual(self.normalize(subject="主力", products=["铜", "铝"])["canonical_product"], None)
        self.assertIsNone(self.normalize(subject="主力", products=["铜", "其他原料"])["canonical_product"])
        self.assertEqual(self.normalize(subject="主力", products=["沪铜"])["canonical_product"], "铜")
        self.assertEqual(self.normalize(subject="主力", statement="history of basic materials")["canonical_product"], None)

    def test_equity_and_macro_do_not_become_commodity_prices(self):
        for subject, metric, unit, domain in (
            ("工业硅板块A股", "股价", "%", "equity"),
            ("上市公司", "收盘价(元/股)", None, "equity"),
            ("铜陵有色", "收盘价", "元/股", "equity"),
            ("沪铜日报", "美元指数", None, "macro"),
            ("美债收益率", "收盘价", "%", "macro"),
            ("美国10年期国债收益率", "变动", "bp", "macro"),
            ("铜", "中国制造业PMI", "%", "macro"),
            ("", "联邦基金利率", "%", "macro"),
            ("", "人民币汇率", None, "macro"),
        ):
            with self.subTest(subject=subject, metric=metric):
                row = self.normalize(subject=subject, metric=metric, unit=unit, products=["铜"])
                self.assertEqual(row["entity_domain"], domain)
                for field in ("canonical_product", "canonical_metric", "price_basis", "series_candidate_key"):
                    self.assertIsNone(row[field])
        spot = self.normalize(subject="铜", metric="现货报价", unit="元/吨")
        self.assertEqual((spot["entity_domain"], spot["canonical_metric"], spot["price_basis"]), ("commodity", "spot_price", "spot"))

    def test_scope_region_and_catalog_keys(self):
        for subject, metric, scope, region, key in (
            ("工业硅", "华东社会库存", "social_inventory", "华东", "si.inventory.social"),
            ("铜", "Warehouse warrant inventory", "exchange_warrant", None, "cu.inventory.exchange_warrant"),
            ("工业硅", "港存", "port_inventory", None, "si_port_stock"),
            ("工业硅样本企业", "库存", "factory_inventory", None, "si_factory_stock"),
            ("铜", "上海保税区库存", "bonded_inventory", "上海", "cu_bonded_stock"),
            ("铝", "LME库存", "exchange_inventory", None, "al.inventory.exchange"),
            ("电解铝", "产量", "unspecified", None, "al.production"),
            ("铝", "社库", "social_inventory", None, "al_social_stock"),
            ("氧化铝", "运行产能", "unspecified", None, "ao_active_capacity"),
            ("铝", "铝土矿产量", "mine_or_upstream", None, None),
            ("焦煤", "港口库存", "port_inventory", None, None),
        ):
            with self.subTest(subject=subject, metric=metric):
                row = self.normalize(subject=subject, metric=metric)
                self.assertEqual((row["scope_kind"], row["region"], row["series_candidate_key"]), (scope, region, key))
        self.assertEqual(self.normalize(subject="内蒙古电解铝")["region"], "内蒙")
        self.assertEqual(self.normalize(subject="全国电解铝")["region"], "全国")
        self.assertEqual(self.normalize(metric="保税区库存")["region"], "保税区")
        self.assertIsNone(self.normalize(metric="库存")["region"])
        self.assertEqual(self.normalize(metric="库存", statement="山东厂库为32.8万吨")["scope_kind"], "factory_inventory")
        self.assertEqual(self.normalize(metric="社会库存", statement="仓单另有10吨")["scope_kind"], "social_inventory")

    def test_metric_and_price_basis_variants(self):
        for surface, canonical, basis in (
            ("Inventory", "inventory", None), ("现货均价", "spot_price", "spot"),
            ("主力收盘", "futures_close", "futures_close"), ("结算价", "futures_settle", "futures_settle"),
            ("现货升贴水", "basis_spread", "basis"), ("跨期价差", "calendar_spread", "calendar_spread"),
            ("进口利润", "import_profit_or_parity", "import_profit_or_parity"), ("周产量", "production", None),
            ("产能利用率", "operating_rate", None), ("运行产能", "operating_capacity", None),
            ("进口量", "imports", None), ("出口量", "exports", None), ("周度表需", "apparent_demand", None),
            ("完全成本", "production_cost", None), ("吨利润", "profit_margin", None),
            ("持仓量", "open_interest", None), ("成交量", "trading_volume", None),
        ):
            with self.subTest(surface=surface):
                row = self.normalize(metric=surface)
                self.assertEqual((row["canonical_metric"], row["price_basis"]), (canonical, basis))

    def test_decimal_is_exact_and_keeps_dimensions(self):
        for value, unit, converted, standard in (
            ("32.8", "万吨", "328000", "t"), ("1.25", "千吨", "1250", "t"),
            ("1.25", "tonnes", "1.25", "t"), ("1.25", "mt", "1.25", "t"),
            ("1.25", "万元/吨", "12500", "CNY/t"), ("1.25", "RMB/t", "1.25", "CNY/t"),
            ("1.25", "$/t", "1.25", "USD/t"), ("1.25", "USD/bbl", "1.25", "USD/bbl"),
            ("-1.25", "％", "-1.25", "%"), ("1.25", "百分点", "1.25", "pct_pt"),
            ("1.25", "bps", "1.25", "bp"), ("1.25", "万手", "12500", "lots"),
            ("1.25", "lots", "1.25", "lots"), ("1.25", "桶", None, None),
            ("1.25", "EUR/t", None, None), ("NaN", "吨", None, None),
            ("Infinity", "吨", None, None), ("1,234", "吨", None, None),
        ):
            with self.subTest(value=value, unit=unit):
                row = self.normalize(value=value, unit=unit)
                self.assertEqual((row["value_std"], row["unit_std"]), (converted, standard))
        with localcontext() as context:
            context.prec = 3
            row = self.normalize(value="12345678901234567890.123456789", unit="万吨")
        self.assertEqual(Decimal(row["value_std"]), Decimal("123456789012345678901234.56789"))
        self.assertIsNone(self.normalize(measure_type="range")["value_std"])

    def test_complete_dates_and_explicit_ambiguity(self):
        for period, quote, expected in (
            ("2026/11/18", None, "2026-11-18"), ("2026.11.8", None, "2026-11-08"),
            (None, "截至2026年 11月 18日现货", "2026-11-18"),
            ("2026-11-17", "2026/11/17 最新库存", "2026-11-17"),
            ("11月18日", "18日库存", None), ("11-18", None, None),
            ("2026/11/10-2026/11/17", None, None), (None, "2026/11/18—2026/11/18", None),
            ("2026/11/10-11/17", None, None), ("2026年11月10日至17日", None, None),
            ("2026/11/10", "2026/11/17 最新库存", None), ("2026/2/29", None, None),
            ("2024/2/29", None, "2024-02-29"), ("20261118", None, None),
        ):
            with self.subTest(period=period, quote=quote):
                self.assertEqual(resolve_fact_asof(period, quote), expected)
        self.assertEqual(resolve_fact_asof("2026/11/10-2026/11/17", None, "2026-11-18"), "2026-11-18")
        self.assertIsNone(resolve_fact_asof(
            "2026/12/17", "SN2612 | 合约交割时间 | 2026/12/17", raw_value_text="2026/12/17",
        ))
        self.assertEqual(resolve_fact_asof(
            "2026/11/18", "SN2612 | 合约交割时间 | 2026/12/17", raw_value_text="2026/12/17",
        ), "2026-11-18")


class FactProjectionTests(unittest.TestCase):
    def fact(self, quote, **overrides):
        row = dict(
            kind="observed", subject="工业硅", metric="库存", metric_category="inventory",
            value="1.5", raw_value_text="1.5", unit="万吨", measure_type="level",
            comparison_kind="unknown", comparison_basis_text=None, period_text=None, asof=None,
            source_name=None, source_role="unknown", statement=quote, quote=quote,
        )
        row.update(overrides)
        return row

    def project(self, row, *, matched_text=None):
        page = {"page_number": 1, "blocks": [
            {"id": "p1-b0", "bbox": [0, 0, 1, 1], "text": matched_text or row["quote"]},
        ]}
        raw = {"facts": [row], "views": []}
        original = deepcopy(raw)
        result = project_page_extraction(raw, page, "a" * 64)["facts"][0]
        self.assertEqual(raw, original)
        return result

    def test_misplaced_partial_and_complete_dates(self):
        repaired = self.project(self.fact("11月18日库存1.5万吨", asof="11月18日"))
        self.assertIsNone(repaired["asof"])
        self.assertEqual(repaired["period_text"], "11月18日")
        self.assertEqual(repaired["review_status"], "ready_for_review")
        repaired = self.project(self.fact("库存1.5万吨", asof="11-18", period_text="本周"))
        self.assertIsNone(repaired["asof"])
        self.assertEqual(repaired["period_text"], "本周")
        for date in ("2026/11/18", "2026年11月18日"):
            row = self.fact(f"{date}库存1.5万吨", asof=date)
            self.assertEqual(self.project(row)["asof"], "2026-11-18")
        self.assertIn("invalid_asof_iso_date", self.project(self.fact("库存1.5万吨", asof="2026/11/18"))["diagnostics"])
        self.assertIsNone(self.project(self.fact("库存1.5万吨", period_text="2026/11/18"))["asof"])
        row = self.fact("库存1.5万吨")
        self.assertIsNone(self.project(row, matched_text="2026/11/18排产变更。库存1.5万吨")["asof"])
        self.assertEqual(self.project(row, matched_text="2026/11/18库存1.5万吨")["asof"], "2026-11-18")

    def test_signed_repair_and_counterexamples(self):
        for quote in ("库存下降1.5万吨", "库存减仓1.5万吨", "库存−1.5万吨", "库存回落：1.5万吨"):
            row = self.fact(quote, measure_type="absolute_change")
            result = self.project(row)
            self.assertEqual(result["value"], "-1.5")
            self.assertEqual(result["value_std"], "-15000")
            self.assertEqual(result["diagnostics"], [])
        row = self.fact("1.5万吨", measure_type="absolute_change")
        self.assertEqual(self.project(row, matched_text="库存-1.5万吨")["value"], "-1.5")
        actual = self.fact("国内社会库存减少347吨", subject="国内社会库存", metric="库存减少量",
                           raw_value_text="347吨", value="347", unit="吨", measure_type="absolute_change")
        self.assertEqual(self.project(actual)["value"], "-347")
        for quote in ("库存下降+1.5万吨", "库存上涨1.5万吨", "库存下降2.0万吨，铝库存1.5万吨", "库存区间1.0-1.5万吨"):
            row = self.fact(quote, measure_type="absolute_change")
            self.assertEqual(self.project(row)["value"], "1.5")
        row = self.fact("库存下降1.5万吨", measure_type="absolute_change", value="99")
        result = self.project(row)
        self.assertEqual(result["value"], "99")
        self.assertIn("decimal_differs_from_raw_value_text", result["diagnostics"])
        self.assertIn("signed_change_contradicts_bound_evidence", result["diagnostics"])

    def test_range_endpoint_repair_and_unbound_counterexamples(self):
        raw = self.fact("报价2930-2990元/吨", metric="报价", raw_value_text="2930-2990",
                        value="2930", unit="元/吨", measure_type="range")
        result = self.project(raw)
        self.assertIsNone(result["value"])
        self.assertEqual(result["raw_value_text"], "2930-2990")
        self.assertIsNone(result["value_std"])
        self.assertEqual(result["diagnostics"], [])
        self.assertEqual(repair_fact_item(raw, "报价2930-3000元/吨")["value"], "2930")
        self.assertIn("range_cannot_have_scalar_value", self.project(dict(raw, value="2960"))["diagnostics"])
        single = self.fact("下方支撑2930附近", raw_value_text="2930", value=None, measure_type="range")
        self.assertIn("range_requires_bound_endpoints", self.project(single)["diagnostics"])

    def test_measure_v3_guards_and_qualified_level(self):
        for unit, measure, quote, expected in (
            ("%", "rate_change", "开工率下降1.5%", "rate_change_requires_percentage_points_or_bp"),
            ("百分点", "rate_change", "开工率下降1.5个百分点", None),
            ("bp", "rate_change", "开工率下降1.5bp", None),
            ("万吨", "relative_change", "库存同比下降1.5万吨", "relative_change_requires_percent_unit"),
            ("%", "relative_change", "库存同比下降1.5%", None),
            ("百分点", "absolute_change", "开工率下降1.5个百分点", "absolute_change_requires_level_unit"),
            ("万吨", "absolute_change", "库存100（ -1.5 ）", "parenthetical_delta_missing_explicit_unit"),
            ("万吨", "absolute_change", "库存100万吨（ -1.5 ）", None),
            ("万吨", "absolute_change", "库存16.0（-1.5）万吨", None),
            ("万吨", "absolute_change", "单位：万吨；库存100（ -1.5 ）", None),
        ):
            with self.subTest(unit=unit, measure=measure, quote=quote):
                result = self.project(self.fact(quote, unit=unit, measure_type=measure))
                if expected:
                    self.assertIn(expected, result["diagnostics"])
                else:
                    self.assertEqual(result["diagnostics"], [])
        bare = self.fact("库存同比下降1.5%", metric="同比", unit="%", measure_type="relative_change")
        self.assertIn("invalid_bare_comparison_metric", self.project(bare)["diagnostics"])
        level = self.fact("库存1.5万吨", comparison_kind="yoy")
        self.assertEqual(self.project(level)["comparison_kind"], "unknown")
        level.update(quote="同比库存1.5万吨", comparison_basis_text="同比")
        self.assertIn("level_cannot_have_comparison_kind", self.project(level)["diagnostics"])
        unspecified = self.fact("库存环比下降1.5%", unit="%", measure_type="relative_change",
                                comparison_kind="mom", comparison_basis_text="环比")
        self.assertIn("comparison_frequency_not_explicit", self.project(unspecified)["diagnostics"])

    def test_native_table_qualifies_comparison_and_reads_actual_headers(self):
        def table_facts(previous_metric="库存", comparison="同比", *, unit="%", measure="relative_change",
                        cell="-1.5", level_header="2026/11/18 库存(万吨)", change_header=None):
            rows = [[{"text": level_header}, {"text": change_header or comparison}], [{"text": "100"}, {"text": cell}]]
            mapping = dict(kind="observed", default_subject="工业硅", default_period_text="2026/11/18", columns=[
                dict(col_index=1, role="metric_value", metric=comparison, unit=unit, measure_type=measure,
                     comparison_kind="yoy" if comparison == "同比" else "unknown"),
                dict(col_index=0, role="metric_value", metric=previous_metric, measure_type="level", unit="万吨"),
            ])
            return materialize_table_facts({"id": "t", "rows": rows}, mapping, {"page_number": 1}, "a" * 64)["facts"]

        level, change = table_facts()
        self.assertEqual(level["asof"], "2026-11-18")
        self.assertEqual(change["asof"], "2026-11-18")
        self.assertEqual(change["metric"], "库存(同比)")
        self.assertEqual(change["canonical_metric"], "inventory")
        self.assertEqual(change["diagnostics"], [])
        self.assertIn("invalid_bare_comparison_metric", table_facts(previous_metric="环比")[1]["diagnostics"])
        naked = table_facts(comparison="日变化", unit="万吨", measure="absolute_change", cell="( -1.5 )")[1]
        self.assertIn("parenthetical_delta_missing_explicit_unit", naked["diagnostics"])
        level_only = table_facts(comparison="日变化", unit="万吨", measure="absolute_change",
                                 cell="( -1.5 )", level_header="单位：万吨")[1]
        self.assertIn("parenthetical_delta_missing_explicit_unit", level_only["diagnostics"])
        header = table_facts(comparison="日变化", unit="万吨", measure="absolute_change",
                             cell="( -1.5 )", change_header="日变化(万吨)")[1]
        self.assertEqual(header["diagnostics"], [])
        table_date = table_facts(level_header="2026/11/10-2026/11/17 库存")[0]
        self.assertIsNone(table_date["asof"])

    def test_visual_table_projection_enriches_without_mutating_response(self):
        row = self.fact("华东港口库存32.8万吨", subject="华东工业硅港口 ", metric=" 库存",
                        raw_value_text="32.8 ", value="32.80")
        response = {"kind": "observed", "default_period_text": "2026/11/18", "facts": [row]}
        original = deepcopy(response)
        projected = project_visual_table_facts(response, {"id": "t"}, {"page_number": 1}, "a" * 64)["facts"][0]
        self.assertEqual(response, original)
        self.assertEqual(projected["asof"], "2026-11-18")
        self.assertEqual(projected["value_std"], "328000")
        for key in ("subject", "metric", "raw_value_text", "value"):
            self.assertEqual(projected[key], row[key])
        self.assertEqual(projected["scope_kind"], "port_inventory")
        self.assertEqual(projected["region"], "华东")


if __name__ == "__main__":
    unittest.main()
