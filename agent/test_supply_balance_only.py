from __future__ import annotations

import copy
import json
import unittest
from pathlib import Path

from agent.supply_balance_only import (
    REPAIR_CODE, is_supply_balance_only_claim, supply_balance_only_patch,
    supply_balance_source_binding,
)


ROOT = Path(__file__).resolve().parents[1]


def example(quote, statement, product, metric):
    page = {"page_number": 2, "text": quote,
            "blocks": [{"id": "p2-b1", "bbox": [0.1, 0.1, 0.9, 0.2], "text": quote}]}
    record = {"page_number": 2, "target_product": product, "topic_slot": "supply",
              "stance_type": "fundamental_driver", "assertion_role": "forecast_or_view",
              "attribution_kind": "author", "metric_direction": metric,
              "price_direction": "down", "price_implication": "bearish",
              "direction": "down", "price_level": "middle",
              "strategy_action": "none", "quote": quote, "statement": statement}
    return record, page


def cached(sha, item_id):
    bundle = next(ROOT.glob(f"data/digest_v2/**/{sha}/bundle.json"), None)
    prepared = next((ROOT / "artifacts" / sha / "parse").glob("*/prepared.json"), None)
    if not bundle or not prepared:
        raise unittest.SkipTest("original cached source is not present")
    row = next(v for v in json.loads(bundle.read_text())["views"] if v["item_id"] == item_id)
    page = json.loads(prepared.read_text())["pages"][row["page_number"] - 1]
    return row, page


