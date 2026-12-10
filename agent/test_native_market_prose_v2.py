from types import SimpleNamespace
import unittest
from unittest.mock import patch

from . import native_market_prose_v2 as rules
from .non_price_backlog_triage import DIAGNOSTIC


def _row(quote, *, target="豆粕", matched=None, **overrides):
    evidence = {"source_kind": "native_block", "block_ids": ["p1-b1"],
                "bboxes": [[.1, .2, .9, .3]], "matched_text": matched or quote}
    return {
        "quote": quote, "statement": quote, "target_product": target, "topic_slot": "supply",
        "stance_type": "fundamental_driver", "assertion_role": "forecast_or_view", "attribution_kind": "author",
        "review_status": "needs_code_repair", "diagnostics": [DIAGNOSTIC], "strategy_action": "none",
        "evidence": evidence, **overrides,
    }


class NativeMarketProseTest(unittest.TestCase):
    def test_printed_internal_qualifier_is_preserved(self):
        quote = "豆粕库存维持低位，短期豆粕现货价格受供应偏少影响相对偏强。"
        reason, proof = rules.surface(_row(quote))
        self.assertEqual(reason, "surface_candidate")
        self.assertEqual(proof["kind"], "direction")
        self.assertEqual(proof["period"], "短期")
        self.assertIn("受供应偏少影响相对偏强", proof["literal"])

    def test_scoped_compound_condition_kept_in_price_effect(self):
        quote = "若后续精炼锌出口空间打开、国内社会库存未出现显著累库，锌价下方仍存在支撑。"
        row = _row(quote, target="锌")
        self.assertEqual(rules.surface(row)[1]["condition"], quote.split("，")[0])
        with patch.object(rules, "_proven_quote", return_value=row["evidence"]):
            reason, proof = rules.analyze(row, {}, SimpleNamespace(get_text=lambda: quote))
        self.assertEqual(reason, "source_bound_candidate")
        self.assertEqual(proof["fields"]["price_implication"], "bullish")
        self.assertIsNone(proof["fields"]["price_direction"])
        self.assertFalse(proof["admission"])

    def test_real_causal_clipping_uses_complete_physical_quote(self):
        quote = "库存去化，对菜油价格形成支撑"
        full = "国内菜籽供应收紧，库存去化，对菜油价格形成支撑，继续关注菜籽买船。"
        row = _row(quote, target="菜油", matched="库存去化，对菜油价格形成支撑")
        with (patch.object(rules, "_proven_quote", return_value=row["evidence"]),
              patch.object(rules, "_proof", return_value=row["evidence"]),
              patch.object(rules, "_literal_span", return_value=full)):
            reason, proof = rules.analyze(row, {}, SimpleNamespace(get_text=lambda: full))
        self.assertEqual(reason, "source_bound_candidate")
        self.assertEqual(proof["fields"]["quote"], full)
        self.assertEqual(proof["archived_evidence"], row["evidence"])

    def test_two_opposite_influences_keep_the_same_market_as_two_sided(self):
        quote = "低库存支撑豆粕价格，但后续供应预期压制豆粕价格。"
        row = _row(quote)
        with patch.object(rules, "_proven_quote", return_value=row["evidence"]):
            reason, result = rules.analyze(row, {}, SimpleNamespace(get_text=lambda: quote))
        self.assertEqual(reason, "source_bound_candidate")
        self.assertEqual(result["fields"]["price_implication"], "two_sided")
        self.assertIsNone(result["fields"]["price_direction"])
        self.assertEqual([x["kind"] for x in result["semantics"]["focals"]], ["support", "pressure"])

    def test_implicit_market_requires_a_source_bound_target(self):
        quote = "库存维持低位，期价预计偏强。"
        row = _row(quote)
        reason, result = rules.surface(row)
        self.assertEqual(reason, "surface_candidate")
        self.assertTrue(result["needs_scope"])
        with (patch.object(rules, "_proven_quote", return_value=row["evidence"]),
              patch.object(rules, "product_scope", return_value=None)):
            reason, proof = rules.analyze(row, {}, SimpleNamespace(get_text=lambda: quote))
        self.assertEqual(reason, "implicit_market_owner_unproved")
        self.assertIsNone(proof)

    def test_short_headline_requires_explicit_target_price_subject_and_preserves_statement(self):
        quote = "铜：内外库存增加，价格承压"
        _, parsed = rules.surface(_row(quote, target="铜"))
        self.assertEqual(parsed["headline_product"], "铜")
        self.assertEqual(parsed["kind"], "pressure")
        wrong_owner, _ = rules.surface(_row(quote, target="锌"))
        self.assertEqual(wrong_owner, "wrong_priced_heading")

    def test_price_risks_and_market_conflicts_remain_pending(self):
        cases = (
            "第二季度供给减少，市场预计豆粕期价上涨。",
            "国内供应改善不足以支撑豆粕价格。",
            "国内供应改善，预计豆粕期价上涨，后期或将在3000附近震荡。",
            "国内库存增加，压制玉米价格。",
            "因此我们认为中长期价格仍然偏弱，对豆粕支撑乏力。",
            "国内库存增加，预计豆粕主力合约价格下行。",
            "昨日去库带动豆粕价格上涨。",
            "国内需求偏弱，豆粕价格上涨空间受限，但若库存减少反弹幅度或超预期。",
            "国内需求偏弱，或压制豆粕价格，但可能支撑豆粕期货价格。",
        )
        for quote in cases:
            with self.subTest(quote=quote):
                self.assertIsNone(rules.surface(_row(quote))[1])

    def test_unspecified_alloy_grade_is_not_inferred(self):
        quote = "利废企业产能利用率有下滑风险，为铝合金价格提供支撑。"
        self.assertIsNone(rules.surface(_row(quote, target="铸造铝合金"))[1])

    def test_handled_but_unfinished_document_remains_pending(self):
        quote = "库存去化，对菜油价格形成支撑"
        row = _row(quote, target="菜油")
        with patch.object(rules, "_proven_quote", return_value=row["evidence"]):
            reason, proof = rules.analyze(row, {}, SimpleNamespace(get_text=lambda: quote))
        self.assertEqual(reason, "complete_printed_prose_unproved")
        self.assertIsNone(proof)


if __name__ == "__main__":
    unittest.main()
