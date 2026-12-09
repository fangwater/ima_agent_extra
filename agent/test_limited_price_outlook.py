from unittest import TestCase
from unittest.mock import Mock, patch

from . import limited_price_outlook as outlook
from . import prepare_limited_price_outlooks as historical
from .luna_digest_v2_router import bind_quote_to_page


class LimitedPriceOutlookTest(TestCase):
    quote = "预计铅价短期偏强运行，但上行空间有限。"
    row = {
        "page_number": 2, "kind": "forecast", "subject": "铅价", "target_product": "铅",
        "stance_type": "price_outlook", "topic_slot": "price", "assertion_role": "forecast_or_view",
        "attribution_kind": "author", "direction": "up", "price_direction": "up",
        "metric_direction": "unknown", "price_implication": "bullish", "conviction": "hedged",
        "horizon_text": "短期", "horizon_bucket": "short_term", "strategy_action": "none",
        "driver_tags": ["短期偏强", "上行空间有限"], "quote": quote, "statement": quote,
        "review_status": "needs_code_repair", "diagnostics": [outlook.DIAGNOSTIC],
    }

    def check(self, *, prefix="会议对海外宏观方向性的指引。", crop=None, repeat=False, **overrides):
        row = {**self.row, **overrides}
        line = prefix + row["quote"]
        page = {"page_number": 2, "blocks": [{"id": "p2-b15", "text": line, "bbox": [.2, .45, .85, .48]}]}
        row["evidence"] = bind_quote_to_page(row["quote"], page)
        physical = Mock(number=1, rotation=0)
        physical.get_text.return_value = line * (2 if repeat else 1)
        with patch.object(outlook, "_verify_native_span", return_value=line if crop is None else crop):
            return outlook.prove(row, page, physical)

    def test_printed_forecast_preserves_qualifier_and_exposes_other_field_disputes(self):
        proof = self.check()
        self.assertEqual(proof["outlook"]["motion"], "偏强")
        self.assertEqual(proof["outlook"]["limit"], "上行空间有限")
        self.assertEqual(proof["other_unproved_fields"], ["conviction", "driver_tags"])
        self.assertEqual(self.check(conviction="moderate", driver_tags=[])["other_unproved_fields"], [])
        self.assertIn("driver_tags", self.check(driver_tags=["铅库存高企"])["other_unproved_fields"])
        self.assertIn("statement", self.check(statement="铅价短期明显上涨。")["other_unproved_fields"])

    def test_direction_cannot_come_from_the_cap_alone_or_a_neighbor(self):
        for fields in (
            {"quote": "预计铅价上行空间有限。"}, {"quote": "预计铅价短期偏强运行，但下行空间有限。"},
            {"quote": "预计铅矿产量短期偏强，但上行空间有限。"}, {"subject": "铅价", "target_product": "锌"},
            {"price_direction": "down"}, {"attribution_kind": "cited_source"}, {"prefix": "若降息，"},
            {"crop": "铅价短期偏强"}, {"repeat": True},
        ):
            with self.subTest(fields=fields):
                self.assertIsNone(self.check(**fields))

    def test_raw_conviction_and_driver_tags_must_match_the_original_page_request(self):
        row = {**self.row, "item_id": "target"}
        receipt = dict.fromkeys(("stage", "request_sha256", "request_file_sha256", "receipt_file_sha256"), "pinned")
        source = {**receipt, "raw_page_numbers": [2], "source_pages": {2: {"blocks": [{"text": self.quote}]}}}
        def matches(raw, anchor=source):
            with patch.object(historical, "_stage_outputs", return_value={"target": [(2, raw, "views", anchor)]}):
                return historical._printed_request_match(None, "digest", row, receipt)
        self.assertTrue(matches(row))
        self.assertFalse(matches({**row, "conviction": "strong"}))
        self.assertFalse(matches({**row, "driver_tags": []}))
        self.assertFalse(matches(row, {**source, "receipt_file_sha256": "different"}))
        self.assertFalse(matches(row, {**source, "source_pages": {1: {"blocks": [{"text": self.quote}]}}}))
