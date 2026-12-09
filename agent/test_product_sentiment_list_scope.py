from copy import deepcopy
import unittest

import pymupdf

from agent.cached_view_evidence import load_cached_view_pages
from agent.history_claim_projection import _archived_route
from agent.luna_digest_v2_router import bind_quote_to_page
from agent.paths import ROOT, local_path, read_json
from agent.price_read_protection import PRODUCT_CONFLICT, price_evidence_hold
from agent.product_sentiment_list_scope import PENDING_DIAGNOSTIC, correct, proof, review_source, surface
from agent.view_usage import product_scope


class ProductSentimentListScopeTests(unittest.TestCase):
    def sample(self, *, title="玻璃", quote="2.采购放缓", group="利空", alternate="2.库存下降",
               author=None, extra_line=None, statement=None, side="bearish"):
        with pymupdf.open() as doc:
            if author:
                cover = doc.new_page(width=960, height=540)
                cover.insert_text((56, 110), "研究机构投资咨询部 王明\n从业资格证号：F03105325\n投资咨询证：Z0021337",
                                  fontname="china-s", fontsize=16)
            body = doc.new_page(width=960, height=540)
            placements = [
                (110, title), (145, f"利多：1.产量下降\n{alternate}"),
                (225, f"{group}：1.供应增加\n{quote}"),
            ]
            if extra_line:
                placements.append((305, extra_line))
            for y, text in placements:
                body.insert_text((56, y), text, fontname="china-s", fontsize=16)
            number = body.number + 1
            blocks = [{"id": f"p{number}-b{i}", "text": b[4], "bbox": [
                round(b[0] / body.rect.width, 6), round(b[1] / body.rect.height, 6),
                round(b[2] / body.rect.width, 6), round(b[3] / body.rect.height, 6)]}
                for i, b in enumerate(body.get_text("blocks", sort=True)) if b[6] == 0]
            page = {"page_number": number, "blocks": blocks}
            row = {"page_number": number, "target_product": "玻璃", "quote": quote,
                   "statement": statement or "采购放缓，对玻璃形成利空影响。", "topic_slot": "demand",
                   "stance_type": "fundamental_driver", "attribution_kind": "author", "attribution_name": author,
                   "price_direction": None, "price_implication": side, "review_status": "needs_code_repair",
                   "diagnostics": [PRODUCT_CONFLICT], "evidence": bind_quote_to_page(quote, page)}
            archive = deepcopy(row)
            result = proof(row, page, body)
            self.assertEqual(archive, row)
            return result

    def test_generic_product_list_uses_printed_target_and_polarity(self):
        result = self.sample()
        self.assertEqual(result["source_product"]["text"], "玻璃")
        self.assertEqual(result["sentiment"], "利空")
        self.assertEqual(result["driver_words"], "采购放缓")
        self.assertFalse(result["admission"])

    def test_named_author_requires_cover_signature_and_adjacent_credentials(self):
        result = self.sample(author="王明")
        self.assertEqual(result["cover_attribution"]["printed_signature"]["text"], "研究机构投资咨询部王明")
        self.assertIsNone(self.sample(author="王亮"))

    def test_scope_correction_preserves_raw_claim_and_pending_price_hold(self):
        binding = self.sample()
        prior = {"diagnostics": [PRODUCT_CONFLICT], "review_status": "needs_code_repair",
                 "quote": "2.采购放缓", "target_product": "玻璃", "price_implication": "bearish",
                 "evidence": {"matched_text": "利空：1.供应增加\n2.采购放缓"}}
        queued = correct(prior, binding, queue_review=True)
        pending = correct(prior, binding)
        self.assertEqual(queued["review_status"], "ready_for_review")
        self.assertEqual(pending["review_status"], "review_required")
        self.assertEqual(review_source(queued)["sentiment"], "利空")
        self.assertEqual(pending["diagnostics"], [PENDING_DIAGNOSTIC])
        for key in ("quote", "target_product", "price_implication", "evidence"):
            self.assertEqual(pending[key], prior[key])
        for state in ("ready_for_review", "needs_revision", "rejected", "review_required", "code_validated"):
            self.assertEqual(price_evidence_hold({**queued, "review_status": state}),
                             "product_sentiment_review_pending")
        self.assertIsNone(price_evidence_hold({**queued, "review_status": "verified"}))
        other = correct({**prior, "diagnostics": [PRODUCT_CONFLICT, "other"]}, binding, queue_review=True)
        self.assertEqual(other["review_status"], "needs_code_repair")
        self.assertEqual(other["diagnostics"], ["other", PENDING_DIAGNOSTIC])
        self.assertEqual(price_evidence_hold({**other, "review_status": "verified"}),
                         "product_sentiment_review_pending")

    def test_other_product_another_group_duplicate_and_changed_direction_are_held(self):
        for args in (
            {"title": "纯碱"},
            {"alternate": "2.采购放缓"},
            {"extra_line": "纯碱：预计下跌"},
            {"side": "bullish"},
            {"group": "利多"},
            {"quote": "3.采购放缓"},
            {"quote": "2.若采购放缓"},
        ):
            with self.subTest(args=args):
                self.assertIsNone(self.sample(**args))

    def test_copper_materials_remain_context_and_do_not_become_a_copper_vote(self):
        example = {"review_status": "needs_code_repair", "topic_slot": "supply",
                   "stance_type": "fundamental_driver", "attribution_kind": "author",
                   "target_product": "铜", "diagnostics": [PRODUCT_CONFLICT],
                   "price_direction": None, "price_implication": "bearish"}
        for subject in ("铜矿", "铜精矿", "精铜", "锗", "伦铜", "美铜"):
            row = {**example, "subject": subject, "quote": f"{subject}供应增加。",
                   "statement": f"{subject}供应增加。",
                   "evidence": {"source_kind": "native_block", "matched_text": f"利空：1.{subject}供应增加。",
                                "bboxes": [[.1, .1, .3, .3]]}}
            self.assertTrue(product_scope(row)[1])
            self.assertFalse(surface(row))

    def test_real_archived_cross_product_driver_rebinds(self):
        artifact = ROOT / "data/agent_improvements/historical-product-sentiment-scope-audit-20261209/native-scope-census.json"
        if not artifact.is_file():
            self.skipTest("Original scope audit is unavailable")
        record = next(r for r in read_json(artifact)["results"] if r["outcome"] == "proved")
        source = local_path(record["bundle_path"])
        parent = read_json(source)
        rpath, _, _ = _archived_route(source, parent)
        number = record["page_number"]
        page = load_cached_view_pages(rpath, parent["pdf_sha256"], page_numbers={number})[number]
        row = next(v for v in parent["views"] if v["item_id"] == record["item_id"])
        with pymupdf.open(local_path(parent["pdf_path"])) as doc:
            result = proof(row, page, doc[number-1])
        self.assertEqual(result["sentiment"], "利空")
        self.assertEqual(result["source_product"]["text"], "焦煤")
        self.assertIn("钢材价格疲软", result["driver_words"])
