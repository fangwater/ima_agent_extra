"""Counterexamples and exact replay for daily lot comparisons."""

import unittest

from . import printed_daily_lot_comparison as rule
from .historical_revision_projection import replay_projection
from .paths import ROOT, local_path, read_json

FUTURES = (
    "(1)eg2701合约昨日收盘价4782元,相较前日收盘下跌151元,下跌3.06%,"
    "成交量956578手,较前日增加87499手,持仓量298551手,较前日增加16114手"
)
OPTIONS = (
    ")PX看涨期权,昨日成交量10134手,较前日减少3334手,持仓量9368手,较前日减少881手。"
    "PX看跌期权,昨日成交量8576手,较前日减少3406手,持仓量6339手,较前日增加169手。"
)


class PrintedDailyLotComparisonTest(unittest.TestCase):
    def setUp(self):
        self.future = {
            "review_status": "needs_code_repair", "diagnostics": [rule.DIAGNOSTIC],
            "kind": "observed", "measure_type": "absolute_change", "comparison_kind": "dod",
            "comparison_basis_text": "较前日", "period_text": "昨日", "unit": "手",
            "subject": "eg2701合约", "metric": "成交量变化", "canonical_product": "乙二醇",
            "quote": "较前日增加87499手", "statement": "eg2701合约成交量较前日增加87499手。",
            "raw_value_text": "87499", "value": "87499", "evidence": {"source_kind": "ocr_line"},
        }
        self.option = {
            **self.future, "subject": "PX看跌期权", "canonical_product": None,
            "quote": "昨日成交量8576手，较前日减少3406手",
            "statement": "PX看跌期权昨日成交量较前日减少3406手。",
            "raw_value_text": "3406", "value": "-3406",
        }

    def test_lot_change_stays_with_its_metric_and_contract(self):
        claim = rule.bind_claim(self.future, FUTURES)
        self.assertEqual(claim["printed_owner"], "eg2701")
        self.assertEqual(claim["printed_metric"], "成交量")
        self.assertIsNone(claim["calendar_date"])
        for changes in (
            {"subject": "eg2705合约"},
            {"metric": "持仓量变化", "statement": "eg2701合约持仓量较前日增加87499手。"},
            {"value": "-87499"},
            {"asof": "2026-11-11"},
        ):
            self.assertIsNone(rule.bind_claim({**self.future, **changes}, FUTURES))
        self.assertIsNone(rule.bind_claim(self.future, FUTURES.replace("增加87499", "87499")))
        self.assertIsNone(rule.bind_claim(self.future, FUTURES.replace("16114", "87499")))

    def test_option_side_and_ocr_truncation_cannot_borrow_context(self):
        self.assertIsNotNone(rule.bind_claim(self.option, OPTIONS))
        self.assertIsNone(rule.bind_claim({**self.option, "subject": "PX看涨期权"}, OPTIONS))
        self.assertIsNone(rule.bind_claim(self.option, OPTIONS.replace("PX看跌", "P×看跌")))
        self.assertIsNone(rule.bind_claim(self.option, "较前日减少3406手。"))
        self.assertIsNone(rule.bind_claim(self.option, OPTIONS.replace("增加169手", "增加169")))

    def test_staged_real_source_replays_and_preserves_fields(self):
        manifest = ROOT / "data/agent_improvements/historical-printed-daily-lot-comparison-v1-20261209/manifest.json"
        if not manifest.is_file():
            self.skipTest("Frozen daily lot manifests unavailable")
        entry = read_json(manifest)["runs"][0]
        child = read_json(local_path(entry["bundle_path"]))
        parent = read_json(local_path(child["revision_projection"]["parent_bundle"]))
        self.assertEqual(replay_projection(child), child)
        selected = set(entry["fact_ids"])
        for old, new in zip(parent["facts"], child["facts"]):
            if old["item_id"] in selected:
                self.assertEqual(
                    {key for key in old.keys() | new.keys() if old.get(key) != new.get(key)},
                    {"diagnostics", "review_status", "review_reason", rule.PROOF_KEY},
                )
                self.assertEqual(new["review_status"], "review_required")
            else:
                self.assertEqual(old, new)

    def test_frozen_real_controls_remain_pending(self):
        readback = ROOT / "data/agent_improvements/historical-printed-daily-lot-comparison-v1-20261209/monthly-cohort-readback.json"
        if not readback.is_file():
            self.skipTest("Frozen daily lot controls unavailable")
        controls = read_json(readback)["actual_pending_controls"]
        self.assertEqual(set(controls), {
            "calendar_asof_unverified_by_rule", "ocr_contract_symbol_ambiguous", "ocr_line_missing_ownership",
        })
        for reason, ref in controls.items():
            with self.subTest(reason=reason):
                bundle = read_json(local_path(ref["bundle_path"]))
                self.assertEqual(bundle["pdf_sha256"], ref["pdf_sha256"])
                row = next(row for row in bundle["facts"] if row["item_id"] == ref["item_id"])
                self.assertEqual(row["review_status"], "needs_code_repair")
                self.assertEqual(row["evidence"], ref["evidence"])
                self.assertIsNone(rule.bind_claim(row, row["evidence"]["matched_text"]))
