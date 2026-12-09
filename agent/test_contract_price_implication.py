"""Dated futures forecasts must agree with the stored product, contract and price direction."""
import unittest
from agent.price_implication import derived_price_implication


class DatedContractCall(unittest.TestCase):
    def test_final_balanced_advice_and_contract_range_counterexample(self):
        quote = "短线波动加剧，多空分歧较大，可持续观望。"
        row = dict(quote=quote, statement="短线波动加剧、多空分歧较大，建议继续观望。", subject="黄金",
                   target_product="黄金", stance_type="trading_strategy", topic_slot="price", direction="unknown",
                   price_direction=None, price_implication="unknown", page_number=1, attribution_kind="author",
                   review_status="code_validated", evidence={"matched_text":"沪金跌破800关口支撑。" + quote,
                       "source_kind":"native_block", "page_number":1, "block_ids":["p1-b1"], "bboxes":[[.1,.1,.9,.3]]})
        self.assertEqual(derived_price_implication(row), "two_sided")
        for text in ("沪金需观望。" + quote + "08合约宽幅区间运行。", "沪金震荡。" + quote,
                     "黄金和白银：" + quote, "沪金：如果通胀走高，" + quote):
            self.assertIsNone(derived_price_implication({**row, "evidence":{**row["evidence"], "matched_text":text}}))
        self.assertIsNone(derived_price_implication({**row, "statement":"黄金或将偏弱运行。"}))

    def test_single_dated_forecast_and_counterexamples(self):
        q = "预期，6 月11 日，锡期货主力合约SN2607 大概率将宽幅震荡，支撑位396300 和390000 元/吨，阻力位404800 和410000 元/吨。"
        row = dict(quote=q, statement="6月11日锡期货SN2607合约大概率宽幅震荡。", target_product="锡",
                   contract="SN2607", stance_type="price_outlook", topic_slot="price", direction="range",
                   price_direction="range", price_implication="unknown", page_number=17, attribution_kind="author",
                   review_status="code_validated", evidence={"matched_text":q, "page_number":17,
                       "source_kind":"native_block", "block_ids":["p17-b5"], "bboxes":[[.09,.61,.91,.65]]})
        self.assertEqual(derived_price_implication(row), "range")
        for overrides in ({"attribution_kind":"cited_source"}, {"target_product":"氧化铝"}, {"contract":"SN2608"},
                          {"price_direction":"down"}, {"direction":"up"}, {"topic_slot":"inventory"},
                          {"statement":row["statement"].replace("11日","12日")}, {"condition_text":"若库存下降"},
                          {"evidence":{**row["evidence"], "page_number":16}}):
            self.assertIsNone(derived_price_implication({**row, **overrides}))
