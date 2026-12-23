"""Deterministic backlog repair for luna_digest_v2 `needs_code_repair` views.

Addresses four general, non-hardcoded deterministic buckets without LLM calls:
1. `footnote_false_positive`: re-evaluates `footnote_not_analyst_view` using scoped
   `_bound_footnote` so body prose beneath merged chart/table `资料来源：`/`数据来源：`
   captions clears while real footnotes (`注：`, `备注：`, `表注：`) and disclaimers stay rejected.
2. `spread_leg_shorthand`: re-evaluates `spread_leg_not_in_bound_evidence` using the
   role-accurate `_spread_leg_bound_in_evidence` matcher (supporting `月`/`合约` suffixes,
   3/4-digit contract codes, `空9月多11月`/`多01空05`, `1-5`/`15正套`, `近月`/`远月`,
   `期现正套`, `多螺空矿`, `卷螺差`/`螺矿比`/`豆棕价差`), while keeping reversed roles,
   duplicate legs, and unprinted/hallucinated legs rejected.
3. `target_product_alias`: re-evaluates `target_product_conflicts_with_bound_block` using
   improved alias/industry-surface expansion, asymmetric petrochemical feedstocks,
   topic-scoped supply-chain relations, and trailing-sentence bleed isolation, while keeping
   genuine cross-product conflicts rejected.
4. `pure_physical_non_price`: decoupled cleaner for `non_price_topic_cannot_assert_price_direction`
   that classifies bound rows into:
   - `pure_physical`: zero price/market/futures/spot/support/pressure/trend/sentiment/overseas/
     conditional cues in `quote` & `statement` -> clears `price_direction=None`, sets
     `price_implication="unknown"` (preserving `metric_direction` untouched!), re-validates,
     and promotes to `code_validated` (decoupled from PDF author-byline/ink heuristics).
   - `defer_to_luna_micro_patch`: compound price-driver, conditional, overseas, basis/spread,
     or non-fundamental rows -> never guessed by regex; explicitly tagged for Luna micro-patch.

SAFETY:
- `--dry-run` is the default and strictly read-only.
- `--apply` creates immutable versioned successor runs (`+deterministic-backlog-repair-v1`)
  using CAS advisory locks matching `luna_digest_v2_store.py`, preserving original runs and
  writing a JSON receipt under `data/backlog_repair/`.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from copy import deepcopy
from datetime import date, datetime, timezone
import json
from pathlib import Path
import re
from typing import Any, Iterable, Sequence

from .digest_sha_lock import try_sha_lock
from .horizon_v4_overlay import refresh_horizon_v4_overrides
from .luna_digest_initial import _hash
from .luna_digest_v2_contract import (
    TRADE_LEVEL_FIELDS,
    TRADE_VIEW_FIELDS,
    VIEW_GUARD_VERSION,
    _CONTRACT,
    _EQUITY_STOCK_VIEW,
    _META_ABSENCE_VIEW_STMT,
    _NEGATED_DOWN_CUE,
    _NEGATED_UP_CUE,
    _REVERSAL_CUE,
    _STOCK_INDEX_PRODUCTS,
    _bound_footnote,
    _level_bound_in_evidence,
    _spread_leg_bound_in_evidence,
    _target_product_conflicts_with_block,
    _valid_iso_date,
    _view_guard_diagnostics,
    build_template_statement,
)
from .luna_digest_v2_fact_norm import NORM_FIELDS
from .luna_digest_v2_scale_sync import sync_single_sha_in_tx
from .luna_digest_v2_store import DigestV2Store, _parse_date
from .paths import ROOT, relative, sanitize_pg_value, write_json
from .price_implication import derived_price_implication
from .view_usage import usage_patch

RULE_VERSION = "deterministic-backlog-repair-v1"
RULE_SUFFIX = f"+{RULE_VERSION}"
RECEIPT_DIR = ROOT / "data/backlog_repair"

ALL_BUCKETS: tuple[str, ...] = (
    "footnote_false_positive",
    "spread_leg_shorthand",
    "target_product_alias",
    "pure_physical_non_price",
)

# Diagnostics owned/re-evaluated by this deterministic repair pass.
# Any OTHER diagnostic originally present on a row (e.g. quote_not_found_on_page,
# contract_not_in_bound_evidence, dated_research_title_not_current_view,
# *_semantic_review_pending, position_signal_conflicts_with_product_row, etc.)
# is preserved verbatim so we never drop an unrelated page/semantic guard.
_RECOMPUTED_DIAGNOSTICS: frozenset[str] = frozenset({
    "footnote_not_analyst_view",
    "spread_leg_not_in_bound_evidence",
    "target_product_conflicts_with_bound_block",
    "non_price_topic_cannot_assert_price_direction",
    "price_implication_contradicts_price_direction",
    "trade_level_not_in_bound_evidence",
    "invalid_contract_format",
    "invalid_horizon_iso_date",
    "horizon_start_after_horizon_end",
    "placeholder_meta_statement_not_view",
    "trading_strategy_missing_action",
    "supply_inventory_polarity_contradiction",
    "negated_direction_contradicts_quote",
    "equity_stock_not_futures_view",
    "technical_levels_only_not_view",
    "historical_price_recap_not_view",
    "price_label_without_view_context",
    "spot_price_recap_not_futures_outlook",
    "cited_forecast_misattributed_to_author",
    "position_advice_without_price_call",
    "steel_sector_call_without_contract_product",
    "profit_outlook_not_target_price",
})

# Strict lexical cues separating pure-physical statements from compound price-drivers.
# ANY match in quote OR statement defers the row to `defer_to_luna_micro_patch`.
PRICE_OR_MARKET_CUE = re.compile(
    r"价格|期价|现价|盘面|期货|现货|报价|市价|均价|基差|价差|升水|贴水|月差|比价|比值|估值|"
    r"行情|走势|趋势|重心|成本线|盈亏线|底部|顶部|区间|压力位|支撑位|溢价|折价|"
    r"套保|套利|正套|反套|策略|多单|空单|多头|空头|多空|市场情绪|悲观情绪|乐观情绪|交易逻辑|交易主线|"
    r"后市|乐观|悲观|情绪|"
    r"牛市|熊市|长牛|慢牛|走牛|走熊|长熊|牛熊|新高|新低|破位|突破|见顶|下破|上破|冲破|"
    r"提涨|提降|调价|防御价值|配置价值|投资价值|回归基本面|"
    r"涨|跌|上行|下行|走强|走弱|强势|弱势|反弹|回落|回调|承压|支撑|压制|施压|打压|托底|提振|"
    r"推涨|推高|助涨|助跌|拉升|拉涨|冲高|探底|下探|企稳|见底|走高|走低|上移|下移|震荡|"
    r"偏强|偏弱|偏多|偏空|看多|看空|看涨|看跌|利多|利空|利好|"
    r"做多|做空|逢低|逢高|止盈|止损|观望|空间有限|下行空间|上行空间|驱动|买|卖|"
    r"[\u4e00-\u9fff]价(?!值)"
)
CONDITIONAL_CUE = re.compile(r"若|如果|一旦|假如|倘若|除非|前提|假设|倘使|万一")
OVERSEAS_CUE = re.compile(
    r"外盘|美盘|国际|海外|伦[铜铝锌镍锡铅]|LME|COMEX|CBOT|ICE|WTI|布伦特|Brent|NYMEX|CME|SGX",
    re.I,
)
PURE_PHYSICAL_ALLOWED_TOPICS: frozenset[str] = frozenset({
    "supply",
    "demand",
    "inventory",
    "cost_profit",
    "policy",
    "risk",
})


def classify_non_price_topic_row(row: dict[str, Any]) -> tuple[str, str]:
    """Classify a `non_price_topic_cannot_assert_price_direction` view row.

    Returns `(classification, reason)` where `classification` is one of:
    - `"pure_physical"`: strictly pure physical observation/driver with zero price,
      market, trend, support/pressure, sentiment, overseas, or conditional cues.
    - `"defer_to_luna_micro_patch"`: compound price-driver or ambiguous/conditional/
      overseas/non-fundamental case that must be routed to Luna micro-patch rather
      than guessed by regex.
    """
    diags = list(row.get("diagnostics") or [])
    if "non_price_topic_cannot_assert_price_direction" not in diags:
        return "not_applicable", "missing_diagnostic"
    evidence = row.get("evidence") or {}
    if not evidence or not (evidence.get("matched_text") or "").strip():
        return "defer_to_luna_micro_patch", "no_bound_evidence"
    if "quote_not_found_on_page" in diags:
        return "defer_to_luna_micro_patch", "quote_not_found_on_page"
    if "supply_inventory_polarity_contradiction" in diags:
        return "defer_to_luna_micro_patch", "polarity_contradiction_present"
    if "negated_direction_contradicts_quote" in diags:
        return "defer_to_luna_micro_patch", "negated_direction_present"
    topic = row.get("topic_slot") or ""
    if topic == "basis_spread":
        return "defer_to_luna_micro_patch", "basis_spread_topic"
    if topic not in PURE_PHYSICAL_ALLOWED_TOPICS:
        return "defer_to_luna_micro_patch", f"unsupported_topic:{topic}"
    if row.get("stance_type") != "fundamental_driver":
        return "defer_to_luna_micro_patch", f"non_fundamental_stance:{row.get('stance_type')}"
    if row.get("strategy_action") not in {None, "none"}:
        return "defer_to_luna_micro_patch", "strategy_action_present"
    if (row.get("condition_text") or "").strip():
        return "defer_to_luna_micro_patch", "condition_text_present"
    if row.get("long_leg") is not None or row.get("short_leg") is not None:
        return "defer_to_luna_micro_patch", "spread_legs_present"
    if any(row.get(f) is not None for f in ("entry_zone", "stop_loss", "target_zone")):
        return "defer_to_luna_micro_patch", "trade_levels_present"

    quote = row.get("quote") or ""
    statement = row.get("statement") or ""
    combined = f"{quote}\n{statement}"
    if CONDITIONAL_CUE.search(combined):
        return "defer_to_luna_micro_patch", "conditional_cue"
    if OVERSEAS_CUE.search(combined):
        return "defer_to_luna_micro_patch", "overseas_cue"
    if PRICE_OR_MARKET_CUE.search(combined):
        return "defer_to_luna_micro_patch", "price_or_market_cue"
    return "pure_physical", "pure_physical_no_price_or_conditional_cues"


def revalidate_view_diagnostics(
    row: dict[str, Any],
    evidence: dict[str, Any] | None,
    report_products: Sequence[str] | None,
    original_diagnostics: Sequence[str],
    *,
    enabled_buckets: frozenset[str],
) -> list[str]:
    """Re-run contract validation on a view row without altering untouched page/semantic guards."""
    ev = evidence if (evidence and (evidence.get("matched_text") or "").strip()) else None
    matched_text = (ev or {}).get("matched_text") or ""
    quote_s = row.get("quote") or ""
    orig_set = set(original_diagnostics or ())
    errs: list[str] = []

    if ev is None:
        errs.append("quote_not_found_on_page")

    # Preserve diagnostics from outside our enabled buckets or outside deterministic recomputation.
    for diag in original_diagnostics or ():
        if diag not in _RECOMPUTED_DIAGNOSTICS and diag not in errs:
            errs.append(diag)

    # Trade levels (entry_zone / stop_loss / target_zone only — NOT long_leg / short_leg!)
    levels = [row.get(field) for field in TRADE_LEVEL_FIELDS if row.get(field) is not None]
    if levels:
        for level in levels:
            if not _level_bound_in_evidence(level, quote_s, matched_text):
                errs.append("trade_level_not_in_bound_evidence")
                break

    # Spread legs
    if "spread_leg_shorthand" in enabled_buckets:
        for field in ("long_leg", "short_leg"):
            if row.get(field) is not None:
                if not _spread_leg_bound_in_evidence(
                    row[field],
                    row,
                    quote_s,
                    matched_text,
                    list(report_products) if report_products is not None else None,
                    field=field,
                ):
                    errs.append("spread_leg_not_in_bound_evidence")
                    break
    elif "spread_leg_not_in_bound_evidence" in orig_set:
        errs.append("spread_leg_not_in_bound_evidence")

    # Non-price topic asserting price_direction
    if row.get("topic_slot") != "price" and row.get("price_direction") not in {None, "unknown"}:
        errs.append("non_price_topic_cannot_assert_price_direction")

    # Contract format
    if row.get("contract") is not None:
        if not _CONTRACT.fullmatch(str(row["contract"]).strip()):
            errs.append("invalid_contract_format")

    # Horizon ISO dates
    h_start = row.get("horizon_start")
    h_end = row.get("horizon_end")
    h_start_s = h_start.isoformat() if isinstance(h_start, date) else h_start
    h_end_s = h_end.isoformat() if isinstance(h_end, date) else h_end
    if not _valid_iso_date(h_start_s) or not _valid_iso_date(h_end_s):
        errs.append("invalid_horizon_iso_date")
    elif h_start_s and h_end_s and h_start_s > h_end_s:
        errs.append("horizon_start_after_horizon_end")

    if _META_ABSENCE_VIEW_STMT.search(row.get("statement") or ""):
        errs.append("placeholder_meta_statement_not_view")
    if row.get("stance_type") == "trading_strategy" and row.get("strategy_action") == "none":
        errs.append("trading_strategy_missing_action")

    # Direction/implication consistency
    if row.get("price_implication") == "bullish" and row.get("price_direction") == "down":
        errs.append("price_implication_contradicts_price_direction")
    if row.get("price_implication") == "bearish" and row.get("price_direction") == "up":
        errs.append("price_implication_contradicts_price_direction")
    if row.get("price_implication") == "two_sided" and row.get("price_direction") in {"up", "down"}:
        errs.append("price_implication_contradicts_price_direction")

    # Supply/inventory polarity
    if "supply_inventory_polarity_contradiction" in orig_set:
        errs.append("supply_inventory_polarity_contradiction")
    elif row.get("topic_slot") in {"supply", "inventory"} and not _REVERSAL_CUE.search(quote_s):
        if (
            (row.get("metric_direction") == "loose_or_build" and row.get("price_implication") == "bullish")
            or (row.get("metric_direction") == "tight_or_draw" and row.get("price_implication") == "bearish")
        ):
            errs.append("supply_inventory_polarity_contradiction")

    # Negation check
    polarity_text = (
        f"{quote_s}\n{matched_text}"
        if ev and ev.get("source_kind") == "elided_quote_segments"
        else quote_s
    )
    if _NEGATED_UP_CUE.search(polarity_text) and (
        row.get("metric_direction") == "up"
        or row.get("price_direction") == "up"
        or row.get("price_implication") == "bullish"
    ):
        errs.append("negated_direction_contradicts_quote")
    elif _NEGATED_DOWN_CUE.search(polarity_text) and (
        row.get("metric_direction") == "down"
        or row.get("price_direction") == "down"
        or row.get("price_implication") == "bearish"
    ):
        errs.append("negated_direction_contradicts_quote")

    if (
        row.get("stance_type") in {"price_outlook", "trading_strategy"}
        and (row.get("target_product") or "").strip() not in _STOCK_INDEX_PRODUCTS
        and _EQUITY_STOCK_VIEW.search(f"{quote_s} {row.get('subject') or ''}")
    ):
        errs.append("equity_stock_not_futures_view")

    # View guards (scoped footnote + technical levels + recaps + profit guard)
    guard_diags = _view_guard_diagnostics(row, ev, version=VIEW_GUARD_VERSION, page=None)
    for g in guard_diags:
        if g == "footnote_not_analyst_view" and "footnote_false_positive" not in enabled_buckets:
            continue
        if g not in errs:
            errs.append(g)
    if "footnote_false_positive" not in enabled_buckets and "footnote_not_analyst_view" in orig_set:
        if "footnote_not_analyst_view" not in errs:
            errs.append("footnote_not_analyst_view")

    # Target product conflicts with bound block
    if "target_product_alias" in enabled_buckets:
        if ev is not None and _target_product_conflicts_with_block(
            row, matched_text, list(report_products) if report_products is not None else None,
        ):
            errs.append("target_product_conflicts_with_bound_block")
    elif "target_product_conflicts_with_bound_block" in orig_set:
        errs.append("target_product_conflicts_with_bound_block")

    # Preserve order without duplicates
    seen: set[str] = set()
    out: list[str] = []
    for diag in errs:
        if diag not in seen:
            seen.add(diag)
            out.append(diag)
    return out


def evaluate_view_repair(
    row: dict[str, Any],
    report_products: Sequence[str] | None,
    *,
    enabled_buckets: Iterable[str] = ALL_BUCKETS,
) -> dict[str, Any]:
    """Evaluate a single `needs_code_repair` view row deterministically.

    Returns a structured decision dict:
    - `outcome`: `"promoted_code_validated"` | `"defer_to_luna_micro_patch"` | `"unchanged"`
    - `matched_buckets`: list of bucket names that resolved diagnostics on this row
    - `defer_reason`: non-empty string if deferred to Luna micro-patch
    - `repaired_row`: updated view dict (only mutated if `outcome == "promoted_code_validated"`)
    - `changes`: field-level `{field: {"from": old, "to": new}}` diff
    - `old_diagnostics`: original diagnostics list
    - `new_diagnostics`: recomputed diagnostics list
    """
    buckets = frozenset(enabled_buckets)
    old_diags = list(row.get("diagnostics") or [])
    evidence = row.get("evidence") or {}
    candidate = deepcopy(row)
    changes: dict[str, dict[str, Any]] = {}
    matched_buckets: list[str] = []
    defer_reason: str | None = None

    # 1. Pure-physical non_price_topic classification & field cleanup
    if (
        "pure_physical_non_price" in buckets
        and "non_price_topic_cannot_assert_price_direction" in old_diags
    ):
        cls, reason = classify_non_price_topic_row(candidate)
        if cls == "pure_physical":
            old_pdir = candidate.get("price_direction")
            old_pimp = candidate.get("price_implication")
            if old_pdir is not None:
                changes["price_direction"] = {"from": old_pdir, "to": None}
                candidate["price_direction"] = None
            if old_pimp != "unknown":
                changes["price_implication"] = {"from": old_pimp, "to": "unknown"}
                candidate["price_implication"] = "unknown"
            matched_buckets.append("pure_physical_non_price")
        elif cls == "defer_to_luna_micro_patch":
            defer_reason = reason

    # 2. Re-run full contract validation across enabled buckets
    new_diags = revalidate_view_diagnostics(
        candidate,
        evidence,
        report_products,
        old_diags,
        enabled_buckets=buckets,
    )

    if (
        "footnote_false_positive" in buckets
        and "footnote_not_analyst_view" in old_diags
        and "footnote_not_analyst_view" not in new_diags
    ):
        matched_buckets.append("footnote_false_positive")
    if (
        "spread_leg_shorthand" in buckets
        and "spread_leg_not_in_bound_evidence" in old_diags
        and "spread_leg_not_in_bound_evidence" not in new_diags
    ):
        matched_buckets.append("spread_leg_shorthand")
    if (
        "target_product_alias" in buckets
        and "target_product_conflicts_with_bound_block" in old_diags
        and "target_product_conflicts_with_bound_block" not in new_diags
    ):
        matched_buckets.append("target_product_alias")

    # Promote ONLY when at least one enabled bucket resolved a diagnostic AND zero diagnostics remain!
    if matched_buckets and not new_diags:
        new_evidence = deepcopy(evidence)
        repairs = list(new_evidence.get("code_repairs") or [])
        repairs.append({
            "code": "deterministic_backlog_repair",
            "rule_version": RULE_VERSION,
            "buckets": list(matched_buckets),
            "cleared_diagnostics": [d for d in old_diags if d not in new_diags],
            "changes": changes,
        })
        new_evidence["code_repairs"] = repairs
        candidate["evidence"] = new_evidence
        candidate["diagnostics"] = []
        candidate["review_status"] = "code_validated"
        candidate["review_reason"] = RULE_VERSION
        candidate["template_statement"] = build_template_statement(candidate)
        return {
            "outcome": "promoted_code_validated",
            "matched_buckets": matched_buckets,
            "defer_reason": None,
            "repaired_row": candidate,
            "changes": changes,
            "old_diagnostics": old_diags,
            "new_diagnostics": [],
        }

    if defer_reason is not None:
        return {
            "outcome": "defer_to_luna_micro_patch",
            "matched_buckets": matched_buckets,
            "defer_reason": defer_reason,
            "repaired_row": None,
            "changes": {},
            "old_diagnostics": old_diags,
            "new_diagnostics": new_diags,
        }

    return {
        "outcome": "unchanged",
        "matched_buckets": matched_buckets,
        "defer_reason": None,
        "repaired_row": None,
        "changes": {},
        "old_diagnostics": old_diags,
        "new_diagnostics": new_diags,
    }


def _sanitized_example(row: dict[str, Any], decision: dict[str, Any]) -> dict[str, Any]:
    """Create a compact, sanitized before/after example suitable for audit output."""
    repaired = decision.get("repaired_row") or row
    return {
        "target_product": row.get("target_product"),
        "topic_slot": row.get("topic_slot"),
        "stance_type": row.get("stance_type"),
        "strategy_action": row.get("strategy_action"),
        "long_leg": row.get("long_leg"),
        "short_leg": row.get("short_leg"),
        "metric_direction": row.get("metric_direction"),
        "quote": (row.get("quote") or "")[:160],
        "before": {
            "review_status": row.get("review_status"),
            "price_direction": row.get("price_direction"),
            "price_implication": row.get("price_implication"),
            "diagnostics": decision["old_diagnostics"],
        },
        "after": {
            "review_status": repaired.get("review_status"),
            "review_reason": repaired.get("review_reason"),
            "price_direction": repaired.get("price_direction"),
            "price_implication": repaired.get("price_implication"),
            "diagnostics": decision["new_diagnostics"],
        },
        "matched_buckets": decision["matched_buckets"],
        "defer_reason": decision["defer_reason"],
    }


def compute_successor_run_id(pdf_sha256: str, new_runner_version: str, model: str) -> str:
    """Compute the deterministic `run_id` matching `luna_digest_v2_store.compute_run_id`."""
    return "v2-" + _hash({
        "pdf_sha256": pdf_sha256,
        "version": new_runner_version,
        "model": model,
    })[:32]


def _query_backlog_rows(
    conn: Any,
    *,
    year: int | None,
    all_years: bool,
    limit_runs: int | None = None,
) -> list[dict[str, Any]]:
    """Read-only scan of `needs_code_repair` views on latest runs."""
    clauses = ["v.review_status = 'needs_code_repair'"]
    params: list[Any] = []
    if not all_years and year is not None:
        clauses.append("lr.report_date >= %s AND lr.report_date < %s")
        params.extend([date(year, 1, 1), date(year + 1, 1, 1)])
    where_sql = " AND ".join(clauses)
    run_filter = ""
    if limit_runs is not None and limit_runs > 0:
        run_filter = f"""
        AND lr.run_id IN (
            SELECT DISTINCT lr2.run_id
            FROM ima_reports.digest_v2_latest_runs lr2
            JOIN ima_reports.digest_v2_views v2 USING (run_id)
            WHERE {where_sql.replace('lr.', 'lr2.').replace('v.', 'v2.')}
            ORDER BY lr2.run_id
            LIMIT %s
        )
        """
        params.extend(params.copy())
        params.append(limit_runs)
    sql = f"""
        SELECT
            lr.run_id,
            lr.pdf_sha256,
            lr.report_date,
            lr.products,
            b.runner_version,
            b.model,
            b.pdf_path,
            b.page_count,
            b.skipped_pages,
            b.admission_mode,
            b.counts,
            b.usage,
            b.visual_gaps,
            b.review_omissions,
            b.stage_failures,
            b.bundle_path,
            v.item_id,
            v.page_number,
            v.kind,
            v.subject,
            v.contract,
            v.topic_slot,
            v.direction,
            v.price_direction,
            v.price_level,
            v.horizon_text,
            v.horizon_start,
            v.horizon_end,
            v.condition_text,
            v.assertion_role,
            v.attribution_kind,
            v.attribution_name,
            v.statement,
            v.quote,
            v.evidence,
            v.diagnostics,
            v.review_status,
            v.review_reason,
            v.target_product,
            v.stance_type,
            v.metric_direction,
            v.price_implication,
            v.conviction,
            v.strategy_action,
            v.horizon_bucket,
            v.driver_tags,
            v.template_statement,
            {", ".join(f"v.{f}" for f in TRADE_VIEW_FIELDS)}
        FROM ima_reports.digest_v2_latest_runs lr
        JOIN ima_reports.digest_v2_views v USING (run_id)
        JOIN ima_reports.digest_v2_runs b USING (run_id)
        WHERE {where_sql}
        {run_filter}
        ORDER BY lr.run_id, v.item_id
    """
    return list(conn.execute(sql, tuple(params)).fetchall())


def scan_backlog(
    store: DigestV2Store,
    *,
    year: int | None = 2025,
    all_years: bool = False,
    buckets: Sequence[str] = ALL_BUCKETS,
    max_runs: int | None = None,
    examples_per_bucket: int = 4,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Read-only scan & deterministic evaluation of `needs_code_repair` backlog.

    Returns `(summary_dict, repair_plan_by_run_id)`.
    """
    enabled = tuple(b for b in ALL_BUCKETS if b in set(buckets))
    with store.session() as conn:
        rows = _query_backlog_rows(conn, year=year, all_years=all_years, limit_runs=max_runs)

    bucket_diag_map = {
        "footnote_false_positive": "footnote_not_analyst_view",
        "spread_leg_shorthand": "spread_leg_not_in_bound_evidence",
        "target_product_alias": "target_product_conflicts_with_bound_block",
        "pure_physical_non_price": "non_price_topic_cannot_assert_price_direction",
    }
    bucket_stats: dict[str, Counter[str]] = {b: Counter() for b in enabled}
    bucket_examples: dict[str, list[dict[str, Any]]] = {b: [] for b in enabled}
    defer_examples: list[dict[str, Any]] = []
    defer_reasons: Counter[str] = Counter()
    overall: Counter[str] = Counter()
    runs_seen: set[str] = set()
    runs_already_repaired: set[str] = set()
    plan_by_run: dict[str, dict[str, Any]] = {}

    for row in rows:
        run_id = row["run_id"]
        runs_seen.add(run_id)
        overall["examined_views"] += 1
        runner_version = row["runner_version"] or ""
        if RULE_SUFFIX in runner_version:
            runs_already_repaired.add(run_id)
            overall["skipped_already_on_rule_version"] += 1
            continue

        old_diags = list(row.get("diagnostics") or [])
        decision = evaluate_view_repair(row, row.get("products") or [], enabled_buckets=enabled)

        for b in enabled:
            diag_name = bucket_diag_map[b]
            if diag_name in old_diags:
                bucket_stats[b]["diagnostic_rows"] += 1
                if b in decision["matched_buckets"]:
                    bucket_stats[b]["diagnostic_cleared"] += 1
                    if decision["outcome"] == "promoted_code_validated":
                        bucket_stats[b]["promoted_to_code_validated"] += 1
                        if len(bucket_examples[b]) < examples_per_bucket:
                            bucket_examples[b].append(_sanitized_example(row, decision))
                    else:
                        bucket_stats[b]["cleared_but_blocked_by_other_diags"] += 1
                elif b == "pure_physical_non_price" and decision["outcome"] == "defer_to_luna_micro_patch":
                    bucket_stats[b]["deferred_to_luna_micro_patch"] += 1
                else:
                    bucket_stats[b]["kept_rejected"] += 1

        if decision["outcome"] == "promoted_code_validated":
            overall["total_promoted_to_code_validated"] += 1
            entry = plan_by_run.setdefault(run_id, {
                "parent_run_id": run_id,
                "pdf_sha256": row["pdf_sha256"],
                "runner_version": runner_version,
                "model": row["model"],
                "pdf_path": row["pdf_path"],
                "page_count": row["page_count"],
                "skipped_pages": row["skipped_pages"],
                "admission_mode": row["admission_mode"],
                "counts": row["counts"],
                "usage": row["usage"],
                "visual_gaps": row["visual_gaps"],
                "review_omissions": row["review_omissions"],
                "stage_failures": row["stage_failures"],
                "parent_bundle_path": row["bundle_path"],
                "products": list(row.get("products") or []),
                "repairs": {},
            })
            entry["repairs"][row["item_id"]] = decision
        elif decision["outcome"] == "defer_to_luna_micro_patch":
            overall["total_deferred_to_luna_micro_patch"] += 1
            defer_reasons[decision["defer_reason"] or "unknown"] += 1
            if len(defer_examples) < examples_per_bucket:
                defer_examples.append(_sanitized_example(row, decision))
        else:
            overall["total_unchanged_other_buckets"] += 1

    summary = {
        "rule_version": RULE_VERSION,
        "scope": "all_years" if all_years else f"year_{year}",
        "enabled_buckets": list(enabled),
        "examined_runs": len(runs_seen),
        "examined_views": overall["examined_views"],
        "runs_already_on_rule_version": len(runs_already_repaired),
        "total_promoted_to_code_validated": overall["total_promoted_to_code_validated"],
        "total_runs_with_promotions": len(plan_by_run),
        "total_deferred_to_luna_micro_patch": overall["total_deferred_to_luna_micro_patch"],
        "total_unchanged_other_buckets": overall["total_unchanged_other_buckets"],
        "remaining_needs_code_repair": (
            overall["examined_views"] - overall["total_promoted_to_code_validated"]
        ),
        "buckets": {b: dict(bucket_stats[b]) for b in enabled},
        "defer_to_luna_reasons": dict(defer_reasons.most_common()),
        "examples": {
            **bucket_examples,
            "defer_to_luna_micro_patch": defer_examples,
        },
    }
    return summary, plan_by_run


