import unittest

from agent.historical_direction_origin import _matches, compare
from agent.luna_digest_v2_router import stable_item_id


class DirectionOriginTest(unittest.TestCase):
    def setUp(self):
        self.raw = {"topic_slot": "inventory", "price_direction": "down", "price_implication": "bearish",
                    "quote": "港口甲醇持续累库导致甲醇价格偏弱"}
        self.pdf = "a" * 64

    def test_separates_changed_quote_and_preserved_direction(self):
        materialized = {**self.raw, "quote": self.raw["quote"] + "。"}
        outcome, changes = compare(self.raw, materialized, materialized, materialized)
        self.assertEqual(outcome, "direction_preserved_from_response")
        self.assertEqual(changes, {"projection": ["quote"], "bundle": [], "database": []})

    def test_explicit_null_missing_unknown_and_host_override(self):
        for raw_value, expected in ((None, "null_in_response"), ("unknown", "unknown_in_response"),
                                    ("up", "direction_changed_after_response")):
            with self.subTest(raw_value=raw_value):
                original = {**self.raw, "price_direction": raw_value}
                self.assertEqual(compare(original, self.raw, self.raw, self.raw),
                                 (expected, {"projection": ["price_direction"], "bundle": [], "database": []}))
        missing = {k: v for k, v in self.raw.items() if k != "price_direction"}
        explicit_null = {**missing, "price_direction": None}
        self.assertEqual(compare(missing, explicit_null, explicit_null, self.raw),
                         ("missing_in_response", {"projection": ["price_direction"], "bundle": [],
                                                  "database": ["price_direction"]}))

    def test_only_exact_response_payload_at_projected_page(self):
        iid = stable_item_id("v2-view", self.pdf, 2, self.raw)
        current = {**self.raw, "item_id": iid, "page_number": 2}
        output = ({"pages": [{"page_number": 3, "views": [{**self.raw, "price_direction": "up"}, self.raw]}]},
                  {"pages": [{"page_number": 2, "views": [current]}]}, {})
        result, = _matches(output, {iid: current}, {iid: current}, self.pdf)
        self.assertEqual((result[0], result[1]["returned_page"], result[1]["projected_page"]), (iid, 3, 2))
        self.assertEqual(result[1]["returned_price_direction"], "down")
