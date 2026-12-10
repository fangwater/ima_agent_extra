import unittest

import pymupdf

from .cached_view_evidence import load_cached_view_pages
from .native_physical_forecasts import analyze, _reading, _window
from .paths import ROOT, local_path, read_json, sha256


class NativePhysicalForecastTests(unittest.TestCase):
    def test_exact_physical_forecast_does_not_inherit_price_or_flatten_conditions(self):
        quote = "如果供应端收紧的预期不变，后续预计菜油库存将逐步去库"
        reading = _reading(quote, "inventory", "菜油")
        self.assertEqual(reading.condition, "供应端收紧的预期不变")
        self.assertEqual(reading.time, "后续")
        self.assertEqual(reading.direction, "tight_or_draw")
        for invalid in (
            quote + "，因此菜油价格有望上涨",
            quote + "，但也可能连续累库",
            quote.replace("菜油", "豆油"),
            "研究机构表示，" + quote,
            "菜油库存昨日下降",
        ):
            with self.subTest(invalid=invalid):
                self.assertIsNone(_reading(invalid, "inventory", "菜油"))
        source = "此前购销未明显变化。" + quote + "。关注后续出库。"
        restored, before, following = _window(source, "菜油库存将逐步去库")
        self.assertEqual(restored, quote + "。")
        self.assertEqual(before, "此前购销未明显变化")
        self.assertEqual(following, "关注后续出库。")

    def test_original_sources_reproduce_conditions_and_hold_mixed_price_sentence(self):
        receipt = ROOT / "data/agent_improvements/native-physical-forecasts-2025-20261210/readback.json"
        if not receipt.is_file():
            self.skipTest("Original report readback unavailable")
        rows = read_json(receipt)["results"]
        selected = [entry for entry in rows if entry["proof"]]
        refused = [entry for entry in rows if entry["cached_source"] and
                   entry["status"] == "neighbor_scope_or_table_contamination"]
        self.assertTrue(refused)
        self.assertGreaterEqual(len({entry["institution"] for entry in selected}), 2)
        for entry in [*selected, *refused]:
            with self.subTest(institution=entry["institution"], item=entry["item_id"]):
                bundle = read_json(local_path(entry["bundle_path"]))
                path = local_path(bundle["pdf_path"])
                self.assertEqual(sha256(path), entry["pdf_sha256"])
                n = entry["page_number"]
                source = load_cached_view_pages(local_path(entry["route_path"]), entry["pdf_sha256"], page_numbers={n},
                                                pinned_sources={str(n): entry["cached_source"]}, include_table_geometry=True)
                row = entry["original_item"]
                with pymupdf.open(path) as doc:
                    reason, proof = analyze(row, source[n], doc[n-1], entry["products"])
                self.assertEqual(reason, entry["status"])
                self.assertEqual(proof, entry["proof"])
                if not proof:
                    continue
                fields = proof["fields"]
                self.assertEqual(fields["direction"], "unknown")
                self.assertIsNone(fields["price_direction"])
                self.assertEqual(fields["price_implication"], "unknown")
                if fields["condition_text"]:
                    self.assertIn(fields["condition_text"], fields["statement"])
                if fields["horizon_text"]:
                    self.assertIn(fields["horizon_text"], fields["statement"])
                self.assertTrue(entry["extraction"]["receipt_file_sha256"])
                self.assertFalse(proof["admission"])
