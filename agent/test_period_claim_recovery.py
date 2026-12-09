import unittest

from .luna_digest_v2_router import bind_quote_to_page
from .period_claim_recovery import recover


_ERROR = ["invalid_asof_iso_date"]


def page(*lines):
    blocks = [
        {"id": f"p5-b{i + 1}", "bbox": (.27, .2 + i * .025, .94, .22 + i * .025), "text": line}
        for i, line in enumerate(lines)
    ]
    return {"page_number": 5, "blocks": blocks}


def attempt(row, source, *, diagnostics=_ERROR):
    return recover(row, bind_quote_to_page(row["quote"], source), source, diagnostics)


class PeriodClaimRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.trade = {
            "asof": "2026-10", "period_text": "截至2026 年10 月", "kind": "observed",
            "subject": "中国液化气", "metric": "中国月度液化气进口量", "metric_category": "supply",
            "measure_type": "absolute_change", "comparison_kind": "explicit_reference",
            "comparison_basis_text": "较2021—2025 年同期均值", "raw_value_text": "-8.27", "value": "-8.27",
            "unit": "万吨", "source_name": "钢联数据", "source_role": "data_producer",
            "statement": "中国月度液化气进口量较2021—2025年同期均值低8.27万吨。",
            "quote": "较2021—2025 年同期均值-8.27 万吨",
        }
        self.line1 = "据钢联数据显示，截至2026 年10 月，中国月度液化气进口量为235.97 万吨，环比上"
        self.line2 = "月+15.43 万吨，较2021—2025 年同期均值-8.27 万吨，较上年同期-54.64 万吨；中国"
        self.line3 = "月度液化气出口量为10.90 万吨，环比上月+1.19 万吨。"

    def test_comparison_range_does_not_replace_observation_month(self):
        row = self.trade.copy()
        self.assertEqual(attempt(row, page(self.line1, self.line2, self.line3)), {"asof": None})
        self.assertEqual(row["period_text"], "截至2026 年10 月")
        self.assertEqual(row["asof"], "2026-10")

    def test_unproved_source_or_role_remains_pending(self):
        prior = "据钢联数据显示，截至2026年9月，中国月度液化气进口量为230万吨。"
        no_attribution = self.line1.replace("据钢联数据显示，", "")
        self.assertEqual(attempt(self.trade, page(prior, no_attribution, self.line2, self.line3)), {})
        for changes in ({"source_name": "海关总署"}, {"source_role": "cited_source"}):
            self.assertEqual(attempt({**self.trade, **changes}, page(self.line1, self.line2, self.line3)), {})

    def test_other_date_subject_comparison_and_value_do_not_match(self):
        source = page(self.line1, self.line2, self.line3)
        for changes in (
            {"asof": "2026-11", "period_text": "截至2026年11月"},
            {"subject": "中国天然气"}, {"metric": "中国月度液化气出口量"},
            {"metric_category": "demand"}, {"comparison_kind": "yoy"},
            {"comparison_basis_text": "较上年同期"}, {"value": "8.27"},
            {"raw_value_text": "-8.2"}, {"unit": "%"},
            {"statement": self.trade["statement"].replace("低", "高")},
            {"kind": "estimate"},
        ):
            with self.subTest(changes=changes):
                self.assertEqual(attempt({**self.trade, **changes}, source), {})
        self.assertEqual(attempt(self.trade, source, diagnostics=[*_ERROR, "other_error"]), {})

    def test_attributed_annual_level_clears_year_only_asof(self):
        row = {
            **self.trade, "asof": "2025", "period_text": "截至2025年", "metric": "中国年度液化气进口量",
            "measure_type": "level", "comparison_kind": "unknown", "comparison_basis_text": None,
            "raw_value_text": "3618.51", "value": "3618.51",
            "statement": "截至2025年，中国年度液化气进口量为3618.51万吨。",
            "quote": "中国年度液化气进口量为3618.51万吨",
        }
        template = "据钢联数据显示，截至{period}，" + row["quote"] + "，较上年+50.32万吨。"
        self.assertEqual(attempt(row, page(template.format(period="2025年"))), {"asof": None})
        self.assertEqual(attempt(row, page(template.format(period="2025年12月31日"))), {})
        self.assertEqual(attempt(row, page(template.format(period="2025年1-10月"))), {})

    def test_rate_change_preserves_points_and_comparison_month(self):
        row = {
            "asof": "2026-11", "period_text": "2026年11月", "kind": "observed",
            "subject": "物流业", "metric": "中国物流业景气指数环比变化", "metric_category": "demand",
            "measure_type": "rate_change", "comparison_kind": "mom",
            "comparison_basis_text": "环比10 月（51.2%）回落", "raw_value_text": "0.3", "value": "-0.3",
            "unit": "个百分点", "source_name": None, "source_role": "unknown",
            "statement": "物流业景气指数环比回落0.3个百分点。", "quote": "环比10 月（51.2%）回落0.3 个百分点",
        }
        source = page("2026 年11 月份中国", "物流业景气指数为50.9%，" + row["quote"] + "。")
        self.assertEqual(attempt(row, source), {"asof": None})
        self.assertEqual(attempt({**row, "unit": "%", "measure_type": "relative_change"}, source), {})
        wrong_month = {**row, "quote": row["quote"].replace("10 月", "9 月"),
                       "comparison_basis_text": row["comparison_basis_text"].replace("10 月", "9 月")}
        self.assertEqual(attempt(wrong_month, page("2026年11月份中国物流业景气指数为50.9%，" + wrong_month["quote"] + "。")), {})

    def test_cross_column_and_duplicate_quote_do_not_extend_context(self):
        source = page(self.line1, self.line2, self.line3)
        source["blocks"][0]["bbox"] = (.01, .2, .23, .22)
        self.assertEqual(attempt(self.trade, source), {})
        duplicated = page(self.line1, self.line2, self.line3, self.line2)
        self.assertEqual(attempt(self.trade, duplicated), {})
