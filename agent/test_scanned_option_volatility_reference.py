from copy import deepcopy
import unittest

import pymupdf

from .history_claim_projection import _archived_route
from .luna_digest_v2_reproject import build_pages_from_route
from .paths import ROOT, local_path, read_json
from .scanned_option_volatility_reference import is_state_scalar, source_cells


class VolatilityReferenceTest(unittest.TestCase):
    def test_state_and_measured_annual_mean(self):
        row = {"kind": "observed", "metric": "隐含波动率相对均值", "measure_type": "qualitative_state",
               "quote": "隐含波动率维持在均值0.5692上方水平波动", "value": "0.5692", "unit": None}
        self.assertTrue(is_state_scalar(row))
        for override in ({"metric": "隐含波动率均值"}, {"metric": "年平均隐含波动率"},
                         {"quote": "隐含波动率为0.5692"}, {"kind": "estimate"}):
            with self.subTest(override=override):
                self.assertFalse(is_state_scalar({**row, **override}))

    def test_original_page_and_independent_columns(self):
        pool = ROOT / "data/agent_improvements/option-iv-benchmark-source-census-20261209/source-and-receipt-verified.json"
        if not pool.is_file():
            self.skipTest("Requires the archived November 12 option report and frozen OCR")
        entry = next(r for r in read_json(pool)["rows"] if r["item_id"] == "v2-fact-2-c7016ed963c3c0f2")
        path = local_path(entry["bundle"])
        bundle = read_json(path)
        row = next(r for r in bundle["facts"] if r["item_id"] == entry["item_id"])
        _, route, _ = _archived_route(path, bundle)
        page = build_pages_from_route(route)[0][2]
        prepared = read_json(local_path(entry["source_proof"]["prepared_path"]))
        frozen = prepared["pages"][1]
        dpi = prepared["parse_config"]["dpi"]
        with pymupdf.open(local_path(bundle["pdf_path"])) as document:
            physical = document[1]
            result = source_cells(row, page, frozen, physical, "2026-11-12", dpi)
            self.assertEqual((result["weighted_value_percent"], result["annual_mean_percent"]), ("51.90%", "56.92%"))
            self.assertEqual((result["narrative_side"], result["weighted_table_side"]), ("上", "下"))
            self.assertIsNone(source_cells(row, page, frozen, physical, "2026-11-11", dpi))
            self.assertIsNone(source_cells({**row, "value": "0.5190"}, page, frozen, physical, "2026-11-12", dpi))
            self.assertIsNone(source_cells(row, page, {**frozen, "image_sha256": "0"*64}, physical, "2026-11-12", dpi))
            other_header = deepcopy(page)
            for line in other_header["ocr"]["lines"]:
                if line["text"] == "年平均隐波率":
                    line["text"] = "加权隐波率"
            self.assertIsNone(source_cells(row, other_header, frozen, physical, "2026-11-12", dpi))


if __name__ == "__main__":
    unittest.main()
