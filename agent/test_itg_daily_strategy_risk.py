"""Regression against the 2025-08-05 original ITG strategy sheet."""

from copy import deepcopy
import unittest

from . import historical_itg_daily_strategy_risk as history
from . import itg_daily_strategy_risk as risk
from .history_claim_projection import _archived_route, build_pages_from_route
from .itg_daily_strategy_grid import open_page
from .paths import ROOT, read_json

import pymupdf

_PDF = "d66cc3cd6376711773d7fc945f48f519f1e50fc111237e046dd8e131d8fa2f59"
_PARENT = ROOT / "data/digest_v2/luna-digest-v2.6-text-views-runner--rust_http-gpt-6-luna" / _PDF / "bundle.json"
_RUN = "v2-42c9cadf59f98e603a4d2a929c074caf"


@unittest.skipUnless(_PARENT.is_file(), "Archived ITG real-source fixture absent")
class ITGStrategyRiskTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.parent = read_json(_PARENT)
        paths = sorted((ROOT / "artifacts" / _PDF / "parse").glob("*/prepared.json"))
        if len(paths) != 1:
            raise unittest.SkipTest("Unique archived prepared OCR fixture absent")
        cls.prepared_path = paths[0]
        frozen = read_json(paths[0])
        _, route, _ = _archived_route(_PARENT, cls.parent)
        page = build_pages_from_route(route)[0][1]
        with pymupdf.open(ROOT / cls.parent["pdf_path"]) as source:
            _, cls.layout = open_page(page, frozen["pages"][0], source[0],
                                      "2025-08-05", frozen["parse_config"]["dpi"])

    def test_ordinary_and_history_preserve_same_row(self):
        views = self.parent["views"]
        candidates = [row for row in views if risk.candidate(row)]
        ordinary = risk.reconcile(views, self.layout)
        changed = [row for row, original in zip(ordinary, views) if row != original]
        self.assertEqual({row["target_product"] for row in changed}, {"螺纹钢", "锰硅"})
        self.assertTrue(all(row["review_status"] == "review_required" for row in changed))
        self.assertTrue(all(row["price_direction"] == "unknown" for row in changed))
        for row in changed:
            proof = row["code_repairs"][-1]["source_proof"]
            self.assertEqual(proof["row"]["rating"]["text"], "震荡")
            self.assertEqual(row["evidence"]["block_ids"], [proof["row"]["logic"]["lines"][0]["ocr_id"]])
        child, rejected = history.project(_PARENT, _RUN, self.prepared_path, "2025-08-05",
                                          [row["item_id"] for row in candidates])
        self.assertEqual(child["views"], ordinary)
        self.assertEqual({row["target_product"] for row in candidates if row["item_id"] in rejected},
                         {"热轧卷板", "玻璃", "纯碱"})
        self.assertEqual(history.replay(child), child)
        self.assertEqual(child["usage"]["source_extraction_usage"], self.parent["usage"])
        self.assertEqual(child["facts"], self.parent["facts"])

    def test_modified_source_and_claim_fields_remain_pending(self):
        valid = next(row for row in self.parent["views"] if risk.candidate(row)
                     and row["target_product"] == "螺纹钢")
        for patch in (
            {"evidence": None},
            {"statement": "期市降温，资金行为可能带来较大下跌。"},
            {"strategy_action": "hold"},
            {"horizon_text": "短期"},
            {"condition_text": "如果持仓下降"},
        ):
            with self.subTest(patch=patch):
                self.assertIsNone(risk.prove({**valid, **patch}, self.layout))
        no_render = {**self.layout, "original_render": None}
        self.assertIsNone(risk.prove(valid, no_render))
        wrong_box = deepcopy(valid)
        wrong_box["evidence"]["bboxes"][0][0] += .001
        self.assertIsNone(risk.prove(wrong_box, self.layout))
        corrupted_quote = next(row for row in self.parent["views"] if "价格波动剧烈。货" in row["quote"])
        self.assertIsNone(risk.prove(corrupted_quote, self.layout))

    def test_opt_in_ordinary_view_route_keeps_previous_policy_frozen(self):
        from unittest.mock import patch

        from . import itg_daily_strategy_ordinary as ordinary, view_projection_policy as versions
        from .luna_digest_v2_contract import VIEW_GUARD_VERSION
        from .view_field_reconciliation import reconcile_initial_views

        _, old_route, _ = _archived_route(_PARENT, self.parent)
        pdf = ROOT / self.parent["pdf_path"]
        pages = build_pages_from_route(old_route)[0]
        prepared = read_json(self.prepared_path)
        # The test fixture is stored in an isolated worktree on the same NVMe.
        with patch("agent.scanned_basis_prepared.PHYSICAL_ROOT", ROOT):
            ref = ordinary.pin(prepared, self.prepared_path)
            self.assertIsNotNone(ref)
            route = {**old_route, ordinary.REFERENCE_KEY: ref}
            old = reconcile_initial_views(
                deepcopy(self.parent["views"]), pages, pdf, _PDF, [], VIEW_GUARD_VERSION,
                run_review=False, section_version=versions.OUTLOOK_LOGIC_VERSION, route=route,
            )
            new = reconcile_initial_views(
                deepcopy(self.parent["views"]), pages, pdf, _PDF, [], VIEW_GUARD_VERSION,
                run_review=False, section_version=versions.ITG_GRID_VERSION, route=route,
            )
        self.assertEqual(new, risk.reconcile(old, self.layout))
        self.assertEqual({row["target_product"] for row, previous in zip(new, old) if row != previous},
                         {"螺纹钢", "锰硅"})
        self.assertEqual(versions.VERSION, versions.OUTLOOK_LOGIC_VERSION)

    def test_literal_missing_quote_requires_unique_complete_product_cell(self):
        from .audit_itg_daily_strategy_missing_quotes import _first_literal, _unique_cell
        from .historical_quote_claim_identity import _stage_outputs
        from .luna_digest_v2_router import _page_ocr_lines

        frozen = read_json(self.prepared_path)["pages"][0]
        lines = _page_ocr_lines(frozen)
        row = next(row for row in self.parent["views"] if row["target_product"] == "白糖"
                   and row["diagnostics"] == ["quote_not_found_on_page"])
        self.assertIsNone(row["evidence"])
        status, source = _unique_cell(row, self.layout, lines)
        self.assertEqual(status, "exact_complete_prose_cell")
        self.assertEqual(source["target_product"], "白糖")
        route_path, _, _ = _archived_route(_PARENT, self.parent)
        first = _stage_outputs(route_path, _PDF, {row["item_id"]})[row["item_id"]]
        self.assertTrue(_first_literal(first, row, source["logic"]["lines"]))
        repeated = [*lines, source["logic"]["lines"][0]]
        self.assertEqual(_unique_cell(row, self.layout, repeated)[0],
                         "prose_anchor_repeats_in_archived_page")
        wrong_product = {**row, "target_product": "棉花"}
        self.assertEqual(_unique_cell(wrong_product, self.layout, lines)[0], "different_printed_product")
        shortened = {**row, "quote": row["quote"].replace("，关注5600-6000区间震荡。", "")}
        self.assertEqual(_unique_cell(shortened, self.layout, lines)[0], "no_literal_complete_prose_cell")