def _apply_single_run_tx(
    conn: Any,
    run_plan: dict[str, Any],
    *,
    archive_dir: Path,
) -> dict[str, Any]:
    """CAS-safe transactional versioned successor write for a single PDF SHA.

    Preserves the parent run immutably in `digest_v2_runs`, `digest_v2_facts`, and
    `digest_v2_views`, writes a new versioned run (`+deterministic-backlog-repair-v1`),
    copies facts untouched, preserves untouched view annotations (`derived_implication_v1`,
    `section_byline_v1`, `digest_v2_usage_v1`), recomputes annotations for repaired views,
    and updates `digest_v2_latest_runs` via `sync_single_sha_in_tx`.
    """
    from psycopg.types.json import Jsonb

    pdf_sha = run_plan["pdf_sha256"]
    parent_run_id = run_plan["parent_run_id"]
    parent_version = run_plan["runner_version"]
    model = run_plan["model"]
    if RULE_SUFFIX in parent_version:
        return {"pdf_sha256": pdf_sha, "parent_run_id": parent_run_id, "status": "already_published"}

    new_version = f"{parent_version}{RULE_SUFFIX}"
    new_run_id = compute_successor_run_id(pdf_sha, new_version, model)

    # Exact advisory lock order matching luna_digest_v2_store.py
    conn.execute("SET LOCAL lock_timeout = '120s'")
    conn.execute("SELECT pg_advisory_xact_lock_shared(hashtext('ima_reports.digest_v2.scale_rebuild'))")
    conn.execute("SELECT pg_advisory_xact_lock(hashtext('ima_reports.digest_v2.sha:' || %s))", (pdf_sha,))

    current = conn.execute(
        """
        SELECT l.run_id, l.products, b.runner_version
        FROM ima_reports.digest_v2_latest_runs l
        JOIN ima_reports.digest_v2_runs b USING (run_id)
        WHERE l.pdf_sha256 = %s
        FOR UPDATE OF l
        """,
        (pdf_sha,),
    ).fetchone()
    if current and (current["run_id"] == new_run_id or RULE_SUFFIX in (current["runner_version"] or "")):
        return {"pdf_sha256": pdf_sha, "parent_run_id": parent_run_id, "new_run_id": new_run_id, "status": "already_published"}
    if not current or current["run_id"] != parent_run_id:
        return {"pdf_sha256": pdf_sha, "parent_run_id": parent_run_id, "new_run_id": new_run_id, "status": "parent_superseded"}
    if set(current["products"] or ()) != set(run_plan["products"] or ()):
        return {"pdf_sha256": pdf_sha, "parent_run_id": parent_run_id, "new_run_id": new_run_id, "status": "parent_products_changed"}

    parent_views = list(conn.execute(
        "SELECT * FROM ima_reports.digest_v2_views WHERE run_id = %s ORDER BY item_id",
        (parent_run_id,),
    ).fetchall())
    parent_usage = {
        r["item_id"]: r
        for r in conn.execute(
            "SELECT * FROM ima_reports.digest_v2_usage_v1 WHERE run_id = %s",
            (parent_run_id,),
        ).fetchall()
    }

    repairs = run_plan["repairs"]
    updated_views: list[dict[str, Any]] = []
    repaired_ids: list[str] = []
    for pv in parent_views:
        item_id = pv["item_id"]
        if item_id in repairs and pv["review_status"] == "needs_code_repair":
            dec = repairs[item_id]
            new_row = sanitize_pg_value(dec["repaired_row"])
            updated_views.append({**pv, **new_row, "_repaired": True})
            repaired_ids.append(item_id)
        else:
            updated_views.append({**pv, "_repaired": False})

    if not repaired_ids:
        return {"pdf_sha256": pdf_sha, "parent_run_id": parent_run_id, "new_run_id": new_run_id, "status": "no_applicable_rows"}

    new_counts = dict(run_plan.get("counts") or {})
    new_counts["views_code_validated"] = sum(1 for v in updated_views if v["review_status"] == "code_validated")
    new_counts["repair_needed"] = sum(1 for v in updated_views if v["review_status"] == "needs_code_repair")

    usage_meta = {
        "deterministic_backlog_repair": {
            "rule_version": RULE_VERSION,
            "parent_run_id": parent_run_id,
            "repaired_item_ids": sorted(repaired_ids),
            "llm_calls": 0,
        },
        "source_extraction_usage": run_plan.get("usage") or {},
    }

    # Archive compact projection manifest alongside DB record
    bundle_dest = archive_dir / "bundles" / new_run_id / "projection.json"
    projection_record = sanitize_pg_value({
        "run_id": new_run_id,
        "parent_run_id": parent_run_id,
        "parent_bundle_path": run_plan.get("parent_bundle_path"),
        "pdf_sha256": pdf_sha,
        "pdf_path": run_plan["pdf_path"],
        "runner_version": new_version,
        "model": model,
        "rule_version": RULE_VERSION,
        "products": run_plan["products"],
        "repaired_item_ids": sorted(repaired_ids),
        "repairs": {
            iid: {
                "matched_buckets": repairs[iid]["matched_buckets"],
                "changes": repairs[iid]["changes"],
                "old_diagnostics": repairs[iid]["old_diagnostics"],
                "new_diagnostics": repairs[iid]["new_diagnostics"],
            }
            for iid in sorted(repaired_ids)
        },
        "counts": new_counts,
    })
    write_json(bundle_dest, projection_record)
    rel_bundle = relative(bundle_dest)

    # 1) Insert immutable successor run
    conn.execute(
        """
        INSERT INTO ima_reports.digest_v2_runs (
            run_id, pdf_sha256, pdf_path, runner_version, model, page_count,
            skipped_pages, admission_mode, counts, usage, visual_gaps,
            review_omissions, stage_failures, bundle_path
        ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        ON CONFLICT (run_id) DO NOTHING
        """,
        (
            new_run_id,
            pdf_sha,
            run_plan["pdf_path"],
            new_version,
            model,
            int(run_plan["page_count"]),
            Jsonb(run_plan.get("skipped_pages") or []),
            run_plan.get("admission_mode") or "partial_item_level",
            Jsonb(new_counts),
            Jsonb(usage_meta),
            Jsonb(run_plan.get("visual_gaps") or []),
            Jsonb(run_plan.get("review_omissions") or []),
            Jsonb(run_plan.get("stage_failures") or []),
            rel_bundle,
        ),
    )

    # 2) Clone facts verbatim from parent_run_id (zero mutation)
    fact_norm_cols = ", ".join(NORM_FIELDS)
    conn.execute("DELETE FROM ima_reports.digest_v2_facts WHERE run_id = %s", (new_run_id,))
    conn.execute(
        f"""
        INSERT INTO ima_reports.digest_v2_facts (
            run_id, item_id, pdf_sha256, page_number, kind, subject, metric,
            metric_category, raw_value_text, value, unit, measure_type,
            comparison_kind, comparison_basis_text, period_text, asof,
            source_name, source_role, statement, quote, evidence,
            diagnostics, review_status, review_reason, {fact_norm_cols}
        )
        SELECT
            %s, item_id, pdf_sha256, page_number, kind, subject, metric,
            metric_category, raw_value_text, value, unit, measure_type,
            comparison_kind, comparison_basis_text, period_text, asof,
            source_name, source_role, statement, quote, evidence,
            diagnostics, review_status, review_reason, {fact_norm_cols}
        FROM ima_reports.digest_v2_facts
        WHERE run_id = %s
        """,
        (new_run_id, parent_run_id),
    )

    # 3) Insert views (preserving untouched annotations, recomputing repaired annotations)
    conn.execute("DELETE FROM ima_reports.digest_v2_usage_v1 WHERE run_id = %s", (new_run_id,))
    conn.execute("DELETE FROM ima_reports.digest_v2_views WHERE run_id = %s", (new_run_id,))
    products = list(current["products"] or [])

    for v in updated_views:
        is_repaired = v["_repaired"]
        price_ann = derived_price_implication(v) if is_repaired else v.get("derived_implication_v1")
        byline_ann = v.get("section_byline_v1")
        conn.execute(
            f"""
            INSERT INTO ima_reports.digest_v2_views (
                run_id, item_id, pdf_sha256, page_number, kind, subject, contract,
                topic_slot, direction, price_direction, price_level, horizon_text,
                horizon_start, horizon_end, condition_text, assertion_role,
                attribution_kind, attribution_name, statement, quote, evidence,
                diagnostics, review_status, review_reason,
                target_product, stance_type, metric_direction, price_implication,
                conviction, strategy_action, horizon_bucket, driver_tags, template_statement,
                derived_implication_v1, section_byline_v1,
                {", ".join(TRADE_VIEW_FIELDS)}
            ) VALUES ({", ".join(["%s"] * (35 + len(TRADE_VIEW_FIELDS)))})
            """,
            (
                new_run_id,
                v["item_id"],
                pdf_sha,
                int(v["page_number"]),
                v["kind"],
                v["subject"],
                v.get("contract"),
                v["topic_slot"],
                v["direction"],
                v.get("price_direction"),
                v["price_level"],
                v.get("horizon_text"),
                _parse_date(v.get("horizon_start")),
                _parse_date(v.get("horizon_end")),
                v.get("condition_text"),
                v["assertion_role"],
                v["attribution_kind"],
                v.get("attribution_name"),
                v["statement"],
                v["quote"],
                Jsonb(v.get("evidence") or {}),
                Jsonb(v.get("diagnostics") or []),
                v["review_status"],
                v.get("review_reason"),
                v.get("target_product"),
                v.get("stance_type"),
                v.get("metric_direction"),
                v.get("price_implication"),
                v.get("conviction"),
                v.get("strategy_action"),
                v.get("horizon_bucket"),
                Jsonb(v.get("driver_tags") or []),
                v.get("template_statement"),
                price_ann,
                Jsonb(byline_ann) if byline_ann is not None else None,
                *(v.get(field) for field in TRADE_VIEW_FIELDS),
            ),
        )
        if not is_repaired and v["item_id"] in parent_usage:
            pu = parent_usage[v["item_id"]]
            conn.execute(
                """
                INSERT INTO ima_reports.digest_v2_usage_v1
                    (run_id, item_id, product, context_only, conviction, strategy_action)
                VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (new_run_id, v["item_id"], pu["product"], pu["context_only"], pu["conviction"], pu["strategy_action"]),
            )
        elif is_repaired:
            patch = usage_patch({**v, "products": products})
            if patch:
                conn.execute(
                    """
                    INSERT INTO ima_reports.digest_v2_usage_v1
                        (run_id, item_id, product, context_only, conviction, strategy_action)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    (new_run_id, v["item_id"], *patch),
                )

    sync_single_sha_in_tx(
        conn,
        pdf_sha,
        defer_aggregates=True,
        preserve_existing_identity=True,
    )
    refresh_horizon_v4_overrides(conn, pdf_sha, new_run_id)

    return {
        "pdf_sha256": pdf_sha,
        "parent_run_id": parent_run_id,
        "new_run_id": new_run_id,
        "status": "applied",
        "repaired_views": len(repaired_ids),
        "bundle_path": rel_bundle,
    }


