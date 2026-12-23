"""Unit, contract-validation, checkpoint-resume, and provenance tests for Luna micro-patcher & review drainer."""
from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest

from agent import models
from agent.luna_backlog_patcher import (
    DEFAULT_FLUSH_EVERY_BATCHES,
    DEFAULT_MAX_RETRIES,
    MAX_CONCURRENCY,
    MAX_TRANSPORT_RETRIES,
    PATCH_PROMPT_VERSION,
    PATCH_VERSION_SUFFIX,
    CheckpointStore,
    apply_successor_bundle_cas,
    build_batch_prompt,
    build_minimal_patch_item,
    build_patched_successor_bundle,
    clip_bound_block_text,
    compute_run_id,
    invoke_structured_batch,
    load_parent_bundle,
    micro_patch_schema,
    run_patcher,
    validate_patched_view,
)
from agent.luna_review_drainer import (
    CLEARABLE_REVIEW_HOLD_DIAGNOSTICS,
    REVIEW_DRAIN_VERSION_SUFFIX,
    REVIEW_PROMPT_VERSION,
    build_review_batch_prompt,
    build_review_context_item,
    build_reviewed_successor_bundle,
    is_independent_model_pair,
    model_family,
    resolve_review_outcome,
    review_drain_schema,
    run_review_drainer,
)
from agent.paths import ROOT, relative, write_json
from agent.price_read_protection import (
    PHYSICAL_ONLY,
    PRODUCT_SENTIMENT_PENDING,
    price_evidence_hold,
)
from agent.rust_transport import _split_instructions_and_input


def _make_view(
    item_id: str,
    *,
    quote: str = "供需偏紧，支撑铜价偏强运行。",
    matched_text: str | None = None,
    target_product: str = "铜",
    subject: str = "铜供需",
    topic_slot: str = "supply",
    stance_type: str = "fundamental_driver",
    metric_direction: str = "tight_or_draw",
    price_direction: str | None = "up",
    price_implication: str = "bullish",
    condition_text: str | None = None,
    strategy_action: str = "none",
    diagnostics: list[str] | None = None,
    review_status: str = "needs_code_repair",
    review_reason: str | None = None,
    run_id: str = "v2-parentrun0000000000000000000001",
    pdf_sha256: str = "a" * 64,
    bundle_path: str | None = None,
    extractor_model: str = "gpt-6-luna",
) -> dict:
    block_text = matched_text if matched_text is not None else quote
    return {
        "run_id": run_id,
        "item_id": item_id,
        "item_type": "view",
        "pdf_sha256": pdf_sha256,
        "page_number": 2,
        "kind": "forecast",
        "target_product": target_product,
        "stance_type": stance_type,
        "subject": subject,
        "contract": None,
        "topic_slot": topic_slot,
        "metric_direction": metric_direction,
        "price_implication": price_implication,
        "conviction": "moderate",
        "strategy_action": strategy_action,
        "entry_zone": None,
        "stop_loss": None,
        "target_zone": None,
        "long_leg": None,
        "short_leg": None,
        "direction": "up",
        "price_direction": price_direction,
        "price_level": "unknown",
        "horizon_bucket": "short_term",
        "horizon_text": "短期",
        "horizon_start": None,
        "horizon_end": None,
        "condition_text": condition_text,
        "driver_tags": ["供需偏紧"],
        "assertion_role": "forecast_or_view",
        "attribution_kind": "author",
        "attribution_name": None,
        "statement": "供需偏紧支撑铜价偏强",
        "quote": quote,
        "template_statement": "【短期 · 基本面驱动 · 偏多】铜：供需偏紧支撑铜价偏强",
        "evidence": {
            "source_kind": "native_block",
            "page_number": 2,
            "block_ids": ["p2-b3"],
            "bboxes": [[0.1, 0.2, 0.9, 0.3]],
            "matched_text": block_text,
        },
        "diagnostics": (
            list(diagnostics)
            if diagnostics is not None
            else ["non_price_topic_cannot_assert_price_direction"]
        ),
        "review_status": review_status,
        "review_reason": review_reason,
        "bundle_path": bundle_path,
        "extractor_model": extractor_model,
    }


def _make_bundle(views: list[dict], *, pdf_sha256: str = "a" * 64, model: str = "gpt-6-luna") -> dict:
    clean_views = []
    for v in views:
        copy = {k: val for k, val in v.items() if k not in {"run_id", "pdf_sha256", "bundle_path", "extractor_model"}}
        clean_views.append(copy)
    repair_needed = [v for v in clean_views if v["review_status"] == "needs_code_repair"]
    bundle = {
        "version": "luna-digest-v2.6-text-views-runner",
        "model": model,
        "pdf_sha256": pdf_sha256,
        "pdf_path": "商品期货研报/test/sample.pdf",
        "page_count": 4,
        "skipped_pages": [],
        "admission_mode": "partial_item_level_text_views_only_no_review",
        "facts": [],
        "views": clean_views,
        "repair_needed": repair_needed,
        "visual_gaps": [],
        "review_omissions": [],
        "stage_failures": [],
        "counts": {
            "facts_total": 0,
            "facts_verified": 0,
            "facts_code_validated": 0,
            "views_total": len(clean_views),
            "views_verified": sum(1 for v in clean_views if v["review_status"] == "verified"),
            "views_code_validated": sum(1 for v in clean_views if v["review_status"] == "code_validated"),
            "repair_needed": len(repair_needed),
        },
        "usage": {
            "calls": 2,
            "input_tokens": 5000,
            "cached_input_tokens": 1000,
            "output_tokens": 800,
            "reasoning_output_tokens": 100,
        },
    }
    return bundle


class _FakeDigestStore:
    """In-memory mock of DigestV2Store for CAS publication tests (zero PG writes)."""

    def __init__(self, latest_by_sha: dict[str, str]):
        self.latest_by_sha = dict(latest_by_sha)
        self.imported: list[Path] = []

    @contextmanager
    def session(self):
        store = self

        class _Cursor:
            def __init__(self, row):
                self._row = row

            def fetchone(self):
                return self._row

        class _Conn:
            def execute(self, sql, params=None):
                sha = params[0]
                rid = store.latest_by_sha.get(sha)
                return _Cursor({"run_id": rid} if rid is not None else None)

        yield _Conn()

    def import_bundle(self, bundle_path, *, dry_run=False, defer_scale_sync=False):
        path = Path(bundle_path)
        self.imported.append(path)
        bundle = json.loads(path.read_text(encoding="utf-8"))
        rid = compute_run_id(bundle)
        self.latest_by_sha[bundle["pdf_sha256"]] = rid
        return {"run_id": rid, "pdf_sha256": bundle["pdf_sha256"], "dry_run": dry_run}


