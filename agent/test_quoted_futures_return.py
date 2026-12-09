import unittest

from agent.luna_digest_v2_router import bind_quote_to_page
from agent.quoted_futures_return import decision


class QuotedFuturesReturnTest(unittest.TestCase):
    def bind(self, **changes):
        row = {
            "item_id": "fixture",
            "page_number": 1,
            "subject": "中证500股指",
            "metric": "当月合约周度涨跌幅",
            "kind": "observed",
            "metric_category": "price",
            "measure_type": "rate_change",
            "unit": "%",
            "value": "0.80",
            "raw_value_text": "0.80%",
            "comparison_kind": "wow",
            "comparison_basis_text": "周度",
            "period_text": "截至12月4日",
            "review_status": "needs_code_repair",
            "diagnostics": ["rate_change_requires_percentage_points_or_bp"],
            "quote": "IC当月合约周度上涨0.80%至6358点",
            "statement": "IC当月合约周度上涨0.80%。",
            **changes,
        }
        page = {
            "page_number": 1,
            "blocks": [{"text": "截至12月4日，"+row["quote"]+"。", "bbox": [.1,.1,.8,.2], "id": "p1-b1"}],
        }
        evidence = bind_quote_to_page(row["quote"], page)
        return row, evidence, page

    def test_observation_window_is_not_an_unprinted_base(self):
        proof = decision(*self.bind())
        self.assertEqual(proof["fields"], {
            "measure_type": "relative_change",
            "comparison_kind": "unknown",
            "comparison_basis_text": None,
        })
        self.assertEqual(proof["closing_level_in_same_clause"], "6358")
        self.assertEqual(proof["printed_observation_window"], "周度")
        self.assertIsNone(proof["printed_comparator"])

    def test_explicit_reference_and_close_are_separate(self):
        proof = decision(*self.bind(
            quote="IC当月合约较上周上涨0.80%至6358点",
            statement="IC当月合约较上周上涨0.80%。",
            comparison_basis_text="较上周",
        ))
        self.assertEqual(proof["fields"]["comparison_basis_text"], "较上周")
        self.assertEqual(proof["fields"]["comparison_kind"], "wow")

    def test_holds_wrong_instrument_negative_sign_or_point_difference(self):
        for change in (
            {"subject": "中证1000股指"},
            {"statement": "IM当月合约周度上涨0.80%。"},
            {"value": "-0.80"},
            {"quote": "IC当月合约周度上涨0.80个百分点"},
            {"metric": "当月合约基差涨幅"},
            {"quote": "IC当月合约预期上涨0.80%至6358点"},
            {"statement": "IC当月合约周度上涨0.80%至6600点。"},
            {"comparison_basis_text": "2026年初"},
            {"quote": "IC主力合约周度上涨0.80%至6358点"},
        ):
            with self.subTest(change=change):
                self.assertIsNone(decision(*self.bind(**change)))

    def test_rejects_wrong_contract_ticker_or_false_original_scope(self):
        wrong = self.bind(
            subject="焦煤",
            metric="焦煤主力日内涨幅",
            quote="焦煤主力（J2701合约）日内收涨0.80%",
            statement="焦煤主力日内收涨0.80%。",
            comparison_basis_text=None,
        )
        self.assertIsNone(decision(*wrong))
        row, evidence, page = self.bind()
        page["blocks"][0]["text"] = "预计，" + row["quote"] + "。"
        self.assertIsNone(decision(row, bind_quote_to_page(row["quote"], page), page))
        row, evidence, page = self.bind()
        self.assertIsNone(decision(row, {**evidence, "source_kind": "ocr_line"}, page))
