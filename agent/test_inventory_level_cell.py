from __future__ import annotations

import copy
import json
import unittest
from pathlib import Path

from agent.cached_view_evidence import _routed_table_geometry
from agent.inventory_level_cell import REPAIR_CODE, inventory_level_pressure_fields
from agent.luna_digest_v2_contract import VIEW_GUARD_V7
from agent.luna_digest_v2_router import build_table_payload
from agent.recover_pending_views import _inventory_pressure_change


ROOT = Path(__file__).resolve().parents[1]
SHAS = (
    "48bb4c4d3090a44e8b99456d90e22ebbff43ebaa344834f9400a3c9365b6f47b",
    "d7975e5dd479db6f0a8ce309ed0c45794640ddb0b7f05ce4024edecfe0d77705",
)
QUOTE = "库存处于高位，多晶硅价格承压"


def source(sha):
    bundle_path = ROOT / "data/digest_v2/luna-digest-v2.6-text-views-runner--rust_http-gpt-6-luna" / sha / "bundle.json"
    page_path = ROOT / "artifacts" / sha / "parse/84b359b2a680/prepared.json"
    if not bundle_path.exists() or not page_path.exists():
        raise unittest.SkipTest("original cached source is not present")
    bundle = json.loads(bundle_path.read_text())
    page = json.loads(page_path.read_text())["pages"][1]
    record = next(v for v in bundle["views"] if v.get("quote") == QUOTE)
    return record, page


class InventoryLevelCellTest(unittest.TestCase):
    def test_both_original_sources(self):
        self.assertEqual(REPAIR_CODE, "bound_inventory_level_cell")
        for sha in SHAS:
            with self.subTest(sha=sha):
                record, page = source(sha)
                original = copy.deepcopy(record)
                result = inventory_level_pressure_fields(record, page)
                self.assertIsNotNone(result)
                fields, binding = result
                self.assertEqual(fields, {"metric_direction": "unknown", "price_direction": None,
                                          "price_level": "unknown"})
                self.assertEqual(record, original)
                self.assertEqual(record["price_implication"], "bearish")
                self.assertEqual(binding["cells"]["品种"]["text"], "多晶硅")
                self.assertEqual(binding["cells"]["近期市场逻辑"]["text"], QUOTE)
                self.assertEqual(binding["cells"]["短期判断"]["text"], "震荡")
                self.assertEqual(binding["block_ids"], ["p2-b38"])

    def test_refuses_changed_claim_or_role(self):
        record, page = source(SHAS[0])
        changes = (
            {"target_product": "工业硅"}, {"assertion_role": "observation"},
            {"attribution_kind": "cited_source"}, {"attribution_name": "某机构"},
            {"statement": "多晶硅库存继续增加，价格承压。"},
            {"statement": "多晶硅价格震荡。"}, {"quote": "库存持续累积，多晶硅价格承压"},
            {"metric_direction": "tight_or_draw"}, {"price_implication": "range"},
            {"price_direction": None}, {"condition_text": "若库存上升"},
        )
        for change in changes:
            with self.subTest(change=change):
                self.assertIsNone(inventory_level_pressure_fields({**record, **change}, page))

    def test_refuses_ambiguous_or_missing_geometry(self):
        record, page = source(SHAS[1])
        for mutate in (
            lambda p: p["tables"].clear(),
            lambda p: p["blocks"].append({**p["blocks"][-1], "id": "duplicate", "text": QUOTE}),
            lambda p: p["tables"].append(copy.deepcopy(p["tables"][0])),
            lambda p: next(c for row in p["tables"][0]["rows"] for c in row
                           if c.get("text") == QUOTE).__setitem__("bbox", None),
            lambda p: next(c for row in p["tables"][0]["rows"] for c in row
                           if c.get("text") == "多晶硅").__setitem__("text", "工业硅"),
            lambda p: next(c for row in p["tables"][0]["rows"] for c in row
                           if c.get("text") == "短期判断").__setitem__("text", "近期市场逻辑"),
        ):
            candidate = copy.deepcopy(page)
            mutate(candidate)
            with self.subTest(mutate=mutate):
                self.assertIsNone(inventory_level_pressure_fields(record, candidate))