class LunaBacklogPatcherTests(unittest.TestCase):
    def test_strict_schemas_and_prompt_cache_split(self) -> None:
        patch_schema = micro_patch_schema(max_items=12)
        rev_schema = review_drain_schema(max_items=12)
        models._strict_schema(patch_schema)
        models._strict_schema(rev_schema)

        item = build_minimal_patch_item(_make_view("v2-view-2-aaa"))
        prompt = build_batch_prompt([item])
        instructions, dynamic_input, cache_key = _split_instructions_and_input(
            prompt, None, patch_schema, "luna_micro_patch"
        )
        self.assertIn("bounded field-level semantic repair", instructions)
        self.assertEqual(json.loads(dynamic_input), {"items": [item]})
        self.assertTrue(cache_key.startswith("luna-"))

        rev_item = build_review_context_item(_make_view("v2-view-2-aaa", review_status="review_required"))
        rev_prompt = build_review_batch_prompt([rev_item])
        rev_instr, rev_dyn, rev_key = _split_instructions_and_input(
            rev_prompt, None, rev_schema, "luna_review_drain"
        )
        self.assertIn("SEPARATE-CONTEXT semantic review", rev_instr)
        self.assertEqual(json.loads(rev_dyn), {"items": [rev_item]})
        self.assertNotEqual(cache_key, rev_key)

    def test_minimal_patch_payload_compactness_and_clipping(self) -> None:
        huge_block = ("无关前文" * 300) + "供需偏紧，支撑铜价偏强运行。" + ("无关后文" * 300)
        row = _make_view("v2-view-2-big", matched_text=huge_block, condition_text="若旺季需求兑现")
        minimal = build_minimal_patch_item(row, max_block_chars=120)

        self.assertEqual(
            set(minimal.keys()),
            {"item_id", "target_product", "subject", "quote", "bound_block_text", "current_fields", "diagnostics"},
        )
        self.assertEqual(
            set(minimal["current_fields"].keys()),
            {"topic_slot", "stance_type", "metric_direction", "price_direction", "price_implication", "condition_text"},
        )
        self.assertIn("供需偏紧，支撑铜价偏强运行。", minimal["bound_block_text"])
        self.assertLessEqual(len(minimal["bound_block_text"]), 124)
        self.assertNotIn("pdf_path", minimal)
        self.assertNotIn("evidence", minimal)
        self.assertNotIn("statement", minimal)
        self.assertEqual(clip_bound_block_text("短句", "短句", max_chars=100), "短句")

    def test_valid_patches_and_untouched_field_preservation(self) -> None:
        # 1) Compound price-driver sentence promoted to price_outlook with lexical support.
        v1 = _make_view(
            "v2-view-2-compound",
            quote="供需偏紧，支撑铜价偏强运行。",
            topic_slot="supply",
            stance_type="fundamental_driver",
            metric_direction="tight_or_draw",
            price_direction="up",
            price_implication="bullish",
            condition_text="若矿端扰动持续",
        )
        p1 = {
            "item_id": "v2-view-2-compound",
            "decision": "patch",
            "topic_slot": "price",
            "stance_type": "price_outlook",
            "metric_direction": "tight_or_draw",
            "price_direction": "up",
            "price_implication": "bullish",
            "rationale_code": "promote_compound_price_outlook",
        }
        patched1, errs1 = validate_patched_view(v1, p1)
        self.assertEqual(errs1, [])
        self.assertIsNotNone(patched1)
        self.assertEqual(patched1["topic_slot"], "price")
        self.assertEqual(patched1["stance_type"], "price_outlook")
        self.assertEqual(patched1["price_direction"], "up")
        # Untouched fields preserved verbatim.
        self.assertEqual(patched1["condition_text"], "若矿端扰动持续")
        self.assertEqual(patched1["quote"], v1["quote"])
        self.assertEqual(patched1["evidence"], v1["evidence"])
        self.assertIn("价格判断", patched1["template_statement"])

        # 2) Pure physical driver clearing price_direction to None.
        v2 = _make_view(
            "v2-view-2-phys",
            quote="涤纶短纤供应增长显著，整体供需格局偏向宽松。",
            target_product="短纤",
            topic_slot="supply",
            stance_type="fundamental_driver",
            metric_direction="loose_or_build",
            price_direction="down",
            price_implication="bearish",
        )
        p2 = {
            "item_id": "v2-view-2-phys",
            "decision": "patch",
            "topic_slot": "supply",
            "stance_type": "fundamental_driver",
            "metric_direction": "loose_or_build",
            "price_direction": None,
            "price_implication": "unknown",
            "rationale_code": "clear_non_price_direction",
        }
        patched2, errs2 = validate_patched_view(v2, p2)
        self.assertEqual(errs2, [])
        self.assertIsNotNone(patched2)
        self.assertIsNone(patched2["price_direction"])
        self.assertEqual(patched2["price_implication"], "unknown")

        # 3) Negated momentum fixed from up/bullish -> range/range.
        v3 = _make_view(
            "v2-view-2-neg",
            quote="沪镍上涨动力不足，短期以区间震荡为主。",
            target_product="镍",
            topic_slot="price",
            stance_type="price_outlook",
            metric_direction="up",
            price_direction="up",
            price_implication="bullish",
            diagnostics=["negated_direction_contradicts_quote"],
        )
        p3 = {
            "item_id": "v2-view-2-neg",
            "decision": "patch",
            "topic_slot": "price",
            "stance_type": "price_outlook",
            "metric_direction": "range",
            "price_direction": "range",
            "price_implication": "range",
            "rationale_code": "fix_negated_direction",
        }
        patched3, errs3 = validate_patched_view(v3, p3)
        self.assertEqual(errs3, [])
        self.assertEqual(patched3["price_direction"], "range")

        # 4) Center-of-gravity / valuation phrasing ("重心下移") supports price_outlook/down.
        v4 = _make_view(
            "v2-view-2-gravity",
            quote="整体来看，原油供给过剩带来的重心下移仍是交易主线",
            target_product="原油",
            topic_slot="supply",
            stance_type="fundamental_driver",
            metric_direction="loose_or_build",
            price_direction="down",
            price_implication="bearish",
        )
        p4 = {
            "item_id": "v2-view-2-gravity",
            "decision": "patch",
            "topic_slot": "price",
            "stance_type": "price_outlook",
            "metric_direction": "loose_or_build",
            "price_direction": "down",
            "price_implication": "bearish",
            "rationale_code": "promote_compound_price_outlook",
        }
        patched4, errs4 = validate_patched_view(v4, p4)
        self.assertEqual(errs4, [])
        self.assertIsNotNone(patched4)
        self.assertEqual(patched4["topic_slot"], "price")
        self.assertEqual(patched4["price_direction"], "down")

    def test_guard_rejects_invalid_luna_patches(self) -> None:
        base = _make_view("v2-view-2-guard", condition_text="若库存继续下降")

        # 1) Non-price topic with concrete price_direction MUST be rejected!
        res, errs = validate_patched_view(
            base,
            {
                "item_id": "v2-view-2-guard",
                "decision": "patch",
                "topic_slot": "supply",
                "stance_type": "fundamental_driver",
                "metric_direction": "tight_or_draw",
                "price_direction": "up",
                "price_implication": "bullish",
                "rationale_code": "other",
            },
        )
        self.assertIsNone(res)
        self.assertIn("non_price_topic_cannot_assert_price_direction", errs)

        # 2) Non-price topic with price_direction="unknown" (not None) MUST be rejected!
        res, errs = validate_patched_view(
            base,
            {
                "item_id": "v2-view-2-guard",
                "decision": "patch",
                "topic_slot": "inventory",
                "stance_type": "fundamental_driver",
                "metric_direction": "tight_or_draw",
                "price_direction": "unknown",
                "price_implication": "bullish",
                "rationale_code": "clear_non_price_direction",
            },
        )
        self.assertIsNone(res)
        self.assertIn("non_price_topic_requires_null_price_direction", errs)

        # 3) Invented price_direction on a pure physical quote (even if neighboring block mentions price!).
        phys = _make_view(
            "v2-view-2-invent",
            quote="沿海油厂缺籽停机现象短期难解，菜油库存可能进一步下降。",
            matched_text="另一品种豆粕期货价格偏强运行。沿海油厂缺籽停机现象短期难解，菜油库存可能进一步下降。",
            target_product="菜油",
            topic_slot="inventory",
            metric_direction="tight_or_draw",
            price_direction="down",
            price_implication="bullish",
        )
        res, errs = validate_patched_view(
            phys,
            {
                "item_id": "v2-view-2-invent",
                "decision": "patch",
                "topic_slot": "price",
                "stance_type": "price_outlook",
                "metric_direction": "tight_or_draw",
                "price_direction": "up",
                "price_implication": "bullish",
                "rationale_code": "promote_compound_price_outlook",
            },
        )
        self.assertIsNone(res)
        self.assertIn("invented_price_direction_without_lexical_support", errs)

        # 4) Contradictory price_implication vs price_direction.
        res, errs = validate_patched_view(
            base,
            {
                "item_id": "v2-view-2-guard",
                "decision": "patch",
                "topic_slot": "price",
                "stance_type": "price_outlook",
                "metric_direction": "tight_or_draw",
                "price_direction": "down",
                "price_implication": "bullish",
                "rationale_code": "other",
            },
        )
        self.assertIsNone(res)
        self.assertIn("price_implication_contradicts_price_direction", errs)

        # 5) Supply/inventory polarity contradiction without reversal cue.
        res, errs = validate_patched_view(
            base,
            {
                "item_id": "v2-view-2-guard",
                "decision": "patch",
                "topic_slot": "inventory",
                "stance_type": "fundamental_driver",
                "metric_direction": "tight_or_draw",
                "price_direction": None,
                "price_implication": "bearish",
                "rationale_code": "fix_supply_inventory_polarity",
            },
        )
        self.assertIsNone(res)
        self.assertIn("supply_inventory_polarity_contradiction", errs)

        # 6) Negated direction still contradicting quote.
        neg = _make_view(
            "v2-view-2-neg2",
            quote="沪铜上涨动力不足，关注下方支撑。",
            topic_slot="price",
            stance_type="price_outlook",
            metric_direction="up",
            price_direction="up",
            price_implication="bullish",
            diagnostics=["negated_direction_contradicts_quote"],
        )
        res, errs = validate_patched_view(
            neg,
            {
                "item_id": "v2-view-2-neg2",
                "decision": "patch",
                "topic_slot": "price",
                "stance_type": "price_outlook",
                "metric_direction": "flat",
                "price_direction": "up",
                "price_implication": "bullish",
                "rationale_code": "fix_negated_direction",
            },
        )
        self.assertIsNone(res)
        self.assertIn("negated_direction_contradicts_quote", errs)

        # 7) Silent clearing of condition_text MUST be rejected!
        res, errs = validate_patched_view(
            base,
            {
                "item_id": "v2-view-2-guard",
                "decision": "patch",
                "topic_slot": "supply",
                "stance_type": "fundamental_driver",
                "metric_direction": "tight_or_draw",
                "price_direction": None,
                "price_implication": "bullish",
                "condition_text": None,
                "rationale_code": "clear_non_price_direction",
            },
        )
        self.assertIsNone(res)
        self.assertIn("condition_text_must_not_be_cleared", errs)

        # 8) Switching to trading_strategy with strategy_action="none" rejected.
        res, errs = validate_patched_view(
            base,
            {
                "item_id": "v2-view-2-guard",
                "decision": "patch",
                "topic_slot": "price",
                "stance_type": "trading_strategy",
                "metric_direction": "tight_or_draw",
                "price_direction": "up",
                "price_implication": "bullish",
                "rationale_code": "other",
            },
        )
        self.assertIsNone(res)
        self.assertIn("trading_strategy_missing_action", errs)

        # 9) Counterexample: vague "跟随油价波动" must NOT be promoted to price_direction="range".
        fluct = _make_view(
            "v2-view-2-fluct",
            quote="燃料油价格将跟随油价波动",
            target_product="燃料油",
            topic_slot="cost_profit",
            stance_type="fundamental_driver",
            metric_direction="unknown",
            price_direction="range",
            price_implication="unknown",
        )
        res, errs = validate_patched_view(
            fluct,
            {
                "item_id": "v2-view-2-fluct",
                "decision": "patch",
                "topic_slot": "price",
                "stance_type": "price_outlook",
                "metric_direction": "unknown",
                "price_direction": "range",
                "price_implication": "range",
                "rationale_code": "promote_compound_price_outlook",
            },
        )
        self.assertIsNone(res)
        self.assertIn("invented_price_direction_without_lexical_support", errs)

        # 10) Tightened guard (#82): topic_slot="price" with bullish/bearish implication cannot clear price_direction to None/"unknown".
        spot_up = _make_view(
            "v2-view-2-spotup",
            quote="短期来看，下游备货持续、基层惜售心理较强支撑南北港现货价格再度上涨",
            target_product="玉米",
            topic_slot="demand",
            stance_type="fundamental_driver",
            metric_direction="up",
            price_direction="up",
            price_implication="bullish",
        )
        for bad_pd in (None, "unknown"):
            res, errs = validate_patched_view(
                spot_up,
                {
                    "item_id": "v2-view-2-spotup",
                    "decision": "patch",
                    "topic_slot": "price",
                    "stance_type": "price_outlook",
                    "metric_direction": "up",
                    "price_direction": bad_pd,
                    "price_implication": "bullish",
                    "rationale_code": "promote_compound_price_outlook",
                },
            )
            self.assertIsNone(res)
            self.assertIn("price_topic_missing_price_direction", errs)

        # Counterpart: bearish price_topic with price_direction=None also rejected; consistent price_direction="up" passes.
        res, errs = validate_patched_view(
            spot_up,
            {
                "item_id": "v2-view-2-spotup",
                "decision": "patch",
                "topic_slot": "price",
                "stance_type": "price_outlook",
                "metric_direction": "down",
                "price_direction": None,
                "price_implication": "bearish",
                "rationale_code": "promote_compound_price_outlook",
            },
        )
        self.assertIsNone(res)
        self.assertIn("price_topic_missing_price_direction", errs)

        ok_spot, ok_errs = validate_patched_view(
            spot_up,
            {
                "item_id": "v2-view-2-spotup",
                "decision": "patch",
                "topic_slot": "price",
                "stance_type": "price_outlook",
                "metric_direction": "up",
                "price_direction": "up",
                "price_implication": "bullish",
                "rationale_code": "promote_compound_price_outlook",
            },
        )
        self.assertEqual(ok_errs, [])
        self.assertIsNotNone(ok_spot)
        self.assertEqual(ok_spot["topic_slot"], "price")
        self.assertEqual(ok_spot["price_direction"], "up")

    def test_micro_batching_checkpoint_resume_and_budget_caps(self) -> None:
        candidates = [_make_view(f"v2-view-2-item{i:02d}") for i in range(25)]
        calls: list[list[str]] = []

        def fake_transport(prompt, schema, model, **kwargs):
            _, dyn, _ = _split_instructions_and_input(prompt, None, schema, "patch")
            items = json.loads(dyn)["items"]
            ids = [it["item_id"] for it in items]
            calls.append(ids)
            patches = []
            for it in items:
                iid = it["item_id"]
                if iid.endswith("03"):
                    # Invalid patch: non-price topic asserting price_direction -> guard rejects!
                    patches.append(
                        {
                            "item_id": iid,
                            "decision": "patch",
                            "topic_slot": "supply",
                            "stance_type": "fundamental_driver",
                            "metric_direction": "tight_or_draw",
                            "price_direction": "up",
                            "price_implication": "bullish",
                            "rationale_code": "other",
                        }
                    )
                elif iid.endswith("04"):
                    patches.append(
                        {
                            "item_id": iid,
                            "decision": "defer",
                            "topic_slot": "supply",
                            "stance_type": "fundamental_driver",
                            "metric_direction": "tight_or_draw",
                            "price_direction": None,
                            "price_implication": "unknown",
                            "rationale_code": "ambiguous_or_insufficient_context",
                        }
                    )
                else:
                    patches.append(
                        {
                            "item_id": iid,
                            "decision": "patch",
                            "topic_slot": "supply",
                            "stance_type": "fundamental_driver",
                            "metric_direction": "tight_or_draw",
                            "price_direction": None,
                            "price_implication": "bullish",
                            "rationale_code": "clear_non_price_direction",
                        }
                    )
            return (
                {"patches": patches},
                {
                    "returned_model": model,
                    "usage": {
                        "input_tokens": 100 * len(ids),
                        "cached_input_tokens": 20 * len(ids),
                        "output_tokens": 30 * len(ids),
                        "reasoning_output_tokens": 10,
                    },
                },
            )

        with tempfile.TemporaryDirectory(dir=ROOT / "tmp") as td:
            ckpt = Path(td) / "ckpt.jsonl"
            bundles = Path(td) / "bundles"

            # First run capped at max_calls=1 with batch_size=12 -> processes 12 items in 1 call.
            r1 = run_patcher(
                candidates,
                checkpoint_path=ckpt,
                bundles_dir=bundles,
                batch_size=12,
                max_calls=1,
                apply_changes=False,
                transport=fake_transport,
            )
            self.assertEqual(len(calls), 1)
            self.assertEqual(len(calls[0]), 12)
            self.assertEqual(r1["counts"]["model_calls"], 1)
            self.assertEqual(r1["counts"]["patched"], 10)
            self.assertEqual(r1["counts"]["patch_rejected_by_guard"], 1)
            self.assertEqual(r1["counts"]["deferred"], 1)
            self.assertEqual(r1["counts"]["stopped_by_max_calls"], 1)
            self.assertEqual(r1["usage"]["input_tokens"], 1200)

            # Second run resumes same checkpoint -> processes remaining 13 items in 2 calls (12 + 1), ZERO duplicates!
            r2 = run_patcher(
                candidates,
                checkpoint_path=ckpt,
                bundles_dir=bundles,
                batch_size=12,
                max_calls=10,
                apply_changes=False,
                transport=fake_transport,
            )
            self.assertEqual(len(calls), 3)
            self.assertEqual([len(c) for c in calls], [12, 12, 1])
            seen_ids = [iid for batch in calls for iid in batch]
            self.assertEqual(len(seen_ids), 25)
            self.assertEqual(len(set(seen_ids)), 25)
            self.assertEqual(r2["counts"]["skipped_checkpoint"], 12)
            self.assertEqual(r2["counts"]["model_calls"], 2)
            self.assertEqual(r2["counts"]["patched"], 13)

            # Third run with same checkpoint makes ZERO model calls!
            r3 = run_patcher(
                candidates,
                checkpoint_path=ckpt,
                bundles_dir=bundles,
                batch_size=12,
                apply_changes=False,
                transport=fake_transport,
            )
            self.assertEqual(len(calls), 3)
            self.assertEqual(r3["counts"]["skipped_checkpoint"], 25)
            self.assertEqual(r3["counts"].get("model_calls", 0), 0)

    def test_versioned_admission_modes_and_cas_safety(self) -> None:
        with tempfile.TemporaryDirectory(dir=ROOT / "tmp") as td:
            td_path = Path(td)
            v_fix = _make_view("v2-view-2-fix", quote="供需偏紧，支撑铜价偏强运行。")
            v_untouched = _make_view(
                "v2-view-2-keep",
                quote="库存维持低位",
                topic_slot="inventory",
                price_direction=None,
                price_implication="unknown",
                diagnostics=[],
                review_status="code_validated",
            )
            parent_bundle = _make_bundle([v_fix, v_untouched])
            parent_run_id = compute_run_id(parent_bundle)
            parent_path = td_path / "parent" / "bundle.json"
            write_json(parent_path, parent_bundle)
            rel_parent = relative(parent_path)

            patch_entry = {
                "model": "gpt-6-luna",
                "proposed_patch": {
                    "item_id": "v2-view-2-fix",
                    "decision": "patch",
                    "topic_slot": "supply",
                    "stance_type": "fundamental_driver",
                    "metric_direction": "tight_or_draw",
                    "price_direction": None,
                    "price_implication": "bullish",
                    "rationale_code": "clear_non_price_direction",
                },
            }

            # Default admission -> review_required.
            succ_rev = build_patched_successor_bundle(
                parent_bundle,
                parent_path,
                parent_run_id,
                {"v2-view-2-fix": patch_entry},
                admit_code_validated=False,
                patch_usage={"calls": 1, "input_tokens": 200, "output_tokens": 50},
            )
            self.assertIn(f"+{PATCH_VERSION_SUFFIX}.", succ_rev["version"])
            self.assertNotEqual(compute_run_id(succ_rev), parent_run_id)
            by_id = {v["item_id"]: v for v in succ_rev["views"]}
            self.assertEqual(by_id["v2-view-2-fix"]["review_status"], "review_required")
            self.assertEqual(by_id["v2-view-2-fix"]["diagnostics"], [])
            self.assertIsNone(by_id["v2-view-2-fix"]["price_direction"])
            self.assertEqual(by_id["v2-view-2-keep"]["review_status"], "code_validated")
            self.assertEqual(succ_rev["usage"]["source_extraction_usage"], parent_bundle["usage"])
            self.assertEqual(succ_rev["luna_micro_patch_projection"]["prompt_version"], PATCH_PROMPT_VERSION)

            # --admit-code-validated -> code_validated.
            succ_cv = build_patched_successor_bundle(
                parent_bundle,
                parent_path,
                parent_run_id,
                {"v2-view-2-fix": patch_entry},
                admit_code_validated=True,
            )
            by_id_cv = {v["item_id"]: v for v in succ_cv["views"]}
            self.assertEqual(by_id_cv["v2-view-2-fix"]["review_status"], "code_validated")
            self.assertEqual(succ_cv["counts"]["views_code_validated"], 2)
            self.assertEqual(succ_cv["counts"]["repair_needed"], 0)

            # CAS publication tests:
            fake_store = _FakeDigestStore({parent_bundle["pdf_sha256"]: parent_run_id})
            bundles_dir = td_path / "published"
            lock_dir = td_path / "locks"

            # 1) Normal publish succeeds.
            out1 = apply_successor_bundle_cas(
                succ_cv, parent_run_id=parent_run_id, bundles_dir=bundles_dir, digest_store=fake_store, lock_dir=lock_dir
            )
            self.assertEqual(out1["status"], "published")
            self.assertEqual(len(fake_store.imported), 1)

            # 2) Repeat publish is idempotent (`already_published`), no duplicate import!
            out2 = apply_successor_bundle_cas(
                succ_cv, parent_run_id=parent_run_id, bundles_dir=bundles_dir, digest_store=fake_store, lock_dir=lock_dir
            )
            self.assertEqual(out2["status"], "already_published")
            self.assertEqual(len(fake_store.imported), 1)

            # 3) Parent superseded by another run -> skipped cleanly (`parent_superseded`)!
            fake_store.latest_by_sha[parent_bundle["pdf_sha256"]] = "v2-newer-concurrent-run"
            out3 = apply_successor_bundle_cas(
                succ_rev, parent_run_id=parent_run_id, bundles_dir=bundles_dir, digest_store=fake_store, lock_dir=lock_dir
            )
            self.assertEqual(out3["status"], "parent_superseded")
            self.assertEqual(len(fake_store.imported), 1)

            # Ensure parent bundle on disk remained untouched!
            self.assertEqual(json.loads(parent_path.read_text(encoding="utf-8")), parent_bundle)
            self.assertTrue(rel_parent.endswith("bundle.json"))

    def test_transport_retry_and_max_items_and_missing_ids(self) -> None:
        candidates = [_make_view(f"v2-view-2-r{i}") for i in range(6)]
        attempt_counter = {"n": 0}

        def flaky_transport(prompt, schema, model, **kwargs):
            attempt_counter["n"] += 1
            if attempt_counter["n"] == 1:
                err = RuntimeError("Synthesis timed out [timeout; exit=None]")
                err.diagnostic = {"category": "timeout", "http_statuses": [], "error_codes": ["timeout"]}
                raise err
            _, dyn, _ = _split_instructions_and_input(prompt, None, schema, "patch")
            items = json.loads(dyn)["items"]
            # Deliberately omit the last item_id to verify missing-response handling.
            patches = [
                {
                    "item_id": it["item_id"],
                    "decision": "patch",
                    "topic_slot": "supply",
                    "stance_type": "fundamental_driver",
                    "metric_direction": "tight_or_draw",
                    "price_direction": None,
                    "price_implication": "bullish",
                    "rationale_code": "clear_non_price_direction",
                }
                for it in items[:-1]
            ]
            return {"patches": patches}, {"returned_model": model, "usage": {"input_tokens": 50, "output_tokens": 20}}

        with tempfile.TemporaryDirectory(dir=ROOT / "tmp") as td:
            ckpt = Path(td) / "retry_ckpt.jsonl"
            res = run_patcher(
                candidates,
                checkpoint_path=ckpt,
                bundles_dir=Path(td) / "b",
                batch_size=4,
                max_items=3,
                max_transport_retries=1,
                apply_changes=False,
                transport=flaky_transport,
            )
            self.assertEqual(res["counts"]["selected"], 3)
            self.assertEqual(res["counts"]["model_calls"], 2)  # 1 timeout + 1 retry
            self.assertEqual(res["counts"]["patched"], 2)
            self.assertEqual(res["counts"]["patch_rejected_by_guard"], 1)
            loaded = CheckpointStore(ckpt)
            self.assertEqual(loaded.records[(candidates[2]["run_id"], candidates[2]["item_id"])]["rejection_reasons"], ["missing_patch_response"])

    def test_non_retryable_failure_recorded_and_retried_when_requested(self) -> None:
        candidates = [_make_view("v2-view-2-fail1")]
        calls = {"n": 0}

        def fail_once_non_retryable(prompt, schema, model, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                err = RuntimeError("schema_rejected")
                err.diagnostic = {"category": "schema_rejected", "http_statuses": [400], "error_codes": ["invalid_json_schema"]}
                raise err
            return (
                {
                    "patches": [
                        {
                            "item_id": "v2-view-2-fail1",
                            "decision": "patch",
                            "topic_slot": "supply",
                            "stance_type": "fundamental_driver",
                            "metric_direction": "tight_or_draw",
                            "price_direction": None,
                            "price_implication": "bullish",
                            "rationale_code": "clear_non_price_direction",
                        }
                    ]
                },
                {"returned_model": model, "usage": {"input_tokens": 40, "output_tokens": 15}},
            )

        with tempfile.TemporaryDirectory(dir=ROOT / "tmp") as td:
            ckpt = Path(td) / "fail_ckpt.jsonl"
            r1 = run_patcher(
                candidates,
                checkpoint_path=ckpt,
                bundles_dir=Path(td) / "b",
                max_transport_retries=2,
                apply_changes=False,
                transport=fail_once_non_retryable,
            )
            self.assertEqual(calls["n"], 1)  # non-retryable did not retry
            self.assertEqual(r1["counts"]["transport_failed"], 1)

            # Default resume skips failed; retry_failed=True retries it cleanly.
            r2 = run_patcher(
                candidates,
                checkpoint_path=ckpt,
                bundles_dir=Path(td) / "b",
                retry_failed=False,
                apply_changes=False,
                transport=fail_once_non_retryable,
            )
            self.assertEqual(calls["n"], 1)
            self.assertEqual(r2["counts"]["skipped_checkpoint"], 1)

            r3 = run_patcher(
                candidates,
                checkpoint_path=ckpt,
                bundles_dir=Path(td) / "b",
                retry_failed=True,
                apply_changes=False,
                transport=fail_once_non_retryable,
            )
            self.assertEqual(calls["n"], 2)
            self.assertEqual(r3["counts"]["patched"], 1)

    def test_compute_run_id_matches_digest_v2_store_when_available(self) -> None:
        try:
            from agent.luna_digest_v2_store import compute_run_id as store_compute_run_id
        except ModuleNotFoundError:
            self.skipTest("pymupdf not installed in bare python3")
        bundle = _make_bundle([_make_view("v2-view-2-parity")])
        self.assertEqual(compute_run_id(bundle), store_compute_run_id(bundle))

    def test_build_patched_bundle_refuses_to_clear_non_patchable_diagnostics(self) -> None:
        with tempfile.TemporaryDirectory(dir=ROOT / "tmp") as td:
            v_mixed = _make_view(
                "v2-view-2-mixed",
                quote="供需偏紧，支撑铜价偏强运行。",
                diagnostics=["non_price_topic_cannot_assert_price_direction", "quote_not_found_on_page"],
            )
            parent_bundle = _make_bundle([v_mixed])
            parent_run_id = compute_run_id(parent_bundle)
            parent_path = Path(td) / "bundle.json"
            write_json(parent_path, parent_bundle)
            patch_entry = {
                "model": "gpt-6-luna",
                "proposed_patch": {
                    "item_id": "v2-view-2-mixed",
                    "decision": "patch",
                    "topic_slot": "supply",
                    "stance_type": "fundamental_driver",
                    "metric_direction": "tight_or_draw",
                    "price_direction": None,
                    "price_implication": "bullish",
                    "rationale_code": "clear_non_price_direction",
                },
            }
            with self.assertRaisesRegex(ValueError, "non-patchable diagnostics"):
                build_patched_successor_bundle(
                    parent_bundle,
                    parent_path,
                    parent_run_id,
                    {"v2-view-2-mixed": patch_entry},
                )

    def test_concurrent_patcher_bounds_parallelism_and_serializes_writes(self) -> None:
        with tempfile.TemporaryDirectory(dir=ROOT / "tmp") as td:
            td_path = Path(td)
            main_tid = threading.get_ident()
            views = []
            parent_bundles = {}
            latest_by_sha = {}
            for r_idx in range(4):
                sha = f"{r_idx:064x}"
                v = _make_view(
                    f"v2-view-2-conc-{r_idx}",
                    quote="供需偏紧，支撑铜价偏强运行。",
                    pdf_sha256=sha,
                )
                b = _make_bundle([v], pdf_sha256=sha)
                rid = compute_run_id(b)
                bpath = td_path / f"parent_{r_idx}" / "bundle.json"
                write_json(bpath, b)
                rel_b = relative(bpath)
                views.append({**v, "run_id": rid, "bundle_path": rel_b})
                parent_bundles[sha] = b
                latest_by_sha[sha] = rid

            lock = threading.Lock()
            state = {"active": 0, "peak": 0, "calls": 0}
            barrier = threading.Barrier(2, timeout=2.0)

            def concurrent_transport(prompt, schema, model, **kwargs):
                _, dyn, _ = _split_instructions_and_input(prompt, None, schema, "patch")
                items = json.loads(dyn)["items"]
                with lock:
                    state["active"] += 1
                    state["peak"] = max(state["peak"], state["active"])
                    state["calls"] += 1
                try:
                    try:
                        barrier.wait()
                    except threading.BrokenBarrierError:
                        pass
                    time.sleep(0.02)
                    patches = [
                        {
                            "item_id": it["item_id"],
                            "decision": "patch",
                            "topic_slot": "supply",
                            "stance_type": "fundamental_driver",
                            "metric_direction": "tight_or_draw",
                            "price_direction": None,
                            "price_implication": "bullish",
                            "rationale_code": "clear_non_price_direction",
                        }
                        for it in items
                    ]
                    return (
                        {"patches": patches},
                        {"returned_model": model, "usage": {"input_tokens": 50, "output_tokens": 20}},
                    )
                finally:
                    with lock:
                        state["active"] -= 1

            write_threads: set[int] = set()
            orig_append = CheckpointStore.append

            def tracked_append(self_ckpt, rec):
                write_threads.add(threading.get_ident())
                return orig_append(self_ckpt, rec)

            class _MainThreadDigestStore(_FakeDigestStore):
                def import_bundle(self, bundle_path, *, dry_run=False, defer_scale_sync=False):
                    write_threads.add(threading.get_ident())
                    return super().import_bundle(bundle_path, dry_run=dry_run, defer_scale_sync=defer_scale_sync)

            fake_store = _MainThreadDigestStore(latest_by_sha)
            ckpt = td_path / "conc_patch.jsonl"

            CheckpointStore.append = tracked_append
            try:
                # Validation checks
                self.assertEqual(MAX_CONCURRENCY, 32)
                self.assertEqual(DEFAULT_MAX_RETRIES, 2)
                self.assertEqual(MAX_TRANSPORT_RETRIES, 3)
                self.assertEqual(DEFAULT_FLUSH_EVERY_BATCHES, 25)
                with self.assertRaises(ValueError):
                    run_patcher(views, checkpoint_path=ckpt, bundles_dir=td_path / "b", concurrency=0)
                with self.assertRaises(ValueError):
                    run_patcher(views, checkpoint_path=ckpt, bundles_dir=td_path / "b", concurrency=33)
                with self.assertRaises(ValueError):
                    run_patcher(views, checkpoint_path=ckpt, bundles_dir=td_path / "b", max_transport_retries=4)
                with self.assertRaises(ValueError):
                    run_patcher(views, checkpoint_path=ckpt, bundles_dir=td_path / "b", flush_every_batches=-1)
                with self.assertRaises(ValueError):
                    run_patcher(views, checkpoint_path=ckpt, bundles_dir=td_path / "b", concurrency=2, backend="codex")

                # Respect max_calls=2 under concurrency=3 (should execute exactly 2 batches concurrently).
                res1 = run_patcher(
                    views,
                    checkpoint_path=ckpt,
                    bundles_dir=td_path / "b",
                    batch_size=1,
                    concurrency=3,
                    max_calls=2,
                    admit_code_validated=True,
                    apply_changes=True,
                    transport=concurrent_transport,
                    digest_store=fake_store,
                    lock_dir=td_path / "locks",
                )
                self.assertEqual(res1["concurrency"], 3)
                self.assertGreaterEqual(state["peak"], 2)
                self.assertEqual(res1["counts"]["model_calls"], 2)
                self.assertEqual(res1["counts"]["patched"], 2)
                self.assertEqual(res1["counts"]["stopped_by_max_calls"], 1)
                self.assertEqual(res1["counts"]["reports_applied"], 2)
                self.assertEqual(write_threads, {main_tid})

                # Resume remaining 2 batches concurrently -> 0 duplicates, 2 more applied.
                res2 = run_patcher(
                    views,
                    checkpoint_path=ckpt,
                    bundles_dir=td_path / "b",
                    batch_size=1,
                    concurrency=3,
                    admit_code_validated=True,
                    apply_changes=True,
                    transport=concurrent_transport,
                    digest_store=fake_store,
                    lock_dir=td_path / "locks",
                )
                self.assertEqual(res2["counts"]["skipped_checkpoint"], 2)
                self.assertEqual(res2["counts"]["model_calls"], 2)
                self.assertEqual(res2["counts"]["patched"], 2)
                self.assertEqual(res2["counts"]["reports_applied"], 2)
                self.assertEqual(res2["counts"]["already_published"], 2)
                self.assertEqual(write_threads, {main_tid})
            finally:
                CheckpointStore.append = orig_append

    def test_retry_backoff_bounds_and_429_jitter(self) -> None:
        schema = micro_patch_schema(max_items=2)
        sleeps: list[float] = []
        attempts = {"n": 0}

        def flaky_429_transport(prompt, schema_arg, model, **kwargs):
            attempts["n"] += 1
            if attempts["n"] <= 2:
                err = RuntimeError("rate_limit_429")
                err.diagnostic = {
                    "category": "rate_or_quota_rejected",
                    "http_statuses": [429],
                    "error_codes": ["rate_limit_exceeded"],
                }
                raise err
            return {"patches": []}, {"returned_model": model, "usage": {"input_tokens": 10, "output_tokens": 5}}

        payload, _, count, _ = invoke_structured_batch(
            "test",
            schema,
            max_transport_retries=2,
            retry_backoff_seconds=0.5,
            sleep_fn=sleeps.append,
            transport=flaky_429_transport,
        )
        self.assertEqual(payload, {"patches": []})
        self.assertEqual(count, 3)
        self.assertEqual(len(sleeps), 2)
        self.assertGreater(sleeps[0], 0.5)
        self.assertGreater(sleeps[1], sleeps[0] * 0.8)
        self.assertLessEqual(sleeps[1], 12.0)

        with self.assertRaises(ValueError):
            invoke_structured_batch("test", schema, max_transport_retries=4, transport=flaky_429_transport)

    def test_incremental_flush_multi_view_atomicity_and_crash_resume(self) -> None:
        with tempfile.TemporaryDirectory(dir=ROOT / "tmp") as td:
            td_path = Path(td)
            # Report 0: 1 view (batch 0 -> ready at flush #1 after batch 1)
            # Report 1: 2 views spanning batch 0 and batch 2 -> MUST wait until batch 2 finishes!
            # Report 2: 1 view (batch 1 -> ready at flush #1 after batch 1)
            sha0, sha1, sha2 = "1" * 64, "2" * 64, "3" * 64
            v0 = _make_view("v2-view-2-f0", pdf_sha256=sha0)
            v1a = _make_view("v2-view-2-f1a", pdf_sha256=sha1)
            v1b = _make_view("v2-view-2-f1b", pdf_sha256=sha1)
            v2 = _make_view("v2-view-2-f2", pdf_sha256=sha2)

            b0 = _make_bundle([v0], pdf_sha256=sha0)
            b1 = _make_bundle([v1a, v1b], pdf_sha256=sha1)
            b2 = _make_bundle([v2], pdf_sha256=sha2)
            r0, r1, r2 = compute_run_id(b0), compute_run_id(b1), compute_run_id(b2)
            p0, p1, p2 = td_path / "p0/b.json", td_path / "p1/b.json", td_path / "p2/b.json"
            write_json(p0, b0)
            write_json(p1, b1)
            write_json(p2, b2)

            # Deliberately interleave v1a (batch 0) and v1b (batch 2) across batches of size 2:
            # batch 0 = [v0, v1a], batch 1 = [v2], batch 2 = [v1b] (using batch_size=1 so 4 batches: 0=v0, 1=v1a, 2=v2, 3=v1b)
            candidates = [
                {**v0, "run_id": r0, "bundle_path": relative(p0)},
                {**v1a, "run_id": r1, "bundle_path": relative(p1)},
                {**v2, "run_id": r2, "bundle_path": relative(p2)},
                {**v1b, "run_id": r1, "bundle_path": relative(p1)},
            ]

            flush_events: list[tuple[int, str]] = []
            call_count = {"n": 0}

            class _ObservingStore(_FakeDigestStore):
                def import_bundle(self, bundle_path, *, dry_run=False, defer_scale_sync=False):
                    res = super().import_bundle(bundle_path, dry_run=dry_run, defer_scale_sync=defer_scale_sync)
                    flush_events.append((call_count["n"], res["pdf_sha256"]))
                    return res

            def simple_patch_transport(prompt, schema, model, **kwargs):
                call_count["n"] += 1
                _, dyn, _ = _split_instructions_and_input(prompt, None, schema, "patch")
                items = json.loads(dyn)["items"]
                return (
                    {
                        "patches": [
                            {
                                "item_id": it["item_id"],
                                "decision": "patch",
                                "topic_slot": "supply",
                                "stance_type": "fundamental_driver",
                                "metric_direction": "tight_or_draw",
                                "price_direction": None,
                                "price_implication": "bullish",
                                "rationale_code": "clear_non_price_direction",
                            }
                            for it in items
                        ]
                    },
                    {"returned_model": model, "usage": {"input_tokens": 40, "output_tokens": 15}},
                )

            store = _ObservingStore({sha0: r0, sha1: r1, sha2: r2})
            ckpt = td_path / "flush_ckpt.jsonl"
            res = run_patcher(
                candidates,
                checkpoint_path=ckpt,
                bundles_dir=td_path / "bundles",
                batch_size=1,
                concurrency=1,
                flush_every_batches=2,
                admit_code_validated=True,
                apply_changes=True,
                transport=simple_patch_transport,
                digest_store=store,
                lock_dir=td_path / "locks",
            )
            # After batch 2 (call_count==2), sha0 flushed immediately; sha1 waited until batch 4!
            self.assertEqual(flush_events[0], (2, sha0))
            self.assertEqual(flush_events[1][0], 4)
            self.assertEqual({e[1] for e in flush_events[1:]}, {sha1, sha2})
            self.assertEqual(res["counts"]["reports_applied"], 3)
            self.assertEqual(res["counts"]["views_applied"], 4)
            self.assertEqual(res["counts"]["flushes_completed"], 2)
            # Verify sha1 successor applied BOTH v1a and v1b atomically in one bundle!
            sha1_bundle = json.loads(
                [p for p in store.imported if json.loads(p.read_text(encoding="utf-8"))["pdf_sha256"] == sha1][0].read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(
                sha1_bundle["luna_micro_patch_projection"]["item_ids"],
                ["v2-view-2-f1a", "v2-view-2-f1b"],
            )
            # Verify checkpoint recorded report_applied markers for all 3 parent runs.
            loaded = CheckpointStore(ckpt)
            self.assertEqual(len(loaded.applied_runs), 3)

            # Simulate crash-resume where an inactive old checkpoint record exists (e.g. historical pre-guard Step B)
            # plus a newly unapplied record in checkpoint -> resumes with 0 LLM calls and zero crashes!
            loaded.append(
                {
                    "run_id": "v2-historical-already-superseded",
                    "item_id": "v2-view-2-old",
                    "pdf_sha256": "9" * 64,
                    "bundle_path": relative(p0),
                    "status": "patched",
                    "proposed_patch": {
                        "item_id": "v2-view-2-old",
                        "decision": "patch",
                        "topic_slot": "price",
                        "stance_type": "price_outlook",
                        "metric_direction": "up",
                        "price_direction": None,
                        "price_implication": "bullish",
                        "rationale_code": "promote_compound_price_outlook",
                    },
                }
            )
            res_resume = run_patcher(
                candidates,
                checkpoint_path=ckpt,
                bundles_dir=td_path / "bundles",
                batch_size=1,
                concurrency=1,
                flush_every_batches=2,
                admit_code_validated=True,
                apply_changes=True,
                transport=simple_patch_transport,
                digest_store=store,
                lock_dir=td_path / "locks",
            )
            self.assertEqual(res_resume["counts"].get("model_calls", 0), 0)
            self.assertEqual(res_resume["counts"]["already_published"], 3)
            self.assertEqual(res_resume["counts"]["skipped_inactive_checkpoint_runs"], 1)
            self.assertEqual(len(store.imported), 3)

    def test_materialize_deterministic_projection_parent_for_patcher_and_review_drainer(self) -> None:
        with tempfile.TemporaryDirectory(dir=ROOT / "tmp") as td:
            td_path = Path(td)
            sha = "b" * 64
            v_det = _make_view(
                "v2-view-2-det",
                quote="产量同比下降，供应趋紧。",
                topic_slot="supply",
                metric_direction="tight_or_draw",
                price_direction="up",
                price_implication="bullish",
                diagnostics=["non_price_topic_cannot_assert_price_direction"],
                review_status="needs_code_repair",
                pdf_sha256=sha,
            )
            v_luna = _make_view(
                "v2-view-2-luna",
                quote="供需偏紧，支撑铜价偏强运行。",
                topic_slot="supply",
                metric_direction="tight_or_draw",
                price_direction="up",
                price_implication="bullish",
                diagnostics=["non_price_topic_cannot_assert_price_direction"],
                review_status="needs_code_repair",
                pdf_sha256=sha,
            )
            v_rev = _make_view(
                "v2-view-2-rev",
                quote="下游需求偏弱。",
                topic_slot="demand",
                metric_direction="down",
                price_direction=None,
                price_implication="unknown",
                diagnostics=[PHYSICAL_ONLY],
                review_status="review_required",
                pdf_sha256=sha,
            )
            base_bundle = _make_bundle([v_det, v_luna, v_rev], pdf_sha256=sha, model="gpt-6-luna")
            base_bundle["view_guard_version"] = "bound-view-guards-v1"
            base_run_id = compute_run_id(base_bundle)
            base_path = td_path / "base" / "bundle.json"
            write_json(base_path, base_bundle)

            proj_version = f"{base_bundle['version']}+bound-view-guards-v1+deterministic-backlog-repair-v1"
            proj_run_id = compute_run_id({"pdf_sha256": sha, "version": proj_version, "model": "gpt-6-luna"})
            proj_path = td_path / "proj" / "projection.json"
            write_json(
                proj_path,
                {
                    "run_id": proj_run_id,
                    "parent_run_id": base_run_id,
                    "parent_bundle_path": relative(base_path),
                    "pdf_sha256": sha,
                    "pdf_path": base_bundle["pdf_path"],
                    "runner_version": proj_version,
                    "model": "gpt-6-luna",
                    "rule_version": "deterministic-backlog-repair-v1",
                    "products": [],
                    "repaired_item_ids": ["v2-view-2-det"],
                    "repairs": {
                        "v2-view-2-det": {
                            "matched_buckets": ["pure_physical_non_price"],
                            "changes": {
                                "price_direction": {"from": "up", "to": None},
                                "price_implication": {"from": "bullish", "to": "unknown"},
                            },
                            "old_diagnostics": ["non_price_topic_cannot_assert_price_direction"],
                            "new_diagnostics": [],
                        }
                    },
                    "counts": {"views_total": 3, "views_code_validated": 1, "repair_needed": 1},
                },
            )

            materialized = load_parent_bundle(proj_path)
            self.assertEqual(compute_run_id(materialized), proj_run_id)
            self.assertNotIn("view_guard_version", materialized)
            mat_views = {v["item_id"]: v for v in materialized["views"]}
            self.assertEqual(mat_views["v2-view-2-det"]["review_status"], "code_validated")
            self.assertIsNone(mat_views["v2-view-2-det"]["price_direction"])
            self.assertEqual(mat_views["v2-view-2-det"]["price_implication"], "unknown")
            self.assertEqual(mat_views["v2-view-2-det"]["diagnostics"], [])
            self.assertEqual(mat_views["v2-view-2-luna"]["review_status"], "needs_code_repair")

            # Verify patcher succeeds on top of projection.json without regressing v_det.
            succ = build_patched_successor_bundle(
                materialized,
                proj_path,
                proj_run_id,
                {
                    "v2-view-2-luna": {
                        "model": "gpt-6-luna",
                        "proposed_patch": {
                            "item_id": "v2-view-2-luna",
                            "decision": "patch",
                            "topic_slot": "price",
                            "stance_type": "price_outlook",
                            "metric_direction": "tight_or_draw",
                            "price_direction": "up",
                            "price_implication": "bullish",
                            "rationale_code": "promote_compound_price_outlook",
                        },
                    }
                },
                admit_code_validated=True,
            )
            self.assertIn("+deterministic-backlog-repair-v1+luna-micro-patch-v1.", succ["version"])
            self.assertEqual(succ["version"].count("bound-view-guards-v1"), 1)
            succ_views = {v["item_id"]: v for v in succ["views"]}
            self.assertEqual(succ_views["v2-view-2-det"]["review_status"], "code_validated")
            self.assertIsNone(succ_views["v2-view-2-det"]["price_direction"])
            self.assertEqual(succ_views["v2-view-2-luna"]["review_status"], "code_validated")
            self.assertEqual(succ_views["v2-view-2-luna"]["topic_slot"], "price")

            # Verify review drainer also succeeds on top of projection.json without regressing v_det.
            rev_succ = build_reviewed_successor_bundle(
                materialized,
                proj_path,
                proj_run_id,
                {
                    "v2-view-2-rev": {
                        "verdict": "approve",
                        "review_reason": "基本面描述准确",
                        "review_model": "gpt-6-luna",
                    }
                },
                review_model="gpt-6-luna",
                allow_same_family_code_validated=True,
            )
            self.assertIn("+deterministic-backlog-repair-v1+luna-review-drain-v1.", rev_succ["version"])
            rev_views = {v["item_id"]: v for v in rev_succ["views"]}
            self.assertEqual(rev_views["v2-view-2-det"]["review_status"], "code_validated")
            self.assertEqual(rev_views["v2-view-2-rev"]["review_status"], "code_validated")


class LunaReviewDrainerTests(unittest.TestCase):
    def test_model_family_and_independence_rules(self) -> None:
        self.assertEqual(model_family("gpt-6-luna"), "gpt-luna")
        self.assertEqual(model_family("gpt-6-luna-high"), "gpt-luna")
        self.assertEqual(model_family("gpt-6.2-sol"), "gpt-sol")
        self.assertEqual(model_family("gemini-4-hydrogen-high"), "gemini")

        # Same family -> NEVER independent!
        self.assertFalse(is_independent_model_pair("gpt-6-luna", "gpt-6-luna"))
        self.assertFalse(is_independent_model_pair("gpt-6-luna", "gpt-6-luna-high"))
        self.assertFalse(is_independent_model_pair("gpt-6-luna+review:gpt-6.2-sol", "gpt-6-luna"))
        self.assertFalse(is_independent_model_pair("", "gpt-6.2-sol"))

        # Distinct families -> independent!
        self.assertTrue(is_independent_model_pair("gpt-6-luna", "gpt-6.2-sol"))
        self.assertTrue(is_independent_model_pair("gpt-6-luna", "gpt-6.1-terra"))
        self.assertTrue(is_independent_model_pair("gpt-6-luna", "gemini-4-hydrogen-high"))

    def test_same_family_vs_cross_model_provenance_enforcement(self) -> None:
        row = _make_view(
            "v2-view-2-rev1",
            topic_slot="supply",
            price_direction=None,
            price_implication="bullish",
            diagnostics=[PRODUCT_SENTIMENT_PENDING],
            review_status="review_required",
            review_reason="native_driver_claim_awaiting_independent_review",
            extractor_model="gpt-6-luna",
        )
        # Before review: price read protection holds this row.
        self.assertEqual(price_evidence_hold(row), "product_sentiment_review_pending")

        # 1) Same-family (gpt-6-luna reviewing gpt-6-luna) WITHOUT flag -> held at review_required, NEVER verified!
        o_held = resolve_review_outcome(
            row,
            verdict="approve",
            review_reason="引文与结构字段一致",
            extractor_model="gpt-6-luna",
            review_model="gpt-6-luna",
            allow_same_family_code_validated=False,
        )
        self.assertEqual(o_held["checkpoint_status"], "approved_same_family_held")
        self.assertEqual(o_held["target_review_status"], "review_required")
        self.assertFalse(o_held["apply_mutation"])
        self.assertFalse(o_held["provenance"]["is_independent_model"])

        # 2) Same-family WITH --allow-same-family-code-validated -> promotes to code_validated (NEVER verified!).
        o_cv = resolve_review_outcome(
            row,
            verdict="approve",
            review_reason="引文与结构字段一致",
            extractor_model="gpt-6-luna",
            review_model="gpt-6-luna",
            allow_same_family_code_validated=True,
        )
        self.assertEqual(o_cv["checkpoint_status"], "approved_code_validated")
        self.assertEqual(o_cv["target_review_status"], "code_validated")
        self.assertTrue(o_cv["apply_mutation"])
        self.assertTrue(o_cv["clear_hold_diagnostics"])
        self.assertFalse(o_cv["provenance"]["is_independent_model"])
        self.assertEqual(o_cv["provenance"]["review_prompt_version"], REVIEW_PROMPT_VERSION)

        # 3) Cross-model (gpt-6.2-sol reviewing gpt-6-luna) -> promotes to verified!
        o_ver = resolve_review_outcome(
            row,
            verdict="approve",
            review_reason="独立复核确认无误",
            extractor_model="gpt-6-luna",
            review_model="gpt-6.2-sol",
            allow_same_family_code_validated=False,
        )
        self.assertEqual(o_ver["checkpoint_status"], "approved_verified")
        self.assertEqual(o_ver["target_review_status"], "verified")
        self.assertTrue(o_ver["apply_mutation"])
        self.assertTrue(o_ver["clear_hold_diagnostics"])
        self.assertTrue(o_ver["provenance"]["is_independent_model"])

        # 4) Approval blocked if hard structural diagnostic still exists!
        broken_row = _make_view(
            "v2-view-2-broken",
            topic_slot="supply",
            price_direction="up",
            price_implication="bullish",
            diagnostics=["non_price_topic_cannot_assert_price_direction"],
            review_status="review_required",
        )
        o_blk = resolve_review_outcome(
            broken_row,
            verdict="approve",
            review_reason="误批",
            extractor_model="gpt-6-luna",
            review_model="gpt-6.2-sol",
        )
        self.assertEqual(o_blk["checkpoint_status"], "approval_blocked_by_guard")
        self.assertFalse(o_blk["apply_mutation"])
        self.assertIn("non_price_topic_cannot_assert_price_direction", o_blk["guard_blockers"])

    def test_review_drainer_separate_context_resume_and_bundle_writes(self) -> None:
        with tempfile.TemporaryDirectory(dir=ROOT / "tmp") as td:
            td_path = Path(td)
            v1 = _make_view(
                "v2-view-2-r1",
                topic_slot="demand",
                price_direction=None,
                price_implication="unknown",
                diagnostics=[PHYSICAL_ONLY],
                review_status="review_required",
                review_reason="native_driver_claim_awaiting_independent_review",
            )
            v2 = _make_view(
                "v2-view-2-r2",
                topic_slot="price",
                stance_type="price_outlook",
                price_direction="range",
                price_implication="range",
                diagnostics=[PRODUCT_SENTIMENT_PENDING],
                review_status="review_required",
            )
            v3 = _make_view(
                "v2-view-2-r3",
                topic_slot="supply",
                price_direction=None,
                price_implication="bearish",
                diagnostics=[],
                review_status="review_required",
            )
            parent_bundle = _make_bundle([v1, v2, v3], model="gpt-6-luna")
            parent_run_id = compute_run_id(parent_bundle)
            parent_path = td_path / "parent" / "bundle.json"
            write_json(parent_path, parent_bundle)
            rel_parent = relative(parent_path)

            candidates = []
            for v in (v1, v2, v3):
                candidates.append({**v, "run_id": parent_run_id, "bundle_path": rel_parent})

            seen_payloads: list[dict] = []

            def fake_review_transport(prompt, schema, model, **kwargs):
                _, dyn, _ = _split_instructions_and_input(prompt, None, schema, "rev")
                payload = json.loads(dyn)
                seen_payloads.append(payload)
                verdicts = []
                for it in payload["items"]:
                    # Confirm separate review context never leaks patcher rationale or internal diagnostics.
                    self.assertNotIn("rationale_code", it)
                    self.assertNotIn("diagnostics", it)
                    self.assertIn("proposed_view", it)
                    iid = it["item_id"]
                    if iid == "v2-view-2-r1":
                        verdicts.append({"item_id": iid, "verdict": "approve", "review_reason": "纯基本面描述准确"})
                    elif iid == "v2-view-2-r2":
                        verdicts.append({"item_id": iid, "verdict": "needs_revision", "review_reason": "期限字段需核实"})
                    else:
                        verdicts.append({"item_id": iid, "verdict": "reject", "review_reason": "属于历史回顾非观点"})
                return (
                    {"verdicts": verdicts},
                    {"returned_model": model, "usage": {"input_tokens": 300, "output_tokens": 90}},
                )

            # A) Same-family (gpt-6-luna) with --allow-same-family-code-validated and apply -> code_validated!
            ckpt_same = td_path / "rev_same.jsonl"
            store_same = _FakeDigestStore({parent_bundle["pdf_sha256"]: parent_run_id})
            res_same = run_review_drainer(
                candidates,
                checkpoint_path=ckpt_same,
                bundles_dir=td_path / "rev_bundles_same",
                batch_size=2,
                model="gpt-6-luna",
                allow_same_family_code_validated=True,
                apply_changes=True,
                transport=fake_review_transport,
                digest_store=store_same,
                lock_dir=td_path / "locks_same",
            )
            self.assertEqual(res_same["counts"]["model_calls"], 2)
            self.assertEqual(res_same["counts"]["approved_code_validated"], 1)
            self.assertEqual(res_same["counts"].get("approved_verified", 0), 0)
            self.assertEqual(res_same["counts"]["needs_revision"], 1)
            self.assertEqual(res_same["counts"]["rejected"], 1)
            self.assertEqual(res_same["counts"]["reports_applied"], 1)
            self.assertEqual(len(store_same.imported), 1)
            saved_same = json.loads(store_same.imported[0].read_text(encoding="utf-8"))
            self.assertIn(f"+{REVIEW_DRAIN_VERSION_SUFFIX}.", saved_same["version"])
            views_same = {v["item_id"]: v for v in saved_same["views"]}
            self.assertEqual(views_same["v2-view-2-r1"]["review_status"], "code_validated")
            self.assertEqual(views_same["v2-view-2-r1"]["diagnostics"], [])
            self.assertIsNone(price_evidence_hold(views_same["v2-view-2-r1"]))
            self.assertFalse(views_same["v2-view-2-r1"]["review_provenance"]["is_independent_model"])
            self.assertEqual(views_same["v2-view-2-r2"]["review_status"], "needs_revision")
            self.assertEqual(views_same["v2-view-2-r3"]["review_status"], "rejected")

            # Resume same checkpoint -> 0 new calls!
            res_same_2 = run_review_drainer(
                candidates,
                checkpoint_path=ckpt_same,
                bundles_dir=td_path / "rev_bundles_same",
                batch_size=2,
                model="gpt-6-luna",
                allow_same_family_code_validated=True,
                apply_changes=False,
                transport=fake_review_transport,
            )
            self.assertEqual(res_same_2["counts"].get("model_calls", 0), 0)
            self.assertEqual(res_same_2["counts"]["skipped_checkpoint"], 3)

            # B) Cross-model (gpt-6.2-sol reviewing gpt-6-luna) -> promotes approved item to verified!
            ckpt_cross = td_path / "rev_cross.jsonl"
            store_cross = _FakeDigestStore({parent_bundle["pdf_sha256"]: parent_run_id})
            res_cross = run_review_drainer(
                candidates,
                checkpoint_path=ckpt_cross,
                bundles_dir=td_path / "rev_bundles_cross",
                batch_size=12,
                model="gpt-6.2-sol",
                allow_same_family_code_validated=False,
                apply_changes=True,
                transport=fake_review_transport,
                digest_store=store_cross,
                lock_dir=td_path / "locks_cross",
            )
            self.assertEqual(res_cross["counts"]["model_calls"], 1)
            self.assertEqual(res_cross["counts"]["approved_verified"], 1)
            self.assertEqual(res_cross["counts"]["reports_applied"], 1)
            saved_cross = json.loads(store_cross.imported[0].read_text(encoding="utf-8"))
            views_cross = {v["item_id"]: v for v in saved_cross["views"]}
            self.assertEqual(views_cross["v2-view-2-r1"]["review_status"], "verified")
            self.assertEqual(views_cross["v2-view-2-r1"]["diagnostics"], [])
            self.assertTrue(views_cross["v2-view-2-r1"]["review_provenance"]["is_independent_model"])
            self.assertEqual(views_cross["v2-view-2-r1"]["review_provenance"]["review_model"], "gpt-6.2-sol")
            self.assertEqual(views_cross["v2-view-2-r1"]["review_provenance"]["extractor_model"], "gpt-6-luna")
            self.assertEqual(saved_cross["counts"]["views_verified"], 1)
            self.assertTrue(CLEARABLE_REVIEW_HOLD_DIAGNOSTICS)

    def test_build_reviewed_bundle_refuses_empty_mutations(self) -> None:
        with tempfile.TemporaryDirectory(dir=ROOT / "tmp") as td:
            v1 = _make_view("v2-view-2-h1", price_direction=None, diagnostics=[PHYSICAL_ONLY], review_status="review_required")
            bundle = _make_bundle([v1], model="gpt-6-luna")
            rid = compute_run_id(bundle)
            path = Path(td) / "bundle.json"
            write_json(path, bundle)
            with self.assertRaises(ValueError):
                build_reviewed_successor_bundle(
                    bundle,
                    path,
                    rid,
                    {"v2-view-2-h1": {"verdict": "approve", "review_reason": "一致", "review_model": "gpt-6-luna"}},
                    review_model="gpt-6-luna",
                    allow_same_family_code_validated=False,
                )

    def test_concurrent_review_drainer_bounds_parallelism_and_serializes_writes(self) -> None:
        with tempfile.TemporaryDirectory(dir=ROOT / "tmp") as td:
            td_path = Path(td)
            main_tid = threading.get_ident()
            candidates = []
            latest_by_sha = {}
            for r_idx in range(4):
                sha = f"{r_idx + 10:064x}"
                v = _make_view(
                    f"v2-view-2-rconc-{r_idx}",
                    topic_slot="demand",
                    price_direction=None,
                    price_implication="unknown",
                    diagnostics=[PHYSICAL_ONLY],
                    review_status="review_required",
                    pdf_sha256=sha,
                )
                b = _make_bundle([v], pdf_sha256=sha, model="gpt-6-luna")
                rid = compute_run_id(b)
                bpath = td_path / f"rparent_{r_idx}" / "bundle.json"
                write_json(bpath, b)
                candidates.append({**v, "run_id": rid, "bundle_path": relative(bpath)})
                latest_by_sha[sha] = rid

            lock = threading.Lock()
            state = {"active": 0, "peak": 0}
            barrier = threading.Barrier(2, timeout=2.0)

            def concurrent_review_transport(prompt, schema, model, **kwargs):
                _, dyn, _ = _split_instructions_and_input(prompt, None, schema, "rev")
                items = json.loads(dyn)["items"]
                with lock:
                    state["active"] += 1
                    state["peak"] = max(state["peak"], state["active"])
                try:
                    try:
                        barrier.wait()
                    except threading.BrokenBarrierError:
                        pass
                    time.sleep(0.02)
                    verdicts = [
                        {"item_id": it["item_id"], "verdict": "approve", "review_reason": "基本面描述准确"}
                        for it in items
                    ]
                    return (
                        {"verdicts": verdicts},
                        {"returned_model": model, "usage": {"input_tokens": 60, "output_tokens": 25}},
                    )
                finally:
                    with lock:
                        state["active"] -= 1

            write_threads: set[int] = set()
            orig_append = CheckpointStore.append

            def tracked_append(self_ckpt, rec):
                write_threads.add(threading.get_ident())
                return orig_append(self_ckpt, rec)

            class _MainThreadDigestStore(_FakeDigestStore):
                def import_bundle(self, bundle_path, *, dry_run=False, defer_scale_sync=False):
                    write_threads.add(threading.get_ident())
                    return super().import_bundle(bundle_path, dry_run=dry_run, defer_scale_sync=defer_scale_sync)

            fake_store = _MainThreadDigestStore(latest_by_sha)
            ckpt = td_path / "conc_rev.jsonl"

            CheckpointStore.append = tracked_append
            try:
                with self.assertRaises(ValueError):
                    run_review_drainer(candidates, checkpoint_path=ckpt, bundles_dir=td_path / "rb", concurrency=0)
                with self.assertRaises(ValueError):
                    run_review_drainer(candidates, checkpoint_path=ckpt, bundles_dir=td_path / "rb", concurrency=33)
                with self.assertRaises(ValueError):
                    run_review_drainer(candidates, checkpoint_path=ckpt, bundles_dir=td_path / "rb", max_transport_retries=4)
                with self.assertRaises(ValueError):
                    run_review_drainer(candidates, checkpoint_path=ckpt, bundles_dir=td_path / "rb", flush_every_batches=-1)
                with self.assertRaises(ValueError):
                    run_review_drainer(candidates, checkpoint_path=ckpt, bundles_dir=td_path / "rb", concurrency=2, backend="agy")

                res1 = run_review_drainer(
                    candidates,
                    checkpoint_path=ckpt,
                    bundles_dir=td_path / "rb",
                    batch_size=1,
                    concurrency=4,
                    max_calls=2,
                    model="gpt-6-luna",
                    allow_same_family_code_validated=True,
                    apply_changes=True,
                    transport=concurrent_review_transport,
                    digest_store=fake_store,
                    lock_dir=td_path / "rlocks",
                )
                self.assertEqual(res1["concurrency"], 4)
                self.assertGreaterEqual(state["peak"], 2)
                self.assertEqual(res1["counts"]["model_calls"], 2)
                self.assertEqual(res1["counts"]["approved_code_validated"], 2)
                self.assertEqual(res1["counts"]["stopped_by_max_calls"], 1)
                self.assertEqual(res1["counts"]["reports_applied"], 2)
                self.assertEqual(write_threads, {main_tid})

                res2 = run_review_drainer(
                    candidates,
                    checkpoint_path=ckpt,
                    bundles_dir=td_path / "rb",
                    batch_size=1,
                    concurrency=4,
                    model="gpt-6-luna",
                    allow_same_family_code_validated=True,
                    apply_changes=True,
                    transport=concurrent_review_transport,
                    digest_store=fake_store,
                    lock_dir=td_path / "rlocks",
                )
                self.assertEqual(res2["counts"]["skipped_checkpoint"], 2)
                self.assertEqual(res2["counts"]["model_calls"], 2)
                self.assertEqual(res2["counts"]["approved_code_validated"], 2)
                self.assertEqual(res2["counts"]["reports_applied"], 2)
                self.assertEqual(res2["counts"]["already_published"], 2)
                self.assertEqual(write_threads, {main_tid})
            finally:
                CheckpointStore.append = orig_append

    def test_review_drainer_incremental_flush_and_resume(self) -> None:
        with tempfile.TemporaryDirectory(dir=ROOT / "tmp") as td:
            td_path = Path(td)
            candidates = []
            latest_by_sha = {}
            for idx in range(4):
                sha = f"{idx + 20:064x}"
                v = _make_view(
                    f"v2-view-2-rf-{idx}",
                    topic_slot="demand",
                    price_direction=None,
                    price_implication="unknown",
                    diagnostics=[PHYSICAL_ONLY],
                    review_status="review_required",
                    pdf_sha256=sha,
                )
                b = _make_bundle([v], pdf_sha256=sha, model="gpt-6-luna")
                rid = compute_run_id(b)
                bpath = td_path / f"rf_{idx}" / "bundle.json"
                write_json(bpath, b)
                candidates.append({**v, "run_id": rid, "bundle_path": relative(bpath)})
                latest_by_sha[sha] = rid

            calls = {"n": 0}
            import_at_call: list[int] = []

            class _ObservingReviewStore(_FakeDigestStore):
                def import_bundle(self, bundle_path, *, dry_run=False, defer_scale_sync=False):
                    import_at_call.append(calls["n"])
                    return super().import_bundle(bundle_path, dry_run=dry_run, defer_scale_sync=defer_scale_sync)

            def review_transport(prompt, schema, model, **kwargs):
                calls["n"] += 1
                _, dyn, _ = _split_instructions_and_input(prompt, None, schema, "rev")
                items = json.loads(dyn)["items"]
                return (
                    {"verdicts": [{"item_id": it["item_id"], "verdict": "approve", "review_reason": "准确"} for it in items]},
                    {"returned_model": model, "usage": {"input_tokens": 50, "output_tokens": 20}},
                )

            store = _ObservingReviewStore(latest_by_sha)
            ckpt = td_path / "rf_ckpt.jsonl"
            res = run_review_drainer(
                candidates,
                checkpoint_path=ckpt,
                bundles_dir=td_path / "rb",
                batch_size=1,
                concurrency=1,
                flush_every_batches=2,
                model="gpt-6-luna",
                allow_same_family_code_validated=True,
                apply_changes=True,
                transport=review_transport,
                digest_store=store,
                lock_dir=td_path / "rlocks",
            )
            self.assertEqual(import_at_call, [2, 2, 4, 4])
            self.assertEqual(res["counts"]["reports_applied"], 4)
            self.assertEqual(res["counts"]["flushes_completed"], 2)
            self.assertEqual(len(CheckpointStore(ckpt).applied_runs), 4)

            # Resume makes 0 calls and 0 duplicate DB imports.
            res2 = run_review_drainer(
                candidates,
                checkpoint_path=ckpt,
                bundles_dir=td_path / "rb",
                batch_size=1,
                concurrency=1,
                flush_every_batches=2,
                model="gpt-6-luna",
                allow_same_family_code_validated=True,
                apply_changes=True,
                transport=review_transport,
                digest_store=store,
                lock_dir=td_path / "rlocks",
            )
            self.assertEqual(res2["counts"].get("model_calls", 0), 0)
            self.assertEqual(res2["counts"]["already_published"], 4)
            self.assertEqual(len(store.imported), 4)


if __name__ == "__main__":
    unittest.main()
