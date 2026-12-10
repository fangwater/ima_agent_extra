"""Physical-market conclusions keep their printed owner, roles and price evidence."""

import unittest

import pymupdf
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

from . import native_physical_families_v3 as physical, view_projection_policy as policy
from .luna_digest_v2_reproject import build_pages_from_route, reproject_bundle_dir
from .luna_digest_v2_runner import run_document_v2
from .native_driver_coverage_review import ordinary_review_inputs
from .native_driver_projection import has_receipt
from .native_paragraph_owner_v3 import paragraph_owner
from .paths import ROOT, local_path, read_json, write_json
from .price_read_protection import price_evidence_hold

DIGEST = "27b4e2e01eaf8c8ac008a8d9316a0656debdb9b20ed065d8b63e4bb2d7e2c605"
ARCHIVE = ROOT / "data/digest_v2/luna-digest-v2.6-text-views-runner--rust_http-gpt-6-luna" / DIGEST


def reading(product, topic, summary, source):
    return physical._reading(
        {
            "target_product": product,
            "topic_slot": topic,
            "statement": summary,
            "assertion_role": "forecast_or_view",
        },
        source,
    )


class PhysicalFamilyTests(unittest.TestCase):
    def test_real_mixed_price_and_source_roles_stay_pending(self):
        rows = [
            (
                "碳酸锂",
                "inventory",
                "碳酸锂去库加快",
                "碳酸锂去库加快，碳酸锂领涨新能源金属，关注碳酸锂短多机会。",
            ),
            ("聚氯乙烯", "supply", "PVC供过于求格局延续", "当前PVC供过于求，但继续大幅向下空间可能有限。"),
            ("氧化铝", "inventory", "氧化铝累库延续", "氧化铝：累库延续，小规模减产下北方现货出现止跌迹象。"),
            ("PTA", "supply", "PTA供减需增，对价格有支撑", "供需层面，PTA供减需增，持续去库。"),
            (
                "不锈钢",
                "demand",
                "不锈钢消费增长",
                "部分市场参与者对需求回暖预期增强，预计终端开工率提升将带动不锈钢实际消费增长。",
            ),
            ("铜", "inventory", "铜库存预计增加", "铜精矿库存预计增加。"),
            ("原油", "inventory", "原油商业库存下降", "原油商业库存下降，汽油库存持续增加。"),
            ("白银", "demand", "白银需求增长", "全球政策刺激白银需求，供需缺口持续变。"),
        ]
        for product, topic, summary, text in rows:
            with self.subTest(text=text):
                self.assertIsNone(reading(product, topic, summary, text))

    def test_separate_claim_and_dependent_condition(self):
        self.assertTrue(
            physical.missing_physical_assertion(
                "甲醇开工率和内贸量偏高，内地及港口库存上升。", "甲醇内地开工率高位，内贸量充足。"
            )
        )
        self.assertIsNone(
            reading(
                "焦煤", "supply", "短期焦煤供应偏松", "需要关注供给侧的检查，若没有的话，则焦煤供应短期偏松。"
            )
        )
        self.assertIsNone(
            reading("多晶硅", "inventory", "多晶硅去库困难", "多晶硅供需差或重回累库预期，去库困难，驱动向下。")
        )

    def test_explicit_physical_outcome_and_competing_owner(self):
        text = "随着国内大豆到港量的增加，豆油供应逐渐转为宽松。"
        positive = reading("豆油", "supply", "大豆到港量增加，豆油供应逐渐宽松。", text)
        self.assertIsNotNone(positive)
        self.assertEqual(positive["outcome"], "豆油供应逐渐转为宽松")
        self.assertIsNone(reading("大豆", "supply", "大豆到港量增加", text))
        self.assertIsNone(
            reading("豆油", "supply", "豆油供应转向宽松", "随着国内大豆到港量的增加，供应逐渐转为宽松。")
        )
        self.assertEqual(physical._metric_sign("库存去化速度放缓。", "inventory"), "unknown")
        self.assertEqual(physical._metric_sign("库存下降，库存随后回升。", "inventory"), "unknown")

    def test_outlook_frame_and_local_qualifier(self):
        self.assertEqual(
            physical._printed_period(
                "短期看，受西南复产影响，9、10月份供需仍为紧平衡状态。", "短期", "balance"
            ),
            "短期",
        )
        self.assertIsNone(physical._printed_period("短期看，近期需求下滑，长期需求将回升。", "短期", "demand"))
        self.assertEqual(
            physical._printed_period("8月下旬随着学校开学，鸡蛋消费或逐步增加。", "8 月下旬", "demand"),
            "8月下旬",
        )
        self.assertEqual(physical._printed_conviction("工业硅供应或将下降。", "supply"), "hedged")
        self.assertEqual(physical._printed_conviction("玻璃库存大概率回落。", "inventory"), "moderate")
        self.assertEqual(physical._printed_conviction("玻璃库存不太可能回落。", "inventory"), "unknown")
        self.assertEqual(physical._printed_conviction("需求可能回暖，玻璃库存上升。", "inventory"), "unknown")

    def test_original_paragraph_subject_and_rival_product(self):
        sample = ARCHIVE.parent / "f98111d51f3e6936168c6a36d38c2c14316674d993cb265c63fa0ca31b4c5d0a"
        if not (sample / "bundle.json").exists():
            self.skipTest("Archived commodity review required")
        record = read_json(sample / "bundle.json")
        (row,) = (v for v in record["views"] if v["item_id"] == "v2-view-25-382f1aec1e257773")
        pages, _ = build_pages_from_route(read_json(sample / "route.json"))
        with pymupdf.open(local_path(record["pdf_path"])) as pdf:
            proof = paragraph_owner(row, pages[25], pdf[24], "纯碱")
            self.assertEqual(proof["scope"], "same_printed_paragraph_subject")
            self.assertTrue(proof["lines"][0]["text"].startswith("纯碱："))
            self.assertIsNone(paragraph_owner(row, pages[25], pdf[24], "玻璃"))

    @unittest.skipUnless((ARCHIVE / "bundle.json").exists(), "Archived apple report required")
    def test_fresh_job_pinned_checkpoint_and_review_original(self):
        record = read_json(ARCHIVE / "bundle.json")
        pages, _ = build_pages_from_route(read_json(ARCHIVE / "route.json"))
        response = read_json(ARCHIVE / "stages/text-views-chunk-0/receipt.json")["response"]
        prepared = {"sha256": DIGEST, "pdf_path": record["pdf_path"], "page_count": 1, "pages": [pages[1]]}
        with TemporaryDirectory(dir=ROOT / "tmp") as work:
            for fresh in (True, False):
                folder = Path(work) / ("fresh" if fresh else "pinned")
                version = policy.NATIVE_RELATIONS_VERSION if fresh else policy.NATIVE_COVERAGE_VERSION
                if not fresh:
                    marker = read_json(Path(work) / "fresh/view_repair_version.json")
                    write_json(folder / "view_repair_version.json", {**marker, policy.VERSION_KEY: version})
                result = run_document_v2(
                    record["pdf_path"],
                    folder,
                    prepared=prepared,
                    expected_sha256=DIGEST,
                    text_only=True,
                    views_only=True,
                    report_products=[],
                    run_review=False,
                    enable_recall_probe=False,
                    enable_view_patch=False,
                    transport=lambda *args, **kwargs: (deepcopy(response), {}),
                )
                (row,) = (v for v in result["views"] if v["item_id"] == "v2-view-1-ba9034028a6f803c")
                self.assertEqual(version, result[policy.VERSION_KEY])
                self.assertEqual(has_receipt(row), fresh)
                self.assertIn(row, reproject_bundle_dir(folder)["views"])
                if fresh:
                    self.assertEqual(row["review_status"], "review_required")
                    self.assertIsNone(row["price_direction"])
                    self.assertEqual(price_evidence_hold(row), "no_price_evidence")
                    sources, _, _ = ordinary_review_inputs([row], record["pdf_path"], DIGEST, folder)
                    self.assertEqual(sources[row["item_id"]]["decision"]["product_scope"]["product"], "苹果")
