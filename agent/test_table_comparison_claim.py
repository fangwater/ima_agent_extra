import json
import unittest

import pymupdf

from .luna_digest_v2_router import bind_quote_to_page
from .table_comparison_claim import recover


def _line(i, text, x0, x1, y):
    return {"id": f"p1-ocr{i}", "bbox": (x0, y, x1, y + .009), "text": text}


def _fixture(doc, unit=None, draw_borders=True):
    source = doc.new_page(width=1000, height=1000)
    if draw_borders:
        for x in (.03, .18, .33, .56, .715, .82, .97):
            source.draw_line((x * 1000, 135), (x * 1000, 235), width=1.5)
        for y in (.135, .16, .22, .235):
            source.draw_line((30, y * 1000), (970, y * 1000), width=1.5)
        for y in (.18, .20):
            source.draw_line((180, y * 1000), (970, y * 1000), width=1.5)
    lines = [
        _line(0, "棉系数据日报", .48, .85, .07), _line(1, "2026/12/8", .85, .92, .11),
        _line(2, "ITG国贸期货", .81, .95, .027), _line(3, "指标", .08, .125, .144),
        _line(4, "国内棉花期货", .04, .17, .184),
        _line(5, "12月7日" + (f"（{unit}）" if unit else ""), .41, .48, .144),
        _line(6, "12月4日" + (f"（{unit}）" if unit else ""), .61, .67, .144),
        _line(7, "涨跌", .75, .78, .144), _line(8, "涨跌幅", .866, .92, .144),
        _line(9, "CF01", .235, .28, .165), _line(10, "15475", .42, .468, .165),
        _line(11, "15635", .612, .66, .165), _line(12, "-160", .745, .782, .165),
        _line(13, "-1. 02%", .866, .924, .165),
        _line(14, "CF05", .235, .28, .185), _line(15, "15135", .42, .468, .185),
        _line(16, "15285", .612, .66, .185), _line(17, "-150", .745, .782, .185),
        _line(18, "-0.98%", .866, .924, .185),
    ]
    return source, {"page_number": 1, "blocks": [], "ocr": {"lines": lines}}


def _relative_row():
    return {
        "kind": "observed", "subject": "棉花", "metric": "国内棉花期货CF01", "metric_category": "price",
        "raw_value_text": "-1. 02%", "value": "-1.02", "unit": "%", "measure_type": "relative_change",
        "comparison_kind": "dod", "comparison_basis_text": "涨跌幅", "period_text": "12月7日",
        "asof": "2026-12-08", "source_name": "国贸期货", "source_role": "report_publisher",
        "statement": "国内棉花期货CF01涨跌幅为-1.02%。", "quote": "涨跌幅 -1. 02%",
    }


def _try(row, source, page):
    return recover(row, bind_quote_to_page(row["quote"], page), page, source)


class TableComparisonClaimTests(unittest.TestCase):
    def test_one_relative_fact_links_report_date_header_instrument_and_cells(self):
        with pymupdf.open() as doc:
            source, page = _fixture(doc)
            fields, evidence = _try(_relative_row(), source, page)
            self.assertEqual(fields, {"comparison_kind": "explicit_reference", "comparison_basis_text": "12月4日",
                                      "asof": "2026-12-07"})
            self.assertEqual(evidence["comparison_table"]["comparison_date"], "2026-12-04")
            self.assertEqual(evidence["comparison_table"]["displayed_change"], "-160")
            self.assertEqual(evidence["comparison_table"]["displayed_return"], "-1.02%")
            self.assertIsNone(evidence["comparison_table"]["level_unit"])
            self.assertIn("12月4日", evidence["matched_text"])
            self.assertEqual(json.loads(json.dumps(evidence)), evidence)

    def test_absolute_change_requires_printed_unit(self):
        row = {
            **_relative_row(), "measure_type": "absolute_change", "unit": None, "raw_value_text": "-160",
            "value": "-160", "quote": "涨跌 -160", "comparison_basis_text": "涨跌",
            "statement": "国内棉花期货CF01下跌160。",
        }
        for unit in (None, "元/吨"):
            with self.subTest(unit=unit), pymupdf.open() as doc:
                source, page = _fixture(doc, unit)
                result = _try(row, source, page)
                if unit is None:
                    self.assertIsNone(result)
                else:
                    self.assertEqual(result[0]["unit"], unit)
                    self.assertEqual(result[1]["comparison_table"]["level_unit"], unit)

    def test_other_row_wrong_date_and_inconsistent_arithmetic_are_rejected(self):
        row = _relative_row()
        with pymupdf.open() as doc:
            source, page = _fixture(doc)
            for changed in (
                {**row, "metric": "国内棉花期货CF05", "statement": row["statement"].replace("CF01", "CF05")},
                {**row, "period_text": "12月4日"},
                {**row, "source_name": "其他期货"},
                {**row, "asof": "2026-12-09"},
            ):
                self.assertIsNone(_try(changed, source, page))
            page["ocr"]["lines"][11]["text"] = "15000"
            self.assertIsNone(_try(row, source, page))

    def test_ocr_coordinates_alone_do_not_invent_raster_grid(self):
        with pymupdf.open() as doc:
            source, page = _fixture(doc, draw_borders=False)
            self.assertIsNone(_try(_relative_row(), source, page))
