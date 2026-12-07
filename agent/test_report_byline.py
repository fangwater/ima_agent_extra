import unittest

from agent.luna_digest_v2_labels import (
    _clean_person_name,
    _parse_author_from_text,
    preserve_unresolved_byline,
)
from agent.price_implication import derived_price_implication
from agent.report_byline import resolve_byline


class BylineTests(unittest.TestCase):
    def test_securities_cover_and_repeated_layout(self):
        cover = "团队成员\n分析师：\n王保庆(S0210522090001)"
        self.assertEqual(
            _parse_author_from_text(cover, "", [cover], ["铜"])[1:],
            ("王保庆", "S0210522090001"),
        )

    def test_contact_is_not_licensed_analyst(self):
        cover = "季先飞（首席分析师/联席行政负责人）\n投资咨询从业资格号：Z0012691\n王宗源（联系人）\n期货从业资格号：F03142619"
        self.assertEqual(
            _parse_author_from_text(cover, "", [])[1:], ("季先飞", "Z0012691")
        )

    def test_sections_headers_and_team_awards(self):
        for body in (
            "（分析师：程靖茹，交易咨询号：Z0024328；朱明，从业资格号：F03159993）\n国债",
            "姓名\n执业编号\n投资咨询号\n赵丹琪\nF3039881\nZ0014940",
            "晨会纪要\n交易咨询业务资格：证监许可[2012]112",
            "日报\n投资咨询业务资格：证监许可[2012]338",
            "获最佳金属产业期货研究团队奖。",
            "铅周报\n期货从业资格号：F03012345",
            "作者：张三、李四",
            "作者：张三；李四（投资咨询编号：Z0012345）",
        ):
            with self.subTest(body=body):
                self.assertEqual(
                    resolve_byline([body], [], _clean_person_name), (None, None, None)
                )
        self.assertEqual(
            resolve_byline(["研究中心能化团队"], [], _clean_person_name),
            (None, None, "研究中心能化团队"),
        )

    def test_keep_plausible_unconfirmed_old_record(self):
        old = {"analyst_name": "张三"}
        self.assertTrue(
            preserve_unresolved_byline(
                old, {"identity_version": "v", "byline_status": "unresolved"}
            )
        )
        self.assertFalse(
            preserve_unresolved_byline(
                old, {"identity_version": "v", "byline_status": "multiple"}
            )
        )
        self.assertFalse(
            preserve_unresolved_byline(
                {"analyst_name": "姓名"},
                {"identity_version": "v", "byline_status": "unresolved"},
            )
        )


class ImplicationTests(unittest.TestCase):
    def view(self, quote="高位震荡运行", **changes):
        return dict(
            {
                "quote": quote,
                "statement": quote,
                "evidence": {"matched_text": quote},
                "stance_type": "price_outlook",
                "topic_slot": "price",
                "target_product": "锡",
                "price_implication": "unknown",
                "price_direction": "range",
                "direction": "range",
                "review_status": "code_validated",
            },
            **changes,
        )

    def test_evidence_and_scope(self):
        self.assertEqual(derived_price_implication(self.view()), "range")
        self.assertEqual(
            derived_price_implication(
                self.view("多空分歧", price_direction=None, direction="unknown")
            ),
            "two_sided",
        )
        self.assertEqual(
            derived_price_implication(
                self.view(
                    "进口与去库并存，甲醇多空分歧明显。",
                    target_product="甲醇",
                    stance_type="fundamental_driver",
                    price_direction=None,
                    direction="unknown",
                )
            ),
            "two_sided",
        )
        for v in (
            self.view("白银跟随黄金，等待方向选择"),
            self.view("美豆震荡偏弱，国内豆粕跟随波动"),
            self.view("多空分歧，短期预计维持宽幅调整"),
            self.view(condition_text="若减产"),
            self.view(review_status="needs_revision"),
            self.view(evidence={}),
            self.view(topic_slot="inventory"),
            self.view("震荡偏强", price_direction="down"),
        ):
            self.assertIsNone(derived_price_implication(v))


class SignedSectionTests(unittest.TestCase):
    def test_section_binding_uses_product_quote_page_and_signature(self):
        from agent.section_bylines import bind_sections

        pages = [
            "股指\n【行情资讯】\n股指今日偏弱震荡\n（分析师：李四，交易咨询号：Z0123456；张三，从业资格号：F0123456）\n国债\n【行情资讯】",
            "【策略观点】\n预计短期国债期货维持偏强震荡\n（分析师：程靖茹，交易咨询号：Z0024328）\n铜\n【行情资讯】\n铜价预计短期维持偏强震荡",
        ]
        v = {
            "item_id": "v",
            "page_number": 2,
            "quote": "预计短期国债期货维持偏强震荡",
            "target_product": "国债期货",
            "review_status": "code_validated",
            "attribution_kind": "author",
            "evidence": {"matched_text": "预计短期国债期货维持偏强震荡"},
        }
        self.assertEqual(bind_sections(pages, [v])["v"]["cert"], "Z0024328")
        for change in (
            {"page_number": 1},
            {"target_product": "铜"},
            {"attribution_kind": "third_party"},
            {"evidence": {}},
        ):
            self.assertEqual(bind_sections(pages, [dict(v, **change)]), {})


class CachedOcrBylineTests(unittest.TestCase):
    def test_bound_signature_requires_matching_source_render_and_confident_local_text(
        self,
    ):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch

        from agent.ocr_byline import resolve_cached_ocr
        from agent.paths import ROOT
        from agent.prepare import PARSER_VERSION, _parse_key

        sha = "1" * 64
        config = {"parser_version": PARSER_VERSION, "ocr": "rapidocr_onnxruntime-1.4.4"}
        key = _parse_key(config)
        image_hash = "2" * 64
        author = {
            "text": "撰写人：孙昭君",
            "bbox": [0.1, 0.11, 0.22, 0.15],
            "id": "p1-ocr1",
            "confidence": 0.998,
        }
        cert = {
            "text": "执业资格号：F3047243",
            "bbox": [0.1, 0.16, 0.35, 0.20],
            "id": "p1-ocr2",
            "confidence": 0.998,
        }
        ocr = {
            "engine": config["ocr"],
            "lines": [author, cert],
            "render_sha256": image_hash,
        }
        page = {
            "page_number": 1,
            "ocr_status": "complete",
            "image_sha256": image_hash,
            "ocr": ocr,
        }
        doc = {
            "status": "prepared",
            "sha256": sha,
            "page_count": 1,
            "parser_version": PARSER_VERSION,
            "parse_config": config,
            "parse_key": key,
            "pages": [page],
        }
        with (
            TemporaryDirectory(dir=ROOT / "tmp") as tmp,
            patch("agent.ocr_byline.ROOT", Path(tmp)),
        ):
            path = Path(tmp) / "artifacts" / sha / "parse" / key / "prepared.json"
            path.parent.mkdir(parents=True)

            def check():
                path.write_text(json.dumps(doc))
                return resolve_cached_ocr(sha, 1, _clean_person_name)

            self.assertEqual(check()[:2], ("孙昭君", "F3047243"))
            for obj, k, bad in [
                (author, "confidence", 0.7),
                (cert, "bbox", [0.8, 0.6, 0.95, 0.8]),
                (doc, "sha256", "3" * 64),
                (ocr, "render_sha256", "4" * 64),
                (author, "text", "审核人：孙昭君"),
            ]:
                with self.subTest(field=k), patch.dict(obj, {k: bad}):
                    self.assertIsNone(check())
