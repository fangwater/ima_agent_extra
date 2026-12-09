import unittest

from .fresh_claim_evidence_v10 import reconcile_initial_table_fact, merge_fresh_view_copies
from .luna_digest_v2_router import bind_quote_to_page

_BOX = [.15,.2,.8,.3]
_FACT = {"item_id":"fact", "page_number":1, "review_status":"ready_for_review", "diagnostics":[],
         "quote":"环比回落0.43万吨", "statement":"日均铁水产量环比回落0.43万吨。",
         "raw_value_text":"0.43","value":"-0.43","unit":"万吨","comparison_kind":"wow",
         "comparison_basis_text":"环比","period_text":"本周"}


def _fact(text, box=_BOX, **fields):
    row = {**_FACT, **fields}
    cell = {"text":text,"bbox":box,"column":1}
    page = {"page_number":1,"blocks":[],"tables":[{"id":"table","rows":[[cell]]}]}
    row["evidence"] = bind_quote_to_page(row["quote"],page)
    return row, page


class FreshClaimEvidenceV10Test(unittest.TestCase):
    def test_week_observation_and_foreign_comparison_do_not_prove_benchmark(self):
        for text in (
            "据钢联数据，本周钢厂日均铁水产量231.87万吨，环比回落0.43万吨。",
            "钢厂日均铁水产量本周环比回落0.43万吨。",
            "焦炭库存周环比回落0.43万吨。日均铁水产量231.87万吨，环比回落0.43万吨。",
            "钢坯库存周环比回落0.53万吨，日均铁水产量环比回落0.43万吨。",
        ):
            row, page = _fact(text)
            found = reconcile_initial_table_fact(row, page, {1:page}, None, "sha", {})
            self.assertIn("comparison_frequency_not_explicit", found["diagnostics"])
            self.assertEqual(found["review_status"],"needs_code_repair")

    def test_attached_true_weekly_comparison_survives(self):
        for text, quote in (
            ("钢厂日均铁水产量周环比回落0.43万吨。","环比回落0.43万吨"),
            ("钢厂日均铁水产量较上周回落0.43万吨。","较上周回落0.43万吨"),
            ("钢厂日均铁水产量与上周相比，环比回落0.43万吨。","环比回落0.43万吨"),
        ):
            row, page = _fact(text, quote=quote)
            self.assertIs(reconcile_initial_table_fact(row,page,{1:page},None,"sha",{}), row)

    def test_missing_table_coordinates_block_first_projection(self):
        row, page = _fact("本周钢厂日均铁水产量环比回落0.43万吨。", None)
        result = reconcile_initial_table_fact(row,page,{1:page},None,"sha",{})
        self.assertIn("table_row_coordinates_unproven", result["diagnostics"])
        self.assertEqual(result["review_status"], "needs_code_repair")

    def test_only_paired_fresh_view_can_be_removed(self):
        page = {"page_number": 22, "blocks": [
            {"id":"lead","bbox":[.61,.72,.84,.73],"text":"反弹空锚向6–7 万）；黑色铁矿"},
            {"id":"common","bbox":[.61,.739,.87,.75],"text":"（80–100 美金关注下破）、纯碱（逢"},
        ]}
        row = {"item_id":"pending","page_number":22,"subject":"关注下破","target_product":"铁矿石",
               "statement":"铁矿关注下破。","quote":"铁矿（80–100 美金关注下破）",
               "review_status":"ready_for_review","diagnostics":[]}
        row["evidence"] = bind_quote_to_page(row["quote"],page)
        peer = {**row, "item_id":"fresh-peer","quote":page["blocks"][1]["text"]}
        peer["evidence"] = bind_quote_to_page(peer["quote"],page)
        self.assertEqual(merge_fresh_view_copies([row],{22:page}), ([row],[]))
        kept, removed = merge_fresh_view_copies([row,peer],{22:page})
        self.assertEqual(kept,[peer])
        self.assertEqual(removed[0]["canonical_item_id"],"fresh-peer")
        for different in (
            {**peer,"horizon_bucket":"long_term"}, {**peer,"page_number":21},
            {**peer,"evidence":{**peer["evidence"],"bboxes":[]}},
            {**peer,"review_status":"needs_revision"},
        ):
            self.assertEqual(merge_fresh_view_copies([row,different],{22:page}),([row,different],[]))
