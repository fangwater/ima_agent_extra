"""Regression tests for IMA/Hibor title classification alignment."""
import unittest

from classify_reports import classify


class TestClassifyAlignment(unittest.TestCase):
    def test_rescues_futures_comprehensive_briefs_and_sector_aliases(self) -> None:
        should_match = [
            ("20261112_国投期货_综合晨报.pdf", "07_跨交易所及综合"),
            ("20261106_国新国证期货_早报.pdf", "07_跨交易所及综合"),
            ("20261116_五矿期货_文字早评.pdf", "07_跨交易所及综合"),
            ("20261119_长江期货_交易指引.pdf", "07_跨交易所及综合"),
            ("20261111_长江期货_期市收评.pdf", "07_跨交易所及综合"),
            ("20261112_长城期货_主要品种点评.pdf", "07_跨交易所及综合"),
            ("20261116_五矿期货_油品期权策略日报.pdf", "07_跨交易所及综合"),
            ("20261118-五矿期货-金融期权早报.pdf", "07_跨交易所及综合"),
            ("20261124_中信期货_航运日报50周MSK开舱涨300达3600美元FEU，01合约增仓下行.pdf", "07_跨交易所及综合"),
            ("20261110_国投期货_软商品日报.pdf", "07_跨交易所及综合"),
            ("20261123_华宝期货_【华宝晨讯】成材低位反弹收涨淡季需求承压钢价震荡磨底.pdf", "01_上期所"),
            ("20261123_大越期货_天胶周报.pdf", "01_上期所"),
            ("20261123_华宝期货_钢铁产业链周报.pdf", "01_上期所"),
            ("20261109_恒力期货_【玻碱周报】玻碱-上行空间仍受压制.pdf", "07_跨交易所及综合"),
            ("20261104_国泰海通证券-基金增持国债期货多头，TL合约成为焦点-2026-11-04.pdf", "07_跨交易所及综合"),
        ]
        for title, expected_folder in should_match:
            res = classify(title)
            self.assertIsNotNone(res, f"Expected match for {title}")
            self.assertEqual(res["exchange_folder"], expected_folder, f"Wrong folder for {title}: {res}")

    def test_still_rejects_macro_fx_equity_and_fund_counterexamples(self) -> None:
        should_reject = [
            "20261114-华泰期货-宏观政策系列十一APEC深圳峰会的宏观视角.pdf",
            "20261108_中信期货_10月美国非农数据点评非农大超预期叠加失业率微降，加息预期升温.pdf",
            "20261125_中信期货_宏观策略专题报告AI投资不可持续了吗？资本开支前景的两种测算.pdf",
            "20261125_中信期货_固定收益（汇率）—四大央行货币政策和汇率市场年度展望加息进入深水区.pdf",
            "20261109-国贸期货-宏观专题报告CPI同比增速回落，PPI同比涨幅延续回升.pdf",
            "20261123-铜冠金源期货-宏观周报加息预期升温与避险情绪交织，全球风险资产延续调整.pdf",
            "20261109_东方证券_主动权益基金仓位跟踪周报.pdf",
            "20261125_ETF行业轮动配置周报(截至2026年11月20日).pdf",
        ]
        for title in should_reject:
            res = classify(title)
            self.assertIsNone(res, f"Expected rejection for {title}, got {res}")


if __name__ == "__main__":
    unittest.main()
