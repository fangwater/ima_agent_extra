"""M16 regressions (contract-v8): Hibor probe failures -> deterministic binding/field repairs.

Every positive case comes from a real probe/IMA failure shape (geometry and text preserved, report
ids never hardcoded); every fix carries adversarial counterexamples that must still be rejected.
"""
from __future__ import annotations

import unittest

from agent.luna_digest_v2_contract import VERSION, project_page_extraction
from agent.luna_digest_v2_router import bind_quote_to_page
from agent.test_luna_digest_v2_m4 import BOX, page, view
from agent.test_luna_digest_v2_m13 import _fact

SHA = "e" * 64

# 国贸期货 数据日报 image page: right-hand comment column (x≈0.59–0.96), 8 wrapped OCR lines.
RIGHT_COLUMN = [
    ("p1-ocr134", [0.596, 0.293, 0.960, 0.300], "炼厂检修继续限制PX"),
    ("p1-ocr135", [0.596, 0.301, 0.951, 0.309], "供应。盛虹以及华南区域PX的检修使得PTA生产"),
    ("p1-ocr136", [0.596, 0.310, 0.959, 0.317], "稳定性在减弱。但PX的浮动价差明显收缩，这主"),
    ("p1-ocr137", [0.594, 0.317, 0.959, 0.326], "要来自于汽油调油需求均显疲软。PX一体化利润"),
    ("p1-ocr138", [0.595, 0.326, 0.951, 0.334], "依然维持乐观，百宏250万吨，英力士110万吨，"),
    ("p1-ocr139", [0.594, 0.334, 0.959, 0.342], "逸盛大化375万吨装置陆续重启，PTA开工负荷上"),
    ("p1-ocr140", [0.595, 0.342, 0.952, 0.351], "调至75%。国内聚酯负荷稳步提升至79%，PTA的"),
    ("p1-ocr141", [0.595, 0.351, 0.959, 0.359], "需求增长，PTA保持高基差并且继续走强。"),
]
# Left-hand data table rows at the same heights (a different column).
LEFT_COLUMN = [
    ("p1-ocr60", [0.050, 0.293, 0.300, 0.300], "PTA现货价格4650"),
    ("p1-ocr61", [0.050, 0.310, 0.300, 0.317], "PX价格涨跌持平"),
    ("p1-ocr62", [0.050, 0.326, 0.300, 0.334], "聚酯开工率走弱"),
]
PTA_QUOTE = (
    "炼厂检修继续限制PX供应。盛虹以及华南区域PX的检修使得PTA生产稳定性在减弱。但PX的浮动价差明显收缩，"
    "这主要来自于汽油调油需求均显疲软。PX一体化利润依然维持乐观，百宏250万吨，英力士110万吨，"
    "逸盛大化375万吨装置陆续重启，PTA开工负荷上调至75%。国内聚酯负荷稳步提升至79%，PTA的需求增长，"
    "PTA保持高基差并且继续走强。"
)


def ocr_page(lines, *, blocks=None, pno=1):
    ocr = [{"ocr_id": i, "bbox": b, "text": t} for i, b, t in lines]
    return {
        "page_number": pno, "image_path": "p.png", "blocks": blocks or [], "tables": [],
        "ocr": {"lines": ocr, "reading_order": "xy_cut"},
        "text": "",
    }


def multi_block_page(texts, *, bboxes=None, pno=1):
    return {
        "page_number": pno, "image_path": "p.png", "tables": [], "ocr": {"lines": []},
        "blocks": [
            {"id": f"p{pno}-b{i}", "bbox": (bboxes[i] if bboxes else BOX), "text": t}
            for i, t in enumerate(texts)
        ],
        "text": "",
    }


def proj_view(row, p):
    return project_page_extraction({"facts": [], "views": [row]}, p, SHA)["views"][0]


def proj_fact(row, p):
    return project_page_extraction({"facts": [row], "views": []}, p, SHA)["facts"][0]


