from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent.luna_digest_v2_contract import (
    NON_PRICE_DIRECTION_REPAIR_VERSION,
    VIEW_GUARD_VERSION,
    VIEW_OUTPUT_SCHEMA_VERSION,
    non_price_direction_repair,
    project_page_extraction,
)
from agent.luna_digest_v2_reproject import reproject_bundle_dir
from agent.luna_digest_v2_runner import (
    MULTI_PAGE_TEXT_EXTRACT_PROMPT,
    MULTI_PAGE_VIEWS_ONLY_PROMPT,
    PAGE_EXTRACT_PROMPT,
    SCOPED_VIEW_PATCH_PROMPT,
    SINGLE_PAGE_RECALL_PROMPT,
    TEXT_VIEWS_VERSION,
    _view_output_prompt,
    run_document_v2,
)
from agent.paths import ROOT, read_json, write_json
from agent.test_luna_digest_v2_m4 import page, view


SHA = "d" * 64
DIAGNOSTIC = "non_price_topic_cannot_assert_price_direction"
IRON_QUOTE = (
    "国内用钢需求较快下滑有望主导中期矿价，四季度以来国内铁元素供需格局延续宽松，国内铁元素库存持续增加，"
    "铁矿自身基本面出现较大转变，预计矿价偏空运行为主。"
)
IRON_STATEMENT = "用钢需求较快下滑、铁元素供需宽松且库存增加，铁矿基本面转弱，矿价预计偏空运行。"
LITHIUM_QUOTE = (
    "电池厂扩产缩短储能订单交付周期，增加碳酸锂月消费量。保持同样库销比需要更多原料库存。"
    "上行周期企业“保供”思路对待，主动补库减少现货流通货源，进一步助推价格上行。"
)
LITHIUM_STATEMENT = "储能增长及企业主动补库将减少现货流通货源，推动碳酸锂价格上行。"


def driver(quote=LITHIUM_QUOTE, statement=LITHIUM_STATEMENT, **overrides):
    return view(**{
        "target_product": "碳酸锂", "subject": "储能增长、企业补库与现货流通",
        "stance_type": "fundamental_driver", "topic_slot": "demand",
        "metric_direction": "up", "price_direction": "up", "direction": "up",
        "quote": quote, "statement": statement, **overrides,
    })


