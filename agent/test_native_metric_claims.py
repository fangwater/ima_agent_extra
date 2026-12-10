import unittest

import pymupdf

from .cached_view_evidence import load_cached_view_pages
from .luna_digest_v2_contract import build_template_statement
from .native_metric_claims import analyze, surface
from .paths import ROOT, local_path, read_json, sha256


class NativeMetricClaimsTests(unittest.TestCase):
    @staticmethod
    def maintenance_view():
        quote = "PTA装置按计划检修，供应端压力略有缓解。"
        return {
            "quote": quote, "statement": quote, "subject": "PTA供应", "target_product": "PTA",
            "topic_slot": "supply", "stance_type": "fundamental_driver", "assertion_role": "forecast_or_view",
            "attribution_kind": "author", "review_status": "needs_code_repair", "metric_direction": "tight_or_draw",
            "diagnostics": ["non_price_topic_cannot_assert_price_direction"], "horizon_bucket": "unspecified",
            "evidence": {"source_kind": "native_block", "bboxes": [[.1, .1, .2, .2]]},
        }

    def test_maintenance_and_supply_pressure_keep_their_exact_scope(self):
        row = self.maintenance_view()
        _, parsed = surface(row)
        self.assertEqual(parsed["printed_metrics"]["maintenance"]["asset"], "装置")
        self.assertEqual(parsed["printed_metrics"]["supply"]["direction"], "down")
        for invalid in (
            row["statement"].replace("装置", "产线"),
            row["statement"].replace("按计划", "提前"),
            row["statement"].replace("略有", ""),
            row["statement"].replace("缓解", "增加"),
            "本周" + row["statement"],
            row["statement"] + "PTA价格因此反弹。",
        ):
            with self.subTest(invalid=invalid):
                self.assertIsNone(surface({**row, "statement": invalid})[1])

    def test_original_reports_replay_positive_and_ambiguous_negative_examples(self):
        receipt = ROOT / "data/agent_improvements/native-metric-claims-2025-20261210/readback.json"
        if not receipt.is_file():
            self.skipTest("Original report readback fixtures unavailable")
        reports = read_json(receipt)["results"]
        accepted = set()
        for recorded in reports:
            if not recorded["cached_source"]:
                continue
            with self.subTest(institution=recorded["institution"]):
                parent = read_json(local_path(recorded["bundle_path"]))
                pdf = local_path(parent["pdf_path"])
                self.assertEqual(sha256(pdf), recorded["pdf_sha256"])
                number = recorded["page_number"]
                cache = recorded["cached_source"]
                pages = load_cached_view_pages(local_path(recorded["route_path"]), recorded["pdf_sha256"],
                                               page_numbers={number}, include_table_geometry=True,
                                               pinned_sources={str(number): cache})
                row = recorded["original_item"]
                with pymupdf.open(pdf) as doc:
                    status, proof = analyze(row, pages[number], doc[number - 1], recorded["products"])
                self.assertEqual(status, recorded["status"])
                self.assertEqual(proof, recorded["proof"])
                if proof:
                    accepted.add(recorded["institution"])
                    self.assertEqual(proof["fields"]["direction"], "unknown")
                    self.assertIsNone(proof["fields"]["price_direction"])
                    self.assertEqual(proof["fields"]["statement"], row["statement"])
                    self.assertEqual(proof["fields"]["driver_tags"], row["driver_tags"])
                    template = build_template_statement({**row, **proof["fields"]})
                    self.assertNotIn("偏空", template)
                    self.assertNotIn("偏多", template)
                    self.assertNotIn("template_statement", proof["fields"])
                    self.assertTrue(recorded["extraction"]["receipt_file_sha256"])
                    self.assertFalse(proof["admission"])
        self.assertEqual(accepted, {"广金期货", "中辉期货"})
