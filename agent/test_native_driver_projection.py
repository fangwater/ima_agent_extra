"""Regressions for source-bound opinions before admission and after import."""

from copy import deepcopy
import unittest

from . import native_balance_claims, native_driver_projection as driver
from .historical_native_driver_claims import project, replay
from .luna_digest_v2_store import compute_run_id
from .paths import ROOT, read_json
from .price_read_protection import PHYSICAL_ONLY, UNPROVEN, price_evidence_hold

PDF = "003523ae798e6111d0aef79ddd95768aa1ff95fe302ae62b26cacf95663a867e"
ARCHIVE = ROOT / "data/digest_v2/luna-digest-v2.6-text-views-runner--rust_http-gpt-6-luna" / PDF / "bundle.json"
QUOTE = "整体而言，甲醇基本面依旧维持弱势。"


def sample():
    return {"quote": QUOTE, "statement": "甲醇基本面仍偏弱。", "subject": "甲醇基本面",
            "review_status": "needs_code_repair", "diagnostics": [UNPROVEN], "target_product": "甲醇",
            "attribution_kind": "author", "assertion_role": "forecast_or_view", "stance_type": "fundamental_driver",
            "topic_slot": "supply", "price_direction": "down", "strategy_action": "none", "horizon_bucket": "unspecified"}


class NativeDriverProjectionTest(unittest.TestCase):
    def test_qualifications_and_priced_subject_are_preserved(self):
        row = sample()
        self.assertEqual(native_balance_claims.surface(row)[1]["state"], "弱势")
        self.assertIsNotNone(native_balance_claims.surface({**row, "review_status":"ready_for_review",
                                                            "diagnostics":[], "price_direction":None})[1])
        for change in ({"condition_text":"若供应恢复"}, {"target_product":"天然气"}, {"quote":"甲醇价格偏弱。"},
                       {"quote":"除非库存下降，否则甲醇基本面偏弱。"}, {"statement":"甲醇基本面好转。"},
                       {"attribution_kind":"cited_source"}, {"review_status":"verified", "diagnostics":[]}):
            with self.subTest(change=change):
                self.assertIsNone(native_balance_claims.surface({**row, **change})[1])

    @unittest.skipUnless(ARCHIVE.is_file(), "Archived original PDF and request required")
    def test_source_replay_and_unreviewed_public_read(self):
        parent = read_json(ARCHIVE)
        row, = [v for v in parent["views"] if v["quote"]==QUOTE and v["diagnostics"]==[UNPROVEN]]
        iid = row["item_id"]
        child, rejected = project(ARCHIVE, compute_run_id(parent), [], [iid])
        self.assertFalse(rejected)
        self.assertEqual(replay(child), child)
        revised, = [v for v in child["views"] if v["item_id"] == iid]
        self.assertEqual((revised["statement"], revised["metric_direction"], revised["price_direction"]),
                         (QUOTE, "unknown", None))
        self.assertEqual((revised["review_status"], revised["diagnostics"], price_evidence_hold(revised)),
                         ("review_required", [PHYSICAL_ONLY], "no_price_evidence"))
        self.assertTrue(driver.has_receipt({**revised, "review_status": "needs_revision"}))
        self.assertEqual(child["facts"], parent["facts"])
        self.assertTrue(all(v == old for v, old in zip(child["views"], parent["views"], strict=True)
                            if v["item_id"] != iid))
        mutated = deepcopy(child)
        mutated["views"][child["views"].index(revised)]["attribution_name"] = "其他作者"
        with self.assertRaises(ValueError):
            replay(mutated)

    def test_same_assertion_would_duplicate_existing_item(self):
        original = {**sample(), "item_id": "a"}
        other = {**original, "item_id": "b", "statement": "源判断"}
        proposed = {**original, "statement": other["statement"]}
        self.assertEqual(driver.no_collisions([original, other], {"a": proposed}), {})
