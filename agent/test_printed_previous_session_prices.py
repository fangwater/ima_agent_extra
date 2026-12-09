"""The issue date must not become a trading date or change the chosen price measure."""

import unittest

from . import printed_previous_session_prices as rule

LINE = ("（1）v2701合约昨日收盘价5267元，相较前日收盘上涨168元，上涨3.29%，"
        "成交量2037080手，较前日增加564199手，持仓量1053350手，较前日增加36201手")
LEVEL = dict(subject="聚氯乙烯v2701期货", metric="v2701合约收盘价", canonical_product="聚氯乙烯",
             measure_type="level", comparison_kind="unknown", statement="v2701合约昨日收盘价为5267元。",
             value="5267", unit="元", raw_value_text="5267", quote="v2701合约昨日收盘价5267元")
DELTA = dict(LEVEL, measure_type="absolute_change", metric="收盘价变化", statement="v2701合约较前日收盘上涨168元。",
             value="168", raw_value_text="168", quote="相较前日收盘上涨168元", comparison_kind="dod",
             comparison_basis_text="相较前日收盘")
RETURN = dict(DELTA, measure_type="relative_change", metric="v2701合约涨幅", unit="%", value="3.29",
              raw_value_text="3.29%", quote="上涨3.29%", statement="v2701合约收盘价较前日上涨3.29%。")


class PreviousSessionPriceTest(unittest.TestCase):
    def test_contract_price_and_both_returns(self):
        for row in (LEVEL, DELTA, RETURN):
            claim = rule.price_claim(row, LINE, "聚氯乙烯", "V")
            self.assertEqual(claim["contract"], "v2701")
            self.assertEqual(claim["previous_close_comparison"], row["measure_type"] != "level")
            self.assertNotIn("成交量", claim["printed_price_span"])

    def test_reject_wrong_contract_dates_price_basis_and_unit(self):
        for base, change in (
            (LEVEL, {"subject": "聚氯乙烯v2705合约"}), (LEVEL, {"canonical_product": "聚乙烯"}),
            (LEVEL, {"statement": "v2701合约今日收盘价为5267元。"}),
            (LEVEL, {"metric": "同品种现货收盘价"}), (LEVEL, {"comparison_basis_text": "较昨日"}),
            (DELTA, {"statement": "v2701合约收盘价下跌168元。"}), (DELTA, {"metric": "v2705收盘价变化"}),
            (RETURN, {"value": "-3.29"}), (RETURN, {"unit": "百分点"}),
            (RETURN, {"statement": "v2701合约预计上涨3.29%。"}), (RETURN, {"quote": "上涨168元"}),
        ):
            with self.subTest(change=change):
                self.assertIsNone(rule.price_claim({**base, **change}, LINE, "聚氯乙烯", "V"))
        self.assertIsNone(rule.price_claim(RETURN, LINE.replace("上涨3.29%", "下跌3.29%"), "聚氯乙烯", "V"))
        self.assertIsNone(rule.price_claim(LEVEL, LINE, "短纤", "PF"))
        self.assertIsNone(rule.price_claim(RETURN, LINE + "。上涨3.29%。", "聚氯乙烯", "V"))

    def test_negative_return_uses_printed_move_and_signed_field(self):
        falling = LINE.replace("上涨", "下跌")
        row = {**RETURN, "metric": "v2701合约跌幅", "value": "-3.29", "quote": "下跌3.29%",
               "statement": "v2701合约跌幅为3.29%。"}
        self.assertIsNotNone(rule.price_claim(row, falling, "聚氯乙烯", "V"))
        self.assertIsNone(rule.price_claim({**row, "metric": "涨幅"}, falling, "聚氯乙烯", "V"))

    def test_verified_or_unrelated_diagnostics_stay_out(self):
        row = {**DELTA, "asof": "2026-10-29", "period_text": "昨日", "page_number": 8, "kind": "observed",
               "metric_category": "price", "evidence": {"source_kind": "ocr_line", "matched_text": LINE},
               "review_status": "code_validated", "review_reason": "single_pass_code_validated", "diagnostics": []}
        self.assertTrue(rule.plausible(row))
        for changes in ({"review_status": "verified"}, {"period_text": "上周"},
                        {"price_basis": "spot"}, {"asof": None},
                        {"review_status": "needs_code_repair", "diagnostics": ["missing_attribution"]}):
            self.assertFalse(rule.plausible({**row, **changes}))


class ArchivedPreviousSessionPriceTest(unittest.TestCase):
    def test_frozen_price_repair_renders_both_pages_and_replays(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from . import previous_session_price_review as review
        from .historical_revision_projection import replay_projection
        from .historical_same_issue_pages import restore_same_issue_pages
        from .history_claim_projection import _archived_route, adapt_route
        from .luna_digest_v2_reproject import build_pages_from_route
        from .paths import ROOT, local_path, read_json

        path = ROOT / "data/agent_improvements/historical-previous-session-prices-pending-parent-preview-20261209/manifest.json"
        if not path.is_file():
            self.skipTest("Archived price source fixture unavailable")
        entry = next(e for e in read_json(path)["runs"] if len(e["fact_ids"]) == 2)
        child = read_json(local_path(entry["bundle_path"]))
        self.assertEqual(replay_projection(child), child)
        meta = child["revision_projection"]
        parent_path = local_path(meta["parent_bundle"])
        parent = read_json(parent_path)
        pdf = local_path(parent["pdf_path"])
        _, route, _ = _archived_route(parent_path, parent)
        effective, edition = adapt_route(route, pdf, parent)
        effective, _ = restore_same_issue_pages(route, effective, edition, pdf, parent)
        pages, _ = build_pages_from_route(effective)
        targets = [r for r in child["facts"] if r["item_id"] in entry["fact_ids"]]
        with TemporaryDirectory(dir=ROOT / "tmp") as folder:
            sources, contexts, images, blocked = review.ordinary_review_inputs(
                targets, pages, pdf, child["pdf_sha256"], Path(folder))
            self.assertEqual(blocked, {})
            for row in targets:
                source = sources[row["item_id"]]
                self.assertEqual(source["support_pages"], [1, row["page_number"]])
                self.assertEqual(source["printed_price"]["contract"], source["price_table"]["contract"]["text"])
                self.assertTrue(set(source["support_pages"]) <= images.keys())
                self.assertTrue(row["value"].startswith("-"))
                self.assertFalse(row["raw_value_text"].startswith("-"))
                self.assertEqual(row["period_text"], "昨日")
                self.assertIsNone(row["asof"])
                with self.assertRaises(ValueError):
                    review.review_source(row, {row["page_number"]: contexts[row["page_number"]]})
                with self.assertRaises(ValueError):
                    review.review_source({**row, "asof": source["issue_date"]}, contexts)

    def test_price_and_two_lot_review_prompts_are_distinct(self):
        from . import previous_session_price_review, previous_session_lot_levels_review, previous_session_lots_review
        from .independent_review_v10 import _prompt
        reviews = (previous_session_price_review, previous_session_lot_levels_review, previous_session_lots_review)
        context = {"items": {r.SOURCE_KEY: {r.SOURCE_KEY: {}} for r in reviews}}
        text = _prompt(context, previous_session_price_review.VERSION)
        self.assertTrue(text.startswith("".join(r.NOTE for r in reviews)))
        self.assertTrue(all(text.count(r.NOTE) == 1 for r in reviews))
