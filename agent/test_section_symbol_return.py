from unittest import TestCase
from .section_symbol_return import DIAGNOSTIC, printed_return


class SectionSymbolReturnTest(TestCase):
    def row(self, **fields):
        return {"kind":"observed", "review_status":"needs_code_repair", "measure_type":"rate_change",
                "diagnostics":[DIAGNOSTIC], "metric_category":"price","unit":"%","comparison_kind":"unknown",
                "evidence":{"source_kind":"native_block"},"subject":"集运指数（欧线）","metric":"集运欧线EC跌幅",
                "quote":"集运欧线：EC 下跌2.95%。", "raw_value_text":"2.95%", "value":"-2.95",
                "statement":"集运欧线EC下跌2.95%。", **fields}

    def test_symbol_and_product_name_must_match(self):
        row = self.row()
        heading = "【集运欧线】"
        quote = row["quote"]+"自12月开舱以来，马士基稳步上涨开舱。"
        change = printed_return(row,heading,quote)
        self.assertEqual((change["product"],change["exchange_symbol"]),("集运指数（欧线）","EC"))
        for edit in ({"value":"2.95"},{"period_text":"夜盘"},{"asof":"2026-12-08"},
                     {"canonical_product":"原油"},{"statement":"集运欧线EC下跌2.59%。"}):
            self.assertIsNone(printed_return({**row,**edit},heading,quote))
        self.assertIsNone(printed_return(row,"【原油】",quote))
        self.assertIsNone(printed_return(row,heading,quote.replace("EC","SC")))

    def test_spelled_out_owner_and_weekday_session(self):
        row = self.row(subject="对二甲苯",metric="PX主力合约夜盘跌幅",period_text="周五夜盘",
                       quote="周五夜盘主力合约跌2.54%。",value="-2.54",raw_value_text="2.54%",
                       statement="PX主力合约周五夜盘下跌2.54%。")
        opening = "对二甲苯："+row["quote"]
        self.assertEqual(printed_return(row,"【PX】",opening)["product"],"对二甲苯")
        self.assertIsNone(printed_return(row,"【PTA】",opening))
        self.assertIsNone(printed_return({**row,"canonical_product":"PTA"},"【PX】",opening))
        self.assertIsNone(printed_return(row,"【PX】",opening.replace("周五夜盘","夜盘")))
