import unittest

from .comparison_claim_recovery import recover
from .luna_digest_v2_router import bind_quote_to_page


_UNSUPPORTED_WEEKLY = ["comparison_frequency_not_explicit"]


def page(*texts):
    return {
        "page_number": 6,
        "blocks": [
            {"id": f"p6-b{i}", "bbox": (.2, .16 + i * .03, .9, .18 + i * .03), "text": text}
            for i, text in enumerate(texts)
        ],
    }


def attempt(row, source, diagnostics=_UNSUPPORTED_WEEKLY):
    return recover(row, bind_quote_to_page(row["quote"], source), source, diagnostics)


class ComparisonClaimRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.lme = {
            "kind": "observed", "subject": "铝", "metric": "LME铝价格涨幅", "metric_category": "price",
            "measure_type": "relative_change", "unit": "%", "raw_value_text": "2.48%", "value": "2.48",
            "period_text": "本周", "asof": None, "source_name": None, "source_role": "unknown",
            "comparison_kind": "wow", "comparison_basis_text": "本周",
            "statement": "LME铝本周上涨2.48%。", "quote": "铝上涨2.48%",
        }
        self.source = page(
            "基本金属方面：本周LME 铜上涨1.01%、铝上涨2.48%、锌下跌0.15%、铅上",
            "涨1.75%、锡上涨0.89%。", "图表5：LME 铝价格(美元/吨)",
        )

    def test_week_window_does_not_imply_previous_week(self):
        row = {**self.lme, "subject": "铜", "metric": "LME铜价格涨幅", "quote": "本周LME 铜上涨1.01%",
               "statement": "LME铜本周上涨1.01%。", "raw_value_text": "1.01%", "value": "1.01"}
        changes, quote = attempt(row, self.source)
        self.assertEqual(changes, {"comparison_kind": "unknown", "comparison_basis_text": None})
        self.assertTrue(quote.startswith("本周LME"))
        self.assertTrue(bind_quote_to_page(quote, self.source))
        self.assertEqual(self.lme["period_text"], "本周")

    def test_independent_chart_caption_does_not_prove_body_venue(self):
        source = page(self.source["blocks"][0]["text"], self.source["blocks"][1]["text"])
        self.assertIsNone(attempt(self.lme, source))
        self.assertIsNone(attempt(self.lme, self.source))
        conflicting = page(*(block["text"] for block in self.source["blocks"]), "图表6：SHFE铝价格(元/吨)")
        self.assertIsNone(attempt(self.lme, conflicting))
        changed = {**self.lme, "metric": "SHFE铝价格涨幅", "statement": "SHFE铝本周上涨2.48%。"}
        self.assertIsNone(attempt(changed, self.source))

    def test_parallel_values_bind_by_order_and_maintain_scope(self):
        quote = "LME铜、铝价格分别上涨1.01%、2.48%"
        row = {**self.lme, "quote": quote}
        source = page("本周" + quote + "。")
        self.assertEqual(attempt(row, source)[0], {"comparison_kind": "unknown", "comparison_basis_text": None})
        wrong_order = {**row, "raw_value_text": "1.01%", "value": "1.01", "statement": "LME铝本周上涨1.01%。"}
        self.assertIsNone(attempt(wrong_order, source))
        malformed = quote.replace("1.01%、", "")
        self.assertIsNone(attempt({**row, "quote": malformed}, page("本周" + malformed + "。")))

    def test_comparator_sign_asof_and_inferred_statement_are_rejected(self):
        source = page("基本金属方面：本周LME铝上涨2.48%。")
        self.assertIsNotNone(attempt(self.lme, source))
        for changes in (
            {"value": "-2.48"}, {"asof": "2026-12-07"}, {"period_text": "12月4日当周"},
            {"statement": "LME铝较上周上涨2.48%。"}, {"source_name": "某机构"}, {"subject": "铜"},
        ):
            with self.subTest(changes=changes):
                self.assertIsNone(attempt({**self.lme, **changes}, source))
        left = self.source["blocks"][0]["text"].replace("本周", "本周较上周")
        self.assertIsNone(attempt(self.lme, page(left, *(b["text"] for b in self.source["blocks"][1:]))))

    def test_explicit_weekday_benchmark_preserves_product_and_actual_period(self):
        row = {
            **self.lme, "subject": "草甘膦", "metric": "95%草甘膦原粉市场均价",
            "raw_value_text": "3.03%", "value": "-3.03",
            "period_text": "本周（2026.11.27-2026.12.3）",
            "comparison_basis_text": "较上周四下跌803 元/吨",
            "statement": "95%草甘膦原粉市场均价跌幅3.03%。",
            "quote": "较上周四下跌803 元/吨，跌幅3.03%。",
        }
        section = "①本周（2026.11.27-2026.12.3）草甘膦市场疲软，价格大幅下滑。"
        evidence = "95%草甘膦原粉市场均价为25778 元/吨，" + row["quote"]
        source = page(section + evidence)
        changes, quote = attempt(row, source)
        self.assertEqual(changes, {"comparison_kind": "explicit_reference", "comparison_basis_text": "较上周四"})
        self.assertTrue(quote.startswith("95%草甘膦原粉"))
        self.assertIsNone(attempt({**row, "metric": "5%草甘膦原粉市场均价"}, source))
        self.assertIsNone(attempt(row, page(section.replace("草甘膦", "联苯菊酯") + evidence)))