def apply_backlog_repair(
    store: DigestV2Store,
    plan_by_run: dict[str, dict[str, Any]],
    *,
    max_runs: int | None = None,
    batch_size: int = 100,
    archive_dir: Path = RECEIPT_DIR,
) -> dict[str, Any]:
    """Apply planned deterministic repairs transactionally with SHA locks and CAS checks."""
    stats: Counter[str] = Counter()
    run_results: list[dict[str, Any]] = []
    run_items = sorted(plan_by_run.items())
    if max_runs is not None and max_runs > 0:
        run_items = run_items[:max_runs]

    for start in range(0, len(run_items), max(1, batch_size)):
        batch = run_items[start : start + max(1, batch_size)]
        for _, run_plan in batch:
            pdf_sha = run_plan["pdf_sha256"]
            with try_sha_lock(pdf_sha) as locked:
                if not locked:
                    stats["busy"] += 1
                    run_results.append({"pdf_sha256": pdf_sha, "status": "busy"})
                    continue
                with store.session() as conn:
                    res = _apply_single_run_tx(conn, run_plan, archive_dir=archive_dir)
                stats[res["status"]] += 1
                if res["status"] == "applied":
                    stats["repaired_views"] += res["repaired_views"]
                run_results.append(res)

    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    receipt = {
        "rule_version": RULE_VERSION,
        "mode": "apply",
        "timestamp_utc": ts,
        "batch_size": batch_size,
        "max_runs": max_runs,
        "stats": dict(stats),
        "runs_processed": len(run_results),
        "runs": run_results,
    }
    receipt_path = archive_dir / f"receipt-{ts}-apply.json"
    write_json(receipt_path, receipt)
    receipt["receipt_path"] = relative(receipt_path)
    return receipt


