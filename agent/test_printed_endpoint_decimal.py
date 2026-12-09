from copy import deepcopy
import unittest

from . import regional_inventory_delta
from .historical_native_fact_revision import replay
from .luna_digest_v2_contract import project_page_extraction
from .luna_digest_v2_reproject import build_pages_from_route
from .paths import ROOT, local_path, read_json
from .printed_endpoint_decimal import VerifiedInventoryEndpoints, supports_calculated_value


class EndpointDecimalTest(unittest.TestCase):
    def test_two_printed_operands_bind_only_the_calculated_difference(self):
        raw = "由10.3 万吨增至\n11.3 万吨"
        row = {"measure_type": "absolute_change", "kind": "derived", "raw_value_text": raw,
               "value": "1.0", "unit": "万吨", "quote": "佛山库存由10.3 万吨增至11.3 万吨"}
        evidence = {"page_number": 8, "matched_text": row["quote"]}
        source = {"archived_evidence": evidence, "page_number": 8, "raw_endpoint_text": raw,
                  "start": {"printed_amount": "10.3", "value": "10.3", "unit": "万吨", "date": "2026-11-30",
                            "anchor": {"text": "10.3 万吨"}},
                  "end": {"printed_amount": "11.3", "value": "11.3", "unit": "万吨", "date": "2026-12-03",
                          "anchor": {"text": "11.3 万吨"}},
                  "calculation": {"operation": "end_minus_start", "value": "1.0", "unit": "万吨", "printed": False}}
        bind = VerifiedInventoryEndpoints("pdf", 8, row, source)
        self.assertTrue(supports_calculated_value(row, evidence, bind, "pdf", 8))
        self.assertFalse(supports_calculated_value(row, evidence, source, "pdf", 8))
        self.assertFalse(supports_calculated_value(row, evidence, bind, "another", 8))
        self.assertFalse(supports_calculated_value(row, evidence, bind, "pdf", 7))
        for edit in ({"kind": "observed"}, {"value": "11.3"}, {"value": "-1.0"}, {"unit": "吨"},
                     {"raw_value_text": "11.3"}, {"quote": "佛山库存增加1.0万吨"}):
            changed = {**row, **edit}
            with self.subTest(edit=edit):
                self.assertFalse(supports_calculated_value(changed, evidence, bind, "pdf", 8))
                self.assertFalse(supports_calculated_value(changed, evidence,
                                 VerifiedInventoryEndpoints("pdf", 8, changed, source), "pdf", 8))
        wrong = deepcopy(source)
        wrong["calculation"]["printed"] = True
        self.assertFalse(supports_calculated_value(row, evidence, VerifiedInventoryEndpoints("pdf", 8, row, wrong), "pdf", 8))

    def test_original_four_city_receipts_and_standalone_contract(self):
        from .claim_review import FIELDS

        folder = ROOT / "data/agent_improvements/historical-regional-inventory-endpoints-v1-20261209"
        if not (folder / "manifest.json").is_file():
            self.skipTest("Requires the archived Baocheng copper and aluminum weekly report")
        entry = read_json(folder / "manifest.json")["runs"][0]
        bundle = read_json(local_path(entry["bundle_path"]))
        self.assertEqual(replay(regional_inventory_delta, bundle), bundle)
        meta = bundle["revision_projection"]
        pages, _ = build_pages_from_route(read_json(local_path(meta["route_path"])))
        for fact in bundle["facts"]:
            if fact["item_id"] not in entry["fact_ids"]:
                continue
            receipt = meta["proofs"][fact["item_id"]]
            source = receipt["source_proof"]
            fields = {k: fact.get(k) for k in FIELDS["facts"]}
            self.assertEqual(fields["kind"], "derived")
            self.assertEqual(fact["review_status"], "review_required")
            self.assertIsNone(fact["series_candidate_key"])
            page = pages[fact["page_number"]]
            kwargs = {"report_products": meta["products"], "apply_evidence_repairs": False}
            normal, = project_page_extraction({"facts": [fields]}, page, bundle["pdf_sha256"], **kwargs)["facts"]
            self.assertIn("raw_value_text_ambiguous_number", normal["diagnostics"])
            scoped, = project_page_extraction({"facts": [fields]}, page, bundle["pdf_sha256"], **kwargs,
                       **regional_inventory_delta.validator_options(fields, bundle["pdf_sha256"], source))["facts"]
            self.assertEqual(scoped["diagnostics"], [])
