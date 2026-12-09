from __future__ import annotations

import json
from pathlib import Path
import unittest

from agent.author_conviction_monthly_v5 import VERSION, explicit_author_monthly_conviction_v5
from agent.luna_digest_v2_reproject import reproject_bundle_dir
from agent.luna_digest_v2_store import _usage_on_reimport
from agent.view_usage import explicit_wording, usage_patch

ROOT = Path(__file__).resolve().parents[1]
CASES = (
    ("1ed9c4fdd7b1a6825f3b9c87a19834ba90e80c48b824bef1efdf29109d4ab578", "v2-view-10-ef1cd0dcd8dc6e3b", "2026-01-20"),
    ("40a3ec10990721478e9b956e6d0febe7e3f5c93860e1b06a82095c182e48187b", "v2-view-12-54af39364b27edee", "2025-10-13"),
    ("53307fcdddf9b060821feebf4dd915a674dfbe8041d05bba1a3dc5d1f0f00169", "v2-view-14-5c3f3dcc251e707f", "2026-03-31"),
)


def cached(sha, item_id, day):
    path = list((ROOT / "data/digest_v2").glob(f"*/{sha}/bundle.json"))[0]
    row = next(v for v in json.loads(path.read_text())["views"] if v["item_id"] == item_id)
    return {**row, "source_report_date": day, "source_date_kind": "first_page_issue_date",
            "report_date": day}


class MonthlyConvictionV5Test(unittest.TestCase):
    def test_real_monthly_same_product_year_month_and_outlook(self):
        self.assertEqual(VERSION, "explicit-author-monthly-conviction-v5")
        for case in CASES:
            with self.subTest(item=case[1]):
                view = cached(*case)
                self.assertEqual(explicit_author_monthly_conviction_v5(view), "strong")
                self.assertEqual(explicit_wording(view)[0], "strong")
                legacy = usage_patch(view, legacy=True)
                self.assertTrue(legacy is None or legacy[2] is None)
                self.assertEqual(explicit_wording({**view, "old_conviction": "hedged"})[0], "hedged")

    def test_monthly_boundaries_and_counterexamples(self):
        row = cached(*CASES[0])
        evidence = row["evidence"]
        changes = (
            {"statement": row["statement"].replace("2026年1月", "2026年2月")},
            {"statement": row["statement"].replace("白银", "黄金")},
            {"statement": row["statement"].replace("震荡偏强", "震荡偏弱")},
            {"statement": row["statement"].replace("2026年1月", "1月")},
            {"statement": row["statement"].replace("2026年1月", "今日")},
            {"source_report_date": "2025-11-20"},
            {"source_report_date": "2026-03-20"},
            {"report_date": "2026-02-20"},
            {"source_date_kind": "pdf_created_date"},
            {"contract": "AG2606"},
            {"target_product": "黄金"},
            {"quote": "据机构预计，" + row["quote"]},
            {"quote": row["quote"].replace("白银期货", "COMEX白银期货")},
            {"quote": row["quote"] + "黄金期货主力连续合约大概率将震荡偏弱。"},
            {"attribution_kind": "cited_source"},
            {"condition_text": "若风险偏好回升"},
            {"evidence": {**evidence, "source_kind": "ocr_line"}},
            {"evidence": {**evidence, "matched_text": row["quote"] * 2}},
        )
        for change in changes:
            with self.subTest(change=change):
                self.assertIsNone(explicit_author_monthly_conviction_v5({**row, **change}))
        self.assertEqual(explicit_author_monthly_conviction_v5({**row,
            "source_report_date": "2025-12-31", "report_date": "2025-12-31"}), "strong")

    def test_import_and_zero_call_receipt_replay(self):
        view = cached(*CASES[0])
        self.assertEqual(_usage_on_reimport(view, ["白银"], None,
                                            view["source_report_date"], "first_page_issue_date"),
                         (None, False, "strong", None))
        previous = {**view, "product": None, "context_only": False,
                    "usage_conviction": "hedged", "usage_strategy_action": None}
        self.assertEqual(_usage_on_reimport(view, ["白银"], previous,
                                            view["source_report_date"], "first_page_issue_date")[2], "hedged")
        sha, item_id, day = CASES[0]
        bundle = list((ROOT / "data/digest_v2").glob(f"*/{sha}/bundle.json"))[0]
        replay = reproject_bundle_dir(bundle.parent)
        row = next(v for v in replay["views"] if v["item_id"] == item_id)
        self.assertEqual(explicit_author_monthly_conviction_v5({**row, "source_report_date": day,
            "source_date_kind": "first_page_issue_date", "report_date": day}), "strong")

    def test_invalid_month_and_qualified_outlook_rejected(self):
        row = cached(*CASES[0])
        for invalid, issue in (("2025年13月", "2025-12-31"),
                               ("2026年0月", "2025-12-31")):
            quote = row["quote"].replace("2026 年1 月", invalid)
            statement = row["statement"].replace("2026年1月", invalid)
            changed = {**row, "quote": quote, "statement": statement,
                       "source_report_date": issue, "report_date": issue,
                       "evidence": {**row["evidence"], "matched_text": quote}}
            self.assertIsNone(explicit_author_monthly_conviction_v5(changed))
        quote = row["quote"].replace("震荡偏强", "震荡偏强或可能偏弱", 1)
        self.assertIsNone(explicit_author_monthly_conviction_v5({**row, "quote": quote,
            "evidence": {**row["evidence"], "matched_text": quote}}))
        statement = row["statement"].replace("震荡偏强", "震荡偏强的可能性不大", 1)
        self.assertIsNone(explicit_author_monthly_conviction_v5({**row, "statement": statement}))


if __name__ == "__main__":
    unittest.main()
