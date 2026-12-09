"""Position table rows and physical drivers in the regular page projection."""
from copy import deepcopy
import unittest

from agent.luna_digest_v2_contract import VIEW_GUARD_V1, VIEW_GUARD_V2, VIEW_GUARD_V3, VIEW_GUARD_V4, VIEW_GUARD_VERSION, project_page_extraction
from agent.luna_digest_v2_labels import compute_view_role
from agent.test_luna_digest_v2_m4 import page, view
from agent.view_driver_cells import bind_position_input_rows, driver_cell

BUY = "多头主力增仓，利多"
SELL = "多头主力减仓，利空"
COVER = "空头主力减仓，利多"

# Cached OCR geometry from the two columns of 金信期货 2025-09-30, p.3.
ROWS = [
    (1, "黄金", [.12469, .25667, .165, .295]), (3, "白银", [.12688, .35444, .16406, .38889]),
    (16, BUY, [.29313, .27833, .45469, .30944]), (17, SELL, [.29344, .37444, .45563, .40611]),
    (19, COVER, [.29281, .56278, .45438, .59278]), (24, "豆粕", [.57531, .25778, .61375, .29333]),
    (43, COVER, [.73469, .27889, .89719, .30889]),
]


def table():
    return {"page_number": 3, "text": "主力动向", "blocks": [], "ocr": {"reading_order": "xy_cut",
            "lines": [{"id": f"p3-ocr{i}", "text": text, "bbox": box} for i, text, box in ROWS]}}


def position(product="豆粕", quote=COVER, **changes):
    return view(**{"subject": product, "target_product": product, "quote": quote, "statement": quote, **changes})


def project(raw, source, version=VIEW_GUARD_VERSION, **kwargs):
    return project_page_extraction({"views": [raw]}, source, "a" * 64,
                                   view_guard_version=version, **kwargs)["views"][0]


