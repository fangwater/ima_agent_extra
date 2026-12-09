import unittest

from .luna_digest_v2_router import bind_quote_to_page
from .same_sentence_comparison_replay import DIAGNOSTIC, analyze


class SameSentenceComparisonReplayTest(unittest.TestCase):
    def test_printed_reference_with_unchanged_scalar(self):
        status, proof = self.check()
        self.assertEqual(status, "source_supported")
        self.assertEqual(proof["fields"], {})
        self.assertEqual(proof["printed_reference"], "较上一日")
        self.assertEqual(proof["printed_scalar"], "-0.48%")

    def test_attached_weekly_observation_qualifies_bare_comparison(self):
        status, proof = self.check(
            source="本周豆粕库存为100万吨，环比减少14.52万吨。",
            quote="环比减少14.52万吨", statement="豆粕库存环比减少14.52万吨。",
            subject="豆粕", metric="库存变化", metric_category="inventory", measure_type="absolute_change",
            comparison_kind="wow", comparison_basis_text="环比", period_text="本周",
            unit="万吨", value=-14.52, raw_value_text="14.52",
        )
        self.assertEqual(status, "source_supported")
        self.assertEqual(proof["printed_reference"], "环比")

    def test_already_attributed_fresh_claim_keeps_values_and_basis(self):
        expected = {"value": -0.48, "comparison_kind": "dod", "comparison_basis_text": "较上一日"}
        status, proof = self.check(**expected, review_status="ready_for_review", diagnostics=[])
        self.assertEqual(status, "not_eligible")
        self.assertIsNone(proof)

    def test_otherwise_code_clean_row_requires_its_own_semantic_proof(self):
        for changes in (
            {"source": "截至11月5日收盘，假设氧化铝主力合约AO2701收于3000元/吨，较上一日-0.48%。"},
            {"source": "截至11月5日收盘，铁矿石主力合约收于3000元/吨，较上一日-0.48%。"},
            {"source": "截至11月5日收盘，氧化铝主力合约AO2701收于3000元/吨，较上一日-0.48%左右。"},
            {"source": "截至11月5日收盘，氧化铝主力合约AO2701收于3000元/吨，日内下跌0.48%。",
             "quote": "日内下跌0.48%"},
            {"period_text": "截至11月6日收盘"},
            {"region": "山西"},
            {"metric": "豆粕收盘价变化"},
            {"source_name": "国家统计局", "source_role": "data_producer"},
            {"comparison_kind": "wow"},
            {"comparison_basis_text": "本周"},
            {"value": 0.48},
            {"asof": "2026-11-06"},
            {"statement": "氧化铝主力合约AO2701较上一日下跌0.48%，收盘为3100元/吨。"},
        ):
            with self.subTest(changes=changes):
                self.assertIsNone(self.check(**changes)[1])

    def check(self, *, source=None, **changes):
        row = {
            "page_number": 1, "subject": "氧化铝主力合约AO2701", "metric": "收盘价变化",
            "metric_category": "price", "kind": "observed", "measure_type": "relative_change", "unit": "%",
            "period_text": "截至11月5日收盘", "comparison_basis_text": "较上一日", "comparison_kind": "dod",
            "quote": "较上一日-0.48%", "statement": "氧化铝主力合约AO2701较上一日下跌0.48%。",
            "value": -0.48, "raw_value_text": "0.48", "review_status": "needs_code_repair",
            "diagnostics": [DIAGNOSTIC], "source_role": "unknown", **changes,
        }
        text = source or "截至11月5日收盘，氧化铝主力合约AO2701收于3000元/吨，较上一日-0.48%。"
        page = {"page_number": 1, "blocks": [{"id": "p1-b1", "bbox": [.1, .2, .9, .3], "text": text}]}
        row["evidence"] = bind_quote_to_page(row["quote"], page)
        return analyze(row, page, {1: page})
