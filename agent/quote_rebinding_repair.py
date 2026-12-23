"""Deterministic Tier 1+2+3 verbatim quote rebinding repair for `quote_not_found_on_page` views.

Scans `needs_code_repair` views containing `quote_not_found_on_page` across `digest_v2_latest_runs`,
loads cached `prepared.json` / `route.json` (with read-only PyMuPDF native text fallback on NVMe
PDFs when cached page text is absent — zero OCR and zero LLM calls), attempts strictly verbatim
binding via `bind_quote_across_pdf_pages`:
- Tier 1+3 (same-page verbatim): improved OCR inline merge, fullwidth `．` / literal `\\n`,
  double-spaced PPT wrap, orphan indent wrap, tiled OCR watermark/sidebar filtering,
  same-ROI / table-row binding, and geometry-checked native NFKC/punctuation fallback.
- Tier 2 (same-PDF multi-page verbatim):
  - Unique adjacent (`p±1`) or unique non-adjacent same-PDF verbatim rebinding (updates
    `page_number` and records `rebound_from_page` in `evidence`).
  - Contiguous cross-page sentence split (`p-1 -> p` or `p -> p+1`) ignoring page chrome
    (headers/footers/page numbers/watermarks), storing both pages' `block_ids`/`bboxes`/
    `page_numbers` in `evidence` (`source_kind="cross_page_contiguous"`).

After binding, re-validates the full `luna_digest_v2_contract` against the newly bound evidence
while preserving all other diagnostics; promotes to `code_validated` ONLY when ALL diagnostics clear.

SAFETY:
- `--dry-run` is the default and strictly read-only.
- `--apply` creates immutable versioned successor runs (`+quote-rebind-v1`) using CAS advisory
  locks (`scale_rebuild` shared + `sha:` exclusive) and writes a JSON receipt under
  `data/backlog_repair/`.
"""
from __future__ import annotations

import argparse
from collections import Counter
from copy import deepcopy
from datetime import date, datetime, timezone
from functools import lru_cache
import json
from pathlib import Path
from typing import Any, Sequence

import pymupdf

from .digest_sha_lock import try_sha_lock
from .historical_risk_watch import projector_risk_ownership
from .horizon_v4_overlay import refresh_horizon_v4_overrides
from .luna_backlog_patcher import (
    _FLATTENED_VERSION_KEYS,
    _LEGACY_PROJECTION_KEYS,
    load_parent_bundle,
)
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
    _contract_in_text,
    _level_bound_in_evidence,
    _spread_leg_bound_in_evidence,
    _target_product_conflicts_with_block,
    _valid_iso_date,
    _view_claim_key,
    _view_guard_diagnostics,
    build_template_statement,
)
from .luna_digest_v2_fact_norm import NORM_FIELDS
from .luna_digest_v2_reproject import build_pages_from_route
from .luna_digest_v2_router import _nfkc_ocr_quote, bind_quote_across_pdf_pages
from .luna_digest_v2_scale_sync import sync_single_sha_in_tx
from .luna_digest_v2_store import DigestV2Store, _parse_date, compute_run_id
from .paths import PHYSICAL_ROOT, ROOT, relative, sanitize_pg_value, write_json
from .prepare import PYMUPDF_LOCK, _bbox
from .price_implication import derived_price_implication
from .view_usage import usage_patch

RULE_VERSION = "quote-rebind-v1"
RULE_SUFFIX = f"+{RULE_VERSION}"
RECEIPT_DIR = ROOT / "data/backlog_repair"

ADMITTED_REVIEW_STATUSES: frozenset[str] = frozenset({
    "verified",
    "code_validated",
    "ready_for_review",
    "review_required",
})

# Contract diagnostics recomputed once evidence is bound. Any OTHER diagnostic
# originally present on the row is preserved verbatim so we never drop unrelated guards.
_RECOMPUTED_DIAGNOSTICS: frozenset[str] = frozenset({
    "quote_not_found_on_page",
    "trade_level_not_in_bound_evidence",
    "spread_leg_not_in_bound_evidence",
    "non_price_topic_cannot_assert_price_direction",
    "invalid_contract_format",
    "contract_not_in_bound_evidence",
    "invalid_horizon_iso_date",
    "horizon_start_after_horizon_end",
    "placeholder_meta_statement_not_view",
    "trading_strategy_missing_action",
    "price_implication_contradicts_price_direction",
    "supply_inventory_polarity_contradiction",
    "negated_direction_contradicts_quote",
    "equity_stock_not_futures_view",
    "footnote_not_analyst_view",
    "technical_levels_only_not_view",
    "historical_price_recap_not_view",
    "price_label_without_view_context",
    "spot_price_recap_not_futures_outlook",
    "cited_forecast_misattributed_to_author",
    "position_advice_without_price_call",
    "steel_sector_call_without_contract_product",
    "profit_outlook_not_target_price",
    "dated_research_title_not_current_view",
    "inventory_contents_entry_requires_body",
    "fundamental_delay_without_price_claim",
    "target_product_conflicts_with_bound_block",
})


