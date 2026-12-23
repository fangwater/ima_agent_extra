import unittest

from . import printed_rebased_inventory_breakdown as rule


class PrintedRebasedInventoryBreakdownTests(unittest.TestCase):
    def test_exact_members_and_printed_total_reconcile(self):
        row = {"subject": "电芯厂及其他库存", "metric": "库存变化", "value": "-1103",
               "unit": "吨", "raw_value_text": "1103吨", "quote": "环比-1103吨",
               "statement": "电芯厂及其他库存环比减少1103吨。"}
        source = ("更新口径后,碳酸锂上游库存34019吨,环比+1904吨;正极厂库存37255吨,环比-2354吨;"
                  "贸易库存39410吨,环比-2540吨,电芯厂及其他库存19595吨,环比-1103吨;"
                  "总库存130279吨,环比-4093吨。")
        _, member, _ = rule._select(row, source)
        self.assertEqual(member["label"], row["subject"])
        for altered in (source.replace("130279", "1302790"), source.replace("-4093", "-4092"),
                        source.replace("贸易库存", "正极厂库存"), "预计" + source):
            with self.subTest(altered=altered):
                self.assertIsNone(rule._select(row, altered))
        self.assertIsNone(rule._select({**row, "subject": "正极厂库存"}, source))
