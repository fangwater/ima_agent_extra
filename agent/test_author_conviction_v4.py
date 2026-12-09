from __future__ import annotations

import json
from pathlib import Path
import unittest

from agent.author_conviction_v4 import VERSION, explicit_author_conviction_v4
from agent.luna_digest_v2_labels import enrich_view_labels
from agent.luna_digest_v2_reproject import reproject_bundle_dir
from agent.luna_digest_v2_store import _usage_on_reimport
from agent.view_usage import explicit_wording, usage_patch

ROOT = Path(__file__).resolve().parents[1]
CASES = (
    ("e227aec51b63fd39b04df4b73aa76bba28211a4d419dee2c543f67ffdb328706", "v2-view-12-028aa22bcae43992", "2026-03-27"),
    ("f0e9b26e12c53bbbdfc016812dfcda9816cf2ba800dee2b5d1d430d194f0240a", "v2-view-15-7a479d41a83b399d", "2026-07-14"),
    ("c6d3f05f84fe3f177a16ca484726ff6e7504bca7fa8bb536acf1ce5e4b28b948", "v2-view-2-1cbcfd61d23eaf7c", "2026-08-03"),
)


def cached(sha, item_id, report_date):
    path = list((ROOT / "data/digest_v2").glob(f"*/{sha}/bundle.json"))[0]
    row = next(v for v in json.loads(path.read_text())["views"] if v["item_id"] == item_id)
    return {**row, "report_date": report_date, "source_report_date": report_date,
            "source_date_kind": "first_page_issue_date"}


class AuthorConvictionV4Test(unittest.TestCase):
    def test_real_single_commodity_contract_calls(self):
        self.assertEqual(VERSION, "explicit-author-conviction-v4")
        for case in CASES:
            with self.subTest(item=case[1]):
                row = cached(*case)
                self.assertEqual(explicit_author_conviction_v4(row), "strong")
                self.assertEqual(explicit_wording(row)[0], "strong")
                self.assertEqual(enrich_view_labels(row)["conviction"], "strong")
                legacy = usage_patch(row, legacy=True)
                self.assertTrue(legacy is None or legacy[2] is None)
                self.assertEqual(explicit_wording({**row, "old_conviction": "hedged"})[0], "hedged")

    def test_source_date_product_contract_outlook_and_role_counterexamples(self):
        row = cached(*CASES[0])
        evidence = row["evidence"]
        changes = (
            {"source_report_date": "2026-03-26"},
            {"report_date": "2026-03-26"},
            {"source_report_date": None},
            {"source_date_kind": "pdf_created_date"},
            {"target_product": "铝"},
            {"contract": "CU2606"},
            {"statement": row["statement"].replace("CU2605", "CU2606")},
            {"quote": row["quote"].replace("CU2605", "AL2605")},
            {"statement": row["statement"].replace("偏弱震荡", "偏强震荡")},
            {"quote": row["quote"].replace("偏弱震荡", "偏强宽幅震荡")},
            {"quote": row["quote"] + "铝期货主力合约AL2605大概率将偏强震荡。"},
            {"quote": "据机构预计，" + row["quote"]},
            {"quote": "若反弹，" + row["quote"]},
            {"condition_text": "若反弹"},
            {"attribution_kind": "cited_source"},
            {"review_status": "needs_code_repair"},
            {"evidence": {**evidence, "source_kind": "ocr_line"}},
            {"evidence": {**evidence, "matched_text": row["quote"] * 2}},
        )
        for change in changes:
            with self.subTest(change=change):
                self.assertIsNone(explicit_author_conviction_v4({**row, **change}))

    def test_today_requires_verified_source_page_date(self):
        row = cached(*CASES[0])
        statement = "CU2605今日大概率偏弱震荡。"
        self.assertIsNone(explicit_author_conviction_v4({**row, "statement": statement}))
        self.assertIsNone(explicit_author_conviction_v4({**row, "statement": statement,
                                                        "verified_current_page_date": "2026-03-26"}))
        self.assertEqual(explicit_author_conviction_v4({**row, "statement": statement,
                                                        "verified_current_page_date": "2026-03-27"}), "strong")

    def test_new_import_and_fixed_receipt_replay(self):
        row = cached(*CASES[0])
        self.assertEqual(_usage_on_reimport(row, ["铜"], None,
                                            row["source_report_date"], "first_page_issue_date"),
                         (None, False, "strong", None))
        previous = {**row, "product": None, "context_only": False,
                    "usage_conviction": "hedged", "usage_strategy_action": None}
        self.assertEqual(_usage_on_reimport(row, ["铜"], previous,
                                            row["source_report_date"], "first_page_issue_date")[2], "hedged")
        sha, item_id, day = CASES[0]
        bundle = list((ROOT / "data/digest_v2").glob(f"*/{sha}/bundle.json"))[0]
        replay = reproject_bundle_dir(bundle.parent)
        replayed = next(v for v in replay["views"] if v["item_id"] == item_id)
        self.assertEqual(explicit_author_conviction_v4({**replayed,
            "source_report_date": day, "source_date_kind": "first_page_issue_date"}), "strong")


if __name__ == "__main__":
    unittest.main()
