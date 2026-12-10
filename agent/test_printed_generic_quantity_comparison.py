import unittest

from . import printed_generic_quantity_comparison as rule


class PrintedGenericQuantityComparisonTests(unittest.TestCase):
    def test_printed_previous_period_remains_unspecified(self):
        row = {"subject": "全球铁矿石", "metric": "发运总量变化", "unit": "万吨", "value": "-556.8",
               "raw_value_text": "556.8万吨", "period_text": "11月2日-11月8日"}
        intro = "2.11月2日-11月8日,全球铁矿石发运总量2991.2万吨,"
        quote = "环比减少556.8万吨"
        statement = "全球铁矿石发运总量环比减少556.8万吨"
        self.assertEqual(rule._decide(row, quote, intro, statement)[2][0], quote)
        for altered in (intro.replace("发运总量", "到港总量"), intro.replace("全球", "中国"),
                        intro.replace("11月8日", "11月7日"), "预计" + intro, "本周" + intro):
            with self.subTest(altered=altered):
                self.assertIsNone(rule._decide(row, quote, altered, statement))
        self.assertIsNone(rule._decide(row, "环比增加556.8万吨", intro, statement))
        self.assertIsNone(rule._decide(row, "较上周减少556.8万吨", intro, statement))

    def test_explicit_unchanged_amount_unit_and_scope(self):
        row = {"subject": "碳酸锂上游库存", "metric": "库存变化", "unit": "吨", "value": "1904",
               "raw_value_text": "1904吨", "period_text": "更新口径后"}
        intro = "更新口径后,碳酸锂上游库存34019吨,"
        quote = "环比+1904吨"
        statement = "碳酸锂上游库存环比增加1904吨"
        self.assertIsNotNone(rule._decide(row, quote, intro, statement))
        self.assertIsNone(rule._decide(row, quote, intro.replace("34019吨", "34019万吨"), statement))
