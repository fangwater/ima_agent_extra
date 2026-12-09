from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import unittest

from agent.publish_pending_price_direction import replay_projection
from agent.paths import read_json

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = (ROOT / "data/agent_improvements/non_price_backlog/history"
           / "v2-d47fbff147a55d8a3ae6b04412102257/bundle.json")


class PendingPriceProjectionTest(unittest.TestCase):
    def test_archived_source_projection_replays_and_keeps_all_other_items(self):
        if not ARCHIVE.is_file():
            self.skipTest("Historical projection archive is absent")
        bundle = read_json(ARCHIVE)
        self.assertEqual(replay_projection(bundle), bundle)
        original = read_json(ROOT / bundle["view_recovery_projection"]["parent_bundle"])
        target = bundle["view_recovery_projection"]["item_ids"][0]
        before = {view["item_id"]: view for view in original["views"]}
        after = {view["item_id"]: view for view in bundle["views"]}
        self.assertEqual(before.keys(), after.keys())
        self.assertTrue(all(before[item] == after[item] for item in before if item != target))
        self.assertEqual(before[target]["review_status"], after[target]["review_status"])
        self.assertEqual(before[target]["price_implication"], after[target]["price_implication"])
        self.assertIsNone(after[target]["price_direction"])
        self.assertEqual(after[target]["diagnostics"],
                         ["non_price_direction_cleared_pending_semantic_review"])

    def test_archive_replay_rejects_a_rewritten_decision(self):
        if not ARCHIVE.is_file():
            self.skipTest("Historical projection archive is absent")
        bundle = deepcopy(read_json(ARCHIVE))
        target = bundle["view_recovery_projection"]["item_ids"][0]
        view = next(view for view in bundle["views"] if view["item_id"] == target)
        view["review_status"] = "code_validated"
        with self.assertRaisesRegex(ValueError, "does not reproduce"):
            replay_projection(bundle)


if __name__ == "__main__":
    unittest.main()