class M16BindingTests(unittest.TestCase):
    def test_contract_version_is_v8_or_newer(self):
        self.assertGreaterEqual(int(VERSION.rsplit("v", 1)[1]), 8)

    def test_quote_wrapping_eight_ocr_lines_and_deep_column_binds_with_span_geometry(self):
        p = ocr_page(LEFT_COLUMN[:1] + RIGHT_COLUMN[:2] + LEFT_COLUMN[1:2] + RIGHT_COLUMN[2:5]
                     + LEFT_COLUMN[2:] + RIGHT_COLUMN[5:])
        ev = bind_quote_to_page(PTA_QUOTE, p)
        self.assertIsNotNone(ev)
        self.assertEqual(ev["source_kind"], "ocr_column_lines")
        self.assertEqual(ev["block_ids"], [i for i, _, _ in RIGHT_COLUMN])
        self.assertEqual(ev["bbox_union"], [0.594, 0.293, 0.960, 0.359])
        ev_mid = bind_quote_to_page("PX一体化利润依然维持乐观，百宏250万吨", p)
        self.assertEqual(ev_mid["block_ids"], ["p1-ocr137", "p1-ocr138"])
        v = proj_view(view(target_product="PTA", quote=PTA_QUOTE, statement="PTA保持高基差并走强。"), p)
        self.assertNotIn("quote_not_found_on_page", v["diagnostics"])

        # Deep 55-line commentary column + NFKC fullwidth characters at lines 50..52.
        tall = [
            (f"p1-ocr{k}", [0.26, round(0.10 + k * 0.011, 4), 0.52, round(0.109 + k * 0.011, 4)], f"第{k}行常规背景描述文字填充")
            for k in range(50)
        ] + [
            ("p1-ocr50", [0.26, 0.650, 0.52, 0.659], "纯苯１２月部分炼厂存提负预期，供应存增加"),
            ("p1-ocr51", [0.18, 0.659, 0.23, 0.668], "纯苯观点"),
            ("p1-ocr52", [0.26, 0.660, 0.45, 0.669], "预期，驱动有所转弱。"),
        ]
        ev_tall = bind_quote_to_page("纯苯12月部分炼厂存提负预期，供应存增加预期，驱动有所转弱。", ocr_page(tall))
        self.assertIsNotNone(ev_tall)
        self.assertEqual(ev_tall["block_ids"], ["p1-ocr50", "p1-ocr52"])

    def test_column_flow_follows_geometry_when_ocr_list_order_is_swapped_and_skips_side_labels(self):
        lines = [
            ("p1-ocr78", [0.142, 0.518, 0.946, 0.528], "观点：当前甲醇市场地缘僵局与基本面博弈交织，做空性价比降低。宏观端美伊和谈焦灼，美"),
            ("p1-ocr79", [0.144, 0.532, 0.946, 0.542], "国封锁致伊朗原油及化工品出口受阻，虽战争溢价回落但地缘破局动机仍存。供需面11月伊朗"),
            ("p1-ocr80", [0.044, 0.544, 0.129, 0.568], "观点"),
            ("p1-ocr81", [0.142, 0.558, 0.945, 0.568], "复及近期单体补跌，山东装置复产动机增强：鲁西化工重启概率较大，12月需跟踪天津渤化与"),
            ("p1-ocr82", [0.144, 0.545, 0.946, 0.555], "仅发出4艘甲醇船（合计15万吨），进口缺失促使港口外采装置停车应对：随着前期MT0利润恢"),
            ("p1-ocr83", [0.044, 0.572, 0.129, 0.597], "评论"),
            ("p1-ocr84", [0.142, 0.572, 0.946, 0.582], "荣信动态，整体供需正从过剩向基本平衡过渡。盘面表现上，甲醇跌幅小于原油及芳烃系，港"),
        ]
        p = ocr_page(lines)
        q = ("仅发出4艘甲醇船（合计15万吨），进口缺失促使港口外采装置停车应对：随着前期MT0利润恢复及近期单体补跌，"
             "山东装置复产动机增强：鲁西化工重启概率较大，12月需跟踪天津渤化与荣信动态，整体供需正从过剩向基本平衡过渡。")
        ev = bind_quote_to_page(q, p)
        self.assertEqual(ev["block_ids"], ["p1-ocr82", "p1-ocr81", "p1-ocr84"])
        ev2 = bind_quote_to_page("11月伊朗仅发出4艘甲醇船", p)
        self.assertEqual(ev2["block_ids"], ["p1-ocr79", "p1-ocr82"])
        self.assertIsNone(bind_quote_to_page("供需面11月伊朗观点仅发出", p))

        # Indented first line wrapping into a shorter last line in the same column.
        indent_p = ocr_page([
            ("p3-ocr300", [0.678, 0.382, 0.840, 0.389], "山西焦"),
            ("p3-ocr301", [0.550, 0.385, 0.590, 0.393], "双焦"),
            ("p3-ocr302", [0.620, 0.389, 0.686, 0.395], "煤现货环比持平"),
        ])
        ev_ind = bind_quote_to_page("山西焦煤现货环比持平", indent_p)
        self.assertIsNotNone(ev_ind)
        self.assertEqual(ev_ind["block_ids"], ["p3-ocr300", "p3-ocr302"])

    def test_counterexamples_cross_column_splice_gap_jump_and_invented_text_still_rejected(self):
        p = ocr_page(LEFT_COLUMN + RIGHT_COLUMN)
        self.assertIsNone(bind_quote_to_page("PTA现货价格4650炼厂检修继续限制PX", p))
        self.assertIsNone(bind_quote_to_page("聚酯开工率走弱炼厂检修继续限制PX", p))
        self.assertIsNone(bind_quote_to_page("炼厂检修继续限制PXPTA现货价格4650", p))
        self.assertIsNone(bind_quote_to_page(PTA_QUOTE.replace("继续走强", "明显走弱"), p))
        # Same column x, separated by a chart-sized vertical gap: must be rejected by all passes.
        far = ocr_page([
            ("p1-ocr1", [0.10, 0.10, 0.50, 0.11], "供应端检修增多，开工率"),
            ("p1-ocr2", [0.10, 0.40, 0.50, 0.41], "明显回落至七成以下水平"),
        ])
        self.assertIsNone(bind_quote_to_page("开工率明显回落至七成以下", far))
        # Side-by-side native columns interleaved on the same horizontal band (even with narrow 0.04 gutter
        # and populated page["text"]): must not splice or fall back to page_text_match.
        two_col_nat = multi_block_page(
            ["左栏螺纹库存持续去化", "右栏铜价维持高位震荡"],
            bboxes=[[0.06, 0.30, 0.44, 0.34], [0.48, 0.30, 0.94, 0.34]],
        )
        two_col_nat["text"] = "左栏螺纹库存持续去化\n右栏铜价维持高位震荡"
        self.assertIsNone(bind_quote_to_page("库存持续去化右栏铜价维持", two_col_nat))
        # Standard 2-column OCR gutter (gap=0.06) and left-to-right margin label (gap=0.058): must not splice.
        two_col_ocr = ocr_page([
            ("p1-ocr10", [0.06, 0.300, 0.46, 0.312], "左栏螺纹钢现货小幅回暖"),
            ("p1-ocr11", [0.52, 0.300, 0.92, 0.312], "右栏纯碱库存继续累积"),
        ])
        self.assertIsNone(bind_quote_to_page("现货小幅回暖右栏纯碱库存", two_col_ocr))
        margin_label_ocr = ocr_page([
            ("p1-ocr233", [0.2219, 0.300, 0.2836, 0.312], "天胶观点"),
            ("p1-ocr234", [0.3416, 0.300, 0.6705, 0.312], "整体开工会低于往年同期水平"),
        ])
        self.assertIsNone(bind_quote_to_page("天胶观点整体开工会低于往年同期水平", margin_label_ocr))
        # Raster data row (CJK row label + numeric cell on same y-row) binds, whereas diagonal ASCII
        # watermark ('ITG' + '1840') on the same row is rejected.
        raster_kv = ocr_page([
            ("p1-ocr24", [0.1864, 0.1484, 0.2942, 0.1569], "SMM电池级碳酸锂"),
            ("p1-ocr25", [0.3723, 0.1491, 0.4111, 0.1569], "86100"),
            ("p1-ocr127", [0.2974, 0.4934, 0.3270, 0.5041], "ITG"),
            ("p1-ocr128", [0.3761, 0.4944, 0.4084, 0.5034], "1840"),
        ])
        self.assertIsNotNone(bind_quote_to_page("SMM电池级碳酸锂 86100", raster_kv))
        self.assertIsNone(bind_quote_to_page("ITG 1840", raster_kv))

    def test_trailing_sentence_mark_absent_from_source_binds_and_quote_is_normalized(self):
        p = multi_block_page(["钢材", "综合来看，预计后市钢价延续低位震荡", "关注下游需求变化"])
        v = proj_view(view(target_product="螺纹钢", quote="预计后市钢价延续低位震荡。"), p)
        self.assertEqual(v["diagnostics"], [])
        self.assertEqual(v["quote"], "预计后市钢价延续低位震荡")
        self.assertEqual(v["code_repairs"][0]["code"], "trailing_punctuation_dropped")
        self.assertEqual(v["evidence"]["code_repairs"][0]["from"], "预计后市钢价延续低位震荡。")
        v_bad = proj_view(view(target_product="螺纹钢", quote="预计后市钢价延续低位震荡偏弱。"), p)
        self.assertIn("quote_not_found_on_page", v_bad["diagnostics"])

    def test_elided_view_quote_binds_ordered_nearby_segments_only(self):
        texts = [
            "产业基本面，过剩格局未变，局部减产扰动",
            "尚不足以扭转全局宽松。供应端，国内运行产能维持高位，检修减量被复产与新投持续对冲；价格",
            "回到现金成本上方后，减产扩大节奏被打断。",
            "需求端，下游开工季节性回落，",
            "库存端，社会库存继续累积，",
            "高开工叠加高库存的宽松局面短期难出清。",
        ]
        p = multi_block_page(texts)
        q = ("产业基本面，过剩格局未变，局部减产扰动尚不足以扭转全局宽松。……"
             "高开工叠加高库存的宽松局面短期难出清。")
        v = proj_view(view(target_product="氧化铝", quote=q), p)
        self.assertEqual(v["diagnostics"], [])
        self.assertEqual(v["evidence"]["source_kind"], "elided_quote_segments")
        self.assertEqual(v["evidence"]["block_ids"], ["p1-b0", "p1-b1", "p1-b2", "p1-b3", "p1-b4", "p1-b5"])
        self.assertIn("库存端，社会库存继续累积", v["evidence"]["matched_text"])
        rev = "高开工叠加高库存的宽松局面短期难出清。……产业基本面，过剩格局未变"
        self.assertIn("quote_not_found_on_page", proj_view(view(target_product="氧化铝", quote=rev), p)["diagnostics"])
        # Intra-block reversed order must also be rejected (never duplicate single block).
        p_single = page(1, "从基本面看，虽然局部检修扰动，但不建议追多，短期反弹空间有限。")
        self.assertIsNone(bind_quote_to_page("短期反弹空间有限……虽然局部检修扰动", p_single, allow_elision=True))
        # Stripped negation/prohibition before a post-ellipsis segment must be rejected (1-block and 2-block).
        self.assertIsNone(bind_quote_to_page("虽然局部检修扰动……建议追多", p_single, allow_elision=True))
        p_neg2 = multi_block_page(["虽然库存持续去化，", "但盘面升水过高，不建议追涨做多。"])
        self.assertIsNone(bind_quote_to_page("虽然库存持续去化……建议追涨做多", p_neg2, allow_elision=True))
        self.assertIsNone(bind_quote_to_page("虽然库存持续去化……追涨做多", p_neg2, allow_elision=True))
        # Faithful retention of negation still binds cleanly.
        ev_faithful = bind_quote_to_page("虽然库存持续去化……不建议追涨做多", p_neg2, allow_elision=True)
        self.assertIsNotNone(ev_faithful)
        # Omitted middle clause carrying negated-up cue stays visible in matched_text and triggers contradiction.
        p_mid_neg = multi_block_page(["虽然库存持续去化，", "但盘面反弹动力不足，上行空间有限，", "后续关注去库节奏。"])
        v_mid = proj_view(view(target_product="螺纹钢", quote="虽然库存持续去化……后续关注去库节奏",
                               price_implication="bullish", price_direction="up", direction="up"), p_mid_neg)
        self.assertIn("negated_direction_contradicts_quote", v_mid["diagnostics"])
        # Cross-column 2-column OCR and 2-column native elisions must be rejected.
        p_2col_ocr = ocr_page([
            ("p1-ocr1", [0.06, 0.20, 0.45, 0.215], "螺纹钢供应端减产明显"),
            ("p1-ocr2", [0.06, 0.22, 0.45, 0.235], "社会库存延续去化趋势"),
            ("p1-ocr3", [0.55, 0.20, 0.94, 0.215], "纯碱高开工高库存压制"),
            ("p1-ocr4", [0.55, 0.22, 0.94, 0.235], "盘面价格大幅下跌破位"),
        ])
        self.assertIsNone(bind_quote_to_page("螺纹钢供应端减产明显……盘面价格大幅下跌破位", p_2col_ocr, allow_elision=True))
        p_2col_nat = multi_block_page(
            ["螺纹钢供应端减产明显", "盘面价格大幅下跌破位"],
            bboxes=[[0.06, 0.20, 0.45, 0.24], [0.55, 0.25, 0.94, 0.29]],
        )
        self.assertIsNone(bind_quote_to_page("螺纹钢供应端减产明显……盘面价格大幅下跌破位", p_2col_nat, allow_elision=True))
        short = "产业基本面，过剩格局未变……难出清"
        self.assertIn("quote_not_found_on_page", proj_view(view(target_product="氧化铝", quote=short), p)["diagnostics"])
        f = proj_fact(_fact("社会库存继续累积……高开工", measure_type="qualitative_state", raw_value_text=None,
                            value=None, unit=None), p)
        self.assertIn("quote_not_found_on_page", f["diagnostics"])
        far = multi_block_page(["市场情绪偏弱，资金观望"] + [f"无关段落{i}说明" for i in range(12)] + ["价格重心继续下移"])
        self.assertIn("quote_not_found_on_page", proj_view(
            view(target_product="螺纹钢", quote="市场情绪偏弱，资金观望……价格重心继续下移"), far)["diagnostics"])


