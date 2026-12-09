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


class SectionReviewTests(unittest.TestCase):
    def test_duplicate_and_missing_decisions_keep_their_individual_claims_pending(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        import json

        from . import fact_projection_policy as policy, luna_digest_v2_runner as runner
        from .historical_quote_claim_identity import _stage_outputs
        from .history_claim_projection import _archived_route
        from .luna_digest_v2_reproject import build_pages_from_route
        from .paths import ROOT, read_json, local_path

        fixture = ROOT / "data/agent_improvements/historical-section-session-return-v1-20261209/manifest.json"
        if not fixture.is_file():
            self.skipTest("Local archived extraction is unavailable")
        entry, = read_json(fixture)["runs"]
        child = read_json(local_path(entry["bundle_path"]))
        parent_path = local_path(child["revision_projection"]["parent_bundle"])
        route_path, route, _ = _archived_route(parent_path, read_json(parent_path))
        pdf = local_path(child["pdf_path"])
        digest = child["pdf_sha256"]
        ids = sorted(entry["fact_ids"])
        prepared = {"pdf_path": str(pdf), "sha256": digest, "page_count": child["page_count"],
                    "pages": list(build_pages_from_route(route)[0].values())}
        first = _stage_outputs(route_path, digest, set(ids))

        def response(prompt, schema, model, **kwargs):
            data = json.loads(prompt.rpartition("Input JSON follows:\n")[2])
            if "decisions" in schema["properties"]:
                decisions = []
                for item in data["items"]:
                    iid = item["item_id"]
                    decision = {"item_id": iid, "decision": "verified", "reason": "隔离测试", "revision_fields": []}
                    decisions.extend([decision] * {ids[0]: 2, ids[1]: 0, ids[2]: 1}[iid])
                return {"decisions": decisions, "omissions": []}, {}
            pages = [{"page_number": p["page_number"], "page_role": "mixed", "views": [], "visual_gaps": [],
                      "facts": [raw for hits in first.values() for n, raw, _, _ in hits if n == p["page_number"]]}
                     for p in data["pages"]]
            return {"pages": pages}, {}

        with TemporaryDirectory(dir=ROOT / "tmp") as tmp, patch.object(runner, "SOURCE_STRUCTURE", policy.STRUCTURE_V27):
            result = runner.run_document_v2(pdf, Path(tmp), prepared=prepared, expected_sha256=digest,
                                            transport=response, text_only=True, run_review=True,
                                            report_products=child["revision_projection"]["products"],
                                            enable_view_patch=False, enable_recall_probe=False)
        self.assertFalse(result["stage_failures"])
        self.assertEqual({r["item_id"]: r["review_status"] for r in result["facts"]},
                         {ids[0]: "review_required", ids[1]: "review_required", ids[2]: "verified"})
