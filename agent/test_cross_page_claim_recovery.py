from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import pymupdf

from .cross_page_claim_recovery import apply_review, review
from .luna_digest_v2_contract import project_page_extraction
from .paths import sha256
from .prepare import _bbox
from .test_luna_digest_v2_m13 import _fact


class CrossPageClaimRecoveryTests(unittest.TestCase):
    def source(self, texts):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name) / "source.pdf"
        pages = {}
        with pymupdf.open() as pdf:
            for number, text in enumerate(texts, 1):
                page = pdf.new_page(width=900)
                for line_number, line in enumerate(text.splitlines()):
                    page.insert_text((32, 48 + line_number * 38), line, fontname="china-s", fontsize=11)
                blocks = [
                    {"id": f"p{number}-b{i}", "text": block[4], "bbox": _bbox(block[:4], page)}
                    for i, block in enumerate(page.get_text("blocks"))
                ]
                pages[number] = {"page_number": number, "blocks": blocks, "ocr": {"lines": []}, "tables": []}
            pdf.save(path)
        return path, sha256(path), pages

    def item(self, raw, page, digest, *, reviewed=False):
        out, = project_page_extraction({"facts": [raw]}, page, digest)["facts"]
        out["pdf_sha256"] = digest
        if reviewed:
            self.assertEqual(out["diagnostics"], [])
            out["review_status"] = "code_validated"
        return out

    def test_duplicate_rebinds_the_named_market_and_preserves_id(self):
        path, digest, pages = self.source([
            "本周花生行情回顾。",
            "本周河南驻马店白沙价格环比上周上涨40元/吨左右，涨幅0.54%；\n"
            "河南皇路店白沙价格环比上周上涨40元/吨左右，涨幅0.54%。",
        ])
        raw = _fact(
            "涨幅0.54%", subject="河南皇路店白沙", metric="河南皇路店白沙价格涨幅",
            value="0.54", raw_value_text="0.54%", statement="河南皇路店白沙价格环比上周涨幅约0.54%。",
            comparison_kind="wow", comparison_basis_text="环比上周", period_text="本周",
        )
        wrong = self.item(raw, pages[1], digest)
        target = self.item(raw, pages[2], digest, reviewed=True)
        decision = review(wrong, "facts", pages, [target], path)
        self.assertEqual(decision["target_id"], target["item_id"])
        self.assertIn("河南皇路店白沙", decision["quote"])
        self.assertNotIn("河南驻马店白沙", decision["quote"])
        self.assertGreater(decision["native_bboxes"][0][1], 0.08)
        # Contradictory canonical review provenance never gets overwritten.
        untouched = apply_review(
            {"facts": [wrong, {**target, "review_status": "verified"}], "views": [], "exclusions": [], "audit": []},
            pages, digest, {}, path, admitted=True,
        )
        self.assertEqual(len(untouched["facts"]), 2)
        result = apply_review(
            {"facts": [wrong, target], "views": [], "exclusions": [], "audit": []},
            pages, digest, {}, path, admitted=True,
        )
        only, = result["facts"]
        self.assertEqual(only["item_id"], target["item_id"])
        self.assertEqual(only["quote"], decision["quote"])
        self.assertEqual(result["duplicates"][0]["canonical_item_id"], target["item_id"])

    def test_verbatim_repeat_with_shared_period_sample_can_link(self):
        sentence = "钢联173家规模养殖场样本数据，11月计划出栏量月环比增加0.8%。"
        path, digest, pages = self.source([sentence, "生猪周报正文。", sentence])
        raw = _fact(
            "11月计划出栏量月环比增加0.8%", subject="生猪", metric="11月计划出栏量变化",
            statement="11月计划出栏量月环比增加0.8%。", raw_value_text="0.8%", value="0.8",
            comparison_kind="mom", comparison_basis_text="月环比增加0.8%", period_text="11月",
            source_name="钢联173家规模养殖场样本", source_role="data_producer",
        )
        wrong = self.item(raw, pages[2], digest)
        target = self.item(raw, pages[3], digest, reviewed=True)
        self.assertEqual(review(wrong, "facts", pages, [target], path)["target_id"], target["item_id"])
        alternate = self.item({**raw, "period_text": "12月"}, pages[3], digest, reviewed=True)
        self.assertIsNone(review(wrong, "facts", pages, [alternate], path))

    def test_exact_unique_adjacent_duplicate_remains_owned_by_v2(self):
        sentence = "钢联173家规模养殖场样本数据，11月计划出栏量月环比增加0.8%。"
        path, digest, pages = self.source(["生猪周报正文。", sentence])
        raw = _fact(
            "11月计划出栏量月环比增加0.8%", subject="生猪", metric="11月计划出栏量变化",
            statement="11月计划出栏量月环比增加0.8%。", raw_value_text="0.8%", value="0.8",
            comparison_kind="mom", comparison_basis_text="月环比增加0.8%", period_text="11月",
            source_name="钢联173家规模养殖场样本", source_role="data_producer",
        )
        wrong = self.item(raw, pages[1], digest)
        target = self.item(raw, pages[2], digest, reviewed=True)
        self.assertIsNone(review(wrong, "facts", pages, [target], path))

    def test_relocation_inherits_unit_from_same_quoted_metric(self):
        path, digest, pages = self.source([
            "苹果持仓小幅回落。",
            "生猪1、现货价格9.70元/千克，下跌0.17。短期供应恢复增量。",
        ])
        raw = _fact(
            "下跌0.17", subject="生猪", metric="生猪现货价格变化", statement="生猪现货价格下跌0.17元/千克。",
            raw_value_text="0.17", value="-0.17", unit="元/千克", measure_type="absolute_change",
        )
        wrong = self.item(raw, pages[1], digest)
        result = apply_review(
            {"facts": [wrong], "views": [], "exclusions": [], "audit": []},
            pages, digest, {}, path, admitted=False,
        )
        accepted, = result["facts"]
        self.assertEqual(accepted["item_id"], wrong["item_id"])
        self.assertEqual(accepted["page_number"], 2)
        self.assertEqual(accepted["review_status"], "ready_for_review")
        self.assertIn("现货价格9.70元/千克", accepted["quote"])
        self.assertEqual(result["audit"][0]["outcome"], "repaired")

    def test_extra_occurrences_source_topic_dates_and_semantic_role_stay_pending(self):
        raw = _fact(
            "跌幅0.35%", subject="氧化铝", metric="氧化铝AO2701价格",
            statement="隔夜氧化铝AO2701跌幅0.35%。",
            raw_value_text="0.35%", value="-0.35", period_text="隔夜",
        )
        for other_pages in (
            ["隔夜氧化铝AO2701跌幅0.35%。", "隔夜氧化铝AO2701跌幅0.35%。"],
            ["隔夜铝合金AD2702跌幅0.35%。"],
            ["隔夜氧化铝AO2701原计划跌幅0.35%。"],
        ):
            with self.subTest(other_pages=other_pages):
                path, digest, pages = self.source(["昨天宏观数据波动。", *other_pages])
                wrong = self.item(raw, pages[1], digest)
                self.assertIsNone(review(wrong, "facts", pages, [], path))

        path, digest, pages = self.source(["昨天宏观数据波动。", "隔夜氧化铝AO2701跌幅0.35%。"])
        dated = self.item({**raw, "asof": "2026-12-08"}, pages[1], digest)
        self.assertIsNone(review(dated, "facts", pages, [], path))
        sourced = self.item({**raw, "source_name": "钢联", "source_role": "data_producer"}, pages[1], digest)
        self.assertIsNone(review(sourced, "facts", pages, [], path))

        expected = _fact(
            "预期172万人", kind="observed", subject="美国续请失业金人数", metric="美国续请失业金人数",
            statement="美国续请失业金人数为172万人。", raw_value_text="172", value="172",
            unit="万人", measure_type="level",
        )
        path, digest, pages = self.source(["市场数据。", "美国续请失业金人数173万人，预期172万人。"])
        wrong = self.item(expected, pages[1], digest)
        self.assertIsNone(review(wrong, "facts", pages, [], path))