class M16FieldRepairTests(unittest.TestCase):
    def test_view_contract_not_in_evidence_is_cleared_or_narrowed_to_bound_month(self):
        p = page(1, "在供需双弱的格局之下，短期BU 绝对价格预计维持偏弱震荡")
        v = proj_view(view(target_product="沥青", contract="BU2701",
                           quote="在供需双弱的格局之下，短期BU 绝对价格预计维持偏弱震荡",
                           statement="供需双弱格局下，短期沥青绝对价格预计偏弱震荡。"), p)
        self.assertEqual(v["diagnostics"], [])
        self.assertIsNone(v["contract"])
        self.assertEqual(v["code_repairs"], [{"field": "contract", "code": "contract_not_in_bound_evidence_cleared",
                                              "from": "BU2701"}])
        # Bound 合约01 narrows guessed year C2701 -> C01 with recorded repair.
        p2 = page(1, "目前主力合约01继续下跌空间恐有限，短期行情延续底部震荡格局。")
        v2 = proj_view(view(target_product="玉米", contract="C2701",
                            quote="目前主力合约01继续下跌空间恐有限，短期行情延续底部震荡格局。",
                            statement="主力01合约继续下跌空间恐有限，短期行情延续底部震荡格局。"), p2)
        self.assertEqual(v2["diagnostics"], [])
        self.assertEqual(v2["contract"], "C01")
        self.assertEqual(v2["code_repairs"][0]["code"], "contract_year_stripped_to_bound_month")

    def test_contract_counterexamples_statement_asserts_it_or_invalid_format(self):
        p = page(1, "驱动偏强但估值偏高情况下，以2800-3400宽幅震荡思路对待。")
        v = proj_view(view(target_product="集运指数（欧线）", contract="EC2701",
                           quote="驱动偏强但估值偏高情况下，以2800-3400宽幅震荡思路对待。",
                           statement="01合约驱动偏强但估值偏高，预计宽幅震荡。"), p)
        self.assertIn("contract_not_in_bound_evidence", v["diagnostics"])
        self.assertEqual(v["contract"], "EC2701")
        p2 = page(1, "UR01合约择机试多。")
        v2 = proj_view(view(target_product="尿素", contract="UR09", quote="UR01合约择机试多。",
                            statement="UR09合约择机试多。"), p2)
        self.assertIn("contract_not_in_bound_evidence", v2["diagnostics"])
        v_fmt = proj_view(view(target_product="螺纹钢", contract="RB-2701-X", quote="螺纹钢偏强运行。"),
                          page(1, "螺纹钢偏强运行。"))
        self.assertIn("invalid_contract_format", v_fmt["diagnostics"])

    def test_unsupported_basis_downgrades_to_unknown_when_anchored(self):
        # Period-anchored relative_change (ACEA shape).
        q = "2026 年10 月欧盟乘用车市场销量增长2.6%"
        f = proj_fact(_fact(q, comparison_kind="yoy", comparison_basis_text="同比", raw_value_text="2.6%",
                            value="2.6", unit="%", period_text="2026年10月"), page(1, q))
        self.assertEqual(f["diagnostics"], [])
        self.assertEqual((f["comparison_kind"], f["comparison_basis_text"]), ("unknown", None))
        self.assertEqual([r["code"] for r in f["code_repairs"]],
                         ["unsupported_basis_cleared", "unsupported_comparison_downgraded"])
        self.assertEqual(f["evidence"]["code_repairs"][1]["from"], "yoy")
        # Level-endpoint-anchored relative_change (GPU shape).
        q_gpu = "RTX 4090-24G 由1.78 升至1.93 元/卡·时，上涨8.43%"
        f_gpu = proj_fact(_fact(q_gpu, subject="RTX 4090-24G", comparison_kind="dod",
                                comparison_basis_text="与11月25日相比", raw_value_text="8.43%",
                                value="8.43", unit="%"), page(1, q_gpu))
        self.assertEqual((f_gpu["diagnostics"], f_gpu["comparison_kind"]), ([], "unknown"))
        # Parenthetical delta on a concrete inventory level.
        q2 = "247 家钢厂库存573.06 万吨（+0.39）"
        f2 = proj_fact(_fact(q2, metric="库存变化", measure_type="absolute_change", comparison_kind="dod",
                             comparison_basis_text="日变化", raw_value_text="0.39", value="0.39", unit="万吨"),
                       page(1, q2))
        self.assertEqual((f2["diagnostics"], f2["comparison_kind"]), ([], "unknown"))

    def test_unsupported_basis_cleared_but_kind_kept_when_evidence_alone_proves_frequency(self):
        q = "中证500 指数收5863 点，跌27 点，跌幅-0.46%"
        f = proj_fact(_fact(q, subject="中证500指数", comparison_kind="dod", comparison_basis_text="周四",
                            raw_value_text="-0.46%", value="-0.46", unit="%"), page(1, q))
        self.assertEqual(f["diagnostics"], [])
        self.assertEqual((f["comparison_kind"], f["comparison_basis_text"]), ("dod", None))
        self.assertEqual([r["code"] for r in f["code_repairs"]], ["unsupported_basis_cleared"])

    def test_unsupported_basis_counterexamples_meaningless_or_contradictory_still_rejected(self):
        # 1) Bare table cell: "change" meaning came solely from invented basis.
        q = "秦皇岛5000\n905.0\n2.0"
        f = proj_fact(_fact(q, subject="秦皇岛5000", metric="价格变化", measure_type="absolute_change",
                            comparison_kind="dod", comparison_basis_text="日变化", raw_value_text="2.0",
                            value="2.0", unit="元/吨"), page(1, q))
        self.assertIn("comparison_basis_text_not_in_bound_evidence", f["diagnostics"])
        self.assertNotIn("code_repairs", f)
        # 2) Sign after another number in a flattened row is not an attached change cue.
        q2 = "豆粕2701\n3085\n3104\n-24 -0.77%"
        f2 = proj_fact(_fact(q2, subject="豆粕2701", metric="价格变化", measure_type="absolute_change",
                             comparison_kind="dod", comparison_basis_text="较前日", raw_value_text="-24",
                             value="-24", unit="元/吨"), page(1, q2))
        self.assertIn("comparison_basis_text_not_in_bound_evidence", f2["diagnostics"])
        # 3) Bare unanchored relative_change without period or level endpoints.
        for bare_q, basis in (("上涨3.40%", "昨日"), ("某商品价格上涨0.1%", "11月23日"), ("（-0.57%）", "环比")):
            with self.subTest(bare_q=bare_q):
                fb = proj_fact(_fact(bare_q, comparison_kind="dod", comparison_basis_text=basis,
                                     raw_value_text=bare_q.strip("上涨（）"), value="3.40" if "3.40" in bare_q else ("0.1" if "0.1" in bare_q else "-0.57"),
                                     unit="%"), page(1, bare_q))
                self.assertIn("comparison_basis_text_not_in_bound_evidence", fb["diagnostics"])
        # 4) Direct comparison-word contradiction (同比 vs 环比 in quote).
        q_contra = "2026年10月国内炼厂库存环比下降1.5%"
        fc = proj_fact(_fact(q_contra, comparison_kind="yoy", comparison_basis_text="同比",
                             raw_value_text="1.5%", value="-1.5", unit="%"), page(1, q_contra))
        self.assertIn("comparison_basis_text_not_in_bound_evidence", fc["diagnostics"])
        # 5) Headless quote with comparison_kind="unknown" + unsupported basis (Hibor e3200917b14d shape),
        # even when a later commentary clause contains subject words and "11月".
        m_headless = "9.2%，外需走弱拖累库存去库节奏，市场普遍判断11月大概率成为年内累库高点，"
        f_hl = proj_fact(_fact("9.2%，外需走弱拖累库存去库节奏", subject="马来西亚棕榈油",
                               metric="11月1-25日出口变化", measure_type="relative_change",
                               comparison_kind="unknown", comparison_basis_text="环比",
                               raw_value_text="9.2%", value="-9.2", unit="%"), page(1, m_headless))
        self.assertIn("comparison_basis_text_not_in_bound_evidence", f_hl["diagnostics"])
        m_headless_verb = "下跌9.2%，外需走弱拖累库存去库节奏，市场普遍判断11月大概率成为年内累库高点，"
        f_hlv = proj_fact(_fact("下跌9.2%，外需走弱拖累库存去库节奏", subject="马来西亚棕榈油",
                                metric="出口变化", measure_type="relative_change",
                                comparison_kind="unknown", comparison_basis_text="环比",
                                raw_value_text="9.2%", value="-9.2", unit="%"), page(1, m_headless_verb))
        self.assertIn("comparison_basis_text_not_in_bound_evidence", f_hlv["diagnostics"])
        # 6) Negative value on unsigned/positive change verb when comparison_kind="unknown" + unsupported basis.
        for bad_sign_q in ("2026年10月欧盟销量变动9.2%", "2026年10月欧盟销量上涨9.2%"):
            with self.subTest(bad_sign_q=bad_sign_q):
                fbs = proj_fact(_fact(bad_sign_q, comparison_kind="unknown", comparison_basis_text="环比",
                                      raw_value_text="9.2%", value="-9.2", unit="%"), page(1, bad_sign_q))
                self.assertIn("comparison_basis_text_not_in_bound_evidence", fbs["diagnostics"])

    def test_calendar_date_value_becomes_qualitative_state_or_clean_rejection(self):
        q = "该优惠进口政策原定于 2026 年 12 月 31日到期"
        f = proj_fact(_fact(q, subject="优惠进口政策", metric="到期日", measure_type="level",
                            raw_value_text="2026 年 12 月 31日", value="2026-12-31", unit=None), page(1, q))
        self.assertEqual(f["diagnostics"], [])
        self.assertEqual((f["measure_type"], f["value"], f["raw_value_text"], f["asof"]),
                         ("qualitative_state", None, "2026 年 12 月 31日", None))
        self.assertEqual(f["code_repairs"][0]["from"], "2026-12-31")
        # Truncated trailing 日 in raw_value_text when matched_text has 2027年3月31日.
        q_trq = "该关税配额（TRQ）项下进口有效期延长至2027年3月31日。"
        f_trq = proj_fact(_fact(q_trq, subject="关税配额进口", metric="有效期", measure_type="level",
                                raw_value_text="2027年3月31", value="2027-03-31", unit=None), page(1, q_trq))
        self.assertEqual((f_trq["diagnostics"], f_trq["raw_value_text"], f_trq["value"]),
                         ([], "2027年3月31", None))
        # Counterexamples: dated change or mismatched date -> calendar_date_not_scalar_value.
        f2 = proj_fact(_fact(q, measure_type="relative_change", raw_value_text="2026 年 12 月 31日",
                             value="2026-12-31", unit="%"), page(1, q))
        self.assertIn("calendar_date_not_scalar_value", f2["diagnostics"])
        self.assertNotIn("invalid_decimal_value", f2["diagnostics"])
        f3 = proj_fact(_fact(q, measure_type="level", raw_value_text="2026 年 12 月 31日", value="2026-12-30",
                             unit=None), page(1, q))
        self.assertIn("calendar_date_not_scalar_value", f3["diagnostics"])


