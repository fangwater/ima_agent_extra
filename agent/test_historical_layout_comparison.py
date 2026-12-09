import unittest

from .historical_layout_comparison import VERSION, assess
from .test_luna_digest_v2_m13 import _fact


class HistoricalLayoutComparisonTests(unittest.TestCase):
    def setUp(self):
        self.quote = "环比回落0.43 万吨"
        self.owner_box = [0.06, 0.44, 0.17, 0.57]
        self.cell_box = [0.17, 0.44, 0.81, 0.57]
        self.comment = "铁矿石：昨日港口现货价格上涨。据我的钢铁数据，本周247 家钢厂日均铁水产量231.87 万吨，" + self.quote + "；钢厂盈利率环比持平。"
        self.row = _fact(
            self.quote, subject="铁矿石", metric="日均铁水产量环比变化", metric_category="production",
            statement="日均铁水产量环比回落0.43万吨。", raw_value_text="0.43", value="-0.43",
            unit="万吨", period_text="本周", measure_type="absolute_change", comparison_kind="wow",
            comparison_basis_text="环比", source_name="我的钢铁", source_role="data_producer",
            evidence={"source_kind": "table_row", "page_number": 1, "block_ids": ["p1-table0"],
                      "bboxes": [self.owner_box, self.cell_box]},
            diagnostics=["comparison_frequency_not_explicit"],
        )

    def layout_proof(self, owner="铁矿石", comment=None, source=None, **row_overrides):
        text = comment or self.comment
        table_text = text if source is None else source
        page = {
            "page_number": 1, "ocr": {}, "text": text,
            "blocks": [{"id": "p1-b1", "text": text, "bbox": self.cell_box}],
            "tables": [{"id": "p1-table0", "rows": [[{"col": 0, "text": owner}, {"col": 1, "text": table_text}]]}],
        }
        layout = {"text": owner + "\n" + text,
                  "clips": [{"bbox": self.owner_box, "text": owner}, {"bbox": self.cell_box, "text": text}]}
        return assess({**self.row, **row_overrides}, page, {1: page}, layout)

    def test_original_iron_output_cell_uses_printed_change_and_own_unit(self):
        status, proof = self.layout_proof()
        self.assertEqual(status, "proved")
        self.assertEqual(proof["rule_version"], VERSION)
        self.assertEqual(proof["source_cell"]["column"], 1)
        self.assertEqual(proof["source_cell"]["bbox"], self.cell_box)
        self.assertEqual(proof["owner_cell"]["bbox"], self.owner_box)
        self.assertEqual(proof["source_attribution"]["text"], "据我的钢铁数据")
        self.assertEqual(proof["fields"]["comparison_basis_text"], "环比")
        self.assertEqual(proof["fields"]["comparison_kind"], "explicit_reference")
        self.assertIn("231.87 万吨，环比回落0.43 万吨", proof["source_span"])

    def test_rejects_wrong_cell_owner_source_level_and_period(self):
        for overrides in (
            {"owner": "焦炭"},
            {"source": self.comment + "另外一列。"},
            {"source_name": "隆众资讯"},
            {"value": "231.87", "raw_value_text": "231.87"},
            {"unit": "吨"},
            {"asof": "2026-11-13"},
            {"period_text": "上周"},
        ):
            with self.subTest(overrides=overrides):
                self.assertIsNone(self.layout_proof(**overrides)[1])

    def test_unit_in_unrelated_section_cannot_validate_position_change(self):
        row = {
            **self.row, "metric": "持仓变动", "quote": "EC2701 | 持仓变动 | 1052", "unit": None,
            "evidence": {**self.row["evidence"], "source_kind": "visual_table_image"},
        }
        grid = [[{"text": item} for item in values] for values in (
            ("合约", "昨日持仓量", "持仓变动"),
            ("EC2701", "13300", "1052"),
            ("航线", "本期", "单位"),
            ("SCFI", "2253", "美元/TEU"),
        )]
        reason, proof = assess(row, {"page_number": 1}, {}, {"grids": [grid]})
        self.assertEqual(reason, "aligned_change_column_missing_printed_unit")
        self.assertIsNone(proof)
