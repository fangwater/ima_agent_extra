import unittest
from copy import deepcopy

import pymupdf

from . import printed_flat_comparison_level as rule
from .historical_quote_claim_identity import _stage_outputs
from .historical_revision_projection import replay_projection
from .history_claim_projection import _archived_route
from .luna_digest_v2_reproject import build_pages_from_route
from .paths import ROOT, local_path, read_json


class PrintedFlatComparisonLevelTests(unittest.TestCase):
    def test_original_rows_visible_and_immutable(self):
        index = ROOT / "data/agent_improvements/historical-printed-flat-comparison-level-v1-verified-20261209/manifest.json"
        if not index.exists():
            self.skipTest("Local archived extraction is unavailable")
        entry, = read_json(index)["runs"]
        child = read_json(local_path(entry["bundle_path"]))
        parent_path = local_path(child["revision_projection"]["parent_bundle"])
        parent = read_json(parent_path)
        route_path, route, _ = _archived_route(parent_path, parent)
        digest = entry["pdf_sha256"]
        matches = _stage_outputs(route_path, digest, set(entry["fact_ids"]))
        self.assertEqual(replay_projection(child), child)
        pages, _ = build_pages_from_route(route)
        old = {row["item_id"]: row for row in parent["facts"]}
        new = {row["item_id"]: row for row in child["facts"]}

        for iid in entry["fact_ids"]:
            row = old[iid]
            self.assertEqual(len(matches[iid]), 1)
            number = row["page_number"]
            with self.subTest(metric=row["metric"]), pymupdf.open(local_path(parent["pdf_path"])) as doc:
                physical = doc[number - 1]
                updated = new[iid]
                proof = rule.proof(row, pages[number], physical, digest, None)
                self.assertIsNotNone(proof)
                self.assertEqual(updated["measure_type"], "level")
                self.assertEqual(updated["review_status"], "review_required")
                self.assertIsNone(updated["comparison_basis_text"])
                self.assertEqual(updated["comparison_kind"], "unknown")
                for key in ("value", "unit", "raw_value_text", "quote", "statement", "evidence", "period_text"):
                    self.assertEqual(updated[key], row[key])
                bad_geometry = deepcopy(row)
                bad_geometry["evidence"]["bboxes"][0][0] += .04
                self.assertIsNone(rule.proof(bad_geometry, pages[number], physical, digest, None))
                box = pymupdf.Rect(proof["native_lines"][0]["bbox"])
                physical.draw_rect(box * pymupdf.Matrix(physical.rect.width, physical.rect.height),
                                   color=None, fill=(1, 1, 1))
                self.assertIsNone(rule.proof(row, pages[number], physical, digest, None))

    def test_unchanged_statement_does_not_justify_a_scalar_change_or_forecast(self):
        row = {
            "review_status": "needs_code_repair", "diagnostics": [rule.DIAGNOSTIC], "kind": "observed",
            "measure_type": "qualitative_state", "subject": "全国焦化厂", "metric": "全国焦化厂平均开工率",
            "value": "68.2", "unit": "%", "raw_value_text": "68.2%", "comparison_kind": "unknown",
            "comparison_basis_text": "环比持平", "quote": "全国焦化厂平均开工率68.2%，环比持平",
            "statement": "全国焦化厂平均开工率为68.2%，环比持平。",
        }
        self.assertTrue(rule.plausible(row))
        for change in (
            {"kind": "forecast"}, {"metric": "全国焦化厂平均开工率变化"}, {"value": "68.3"},
            {"unit": "个百分点"}, {"quote": "全国焦化厂平均开工率68.2%以上，环比持平"},
            {"quote": "全国焦化厂平均开工率68.2%，环比持平但仍待确认"},
            {"quote": "全国焦化厂平均开工率从68.2%，环比持平"},
            {"quote": "全国焦化厂平均开工率68.2%，环比持平", "statement": "全国焦化厂平均开工率为68.2%，同比持平。"},
            {"comparison_kind": "mom"}, {"period_text": "昨日"}, {"asof": "2026-11-01"},
            {"region": "山东"}, {"source_name": "交易所"},
        ):
            with self.subTest(change=change):
                self.assertFalse(rule.plausible({**row, **change}))
