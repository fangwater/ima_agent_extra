from copy import deepcopy
import unittest

from agent.historical_explicit_price_conclusions import (
    _claims_in_quote, _focal_boundary, _forward_price_scope, _source_sentence,
)
from agent.historical_explicit_price_preview import replay_preview
from agent.paths import ROOT, local_path, read_json

DATA = ROOT / "data/agent_improvements/historical-explicit-price-conclusions-v1"


class ExplicitPriceConclusionTest(unittest.TestCase):
    def test_causal_source_preserves_physical_premise_and_future_price(self):
        quote = "随着新能源、光伏、电子等领域的发展，白银需求将持续增长，而供应相对有限，支撑白银价格长期上行。"
        result, = _claims_in_quote(quote, "白银", False)
        self.assertEqual((result["direction"], result["literal"], result["period"]), ("up", "支撑白银价格长期上行", "长期"))
        self.assertEqual(result["physical_context"], ["随着新能源、光伏、电子等领域的发展", "白银需求将持续增长", "而供应相对有限"])
        self.assertTrue(_forward_price_scope(result, quote))
        historical = "综合来看，目前市场消息仍然多空交织，近期马棕油产量增加使得棕榈油价格下跌。"
        recapped, = _claims_in_quote(historical, "棕榈油", True)
        self.assertFalse(_forward_price_scope(recapped, historical))

    def test_market_pronoun_requires_owned_scope(self):
        plain = "豆油库存持续下降，预计价格上涨。"
        self.assertEqual(_claims_in_quote(plain, "豆油", False), [])
        self.assertEqual(_claims_in_quote(plain, "豆油", True)[0]["direction"], "up")
        mixed = "菜油、豆油库存持续下降，预计价格上涨。"
        self.assertEqual(_claims_in_quote(mixed, "豆油", True), [])
        self.assertEqual(_claims_in_quote("豆油加工费预计走强。", "豆油", True), [])
        self.assertEqual(_claims_in_quote("若需求增长，预计豆油价格上涨。", "豆油", True), [])

    def test_partial_sentence_requires_expansion_and_unqualified_source(self):
        literal = "短期甲醇价格偏弱"
        source = "传统下游利润小幅回升但仍偏弱，短期甲醇价格偏弱，预计下游利润继续小幅修复。"
        self.assertIsNone(_focal_boundary(source, literal, literal))
        self.assertEqual(_source_sentence(source, literal), source)
        self.assertIsNotNone(_focal_boundary(source, source, source.rstrip("。")))
        self.assertIsNone(_focal_boundary(source + "但供应中断可能扭转判断。", source, source.rstrip("。")))
        self.assertIsNone(_source_sentence(source + source, literal))

    def test_real_preview_replay_preserves_old_row_and_exposes_score_hazard(self):
        if not (DATA / "preview-index.json").is_file():
            self.skipTest("Source-bound historical preview unavailable")
        pointer = next(row for row in read_json(DATA / "preview-index.json") if row["product"] == "甲醇")
        preview = read_json(local_path(pointer["path"]))
        self.assertEqual(replay_preview(preview), preview)
        original = read_json(local_path(preview["parent_bundle"]))
        item, = preview["results"]
        driver, companion = item["original_driver"], item["proposed_price_view"]
        self.assertEqual(driver, next(row for row in original["views"] if row["item_id"] == driver["item_id"]))
        self.assertEqual(driver["review_status"], "needs_code_repair")
        self.assertEqual((companion["topic_slot"], companion["price_direction"], companion["review_status"]),
                         ("price", "down", "review_required"))
        self.assertTrue(item["score_check"]["pending_score_requires_separate_hold"])
        self.assertFalse(item["score_check"]["is_actionable"])
        self.assertNotEqual(driver["item_id"], companion["item_id"])
        tampered = deepcopy(preview)
        tampered["results"][0]["proposed_price_view"]["review_status"] = "code_validated"
        with self.assertRaisesRegex(ValueError, "does not reproduce"):
            replay_preview(tampered)
