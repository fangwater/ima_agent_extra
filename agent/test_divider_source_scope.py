import unittest

from . import divider_source_scope as scope, ruled_two_sided_volatility_risk as risk
from .price_read_protection import UNPROVEN, price_evidence_hold


class DividerSourceScopeTest(unittest.TestCase):
    def test_short_literal_requires_one_larger_bound_native_context(self):
        row = {"quote": "操作上建议回调买入", "evidence": {
            "source_kind": "native_block", "matched_text": "回调，操作上建议\n回调买入，钯金补",
        }}
        self.assertTrue(scope.contextual_short_candidate(row))
        for context in ("操作上建议回调买入", "操作上建议回调买入，操作上建议回调买入"):
            with self.subTest(context=context):
                self.assertFalse(scope.contextual_short_candidate({
                    **row, "evidence": {**row["evidence"], "matched_text": context},
                }))

    def test_hold_keeps_original_fields_and_alternative_location(self):
        original = {
            "quote": "铂金市场处于连续第三年的结构性短缺状态", "price_direction": "up",
            "price_implication": "bullish", "review_status": "code_validated", "diagnostics": ["previous_flag"],
            "evidence": {"source_kind": "native_block", "page_number": 17},
        }
        physical = {"quote_scope": {"alternate_matches": [{"page_number": 22}]}}
        pending = scope.pending(original, physical)
        self.assertEqual(pending["review_status"], "needs_code_repair")
        self.assertEqual(pending["evidence"], original["evidence"])
        self.assertEqual(pending["price_direction"], "up")
        self.assertEqual(pending["price_implication"], "bullish")
        self.assertEqual(pending["diagnostics"], [scope.REBIND_DIAGNOSTIC, UNPROVEN, "previous_flag"])
        self.assertEqual(price_evidence_hold(pending), "unproven")
        self.assertEqual(pending["code_repairs"][-1]["source_proof"], physical)
        self.assertFalse(scope.candidate(pending))


class VolatilityRiskSummaryTest(unittest.TestCase):
    quote = "随着监管加强风控措施多头在积累了较大获利时可能逢高止盈导致短期价格双向波动风险较大"

    def test_restore_one_omitted_conditional_mechanism(self):
        printed = risk._TRIGGER.fullmatch(self.quote)
        self.assertIsNotNone(printed)
        short = "监管风控加强且多头获利较大，短期价格双向波动风险较大。"
        self.assertTrue(risk._statement_supported({"statement": short}, printed))
        for unsupported in (
            short.replace("短期", "长期"),
            short.replace("多头", "空头"),
            short + "建议锁仓。",
            short.replace("双向波动风险较大", "偏强震荡"),
        ):
            with self.subTest(statement=unsupported):
                self.assertFalse(risk._statement_supported({"statement": unsupported}, printed))
