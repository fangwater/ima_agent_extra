from __future__ import annotations

import unittest

from agent.historical_view_recovery import (
    DIAGNOSTIC, propose_inventory_price_pressure, propose_metric_recovery, propose_quote_recovery,
)


def source(text):
    return {"page_number": 1, "text": text, "blocks": [
        {"id": "p1-b1", "bbox": [0.1, 0.1, 0.8, 0.2], "text": text},
    ]}


def pressure_source(text, prefix="全球原油预计延续过剩，"):
    page = source(text)
    page["blocks"].insert(0, {"id": "p1-b0", "bbox": [0.1, 0.055, 0.8, 0.09], "text": prefix})
    page["text"] = prefix + text
    return page


ALUMINA = "短期来看，目前氧化铝供应过剩格局延续，关注矿端扰动。"


def view(**overrides):
    return {
        "quote": ALUMINA,
        "statement": "氧化铝供应过剩格局延续，需关注矿端扰动。",
        "target_product": "氧化铝", "topic_slot": "supply", "subject": "氧化铝供需",
        "stance_type": "fundamental_driver", "assertion_role": "forecast_or_view",
        "attribution_kind": "author", "metric_direction": "loose_or_build",
        "price_direction": "down", "price_implication": "bearish",
        "diagnostics": [DIAGNOSTIC], **overrides,
    }


