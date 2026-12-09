from unittest import TestCase
from unittest.mock import Mock, patch

from . import limited_price_outlook as wording, limited_price_projection as projection
from .luna_digest_v2_router import bind_quote_to_page
from .luna_digest_v2_runner import _apply_view_patches
from .price_read_protection import price_evidence_hold


class LimitedPriceProjectionTest(TestCase):
    quote = "预计铅价短期偏强运行，但上行空间有限。"
    row = {
        "item_id": "view-fixture", "item_type": "view", "page_number": 1, "kind": "forecast",
        "subject": "铅价", "target_product": "铅", "stance_type": "price_outlook", "topic_slot": "price",
        "assertion_role": "forecast_or_view", "attribution_kind": "author", "direction": "up",
        "price_direction": "up", "metric_direction": "unknown", "price_implication": "bullish",
        "conviction": "moderate", "price_level": "unknown", "horizon_text": "短期", "horizon_bucket": "short_term",
        "strategy_action": "none", "driver_tags": [], "quote": quote, "statement": quote,
        "review_status": "needs_code_repair", "diagnostics": [wording.DIAGNOSTIC],
    }

    def fixture(self, *, prefix="海外政策尚无定论。", **overrides):
        row = {**self.row, **overrides}
        original = prefix + row["quote"]
        page = {"page_number": 1, "blocks": [{"id": "p1-b1", "text": original, "bbox": [.2, .44, .85, .48]}]}
        row["evidence"] = bind_quote_to_page(row["quote"], page)
        physical = Mock(number=0, rotation=0)
        physical.get_text.return_value = original
        with patch.object(wording, "_verify_native_span", return_value=original):
            guarded = projection.project_bound_outlook(row, projection.fresh_proof(row, page, physical))
            return row, guarded, page, physical

    def test_complete_claim_retains_printed_direction_until_independent_decision(self):
        original, guarded, page, physical = self.fixture()
        self.assertEqual(guarded["review_status"], "review_required")
        self.assertEqual(guarded["diagnostics"], [projection.HOLD_DIAGNOSTIC])
        self.assertEqual(price_evidence_hold(guarded), "disputed")
        proof = guarded[projection.PROOF_KEY]
        self.assertEqual(proof["previous_diagnostics"], original["diagnostics"])
        self.assertEqual(proof["other_unproved_fields"], [])
        self.assertEqual(guarded["price_direction"], "up")
        self.assertEqual(guarded["price_implication"], "bullish")
        with patch.object(wording, "_verify_native_span", return_value=physical.get_text.return_value):
            self.assertEqual(projection.verify_review_source(guarded, page, physical), proof)
        self.assertIsNone(projection.review_source({**guarded, "price_implication": "neutral"}))

    def test_unproved_fields_keep_claim_out_of_review_and_scoped_patch(self):
        original, guarded, page, _ = self.fixture(driver_tags=["未证原因"], conviction="hedged")
        self.assertEqual(guarded["review_status"], "needs_code_repair")
        self.assertIsNone(projection.review_source(guarded))
        self.assertEqual(guarded[projection.PROOF_KEY]["other_unproved_fields"], ["conviction", "driver_tags"])
        self.assertEqual(guarded["driver_tags"], original["driver_tags"])
        for proposed in ({"item_id":guarded["item_id"], "drop_reason":"model disagreement"},
                         {"item_id":guarded["item_id"], "patched_view":{"price_direction":"range"}}):
            projected, outcomes = _apply_view_patches([guarded], [{"item_id":guarded["item_id"]}],
                                                      {"patches":[proposed]}, {1:page}, "fixture", ["铅"])
            self.assertEqual(projected,[guarded])
            self.assertEqual(outcomes[0]["diagnostics"], ["patch_targets_a_source_bound_price_outlook"])

    def test_false_neutral_direction_is_held_without_rewriting_the_model_assertion(self):
        row, guarded, _, _ = self.fixture(direction="flat", price_direction="flat", price_implication="neutral",
                                          review_status="ready_for_review", diagnostics=[])
        self.assertEqual(guarded["review_status"], "needs_code_repair")
        self.assertEqual(guarded["review_reason"], projection.CONFLICT_REASON)
        self.assertEqual(guarded["price_direction"], row["price_direction"])
        self.assertEqual(guarded[projection.PROOF_KEY]["printed_direction"], "up")
        self.assertNotIn(wording.DIAGNOSTIC, guarded["diagnostics"])
        self.assertEqual(price_evidence_hold(guarded), "disputed")

    def test_conditional_cited_or_magnitude_only_text_does_not_gain_protection(self):
        for fields in ({"prefix":"若美元走弱，"}, {"attribution_kind":"cited_source"},
                       {"quote":"预计铅价上行空间有限。"}, {"target_product":"锌"}):
            with self.subTest(fields=fields):
                row, guarded, _, _ = self.fixture(**fields)
                self.assertIs(guarded, row)
                self.assertFalse(projection.patch_protected(guarded))
