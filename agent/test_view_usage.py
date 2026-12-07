"""Source scope, author wording, and contract-day membership regressions."""

import unittest
from agent.view_usage import explicit_wording, product_scope
from agent.luna_digest_v2_web import group_views_by_product_date


def view(target, subject, text, **fields):
    return {
        "target_product": target,
        "subject": subject,
        "statement": text,
        "quote": text,
        "pdf_sha256": "a" * 64,
        "report_date": "2026-11-26",
        "products": ["铜"],
        "page_number": 1,
        "evidence": {"page_number": 1, "matched_text": text},
        "review_status": "code_validated",
        "attribution_kind": "author",
        "stance_type": "price_outlook",
        "topic_slot": "price",
        "price_implication": "bearish",
        "strategy_action": "none",
        "conviction": "moderate",
        **fields,
    }


class ViewUsageTest(unittest.TestCase):
    def test_copper_day_uses_claim_subject(self):
        rows = [
            view("铜", "铜矿供应", "铜矿供应维持紧张。"),
            view("铜精矿", "铜精矿加工费", "加工费继续下行。"),
            view("精铜", "精铜供应", "精铜供应保持紧张。"),
            view("锗", "锗供应对价格的影响", "锗供应偏紧。"),
            view("其他", "需求", "需求偏弱。"),
            view("macro_or_sector", "宏观", "宏观风险偏好下降。"),
            view("铜", "伦铜", "伦铜下跌。"),
            view("沪铜", "沪铜走势", "沪铜短期承压。"),
            view(
                "铜",
                "铜矿供应",
                "铜矿供应紧张，对铜价形成支撑。",
                stance_type="fundamental_driver",
            ),
        ]
        for i, row in enumerate(rows):
            row["item_id"] = str(i)
        self.assertEqual(
            [product_scope(row)[0] for row in rows],
            [
                "铜矿",
                "铜精矿",
                "精铜",
                "锗",
                "其他",
                "macro_or_sector",
                "伦铜",
                "铜",
                "铜",
            ],
        )
        result = group_views_by_product_date(rows)
        self.assertEqual(
            [
                (b["product"], [v["item_id"] for v in b["items"]])
                for b in result["buckets"]
            ],
            [("铜", ["7", "8"])],
        )
        self.assertEqual(result["buckets"][0]["quant"]["n_reports_with_conclusion"], 1)
        self.assertTrue(
            product_scope(view("有色金属", "行业风险", "美国超预期加息风险。"))[1]
        )
        self.assertTrue(product_scope(view("", "行业风险", "美国超预期加息风险。"))[1])
        for name, subject, quote in [
            ("有色金属", "有色金属", "板块预计维持宽幅震荡。"),
            ("伦铜", "LME铜参考运行区间", "LME参考区间为12,100-12,600美元/吨"),
            ("伦铜", "伦铜2027年跌势目标位及沪铜比价参考", "海外投行将伦铜27年跌势目标位打开至1.1万美元位置"),
            ("铜现货", "铜现货升水变化", "随着进口货源到港，现货升水走低"),
            ("铜矿", "矿端增产缓慢及印尼矿区减产", "矿端增产缓慢，自由港印尼矿区减产事件"),
        ]:
            with self.subTest(subject=subject):
                self.assertEqual(product_scope(view("铜", subject, quote)), (name, True))
        self.assertEqual(product_scope(view("铜", "沪铜和LME铜", "沪铜和LME铜均承压。")), ("铜", False))
        self.assertNotEqual(product_scope(view("", "现货升水", "现货升水走低。", products=["锌"]))[0], "铜现货")
        # A price assertion enriched by the extractor alone cannot attach a mine to the contract.
        self.assertTrue(
            product_scope(
                view("铜", "铜矿供应", "原料紧张支撑铜价。", quote="铜矿供应紧张。")
            )[1]
        )

    def test_bound_wording_and_counterexamples(self):
        row = view(
            "鸡蛋", "期价", "交易策略：供需双弱，期现货价格预计震荡运行，建议观望。"
        )
        self.assertEqual(explicit_wording(row), (None, "wait_and_see"))
        price = view("铁矿石", "铁矿石盘面", "预计铁矿石盘面大概率延续低位震荡格局。")
        self.assertEqual(explicit_wording(price), ("strong", None))
        self.assertEqual(
            explicit_wording(view("铜", "铜价", "铜价可能回落。")), ("hedged", None)
        )
        self.assertEqual(
            explicit_wording(
                view("棉花", "国内棉价", "短期国内棉价或以区间震荡为主。")
            ),
            ("hedged", None),
        )
        self.assertEqual(
            explicit_wording(view("铜", "铜价", "我们认为铜价中期或震荡运行。")),
            ("hedged", None),
        )
        for text in [
            "若铜价下跌，建议做多。",
            "不建议做多。",
            "销售企业建议做空。",
            "此前建议观望。",
            "下游可能减产，预计铜价维持震荡。",
        ]:
            self.assertEqual(explicit_wording(view("铜", "铜价", text)), (None, None))
        for changes in [
            {"review_status": "needs_code_repair"},
            {"evidence": {"page_number": 2, "matched_text": row["quote"]}},
            {"quote": "鸡蛋期现货预计震荡。"},
            {"attribution_kind": "cited_source"},
        ]:
            self.assertEqual(explicit_wording(dict(row, **changes)), (None, None))