class HistoricalViewRecoveryTest(unittest.TestCase):
    def test_v7_normal_projection_and_historical_recovery_keep_v5_frozen(self):
        from agent.bound_view_recovery import recover_view
        from agent.luna_digest_v2_contract import VIEW_GUARD_V5, VIEW_GUARD_V7, project_page_extraction

        quote = "OECD商业原油延续累库节奏，原油价格承压。"
        item = view(quote=quote, statement="预计OECD商业原油延续累库，原油价格承压。",
                    target_product="原油", subject="OECD商业原油库存", topic_slot="inventory",
                    metric_direction="loose_or_build", diagnostics=[])
        item.pop("diagnostics")
        page = pressure_source(quote)
        old, = project_page_extraction({"views": [item]}, page, "a" * 64,
                                       report_products=["原油"], view_guard_version=VIEW_GUARD_V5,
                                       view_repair_version=None)["views"]
        self.assertIn(DIAGNOSTIC, old["diagnostics"])
        self.assertEqual(old["price_direction"], "down")
        fresh, = project_page_extraction({"views": [item]}, page, "a" * 64,
                                         report_products=["原油"], view_guard_version=VIEW_GUARD_V7,
                                         view_repair_version=None)["views"]
        self.assertEqual(fresh["diagnostics"], [])
        self.assertIsNone(fresh["price_direction"])
        self.assertTrue(any(p["code"] == "bound_inventory_price_pressure" for p in fresh["code_repairs"]))
        recovered = recover_view(old, page, "a" * 64, ["原油"], view_guard_version=VIEW_GUARD_V7,
                                 view_repair_version=None)
        self.assertEqual(recovered["diagnostics"], [])
        self.assertEqual(recovered["item_id"], old["item_id"])
        self.assertTrue(any(p["code"] == "bound_inventory_price_pressure" for p in recovered["code_repairs"]))

    def test_explicit_inventory_price_pressure_v7(self):
        quote = "OECD商业原油延续累库节奏，原油价格承压。"
        statement = "预计OECD商业原油延续累库，原油价格承压。"
        old = view(quote=quote, statement=statement, target_product="原油",
                   subject="OECD商业原油库存", topic_slot="inventory",
                   metric_direction="loose_or_build")
        page = pressure_source(quote)
        self.assertEqual(propose_inventory_price_pressure(old, page), {"price_direction": None})
        self.assertEqual(old["price_direction"], "down")
        for changed in (
            {"metric_direction": "flat"}, {"price_implication": "unknown"},
            {"attribution_kind": "cited_source"}, {"condition_text": "若累库"},
            {"statement": "预计原油累库，但原油价格仍有支撑。"},
            {"statement": "预计国内OECD商业原油延续累库，原油价格承压。"},
            {"statement": "预计明年OECD商业原油延续累库，原油价格承压。"},
            {"statement": "预计OECD商业原油延续累库10万吨，原油价格承压。"},
            {"statement": "预计OECD商业原油延续累库，原油价格或将承压。"},
            {"quote": "预计原油库存处于高位，原油价格承压。"},
            {"quote": "铜：库存增加，价格承压。"},
            {"quote": "原油库存增加，但原油价格承压。"},
            {"quote": "原油库存增加，原油价格可能承压。"},
            {"quote": "原油库存增加，原油价格承压。原油价格随后反弹。"},
        ):
            with self.subTest(changed=changed):
                candidate_page = pressure_source(changed.get("quote", quote))
                self.assertIsNone(propose_inventory_price_pressure({**old, **changed}, candidate_page))
        for prefix in (
            "如果全球原油预计延续过剩，", "据机构预计全球原油延续过剩，",
            "上周全球原油预计延续过剩，", "全球原油预计延续过剩，但",
        ):
            with self.subTest(prefix=prefix):
                self.assertIsNone(propose_inventory_price_pressure(old, pressure_source(quote, prefix)))
        separated = pressure_source(quote)
        separated["blocks"][0]["bbox"] = [0.1, 0.01, 0.8, 0.04]
        self.assertIsNone(propose_inventory_price_pressure(old, separated))
        unqualified = pressure_source(quote.replace("承压。", "承压的可能性不大。"))
        self.assertIsNone(propose_inventory_price_pressure(old, unqualified))

    def test_positive_inventory_grammar_and_unbound_fields(self):
        lead = "铅锭社会库存持续增加，铅价承压。"
        lead_item = view(quote=lead, statement=lead, target_product="铅", subject="铅锭社会库存",
                         topic_slot="inventory", metric_direction="loose_or_build")
        self.assertEqual(propose_inventory_price_pressure(lead_item, source(lead)), {"price_direction": None})
        for metric in (
            "原油并未累库", "原油累库预期落空", "原油累库速度放缓",
            "原油累库压力缓解", "原油库存停止增加", "铜矿库存持续增加",
        ):
            product = "铜" if metric.startswith("铜") else "原油"
            sentence = metric + "，" + product + "价格承压。"
            row = view(quote=sentence, statement=sentence, target_product=product,
                       subject=metric, topic_slot="inventory", metric_direction="loose_or_build")
            with self.subTest(metric=metric):
                self.assertIsNone(propose_inventory_price_pressure(row, source(sentence)))
        for change in (
            {"price_level": "high"}, {"contract": "PB2605"},
            {"attribution_name": "某研究员"}, {"horizon_start": "2026-01-01"},
            {"horizon_text": "明年"}, {"horizon_bucket": "long_term"},
        ):
            with self.subTest(change=change):
                self.assertIsNone(propose_inventory_price_pressure({**lead_item, **change}, source(lead)))

    def test_supported_alumina_balance_has_no_price_effect(self):
        old = view()
        self.assertEqual(propose_metric_recovery(old, source(ALUMINA)),
                         {"price_direction": None, "price_implication": "unknown"})
        self.assertEqual(old["price_direction"], "down")

    def test_explicit_causal_price_effect_survives(self):
        quote = "氧化铝供应宽松预计继续压制氧化铝价格。"
        statement = "预计氧化铝供应宽松，氧化铝价格承压。"
        self.assertEqual(propose_metric_recovery(view(quote=quote, statement=statement), source(quote)),
                         {"price_direction": None})

    def test_global_balance_paraphrase_from_actual_run(self):
        quote = "2026年，全球原油供应在OPEC+以及非OPEC产油国增产推动下，保持充足，需求则依然较弱，全球原油预计延续过剩"
        statement = "预计2026年全球原油供应充足、需求偏弱，供需延续过剩。"
        old = view(quote=quote, statement=statement, target_product="原油", subject="全球原油供需")
        self.assertEqual(propose_metric_recovery(old, source(quote)),
                         {"price_direction": None, "price_implication": "unknown"})

    def test_no_repair_requires_roles_metric_and_target_agreement(self):
        for overrides in (
            {"assertion_role": "monitoring"}, {"attribution_kind": "quoted_third_party"},
            {"condition_text": "若近期复产"}, {"metric_direction": "tight_or_draw"},
            {"target_product": "多晶硅"}, {"statement": "氧化铝供需近期维持偏紧。"},
            {"statement": "预计继续过剩。"}, {"statement": "国内氧化铝供应过剩格局延续。"},
        ):
            with self.subTest(overrides=overrides):
                self.assertIsNone(propose_metric_recovery(view(**overrides), source(ALUMINA)))

    def test_bound_context_stops_incomplete_quote(self):
        for text in (
            f"中信证券预计，{ALUMINA}",
            f"若需求走弱，{ALUMINA}",
            f"免责声明，{ALUMINA}",
            f"短期多晶硅供给趋紧而{ALUMINA}",
            f"没有迹象表明{ALUMINA}",
            f"{ALUMINA.rstrip('。')}，价格承压。",
            f"{ALUMINA.rstrip('。')}；建议观望或逢高适度持空。",
        ):
            with self.subTest(text=text):
                quote = ALUMINA.rstrip("。") if text.startswith(ALUMINA.rstrip("。")) else ALUMINA
                self.assertIsNone(propose_metric_recovery(view(quote=quote), source(text)))

    def test_reporting_current_conditions_does_not_supply_a_forecast(self):
        quote = "目前氧化铝供应继续宽松。"
        old = view(quote=quote, statement="预计短期氧化铝供应继续宽松。")
        self.assertIsNone(propose_metric_recovery(old, source(quote)))

    def test_physical_inventory_and_warehouse_receipts_are_distinct(self):
        quote = "预计氧化铝仓单将增加。"
        old = view(quote=quote, statement="预计氧化铝库存将增加。", topic_slot="inventory")
        self.assertIsNone(propose_metric_recovery(old, source(quote)))

    def test_qualified_or_omitted_price_effect_stays_pending(self):
        for body in (
            "氧化铝供应过剩格局延续，氧化铝价格承压但下方空间有限。",
            "氧化铝供应过剩格局延续，不足以压制氧化铝价格。",
            "氧化铝供应过剩格局延续，压制氧化铝价格上方空间。",
            "氧化铝供应过剩格局延续，可能压制氧化铝价格。",
        ):
            with self.subTest(body=body):
                self.assertIsNone(propose_metric_recovery(view(quote=body), source(body)))

    def test_sampled_false_positives_stay_pending(self):
        cases = (
            (
                "碳酸锂", "inventory", "tight_or_draw",
                "中短期来看，现实供需偏好，碳酸锂去库加快，碳酸锂领涨新能源金属",
                "中短期供需现实偏好，碳酸锂去库加快。",
            ), (
                "瓶片", "supply", "loose_or_build",
                "12月瓶片延续供需宽松格局",
                "12月瓶片供需延续宽松，加工费预计受挤压。",
            ), (
                "工业硅", "inventory", "loose_or_build",
                "工业硅10-11 月仍有累库预期，供应现实有压力，但因枯水期西南减产带来小幅去库预期。",
                "工业硅10—11月仍有累库预期，供应承压；枯水期西南减产带来小幅去库。",
            ), (
                "铜", "supply", "tight_or_draw",
                "铜矿供应紧张预期与冶炼端潜在干扰的叙事仍在延续，构成中长期看涨逻辑。",
                "铜矿供应偏紧预期及冶炼端潜在干扰构成中长期看涨逻辑。",
            ),
        )
        for product, topic, direction, quote, statement in cases:
            with self.subTest(quote=quote):
                old = view(quote=quote, statement=statement, target_product=product,
                           subject=product, topic_slot=topic, metric_direction=direction)
                self.assertIsNone(propose_metric_recovery(old, source(quote)))

    def test_quote_repair_requires_unique_source_and_same_words(self):
        quote = "短期来看：目前氧化铝供应过剩格局延续。"
        old = view(quote=quote, statement=quote, diagnostics=["quote_not_found_on_page"])
        candidate = quote.replace("：", ":")
        self.assertEqual(propose_quote_recovery(old, source(candidate)), {"quote": candidate})
        self.assertIsNone(propose_quote_recovery(old, source(candidate * 2)))
        self.assertIsNone(propose_quote_recovery(old, source(candidate.replace("过剩", "偏紧"))))
        self.assertIsNone(propose_quote_recovery({**old, "statement": f"{quote}价格将走低。"},
                                                source(candidate)))
