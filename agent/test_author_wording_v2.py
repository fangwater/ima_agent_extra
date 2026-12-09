from __future__ import annotations

import json
from pathlib import Path
import unittest

from agent.author_wording_v2 import VERSION, bound_contract_outlook, explicit_author_wording_v2
from agent.view_usage import bound_author_wording, explicit_wording

ROOT = Path(__file__).resolve().parents[1]
SOURCES = {
    "830ba300cd": "daily/luna-digest-v2.6-text-views-runner--rust_http-gpt-6-luna/830ba300cde8da017d704bc9c4c541d1f7262ee00eb0e3f9fb78e127a75ddc1d",
    "7c322e2f39": "daily/luna-digest-v2.6-text-views-runner--rust_http-gpt-6-luna/7c322e2f392809901ea7ea2ceae103919799390680866be3d73af1b35a37a349",
    "f5080a7611": "daily/luna-digest-v2.6-text-runner--rust_http-gpt-6-luna/f5080a7611f3e403f1bf1f197473028ba1826531466ceab6ff181b22f7f6200e",
    "7d8d6036ef": "daily/luna-digest-v2.6-text-runner--rust_http-gpt-6-luna/7d8d6036ef6c5bbc115de520698e16889058d4197a5d0d5d5cb997cac4d0280b",
    "9a91286648": "luna-digest-v2.6-text-views-runner--rust_http-gpt-6-luna/9a912866483e688bc8672649f0ee585dc77a5a54fd03de937b1379c0bb3323b9",
    "cb55c677ca": "luna-digest-v2.6-text-views-runner--rust_http-gpt-6-luna/cb55c677ca65185221e122d9852385a32f086c88d6e60242839162780b703d41",
}


def cached(sha: str, item_id: str) -> dict:
    path = ROOT / "data/digest_v2" / SOURCES[sha] / "bundle.json"
    if not path.is_file():
        raise unittest.SkipTest("Historical bundle missing")
    return next(v for v in json.loads(path.read_text())["views"] if v["item_id"] == item_id)


class AuthorWordingV2Test(unittest.TestCase):
    def test_repeated_real_cotton_wording(self):
        self.assertEqual(VERSION, "explicit-author-wording-v2")
        for sha, item in (
            ("830ba300cd", "v2-view-17-09cb62a911c8e4d5"),
            ("7c322e2f39", "v2-view-17-3065d26f6775275f"),
        ):
            row = cached(sha, item)
            self.assertEqual(bound_author_wording(row), (None, None))
            self.assertEqual(explicit_wording(row), ("strong", None))
            self.assertEqual(explicit_wording({**row, "old_conviction": "hedged"}), ("hedged", None))

    def test_real_advice_summary_preserves_action(self):
        row = cached("9a91286648", "v2-view-4-0bd249abdc0ae7b1")
        self.assertEqual(bound_author_wording(row), (None, None))
        self.assertEqual(explicit_wording(row), (None, "wait_and_see"))
        self.assertEqual(explicit_wording({**row, "old_action": "hold"}), (None, "hold"))
        self.assertEqual(explicit_wording({**row, "review_status": "needs_code_repair",
                                           "old_action": "hold"}), (None, "hold"))

    def test_source_role_and_action_counterexamples(self):
        row = cached("9a91286648", "v2-view-4-0bd249abdc0ae7b1")
        variants = (
            {"attribution_kind": "cited_source"},
            {"condition_text": "若估值进一步走低"},
            {"review_status": "needs_code_repair"},
            {"statement": row["statement"].replace("建议观望", "考虑做多")},
            {"quote": row["quote"].replace("建议保持观望", "建议做多")},
            {"quote": row["quote"].replace("建议保持观望", "不建议保持观望")},
            {"quote": row["quote"].replace("建议保持观望", "建议做空，建议保持观望")},
            {"quote": row["quote"].replace("建议保持观望", "期权企业建议保持观望")},
            {"quote": row["quote"].replace("建议保持观望", "套保客户建议保持观望")},
            {"contract": "PG2701"},
            {"target_product": "液化石油气"},
            {"evidence": {**row["evidence"], "source_kind": "table_cell"}},
            {"evidence": {**row["evidence"], "matched_text": row["quote"] * 2}},
        )
        for change in variants:
            with self.subTest(change=change):
                self.assertEqual(explicit_author_wording_v2({**row, **change}), (None, None))
        unscoped = cached("f5080a7611", "v2-view-1-3f25b549a36eb809")
        self.assertEqual(explicit_author_wording_v2(unscoped), (None, None))

    def test_cotton_requires_quote_and_summary_agreement(self):
        row = cached("7c322e2f39", "v2-view-17-3065d26f6775275f")
        for change in (
            {"statement": "短期郑棉可能维持区间震荡。"},
            {"quote": "若需求改善，短期郑棉大概率维持区间震荡走势。"},
            {"target_product": "白糖"},
            {"conviction": "hedged"},
            {"evidence": {**row["evidence"], "source_kind": "ocr_line"}},
        ):
            with self.subTest(change=change):
                self.assertEqual(explicit_author_wording_v2({**row, **change}), (None, None))

    def test_real_contract_forecasts_preserve_date_product_contract_and_outlook(self):
        for item in (
            "v2-view-13-9bc36760d1ccbf1b",  # 铜
            "v2-view-14-261bdeb1ea2f2491",  # 氧化铝，阻力位先于支撑位
            "v2-view-17-ee882df34d30cac8",  # 锡
        ):
            with self.subTest(item=item):
                row = cached("cb55c677ca", item)
                self.assertEqual(bound_author_wording(row), (None, None))
                self.assertEqual(explicit_wording(row), ("strong", None))
        tin = cached("cb55c677ca", "v2-view-17-ee882df34d30cac8")
        self.assertEqual(bound_contract_outlook(tin), "宽幅震荡")
        monthly = cached("cb55c677ca", "v2-view-17-94ab0027c1528414")
        self.assertEqual(bound_contract_outlook(monthly), "震荡偏弱")
        self.assertEqual(explicit_wording(monthly), ("strong", None))
        for change in (
            {"contract": "SN2608"},
            {"target_product": "镍"},
            {"statement": tin["statement"].replace("6月11日", "6月12日")},
            {"statement": tin["statement"].replace("宽幅震荡", "震荡偏弱")},
            {"statement": tin["statement"].replace("大概率", "可能")},
            {"attribution_kind": "cited_source"},
            {"quote": tin["quote"].replace("预期，", "若反弹，")},
            {"contract": "CU2607", "statement": tin["statement"].replace("SN2607", "CU2607"),
             "quote": tin["quote"].replace("SN2607", "CU2607")},
        ):
            with self.subTest(change=change):
                self.assertIsNone(bound_contract_outlook({**tin, **change}))
                self.assertEqual(explicit_author_wording_v2({**tin, **change}), (None, None))
        for change in (
            {"contract": "SN2607"},
            {"statement": monthly["statement"].replace("2026年6月", "2026年7月")},
            {"statement": monthly["statement"].replace("震荡偏弱", "宽幅震荡")},
        ):
            with self.subTest(monthly=change):
                self.assertIsNone(bound_contract_outlook({**monthly, **change}))


if __name__ == "__main__":
    unittest.main()
