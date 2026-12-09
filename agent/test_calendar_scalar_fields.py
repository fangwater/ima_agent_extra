import unittest

from .calendar_scalar_fields import DIAGNOSTIC, decision
from .historical_calendar_scalar_revision import reconcile_calendar_scalars
from .luna_digest_v2_router import bind_quote_to_page


def _row(quote, statement, value, subject, **extra):
    defaults = {
        "page_number": 1, "subject": subject, "kind": "observed", "metric": "供需状态",
        "measure_type": "qualitative_state", "value": str(value), "raw_value_text": str(value),
        "unit": None, "quote": quote, "statement": statement, "review_status": "needs_code_repair",
        "diagnostics": [DIAGNOSTIC], "comparison_kind": "unknown",
    }
    return {**defaults, **extra}


def _proof(row, source=None):
    page = {"page_number": 1, "blocks": [{"id": "p1-b1", "text": source or row["quote"], "bbox": [.1, .1, .9, .2]}]}
    return decision(row, bind_quote_to_page(row["quote"], page), page)


class CalendarScalarFieldsTests(unittest.TestCase):
    def test_historical_reference_year_is_not_copper_inventory(self):
        row = _row("降至2024 年1 月以来最低水平", "上期所仓库铜库存降至2024年1月以来最低水平。", 2024, "上期所仓库铜库存")
        source = "3、上期所仓库铜库存上周下降近24.1%降至2024 年1 月以来最低水平。"
        proof = _proof(row, source)
        self.assertEqual(proof["calendar_literal"], "2024年1月")
        self.assertEqual(proof["fields"], {"value": None, "unit": None, "raw_value_text": None})
        self.assertIn("24.1%", proof["source_span"])
        self.assertEqual(proof["diagnostics"], [DIAGNOSTIC])

    def test_delivery_policy_forecast_quarter_and_previous_year_are_dates(self):
        examples = [
            (_row("并计划\n于2027年初先行发放部分配额", "印尼计划于2027年初先行发放部分配额。",
                  2027, "印尼镍矿", kind="estimate", unit="年初"), "2027年初"),
            (_row("仍高于 2025 年同期（去年 11 月末已归零）", "白糖仓单仍高于2025年同期，去年11月末已归零。",
                  2025, "白糖仓单", comparison_kind="yoy", unit="年"), "2025年"),
            (_row("11 月20 日，陈棉仓单集中注销", "11月20日陈棉仓单集中注销。",
                  20, "陈棉仓单", unit="日"), "11月20日"),
            (_row("乙二醇库存11 月由此前的累库转为小幅去库", "乙二醇库存11月由此前累库转为小幅去库。",
                  11, "乙二醇库存", unit="月"), "11月"),
        ]
        for row, literal in examples:
            with self.subTest(literal):
                proof = _proof(row)
                self.assertEqual(proof["calendar_literal"], literal)
                self.assertNotIn("comparison_kind", proof["fields"])
                self.assertNotIn("period_text", proof["fields"])

    def test_real_duration_and_contract_month_remain_pending(self):
        cases = [
            ("已连续10个月处于扩张区间", 10, "个月"),
            ("当前工业库存处于近8年高位", 8, "年"),
            ("库存高位连续2周累库", 2, "周"),
            ("UR01合约20日均线向上", 20, "日"),
            ("WTI 12月合约今日到期", 12, "月"),
            ("电厂当前库存约11万吨", 11, "万吨"),
            ("预计4月后迎来减产", 4, "月后"),
            ("库存回到2025年2月29日的水平", 2025, "年"),
            ("11月库存降至11.0万吨", 11, "月"),
            ("2027年配额将降至2027万吨", 2027, "年"),
        ]
        for text, value, unit in cases:
            with self.subTest(text):
                self.assertIsNone(_proof(_row(text, text, value, "库存", unit=unit)))

    def test_no_borrowing_a_different_day_or_clause(self):
        for quote, statement, source in (
            ("11月20日陈棉仓单集中注销", "11月13日陈棉仓单集中注销。", None),
            ("11月库存停工", "11月库存停工。", "预计持续11月库存停工。"),
            ("预计2027年初发放配额", "预计2027年末发放配额。", None),
            ("11月库存趋紧", "11月印尼镍矿配额下调。", None),
        ):
            with self.subTest(quote=quote, statement=statement):
                self.assertIsNone(_proof(_row(quote, statement, 2027 if "2027" in quote else 11, "棉纱"), source))

    def test_irrelevant_claims_leave_file_unopened(self):
        row = _row("11月库存持稳", "11月库存持稳。", 11, "库存", review_status="verified")
        facts = [row]
        self.assertIs(reconcile_calendar_scalars(facts, {1: {}}, "missing.pdf", "not-a-digest"), facts)
