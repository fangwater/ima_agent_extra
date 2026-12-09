import unittest
from copy import deepcopy
from types import SimpleNamespace

from .historical_comparison_scope_revision import PENDING_CONTINUATION_DIAGNOSTIC, project_pending_comparison
from .historical_comparison_table_continuation import decision


def _cell(literal, column, upper, lower, *, width=1):
    return {"text": literal, "bbox": [.05 + column * .11, upper, .05 + (column + width) * .11, lower]}


def _record(owner, start, stop, *, year="-27.87"):
    return [_cell(value, index, start, stop) for index, value in enumerate(
        (owner, "1394.3603", "-0.2", "-0.2", "-3.34", "-11.75", year), start=1
    )]


def _heading(number, title, stamp, y):
    return [
        [_cell(f"图表{number}：{title}涨跌幅", 0, y, y + .02, width=8)],
        [_cell(label, index, y + .02, y + .06) for index, label in enumerate(
            ("日涨跌幅（%）", "周涨跌幅（%）", "月涨跌幅（%）", "季涨跌幅（%）", "今年涨跌幅（%）"), start=3
        )],
        [_cell(label, index, y + .025, y + .05) for index, label in enumerate((stamp, "行业", "现价"))],
        [],
    ]


def _grids():
    prior = _heading(3, "中信行业指数", "2026-11-23", .71) + [_record("基础化工", .85, .875)]
    continuation = [
        _record("钢铁", .08, .10), _record("机械", .10, .12), _record("汽车", .12, .14),
        [_cell("资料来源：万得 中信期货研究所", 0, .14, .16, width=8)],
    ]
    following = _heading(4, "海外商品", "2026-11-20", .7) + [_record("NYMEX原油", .76, .78)]
    return [prior], [continuation, following]


_ROW = {
    "page_number": 5, "asof": "2026-11-20", "period_text": "2026-11-20", "kind": "observed",
    "subject": "钢铁", "metric": "今年涨跌幅", "measure_type": "relative_change",
    "comparison_kind": "yoy", "comparison_basis_text": None, "value": "-27.87", "raw_value_text": "-27.87", "unit": "%",
    "quote": "钢铁 | 今年涨跌幅 | -27.87", "statement": "[2026-11-20] 钢铁 今年涨跌幅: -27.87 (%)",
    "review_status": "needs_code_repair", "diagnostics": ["comparison_frequency_not_explicit"],
    "evidence": {"source_kind": "visual_table_image", "bboxes": [[.05, .08, .93, .16]]},
}


class HistoricalTableContinuationTest(unittest.TestCase):
    def test_previous_header_dates_continued_rows(self):
        proof = decision(_ROW, *_grids())
        self.assertEqual(proof["fields"], dict(
            asof="2026-11-23", period_text="2026-11-23", comparison_kind="unknown", comparison_basis_text=None,
            statement="[2026-11-23] 钢铁 今年涨跌幅: -27.87 (%)",
        ))
        self.assertEqual([item["page_number"] for item in proof["evidence"]], [4, 5])
        self.assertEqual(proof["diagnostics"], _ROW["diagnostics"])

    def test_dates_do_not_rely_on_old_frequency_diagnostic_for_fresh_rows(self):
        row = {**_ROW, "metric": "周度涨跌幅", "comparison_kind": "wow", "value": "-0.2", "raw_value_text": "-0.2",
               "review_status": "ready_for_review", "diagnostics": [], "quote": "钢铁 | 周度涨跌幅 | -0.2",
               "statement": "[2026-11-20] 钢铁 周度涨跌幅: -0.2 (%)"}
        proof = decision(row, *_grids())
        self.assertEqual(proof["fields"]["asof"], "2026-11-23")
        self.assertNotIn("comparison_kind", proof["fields"])
        document = [SimpleNamespace(rotation=0)] * 5
        projected, receipt = project_pending_comparison(row, {5: {}}, {4, 5}, document, grid_cache={5: _grids()})
        self.assertEqual(projected["review_status"], "needs_code_repair")
        self.assertEqual(projected["diagnostics"], [PENDING_CONTINUATION_DIAGNOSTIC])
        self.assertEqual(receipt, proof)
        self.assertEqual(row["review_status"], "ready_for_review")
        self.assertIsNone(project_pending_comparison(row, {5: {}}, {5}, document, grid_cache={5: _grids()}))

    def test_geometry_caption_amount_and_statement_conflicts_reject(self):
        previous, current = _grids()
        self.assertIsNone(decision({**_ROW, "value": "-0.2"}, previous, current))
        self.assertIsNone(decision({**_ROW, "statement": "钢铁11月20日同比跌27.87%"}, previous, current))
        changed = deepcopy(current)
        changed[1][0][0]["text"] = "图表5：海外商品涨跌"
        self.assertIsNone(decision(_ROW, previous, changed))
        changed = deepcopy(current)
        changed[0][0][-1]["bbox"][0] += .01
        self.assertIsNone(decision(_ROW, previous, changed))
        changed = deepcopy(current)
        changed[0][3][0]["text"] = "行业表头已更换"
        self.assertIsNone(decision(_ROW, previous, changed))
