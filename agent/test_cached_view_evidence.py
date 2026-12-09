import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from agent.cached_view_evidence import bind_unique_cached_view_quote, load_cached_view_pages
from agent.paths import PHYSICAL_ROOT


_SHA = "a" * 64
_QUOTE = "供给维持低位；库存6743.10万重箱、环比仅0.11%，去库明显放缓，同比仍高6.52%。成本全面高于现货、行业普遍亏损，向下空间有限"
# These two lines are the cached OCR units from page 1 of SHA 7d5e2f97… .
_LINES = [
    {"id": "p1-ocr9", "bbox": [0.12731482161145144, 0.0859375, 0.9409722140662583, 0.0921875],
     "text": "开工率65.77%、产量98.11万吨（同比-11.40%），供给维持低位；库存6743.10万重箱、环比仅"},
    {"id": "p1-ocr11", "bbox": [0.12615741080572573, 0.0934375, 0.9918981427108389, 0.099375],
     "text": "0.11%，去库明显放缓，同比仍高6.52%。成本全面高于现货、行业普遍亏损，向下空间有限，维持逢低"},
]


def _page(lines):
    return {"page_number": 1, "ocr": {"reading_order": "xy_cut", "lines": lines}}


class CachedViewEvidenceTest(unittest.TestCase):
    def test_split_ocr_baseline_preserves_the_aluminium_report_source_and_meaning(self):
        from agent.luna_digest_v2_contract import VIEW_GUARD_VERSION, project_page_extraction
        from agent.test_luna_digest_v2_m4 import view
        quote = "当前铝市的核心矛盾在于“低库存”与“弱现实”的博弈，基本面呈现多空交织的格局。"
        lines = [
            {"id": "p2-ocr229", "text": "当前铝市的核心矛盾在于", "bbox": [.1923,.4921,.4522,.5083]},
            {"id": "p2-ocr230", "text": "“低库存”与“弱现实”的博弈，基本", "bbox": [.4414,.4900,.8495,.5096]},
            {"id": "p2-ocr231", "text": "面呈现多空交织的格局。国内电解铝供应保持高位稳定。",
             "bbox": [.1524,.5216,.8482,.5378]},
        ]
        page = {**_page(lines), "blocks": [], "page_number": 2, "text": ""}
        raw = view(quote=quote, statement="铝市低库存与弱现实博弈，基本面多空交织。",
                   target_product="铝", topic_slot="other", stance_type="fundamental_driver",
                   assertion_role="risk_factor", price_implication="two_sided", price_direction=None, direction="unknown")
        def project(row, version):
            return project_page_extraction({"views": [row]}, page, _SHA, view_guard_version=version)["views"][0]
        self.assertIn("quote_not_found_on_page", project(raw, None)["diagnostics"])
        result = project(raw, VIEW_GUARD_VERSION)
        self.assertEqual(result["diagnostics"], [])
        self.assertEqual(result["evidence"]["bboxes"], [line["bbox"] for line in lines])
        self.assertEqual(result["evidence"]["block_ids"], [line["id"] for line in lines])
        self.assertEqual(result["price_implication"], "two_sided")
        self.assertIn("quote_not_found_on_page", project(dict(raw, statement="铝市库存下降，将大涨。"),
                                                         VIEW_GUARD_VERSION)["diagnostics"])
        for key, value in (("roi_id", "neighbour"), ("roi_kind", "chart_panel")):
            changed = [lines[0], {**lines[1], key: value}, lines[2]]
            self.assertIsNone(bind_unique_cached_view_quote(quote, {**page, "ocr": _page(changed)["ocr"]}))

    def test_real_wrapped_ocr_retains_source_units(self):
        evidence = bind_unique_cached_view_quote(_QUOTE, _page(_LINES))
        self.assertEqual(evidence["source_kind"], "ocr_column_lines")
        self.assertEqual(evidence["block_ids"], [line["id"] for line in _LINES])
        self.assertEqual(evidence["bboxes"], [line["bbox"] for line in _LINES])
        self.assertEqual(evidence["verbatim_quote"].replace("\n", ""), _QUOTE)
        self.assertEqual(evidence["matched_text"], "\n".join(line["text"] for line in _LINES))
        self.assertNotIn("cached_source", evidence)

    def test_requires_one_literal_geometric_source(self):
        first, second = _LINES
        for quote in (
            _QUOTE.replace("6743.10", "6743.11"),
            _QUOTE.replace("去库", "累库"),
            _QUOTE.replace("6743.10", "674310"),
            _QUOTE.replace("高6.52%", "高-6.52%"),
            _QUOTE.replace("6743.10", "6743. 10"),
        ):
            with self.subTest(quote=quote):
                self.assertIsNone(bind_unique_cached_view_quote(quote, _page(_LINES)))
        for invalid in (
            [first, {**second, "roi_id": "a-different-region"}],
            [first, {**second, "bbox": [.01, .093, .1, .1]}],
            [first, {**second, "is_axis_tick": True}],
            [first, {**second, "id": "p2-ocr11"}],
            [first, {**second, "id": ""}],
            [first, second, {"id": "p1-ocr12", "bbox": [.1, .5, .9, .55], "text": _QUOTE}],
            [first, {**second, "text": second["text"].replace("6.52%", "6. 52%")}],
        ):
            with self.subTest(lines=invalid):
                self.assertIsNone(bind_unique_cached_view_quote(_QUOTE, _page(invalid)))

    def test_routes_and_preparation_are_bound_to_same_pdf_page(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            route = root / "route.json"
            route.write_text(json.dumps({
                "pdf_sha256": _SHA, "page_count": 2, "page_tasks": [{
                    "page_number": 1, "ocr_lines": [{**_LINES[0], "ocr_id": _LINES[0]["id"]}],
                }],
            }))
            folder = root / _SHA / "parse" / "key"
            folder.mkdir(parents=True)
            prepared_path = folder / "prepared.json"
            prepared = {
                "sha256": _SHA, "page_count": 2, "schema_version": "1.0", "parse_key": "key",
                "status": "prepared", "pages": [_page(_LINES), {"page_number": 2}],
            }

            route_only = load_cached_view_pages(route, _SHA, artifacts_root=root)
            self.assertEqual(route_only[1]["cached_source"]["kind"], "route")
            self.assertIsNotNone(bind_unique_cached_view_quote("供给维持低位；库存6743.10万重箱", route_only[1]))
            self.assertIsNone(bind_unique_cached_view_quote(_QUOTE, route_only[1]))

            # Old routes omit the OCR engine confidence even for an otherwise
            # identical line. V8 may restore it only from a matching parse.
            exact = {**prepared, "pages": [_page([{**_LINES[0], "confidence": 0.99}]), {"page_number": 2}]}
            prepared_path.write_text(json.dumps(exact))
            current = load_cached_view_pages(route, _SHA, artifacts_root=root, include_ocr_confidence=True)
            self.assertEqual(current[1]["ocr"]["lines"][0]["confidence"], 0.99)
            self.assertEqual(current[1]["cached_source"]["kind"], "prepared")
            self.assertNotIn("confidence", load_cached_view_pages(route, _SHA, artifacts_root=root)[1]["ocr"]["lines"][0])

            prepared_path.write_text(json.dumps(prepared))
            pages = load_cached_view_pages(route, _SHA, artifacts_root=root)
            self.assertEqual(set(pages), {1})
            evidence = bind_unique_cached_view_quote(_QUOTE, pages[1])
            self.assertEqual(evidence["cached_source"]["kind"], "prepared")
            self.assertEqual(PHYSICAL_ROOT / evidence["cached_source"]["path"], prepared_path)

            for incompatible in (
                {**prepared, "sha256": "b" * 64},
                {**prepared, "pages": [_page([_LINES[0]]), {**_page(_LINES), "page_number": 2}]},
                {**prepared, "pages": [_page([{**_LINES[0], "bbox": [.1, .1, .9, .2]}, _LINES[1]]),
                                       {"page_number": 2}]},
            ):
                prepared_path.write_text(json.dumps(incompatible))
                pages = load_cached_view_pages(route, _SHA, artifacts_root=root)
                self.assertEqual(pages[1]["cached_source"]["kind"], "route")
                self.assertIsNone(bind_unique_cached_view_quote(_QUOTE, pages[1]))

            second_cache = folder.with_name("other-key")
            second_cache.mkdir()
            (second_cache / "prepared.json").write_text(json.dumps({
                **prepared, "parse_key": "other-key",
                "pages": [_page([_LINES[0], {**_LINES[1], "text": "实质不同的历史缓存行"}]), {"page_number": 2}],
            }))
            prepared_path.write_text(json.dumps(prepared))
            pages = load_cached_view_pages(route, _SHA, artifacts_root=root)
            self.assertEqual(pages[1]["cached_source"]["kind"], "route")
            self.assertIsNone(bind_unique_cached_view_quote(_QUOTE, pages[1]))
            self.assertEqual(load_cached_view_pages(route, _SHA, artifacts_root=root, include_ocr_confidence=True)
                             [1]["cached_source"]["kind"], "route")

            with self.assertRaisesRegex(ValueError, "source SHA-256"):
                load_cached_view_pages(route, "2" * 64, artifacts_root=root)


if __name__ == "__main__":
    unittest.main()
