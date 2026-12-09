import unittest
from copy import deepcopy

import pymupdf

from . import publisher_credit_risk as rule, publisher_credit_review as review
from .history_claim_projection import _archived_route
from .independent_review_v10 import _prompt
from .luna_digest_v2_reproject import build_pages_from_route
from .paths import ROOT, local_path, read_json


class FooterTests(unittest.TestCase):
    def test_explicit_credit_is_separate_from_single_person(self):
        def line(text, y):
            return {"text": text, "bbox": [0.1, y, 0.8, y + .01]}

        paper = [line(text, .70 + i * .025) for i, text in enumerate((
            "免责声明：", "示例期货有限公司是经中国证监会批准设立的期货经营机构。",
            "本报告分析及建议所依据的信息均来源于公开资料。",
            "本报告版权仅为本公司所有。如引用、刊发，需注明出处为示例期货，且不得修改。",
            "张明（F03111111,Z0011111），联系电话：010-12345678",
        ))]
        risk = [{"risk_line": line("【风险提示】需求不及预期。", .50)}]
        self.assertEqual(rule._footer(paper, "示例期货", risk)["signature_name"], "张明")
        for source in (paper[:3] + paper[4:], [line("研究员：李某", .12), *paper],
                       [line("示例期货预计价格上涨", .12), *paper], paper[:-1],
                       [*paper[:-1], line("联系人：" + paper[-1]["text"], .85)],
                       [*paper[:3], line(paper[3]["text"].replace("，需注明", "，无需注明"), .79), paper[4]]):
            self.assertIsNone(rule._footer(source, "示例期货", risk))
        self.assertIsNone(rule._footer(paper, "另一家期货", risk))


class OriginalReportTests(unittest.TestCase):
    def test_replay_uses_both_product_rows_and_the_printed_copyright_credit(self):
        path = ROOT / "data/agent_improvements/historical-repeated-product-risk-v1-20261209/manifest.json"
        if not path.is_file():
            self.skipTest("Historical report fixture unavailable")
        for entry in read_json(path)["runs"]:
            bp = local_path(entry["bundle_path"])
            bundle = read_json(bp)
            row = next(v for v in bundle["views"] if v["item_id"] in entry["item_ids"])
            if not rule.original_row(row):
                continue
            _, route, _ = _archived_route(bp, bundle)
            page = build_pages_from_route(route)[0][1]
            with pymupdf.open(local_path(bundle["pdf_path"])) as doc:
                pg = doc[0]
                proof = rule.prove(row, page, pg)
                if not proof:
                    continue
                current = rule.correct(row, proof)
                self.assertIsNone(current["attribution_name"])
                if not all(proof["visible_risk_lines"]):
                    self.assertEqual(current["review_status"], "needs_code_repair")
                    self.assertIn(rule.VISIBILITY_ISSUE, current["diagnostics"])
                    continue
                self.assertEqual(current["diagnostics"], [rule.PRODUCT_SENTIMENT_PENDING])
                self.assertEqual(current["evidence"], row["evidence"])
                self.assertEqual(current["review_status"], "review_required")
                self.assertEqual(review.verify_original(current, page, pg)["publisher_credit"], proof["publisher"])
                self.assertNotIn("section_byline_v1", proof)
                with self.assertRaises(ValueError):
                    review.require_render(current, {"page_number": 1, "text": row["quote"], "image_sha256": "x"})
                other = deepcopy(current)
                other["code_repairs"][-1]["source_proof"]["publisher"]["signature_codes"][0] = "F00000000"
                with self.assertRaises(ValueError):
                    review.verify_original(other, page, pg)
                return
        self.fail("No original report reproduced the publisher-credit correction")

    def test_mixed_review_retains_legacy_notes(self):
        from . import position_outlook_grid_review as position, repeated_product_risk_review as risk
        context = {"items": {"a": {position.SOURCE_KEY: {}}, "b": {risk.SOURCE_KEY: {"publisher_credit": {}}}}}
        self.assertEqual(_prompt(context, review.VERSION), review.NOTE + _prompt(context, position.VERSION))
        self.assertNotIn(review.NOTE, _prompt(context, risk.VERSION))