def synthetic(product="铜"):
    quote = f"库存处于高位，{product}价格承压"
    headings = ["品种", "近期市场逻辑", "关注要点", "短期判断"]
    columns = [1, 2, 3, 4]
    xs = [(0.1, 0.25), (0.25, 0.6), (0.6, 0.8), (0.8, 0.95)]

    def cell(text, col, span, row):
        return {"text": text, "column": col, "row": row,
                "page_number": 2, "bbox": [span[0], 0.1 if row == 0 else 0.2,
                                           span[1], 0.15 if row == 0 else 0.25]}

    headers = [cell(name, col, x, 0) for name, col, x in zip(headings, columns, xs)]
    row = [cell(text, col, x, 1) for text, col, x in
           zip([product, quote, "政策变化", "震荡"], columns, xs)]
    page = {"page_number": 2, "text": f"{product}\n{quote}\n政策变化\n震荡",
            "blocks": [{"id": "p2-b1", "bbox": [0.15, 0.2, 0.9, 0.25],
                        "text": f"{product}\n{quote}\n政策变化\n震荡"}],
            "tables": [{"id": "p2-t1", "rows": [headers, row]}]}
    record = {"page_number": 2, "target_product": product, "subject": product,
              "topic_slot": "inventory", "stance_type": "fundamental_driver",
              "assertion_role": "forecast_or_view", "attribution_kind": "author",
              "metric_direction": "flat", "price_direction": "down", "price_implication": "bearish",
              "quote": quote, "statement": quote + "。"}
    return record, page


class GeneralInventoryLevelCellTest(unittest.TestCase):
    def test_replay_requires_cells_to_reproduce_the_archived_route(self):
        _, cached = synthetic()
        table = cached["tables"][0]
        rows = build_table_payload(cached, table)["rows"]
        route_table = {"id": "p2-itbl0", "rows": [r["cells"] for r in rows]}
        routed = {"page_number": 2, "inline_view_tables": [rows], "tables": [route_table]}
        self.assertEqual(_routed_table_geometry(routed, cached), [table])
        changed = copy.deepcopy(cached)
        changed["tables"][0]["rows"][1][0]["text"] = "铝"
        self.assertIsNone(_routed_table_geometry(routed, changed))
        self.assertIsNone(_routed_table_geometry(routed, {**cached, "tables": [table, table]}))

    def test_snapshot_only_accepts_logged_inventory_field_changes(self):
        old, _ = synthetic()
        old.update(review_status="needs_code_repair", price_level="high",
                   diagnostics=["non_price_topic_cannot_assert_price_direction"])
        fields = dict(price_direction=None, metric_direction="unknown", price_level="unknown")
        audit = [dict(field=k, code=REPAIR_CODE, rule_version=VIEW_GUARD_V7, **{"from": old[k], "to": v})
                 for k, v in fields.items()]
        checked = {**old, **fields, "diagnostics": [], "review_status": "code_validated", "code_repairs": audit}
        self.assertTrue(_inventory_pressure_change(old, checked))
        for changed in ({"code_repairs": audit[:-1]}, {"quote": "库存继续增加"}, {"price_level": "middle"}):
            self.assertFalse(_inventory_pressure_change(old, {**checked, **changed}))

    def test_other_catalog_product(self):
        record, page = synthetic("铜")
        result = inventory_level_pressure_fields(record, page)
        self.assertIsNotNone(result)
        self.assertEqual(result[0], {"metric_direction": "unknown", "price_direction": None})

    def test_cross_product_and_misaligned_labels(self):
        record, page = synthetic("铜")
        variants = [
            ({**record, "quote": "库存处于高位，铝价格承压"}, page),
            ({**record, "target_product": "铜矿"}, page),
            ({**record, "statement": "铜库存处于高位，铝价格承压。"}, page),
            ({**record, "quote": "库存处于高位，铜价格必跌"}, page),
            ({**record, "quote": "库存处于高位，铜价格可能承压"}, page),
            ({**record, "statement": "据机构称铜库存处于高位，价格承压。"}, page),
            ({**record, "statement": "铜库存处于高位（并非累库），价格承压。"}, page),
            ({**record, "contract": "CU2603"}, page),
            ({**record, "horizon_text": "下周"}, page),
        ]
        wrong_row = copy.deepcopy(page)
        wrong_row["tables"][0]["rows"][1][0]["row"] = 2
        variants.append((record, wrong_row))
        repeated_column = copy.deepcopy(page)
        repeated_column["tables"][0]["rows"][1].append(copy.deepcopy(repeated_column["tables"][0]["rows"][1][1]))
        variants.append((record, repeated_column))
        swapped_header = copy.deepcopy(page)
        swapped_header["tables"][0]["rows"][0][1]["text"] = "短期判断"
        variants.append((record, swapped_header))
        for item, candidate in variants:
            with self.subTest(item=item, candidate=candidate):
                self.assertIsNone(inventory_level_pressure_fields(item, candidate))


if __name__ == "__main__":
    unittest.main()
