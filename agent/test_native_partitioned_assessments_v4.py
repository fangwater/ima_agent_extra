from types import SimpleNamespace
import unittest
from unittest.mock import patch

from . import native_partitioned_assessments_v4 as rules
from .test_native_market_prose_v2 import _row


class NativePartitionedAssessmentsTest(unittest.TestCase):
    def test_real_paragraph_keeps_source_and_original_paraphrase(self):
        quote = ("预计随冶炼厂到货增加，国内社会库存呈现累库态势。"
                 "当前资金面影响逐渐消退，锌价或偏弱震荡运行。")
        statement = "冶炼厂到货增加预计带动国内累库；资金面影响消退，锌价或偏弱震荡。"
        row = _row(quote, target="锌", statement=statement)
        with patch.object(rules.relations, "_fresh_original", return_value=row["evidence"]):
            reason, proof = rules.analyze(row, {}, SimpleNamespace(get_text=lambda: quote))
        self.assertEqual(reason, "source_bound_candidate")
        self.assertEqual(proof["fields"]["quote"], quote)
        self.assertEqual(proof["fields"]["statement"], statement)
        self.assertEqual(proof["fields"]["price_direction"], "down")
        self.assertFalse(proof["admission"])

    def test_distinct_products_require_an_explicit_focal_market(self):
        quote = "铜库存仍低，预计铜价上涨；铝库存仍高，预计铝价下跌。"
        row = _row(quote, target="铜", statement="铜库存仍低，预计铜价上涨。")
        reading = rules.surface(row)[1]
        self.assertEqual(reading["focus"]["priced"], "铜价")
        self.assertEqual(reading["separate_assessments"][0]["target"], "铝")
        confused = "铜库存仍低，预计铜价上涨；铝库存仍低，预计铝价上涨。"
        generic = _row(confused, target="铜", statement="预计价格上涨。")
        self.assertIsNone(rules.surface(generic)[1])

    def test_quote_preserves_two_independently_timed_assessments(self):
        quote = "短期来看，供应偏紧，预计铜价上涨，但中期来看，供应转松，预计铜价下跌。"
        row = _row(quote, target="铜", statement="中期来看，供应转松，预计铜价下跌。")
        with patch.object(rules.relations, "_fresh_original", return_value=row["evidence"]):
            reason, proof = rules.analyze(row, {}, SimpleNamespace(get_text=lambda: quote))
        self.assertEqual(reason, "source_bound_candidate")
        self.assertEqual(proof["fields"]["quote"], quote)
        self.assertEqual(proof["fields"]["horizon_text"], "中期")
        self.assertEqual(proof["semantics"]["separate_assessments"][0]["scope"]["period"], "短期")
        self.assertIsNone(rules.surface({**row, "statement": "短期来看，供应转松，预计铜价下跌。" })[1])

    def test_multiple_or_unrepresented_summary_judgments_stay_pending(self):
        checks = (
            ("铜库存仍低，预计铜价上涨；铝库存仍高，预计铝价下跌。", "预计铜价上涨，但预计铝价下跌。"),
            ("铜库存仍低，预计铜价上涨；铝库存仍高，预计铝价下跌。", "预计铜价上涨，可逢低布局多单。"),
            ("预计铜价上涨；预计铜价上涨。", "预计铜价上涨。"),
            ("铝库存仍高，预计铝价下跌；铜库存仍低，预计铜价上涨。", "预计铜期价上涨。"),
            ("预计铜价上涨；其次若库存有变化，则预计铝价下跌。", "预计铜价上涨。"),
            ("预计铜价上涨；但也不能排除转跌。", "预计铜价上涨。"),
            ("预计铜价上涨；统计显示铜库存偏低。", "若供应下降，预计铜价上涨。"),
        )
        for quote, statement in checks:
            with self.subTest(quote=quote, statement=statement):
                self.assertIsNone(rules.surface(_row(quote, target="铜", statement=statement))[1])

    def test_real_compound_summary_with_support_and_range_stays_pending(self):
        quote = ("菜粕油厂开机处于低位，菜粕库存维持低位支撑盘面。"
                 "菜粕现货需求短期逐步回升，进口油菜籽到港量增多但油厂库存短期无压力，"
                 "盘面短期回归区间震荡。")
        statement = ("菜粕开机和库存处于低位，现货需求短期回升；尽管进口到港增加，"
                     "油厂库存暂时无压力，盘面短期回归区间震荡。")
        self.assertIsNone(rules.surface(_row(quote, target="菜粕", statement=statement))[1])

    def test_original_boundaries_can_reveal_an_unrepresented_assessment(self):
        quote = "铜库存偏低。预计铜价上涨"
        summary = "铜库存偏低，预计铜价上涨。"
        row = _row(quote, target="铜", statement=summary)
        full = quote + "，但铜价也可能下跌。"
        with patch.object(rules.relations, "_fresh_original", return_value=row["evidence"]):
            reason, proof = rules.analyze(row, {}, SimpleNamespace(get_text=lambda: full))
        self.assertEqual(reason, "physical_partition_changes_aligned_assessment")
        self.assertIsNone(proof)


if __name__ == "__main__":
    unittest.main()
