import unittest
from types import SimpleNamespace
from unittest.mock import patch

from . import native_direction_claims as rules


def _row(quote, *, target="聚乙烯", matched=None, **overrides):
    return {
        "target_product": target, "quote": quote, "statement": quote, "topic_slot": "cost_profit",
        "stance_type": "fundamental_driver", "assertion_role": "forecast_or_view", "attribution_kind": "author",
        "review_status": "needs_code_repair", "diagnostics": [rules.DIAGNOSTIC], "price_direction": "up",
        "price_implication": "bullish", "horizon_bucket": "unspecified", "strategy_action": "none",
        "price_level": "unknown",
        "evidence": {"source_kind": "native_block", "bboxes": [[0.1, 0.2, 0.9, 0.3]],
                     "matched_text": matched or quote, "block_ids": ["p1-b1"]},
        **overrides,
    }


class NativeDirectionClaimsTest(unittest.TestCase):
    def test_real_source_recovers_the_prior_export_clause(self):
        row = _row(
            "秋季开学和中秋备货，豆油后续库存有望降低，支撑豆油期价上涨。",
            target="豆油",
            matched="出口活动仍在进行，秋季开学和中秋备货，豆油后续库存有望降低，\n支撑豆油期价上涨。",
        )
        reason, parsed = rules.surface(row)
        self.assertEqual(reason, "surface_candidate")
        self.assertEqual(parsed["direction"], "up")
        self.assertTrue(parsed["whole_quote"].startswith("出口活动仍在进行，"))
        self.assertEqual(parsed["price_literal"], "支撑豆油期价上涨")

    def test_real_source_keeps_following_profit_statement_and_uses_price_direction(self):
        row = _row(
            "短期甲醇价格偏弱，预计下游利润继续小幅修复。",
            target="甲醇", price_direction="up", horizon_text="短期", horizon_bucket="short_term",
            matched="和甲醛等开工率持稳。传统下游利润小幅回升但仍偏弱，短期甲醇价格偏\n弱，预计下游利润继续小幅修复。",
        )
        reason, parsed = rules.surface(row)
        self.assertEqual(reason, "surface_candidate")
        self.assertEqual((parsed["direction"], parsed["period"]), ("down", "短期"))
        self.assertIn("预计下游利润继续小幅修复", parsed["whole_quote"])

    def test_condition_and_time_survive_pending_projection(self):
        quote = "若库存继续下降，预计短期聚乙烯价格偏强。"
        row = _row(quote)
        with patch.object(rules, "_proven_quote", return_value=row["evidence"]):
            reason, proof = rules.analyze(row, {}, SimpleNamespace(get_text=lambda: quote))
        self.assertEqual(reason, "source_bound_candidate")
        self.assertFalse(proof["admission"])
        self.assertEqual(proof["fields"]["condition_text"], "若库存继续下降")
        self.assertEqual(proof["fields"]["horizon_text"], "短期")
        self.assertEqual(proof["fields"]["topic_slot"], "price")

    def test_pending_on_support_pressure_attribution_incomplete_and_competing_call(self):
        quotes = (
            "预计成本将对聚乙烯价格形成支撑。",
            "供应增长，预计聚乙烯价格承压。",
            "市场预计聚乙烯价格上涨。",
            "昨日聚乙烯价格上涨。",
            "预计聚乙烯价格上涨，但若库存上升仍可能下跌。",
            "预计聚乙烯价格走强空间有限。",
            "预计聚乙烯价格偏强，聚丙烯价格预计走弱。",
            "预计聚乙烯价格偏强",
            "预计聚丙烯价格偏强。",
            "成本端表现可能不足以带动聚乙烯现货价格走高。",
            "引发后续产区供应担忧，推动聚乙烯期价上涨。",
        )
        for quote in quotes:
            with self.subTest(quote=quote):
                self.assertIsNone(rules.surface(_row(quote))[1])

    def test_physical_prose_detects_missing_leading_clause(self):
        quote = "出口活动仍在进行，秋季开学和中秋备货，豆油后续库存有望降低，支撑豆油期价上涨。"
        physical = SimpleNamespace(get_text=lambda: "需求回顾。中国近期向印度出口大豆油，豆油\n" + quote)
        actual = rules._physical_prose(physical, {"whole_quote": quote})
        self.assertEqual(actual, "中国近期向印度出口大豆油，豆油" + quote)

    def test_corrects_stale_level_and_horizon_from_named_price_predicate(self):
        quote = "供给收缩，预计短期聚乙烯价格低位震荡。"
        row = _row(quote, price_level="high", horizon_text="长期", horizon_bucket="long_term")
        with patch.object(rules, "_proven_quote", return_value=row["evidence"]):
            reason, proof = rules.analyze(row, {}, SimpleNamespace(get_text=lambda: quote))
        self.assertEqual(reason, "source_bound_candidate")
        self.assertEqual(proof["fields"]["price_level"], "low")
        self.assertEqual(proof["fields"]["horizon_text"], "短期")
        self.assertEqual(proof["fields"]["horizon_bucket"], "short_term")
        self.assertEqual(proof["fields"]["price_direction"], "range")

    def test_binding_failure_prevents_proposal(self):
        row = _row("成本抬升下，聚乙烯价格短期偏强。")
        with patch.object(rules, "_proven_quote", return_value=None):
            reason, proof = rules.analyze(row, {}, None)
        self.assertEqual(reason, "physical_source_binding_unproved")
        self.assertIsNone(proof)

    def test_following_sentence_qualifier_withholds_partial_quote(self):
        quote = "预计聚乙烯价格上涨。"
        row = _row(quote, matched=quote + "但这一判断仅适用于假设中的低供应情景。")
        self.assertIsNone(rules.surface(row)[1])


if __name__ == "__main__":
    unittest.main()
