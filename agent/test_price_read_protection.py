import unittest

from .luna_digest_v2_labels import (
    aggregate_bucket_quant_metrics, compute_view_score, enrich_view_labels, view_implication,
)
from .luna_digest_v2_web import group_views_by_product_date
from .price_read_protection import PHYSICAL_ONLY, PRODUCT_CONFLICT, UNPROVEN


class PriceReadProtectionTests(unittest.TestCase):
    def row(self, **changes):
        row = {
            "item_id": "sample", "pdf_sha256": "a" * 64, "target_product": "豆油", "report_date": "2026-11-23",
            "kind": "forecast", "subject": "豆油库存", "topic_slot": "inventory",
            "stance_type": "fundamental_driver", "assertion_role": "forecast_or_view",
            "direction": "down", "price_direction": "down", "price_implication": "bearish",
            "metric_direction": "loose_or_build", "conviction": "strong", "attribution_kind": "author",
            "strategy_action": "none", "review_status": "needs_code_repair", "diagnostics": [UNPROVEN],
            "statement": "预计豆油库存累积。", "quote": "预计豆油库存累积", "institution": "样本机构",
        }
        return {**row, **changes}

    def test_unproven_and_disputed_are_not_neutral_or_directional(self):
        for diagnostic, reason in (
            (PRODUCT_CONFLICT, "unproven_product"), (UNPROVEN, "unproven"), (PHYSICAL_ONLY, "no_price_evidence"),
            ("negated_direction_contradicts_quote", "disputed"),
        ):
            for label in ("bullish", "bearish", "neutral", "range", "two_sided"):
                with self.subTest(diagnostic=diagnostic, label=label):
                    row = self.row(diagnostics=[diagnostic], price_implication=label)
                    item = enrich_view_labels(row)
                    self.assertEqual(item["price_implication"], label)
                    self.assertEqual(item["price_direction"], "down")
                    self.assertEqual(item["review_status"], "needs_code_repair")
                    self.assertEqual(item["metric_direction"], "loose_or_build")
                    self.assertEqual(item["price_evidence_status"], reason)
                    self.assertEqual(view_implication(item), "unknown")
                    self.assertIsNone(compute_view_score(item)[0])
                    self.assertIsNone(item["view_score"])

    def test_daily_means_exclude_pending_conclusion_and_driver_fallback(self):
        invalid_conclusion = self.row(
            item_id="conclusion", stance_type="trading_strategy", strategy_action="long", price_implication="bullish",
        )
        invalid_driver = self.row(item_id="driver")
        output = group_views_by_product_date([invalid_conclusion, invalid_driver])
        bucket, = output["buckets"]
        quant = bucket["quant"]
        for field in ("conclusion_score", "conclusion_score_incl_pending", "composite_mean", "driver_balance_score"):
            self.assertIsNone(quant[field], field)
        self.assertEqual(bucket["counts"]["unknown"], 2)
        self.assertEqual(bucket["counts"]["neutral"], 0)
        self.assertEqual(quant["n_drivers"], 0)
        self.assertEqual(bucket["net_stance"], "descriptive_only")

    def test_admitted_explicit_driver_and_price_conclusion_unchanged(self):
        accepted = self.row(review_status="verified", diagnostics=[], price_direction=None)
        public_conclusion = self.row(
            item_id="price", review_status="verified", diagnostics=[], subject="豆油价格", topic_slot="price",
            stance_type="price_outlook", price_direction="up", direction="up", price_implication="bullish",
            statement="预计豆油价格上涨。", quote="预计豆油价格上涨",
        )
        baseline = aggregate_bucket_quant_metrics([enrich_view_labels(accepted), enrich_view_labels(public_conclusion)])
        guarded = aggregate_bucket_quant_metrics([
            enrich_view_labels(accepted), enrich_view_labels(public_conclusion),
            enrich_view_labels(self.row(item_id="blocked", price_implication="bullish")),
        ])
        self.assertEqual(baseline["conclusion_score"], guarded["conclusion_score"])
        self.assertEqual(baseline["driver_balance_score"], guarded["driver_balance_score"])
        self.assertEqual(baseline["composite_mean"], guarded["composite_mean"])
        self.assertEqual(compute_view_score(self.row(diagnostics=[], price_implication="neutral"))[0], 0.0)
        self.assertIsNone(compute_view_score(self.row(diagnostics=[], price_implication="unknown"))[0])