def _resolve_root_path(rel_or_abs: str | None) -> Path | None:
    if not rel_or_abs:
        return None
    p = Path(rel_or_abs)
    return p if p.is_absolute() else (PHYSICAL_ROOT / p)


def _find_route_json(bundle_path: str | None) -> Path | None:
    """Locate `route.json` from `bundle_path`, following `parent_bundle_path` chains if needed."""
    cur = _resolve_root_path(bundle_path)
    seen: set[Path] = set()
    for _ in range(6):
        if cur is None or cur in seen:
            return None
        seen.add(cur)
        cand = cur.parent / "route.json"
        if cand.is_file():
            return cand
        if cur.is_file() and cur.name in {"projection.json", "bundle.json"}:
            try:
                data = json.loads(cur.read_bytes())
            except (OSError, ValueError):
                return None
            parent_bp = data.get("parent_bundle_path")
            cur = _resolve_root_path(parent_bp) if isinstance(parent_bp, str) else None
        else:
            return None
    return None


def _load_prepared_pages(pdf_sha256: str, *, artifacts_root: Path | None = None) -> dict[int, dict[str, Any]]:
    parse_dir = (artifacts_root or (PHYSICAL_ROOT / "artifacts")) / pdf_sha256 / "parse"
    if not parse_dir.is_dir():
        return {}
    cands = sorted(parse_dir.glob("*/prepared.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    for path in cands:
        try:
            data = json.loads(path.read_bytes())
            if data.get("sha256") != pdf_sha256:
                continue
            pages = {int(p["page_number"]): p for p in data.get("pages", []) if isinstance(p, dict)}
            if pages:
                return pages
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return {}


def _load_pymupdf_native_pages(pdf_path: str | None) -> dict[int, dict[str, Any]]:
    """Strictly read-only PyMuPDF native block extraction fallback for PDFs without cached parse JSON."""
    path = _resolve_root_path(pdf_path)
    if path is None or not path.is_file():
        return {}
    pages: dict[int, dict[str, Any]] = {}
    try:
        with PYMUPDF_LOCK, pymupdf.open(path) as doc:
            for page in doc:
                pno = page.number + 1
                raw_blocks = page.get_text("blocks", sort=True) or []
                blocks: list[dict[str, Any]] = []
                text_parts: list[str] = []
                for idx, blk in enumerate(raw_blocks):
                    if len(blk) < 5:
                        continue
                    txt = (blk[4] or "").strip() if isinstance(blk[4], str) else ""
                    if not txt:
                        continue
                    blocks.append({
                        "id": f"p{pno}-b{idx}",
                        "bbox": _bbox(blk[:4], page),
                        "text": txt,
                    })
                    text_parts.append(txt)
                pages[pno] = {
                    "page_number": pno,
                    "blocks": blocks,
                    "ocr": {"lines": []},
                    "tables": [],
                    "inline_view_tables": [],
                    "text": "\n".join(text_parts),
                }
    except Exception:
        return {}
    return pages


@lru_cache(maxsize=32)
def load_pdf_pages_readonly(
    pdf_sha256: str,
    bundle_path: str | None = None,
    pdf_path: str | None = None,
    artifacts_root: str | None = None,
) -> tuple[dict[int, dict[str, Any]], str]:
    """Load all available pages for `pdf_sha256` strictly read-only.

    Preference order:
    1. Cached `prepared.json` (complete native blocks, OCR lines, tables, and page text).
    2. Cached `route.json` (reconstructed via `build_pages_from_route`), supplemented by
       read-only PyMuPDF for any page absent from `route.json`.
    3. Read-only PyMuPDF native text extraction from NVMe PDF.

    Returns `(pages_by_num, source_label)`.
    """
    art_root = Path(artifacts_root) if artifacts_root else None
    prep_pages = _load_prepared_pages(pdf_sha256, artifacts_root=art_root)
    if prep_pages:
        return prep_pages, "prepared_json"

    route_path = _find_route_json(bundle_path)
    if route_path is not None:
        try:
            route = json.loads(route_path.read_bytes())
            if route.get("pdf_sha256") == pdf_sha256:
                route_pages, _ = build_pages_from_route(route)
                if route_pages:
                    page_count = int(route.get("page_count") or len(route_pages))
                    if len(route_pages) < page_count and pdf_path:
                        native_pages = _load_pymupdf_native_pages(pdf_path)
                        for pno, npage in native_pages.items():
                            route_pages.setdefault(pno, npage)
                        return route_pages, "route_json+pymupdf"
                    return route_pages, "route_json"
        except (OSError, ValueError, KeyError, TypeError):
            pass

    native_pages = _load_pymupdf_native_pages(pdf_path)
    if native_pages:
        return native_pages, "pymupdf_readonly"
    return {}, "missing_source"


def classify_rebind_tier(evidence: dict[str, Any]) -> str:
    """Classify a bound evidence payload into a human-readable deterministic recovery tier."""
    sk = evidence.get("source_kind") or ""
    if sk == "cross_page_contiguous":
        return "tier2_cross_page_contiguous"
    rk = evidence.get("rebind_kind")
    if rk == "adjacent_page_verbatim":
        return "tier2_adjacent_page_verbatim"
    if rk == "unique_pdf_page_verbatim":
        return "tier2_unique_pdf_page_verbatim"
    if sk == "elided_quote_segments":
        return "tier1_same_page_elided"
    if sk.startswith("ocr_"):
        return "tier1_same_page_ocr"
    if sk == "table_row":
        return "tier1_same_page_table"
    if sk.startswith("native_"):
        return "tier1_same_page_native"
    return "tier1_same_page_text"


def revalidate_rebound_view(
    row: dict[str, Any],
    evidence: dict[str, Any] | None,
    bound_page: dict[str, Any] | None,
    report_products: Sequence[str] | None,
    original_diagnostics: Sequence[str],
) -> list[str]:
    """Run full `luna_digest_v2_contract` validation on a rebound view, preserving all other guards."""
    ev = evidence if (evidence and (evidence.get("matched_text") or "").strip()) else None
    matched_text = (ev or {}).get("matched_text") or ""
    quote_s = row.get("quote") or ""
    errs: list[str] = []

    if ev is None:
        errs.append("quote_not_found_on_page")

    # Preserve any non-recomputed diagnostics originally present on the row.
    for diag in original_diagnostics or ():
        if diag not in _RECOMPUTED_DIAGNOSTICS and diag not in errs:
            errs.append(diag)

    # Trade levels
    levels = [row.get(field) for field in TRADE_LEVEL_FIELDS if row.get(field) is not None]
    if levels:
        for level in levels:
            if not _level_bound_in_evidence(level, quote_s, matched_text):
                errs.append("trade_level_not_in_bound_evidence")
                break

    # Spread legs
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

    # Non-price topic asserting price_direction
    if row.get("topic_slot") != "price" and row.get("price_direction") not in {None, "unknown"}:
        errs.append("non_price_topic_cannot_assert_price_direction")

    # Contract format + bound-evidence presence
    if row.get("contract") is not None:
        c = str(row["contract"]).strip()
        if not _CONTRACT.fullmatch(c):
            errs.append("invalid_contract_format")
        elif ev is not None and not _contract_in_text(c, matched_text):
            errs.append("contract_not_in_bound_evidence")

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
    if row.get("topic_slot") in {"supply", "inventory"} and not _REVERSAL_CUE.search(quote_s):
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

    # Full view guards (footnotes, technical levels, recaps, profit guard, dated refs, delayed refs)
    guard_diags = _view_guard_diagnostics(row, ev, version=VIEW_GUARD_VERSION, page=bound_page)
    for g in guard_diags:
        if g not in errs:
            errs.append(g)

    # Target product conflicts with bound block
    if ev is not None and _target_product_conflicts_with_block(
        row, matched_text, list(report_products) if report_products is not None else None,
    ):
        if not (bound_page is not None and projector_risk_ownership(row, ev, bound_page, version=None)):
            errs.append("target_product_conflicts_with_bound_block")

    # Deduplicate preserving order
    seen: set[str] = set()
    out: list[str] = []
    for d in errs:
        if d not in seen:
            seen.add(d)
            out.append(d)
    return out


def _evidence_page_set(view: dict[str, Any]) -> set[int]:
    ev = view.get("evidence") or {}
    pnos = ev.get("page_numbers")
    if isinstance(pnos, (list, tuple)) and pnos:
        return {int(p) for p in pnos if p is not None}
    ev_pno = ev.get("page_number")
    if ev_pno is not None:
        return {int(ev_pno)}
    pno = view.get("page_number")
    return {int(pno)} if pno is not None else set()


def _normalized_claim_key(record: dict[str, Any]) -> tuple[Any, ...]:
    norm = dict(record)
    for k in ("horizon_start", "horizon_end"):
        v = norm.get(k)
        if isinstance(v, date):
            norm[k] = v.isoformat()
    return _view_claim_key(norm)


def is_duplicate_of_admitted_view(
    candidate: dict[str, Any],
    admitted_views: Sequence[dict[str, Any]] | None,
) -> dict[str, Any] | None:
    """Return the first admitted/occupied view in the same run duplicated by ``candidate``, else ``None``."""
    if not admitted_views:
        return None
    cand_id = candidate.get("item_id")
    cand_key = _normalized_claim_key(candidate)
    cand_prod = (candidate.get("target_product") or "").strip()
    cand_pages = _evidence_page_set(candidate)
    cand_quote = _nfkc_ocr_quote(candidate.get("quote") or "")

    for existing in admitted_views:
        if cand_id is not None and existing.get("item_id") == cand_id:
            continue
        if cand_key == _normalized_claim_key(existing):
            return existing
        exist_prod = (existing.get("target_product") or "").strip()
        if not cand_prod or cand_prod != exist_prod:
            continue
        exist_pages = _evidence_page_set(existing)
        if not (cand_pages & exist_pages):
            continue
        exist_quote = _nfkc_ocr_quote(existing.get("quote") or "")
        if not cand_quote or not exist_quote:
            continue
        if cand_quote == exist_quote:
            return existing
        if min(len(cand_quote), len(exist_quote)) >= 6 and (
            cand_quote in exist_quote or exist_quote in cand_quote
        ):
            return existing
    return None


def evaluate_quote_rebind(
    row: dict[str, Any],
    pages_by_num: dict[int, dict[str, Any]],
    report_products: Sequence[str] | None,
    *,
    existing_admitted_views: Sequence[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Attempt deterministic Tier 1+2+3 verbatim rebinding + full contract re-validation.

    Returns a decision dict with `outcome` in:
    - `"promoted_code_validated"`: quote bound verbatim, ALL contract diagnostics cleared,
      and does not duplicate an already-admitted view in the same run.
    - `"skipped_duplicate_admitted_view"`: quote bound verbatim and valid, but duplicates an
      already-admitted (or already-selected) view in the same run -> NOT promoted.
    - `"bound_blocked_by_other_diags"`: quote bound verbatim, but >=1 other diagnostic remains or fired.
    - `"still_unbound"`: quote did not bind verbatim (kept quarantined in `needs_code_repair`).
    - `"not_applicable"`: row does not have `quote_not_found_on_page`.
    """
    old_diags = list(row.get("diagnostics") or [])
    if "quote_not_found_on_page" not in old_diags:
        return {
            "outcome": "not_applicable",
            "tier": None,
            "repaired_row": None,
            "changes": {},
            "old_diagnostics": old_diags,
            "new_diagnostics": old_diags,
        }

    declared_page = int(row["page_number"])
    quote = row.get("quote") or ""
    ev = bind_quote_across_pdf_pages(quote, pages_by_num, declared_page, allow_elision=True)
    if ev is None:
        return {
            "outcome": "still_unbound",
            "tier": None,
            "repaired_row": None,
            "changes": {},
            "old_diagnostics": old_diags,
            "new_diagnostics": old_diags,
        }

    tier = classify_rebind_tier(ev)
    candidate = deepcopy(row)
    changes: dict[str, dict[str, Any]] = {}
    new_ev = deepcopy(ev)

    bound_pno = int(new_ev.get("page_number") or declared_page)
    if bound_pno != declared_page:
        changes["page_number"] = {"from": declared_page, "to": bound_pno}
        candidate["page_number"] = bound_pno

    if new_ev.get("quote_normalization") == "trailing_punctuation_dropped" and new_ev.get("bound_quote"):
        new_q = new_ev.pop("bound_quote")
        new_ev.pop("quote_normalization", None)
        if new_q != candidate.get("quote"):
            changes["quote"] = {"from": candidate.get("quote"), "to": new_q}
            candidate["quote"] = new_q

    bound_page = pages_by_num.get(bound_pno)
    new_diags = revalidate_rebound_view(
        candidate,
        new_ev,
        bound_page,
        report_products,
        old_diags,
    )

    if not new_diags:
        candidate["evidence"] = new_ev
        dup = is_duplicate_of_admitted_view(candidate, existing_admitted_views)
        if dup is not None:
            return {
                "outcome": "skipped_duplicate_admitted_view",
                "tier": tier,
                "repaired_row": None,
                "changes": changes,
                "old_diagnostics": old_diags,
                "new_diagnostics": [],
                "evidence": new_ev,
                "duplicate_of_item_id": dup.get("item_id"),
            }
        repairs = list(new_ev.get("code_repairs") or [])
        repairs.append({
            "code": "quote_rebinding_repair",
            "rule_version": RULE_VERSION,
            "tier": tier,
            "source_kind": new_ev.get("source_kind"),
            "cleared_diagnostics": [d for d in old_diags if d not in new_diags],
            "changes": changes,
        })
        new_ev["code_repairs"] = repairs
        candidate["evidence"] = new_ev
        candidate["diagnostics"] = []
        candidate["review_status"] = "code_validated"
        candidate["review_reason"] = RULE_VERSION
        candidate["template_statement"] = build_template_statement(candidate)
        return {
            "outcome": "promoted_code_validated",
            "tier": tier,
            "repaired_row": candidate,
            "changes": changes,
            "old_diagnostics": old_diags,
            "new_diagnostics": [],
            "evidence": new_ev,
        }

    return {
        "outcome": "bound_blocked_by_other_diags",
        "tier": tier,
        "repaired_row": None,
        "changes": changes,
        "old_diagnostics": old_diags,
        "new_diagnostics": new_diags,
        "evidence": new_ev,
    }


def _sanitized_example(row: dict[str, Any], decision: dict[str, Any]) -> dict[str, Any]:
    ev = decision.get("evidence") or {}
    return {
        "target_product": row.get("target_product"),
        "topic_slot": row.get("topic_slot"),
        "stance_type": row.get("stance_type"),
        "declared_page": row.get("page_number"),
        "bound_page": ev.get("page_number"),
        "page_numbers": ev.get("page_numbers"),
        "rebound_from_page": ev.get("rebound_from_page"),
        "source_kind": ev.get("source_kind"),
        "block_ids": ev.get("block_ids"),
        "tier": decision.get("tier"),
        "quote": (row.get("quote") or "")[:160],
        "old_diagnostics": decision["old_diagnostics"],
        "new_diagnostics": decision["new_diagnostics"],
        "changes": decision["changes"],
    }


def compute_successor_run_id(pdf_sha256: str, new_runner_version: str, model: str) -> str:
    """Compute the deterministic `run_id` matching `luna_digest_v2_store.compute_run_id`."""
    return "v2-" + _hash({
        "pdf_sha256": pdf_sha256,
        "version": new_runner_version,
        "model": model,
    })[:32]


def materialize_successor_bundle(
    parent_bundle_path: str | Path,
    *,
    parent_run_id: str,
    new_run_id: str,
    new_version: str,
    pdf_sha256: str,
    model: str,
    repaired_rows_by_id: dict[str, dict[str, Any]],
    repairs_audit: dict[str, dict[str, Any]],
    new_counts: dict[str, Any],
    usage_meta: dict[str, Any],
) -> dict[str, Any]:
    """Build a full materialized `bundle.json` compatible with `luna_backlog_patcher.load_parent_bundle()` and `DigestV2Store.import_bundle()`."""
    parent_path = (
        _resolve_root_path(str(parent_bundle_path))
        if isinstance(parent_bundle_path, str)
        else Path(parent_bundle_path)
    )
    if parent_path is None or not parent_path.is_file():
        raise ValueError(f"Parent bundle missing on disk: {parent_bundle_path}")

    base = deepcopy(load_parent_bundle(parent_path))
    if base.get("pdf_sha256") != pdf_sha256:
        raise ValueError(f"Parent bundle pdf_sha256 mismatch: {base.get('pdf_sha256')} != {pdf_sha256}")
    if compute_run_id(base) != parent_run_id:
        raise ValueError(f"Parent bundle run_id mismatch: {compute_run_id(base)} != {parent_run_id}")

    for key in _LEGACY_PROJECTION_KEYS:
        base.pop(key, None)
    for key in _FLATTENED_VERSION_KEYS:
        base.pop(key, None)

    repaired_ids = set(repaired_rows_by_id.keys())
    matched_ids: set[str] = set()
    updated_views: list[dict[str, Any]] = []
    for view in base.get("views", []):
        iid = view.get("item_id")
        rep_row = repaired_rows_by_id.get(iid)
        if rep_row is None:
            updated_views.append(view)
            continue
        matched_ids.add(iid)
        cand = deepcopy(view)
        cand["page_number"] = int(rep_row["page_number"])
        cand["quote"] = rep_row["quote"]
        cand["evidence"] = deepcopy(rep_row.get("evidence") or {})
        cand["diagnostics"] = []
        cand["review_status"] = "code_validated"
        cand["review_reason"] = RULE_VERSION
        cand["template_statement"] = rep_row["template_statement"]
        updated_views.append(cand)

    if matched_ids != repaired_ids:
        missing = sorted(repaired_ids - matched_ids)
        raise ValueError(f"Repaired item_ids missing from parent bundle views: {missing}")

    base["views"] = updated_views
    if isinstance(base.get("repair_needed"), list):
        base["repair_needed"] = [
            item for item in base["repair_needed"] if item.get("item_id") not in repaired_ids
        ]
    base["version"] = new_version
    base["model"] = model
    base["counts"] = dict(new_counts)
    base["usage"] = dict(usage_meta)
    base["parent_bundle_path"] = str(parent_bundle_path)
    base["quote_rebinding_projection"] = {
        "rule_version": RULE_VERSION,
        "parent_run_id": parent_run_id,
        "parent_bundle_path": str(parent_bundle_path),
        "repaired_item_ids": sorted(repaired_ids),
        "repairs": repairs_audit,
    }
    materialized = sanitize_pg_value(base)
    if compute_run_id(materialized) != new_run_id:
        raise ValueError(
            f"Materialized successor run_id mismatch: {compute_run_id(materialized)} != {new_run_id}"
        )
    return materialized


def _query_qnf_rows(
    conn: Any,
    *,
    year: int | None,
    all_years: bool,
    limit_runs: int | None = None,
) -> list[dict[str, Any]]:
    """Read-only scan of `needs_code_repair` views carrying `quote_not_found_on_page`."""
    clauses = [
        "v.review_status = 'needs_code_repair'",
        "v.diagnostics ? 'quote_not_found_on_page'",
    ]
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


def _query_admitted_views_by_run(
    conn: Any,
    run_ids: Sequence[str],
) -> dict[str, list[dict[str, Any]]]:
    """Batch read-only fetch of already-admitted views for duplicate suppression."""
    if not run_ids:
        return {}
    sql = """
        SELECT
            run_id, item_id, page_number, target_product, contract, stance_type,
            topic_slot, assertion_role, attribution_kind, attribution_name,
            horizon_start, horizon_end, statement, quote, evidence, review_status
        FROM ima_reports.digest_v2_views
        WHERE run_id = ANY(%s)
          AND review_status = ANY(%s)
    """
    rows = conn.execute(sql, (list(run_ids), sorted(ADMITTED_REVIEW_STATUSES))).fetchall()
    by_run: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        by_run.setdefault(r["run_id"], []).append(dict(r))
    return by_run


def scan_qnf_backlog(
    store: DigestV2Store,
    *,
    year: int | None = 2025,
    all_years: bool = False,
    max_runs: int | None = None,
    examples_per_tier: int = 3,
    artifacts_root: Path | None = None,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Read-only scan & deterministic Tier 1+2+3 evaluation of `quote_not_found_on_page` views."""
    with store.session() as conn:
        rows = _query_qnf_rows(conn, year=year, all_years=all_years, limit_runs=max_runs)
        candidate_run_ids = sorted({
            r["run_id"] for r in rows if RULE_SUFFIX not in (r.get("runner_version") or "")
        })
        occupied_by_run = _query_admitted_views_by_run(conn, candidate_run_ids)

    overall: Counter[str] = Counter()
    tier_bound: Counter[str] = Counter()
    tier_promoted: Counter[str] = Counter()
    tier_blocked: Counter[str] = Counter()
    tier_duplicate: Counter[str] = Counter()
    blocking_diags: Counter[str] = Counter()
    page_sources: Counter[str] = Counter()
    examples: dict[str, list[dict[str, Any]]] = {}
    runs_seen: set[str] = set()
    runs_already_repaired: set[str] = set()
    plan_by_run: dict[str, dict[str, Any]] = {}
    art_root_str = str(artifacts_root) if artifacts_root is not None else None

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
        is_sole_qnf = old_diags == ["quote_not_found_on_page"]
        if is_sole_qnf:
            overall["sole_qnf_views"] += 1
        else:
            overall["multi_diag_qnf_views"] += 1

        pages_by_num, src_label = load_pdf_pages_readonly(
            row["pdf_sha256"],
            bundle_path=row.get("bundle_path"),
            pdf_path=row.get("pdf_path"),
            artifacts_root=art_root_str,
        )
        page_sources[src_label] += 1
        if not pages_by_num:
            overall["missing_source_pages"] += 1
            overall["still_unbound"] += 1
            continue

        run_occupied = occupied_by_run.setdefault(run_id, [])
        decision = evaluate_quote_rebind(
            row,
            pages_by_num,
            row.get("products") or [],
            existing_admitted_views=run_occupied,
        )
        outcome = decision["outcome"]
        tier = decision["tier"]

        if outcome == "promoted_code_validated":
            overall["bound_total"] += 1
            overall["promoted_code_validated"] += 1
            tier_bound[tier] += 1
            tier_promoted[tier] += 1
            run_occupied.append(decision["repaired_row"])
            bucket_ex = examples.setdefault(tier, [])
            if len(bucket_ex) < examples_per_tier:
                bucket_ex.append(_sanitized_example(row, decision))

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
        elif outcome == "skipped_duplicate_admitted_view":
            overall["bound_total"] += 1
            overall["skipped_duplicate_admitted_view"] += 1
            tier_bound[tier] += 1
            tier_duplicate[tier] += 1
        elif outcome == "bound_blocked_by_other_diags":
            overall["bound_total"] += 1
            overall["bound_blocked_by_other_diags"] += 1
            tier_bound[tier] += 1
            tier_blocked[tier] += 1
            for d in decision["new_diagnostics"]:
                blocking_diags[d] += 1
        else:
            overall["still_unbound"] += 1

    examined = overall["examined_views"]
    bound_total = overall["bound_total"]
    promoted = overall["promoted_code_validated"]
    summary = {
        "rule_version": RULE_VERSION,
        "scope": "all_years" if all_years else f"year_{year}",
        "examined_runs": len(runs_seen),
        "examined_views": examined,
        "sole_qnf_views": overall["sole_qnf_views"],
        "multi_diag_qnf_views": overall["multi_diag_qnf_views"],
        "runs_already_on_rule_version": len(runs_already_repaired),
        "missing_source_pages": overall["missing_source_pages"],
        "bound_total": bound_total,
        "bound_rate_pct": round(100.0 * bound_total / examined, 2) if examined else 0.0,
        "promoted_code_validated": promoted,
        "promoted_rate_pct": round(100.0 * promoted / examined, 2) if examined else 0.0,
        "promoted_runs": len(plan_by_run),
        "skipped_duplicate_admitted_view": overall["skipped_duplicate_admitted_view"],
        "bound_blocked_by_other_diags": overall["bound_blocked_by_other_diags"],
        "still_unbound": overall["still_unbound"],
        "page_sources": dict(page_sources.most_common()),
        "tiers": {
            t: {
                "bound": tier_bound[t],
                "promoted": tier_promoted[t],
                "duplicate_skipped": tier_duplicate[t],
                "blocked": tier_blocked[t],
            }
            for t in sorted(tier_bound)
        },
        "blocking_diagnostics": dict(blocking_diags.most_common(20)),
        "examples": examples,
    }
    return summary, plan_by_run


def _apply_single_run_tx(
    conn: Any,
    run_plan: dict[str, Any],
    *,
    archive_dir: Path,
) -> dict[str, Any]:
    """CAS-safe transactional versioned successor write (`+quote-rebind-v1`) for one PDF SHA."""
    from psycopg.types.json import Jsonb

    pdf_sha = run_plan["pdf_sha256"]
    parent_run_id = run_plan["parent_run_id"]
    parent_version = run_plan["runner_version"]
    model = run_plan["model"]
    if RULE_SUFFIX in parent_version:
        return {"pdf_sha256": pdf_sha, "parent_run_id": parent_run_id, "status": "already_published"}

    new_version = f"{parent_version}{RULE_SUFFIX}"
    new_run_id = compute_successor_run_id(pdf_sha, new_version, model)

    # Exact advisory lock order matching luna_digest_v2_store.py: scale_rebuild shared -> sha exclusive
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
    occupied_views: list[dict[str, Any]] = [
        dict(pv) for pv in parent_views if pv["review_status"] in ADMITTED_REVIEW_STATUSES
    ]
    updated_views: list[dict[str, Any]] = []
    repaired_ids: list[str] = []
    repaired_rows_by_id: dict[str, dict[str, Any]] = {}
    duplicate_skipped_ids: list[str] = []
    for pv in parent_views:
        item_id = pv["item_id"]
        if item_id in repairs and pv["review_status"] == "needs_code_repair":
            dec = repairs[item_id]
            new_row = sanitize_pg_value(dec["repaired_row"])
            merged_row = {**pv, **new_row}
            if is_duplicate_of_admitted_view(merged_row, occupied_views) is not None:
                duplicate_skipped_ids.append(item_id)
                updated_views.append({**pv, "_repaired": False})
                continue
            occupied_views.append(merged_row)
            updated_views.append({**merged_row, "_repaired": True})
            repaired_ids.append(item_id)
            repaired_rows_by_id[item_id] = merged_row
        else:
            updated_views.append({**pv, "_repaired": False})

    if not repaired_ids:
        return {
            "pdf_sha256": pdf_sha,
            "parent_run_id": parent_run_id,
            "new_run_id": new_run_id,
            "status": "skipped_duplicate_admitted_view" if duplicate_skipped_ids else "no_applicable_rows",
            **({"duplicate_skipped_ids": sorted(duplicate_skipped_ids)} if duplicate_skipped_ids else {}),
        }

    new_counts = dict(run_plan.get("counts") or {})
    new_counts["views_total"] = len(updated_views)
    new_counts["views_verified"] = sum(1 for v in updated_views if v["review_status"] == "verified")
    new_counts["views_code_validated"] = sum(1 for v in updated_views if v["review_status"] == "code_validated")
    new_counts["views_review_required"] = sum(1 for v in updated_views if v["review_status"] == "review_required")
    new_counts["repair_needed"] = sum(1 for v in updated_views if v["review_status"] == "needs_code_repair")

    orig_usage = run_plan.get("usage") or {}
    source_usage = orig_usage.get("source_extraction_usage", orig_usage)
    usage_meta = {
        "quote_rebinding_repair": {
            "rule_version": RULE_VERSION,
            "parent_run_id": parent_run_id,
            "repaired_item_ids": sorted(repaired_ids),
            "llm_calls": 0,
        },
        "source_extraction_usage": source_usage,
    }

    repairs_audit = {
        iid: {
            "tier": repairs[iid]["tier"],
            "changes": repairs[iid]["changes"],
            "old_diagnostics": repairs[iid]["old_diagnostics"],
            "new_diagnostics": repairs[iid]["new_diagnostics"],
        }
        for iid in sorted(repaired_ids)
    }
    materialized_bundle = materialize_successor_bundle(
        run_plan["parent_bundle_path"],
        parent_run_id=parent_run_id,
        new_run_id=new_run_id,
        new_version=new_version,
        pdf_sha256=pdf_sha,
        model=model,
        repaired_rows_by_id=repaired_rows_by_id,
        repairs_audit=repairs_audit,
        new_counts=new_counts,
        usage_meta=usage_meta,
    )
    bundle_dest = archive_dir / "bundles" / new_run_id / "bundle.json"
    write_json(bundle_dest, materialized_bundle)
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


def apply_qnf_repair(
    store: DigestV2Store,
    plan_by_run: dict[str, dict[str, Any]],
    *,
    max_runs: int | None = None,
    batch_size: int = 100,
    archive_dir: Path = RECEIPT_DIR,
) -> dict[str, Any]:
    """Apply planned deterministic quote rebindings transactionally with SHA locks & CAS checks."""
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
    receipt_path = archive_dir / f"receipt-quote-rebind-{ts}-apply.json"
    write_json(receipt_path, receipt)
    receipt["receipt_path"] = relative(receipt_path)
    return receipt


def format_human_report(summary: dict[str, Any]) -> str:
    lines = [
        f"=== Quote Rebinding Repair ({summary['rule_version']}) [{summary['scope']}] ===",
        f"Examined: {summary['examined_views']:,} QNF views across {summary['examined_runs']:,} runs "
        f"(sole-QNF={summary['sole_qnf_views']:,}, multi-diag={summary['multi_diag_qnf_views']:,})",
        f"Verbatim bound: {summary['bound_total']:,} ({summary['bound_rate_pct']:.2f}%)",
        f"Promoted to code_validated: {summary['promoted_code_validated']:,} ({summary['promoted_rate_pct']:.2f}%) "
        f"across {summary['promoted_runs']:,} runs",
        f"Skipped as duplicate of admitted view: {summary.get('skipped_duplicate_admitted_view', 0):,}",
        f"Bound but blocked by other diagnostics: {summary['bound_blocked_by_other_diags']:,}",
        f"Still unbound (kept quarantined): {summary['still_unbound']:,}",
        "",
        f"{'Tier':<34} {'Bound':>9} {'Promoted':>9} {'DupSkip':>9} {'Blocked':>9}",
        "-" * 75,
    ]
    for tier, st in summary["tiers"].items():
        lines.append(
            f"{tier:<34} {st['bound']:>9,} {st['promoted']:>9,} {st.get('duplicate_skipped', 0):>9,} {st['blocked']:>9,}"
        )

    if summary.get("blocking_diagnostics"):
        lines.append("")
        lines.append("Top blocking diagnostics (bound views NOT promoted):")
        for diag, cnt in summary["blocking_diagnostics"].items():
            lines.append(f"  - {diag}: {cnt:,}")

    if summary.get("page_sources"):
        lines.append("")
        lines.append(f"Page sources: {summary['page_sources']}")

    return "\n".join(lines)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", default=True, help="Read-only scan & impact breakdown (default).")
    mode.add_argument("--apply", action="store_true", help="Apply versioned CAS-safe projections to PostgreSQL.")
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--year", type=int, default=2025, help="Report year to scan (default: 2025).")
    scope.add_argument("--all", dest="all_years", action="store_true", help="Scan all years.")
    parser.add_argument("--max-runs", type=int, default=None, help="Cap number of runs scanned/applied.")
    parser.add_argument("--batch-size", type=int, default=100, help="Runs per apply batch (default: 100).")
    parser.add_argument("--examples", type=int, default=3, help="Sanitized audit examples per tier.")
    parser.add_argument("--json-out", type=Path, default=None, help="Optional path to write full JSON output.")
    parser.add_argument("--json-only", action="store_true", help="Print only JSON to stdout.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    store = DigestV2Store()
    summary, plan = scan_qnf_backlog(
        store,
        year=args.year,
        all_years=args.all_years,
        max_runs=args.max_runs,
        examples_per_tier=args.examples,
    )
    payload: dict[str, Any] = {"mode": "apply" if args.apply else "dry_run", "summary": summary}
    if args.apply:
        receipt = apply_qnf_repair(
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