class M16FrequencyTests(unittest.TestCase):
    def _wow(self, q, raw, value, unit, mt="absolute_change", basis="上周", matched=None):
        return proj_fact(_fact(q, subject="波罗的海原油运价指数", metric="指数变化", measure_type=mt,
                               comparison_kind="wow", comparison_basis_text=basis, raw_value_text=raw,
                               value=value, unit=unit, period_text=basis), page(1, matched or q))

    def test_signed_weekly_change_weekly_huanbi_and_crop_year_yoy(self):
        sent = "根据最新的运价数据，上周波罗的海原油运价指数+640 点，涨幅14.32%。经历前期回落"
        self.assertEqual(self._wow("上周波罗的海原油运价指数+640 点", "640", "640", "点", matched=sent)["diagnostics"], [])
        self.assertEqual(self._wow("上周波罗的海原油运价指数+640 点，涨幅14.32%", "14.32%", "14.32", "%",
                                   mt="relative_change", matched=sent)["diagnostics"], [])
        self.assertEqual(self._wow("上周美国商业原油库存+110.9 万桶", "+110.9", "110.9", "万桶")["diagnostics"], [])
        self.assertEqual(self._wow("本周七地库存变化-0.42万吨", "-0.42", "-0.42", "万吨", basis="本周")["diagnostics"], [])
        self.assertEqual(self._wow("上周去库2657吨", "2657", "-2657", "吨")["diagnostics"], [])
        # Weekly 环比 with 周产量 / 最近一周.
        f_wk = proj_fact(_fact("热卷周产量环比减少0.65万吨", subject="热卷", metric="周产量变化",
                               measure_type="absolute_change", comparison_kind="wow", comparison_basis_text="环比",
                               raw_value_text="0.65", value="-0.65", unit="万吨"), page(1, "热卷周产量环比减少0.65万吨"))
        self.assertEqual(f_wk["diagnostics"], [])
        # Crop-year and consecutive-year YoY.
        f_cy = proj_fact(_fact("较2025/26 榨季的 2797.1万吨下降5.2%", subject="印度糖产量", metric="产量变化",
                               comparison_kind="yoy", comparison_basis_text="较2025/26 榨季",
                               raw_value_text="5.2%", value="-5.2", unit="%", period_text="2026/27榨季"),
                         page(1, "2026/27榨季产量较2025/26 榨季的 2797.1万吨下降5.2%"))
        self.assertEqual(f_cy["diagnostics"], [])
        f_yr = proj_fact(_fact("2026 年消费量有望较2025 年的109 万吨增长24%", subject="毛棕榈油", metric="消费量增速",
                               comparison_kind="yoy", comparison_basis_text="较2025年",
                               raw_value_text="24%", value="24", unit="%", period_text="2026年"),
                         page(1, "2026 年消费量有望较2025 年的109 万吨增长24%"))
        self.assertEqual(f_yr["diagnostics"], [])

    def test_week_and_year_counterexamples_still_rejected(self):
        negatives = [
            ("上周库存下降1.5%", "1.5%", "-1.5", "%", "relative_change", "上周"),  # unsigned general verb
            ("本周下跌1.5%", "1.5%", "-1.5", "%", "relative_change", "本周"),
            ("上周五原油+2%", "+2%", "2", "%", "relative_change", None),  # weekday, not week
            ("截至上周库存累计+50万吨", "+50", "50", "万吨", "absolute_change", None),
            ("上周库存为300万吨，今年以来累计+50万吨", "+50", "50", "万吨", "absolute_change", None),
            ("上周库存+5万吨，同比+10%", "+10%", "10", "%", "relative_change", None),
            ("上周库存为300万吨", "300", "300", "万吨", "absolute_change", None),
        ]
        for q, raw, value, unit, mt, basis in negatives:
            with self.subTest(q=q):
                res = self._wow(q, raw, value, unit, mt=mt, basis=basis)
                self.assertIn("comparison_frequency_not_explicit", res["diagnostics"])
        # Non-consecutive multi-year comparison must not pass as yoy.
        f_multi = proj_fact(_fact("2026年消费量较2020年增长24%", comparison_kind="yoy",
                                  comparison_basis_text="较2020年", raw_value_text="24%", value="24",
                                  period_text="2026年"), page(1, "2026年消费量较2020年增长24%"))
        self.assertIn("comparison_frequency_not_explicit", f_multi["diagnostics"])

    def test_report_level_daily_header_is_not_daily_evidence(self):
        p = multi_block_page([
            "国贸期货 碳酸锂数据日报 2026/11/27",
            "锂盐板块悲观情绪持续发酵，碳酸锂主连下跌3.16%，氢氧化锂期货上市",
        ])
        f = proj_fact(_fact("碳酸锂主连下跌3.16%", subject="碳酸锂主连", metric="涨跌幅", comparison_kind="dod",
                            raw_value_text="3.16%", value="-3.16", period_text="2026/11/27"), p)
        self.assertIn("comparison_frequency_not_explicit", f["diagnostics"])

    def test_dated_fx_move_is_daily_but_undated_is_not(self):
        sent = "11月 26日，受市场预期政府将出台新的公共支出控制措施影响，巴西雷亚尔继续走强，美元兑巴西雷亚尔下跌1.62%。"
        row = dict(subject="美元兑巴西雷亚尔", metric="汇率涨跌幅", comparison_kind="dod",
                   raw_value_text="1.62%", value="-1.62", period_text="11月26日")
        self.assertEqual(proj_fact(_fact("美元兑巴西雷亚尔下跌1.62%", **row), page(1, sent))["diagnostics"], [])
        undated = "巴西雷亚尔继续走强，美元兑巴西雷亚尔下跌1.62%。"
        self.assertIn("comparison_frequency_not_explicit",
                      proj_fact(_fact("美元兑巴西雷亚尔下跌1.62%", **{**row, "period_text": None}),
                                page(1, undated))["diagnostics"])


