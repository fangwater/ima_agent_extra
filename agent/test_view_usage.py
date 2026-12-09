"""Source scope, author wording, and contract-day membership regressions."""

import unittest
from agent.view_usage import explicit_wording, product_scope, usage_patch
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
    def test_short_ocr_material_needs_an_unambiguous_confident_metric(self):
        from agent.repair_copper_scope import ocr_component_metric_binding

        quote = "铜杆开工率季节性回落"
        box = [.3, .7, .8, .75]
        line = {"id": "p1-ocr191", "text": "需求端，" + quote + "，", "confidence": .999, "bbox": box}
        proof = {"source_kind": "ocr_line", "block_ids": [line["id"]], "bboxes": [box],
                 "page_number": 1, "matched_text": line["text"]}
        row = view("铜", quote, quote, evidence=proof, topic_slot="supply", usage_product=None, usage_context_only=False)
        page = {"page_number": 1, "ocr": {"lines": [line]}, "blocks": []}
        self.assertEqual(ocr_component_metric_binding(row, page)["block_ids"], [line["id"]])
        low = {**page, "ocr": {"lines": [{**line, "confidence": .65}]}}
        self.assertIsNone(ocr_component_metric_binding(row, low))
        self.assertIsNone(ocr_component_metric_binding({**row, "quote": "铜价也会回落"}, page))

    def test_original_native_material_requires_one_occurrence_and_exact_geometry(self):
        import pymupdf
        from agent.prepare import _bbox
        from agent.repair_copper_scope import original_component_binding

        text = "铜材产量下降"
        with pymupdf.open() as doc:
            page = doc.new_page()
            page.insert_text((35, 55), text, fontname="china-s")
            box = _bbox(page.get_text("blocks")[0][:4], page)
            proof = {"page_number": 1, "matched_text": text, "source_kind": "native_block",
                     "block_ids": ["p1-b0"], "bboxes": [box]}
            row = view("铜材", "铜材产量", text, evidence=proof, usage_product=None,
                       usage_context_only=False, pdf_path="fixture.pdf")
            self.assertEqual(original_component_binding(row, page)["bboxes"], [box])
            wrong = {**row, "evidence": {**proof, "bboxes": [[0, 0, 1, 1]]}}
            self.assertIsNone(original_component_binding(wrong, page))
            self.assertIsNone(original_component_binding({**row, "page_number": 2}, page))
            page.insert_text((35, 155), text, fontname="china-s")
            self.assertIsNone(original_component_binding(row, page))

    def test_one_fabricated_product_and_its_metric(self):
        quote = "再生铜杆受票据及合规原料约束，开工改善空间有限。"
        row = view("铜", "再生铜杆开工改善空间", quote, topic_slot="supply",
                   evidence={"page_number": 1, "matched_text": quote, "source_kind": "native_block",
                             "block_ids": ["p1-b18"], "bboxes": [[0.04, 0.38, 0.95, 0.40]]})
        self.assertEqual(usage_patch(row), ("再生铜杆", True, None, None))
        for text in ("再生铜杆开工不足支撑沪铜价格。", "铜板带与再生铜杆企业开工回落。",
                     "精铜杆与再生铜杆企业开工相反。"):
            other = dict(row, statement=text, quote=text, evidence={**row["evidence"], "matched_text": text})
            self.assertNotEqual(product_scope(other), ("再生铜杆", True))
        for extra in ({"evidence": {}}, {"evidence": {**row["evidence"], "page_number": 2}},
                      {"contract": "CU2601"}, {"strategy_action": "spread"}, {"subject": "开工情况"}):
            self.assertNotEqual(product_scope(dict(row, **extra)), ("再生铜杆", True))

    def test_stored_usage_controls_scores_and_membership(self):
        rows = [
            view("沪铜", "沪铜观点", "沪铜偏弱。", usage_product="铜管", usage_context_only=True),
            view("热卷", "热卷", "热卷偏强。", usage_product=None, usage_context_only=None),
            view("铜", "沪铜", "沪铜可能偏弱。", usage_product="铜", usage_context_only=False),
        ]
        for i, row in enumerate(rows):
            row.update(item_id=str(i), usage_strategy_action="hold", usage_conviction="strong")
        matrix = group_views_by_product_date(rows)
        self.assertEqual({(r["item_id"], r["resolved_product"], r["strategy_action"], r["conviction"])
                          for r in matrix["views"]}, {("1", "热轧卷板", "hold", "strong"), ("2", "铜", "hold", "strong")})

    def test_unique_short_named_component_metric_only_for_scope(self):
        from agent.repair_copper_scope import bind_component_quote
        from agent.cached_view_evidence import bind_unique_cached_view_quote

        text = "铜材产量同比下降。"
        b = {"id": "p1-b24", "text": text, "bbox": [.2, .2, .7, .3]}
        page = {"page_number": 1, "blocks": [b]}
        row = view("铜", "铜材产量", text, topic_slot="supply", usage_product=None, usage_context_only=None,
                   evidence={"source_kind": "native_block", "page_number": 1, "block_ids": [b["id"]],
                             "bboxes":[b["bbox"]], "matched_text": text})
        self.assertIsNone(bind_unique_cached_view_quote(text, page))
        self.assertEqual(bind_component_quote(row, page)["block_ids"], [b["id"]])
        duplicate = dict(b, id="p1-b25", bbox=[.2,.5,.7,.6])
        self.assertIsNone(bind_component_quote(row, dict(page, blocks=[b,duplicate])))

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
