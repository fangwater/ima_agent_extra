"""Read the four printed inventory endpoints and the held December-list controls."""

from collections import Counter
from copy import deepcopy
from decimal import Decimal
import unittest

import pymupdf

from . import inventory_endpoint_change as source
from .history_claim_projection import _archived_route, adapt_route
from .historical_continuous_issue import restore_continuous_issue
from .historical_same_issue_pages import restore_same_issue_pages
from .luna_digest_v2_reproject import build_pages_from_route
from .luna_digest_v2_router import bind_quote_to_page, normalize_binding_text
from .paths import ROOT, local_path, read_json, sha256

_ARCHIVE = ROOT / "data/agent_improvements/original-endpoint-change-census-20261209/screening.json"


@unittest.skipUnless(_ARCHIVE.is_file(), "requires the original December candidate archives")
class InventoryEndpointChangeTests(unittest.TestCase):
    def load(self, item):
        path = local_path(item["bundle_path"])
        parent = read_json(path)
        pdf = local_path(parent["pdf_path"])
        self.assertEqual(sha256(pdf), item["pdf_sha256"])
        _, route, _ = _archived_route(path, parent)
        effective, edition = adapt_route(route, pdf, parent)
        effective, edition = restore_continuous_issue(route, effective, edition, pdf, parent)
        effective, edition = restore_same_issue_pages(route, effective, edition, pdf, parent)
        pages, _ = build_pages_from_route(effective)
        number = item["page_number"]
        self.assertIn(number, edition["active_pages"])
        match, = (row for row in parent["facts"] if row["item_id"] == item["item_id"])
        document = pymupdf.open(pdf)
        self.addCleanup(document.close)
        return match, pages[number], document[number - 1]

    def inventory_example(self):
        item = next(item for item in read_json(_ARCHIVE)["candidates"] if item["subject"] == "佛山电解铝")
        return self.load(item)

    def test_archive_binds_all_four_cities_and_leaves_other_measures_held(self):
        results = Counter()
        for item in read_json(_ARCHIVE)["candidates"]:
            with self.subTest(item=item["item_id"]):
                row, page, physical = self.load(item)
                result = source.prove(row, page, physical)
                if item["unit"] != "万吨":
                    self.assertIsNone(result)
                    self.assertFalse(source.candidate(row))
                    results["other measure"] += 1
                    continue
                self.assertIsNotNone(result)
                self.assertEqual(normalize_binding_text(result["region"]["text"]), item["subject"].removesuffix("电解铝"))
                self.assertEqual([result["start"]["value"], result["end"]["value"]], [item["start"], item["end"]])
                self.assertEqual(result["start"]["date"], "2026-11-30")
                self.assertEqual(result["end"]["date"], "2026-12-03")
                self.assertEqual(result["dates"]["start"]["text"], "11 月30 日")
                self.assertFalse(result["dates"]["start_year_explicit"])
                self.assertEqual(result["source"]["text"], "Mysteel")
                self.assertEqual(result["calculation"], {"operation": "end_minus_start",
                                 "value": item["signed_change"], "unit": "万吨", "printed": False})
                self.assertFalse(result["admission"])
                for key in ("start", "end"):
                    self.assertTrue(result[key]["anchor"]["bboxes"])
                    self.assertEqual(normalize_binding_text(result[key]["anchor"]["text"]),
                                     result[key]["printed_amount"] + "万吨")
                self.assertEqual(result["archived_evidence"], row["evidence"])
                self.assertIn(normalize_binding_text(result["raw_endpoint_text"]), normalize_binding_text(row["quote"]))
                results["inventory"] += 1
        self.assertEqual(results, {"inventory": 4, "other measure": 3})

    def test_dates_amount_source_and_region_cannot_be_inherited_from_nearby_text(self):
        row, page, physical = self.inventory_example()
        for keys in (
            {"source_name": "Wind"},
            {"source_role": "publisher"},
            {"region": "巩义"},
            {"asof": "2026-11-30"},
            {"period_text": "2026年11月30日"},
            {"raw_value_text": "1.0"},
            {"value": "-1.0"},
            {"metric": "佛山铝棒库存变化", "subject": "佛山铝棒"},
            {"unit": "吨"},
            {"comparison_basis_text": "较11月30日的37.3万吨"},
            {"statement": "佛山电解铝库存由10.3万吨减至11.3万吨。"},
        ):
            with self.subTest(keys=keys):
                self.assertIsNone(source.prove({**row, **keys}, page, physical))

    def test_archive_box_must_cover_the_whole_city_span(self):
        row, page, physical = self.inventory_example()
        changed_page = deepcopy(page)
        evidence = row["evidence"]
        for block in changed_page["blocks"]:
            if block["id"] == evidence["block_ids"][-1]:
                x0, y0, x1, y1 = block["bbox"]
                block["bbox"] = [x0 + .4 * (x1 - x0), y0, x1, y1]
        changed_evidence = bind_quote_to_page(row["quote"], changed_page)
        self.assertIsNotNone(changed_evidence)
        self.assertNotEqual(changed_evidence, evidence)
        self.assertIsNone(source.prove({**row, "evidence": changed_evidence}, changed_page, physical))

    def test_an_extra_printed_copy_makes_the_city_statement_ambiguous(self):
        row, page, physical = self.inventory_example()
        physical.insert_text((150, 385), row["quote"], fontsize=9, fontname="china-s")
        self.assertEqual(normalize_binding_text(physical.get_text(sort=True)).count(normalize_binding_text(row["quote"])), 2)
        self.assertIsNone(source.prove(row, page, physical))


class InventoryEndpointLexicalTests(unittest.TestCase):
    def test_paired_levels_require_same_units_and_consistent_direction(self):
        self.assertIsNone(source._CITY.fullmatch("佛山由10.3吨增至11.3万吨"))
        self.assertFalse(source._agrees_with_direction(Decimal("1"), "降低"))
        self.assertFalse(source._agrees_with_direction(Decimal("0"), "增"))
        self.assertIsNone(source._date("12月31日"))
        self.assertIsNone(source._date("2026年2月30日"))
