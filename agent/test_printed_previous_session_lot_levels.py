"""Protect previous-session level ownership and frozen date provenance."""

import unittest

from . import printed_previous_session_lot_levels as rule
from .historical_revision_projection import replay_projection
from .paths import ROOT, local_path, read_json

CENSUS = ROOT / "data/agent_improvements/previous-session-level-cohort-20261209/source-and-first-extraction-readback-v2.json"
PREVIEW = ROOT / "data/agent_improvements/historical-previous-session-levels-prior-parent-preview-20261209/manifest.json"


class PreviousSessionLevelTest(unittest.TestCase):
    def setUp(self):
        if not CENSUS.is_file():
            self.skipTest("Frozen previous-session level census unavailable")
        self.census = read_json(CENSUS)

    @staticmethod
    def source(record):
        parent = read_json(local_path(record["bundle_path"]))
        row = next(r for r in parent["facts"] if r["item_id"] == record["item_id"])
        return row, record["proof"]["physical_source"]["crop"]

    def test_option_side_and_metric_are_bound_to_the_level(self):
        record = next(r for r in self.census["records"]
                      if r["result"] == "source_and_first_extraction" and "看涨期权" in r["statement"])
        row, crop = self.source(record)
        original = rule.bind_level(row, crop)
        self.assertEqual(original, record["proof"]["lot_level"])
        self.assertIsNone(rule.bind_level({**row, "statement": row["statement"].replace("看涨", "看跌")}, crop))
        self.assertIsNone(rule.bind_level({**row, "metric": row["metric"].replace("成交量", "持仓量")}, crop))
        self.assertIsNone(rule.bind_level(row, crop.replace(original["printed_level"], "较前日增加" + row["raw_value_text"] + "手")))
        self.assertFalse(rule.plausible({**row, "review_status": "verified", "review_reason": "archived decision"}))

    def test_contract_level_rejects_observed_change_and_sibling_tenor(self):
        record = next(r for r in self.census["records"]
                      if r["result"] == "source_and_first_extraction" and "合约" in r["statement"])
        row, crop = self.source(record)
        original = rule.bind_level(row, crop)
        ticker = original["printed_owner"]
        other = ticker[:-2] + ("02" if not ticker.endswith("02") else "07")
        self.assertIsNotNone(original)
        self.assertIsNone(rule.bind_level(row, crop.replace(ticker, other)))
        self.assertIsNone(rule.bind_level({**row, "value": "-1"}, crop))
        self.assertIsNone(rule.bind_level({**row, "quote": "较前日增加" + row["raw_value_text"] + "手"}, crop))

    def test_immutable_preview_keeps_the_previous_report_run(self):
        if not PREVIEW.is_file():
            self.skipTest("Previous-session level historical preview unavailable")
        entry = read_json(PREVIEW)["runs"][0]
        child = read_json(local_path(entry["bundle_path"]))
        parent = read_json(local_path(child["revision_projection"]["parent_bundle"]))
        self.assertEqual(replay_projection(child), child)
        selected = set(entry["fact_ids"])
        for old, new in zip(parent["facts"], child["facts"], strict=True):
            if old["item_id"] not in selected:
                self.assertEqual(old, new)
                continue
            self.assertIsNone(new["asof"])
            self.assertEqual(new["period_text"], "昨日")
            self.assertEqual(new["value"], old["value"])
            self.assertEqual(new["unit"], "手")
            self.assertEqual(new["review_status"], "review_required")
            self.assertEqual(
                {key for key in old.keys() | new.keys() if old.get(key) != new.get(key)},
                {"asof", "review_status", "review_reason", rule.PROOF_KEY},
            )
