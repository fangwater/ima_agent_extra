from types import SimpleNamespace
import unittest
from unittest.mock import patch

from . import native_market_limits_v2 as rules
from .test_native_market_prose_v2 import _row


class NativeMarketLimitsTest(unittest.TestCase):
    def test_real_downside_limit_never_asserts_absolute_up(self):
        quote = "但考虑到传统消费旺季及再生铅成本支撑，铅价下行空间不大。"
        row = _row(quote, target="铅")
        with patch.object(rules, "_proven_quote", return_value=row["evidence"]):
            status, result = rules.analyze(row, {}, SimpleNamespace(get_text=lambda: quote))
        self.assertEqual(status, "source_bound_candidate")
        self.assertEqual(result["fields"]["price_implication"], "bullish")
        self.assertIsNone(result["fields"]["price_direction"])

    def test_absence_of_upward_driver_is_not_a_bearish_move(self):
        quote = "需求恢复不足，玉米价格缺乏上行动力。"
        row = _row(quote, target="玉米")
        with patch.object(rules, "_proven_quote", return_value=row["evidence"]):
            status, result = rules.analyze(row, {}, SimpleNamespace(get_text=lambda: quote))
        self.assertEqual(status, "source_bound_candidate")
        self.assertEqual(result["semantics"]["kind"], "driver_absence")
        self.assertEqual(result["fields"]["topic_slot"], "price")
        self.assertEqual(result["fields"]["price_implication"], "unknown")
        self.assertIsNone(result["fields"]["price_direction"])

    def test_probability_valid_only_for_named_price_not_supply(self):
        _, result = rules.surface(_row("短期豆粕价格反弹的概率较大。"))
        self.assertEqual((result["kind"], result["period"]), ("high_probability", "短期"))
        self.assertIsNone(rules.surface(_row("短期豆粕供应下跌的概率较大。"))[1])

    def test_real_competing_contracts_and_views_are_withheld(self):
        examples = (
            ("01花生存在仓单博弈，但油料米供应宽松，盘面反弹空间有限。", "花生"),
            ("未来看法：当前玉米市场整体情绪偏空。玉米价格缺乏上行动力。", "玉米"),
            ("市场预计短期豆粕价格上涨概率较大。", "豆粕"),
            ("豆粕月差上涨空间有限。", "豆粕"),
            ("近期马来棕榈油国内库存累积，价格缺乏持续上涨动力。", "棕榈油"),
        )
        for quote, target in examples:
            with self.subTest(quote=quote):
                self.assertIsNone(rules.surface(_row(quote, target=target))[1])


if __name__ == "__main__":
    unittest.main()
