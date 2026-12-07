"""Unit tests for deterministic parsers in analyst_deep_factors.py."""
from __future__ import annotations

import math
import unittest

from factor_harness.analyst_deep_factors import _parse_dir, parse_leg_token, parse_price_zone_mid


class TestAnalystDeepParsers(unittest.TestCase):
    def setUp(self) -> None:
        self.valid_syms = {"NR", "PX", "TA", "EG", "SP", "EB", "BZ", "RB", "I", "SC", "LC", "CU"}
        self.prod_to_sym = {
            "20号胶": ("NR", "能化"),
            "纸浆": ("SP", "能化"),
            "螺纹钢": ("RB", "黑色"),
            "铁矿石": ("I", "黑色"),
        }

    def test_parse_leg_token_cross_and_calendar(self) -> None:
        self.assertEqual(parse_leg_token("NR10", self.prod_to_sym, self.valid_syms), ("NR", 10))
        self.assertEqual(parse_leg_token("NR12", self.prod_to_sym, self.valid_syms), ("NR", 12))
        self.assertEqual(parse_leg_token("PX", self.prod_to_sym, self.valid_syms), ("PX", None))
        self.assertEqual(parse_leg_token("PTA", self.prod_to_sym, self.valid_syms), ("TA", None))
        self.assertEqual(parse_leg_token("MEG", self.prod_to_sym, self.valid_syms), ("EG", None))
        self.assertEqual(parse_leg_token("纸浆01", self.prod_to_sym, self.valid_syms), ("SP", 1))
        self.assertEqual(parse_leg_token("纸浆11", self.prod_to_sym, self.valid_syms), ("SP", 11))
        self.assertEqual(parse_leg_token("RB2605", self.prod_to_sym, self.valid_syms), ("RB", 26 * 12 + 5))
        self.assertEqual(parse_leg_token("UNKNOWN99", self.prod_to_sym, self.valid_syms), (None, None))

    def test_parse_price_zone_mid_units_and_guards(self) -> None:
        # Normal RMB range
        self.assertAlmostEqual(parse_price_zone_mid("回踩568-570 元一带", 560.0), 569.0)
        # 万元 scaling for LC
        self.assertAlmostEqual(parse_price_zone_mid("14.8 万元", 138000.0), 148000.0)
        # Reject USD quotes
        self.assertIsNone(parse_price_zone_mid("3950-4000 美元/盎司", 800.0))
        # Reject spread diffs far outside [0.55*ref, 1.75*ref]
        self.assertIsNone(parse_price_zone_mid("100元/吨", 75000.0))

    def test_parse_dir_never_maps_inventory_up_as_bullish(self) -> None:
        # Inventory rising (metric_direction='up') with empty price_implication MUST remain NaN!
        self.assertTrue(math.isnan(_parse_dir(None, None, "up", topic_slot="inventory")))
        self.assertTrue(math.isnan(_parse_dir("", "", "up", topic_slot="supply")))
        # Price topic with metric_direction='up' is allowed
        self.assertEqual(_parse_dir(None, None, "up", topic_slot="price"), 1.0)
        # Explicit price_implication always honored regardless of topic
        self.assertEqual(_parse_dir("bearish", None, "up", topic_slot="inventory"), -1.0)


if __name__ == "__main__":
    unittest.main()