class SupplyBalanceOnlyTest(unittest.TestCase):
    def test_persistent_surplus_requires_supported_summary_and_time(self):
        quote = "从中长期来看，烧碱仍是供需过剩。"
        row, page = example(quote, "中长期烧碱仍处于供需过剩格局。", "烧碱", "loose_or_build")
        row.update(kind="viewpoint", conviction="moderate", driver_tags=["供需过剩"],
                   horizon_bucket="long_term", horizon_text="中长期")
        self.assertIsNone(supply_balance_only_patch(row, page, ["烧碱"]))
        changes, binding = supply_balance_only_patch(row, page, ["烧碱"], persistent_surplus=True)
        self.assertEqual(changes, {"price_direction": None, "price_implication": "unknown",
                                   "direction": "unknown", "price_level": "unknown"})
        self.assertEqual(binding["claim_kind"], "persistent_surplus")
        for replacement in ({"kind": "forecast"}, {"conviction": "strong"},
                            {"driver_tags": ["开工率高"]}, {"statement": "短期烧碱仍处于供需过剩格局。"},
                            {"statement": "中长期纯碱仍处于供需过剩格局。"},
                            {"quote": quote.replace("仍是", "或仍是")},
                            {"horizon_bucket": "short_term"}):
            with self.subTest(replacement=replacement):
                self.assertIsNone(supply_balance_only_patch(
                    {**row, **replacement}, page, ["烧碱"], persistent_surplus=True))

    def test_inline_table_transcription_can_repeat_the_same_physical_span(self):
        quote = "铜中长期供应高位预期不变，产业矛盾进一步积累。"
        row, source = example(quote, quote, "铜", "unknown")
        source["text"] = quote + "\n" + quote
        self.assertIsNotNone(supply_balance_only_patch(row, source, ["铜"]))
        source["blocks"].append({**source["blocks"][0], "id": "p2-b2", "bbox": [0.1, 0.3, 0.9, 0.4]})
        self.assertIsNone(supply_balance_only_patch(row, source, ["铜"]))
    def test_pure_code_generic_products_and_distinct_metrics(self):
        self.assertEqual(REPAIR_CODE, "bound_supply_balance_only")
        cases = (
            ("铜中长期供应高位预期不变，产业矛盾进一步积累。",
             "铜中长期供应高位预期不变，产业矛盾进一步积累。", "铜", "loose_or_build", "unknown"),
            ("中长期铁矿供应压力依旧较大，供需偏宽松格局或继续维持。",
             "中长期铁矿供应压力较大，供需偏宽松格局或延续。",
             "铁矿石", "loose_or_build", "loose_or_build"),
        )
        for quote, statement, product, metric, expected in cases:
            with self.subTest(product=product):
                row, page = example(quote, statement, product, metric)
                original = copy.deepcopy(row)
                changes, binding = supply_balance_only_patch(row, page, [product])
                self.assertEqual(changes["price_direction"], None)
                self.assertEqual(changes["price_implication"], "unknown")
                self.assertEqual(changes["direction"], "unknown")
                self.assertEqual(changes["price_level"], "unknown")
                self.assertEqual(changes.get("metric_direction", metric), expected)
                self.assertEqual(binding["block_ids"], ["p2-b1"])
                self.assertEqual(row, original)
                self.assertTrue(is_supply_balance_only_claim(row))

    def test_wait_modality_and_empty_reprojection(self):
        quote = "铜中长期供应高位预期不变，等待产业矛盾进一步积累。"
        row, page = example(quote, "铜中长期供应高位预期不变，需等待产业矛盾进一步积累。",
                            "铜", "unknown")
        fields, _ = supply_balance_only_patch(row, page, ["铜"])
        self.assertEqual(fields["price_implication"], "unknown")
        self.assertIsNone(supply_balance_only_patch({**row, "statement":
            "铜中长期供应高位预期不变，产业矛盾进一步积累。"}, page, ["铜"]))
        self.assertIsNone(supply_balance_only_patch({**row, "statement":
            "铜短期供应高位预期不变，需等待产业矛盾进一步积累。"}, page, ["铜"]))
        fixed = {**row, **fields}
        self.assertEqual(supply_balance_only_patch(fixed, page, ["铜"])[0], {})

    def test_relative_global_balance_requires_local_product_heading(self):
        quote = "长期来看，全球平衡表依然相对我国平衡表来看略显过剩。"
        row, page = example(quote, "长期看，全球铁矿平衡表相较我国略显过剩。",
                            "铁矿石", "loose_or_build")
        self.assertIsNone(supply_balance_only_patch(row, page, ["铁矿石"]))
        page["blocks"].insert(0, {"id": "p2-heading", "bbox": [0.1, 0.05, 0.3, 0.08], "text": "铁矿"})
        fields, binding = supply_balance_only_patch(row, page, ["铁矿石"])
        self.assertEqual(fields["price_implication"], "unknown")
        self.assertEqual(binding["product_heading"]["block_id"], "p2-heading")
        self.assertIsNone(supply_balance_only_patch({**row, "statement":
            "长期全球平衡表略显过剩。"}, page, ["铁矿石"]))
        wrong_heading = copy.deepcopy(page)
        wrong_heading["blocks"][0]["text"] = "铜"
        self.assertIsNone(supply_balance_only_patch(row, wrong_heading, ["铁矿石"]))
        inserted = copy.deepcopy(page)
        inserted["blocks"].insert(1, {"id": "p2-other", "bbox": [0.1, 0.081, 0.3, 0.09],
                                       "text": "铜：另一品种观点"})
        self.assertIsNone(supply_balance_only_patch(row, inserted, ["铁矿石"]))
        other_column = copy.deepcopy(page)
        other_column["blocks"][0]["bbox"] = [0.91, 0.05, 0.98, 0.08]
        self.assertIsNone(supply_balance_only_patch(row, other_column, ["铁矿石"]))
        self.assertIsNone(supply_balance_only_patch({**row, "statement":
            "长期看，全球平衡表相较我国铁矿平衡表略显过剩。"}, page, ["铁矿石"]))
        no_persistence = {**row, "quote": "长期来看，全球平衡表相对我国平衡表略显过剩。",
                          "statement": "长期看，全球铁矿平衡表依然相较我国略显过剩。"}
        no_persistence_page = copy.deepcopy(page)
        no_persistence_page["blocks"][1]["text"] = no_persistence["quote"]
        self.assertIsNone(supply_balance_only_patch(no_persistence, no_persistence_page, ["铁矿石"]))

    def test_author_needs_explicit_local_byline(self):
        row, page = example("铜中长期供应高位预期不变，产业矛盾进一步积累。",
                            "铜中长期供应高位预期不变，产业矛盾进一步积累。", "铜", "unknown")
        row["attribution_name"] = "张三"
        page["text"] += "\n张三"
        self.assertIsNone(supply_balance_only_patch(row, page, ["铜"]))
        page["blocks"].insert(0, {"id": "byline", "bbox": [0.1, 0.02, 0.4, 0.04],
                                  "text": "研究员：张三"})
        result = supply_balance_only_patch(row, page, ["铜"])
        self.assertIsNotNone(result)
        self.assertEqual(result[1]["author_byline"]["block_id"], "byline")

    def test_supply_persistence_and_uncertainty_are_directional(self):
        quote = "中长期铁矿供应压力依旧较大，供需偏宽松格局或继续维持。"
        row, page = example(quote, "中长期铁矿供应压力仍大，供需偏宽松格局或延续。",
                            "铁矿石", "loose_or_build")
        self.assertIsNotNone(supply_balance_only_patch(row, page, ["铁矿石"]))
        self.assertIsNone(supply_balance_only_patch({**row, "statement":
            "中长期铁矿供应压力仍大，供需偏宽松格局延续。"}, page, ["铁矿石"]))
        fresh = "中长期铁矿供应压力较大，供需偏宽松格局或继续维持。"
        page["blocks"][0]["text"] = fresh
        page["text"] = fresh
        self.assertIsNone(supply_balance_only_patch({**row, "quote": fresh}, page, ["铁矿石"]))

    def test_rejects_price_condition_source_role_and_cross_product(self):
        row, page = example("铜中长期供应高位预期不变，产业矛盾进一步积累。",
                            "铜中长期供应高位预期不变，产业矛盾进一步积累。", "铜", "loose_or_build")
        self.assertIsNotNone(supply_balance_only_patch(row, page, ["铜"]))
        variants = (
            {"statement": "铜中长期供应高位，产业矛盾积累，铜价承压。"},
            {"quote": "铜中长期供应高位预期不变，产业矛盾进一步积累，铜价承压。"},
            {"statement": "铝中长期供应高位，产业矛盾进一步积累。"},
            {"target_product": "铝"}, {"attribution_kind": "cited_source"},
            {"condition_text": "若减产未兑现"}, {"contract": "CU2701"},
            {"horizon_text": "下周"},
            {"horizon_bucket": "daily"},
            {"horizon_start": "2026-01-01"}, {"subject": "铝供需"},
            {"attribution_name": "某机构"}, {"driver_tags": ["铜价承压"]},
            {"statement": "铜短期供应高位，产业矛盾进一步积累。"},
        )
        for fields in variants:
            with self.subTest(fields=fields):
                self.assertIsNone(supply_balance_only_patch({**row, **fields}, page, ["铜"]))
        duplicate = copy.deepcopy(page)
        duplicate["blocks"].append({**duplicate["blocks"][0], "id": "p2-b2"})
        self.assertIsNone(supply_balance_only_patch(row, duplicate, ["铜"]))

    def test_original_soda_and_iron_sources(self):
        cases = (
            ("0a41e4fdd6b9f0d718420e3b5dd32bb063a62bda66045a5b09539ba0abcb3528",
             "v2-view-3-ad9574b29a979cdd", "loose_or_build"),
            ("1bb5518fc1227d13a1847042b33f9a01406c8ecf39944989b0ddf7b49ee48183",
             "v2-view-1-d9d94b3f2e8cb0f9", "loose_or_build"),
        )
        for sha, item_id, metric in cases:
            with self.subTest(sha=sha):
                row, page = cached(sha, item_id)
                changes, binding = supply_balance_only_patch(row, page, [row["target_product"]])
                self.assertEqual(changes["price_implication"], "unknown")
                self.assertEqual(changes.get("direction", row.get("direction")), "unknown")
                self.assertEqual(changes.get("price_level", row.get("price_level")), "unknown")
                self.assertEqual(changes.get("metric_direction", row["metric_direction"]), metric)
                self.assertEqual(binding["page_number"], row["page_number"])

    def test_source_binding_survives_bad_derived_fields(self):
        row, page = example("铜中长期供应高位预期不变，产业矛盾进一步积累。",
                            "铜中长期供应高位预期不变，产业矛盾进一步积累。", "铜", "unknown")
        bad = {**row, "statement": "铜价必涨。", "driver_tags": ["铜价上涨"],
               "subject": "铝价", "price_implication": "bullish", "attribution_name": "无页内署名"}
        binding = supply_balance_source_binding(bad, page, ["铜"])
        self.assertIsNotNone(binding)
        self.assertEqual(binding["block_ids"], ["p2-b1"])
        self.assertIsNone(supply_balance_only_patch(bad, page, ["铜"]))

    def test_source_binding_rejects_citation_condition_and_wrong_product(self):
        row, page = example("铜中长期供应高位预期不变，产业矛盾进一步积累。",
                            "铜中长期供应高位预期不变，产业矛盾进一步积累。", "铜", "unknown")
        self.assertIsNone(supply_balance_source_binding({**row, "attribution_kind": "cited_source"}, page, ["铜"]))
        self.assertIsNone(supply_balance_source_binding({**row, "target_product": "铝"}, page, ["铝"]))
        cited = copy.deepcopy(page)
        cited["blocks"][0]["text"] = "据机构表示：" + row["quote"]
        self.assertIsNone(supply_balance_source_binding(row, cited, ["铜"]))
        conditional = copy.deepcopy(page)
        conditional["blocks"][0]["text"] = "若减产不及预期，" + row["quote"]
        self.assertIsNone(supply_balance_source_binding(row, conditional, ["铜"]))
        preceding_condition = copy.deepcopy(page)
        preceding_condition["blocks"][0]["text"] = "若减产未兑现。" + row["quote"]
        self.assertIsNone(supply_balance_source_binding(row, preceding_condition, ["铜"]))
        adjacent_citation = copy.deepcopy(page)
        adjacent_citation["blocks"].insert(0, {"id": "p2-prior", "bbox": [0.1, 0.06, 0.9, 0.09],
                                              "text": "据某机构表示："})
        self.assertIsNone(supply_balance_source_binding(row, adjacent_citation, ["铜"]))

    def test_relative_tag_correction_is_bounded(self):
        row, page = cached("08afc7145477116a19cfc8a14cf1ff798ada7a59bec003e825df6d222eb58715",
                           "v2-view-1-e57426253fe80ced")
        fields, binding = supply_balance_only_patch(row, page, ["铁矿石"])
        self.assertEqual(fields["driver_tags"], ["全球平衡表", "相对过剩"])
        self.assertEqual(binding["tag_repair"], {"from": "供需过剩", "to": "相对过剩"})
        duplicate = {**row, "driver_tags": ["全球平衡表", "供应过剩", "相对过剩"]}
        self.assertEqual(supply_balance_only_patch(duplicate, page, ["铁矿石"])[0]["driver_tags"],
                         ["全球平衡表", "相对过剩"])
        for tags in (["全球平衡表", "供需过剩", "库存偏紧"],
                     ["全球平衡表", "供需过剩", "供应过剩"],
                     ["全球平衡表", "全球过剩"]):
            with self.subTest(tags=tags):
                self.assertIsNone(supply_balance_only_patch({**row, "driver_tags": tags}, page, ["铁矿石"]))
        self.assertIsNone(supply_balance_only_patch({**row, "statement":
            "长期全球平衡表过剩。"}, page, ["铁矿石"]))


if __name__ == "__main__":
    unittest.main()
