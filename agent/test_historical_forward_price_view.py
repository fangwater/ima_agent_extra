import unittest

from agent.historical_forward_price_view import decision, screen
from agent.luna_digest_v2_router import bind_quote_to_page


class HistoricalForwardPriceViewTests(unittest.TestCase):
    def scenario(self, quote, statement, source=None, **extra):
        page = {"page_number": 5, "text": source or quote, "blocks": [
            {"id": "p5-b1", "text": source or quote, "bbox": [0.1, 0.2, 0.9, 0.31]},
        ]}
        row = {
            "page_number": 5, "review_status": "needs_code_repair", "kind": "forecast",
            "diagnostics": ["non_price_topic_cannot_assert_price_direction"],
            "target_product": "螺纹钢", "subject": "螺纹钢价格", "topic_slot": "supply",
            "attribution_kind": "author", "assertion_role": "forecast_or_view",
            "stance_type": "fundamental_driver", "strategy_action": "none",
            "metric_direction": "loose_or_build", "direction": "down",
            "price_direction": "down", "price_implication": "bearish",
            "horizon_bucket": "unspecified", "quote": quote, "statement": statement, **extra,
        }
        return row, bind_quote_to_page(quote, page), page, {5: page}

    def test_real_rebar_passage_preserves_named_forecast_and_external_input_roles(self):
        quote = (
            "螺纹钢维持弱平衡。当前处于传统用钢淡季，高温、多雨天气拖累工地施工，地产基建需求乏力，"
            "终端采购仅维持刚需，市场成交清淡，社会库存缓慢累积。钢厂炼钢利润持续压缩，部分高炉主动减产检修，"
            "供给小幅收缩，但难以扭转需求弱势。原料端铁矿、焦煤价格走弱，对钢价形成一定成本拖累。"
            "供需偏弱格局下螺纹下行压力仍存，价格预计震荡偏弱运行。"
        )
        statement = "淡季需求乏力、库存缓慢累积，供给收缩难抵需求弱势；供需偏弱，螺纹下行压力仍存。"
        result = decision(*self.scenario(quote, statement))
        self.assertEqual(result["fields"]["statement"], quote)
        self.assertEqual(result["fields"]["price_direction"], None)
        self.assertEqual(result["fields"]["metric_direction"], "unknown")
        self.assertIn("stock_build", result["source_proof"]["physical_cues"])
        self.assertEqual(result["source_proof"]["price_conclusion"]["shape"], "震荡偏弱")

    def test_single_bound_condition_and_horizon_survive_the_reconstruction(self):
        quote = "若检修计划落地，螺纹供应减少、需求偏弱，预计螺纹钢价格短期震荡偏弱。"
        statement = "如果检修计划落地，螺纹供给下降、需求疲软，预计短期螺纹价格震荡偏弱。"
        args = self.scenario(
            quote, statement, condition_text="若检修计划落地", horizon_text="短期", horizon_bucket="short_term",
        )
        result = decision(*args)
        self.assertEqual(result["source_proof"]["condition"], "检修计划落地")
        self.assertNotIn("condition_text", result["fields"])
        self.assertNotIn("horizon_text", result["fields"])
        self.assertIsNone(decision(*self.scenario(
            quote, statement, condition_text="若检修", horizon_text="短期", horizon_bucket="short_term",
        )))

    def test_cross_market_history_conditions_and_contents_cannot_be_reconstructed(self):
        quote = "螺纹供需偏弱，预计螺纹钢价格震荡偏弱。"
        self.assertIsNone(decision(*self.scenario(quote, quote, source="观点与策略\n" + quote + "\n15")))
        self.assertIsNone(decision(*self.scenario(quote, quote, source="某机构认为：" + quote)))
        self.assertIsNone(decision(*self.scenario(quote, quote, source=quote + "但仅限需求下降时。")))
        history = "昨日螺纹价格收涨，螺纹供应宽松，预计螺纹钢价格震荡偏弱。"
        self.assertIsNone(decision(*self.scenario(history, history)))
        divergent = "螺纹供需偏弱，短期价格偏强，但将螺纹钢价格震荡偏弱。"
        self.assertIsNone(decision(*self.scenario(divergent, divergent)))
        oxide = "氧化铝供应宽松，矿价预计震荡下行，预计氧化铝价格震荡偏弱。"
        self.assertIsNone(decision(*self.scenario(
            oxide, oxide, target_product="氧化铝", subject="氧化铝",
        )))
        row, *_ = self.scenario(quote, quote.replace("供需偏弱", "库存累积"))
        self.assertEqual(screen(row), "summary_driver_unproved")

    def test_cover_byline_and_market_logic_both_bind_the_same_author(self):
        quote = "当前鸡蛋供给充足，市场消化速度一般，库存持续增加，预计现货价格短期稳中偏弱运行。"
        statement = "鸡蛋供应充足、库存继续增加，预计现货短期稳中偏弱。"
        row, proof, page, pages = self.scenario(
            quote, statement, source="【市场逻辑】\n" + quote + "供给来看，其他信息另列。",
            target_product="鸡蛋", subject="鸡蛋价格", attribution_name="张晓君",
            horizon_text="短期", horizon_bucket="short_term",
        )
        cover = {"page_number": 1, "blocks": [
            {"id": "p1-b5", "text": "研究员：张晓君\n从业资格：F0242716\n交易咨询资格：Z0011864",
             "bbox": [0.13, 0.15, 0.84, 0.18]},
        ]}
        published = decision(row, proof, page, {**pages, 1: cover})
        self.assertEqual(published["source_proof"]["author_binding"]["block_id"], "p1-b5")
        self.assertIsNone(decision(row, proof, page, pages))
        self.assertIsNone(decision({**row, "attribution_name": "他人"}, proof, page, {**pages, 1: cover}))