class DriverCellTests(unittest.TestCase):
    def test_same_quote_belongs_to_another_column(self):
        raw = position()
        old = project(raw, table(), VIEW_GUARD_V1)
        new = project(raw, table())
        self.assertEqual(old["item_id"], new["item_id"])
        self.assertEqual(old["evidence"]["block_ids"], ["p3-ocr19"])
        self.assertEqual(new["evidence"]["block_ids"], ["p3-ocr43"])
        self.assertEqual(new["evidence"]["product_binding"]["block_id"], "p3-ocr24")
        self.assertEqual(new["diagnostics"], [])
        self.assertEqual((new["metric_direction"], new["price_implication"], new["price_direction"]),
                         ("down", "bullish", None))
        self.assertEqual(compute_view_role(new), "fundamental_driver")
        scoped = project(raw, table(), apply_evidence_repairs=False)
        self.assertIn("driver_cell_fields_outside_patch", scoped["diagnostics"])

    def test_opposite_position_changes_need_both_legs_and_an_explicit_rating(self):
        quote = "主力多增空减，利多"
        raw = position("螺纹钢", quote, statement="主力多头增仓、空头减仓，判断利多。",
                       topic_slot="other", stance_type="fundamental_driver", metric_direction="up")
        source = page(3, "螺纹：" + quote)
        new = project(raw, source)
        pinned_v4 = project(raw, source, VIEW_GUARD_V4)
        self.assertEqual(new["diagnostics"], [])
        self.assertEqual(pinned_v4["diagnostics"], new["diagnostics"])
        self.assertEqual((pinned_v4["direction"], pinned_v4["metric_direction"], pinned_v4["price_direction"],
                          pinned_v4["price_implication"]),
                         (new["direction"], new["metric_direction"], new["price_direction"], new["price_implication"]))
        self.assertEqual((new["direction"], new["metric_direction"], new["price_direction"],
                          new["price_implication"]), ("unknown", "unknown", None, "bullish"))
        self.assertIn("non_price_topic_cannot_assert_price_direction", project(raw, source, VIEW_GUARD_V3)["diagnostics"])
        bare = {**raw, "quote": "主力多增空减"}
        self.assertIn("position_price_call_without_rating", project(bare, page(3, "螺纹：主力多增空减"))["diagnostics"])
        for statement in ("多头主力增仓，利多", "主力多减空增，利多", "主力多增空减，利空"):
            self.assertIn("driver_cell_summary_or_role_unconfirmed",
                          project({**raw, "statement": statement}, source)["diagnostics"])
        self.assertIn("position_signal_conflicts_with_product_row",
                      project(raw, page(3, "螺纹：主力多减空增，利空"))["diagnostics"])

    def test_row_label_travels_with_rating_including_bisected_requests(self):
        from agent.luna_digest_v2_runner import _bisect_chunk
        from agent.luna_digest_v2_router import _page_ocr_lines
        source = table()
        source["blocks"] = [
            {"id": "p3-b1", "text": "主力动向", "bbox": [.1, .01, .3, .04]},
            {"id": "p3-b2", "text": "观点", "bbox": [.3, .06, .4, .08]},
        ]
        original = {"page_number": 3, "blocks": source["blocks"], "ocr_lines": _page_ocr_lines(source)}
        task = bind_position_input_rows(original, source)
        self.assertTrue(all("row_product" not in u for u in original["ocr_lines"]))
        expected = {"p3-ocr16": "黄金", "p3-ocr17": "白银", "p3-ocr43": "豆粕"}
        left, right = _bisect_chunk([(3, task)], (",", ":"))
        annotated = {u["ocr_id"]: u["row_product"] for _, part in left + right
                     for u in part.get("ocr_lines", []) if "row_product" in u}
        self.assertEqual(annotated, expected)
        joined = deepcopy(source)
        joined["ocr"]["lines"][-2]["text"] = "豆粕主力合约"
        bound = bind_position_input_rows({**original, "ocr_lines": _page_ocr_lines(joined)}, joined)
        self.assertEqual(bound["ocr_lines"][-1]["row_product"], "豆粕主力合约")
        self.assertEqual(project(position(), joined)["evidence"]["product_binding"]["label"], "豆粕主力合约")
        for bad in ("伦铜", "铜精矿", "伦铜主力合约", "铜矿主力合约", "豆粕远月合约"):
            page_with_foreign_label = deepcopy(source)
            page_with_foreign_label["ocr"]["lines"][-2]["text"] = bad
            task = bind_position_input_rows({**original, "ocr_lines": _page_ocr_lines(page_with_foreign_label)},
                                            page_with_foreign_label)
            self.assertNotIn("row_product", task["ocr_lines"][-1])
        conditional = bind_position_input_rows(original, {**source, "text": "主力动向（情景假设）"})
        self.assertFalse(any("row_product" in u for u in conditional["ocr_lines"]))

    def test_fresh_extraction_sends_row_product_and_pinned_job_keeps_original_input(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from agent.luna_digest_v2_contract import VIEW_OUTPUT_SCHEMA_VERSION
        from agent.luna_digest_v2_runner import run_document_v2
        from agent.paths import ROOT, write_json
        from agent.test_luna_digest_v2_m4 import prompt_body

        p = table()
        p.update(image_path="unused.png", blocks=[{"id": "p3-h", "text": "主力动向\n观点",
                                                   "bbox": [.1, .05, .7, .12]}])
        with TemporaryDirectory(dir=ROOT / "tmp") as tmp:
            pdf = Path(tmp) / "fixture.pdf"
            pdf.touch()
            prepared = {"sha256": "a" * 64, "pdf_path": str(pdf), "page_count": 3,
                        "pages": [page(1, "扉页"), page(2, "目录"), p]}
            for pinned in (None, VIEW_GUARD_V3):
                directory = Path(tmp) / (pinned or "new")
                directory.mkdir()
                if pinned:
                    write_json(directory / "view_repair_version.json",
                               {"view_guard_version": pinned, "view_output_schema_version": VIEW_OUTPUT_SCHEMA_VERSION})
                seen, reviewed = [], []
                def capture(prompt, schema, model, **kwargs):
                    payload = prompt_body(prompt)
                    if "items" in payload:
                        reviewed.extend(payload["pages"])
                        return {"decisions": [], "omissions": []}, {}
                    for body in payload["pages"]:
                        if body["page_number"] == 3:
                            seen.extend((u.get("row_product"), u["text"]) for u in body["ocr_lines"])
                    return {"pages": [{"page_number": 3, "page_role": "viewpoint_summary",
                                       "views": [position()]}]}, {}
                run_document_v2(pdf, directory, prepared=prepared, views_only=True, run_review=True,
                                enable_view_patch=False, enable_recall_probe=False, transport=capture)
                self.assertEqual(len(reviewed), 1)
                self.assertEqual(len(reviewed[0].get("position_rows", [])), 0 if pinned else 3)
                self.assertIn(("豆粕" if not pinned else None, COVER), seen)
                self.assertEqual(sum(product is not None for product, _ in seen), 0 if pinned else 3)

    def test_conflicting_row_is_counterevidence_only(self):
        new = project(position("白银", BUY), table())
        self.assertIn("position_signal_conflicts_with_product_row", new["diagnostics"])
        self.assertFalse(new["evidence"]["bboxes"])
        from agent.luna_digest_v2_runner import _patch_item_context
        repair_input = _patch_item_context(new, table(), ("target_product",), position_rows=True)
        self.assertEqual(repair_input["source_row"], {"row_product": "白银", "text": SELL, "conflicts_with_quote": True})
        self.assertEqual({u["id"] for u in repair_input["blocks"]}, {"p3-ocr3", "p3-ocr17"})
        contrary = new["evidence"]["conflicting_product_row"]
        self.assertEqual((contrary["matched_text"], contrary["product_binding"]["label"]), (SELL, "白银"))

    def test_missing_duplicate_and_noncomparable_rows(self):
        for kind in ("duplicate", "no_id", "different_roi", "conditional", "market_scope"):
            with self.subTest(kind=kind):
                p = table()
                units = p["ocr"]["lines"]
                if kind == "duplicate":
                    units.extend([{"id": "p3-a", "text": "豆粕", "bbox": [.575,.65,.614,.684]},
                                  {"id": "p3-b", "text": BUY, "bbox": [.735,.667,.897,.697]}])
                elif kind == "no_id":
                    del units[-1]["id"]
                elif kind == "different_roi":
                    units[-1]["roi_id"] = "other"
                elif kind == "conditional":
                    p["text"] = "情景假设"
                else:
                    units[-2]["text"] = "美豆粕"
                self.assertEqual(driver_cell(position(), p), (None, {}, "position_row_product_not_bound"))

    def test_only_instrument_equivalent_labels(self):
        for target, label, ok in (("聚氯乙烯","PVC",True), ("MEG","乙二醇",True), ("螺纹钢","螺纹",True),
                                  ("铜","沪铜",True), ("铜","精铜",False), ("铜","电解铜",False),
                                  ("铜","铜矿",False), ("铜","铜精矿",False), ("铜","锗",False),
                                  ("铜","伦铜",False), ("棕榈油","马棕",False), ("伦铜","沪铜",False)):
            with self.subTest(target=target, label=label):
                p = table()
                p["ocr"]["lines"][-2]["text"] = label
                proof, _, diagnostic = driver_cell(position(target), p)
                self.assertEqual(bool(proof), ok)
                self.assertEqual(diagnostic, None if ok else "position_row_product_not_bound")

    def test_inventory_price_impact_and_semantic_limits(self):
        q = "铅：库存减少，支撑价格"
        raw = position("铅", q, topic_slot="inventory", stance_type="fundamental_driver",
                       statement="铅库存减少，对价格形成支撑。", metric_direction="tight_or_draw")
        result = project(raw, page(1, q))
        self.assertEqual(result["diagnostics"], [])
        self.assertEqual((result["price_direction"], result["price_implication"], result["metric_direction"]),
                         (None, "bullish", "tight_or_draw"))
        for field, value in (("statement","铅库存减少，压制价格"), ("statement","铅库存减少，支撑远月合约"),
                             ("condition_text","若限产"), ("contract","PB2511"), ("attribution_kind","third_party")):
            with self.subTest(field=field):
                self.assertTrue(driver_cell({**raw, field: value}, page(1, q))[2])
        for source in ("若限产，" + q, "据交易员表示\n" + q, "铜矿：" + q):
            self.assertIsNone(driver_cell(raw, page(1, source)))
        without_rating = "豆粕：空头主力减仓"
        unrated = position(quote=without_rating)
        self.assertIn("position_price_call_without_rating", project(unrated, page(3, without_rating))["diagnostics"])
        self.assertEqual(project(unrated, page(3, without_rating), VIEW_GUARD_V2)["diagnostics"], [])

    def test_trading_guide_reduce_position_without_price_prediction(self):
        raw = position("铝", "多头减仓", statement="铝多头减仓。", stance_type="trading_strategy",
                       strategy_action="reduce", price_implication="bearish", price_direction="down", direction="down")
        source = page(1, "◆铝：\n多头减仓")
        source["text"] += "\n期货市场交易指引"
        result = project(raw, source)
        self.assertEqual(result["diagnostics"], [])
        self.assertEqual((result["strategy_action"], result["price_implication"], result["direction"],
                          result["price_direction"]), ("reduce", "unknown", "unknown", None))
        self.assertEqual(result["evidence"]["product_binding"]["label"], "铝")
        for change in ({"strategy_action": "short"}, {"target_product": "锌"}, {"statement": "铝价将下跌。"}):
            self.assertIn("position_price_call_without_rating", project({**raw, **change}, source)["diagnostics"])

    def test_explicit_range_after_position_disagreement(self):
        q = "多空主力分歧，震荡"
        p = deepcopy(table())
        p["ocr"]["lines"][-1]["text"] = q
        result = project(position(quote=q), p)
        self.assertEqual((result["price_implication"], result["metric_direction"], result["price_direction"]),
                         ("range", "unknown", None))
