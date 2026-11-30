import unittest
from classify_reports import classify


class CommodityClassificationTests(unittest.TestCase):
    def report(self, title):
        return classify("20261110_测试期货_" + title + ".pdf")

    def test_personal_sample_is_dce(self):
        self.assertEqual(self.report("苯乙烯日度策略报告")["exchange_folder"], "03_大商所")

    def test_low_sulfur_does_not_also_match_shfe_fuel_oil(self):
        result = self.report("低硫燃料油日报")
        self.assertEqual(result["exchanges"], ["上海国际能源交易中心"])
        self.assertEqual(result["products"], ["低硫燃料油"])

    def test_polyester_bottle_and_staple_are_zhengzhou(self):
        self.assertEqual(self.report("瓶片短纤数据日报")["exchange_folder"], "04_郑商所")

    def test_cross_exchange_report(self):
        result = self.report("甲醇苯乙烯日报")
        self.assertEqual(set(result["exchanges"]), {"郑州商品交易所", "大连商品交易所"})
        self.assertEqual(result["exchange_folder"], "07_跨交易所及综合")

    def test_stock_index_and_treasury_reports_are_excluded(self):
        self.assertIsNone(self.report("股指期权数据日报"))
        self.assertIsNone(self.report("国债期货早报"))

    def test_broker_name_is_not_gold_or_silver(self):
        self.assertIsNone(classify("20261110_中金公司_银行行业周报.pdf"))

    def test_company_named_baiyin_is_not_silver_research(self):
        self.assertIsNone(classify("20261110_申万宏源_原料价差收窄，收购白银昌元.pdf"))

    def test_foreign_market_mention_keeps_domestic_industry_context(self):
        result = self.report("铜产业周报LME铜库存增加")
        self.assertIn("上海期货交易所", result["exchanges"])
        self.assertIn("境外_LME", result["exchanges"])

    def test_single_focal_product_with_sector_prefix(self):
        self.assertEqual(self.report("黑色建材（铁矿）数据报告")["exchange_folder"], "03_大商所")


if __name__ == "__main__":
    unittest.main()