def format_human_report(summary: dict[str, Any]) -> str:
    """Format a concise human-readable summary table + sanitized before/after examples."""
    lines = [
        f"=== Deterministic Backlog Repair ({summary['rule_version']}) [{summary['scope']}] ===",
        f"Examined: {summary['examined_views']:,} needs_code_repair views across {summary['examined_runs']:,} runs",
        f"Promoted to code_validated: {summary['total_promoted_to_code_validated']:,} views across {summary['total_runs_with_promotions']:,} runs",
        f"Deferred to luna_micro_patch: {summary['total_deferred_to_luna_micro_patch']:,} views",
        f"Unchanged (other buckets): {summary['total_unchanged_other_buckets']:,} views",
        f"Remaining needs_code_repair: {summary['remaining_needs_code_repair']:,} views",
        "",
        f"{'Bucket':<28} {'DiagRows':>9} {'Cleared':>9} {'Promoted':>9} {'Deferred':>9} {'KeptRej':>9}",
        "-" * 78,
    ]
    for bucket, st in summary["buckets"].items():
        lines.append(
            f"{bucket:<28} "
            f"{st.get('diagnostic_rows', 0):>9,} "
            f"{st.get('diagnostic_cleared', 0):>9,} "
            f"{st.get('promoted_to_code_validated', 0):>9,} "
            f"{st.get('deferred_to_luna_micro_patch', 0):>9,} "
            f"{st.get('kept_rejected', 0):>9,}"
        )

    if summary.get("defer_to_luna_reasons"):
        lines.append("")
        lines.append("Defer-to-Luna reasons:")
        for reason, cnt in summary["defer_to_luna_reasons"].items():
            lines.append(f"  - {reason}: {cnt:,}")

    lines.append("")
    lines.append("Sanitized Before/After Audit Examples:")
    for bucket, exs in summary.get("examples", {}).items():
        if not exs:
            continue
        lines.append(f"\n  [{bucket}] ({len(exs)} sample(s)):")
        for idx, ex in enumerate(exs, 1):
            lines.append(
                f"    {idx}. target={ex['target_product']} topic={ex['topic_slot']} "
                f"stance={ex['stance_type']} mdir={ex['metric_direction']} "
                f"legs=({ex['long_leg']}, {ex['short_leg']})"
            )
            lines.append(f"       quote:  {ex['quote']!r}")
            lines.append(
                f"       before: status={ex['before']['review_status']} "
                f"pdir={ex['before']['price_direction']} pimp={ex['before']['price_implication']} "
                f"diags={ex['before']['diagnostics']}"
            )
            lines.append(
                f"       after:  status={ex['after']['review_status']} "
                f"pdir={ex['after']['price_direction']} pimp={ex['after']['price_implication']} "
                f"diags={ex['after']['diagnostics']}"
                + (f" defer={ex['defer_reason']}" if ex.get("defer_reason") else "")
            )
    return "\n".join(lines)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", default=True, help="Read-only scan & impact breakdown (default).")
    mode.add_argument("--apply", action="store_true", help="Apply versioned CAS-safe projections to PostgreSQL.")
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--year", type=int, default=2025, help="Report year to scan (default: 2025).")
    scope.add_argument("--all", dest="all_years", action="store_true", help="Scan all years.")
    parser.add_argument(
        "--buckets",
        nargs="+",
        choices=ALL_BUCKETS,
        default=list(ALL_BUCKETS),
        help="Deterministic repair buckets to enable.",
    )
    parser.add_argument("--max-runs", type=int, default=None, help="Cap number of runs scanned/applied.")
    parser.add_argument("--batch-size", type=int, default=100, help="Runs per apply batch (default: 100).")
    parser.add_argument("--examples", type=int, default=4, help="Sanitized before/after examples per bucket.")
    parser.add_argument("--json-out", type=Path, default=None, help="Optional path to write full JSON output.")
    parser.add_argument("--json-only", action="store_true", help="Print only JSON to stdout.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    store = DigestV2Store()
    summary, plan = scan_backlog(
        store,
        year=args.year,
        all_years=args.all_years,
        buckets=args.buckets,
        max_runs=args.max_runs,
        examples_per_bucket=args.examples,
    )
    payload: dict[str, Any] = {"mode": "apply" if args.apply else "dry_run", "summary": summary}
    if args.apply:
        receipt = apply_backlog_repair(
            store,
            plan,
            max_runs=args.max_runs,
            batch_size=args.batch_size,
        )
        payload["apply_receipt"] = {k: v for k, v in receipt.items() if k != "runs"}

    if args.json_out is not None:
        write_json(args.json_out, payload)

    if args.json_only:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(format_human_report(summary))
        print("\n=== JSON SUMMARY ===")
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
