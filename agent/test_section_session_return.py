import unittest
from copy import deepcopy
from decimal import Decimal

from . import section_session_return as rule


def observation():
    return {"subject": "铜主力合约", "quote": "铜：夜盘铜主力合约收涨2.91%。",
            "statement": "铜主力合约夜盘收涨。", "metric": "铜主力合约夜盘涨幅", "metric_category": "price",
            "value": "2.91", "raw_value_text": "2.91%", "unit": "%", "source_role": "unknown",
            "measure_type": "rate_change", "comparison_kind": "unknown", "kind": "observed",
            "period_text": "夜盘", "canonical_product": "铜", "evidence": {"source_kind": "native_block"},
            "diagnostics": [rule.DIAGNOSTIC], "review_status": "needs_code_repair"}


class SectionSessionReturnTests(unittest.TestCase):
    def test_direction_only_summary_is_supported_by_the_exact_quoted_number(self):
        row = observation()
        self.assertTrue(rule.plausible(row))
        self.assertEqual(rule._printed_fields(row)["printed_percentage"], "2.91%")
        falling = dict(row, quote="铜：夜盘铜主力合约收跌2.91%。", metric="铜主力合约夜盘跌幅",
                       statement="铜主力合约夜盘收跌2.91%。", value=Decimal("-2.91"))
        self.assertEqual(rule._printed_fields(falling)["verb"], "收跌")
        self.assertIsNone(rule._printed_fields(dict(falling, value="2.91")))

    def test_reject_product_side_summary_and_period_mismatch(self):
        row = observation()
        for change in ({"canonical_product": "锌"}, {"quote": "锌：夜盘铜主力合约收涨2.91%。"},
                       {"quote": "铜：夜盘铜精矿收涨2.91%。", "subject": "铜精矿"},
                       {"period_text": "日盘"}, {"value": "2.90"},
                       {"statement": "铜主力合约夜盘收涨3%。"}, {"statement": "铜主力合约预计收涨。"},
                       {"metric": "铜精矿夜盘涨幅"}, {"raw_value_text": "-2.91%"}):
            self.assertIsNone(rule._printed_fields(dict(row, **change)), change)
        for change in ({"quote": "铜：夜盘铜主力合约可能收涨2.91%。"},
                       {"quote": "铜：夜盘铜主力合约收涨2.91个百分点。"},
                       {"quote": "铜：夜盘铜主力合约收涨约2.91%。"}, {"comparison_kind": "dod"},
                       {"asof": "2026-12-07"}, {"review_status": "verified"}, {"source_name": "交易所"}):
            self.assertFalse(rule.plausible(dict(row, **change)), change)

    def test_original_geometry_and_overpaint(self):
        from .historical_quote_claim_identity import _stage_outputs
        from .history_claim_projection import _archived_route
        from .luna_digest_v2_reproject import build_pages_from_route
        from .paths import ROOT, read_json, local_path
        import pymupdf

        fixture = ROOT / "data/agent_improvements/session-return-sections-20261209/census.json"
        if not fixture.exists():
            self.skipTest("Local archived source is unavailable")
        index = read_json(fixture)
        rec = next(r for r in index["rows"] if r["candidate"])
        path = local_path(rec["bundle_path"])
        bundle = read_json(path)
        row = next(r for r in bundle["facts"] if r["item_id"] == rec["item_id"])
        route_path, route, _ = _archived_route(path, bundle)
        self.assertEqual(len(_stage_outputs(route_path, rec["pdf_sha256"], {row["item_id"]})[row["item_id"]]), 1)
        page = build_pages_from_route(route)[0][row["page_number"]]
        with pymupdf.open(local_path(bundle["pdf_path"])) as doc:
            physical = doc[row["page_number"] - 1]
            proof = rule.proof(row, page, physical, rec["pdf_sha256"], None)
            self.assertEqual(proof["fields"], {"measure_type": "relative_change"})
            copied = deepcopy(row)
            copied["evidence"]["bboxes"][0][0] += .02
            self.assertIsNone(rule.proof(copied, page, physical, rec["pdf_sha256"], None))
            box = pymupdf.Rect(proof["heading"]["bbox"]) * pymupdf.Matrix(physical.rect.width, physical.rect.height)
            physical.draw_rect(box, color=None, fill=(1, 1, 1))
            self.assertIsNone(rule.proof(row, page, physical, rec["pdf_sha256"], None))
