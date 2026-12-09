import unittest
import pymupdf

from .historical_stainless_cost_levels import OriginalCostIndex, decide_on_page, decision
from .prepare import _bbox


_SOURCE = ("截至\n11 月13 日，\n短流程工艺冶炼304 冷轧成本\n13293元/ 吨、周环比上调\n15 元"
           "\n/ 吨，\n外购高镍铁工艺冷轧成本13504元/ 吨、上调\n67元/ 吨；")
_BOX = [.1, .2, .8, .3]
_ROW = {"kind": "estimate", "measure_type": "level", "metric": "成本", "metric_category": "cost_profit",
        "unit": "元/吨", "comparison_kind": "unknown", "source_role": "unknown",
        "quote": "外购高镍铁工艺冷轧成本13504元/ 吨", "diagnostics": ["quote_not_found_on_page"],
        "value": "13504", "raw_value_text": "13504", "subject": "外购高镍铁工艺冷轧成本",
        "period_text": "截至11月13日", "statement": "外购高镍铁工艺冷轧成本为13504元/吨。"}


def _check(row, *, active=True, source=_SOURCE, box=_BOX):
    p = {"page_number": 3, "blocks": [{"id": "b1", "bbox": _BOX, "text": source}]}
    candidate = {"page_number": 3, "layer": "native_pdf", "active_edition": active,
                 "bboxes": [box], "text": source}
    return decision(row, candidate, {3: p, 4: {"page_number": 4}}, 4)


class HistoricalStainlessCostLevelsTest(unittest.TestCase):
    def test_rebinds_complete_dated_method_specific_estimate(self):
        result = _check(_ROW)
        self.assertEqual(result["page_number"], 3)
        self.assertEqual(result["fields"]["quote"], _SOURCE)
        self.assertEqual(result["evidence"]["bboxes"], [_BOX])

    def test_blocks_method_value_date_role_and_geometry_swaps(self):
        for changes in (
            {"subject": "短流程工艺冶炼304冷轧成本"}, {"value": "13293"}, {"period_text": "截至11月14日"},
            {"kind": "forecast"}, {"source_role": "report_publisher"}, {"measure_type": "absolute_change"},
        ):
            self.assertIsNone(_check({**_ROW, **changes}))
        self.assertIsNone(_check(_ROW, active=False))
        self.assertIsNone(_check(_ROW, box=[.1,.4,.8,.5]))

    def test_daily_prepared_page_discovers_complete_source_frame(self):
        page = {"page_number": 3, "blocks": [{"id": "b1", "bbox": _BOX, "text": _SOURCE}]}
        outcome = decide_on_page({**_ROW, "page_number": 3}, page, {3: page})
        self.assertEqual(outcome["page_number"], 3)
        self.assertEqual(outcome["source_span"], _SOURCE)

    def test_original_index_blocks_duplicate_frame_on_excluded_page(self):
        with pymupdf.open() as doc:
            doc.new_page()
            source = doc.new_page()
            source.insert_text((60, 90), _SOURCE, fontname="china-s", fontsize=8)
            prepared = {"page_number": 2, "blocks": [
                {"id": f"b{b[5]}", "bbox": _bbox(b[:4], source), "text": b[4]}
                for b in source.get_text("blocks")
            ]}
            row = {**_ROW, "page_number": 1}
            pages = {1: {"page_number": 1}, 2: prepared}
            proof = OriginalCostIndex(doc).decide(row, pages)
            self.assertEqual(proof["page_number"], 2)
            excluded = doc.new_page()
            excluded.insert_text((60, 90), _SOURCE, fontname="china-s", fontsize=8)
            self.assertIsNone(OriginalCostIndex(doc).decide(row, pages))
