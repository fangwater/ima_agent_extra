import unittest

from agent.verbatim_view_fields import recover


class VerbatimViewFieldTests(unittest.TestCase):
    page = {"page_number": 2}

    def row(self, quote, statement, **extra):
        return {
            "page_number": 2, "quote": quote, "statement": statement,
            "subject": "钢铁企业盈利", "target_product": "钢材", "topic_slot": "cost_profit",
            "assertion_role": "forecast_or_view", "attribution_kind": "author",
            "stance_type": "fundamental_driver", "strategy_action": "none",
            "direction": "up", "metric_direction": "up", "price_implication": "bullish",
            "horizon_text": "中期", "horizon_bucket": "medium_term",
            "diagnostics": ["profit_outlook_not_target_price"], **extra,
        }

    def outcome(self, row, proof=None):
        evidence = {
            "page_number": 2, "source_kind": "native_block", "bboxes": [[0, 0, 1, 1]], "block_ids": ["p2-b6"],
            "matched_text": proof or row["quote"],
        }
        return recover(row, evidence, self.page, {2: self.page})

    def test_medium_term_margins_do_not_encode_product_price(self):
        quote = "中期随着行业供需结构优化趋势，钢铁企业盈利仍有望修复"
        statement = "中期行业供需结构优化趋势下，钢铁企业盈利仍有望修复。"
        row = self.row(quote, statement)
        self.assertEqual(self.outcome(row, "钢铁行业面临供需双弱。" + quote + "，重视钢铁板块估值。"),
                         {"price_implication": "unknown"})
        for change in ({"horizon_text": "短期"}, {"horizon_bucket": "long_term"}, {"target_product": "铁矿石"},
                       {"attribution_kind": "external"}, {"condition_text": "若价格上涨"}):
            self.assertEqual(self.outcome({**row, **change}), {})
        self.assertEqual(self.outcome(row, quote + "，但只在需求回暖时兑现。"), {})
        self.assertEqual(self.outcome(row, "市场传言称，" + quote + "。"), {})

    def test_condition_restores_an_omitted_external_cost_prerequisite(self):
        row = self.row(
            "如果后续地缘冲突缓和，油价、运价回落企稳，炼化行业盈利有望迎来改善。",
            "若地缘冲突缓和、油价和运价回落企稳，炼化行业盈利有望改善。",
            subject="炼化行业盈利", target_product="炼化", condition_text="如果后续地缘冲突缓和",
            horizon_text=None, horizon_bucket="unspecified",
        )
        self.assertEqual(self.outcome(row), {
            "price_implication": "unknown", "condition_text": "如果后续地缘冲突缓和，油价、运价回落企稳",
        })
        self.assertEqual(self.outcome({**row, "statement": "若地缘冲突缓和，预计炼化行业盈利改善。"}), {})
        self.assertEqual(self.outcome({**row, "quote": row["quote"].replace("有望", "未必")}), {})
        different_product_price = {
            **row, "quote": row["quote"].replace("油价、运价", "炼化产品价格、运价"),
            "statement": row["statement"].replace("油价和运价", "炼化产品价格和运价"),
        }
        self.assertEqual(self.outcome(different_product_price), {})

    def test_price_implication_requires_exact_explicit_price_and_period(self):
        quote = "预计短期焦煤现货价格将上涨。"
        row = self.row(
            quote, quote, target_product="焦煤", subject="焦煤价格", topic_slot="price", stance_type="price_outlook",
            horizon_text="短期", horizon_bucket="short_term", price_direction="up", price_implication="bearish",
            diagnostics=["price_implication_contradicts_price_direction"],
        )
        self.assertEqual(self.outcome(row), {"price_implication": "bullish"})
        for alternative in ("预计短期焦炭现货价格将上涨。", "预计短期焦煤现货价格难以上涨。",
                            "预计中期焦煤现货价格将上涨。", "预计短期焦煤现货价格将上涨，但涨幅受限。"):
            self.assertEqual(self.outcome({**row, "quote": alternative, "statement": alternative}), {})
