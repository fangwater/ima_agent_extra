from types import SimpleNamespace
import unittest
from unittest.mock import patch

from . import native_claim_bylines as bylines


def _page(number, lines):
    return SimpleNamespace(number=number - 1, rotation=0, lines=lines, get_text=lambda: "\n".join(line["text"] for line in lines))


def _lines(*lines):
    return [{"text": text, "bbox": [.12, top, .7, top + .015]} for top, text in lines]


def _row(name, number=2, target="沥青"):
    return {"attribution_name": name, "attribution_kind": "author", "target_product": target,
            "page_number": number, "evidence": {"bboxes": [[.12, .30, .85, .35]]}}


class NativeClaimBylinesTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(patch.stopall)
        patch.object(bylines, "_paper_lines", side_effect=lambda page: page.lines).start()
        patch.object(bylines, "native_line_visibility", side_effect=lambda _, anchors: [True] * len(anchors)).start()

    def test_scoped_footer_picks_first_signer_after_quote(self):
        signature = "（童川投资咨询证号：Z0017010；以上观点仅供参考，不作为入市依据）"
        page = _page(2, _lines((.52, signature), (.54, "【银河期货】聚丙烯期货早报"), (.72, signature)))
        proof = bylines.prove(_row("童川"), page)
        self.assertEqual(proof["support_pages"], [2])
        self.assertEqual(proof["lines"][0]["bbox"][1], .52)
        self.assertIsNone(bylines._scoped_person(_row("其他人"), page, page.lines, "其他人"))

    def test_cover_uses_single_explicit_analyst_and_credential(self):
        cover = _page(1, _lines((.10, "鸡蛋期货周报"), (.74, "研究员：刘珂"), (.77, "投资咨询号：Z0016336")))
        page = _page(2, _lines((.30, "鸡蛋价格预计走弱。")))
        cover.parent = page.parent = [cover, page]
        self.assertIsNone(bylines.prove(_row("刘珂", target="鸡蛋"), page, active_pages={2}))
        proof = bylines.prove(_row("刘珂", target="鸡蛋"), page)
        self.assertEqual(proof["rule"], "single_product_cover_signature")
        self.assertEqual(proof["support_pages"], [1])

    def test_dated_report_and_adjacent_dual_credential_signature(self):
        cover = _page(1, _lines(
            (.08, "2025/3/21申万期货品种策略日报-"),
            (.12, "申银万国期货研究所李霁月（从业编号:F03119649；投资咨询号:Z0019570）"),
        ))
        page = _page(2, _lines((.30, "国内供应将得到改善的预期将压制豆粕价格。")))
        cover.parent = page.parent = [cover, page]
        proof = bylines.prove(_row("李霁月", target="豆粕"), page)
        self.assertEqual(proof["rule"], "unique_report_cover_author")
        self.assertEqual(proof["support_pages"], [1])

    def test_explicit_unique_author_remains_valid_on_claim_page(self):
        page = _page(2, _lines((.08, "作者：童川"), (.33, "沥青价格短期偏弱。")))
        proof = bylines.prove(_row("童川"), page)
        self.assertEqual(proof["rule"], "explicit_report_author_on_claim_page")

    def test_contact_and_competing_cover_signatures_are_withheld(self):
        cover = _page(1, _lines((.10, "沥青早评"), (.20, "联系人：童川"), (.22, "投资咨询号：Z0017010")))
        page = _page(2, _lines((.30, "沥青价格短期偏弱。")))
        cover.parent = page.parent = [cover, page]
        self.assertIsNone(bylines.prove(_row("童川"), page))
        cover.lines[:] = _lines((.10, "沥青早评"), (.20, "研究员：童川"), (.22, "投资咨询号：Z0017010"),
                                (.26, "研究员：张昕"), (.28, "投资咨询号：Z0018457"))
        self.assertIsNone(bylines.prove(_row("童川"), page))

    def test_institution_requires_explicit_credit_or_dated_masthead_and_matching_title(self):
        page = _page(1, _lines((.06, "商品研究|生猪策略周报"), (.08, "2025-05-19|新世纪期货")))
        row = _row("新世纪期货", number=1, target="生猪")
        proof = bylines.prove(row, page)
        self.assertEqual(proof["rule"], "dated_institutional_masthead_and_product_report")
        self.assertIsNone(bylines.prove({**row, "target_product": "鸡蛋"}, page))
        page.lines[:] = _lines((.06, "生猪策略周报"), (.08, "新世纪期货"), (.21, "数据来源：新世纪期货"))
        self.assertIsNone(bylines.prove(row, page))
        page.lines[:] = _lines((.06, "生猪策略周报"), (.08, "编制单位：南华期货"))
        proof = bylines.prove({**row, "attribution_name": "南华期货"}, page)
        self.assertEqual(proof["rule"], "explicit_institutional_author")


if __name__ == "__main__":
    unittest.main()
