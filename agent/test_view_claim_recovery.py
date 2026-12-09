import unittest

from agent.view_claim_recovery import caption_claim_supported, quote_in_body_after_caption, recover


class ViewClaimRecoveryTests(unittest.TestCase):
    page = {"page_number": 1, "blocks": [{"text": "EC期货表现"}, {"text": "EC2612"}]}

    def evidence(self, text, kind="native_block"):
        return {
            "source_kind": kind, "page_number": 1, "block_ids": ["p1-b1"],
            "bboxes": [[0, 0, 20, 20]], "matched_text": text,
        }

    def test_source_historical_recap_and_mixed_claim(self):
        quote = "纯碱日内收跌。"
        row = {"subject": "纯碱价格", "quote": quote, "statement": quote}
        diagnostic = ["historical_price_recap_not_view"]
        self.assertEqual(
            recover(row, self.evidence(quote + "西北地区装置检修。"), self.page, diagnostic),
            ({}, "bound_historical_price_recap_only"),
        )
        mixed = "纯碱日内收跌，预计后续延续弱势。"
        self.assertEqual(
            recover({**row, "statement": mixed}, self.evidence(mixed), self.page, diagnostic),
            ({}, ""),
        )
        self.assertEqual(
            recover(row, self.evidence("作者并未判断" + quote), self.page, diagnostic),
            ({}, ""),
        )

    def test_disclaimer_and_condition_preserved(self):
        quote = "本报告仅供参考，不构成投资建议"
        row = {"quote": quote, "statement": quote + "。"}
        self.assertEqual(
            recover(row, self.evidence(quote + "。"), self.page, ["footnote_not_analyst_view"]),
            ({}, "bound_disclaimer_only"),
        )
        mixed = quote + "，但预计螺纹钢走弱。"
        self.assertEqual(recover(row, self.evidence(mixed), self.page, ["footnote_not_analyst_view"]), ({}, ""))
        self.assertEqual(
            recover(row, self.evidence(quote + "。"), {"page_number": 2}, ["footnote_not_analyst_view"]),
            ({}, ""),
        )

    def test_empty_strategy_and_actual_strategy(self):
        quote = "方向性策略：无"
        row = {"quote": quote, "statement": "方向性策略为空。"}
        diagnostic = ["trading_strategy_missing_action"]
        self.assertEqual(
            recover(row, self.evidence("(1）" + quote, "ocr_line"), self.page, diagnostic),
            ({}, "bound_empty_directional_strategy"),
        )
        self.assertEqual(
            recover(row, self.evidence("(1）" + quote + "；可轻仓试多"), self.page, diagnostic),
            ({}, ""),
        )

    def test_month_only_keeps_bound_product_and_never_adds_a_year(self):
        quote = "12月供平需增格局，但12合约已升水现货400美金，估值中性，不宜追多。"
        row = {
            "quote": quote, "statement": quote, "contract": "12合约",
            "subject": "集运指数（欧线）", "target_product": "集运指数（欧线）",
        }
        self.assertEqual(
            recover(row, self.evidence(quote), self.page, ["invalid_contract_format"]),
            ({"contract": "ec12"}, ""),
        )
        self.assertEqual(
            recover(row, self.evidence(quote), {"page_number": 1}, ["invalid_contract_format"]),
            ({}, ""),
        )
        conflict = {**self.page, "blocks": [*self.page["blocks"], {"text": "EC2712"}]}
        self.assertEqual(recover(row, self.evidence(quote), conflict, ["invalid_contract_format"]), ({}, ""))

    def test_profit_only_clears_unstated_price_implication(self):
        quote = "后续随着下游订单及补库需求改善，长丝行业盈利能力有望进一步修复。"
        row = {
            "quote": quote, "statement": "若下游订单及补库需求改善，涤纶长丝行业盈利能力有望进一步修复。",
            "topic_slot": "cost_profit", "stance_type": "fundamental_driver", "attribution_kind": "author",
            "strategy_action": "none", "price_implication": "bullish", "metric_direction": "up",
        }
        diagnostic = ["profit_outlook_not_target_price"]
        self.assertEqual(recover(row, self.evidence(quote), self.page, diagnostic), ({"price_implication": "unknown"}, ""))
        mixed = quote + "涤纶长丝价格也有望上涨。"
        self.assertEqual(recover({**row, "quote": mixed}, self.evidence(mixed), self.page, diagnostic), ({}, ""))
        self.assertEqual(
            recover(row, self.evidence(quote), self.page, diagnostic + ["target_product_conflicts_with_bound_block"]),
            ({}, ""),
        )

    def test_caption_prose_needs_structural_and_semantic_proof(self):
        quote = "镍产业作为重要收入来源，后续供应与税基政策值得持续关注。"
        caption = "资料来源：印尼财政部、华泰研究"
        prose = (
            "资源品非税收入是印尼财政的重要补充。财政压力延续背景下，我们认为，"
            "提高资源品非税收入或仍是政策的重要方向。根据印尼财政部数据，"
            "2025年1-11月煤炭/镍占印尼资源品非税收入的比例分别为70%/14%，位列第一/第二；"
            + quote
        )
        row = {
            "quote": quote, "statement": "镍产业后续供应与税基政策值得持续关注。", "target_product": "镍",
            "assertion_role": "monitoring", "attribution_kind": "author", "attribution_name": "华泰研究",
            "topic_slot": "risk", "stance_type": "risk_watch", "strategy_action": "none", "direction": "unknown",
            "metric_direction": "unknown", "price_implication": "unknown", "horizon_bucket": "unspecified",
        }
        evidence = self.evidence(caption + "\n\n" + prose)
        self.assertTrue(quote_in_body_after_caption(row, evidence, self.page))
        self.assertTrue(caption_claim_supported(row, evidence, self.page))
        for fields in (
            {"target_product": "铜"},
            {"price_implication": "bullish"},
            {"statement": "镍产业供应将收紧。"},
            {"attribution_name": "某研究机构"},
        ):
            with self.subTest(fields=fields):
                self.assertFalse(caption_claim_supported({**row, **fields}, evidence, self.page))
        self.assertFalse(quote_in_body_after_caption(row, self.evidence(caption + "\n" + prose), self.page))
        self.assertFalse(
            quote_in_body_after_caption(row, self.evidence(caption + "\n\n注：" + prose), self.page)
        )
        self.assertFalse(
            caption_claim_supported(row, self.evidence(caption + "\n\n" + prose.replace("我们认为，", "")), self.page)
        )

    def test_conditional_supply_outlook_retains_exact_prerequisite_and_year(self):
        quote = "焦煤供应有望边际恢复。"
        condition = "若安监逐步回归常态、前期停产煤矿有序复产"
        source = (
            "资料来源：钢联、华泰期货、华泰研究 \n \n"
            "焦煤方面，预计2027 年价格中枢小幅回落，关注焦煤复产与安监节奏。"
            "展望2027 年，" + condition + "，" + quote
        )
        row = {
            "quote": quote, "statement": "若安监逐步回归常态、停产煤矿有序复产，" + quote,
            "target_product": "焦煤", "assertion_role": "forecast_or_view",
            "attribution_kind": "author", "attribution_name": "华泰研究",
            "topic_slot": "supply", "stance_type": "fundamental_driver", "strategy_action": "none",
            "direction": "up", "metric_direction": "loose_or_build", "price_implication": "unknown",
            "horizon_text": "2027年", "condition_text": condition,
        }
        self.assertTrue(caption_claim_supported(row, self.evidence(source), self.page))
        for region in (
            {**row, "horizon_text": "2028年"},
            {**row, "price_implication": "bullish"},
            {**row, "condition_text": None},
            {**row, "statement": quote},
        ):
            with self.subTest(row=region):
                self.assertFalse(caption_claim_supported(region, self.evidence(source), self.page))
