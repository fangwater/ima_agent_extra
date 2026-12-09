import unittest

from .historical_exact_claim_duplicates import decision
from .luna_digest_v2_router import bind_quote_to_page


class HistoricalExactDuplicatesTest(unittest.TestCase):
    def setUp(self):
        quote = "截至11月13日螺纹钢库存为123万吨"
        self.page = {"page_number": 1, "blocks": [{"id": "b1", "bbox": [.1,.2,.8,.3], "text": quote + "。"}]}
        self.row = {"item_id": "pending", "page_number": 1, "quote": quote,
                    "statement": quote + "。", "subject": "螺纹钢", "metric": "库存", "kind": "observed",
                    "value": "123", "unit": "万吨", "period_text": "截至11月13日",
                    "review_status": "needs_code_repair", "diagnostics": ["quote_not_found_on_page"]}
        self.old = {**self.row, "item_id": "canonical", "review_status": "code_validated", "diagnostics": [],
                    "evidence": bind_quote_to_page(quote, self.page)}

    def test_accepts_unique_matching_fields_and_coordinates(self):
        result = decision(self.row, [self.old], "facts", {1:self.page})
        self.assertEqual(result["canonical_item_id"], "canonical")
        self.assertEqual(result["pending_evidence"]["bboxes"], self.old["evidence"]["bboxes"])

    def test_rejects_date_attribution_changed_coordinates_and_multiple_targets(self):
        for fields in ({"period_text": "截至11月14日"}, {"source_role": "report_publisher"},
                       {"page_number": 2}, {"evidence": {**self.old["evidence"], "bboxes": [[.1,.4,.8,.5]]}}):
            self.assertIsNone(decision(self.row, [{**self.old, **fields}], "facts", {1:self.page}))
        self.assertIsNone(decision(self.row, [self.old, {**self.old, "item_id": "second"}], "facts", {1:self.page}))
        self.assertIsNone(decision(self.row, [self.old], "facts", {}))

    def test_rejects_longer_quote_with_condition_in_same_source_block(self):
        quote = "若统计口径不变，" + self.row["quote"]
        page = {**self.page, "blocks": [{**self.page["blocks"][0], "text": quote + "。"}]}
        canonical = {**self.old, "quote": quote, "evidence": bind_quote_to_page(quote, page)}
        self.assertEqual(bind_quote_to_page(self.row["quote"], page), canonical["evidence"])
        self.assertIsNone(decision(self.row, [canonical], "facts", {1:page}))

    def test_same_focal_clause_across_two_bound_quotes(self):
        page = {"page_number": 22, "blocks": [
            {"id": "lead", "bbox": [.61,.72,.84,.73], "text": "反弹空锚向6–7 万）；黑色铁矿"},
            {"id": "common", "bbox": [.61,.739,.87,.75], "text": "（80–100 美金关注下破）、纯碱（逢"},
        ]}
        row = {"item_id": "pending2", "page_number": 22, "subject": "关注下破", "target_product": "铁矿石",
               "statement": "铁矿关注下破。", "quote": "铁矿（80–100 美金关注下破）",
               "review_status": "needs_code_repair", "diagnostics": ["quote_not_found_on_page"]}
        existing_quote = page["blocks"][1]["text"]
        canonical = {**row, "item_id": "canonical2", "review_status": "code_validated",
                     "diagnostics": [], "quote": existing_quote,
                     "evidence": bind_quote_to_page(existing_quote, page)}
        proof = decision(row, [canonical], "views", {22:page})
        self.assertEqual(proof["shared_source_span"], "（80-100美金关注下破）")
        self.assertEqual(proof["canonical_evidence"]["block_ids"], ["common"])
        for fields in ({"target_product":"纯碱"}, {"quote":"铁矿（80–101 美金关注下破）"},
                       {"statement":"铁矿可能下破。"}, {"subject":"关注上破"}):
            self.assertIsNone(decision({**row, **fields}, [{**canonical, **fields}], "views", {22:page}))
        duplicate = {"id": "repeat", "bbox": [.1,.3,.5,.33], "text": "（80–100美金关注下破）"}
        other_layout = {**page, "blocks": [*page["blocks"], duplicate]}
        self.assertIsNone(decision(row, [canonical], "views", {22:other_layout}))
