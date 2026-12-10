import unittest

from . import printed_pct_rate_changes as rule


class PrintedPctRateChangeTests(unittest.TestCase):
    def test_yoy_decline_uses_named_rate_and_printed_comparison(self):
        row = {"subject": "全钢胎", "metric": "开工率同比变化", "value": "-7.5", "raw_value_text": "7.5pct",
               "comparison_kind": "yoy", "comparison_basis_text": "同比"}
        prefix = "万得数据显示,本周(2026.10.30-2026.11.5)全钢胎开工率为58%,环比提高0.2pct,"
        quote = "同比降低7.5pct"
        statement = "全钢胎开工率同比降低7.5个百分点"
        self.assertEqual(rule._match(row, quote, statement, prefix)[1], "7.5")
        for rejected in ("同比提高7.5pct", "同比降低17.5pct", "同比降低7.5%", "同比降低约7.5pct",
                         "环比降低7.5pct", "同比降低17.5pct,同比降低7.5pct"):
            with self.subTest(rejected=rejected):
                self.assertIsNone(rule._match(row, rejected, statement, prefix))
        self.assertIsNone(rule._match({**row, "subject": "半钢胎"}, quote, statement, prefix))

    def test_weekly_change_requires_printed_reference_and_owner(self):
        row = {"subject": "猪肉", "metric": "鲜销率变化", "value": "0.63", "raw_value_text": "0.63pct",
               "comparison_kind": "wow", "comparison_basis_text": "环比上周"}
        statement = "猪肉鲜销率环比上周上涨0.63个百分点"
        quote = "环比上周上涨0.63pct"
        self.assertEqual(rule._match(row, quote, statement, "截止第46周,猪肉鲜销率为82.11%,")[1], "0.63")
        self.assertIsNone(rule._match(row, quote, statement, "截止第46周,猪肉冻品库容率为82.11%,"))
