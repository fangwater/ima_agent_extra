from __future__ import annotations

from decimal import Decimal
import unittest

from factor_harness.numeric_tiers.parse import check_magnitude, parse_view_text


def ok(text, tgt=("X",), oth=(), structured=None, ref=None):
    r = parse_view_text(text, tgt, oth, structured)
    if ref is not None:
        check_magnitude(r.anchors, ref)
    return r, [(a.role, a.lo, a.hi) for a in r.ok()]


class RangeTest(unittest.TestCase):
    def test_dash_variants(self) -> None:
        for t, lo, hi in [
            ("沥青期价在4931-5177区间震荡。", 4931, 5177),
            ("锌价主力参考23000—25000元/吨。", 23000, 25000),
            ("LH2701在9000至9400附近区间震荡。", 9000, 9400),
            ("短期纸浆期货预计在4650~4950元/吨区间震荡。", 4650, 4950),
            ("基准情形为25,100—26,000元/吨附近高位震荡", 25100, 26000),
            ("PTA波动区间为5600–6000。", 5600, 6000),
        ]:
            _, a = ok(t)
            self.assertIn(("range", Decimal(lo), Decimal(hi)), a, t)

    def test_bracket_and_foreign_clause(self) -> None:
        r, a = ok("预计二季度铜价区间运行，沪铜为[90000,110000]元/吨，伦铜为[11500,14000]美元/吨。", tgt=("铜", "沪铜"))
        self.assertIn(("range", Decimal(90000), Decimal(110000)), a)
        self.assertTrue(any(x.status == "foreign_unit" for x in r.anchors))

    def test_role_from_context(self) -> None:
        _, a = ok("玉米观点偏空，关注2280—2320压力区间。")
        self.assertEqual(a, [("resistance", Decimal(2280), Decimal(2320))])

    def test_wan_multiplier(self) -> None:
        _, a = ok("碳酸锂主力或在7.5-8万区间运行。")
        self.assertEqual(a, [("range", Decimal("75000.0"), Decimal("80000"))])


class LevelTest(unittest.TestCase):
    def test_support_with_contract_code(self) -> None:
        _, a = ok("短期连盘走势偏弱，关注M2701在3080附近的支撑表现。")
        self.assertEqual(a, [("support", Decimal(3080), Decimal(3080))])

    def test_trigger(self) -> None:
        _, a = ok("有效跌破660则震荡区间下移。")
        self.assertEqual(a, [("trigger", Decimal(660), Decimal(660))])

    def test_points(self) -> None:
        _, a = ok("集运欧线在2200点上方空配。")
        self.assertEqual(a, [("resistance", Decimal(2200), Decimal(2200))])

    def test_structured_bare_number(self) -> None:
        _, a = ok("天然橡胶若跌至20000以下，建议多头平仓。", structured={"stop_loss": "20000 以下"})
        self.assertIn(("stop", Decimal(20000), Decimal(20000)), a)


class RejectTest(unittest.TestCase):
    def test_foreign_units(self) -> None:
        r, a = ok("油价在80–100美元/桶高位震荡。")
        self.assertEqual(a, [])
        self.assertEqual(r.anchors[0].status, "foreign_unit")

    def test_dates_contracts_options_are_not_prices(self) -> None:
        for t in ["2027年上半年做多机会更多来自区间下沿配置。", "卖出SP2611-P-4700看跌期权。",
                  "鸡蛋2611合约在养殖成本下方逢低买入。", "中证500股指期货9月偏弱宽幅震荡。",
                  "主力转为2701后，消息面扰动增多。", "10月合约初步估值区间待定。"]:
            _, a = ok(t)
            self.assertEqual(a, [], t)

    def test_other_product_clause_skipped(self) -> None:
        r, a = ok("预计硅铁主力价格运行于5600-6100区间，硅锰主力价格运行于5500-6000区间。",
                  tgt=("硅铁",), oth=("硅锰", "锰硅"))
        self.assertEqual(a, [("range", Decimal(5600), Decimal(6100))])
        self.assertEqual(r.skipped_clauses.get("other_product"), 1)

    def test_multi_product_clause_is_ambiguous(self) -> None:
        r, a = ok("硅铁与硅锰均在5600-6100区间。", tgt=("硅铁",), oth=("硅锰",))
        self.assertEqual(a, [])
        self.assertEqual(r.skipped_clauses.get("multi_product"), 1)

    def test_quantities(self) -> None:
        _, a = ok("库存下降至35万吨，支撑价格。")
        self.assertEqual(a, [])

    def test_magnitude_check(self) -> None:
        r, a = ok("关注3080附近的支撑。", ref=5000.0)
        self.assertEqual(a, [])
        self.assertEqual(r.anchors[0].status, "magnitude")
        _, a = ok("关注3080附近的支撑。", ref=3150.0)
        self.assertEqual(len(a), 1)

    def test_bare_number_without_context_ignored(self) -> None:
        _, a = ok("开工率回升至3000家以上。")
        self.assertEqual(a, [])


class ContractMentionTest(unittest.TestCase):
    def test_contract_code_of_other_product(self) -> None:
        r = parse_view_text("RM2609在2500-2600区间运行。", ["豆粕"], ["菜粕"], target_symbol="M", known_symbols=["M", "RM"])
        self.assertEqual(r.ok(), [])
        r = parse_view_text("M2609在3050-3100区间运行。", ["豆粕"], ["菜粕"], target_symbol="M", known_symbols=["M", "RM"])
        self.assertEqual(len(r.ok()), 1)


class FixesFromManualReviewTest(unittest.TestCase):
    def test_negated_strong_word(self) -> None:
        r = parse_view_text("豆油期价有望小幅反弹，但缺乏大涨动力。", ["豆油"], [])
        self.assertEqual(r.mag_tier, "weak")
        self.assertEqual(parse_view_text("油价难以大幅上涨", ["原油"], []).mag_tier, "none")

    def test_no_reference_price_is_not_ok(self) -> None:
        r, a = ok("纯苯在5600附近或有止跌反弹。", ref=float("nan"))
        self.assertEqual(a, [])
        self.assertEqual(r.anchors[0].status, "no_ref")


class WordingTest(unittest.TestCase):
    def test_magnitude_words(self) -> None:
        self.assertEqual(parse_view_text("锌价短期或小幅反弹", ["锌"], []).mag_tier, "weak")
        self.assertEqual(parse_view_text("油价或大幅上涨", ["原油"], []).mag_tier, "strong")
        r = parse_view_text("偏弱宽幅震荡", ["X"], [])
        self.assertEqual((r.mag_tier, r.rangebound_word, r.width_word), ("weak", True, "wide"))


if __name__ == "__main__":
    unittest.main()
