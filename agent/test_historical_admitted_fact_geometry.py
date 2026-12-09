import unittest

from agent.historical_admitted_fact_geometry import _parallel_month_level, audit, comparison_control


def _line(i, text, x0, y0, x1):
    return {"ocr_id": f"p1-ocr{i}", "text": text, "bbox": [x0, y0, x1, y0 + 0.012]}


def _steel(*, units=True, **override):
    texts = ["螺纹钢10合约", "3002", "3045", "-43", "128", ""]
    page = {
        "page_number": 1, "blocks": [],
        "tables": [{"id": "p1-ocr-table0", "rows": [[{"text": text} for text in texts]]}],
        "ocr": {"lines": [
            _line(1, "品种", 0.232, 0.191, 0.26),
            _line(2, "现值", 0.357, 0.191, 0.389),
            _line(3, "前值", 0.454, 0.191, 0.486),
            _line(4, "螺纹钢10合约", 0.205, 0.265, 0.288),
            _line(5, "3002", 0.356, 0.265, 0.388),
            _line(6, "3045", 0.453, 0.265, 0.486),
            _line(7, "成本和利润", 0.171, 0.381, 0.26),
        ]},
    }
    if units:
        page["ocr"]["lines"] += [_line(8, "单位", 0.767, 0.192, 0.798), _line(9, "元/吨", 0.764, 0.286, 0.8)]
    row = {
        "page_number": 1, "quote": "螺纹钢10合约 3002",
        "kind": "observed", "measure_type": "level", "comparison_kind": "unknown",
        "subject": "螺纹钢10合约", "metric": "期货价格", "metric_category": "price",
        "raw_value_text": "3002", "value": "3002", "unit": "元/吨", "source_role": "unknown",
        "statement": "螺纹钢10合约价格为3002元/吨。",
        "evidence": {"source_kind": "table_row", "block_ids": ["p1-ocr-table0"], "bboxes": [],
                     "matched_text": " | ".join(texts)},
        **override,
    }
    return row, page


class HistoricalAdmittedGeometryTest(unittest.TestCase):
    def test_actual_current_price_geometry_carries_label_value_column_and_unit(self):
        row, page = _steel()
        result = audit(row, page)
        self.assertEqual(result["outcome"], "geometry_reproducible")
        self.assertEqual(result["original_table_id"], "p1-ocr-table0")
        self.assertEqual(result["evidence"]["block_ids"], ["p1-ocr4", "p1-ocr5", "p1-ocr2", "p1-ocr8", "p1-ocr9"])

    def test_neighbor_unit_date_wrong_subject_and_statement_do_not_certify(self):
        for override in (
            {"unit": "美元/吨"}, {"asof": "2026-11-18"}, {"subject": "螺纹钢05合约"},
            {"value": "3045"}, {"statement": "螺纹钢10合约上涨至3002元/吨。"},
        ):
            row, page = _steel(**override)
            with self.subTest(override=override):
                self.assertNotEqual(audit(row, page)["outcome"], "geometry_reproducible")
        row, page = _steel(units=False)
        page["ocr"]["lines"] += [_line(8, "单位", 0.767, 0.512, 0.798), _line(9, "元/吨", 0.764, 0.54, 0.8)]
        self.assertEqual(audit(row, page)["outcome"], "geometry_only_pending_review")

    def test_another_table_or_duplicate_rows_cannot_prove_replacement(self):
        row, page = _steel()
        page["tables"][0]["rows"] *= 2
        self.assertEqual(audit(row, page)["outcome"], "unresolved")
        row, page = _steel()
        page["tables"][0]["id"] = "p1-ocr-table1"
        self.assertEqual(audit(row, page)["outcome"], "unresolved")

    def test_native_parallel_months_keep_each_individual_value_and_unit(self):
        row = {
            "quote": "海关数据显示，8月、9月未锻轧非合金锡进口分别约2747吨、3890吨",
            "period_text": "8月", "unit": "吨", "subject": "未锻轧非合金锡进口",
            "source_name": "海关", "source_role": "data_producer", "kind": "observed",
            "measure_type": "level", "comparison_kind": "unknown", "metric": "进口量", "metric_category": "supply",
            "value": "2747", "raw_value_text": "2747",
            "statement": "海关数据显示，8月未锻轧非合金锡进口约2747吨。",
        }
        self.assertTrue(_parallel_month_level(row))
        for override in ({"period_text": "9月"}, {"source_role": "report_publisher"}, {"unit": "万吨"}):
            with self.subTest(override=override):
                self.assertFalse(_parallel_month_level({**row, **override}))

    def test_comparison_control_preserves_printed_target_period_without_guessing_base(self):
        for quote, verdict in (
            ("三季度霍尔木兹外运910万桶/日环比+7%", "stored_monthly_frequency_unsupported"),
            ("11月下游排产预计环比变动不大", "monthly_forecast_scope_supported_prior_month_not_printed"),
        ):
            row = {"comparison_basis_text": "环比", "quote": quote}
            result = comparison_control(row, {"evidence": {"bboxes": [[0.1, 0.1, 0.2, 0.2]]}})
            self.assertEqual(result["assessment"], verdict)
            self.assertFalse(result["comparator_explicit"])
            self.assertIsNone(comparison_control(row, {}))


if __name__ == "__main__":
    unittest.main()