class M16ZeroCallReprojectTests(unittest.TestCase):
    def test_apply_reprojection_archives_v7_bundle_and_respects_sha_lock(self):
        import json
        import tempfile
        from pathlib import Path
        from agent.digest_sha_lock import try_sha_lock
        from agent.luna_digest_v2_reproject import apply_reprojection
        from agent.paths import ROOT

        sha = "f" * 64
        with tempfile.TemporaryDirectory(dir=ROOT / "tmp") as td:
            bdir = Path(td) / sha
            sdir = bdir / "stages" / "text-chunk-0"
            sdir.mkdir(parents=True)
            route = {
                "version": "luna-digest-v2-router-v6",
                "pdf_sha256": sha,
                "page_count": 1,
                "skipped_pages": [],
                "table_tasks": [],
                "page_tasks": [{
                    "task_id": "p1-text",
                    "page_number": 1,
                    "all_blocks": [],
                    "blocks": [],
                    "ocr_lines": [{"ocr_id": i, "bbox": b, "text": t} for i, b, t in RIGHT_COLUMN],
                    "inline_view_tables": [],
                }],
            }
            (bdir / "route.json").write_text(json.dumps(route, ensure_ascii=False))
            raw_v = view(target_product="PTA", contract="TA2701", quote=PTA_QUOTE, statement="PTA保持高基差并走强。")
            (sdir / "request.json").write_text(json.dumps({"prompt": '{"page_number":1}'}))
            (sdir / "receipt.json").write_text(json.dumps({
                "status": "returned",
                "response": {"pages": [{"page_number": 1, "page_role": "mixed", "facts": [], "views": [raw_v], "visual_gaps": []}]},
            }, ensure_ascii=False))
            v7_bundle = {
                "version": "luna-digest-v2.6-text-runner",
                "fact_contract_version": "luna-digest-v2-contract-v7",
                "pdf_path": "dummy.pdf",
                "pdf_sha256": sha,
                "page_count": 1,
                "skipped_pages": [],
                "views_prefiltered_pages": [],
                "view_patch_outcomes": [],
                "admission_mode": "partial_item_level_text_only_no_review",
                "counts": {"facts_total": 0, "facts_verified": 0, "facts_code_validated": 0,
                           "views_total": 1, "views_verified": 0, "views_code_validated": 0,
                           "repair_needed": 1, "visual_gaps": 0, "review_omissions": 0, "stage_failures": 0},
                "usage": {"calls": 1, "reused_stages": 0},
                "facts": [],
                "views": [{"item_id": "old", "diagnostics": ["quote_not_found_on_page"], "review_status": "needs_code_repair"}],
                "repair_needed": [],
                "visual_gaps": [],
                "review_omissions": [],
                "stage_failures": [],
            }
            (bdir / "bundle.json").write_text(json.dumps(v7_bundle, ensure_ascii=False))

            # Active per-SHA lock skips without writing.
            with try_sha_lock(sha):
                locked_res = apply_reprojection(bdir, write_bundle=True)
                self.assertEqual(locked_res["status"], "locked_elsewhere")
                self.assertFalse((bdir / "bundle.archive.luna-digest-v2-contract-v7.json").exists())

            res = apply_reprojection(bdir, write_bundle=True)
            self.assertEqual(res["status"], "reprojected")
            self.assertEqual(res["after_counts"]["views_code_validated"], 1)
            self.assertTrue((bdir / "bundle.archive.luna-digest-v2-contract-v7.json").exists())
            updated = json.loads((bdir / "bundle.json").read_text())
            self.assertEqual(updated["fact_contract_version"], VERSION)
            self.assertIsNone(updated["views"][0]["contract"])
            self.assertEqual(updated["reprojection_meta"]["previous_fact_contract_version"], "luna-digest-v2-contract-v7")


if __name__ == "__main__":
    unittest.main()