class NonPriceDirectionTest(unittest.TestCase):
    def test_view_prompts_keep_metric_changes_separate_from_price_judgments(self):
        for prompt in (PAGE_EXTRACT_PROMPT, MULTI_PAGE_TEXT_EXTRACT_PROMPT,
                       MULTI_PAGE_VIEWS_ONLY_PROMPT, SINGLE_PAGE_RECALL_PROMPT, SCOPED_VIEW_PATCH_PROMPT):
            current = _view_output_prompt(prompt, True)
            self.assertIn('inventory change alone', current)
            self.assertIn('price_implication="unknown"', current)
            self.assertIn('price_direction=null or "unknown"', current)
            self.assertNotIn("供给收缩/去库 ->", current)
            self.assertEqual(_view_output_prompt(prompt, False), prompt)

    def test_rust_http_request_schema_and_cached_legacy_request(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "tmp") as temp:
            directory = Path(temp)
            pdf = directory / "fixture.pdf"
            pdf.write_bytes(b"%PDF-1.4\n")
            prepared = {
                "sha256": SHA, "pdf_path": str(pdf), "page_count": 1,
                "pages": [page(1, LITHIUM_QUOTE)],
            }
            active = directory / "active"
            legacy = directory / "legacy"
            existing_stage = legacy / "stages" / "preexisting"
            existing_stage.mkdir(parents=True)
            write_json(existing_stage / "request.json", {"version": TEXT_VIEWS_VERSION})
            calls = []

            def rust_endpoint(socket_path, method, endpoint, body, **kwargs):
                self.assertEqual((method, endpoint), ("POST", "/v1/structured"))
                calls.append(body)
                return 200, {"ok": True, "payload": {"pages": []}}

            def run(output):
                return run_document_v2(
                    pdf, output, prepared=prepared, views_only=True, run_review=False, backend="rust_http",
                )

            with patch("agent.rust_transport._unix_json_request", side_effect=rust_endpoint):
                latest = run(active)
                previous = run(legacy)
                requests = list((legacy / "stages").glob("text-views-chunk-*/request.json"))
                self.assertEqual(len(requests), 1)
                legacy_request = read_json(requests[0])
                replay = run(legacy)

            self.assertEqual(len(calls), 2)
            self.assertEqual(latest["view_output_schema_version"], VIEW_OUTPUT_SCHEMA_VERSION)
            self.assertEqual(latest["view_guard_version"], VIEW_GUARD_VERSION)
            self.assertNotIn("view_output_schema_version", previous)
            self.assertNotIn("view_repair_version", previous)
            self.assertNotIn("view_guard_version", previous)
            self.assertEqual(replay["usage"].get("calls", 0), 0)
            self.assertEqual(read_json(requests[0]), legacy_request)
            self.assertIn('inventory change alone', calls[0]["instructions"])
            self.assertNotIn('inventory change alone', calls[1]["instructions"])
            branches = calls[0]["schema"]["properties"]["pages"]["items"]["properties"]["views"]["items"]["anyOf"]
            price, fundamental = [branch["properties"] for branch in branches]
            self.assertEqual(set(price), set(fundamental))
            self.assertEqual(price["topic_slot"]["enum"], ["price"])
            self.assertIn("up", price["price_direction"]["enum"])
            self.assertNotIn("price", fundamental["topic_slot"]["enum"])
            self.assertEqual(fundamental["price_direction"]["enum"], [None, "unknown"])
            self.assertNotEqual(calls[0]["prompt_cache_key"], calls[1]["prompt_cache_key"])

    def test_original_examples_keep_the_remaining_view_and_raw_id(self):
        iron = driver(
            IRON_QUOTE, IRON_STATEMENT, target_product="铁矿石", subject="铁矿供需与价格",
            price_direction="down", price_implication="bearish", metric_direction="loose_or_build",
            direction="down",
        )
        for row in (iron, driver()):
            with self.subTest(product=row["target_product"]):
                source = page(1, row["quote"])
                request = {"views": [row]}
                new = project_page_extraction(request, source, SHA)["views"][0]
                old = project_page_extraction(request, source, SHA, view_repair_version=None)["views"][0]
                self.assertEqual(old["diagnostics"], [DIAGNOSTIC])
                self.assertEqual(new["diagnostics"], [])
                self.assertEqual(new["review_status"], "ready_for_review")
                for field in ("item_id", "direction", "price_implication", "metric_direction",
                              "quote", "statement", "template_statement"):
                    self.assertEqual(old[field], new[field])
                self.assertIsNone(new["price_direction"])
                repair = non_price_direction_repair(old, old["evidence"])
                self.assertEqual(new["code_repairs"], [repair])
                self.assertEqual(new["evidence"]["code_repairs"], [repair])
                self.assertEqual(repair["rule_version"], NON_PRICE_DIRECTION_REPAIR_VERSION)

    def test_rejects_unsupported_or_ambiguous_price_conclusions(self):
        cases = (
            ("交易员称，", driver()),
            ("有报道称：", driver()),
            ("", driver(attribution_kind="cited_source")),
            ("", driver(topic_slot="policy")),
            ("", driver(statement="储能增长及企业主动补库。")),
            ("", driver(statement="储能增长，推动铜价上行。")),
            ("", driver("碳酸锂需求增长，不能进一步助推价格上行。")),
            ("", driver("碳酸锂需求增长，推动铜价上行。")),
            ("", driver("碳酸锂需求增长，碳酸锂价格上行。")),
            ("", driver("金属需求增长，推动碳酸锂价格上行或下跌。")),
            ("", driver("碳酸锂需求增长，推动价格上行，随后碳酸锂价格下跌。")),
            ("", driver("碳酸锂库存增加。", topic_slot="inventory")),
            ("", driver("铜矿供给扰动加剧。", target_product="铜", topic_slot="supply")),
            ("", driver("碳酸锂需求增长，压制价格上行。")),
        )
        for prefix, row in cases:
            with self.subTest(prefix=prefix, row=row):
                projected = project_page_extraction({"views": [row]}, page(1, prefix + row["quote"]), SHA)
                self.assertIn(DIAGNOSTIC, projected["views"][0]["diagnostics"])

    def test_inventory_view_records_only_physical_change_when_price_is_unstated(self):
        quote = "预计下周碳酸锂库存仍将增加。"
        row = driver(
            quote, quote, topic_slot="inventory", direction="up", metric_direction="loose_or_build",
            price_direction=None, price_implication="unknown",
        )
        result = project_page_extraction({"views": [row]}, page(1, quote), SHA)["views"][0]
        self.assertEqual(result["diagnostics"], [])
        self.assertEqual(result["metric_direction"], "loose_or_build")
        self.assertEqual(result["price_implication"], "unknown")
        self.assertIsNone(result["price_direction"])
        self.assertNotIn("code_repairs", result)

    def test_replay_uses_bundle_version_and_preserves_the_bundle_on_disk(self):
        row = driver()
        with tempfile.TemporaryDirectory(dir=ROOT / "tmp") as temp:
            directory = Path(temp)
            stage = directory / "stages" / "p1-text"
            stage.mkdir(parents=True)
            write_json(stage / "receipt.json", {"status": "returned", "response": {"views": [row]}})
            write_json(directory / "route.json", {
                "page_tasks": [{"page_number": 1, "blocks": page(1, row["quote"])["blocks"]}],
            })
            bundle_path = directory / "bundle.json"
            old_bundle = {
                "version": TEXT_VIEWS_VERSION.partition("+")[0], "pdf_sha256": SHA,
                "admission_mode": "partial_item_level_text_views_only_no_review",
            }
            write_json(bundle_path, old_bundle)
            before = bundle_path.read_bytes()
            legacy = reproject_bundle_dir(directory)
            self.assertEqual(legacy["views"][0]["diagnostics"], [DIAGNOSTIC])
            self.assertNotIn("view_repair_version", legacy)
            self.assertEqual(before, bundle_path.read_bytes())
            write_json(bundle_path, {**old_bundle, "view_repair_version": NON_PRICE_DIRECTION_REPAIR_VERSION})
            current = reproject_bundle_dir(directory)
            self.assertEqual(current["views"][0]["item_id"], legacy["views"][0]["item_id"])
            self.assertEqual(current["views"][0]["diagnostics"], [])
            self.assertEqual(current["views"][0]["review_status"], "code_validated")
            write_json(bundle_path, {**old_bundle, "view_repair_version": "unrecognized"})
            with self.assertRaisesRegex(ValueError, "Unsupported view repair version"):
                reproject_bundle_dir(directory)
