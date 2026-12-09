import unittest

from .luna_digest_v2_router import bind_quote_to_page
from .printed_futures_observation_window import DIAGNOSTIC, decision


class PrintedFuturesObservationWindowTest(unittest.TestCase):
    def test_period_and_direction_are_proved_without_a_reference(self):
        result = self.check()
        self.assertIsNotNone(result)
        self.assertEqual(result["printed_observation_window"], "当日")
        self.assertEqual(result["printed_percentage"], "-2.10%")
        self.assertEqual(result["fields"], {"comparison_kind": "unknown", "comparison_basis_text": None})

    def test_previous_trading_session_can_qualify_the_return_window(self):
        result = self.check(
            source="纯碱05合约上一交易日上涨0.91%。", subject="纯碱05合约",
            quote="纯碱05合约上一交易日上涨0.91%", statement="纯碱05合约上一交易日上涨0.91%。",
            value=0.91, raw_value_text="0.91%", period_text=None, comparison_basis_text="上一交易日",
        )
        self.assertIsNotNone(result)
        self.assertEqual(result["printed_observation_window"], "上一交易日")

    def test_current_projection_uses_the_same_proof_without_a_stale_diagnostic(self):
        ordinary = {"review_status": "ready_for_review", "diagnostics": []}
        self.assertIsNone(self.check(**ordinary))
        self.assertIsNotNone(self.check(fresh=True, **ordinary))
        self.assertIsNone(self.check(fresh=True, **ordinary, comparison_kind="unknown", comparison_basis_text=None))
        self.assertIsNone(self.check(
            fresh=True, **ordinary,
            source="截至10月29日收盘，天然橡胶主力合约价格较前一交易日下跌2.10%。",
            quote="较前一交易日下跌2.10%", statement="天然橡胶主力合约较前一交易日下跌2.10%。",
            comparison_basis_text="较前一交易日",
        ))

    def test_explicit_comparator_wrong_owner_and_bad_direction_hold(self):
        for changes in (
            {"source": "截至10月29日收盘，天然橡胶主力合约收盘价19155元/吨，较前一日当日涨跌幅-2.10%。"},
            {"source": "截至10月29日收盘，天然橡胶主力合约收盘价19155元/吨，当日涨跌幅-2.10%，以昨收价计算。"},
            {"source": "截至10月29日收盘，沪胶次月合约收盘价19155元/吨，当日涨跌幅-2.10%。"},
            {"statement": "天然橡胶主力合约当日涨幅为2.10%。"},
            {"statement": "截至10月30日收盘，天然橡胶主力合约当日跌幅2.10%。"},
            {"statement": "天然橡胶主力合约当日跌幅2.10%，收盘价为19200元/吨。"},
            {"comparison_basis_text": "上一交易日收盘价"},
            {"period_text": "10月30日"}, {"value": 2.10},
            {"diagnostics": [], "comparison_kind": "unknown", "comparison_basis_text": None},
        ):
            with self.subTest(changes=changes):
                self.assertIsNone(self.check(**changes))

    def check(self, *, source=None, fresh=False, **changes):
        row = {
            "subject": "天然橡胶主力合约", "metric": "当日涨跌幅", "metric_category": "price",
            "page_number": 1, "kind": "observed", "measure_type": "relative_change", "unit": "%",
            "quote": "当日涨跌幅-2.10%", "statement": "天然橡胶主力合约当日跌幅2.10%。",
            "value": -2.10, "raw_value_text": "2.10%", "period_text": "10月29日",
            "comparison_kind": "dod", "comparison_basis_text": "当日", "source_role": "unknown",
            "review_status": "needs_code_repair", "diagnostics": [DIAGNOSTIC], **changes,
        }
        text = source or "截至10月29日收盘，天然橡胶主力合约收盘价19155元/吨，当日涨跌幅-2.10%。"
        page = {"page_number": 1, "blocks": [{"id": "p1-b1", "bbox": [.1, .2, .9, .3], "text": text}]}
        row["evidence"] = bind_quote_to_page(row["quote"], page)
        return decision(row, page, {1: page}, fresh=fresh)
