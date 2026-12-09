from copy import deepcopy
import unittest

from agent.explicit_price_companions import _claims, focal_surface
from agent.historical_explicit_price_conclusions import (
    _claims_in_quote, _focal_boundary, _forward_price_scope, _source_sentence,
)
from agent.historical_explicit_price_preview import (
    STRICT_PREVIEW_VERSION, _scope_overlaps, preview_price_conclusions, replay_preview,
)
from agent.paths import ROOT, local_path, read_json

DATA = ROOT / "data/agent_improvements/historical-explicit-price-conclusions-v1"


class ExplicitPriceConclusionTest(unittest.TestCase):
    def test_strict_price_conclusion_requires_owned_market_and_explicit_movement(self):
        result, = _claims("库存累积，预计甲醇期货价格运行重心短期仍将下移。", "甲醇", False)
        self.assertEqual(
            (result["direction"], result["market"], result["period"], result["modality"], result["center"]),
            ("down", "futures", "短期", "forecast", True),
        )
        for source in (
            "甲醇库存累积，预计价格下跌。",
            "甲醇库存累积，甲醇价格承压。",
            "库存累积，限制甲醇价格上涨幅度。",
            "若库存累积，甲醇价格将下跌。",
            "某机构表示甲醇库存累积，甲醇价格将下跌。",
            "库存累积，甲醇现货价格将下跌，甲醇期货价格将上涨。",
        ):
            with self.subTest(source=source):
                self.assertEqual(_claims(source, "甲醇", False), [])
        self.assertEqual(_claims("镍库存累积，沪镍价预计下跌。", "镍", True), [])

    def test_strict_preview_replays_real_receipt_and_holds_overlapping_price_views(self):
        if not (DATA / "preview-index.json").is_file():
            self.skipTest("Source-bound historical preview unavailable")
        pointer = next(row for row in read_json(DATA / "preview-index.json") if row["product"] == "甲醇")
        archived = read_json(local_path(pointer["path"]))
        preview = preview_price_conclusions(
            archived["parent_bundle"], archived["parent_run"], archived["products"], archived["item_ids"],
            preview_version=STRICT_PREVIEW_VERSION,
        )
        self.assertEqual(replay_preview(preview), preview)
        item, = preview["results"]
        driver, companion = item["original_driver"], item["proposed_price_view"]
        self.assertEqual(driver, archived["results"][0]["original_driver"])
        self.assertEqual(companion["review_status"], "review_required")
        self.assertEqual(preview["publication"], "preview_only")
        self.assertFalse(item["score_check"]["is_actionable"])
        self.assertTrue(item["extraction_receipt"]["receipt_file_sha256"])
        original_report = read_json(local_path(preview["parent_bundle"]))
        overlapping = [row for row in original_report["views"] if row["item_id"] in item["overlapping_report_item_ids"]]
        self.assertTrue(any(row["price_direction"] == "range" and row["review_status"] == "code_validated"
                            for row in overlapping))
        other = {**companion, "item_id": "another-price-view", "statement": "后市甲醇价格预计偏弱"}
        self.assertTrue(_scope_overlaps(
            {"candidate": companion, "final_price_scope": item["proof"]["final_price_scope"]},
            other, driver, archived["products"],
        ))
        for statement in (
            "短期甲醇期货价格偏弱，预计下游利润继续小幅修复。",
            "短期甲醇价格可能偏弱，预计下游利润继续小幅修复。",
            "长期甲醇价格偏弱，预计下游利润继续小幅修复。",
            "短期甲醇现货价格偏强，下游利润修复。",
            "预计下游利润继续小幅修复。",
        ):
            with self.subTest(statement=statement):
                self.assertIsNone(focal_surface({**driver, "statement": statement}, archived["products"])[1])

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
