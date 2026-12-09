import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import pymupdf

from .historical_single_option_contract import replay
from .history_claim_projection import _archived_route
from .luna_digest_v2_labels import enrich_view_labels, expand_compound_view_rows
from .luna_digest_v2_reproject import build_pages_from_route
from .paths import ROOT, local_path, read_json
from .printed_single_option_contract import contract_from_text, inspect, verify_review_source
from .single_option_order_review import ordinary_review_inputs, require_review_source
from .view_usage import usage_patch


class PrintedSingleOptionTests(unittest.TestCase):
    def test_retains_printed_delivery_and_rejects_incompatible_codes(self):
        option = contract_from_text("pk603-P-8200", "花生")
        self.assertEqual((option["delivery"], option["right"], option["strike_text"]), ("603", "P", "8200"))
        self.assertEqual(option["normalized_contract"], "PK603-P-8200")
        self.assertEqual(contract_from_text("AU2506P752", "黄金")["strike_text"], "752")
        for code, product in (
            ("PP2601P6", "聚丙烯"), ("P2605", "棕榈油"), ("RB2510-RB2601", "螺纹钢"),
            ("EG601-C-4250", "乙二醇"), ("V2513-P-5500", "聚氯乙烯"),
            ("EG2505-C-5000", "液化石油气"), ("PK603-P-000", "花生"),
        ):
            with self.subTest(code=code, product=product):
                self.assertIsNone(contract_from_text(code, product))

    def test_order_side_cannot_be_inferred_from_option_right_or_futures_language(self):
        fields = {"contract": "EG2505-C-5000", "target_product": "乙二醇", "stance_type": "trading_strategy"}
        for quote, expected in (
            ("卖出看跌期权EG2505-C-5000。", "order_role_or_side_not_explicit"),
            ("EG2505-C-5000。", "order_role_or_side_not_explicit"),
            ("价差组合：卖出EG2505-C-5000。", "multi_leg_or_futures_language"),
            ("卖出EG2505-C-5000、买入EG2505-P-4000。", "multiple_option_codes_in_quote"),
            ("卖出乙二醇期货EG2505；卖出EG2505-C-5000。", "multi_leg_or_futures_language"),
            ("买入EG2505-P-4000。", "quoted_code_differs_from_extracted_fields"),
            ("卖出EG2505-C-5000。", "requires_original_table_or_raster_proof"),
        ):
            with self.subTest(quote=quote):
                self.assertEqual(inspect({**fields, "quote": quote})[0], expected)

    def test_typed_derivative_side_stays_outside_both_pending_and_verified_futures_views(self):
        evidence = {"option_order": {"symbol": "V", "delivery": "2505", "right": "P",
                    "strike_text": "5500", "order_side": "buy"}}
        row = {
            "target_product": "聚氯乙烯", "stance_type": "trading_strategy", "topic_slot": "price",
            "quote": "买V2505-P-5500。", "statement": "买入聚氯乙烯看跌期权。",
            "strategy_action": "long", "derived_implication_v1": "bearish", "price_implication": "bearish",
            "attribution_kind": "author", "evidence": evidence, "usage_context_only": False,
        }
        for status in ("review_required", "verified", "code_validated"):
            with self.subTest(status=status):
                item = enrich_view_labels({**row, "review_status": status})
                self.assertEqual(item["price_evidence_status"], "single_option_order")
                self.assertEqual(item["effective_price_implication"], "unknown")
                self.assertIsNone(item["view_score"])
                self.assertFalse(item["is_actionable_signal"])
                self.assertEqual(expand_compound_view_rows(item), [])
                self.assertEqual(usage_patch({**row, "review_status": status}), ("聚氯乙烯", True, None, None))

    def test_actual_frozen_children_replay_and_keep_selected_source_pages(self):
        fixture = ROOT / "data/agent_improvements/historical-printed-single-option-contract-v1-20261209/manifest.json"
        if not fixture.is_file():
            self.skipTest("Local archived extraction is unavailable")
        manifest = read_json(fixture)
        proved = []
        for entry in manifest["runs"]:
            child = read_json(local_path(entry["bundle_path"]))
            self.assertEqual(replay(child), child)
            parent = read_json(local_path(child["revision_projection"]["parent_bundle"]))
            original = {row["item_id"]: row for row in parent["views"]}
            self.assertEqual(child["facts"], parent["facts"])
            for row in child["views"]:
                iid = row["item_id"]
                old = original[iid]
                if iid not in entry["item_ids"]:
                    self.assertEqual(row, old)
                    continue
                proved.append(iid)
                self.assertEqual(row["review_status"], "review_required")
                self.assertEqual(row["strategy_action"], "none")
                self.assertEqual((row["quote"], row["statement"]), (old["quote"], old["statement"]))
                order = row["evidence"]["option_order"]
                self.assertEqual(row["contract"], order["normalized_contract"])
                self.assertIn(order["order_side"], {"buy", "sell"})
                self.assertEqual({key: value for key, value in row["evidence"].items() if key != "option_order"}, old["evidence"])
        self.assertEqual(len(proved), 28)

    def test_independent_context_rejects_a_changed_order_side_or_cover(self):
        fixture = ROOT / "data/agent_improvements/historical-printed-single-option-contract-v2-20261209/manifest.json"
        if not fixture.is_file():
            self.skipTest("Local archived extraction is unavailable")
        entry = read_json(fixture)["runs"][0]
        child = read_json(local_path(entry["bundle_path"]))
        parent_path = local_path(child["revision_projection"]["parent_bundle"])
        _, route, _ = _archived_route(parent_path, read_json(parent_path))
        pages, _ = build_pages_from_route(route)
        row = next(row for row in child["views"] if row["item_id"] in entry["item_ids"])
        number = row["page_number"]
        pdf = local_path(child["pdf_path"])
        with TemporaryDirectory(dir=ROOT / "tmp") as directory:
            orders, contexts, _, blockers = ordinary_review_inputs([row], pages, pdf, entry["pdf_sha256"], Path(directory))
            self.assertFalse(blockers)
            self.assertEqual(require_review_source(row, contexts[number]), orders[row["item_id"]])
            with self.assertRaisesRegex(ValueError, "rendered page"):
                require_review_source(row, {**contexts[number], "image_sha256": "0" * 64})
        with pymupdf.open(local_path(child["pdf_path"])) as doc:
            physical = doc[number - 1]
            order = verify_review_source(row, pages[number], physical)
            self.assertEqual(order, row["evidence"]["option_order"])
            altered = {**row["evidence"], "option_order": {**order, "order_side": "contradiction"}}
            self.assertIsNone(verify_review_source({**row, "evidence": altered}, pages[number], physical))
            x0, y0, x1, y1 = row["evidence"]["bboxes"][0]
            area = pymupdf.Rect(x0 * physical.rect.width, y0 * physical.rect.height,
                                x1 * physical.rect.width, y1 * physical.rect.height)
            physical.draw_rect(area, fill=(1, 1, 1), color=None)
            self.assertIsNone(verify_review_source(row, pages[number], physical))
