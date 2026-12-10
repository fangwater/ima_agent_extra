import unittest

from . import printed_yoy_movement_type as rule


class PrintedYoyMovementTypeTests(unittest.TestCase):
    def test_matching_indicator_is_selected_from_joint_monthly_release(self):
        row = {"metric": "同比涨幅", "subject": "PPI", "value": "5.7", "raw_value_text": "5.7%",
               "unit": "%", "period_text": "2026年10月"}
        quote = "2026年10月CPI同比上涨0.7%,PPI同比上涨5.7%"
        statement = "2026年10月PPI同比上涨5.7%"
        _, match = rule._tied_measure(row, quote, statement, "")
        self.assertEqual(match["series"], "PPI")
        for invalid in (quote.replace("PPI", "CPI"), quote.replace("上涨5.7%", "上升5.8%"),
                        quote.replace("同比上涨5.7%", "环比上涨5.7%"), "预计" + quote,
                        quote.replace("2026年10月", "2026年9月"), quote + "至6%"):
            with self.subTest(invalid=invalid):
                self.assertIsNone(rule._tied_measure(row, invalid, statement, ""))

    def test_printed_negative_direction_is_preserved(self):
        row = {"metric": "同比增速", "subject": "风力发电机组出口金额", "value": "-6.80",
               "raw_value_text": "6.80%", "unit": "%", "period_text": "10月"}
        sentence = "10月风力发电机组出口金额同比下降6.80%"
        self.assertIsNotNone(rule._tied_measure(row, sentence, sentence, ""))
        self.assertIsNone(rule._tied_measure({**row, "value": "6.80"}, sentence, sentence, ""))
