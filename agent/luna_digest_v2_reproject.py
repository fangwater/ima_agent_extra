"""Deterministic zero-call re-projection of stored digest_v2 bundles onto the current contract.

Re-projects stored stage receipts (`text-chunk-*`, `text-views-chunk-*`, `recall-p*`, `p*-text`,
table stages, and cached `view-patch-0`) using `route.json` geometry with strictly ZERO model calls
and ZERO PDF/OCR work. Historical `bundle.json` payloads are archived before any in-place update.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from typing import Any

from .digest_sha_lock import try_sha_lock
from . import page_field_evidence
from .fact_page_reconciliation import reconcile_facts
from .luna_digest_v2_contract import (
    NON_PRICE_DIRECTION_REPAIR_VERSION,
    NON_PRICE_DIRECTION_REPAIR_V2,
    VIEW_GUARD_VERSION,
    SUPPLY_GUARD_VERSIONS,
    VIEW_GUARD_V10, VIEW_GUARD_VERSIONS,
    VERSION as CONTRACT_VERSION,
    materialize_table_facts,
    page_extraction_schema,
    project_page_extraction,
    project_visual_table_facts,
)
from .luna_digest_v2_router import (
    REPORT_EDITION_VERSION, active_report_edition_pages, bind_quote_to_page, compact_text,
)
from .luna_digest_v2_runner import (
    TEXT_VIEWS_VERSION,
    _TEMP_DIR,
    _apply_view_patches,
    _bound_to_declared_page,
    _patch_item_context,
)
from .paths import PHYSICAL_ROOT, read_json, write_json

_CHUNK_RE = re.compile(r"^text(?:-views)?-chunk-\d+(?:-[ab])*$")
_SINGLE_RE = re.compile(r"^p(\d+)-text$")
_RECALL_RE = re.compile(r"^recall-p(\d+)$")


def _load_cached_page_texts(sha: str, *, artifacts_root: Path | None = None) -> dict[int, str]:
    """Read raw `page['text']` from cached `prepared.json` if present (0 PDF/OCR calls)."""
    parse_dir = (artifacts_root or (PHYSICAL_ROOT / "artifacts")) / sha / "parse"
    if not parse_dir.is_dir():
        return {}
    candidates = sorted(parse_dir.glob("*/prepared.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not candidates:
        return {}
    prepared = read_json(candidates[0])
    return {p["page_number"]: (p.get("text") or "") for p in prepared.get("pages", [])}


def build_pages_from_route(route: dict[str, Any]) -> tuple[dict[int, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Reconstruct prepared-compatible page and table dicts from `route.json` (zero PDF/OCR IO)."""
    tables_by_page: dict[int, list[dict[str, Any]]] = defaultdict(list)
    tables_by_id: dict[str, dict[str, Any]] = {}
    for tt in route.get("table_tasks", []):
        payload = tt.get("payload") or {}
        rows = []
        for r in payload.get("rows") or []:
            if isinstance(r, dict) and r.get("cells"):
                rows.append(r["cells"])
            elif isinstance(r, list):
                rows.append(r)
        tbl = {
            "id": tt["table_id"],
            "page_number": tt["page_number"],
            "bbox": payload.get("bbox"),
            "rows": rows,
        }
        tables_by_page[tt["page_number"]].append(tbl)
        tables_by_id[tt["table_id"]] = tbl

    pages: dict[int, dict[str, Any]] = {}
    for pt in route.get("page_tasks", []):
        pno = pt["page_number"]
        raw_blocks = pt.get("all_blocks") or pt.get("blocks") or []
        blocks = [
            {
                "id": b.get("id") or b.get("block_id") or f"p{pno}-b{i}",
                "bbox": b.get("bbox"),
                "text": b.get("text") or "",
            }
            for i, b in enumerate(raw_blocks)
        ]
        ocr_lines = [{**ln, "id": ln.get("ocr_id")} for ln in (pt.get("ocr_lines") or [])]
        inline_tables = []
        for t_idx, itbl in enumerate(pt.get("inline_view_tables") or []):
            rows = []
            for r in itbl:
                if isinstance(r, dict) and r.get("cells"):
                    rows.append(r["cells"])
                elif isinstance(r, list):
                    rows.append(r)
            inline_tables.append({"id": f"p{pno}-itbl{t_idx}", "rows": rows})
        all_tables = tables_by_page.get(pno, []) + inline_tables
        # Never include OCR lines in `page['text']` so step-6 `page_text_match` cannot bypass OCR column geometry.
        text_parts = [b["text"].strip() for b in blocks if b["text"].strip()]
        for tbl in all_tables:
            for row in tbl.get("rows", []):
                rtxt = " ".join(
                    (c.get("text") or "").strip()
                    for c in row
                    if isinstance(c, dict) and (c.get("text") or "").strip()
                )
                if rtxt:
                    text_parts.append(rtxt)
        pages[pno] = {
            "page_number": pno,
            "blocks": blocks,
            "ocr": {"lines": ocr_lines, "reading_order": "xy_cut"},
            "tables": all_tables,
            "inline_view_tables": pt.get("inline_view_tables") or [],
            "text": "\n".join(text_parts),
        }
    return pages, tables_by_id


def _leaf_extraction_stages(stages_dir: Path) -> list[tuple[str, dict[str, Any]]]:
    if not stages_dir.exists():
        return []
    returned: dict[str, dict[str, Any]] = {}
    for d in sorted(stages_dir.iterdir()):
        rp = d / "receipt.json"
        if not d.is_dir() or not rp.exists():
            continue
        rec = read_json(rp)
        if rec.get("status") == "returned" and isinstance(rec.get("response"), dict):
            returned[d.name] = rec
    return [
        (name, rec)
        for name, rec in returned.items()
        if not (_CHUNK_RE.match(name) and (f"{name}-a" in returned or f"{name}-b" in returned))
    ]


def reproject_bundle_dir(
    bundle_dir: str | Path,
    *,
    report_products: list[str] | None = None,
    apply_cached_view_patch: bool = True,
    view_guard_version: str | None = None,
) -> dict[str, Any]:
    """Deterministically re-project `bundle_dir` from stored receipts with 0 model/OCR calls."""
    bdir = Path(bundle_dir)
    old_bundle = read_json(bdir / "bundle.json")
    if "revision_projection" in old_bundle:
        from .historical_revision_projection import replay_projection

        return replay_projection(old_bundle)
    if "history_claim_projection" in old_bundle:
        from .history_claim_projection import replay_projection

        return replay_projection(old_bundle)
    if "page_field_projection" in old_bundle:
        from .repair_page_fields import replay_projection

        return replay_projection(old_bundle)
    if "report_edition_projection" in old_bundle:
        from .report_edition_projection import replay_projection

        return replay_projection(old_bundle)
    if "view_recovery_projection" in old_bundle:
        from .recover_pending_views import replay_projection

        return replay_projection(old_bundle)
    if "non_price_projection" in old_bundle:
        from .repair_non_price_directions import replay_projection

        return replay_projection(old_bundle)
    if view_guard_version is None:
        view_guard_version = old_bundle.get("view_guard_version")
    if view_guard_version not in (None, *VIEW_GUARD_VERSIONS):
        raise ValueError(f"Unsupported view guard version: {view_guard_version!r}")
    view_repair_version = old_bundle.get("view_repair_version")
    if view_repair_version not in {None, NON_PRICE_DIRECTION_REPAIR_VERSION, NON_PRICE_DIRECTION_REPAIR_V2}:
        raise ValueError(f"Unsupported view repair version: {view_repair_version!r}")
    report_edition_version = old_bundle.get("report_edition_version")
    if report_edition_version not in {None, REPORT_EDITION_VERSION}:
        raise ValueError(f"Unsupported report edition version: {report_edition_version!r}")
    if not str(old_bundle.get("admission_mode") or "").endswith("_no_review"):
        raise ValueError("Zero-call re-projection only supports single-pass (*_no_review) bundles")
    route = read_json(bdir / "route.json")
    from .section_bylines import TAIL_VERSION, TAIL_VERSION_KEY
    if old_bundle.get(TAIL_VERSION_KEY) not in {None, TAIL_VERSION} or route.get(TAIL_VERSION_KEY) != old_bundle.get(TAIL_VERSION_KEY):
        raise ValueError("Tail section byline version differs between bundle and route")
    if (report_edition_version == REPORT_EDITION_VERSION
            and route.get("report_edition_version") != report_edition_version):
        raise ValueError("Report edition version differs between bundle and route")
    sha = old_bundle["pdf_sha256"]
    pages, tables_by_id = build_pages_from_route(route)
    pages = active_report_edition_pages(pages, route, report_edition_version)
    if old_bundle.get("page_field_version"):
        version = old_bundle["page_field_version"]
        if (version not in page_field_evidence.VERSIONS or route.get("page_field_version") != version
                or route.get("pdf_sha256") != sha):
            raise ValueError("Archived page field geometry differs from the bundle")
        for task in route["page_tasks"]:
            if task["page_number"] in pages:
                pages[task["page_number"]].update(
                    page_field_version=version, outlook_words=task.get("outlook_words", []),
                )
    from . import fresh_page_text_evidence, historical_issue_date_facts, historical_percentage_change, source_bound_view_sections
    from . import historical_dated_ocr_cells, view_projection_policy
    from .fact_projection_policy import QUARTERLY_COMPARISON, STRUCTURE_KEY, STRUCTURE_V11, OPTION_REFERENCE_VERSIONS, STRUCTURE_VERSIONS, apply_source_structure

    exact_pages = old_bundle.get("page_field_version") == page_field_evidence.V10_VERSION
    quarterly_guard = old_bundle.get("quarterly_fact_comparison_version")
    if (quarterly_guard not in {None, QUARTERLY_COMPARISON}
            or bool(quarterly_guard) != (QUARTERLY_COMPARISON in old_bundle["version"].split("+")[1:])
            or (quarterly_guard and not exact_pages)):
        raise ValueError("Quarterly comparison guard differs from the archived projection")
    page_text_guard = old_bundle.get(fresh_page_text_evidence.VERSION_KEY)
    if (page_text_guard not in {None, fresh_page_text_evidence.VERSION}
            or route.get(fresh_page_text_evidence.VERSION_KEY) != page_text_guard
            or bool(page_text_guard) != (fresh_page_text_evidence.VERSION in old_bundle["version"].split("+")[1:])
            or (page_text_guard and not exact_pages)):
        raise ValueError("Page-text fact evidence guard differs from the archived projection")
    issue_date_guard = old_bundle.get(historical_issue_date_facts.VERSION_KEY)
    if (issue_date_guard not in {None, historical_issue_date_facts.VERSION}
            or route.get(historical_issue_date_facts.VERSION_KEY) != issue_date_guard
            or bool(issue_date_guard) != (historical_issue_date_facts.VERSION in old_bundle["version"].split("+")[1:])
            or (issue_date_guard and not (quarterly_guard and page_text_guard))):
        raise ValueError("Issue-date fact exclusion guard differs from the archived projection")
    percentage_guard = old_bundle.get(historical_percentage_change.VERSION_KEY)
    if (percentage_guard not in {None, historical_percentage_change.VERSION}
            or route.get(historical_percentage_change.VERSION_KEY) != percentage_guard
            or bool(percentage_guard) != (historical_percentage_change.VERSION in old_bundle["version"].split("+")[1:])
            or (percentage_guard and not issue_date_guard)):
        raise ValueError("Percentage-change fact rule differs from the archived projection")
    dated_grid = old_bundle.get(historical_dated_ocr_cells.VERSION_KEY)
    if (dated_grid not in (None, historical_dated_ocr_cells.VERSION)
            or route.get(historical_dated_ocr_cells.VERSION_KEY) != dated_grid
            or bool(dated_grid) != (historical_dated_ocr_cells.VERSION in old_bundle["version"].split("+")[1:])
            or (dated_grid and not percentage_guard)):
        raise ValueError("Dated OCR table fact rule differs from the archived projection")
    structure = old_bundle.get(STRUCTURE_KEY)
    if (structure not in (None, *STRUCTURE_VERSIONS) or structure != route.get(STRUCTURE_KEY)
            or [v for v in old_bundle["version"].split("+")[1:] if v in STRUCTURE_VERSIONS] != ([structure] if structure else [])
            or (structure and not dated_grid)):
        raise ValueError("Source structure fact rule differs from the archived projection")
    scanned_return_prepared_ref = None
    if structure in STRUCTURE_VERSIONS[STRUCTURE_VERSIONS.index(STRUCTURE_V11):]:
        from .scanned_futures_return import REFERENCE_KEY
        from .scanned_basis_prepared import load_scanned_basis_prepared_ref

        if REFERENCE_KEY not in route or REFERENCE_KEY not in old_bundle or old_bundle[REFERENCE_KEY] != route[REFERENCE_KEY]:
            raise ValueError("Scanned futures return source identity differs from the archived route")
        scanned_return_prepared_ref = route[REFERENCE_KEY]
        if scanned_return_prepared_ref:
            load_scanned_basis_prepared_ref(scanned_return_prepared_ref)
    option_reference_prepared_ref = None
    if structure in OPTION_REFERENCE_VERSIONS:
        from . import option_volatility_state
        from .scanned_basis_prepared import load_scanned_basis_prepared_ref

        key = option_volatility_state.REFERENCE_KEY
        if key not in route or key not in old_bundle or old_bundle[key] != route[key]:
            raise ValueError("Option volatility evidence differs from the archived extraction")
        option_reference_prepared_ref = route[key]
        if option_reference_prepared_ref:
            load_scanned_basis_prepared_ref(option_reference_prepared_ref)
    view_section_guard = old_bundle.get(source_bound_view_sections.VERSION_KEY)
    if (view_section_guard not in (None, *view_projection_policy.VERSIONS)
            or route.get(source_bound_view_sections.VERSION_KEY) != view_section_guard
            or [v for v in old_bundle["version"].split("+")[1:] if v in view_projection_policy.VERSIONS]
               != ([view_section_guard] if view_section_guard else [])
            or (view_section_guard and view_guard_version != VIEW_GUARD_V10)):
        raise ValueError("Source-bound view section guard differs from the archived projection")
    if view_section_guard in view_projection_policy.SPREAD_VERSIONS:
        from .scanned_basis_reconciliation import PREPARED_REF_KEY
        from .scanned_basis_prepared import load_scanned_basis_prepared_ref

        if PREPARED_REF_KEY not in route or old_bundle.get(PREPARED_REF_KEY) != route[PREPARED_REF_KEY]:
            raise ValueError("Scanned basis source identity differs from the archived route")
        if route[PREPARED_REF_KEY]:
            load_scanned_basis_prepared_ref(route[PREPARED_REF_KEY])
    if view_section_guard in view_projection_policy.ITG_SOURCE_VERSIONS:
        from .itg_daily_strategy_ordinary import REFERENCE_KEY
        from .scanned_basis_prepared import load_scanned_basis_prepared_ref

        if REFERENCE_KEY not in route or route[REFERENCE_KEY] != old_bundle.get(REFERENCE_KEY):
            raise ValueError("ITG strategy prepared source differs from the archived route")
        if route[REFERENCE_KEY]:
            load_scanned_basis_prepared_ref(route[REFERENCE_KEY])
    if view_section_guard in view_projection_policy.PINNED_VERSIONS:
        report_products = view_projection_policy.pinned_products(old_bundle, report_products)
        if route.get("projection_report_products") != report_products:
            raise ValueError("Source-bound report products differ from their archived route")
    from . import scoped_patch_review_policy
    from .view_projection_policy import REQUEST_COPIES, REQUEST_COPIES_KEY
    patch_policy = scoped_patch_review_policy.pinned(old_bundle, old_bundle["version"].split("+")[1:])
    if route.get(scoped_patch_review_policy.KEY) != patch_policy:
        raise ValueError("Scoped patch review policy differs from the archived route")
    copies_guard = old_bundle.get(REQUEST_COPIES_KEY)
    if (copies_guard not in (None, REQUEST_COPIES) or route.get(REQUEST_COPIES_KEY) != copies_guard
            or bool(copies_guard) != (REQUEST_COPIES in old_bundle["version"].split("+")[1:])
            or (copies_guard and not exact_pages)):
        raise ValueError("Request-page duplicate rule differs from the archived projection")
    if exact_pages:
        from .luna_digest_initial import _hash
        saved = route.get("projection_pages")
        if not isinstance(saved, list) or _hash(saved) != old_bundle.get("projection_pages_sha256"):
            raise ValueError("Pinned projection pages differ from the extraction bundle")
        pages = {page["page_number"]: page for page in saved}
        if any(page.get("quarterly_fact_comparison_version") != quarterly_guard for page in saved):
            raise ValueError("Archived page has a different quarterly comparison policy")
        if len(pages) != len(saved) or pages != active_report_edition_pages(pages, route, report_edition_version):
            raise ValueError("Pinned projection pages conflict with the active report edition")
        tables_by_id = {t["id"]: t for p in pages.values() for t in p.get("tables", [])}
    if view_guard_version in SUPPLY_GUARD_VERSIONS:
        from .bound_view_recovery import with_publisher_page
        if route.get("pdf_sha256") == sha:
            pages = with_publisher_page(pages, sha)
    for pno, raw_txt in ({} if exact_pages else _load_cached_page_texts(sha)).items():
        if pno in pages:
            pages[pno]["text"] = raw_txt
    active_version = old_bundle["version"]
    views_only = active_version.partition("+")[0] == TEXT_VIEWS_VERSION.partition("+")[0]

    all_facts: list[dict[str, Any]] = []
    all_views: list[dict[str, Any]] = []
    visual_gaps: list[dict[str, Any]] = []
    seen_f: set[str] = set()
    seen_v: set[str] = set()
    seen_g: set[str] = set()

    def _add_proj(pno: int, proj: dict[str, Any]) -> None:
        for f in proj.get("facts", []):
            if f["item_id"] not in seen_f:
                seen_f.add(f["item_id"])
                all_facts.append(f)
        for v in proj.get("views", []):
            if v["item_id"] not in seen_v:
                seen_v.add(v["item_id"])
                all_views.append(v)
        for g in proj.get("visual_gaps", []):
            gap = {"page_number": pno, **g}
            gk = json.dumps(gap, ensure_ascii=False, sort_keys=True)
            if gk not in seen_g:
                seen_g.add(gk)
                visual_gaps.append(gap)

    def _rehome(quote: str, declared: int, chunk_pnos: list[int], *, allow_elision: bool = False, view=None) -> int:
        if declared not in pages or _bound_to_declared_page(quote, pages[declared], allow_elision, view, view_guard_version):
            return declared
        if len(compact_text(quote)) < 8:
            return declared
        hits = [
            o for o in chunk_pnos
            if o != declared and o in pages and bind_quote_to_page(quote, pages[o], allow_elision=allow_elision) is not None
        ]
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            return declared
        adj_hits = [
            adj for adj in (declared - 1, declared + 1)
            if adj in pages and adj not in chunk_pnos
            and bind_quote_to_page(quote, pages[adj], allow_elision=allow_elision) is not None
        ]
        if len(adj_hits) == 1:
            return adj_hits[0]
        if allow_elision and declared != 1 and 1 in pages and 1 not in chunk_pnos:
            all_hits = [
                p for p in pages
                if bind_quote_to_page(quote, pages[p], allow_elision=allow_elision) is not None
            ]
            if all_hits == [1]:
                return 1
        return declared

    stages_dir = bdir / "stages"
    for name, rec in _leaf_extraction_stages(stages_dir):
        resp = rec["response"]
        if _CHUNK_RE.match(name):
            req_p = stages_dir / name / "request.json"
            prompt = (read_json(req_p).get("prompt") or "") if req_p.exists() else ""
            chunk_pnos = sorted({int(m) for m in re.findall(r'"page_number":(\d+)', prompt)}) or sorted(
                {p.get("page_number") for p in resp.get("pages") or [] if isinstance(p.get("page_number"), int)}
            )
            by_target: dict[int, dict[str, Any]] = {}
            seen_pages: set[int] = set()
            for p_resp in resp.get("pages") or []:
                pno = p_resp.get("page_number")
                if pno not in chunk_pnos or pno in seen_pages or pno not in pages:
                    continue
                seen_pages.add(pno)
                role = p_resp.get("page_role", "mixed")
                bucket = by_target.setdefault(pno, {"page_role": role, "facts": [], "views": [], "visual_gaps": []})
                bucket["page_role"] = role
                for raw_f in ([] if views_only else (p_resp.get("facts") or [])):
                    t = _rehome(raw_f.get("quote", ""), pno, chunk_pnos)
                    by_target.setdefault(t, {"page_role": role, "facts": [], "views": [], "visual_gaps": []})["facts"].append(raw_f)
                for raw_v in (p_resp.get("views") or []):
                    t = _rehome(raw_v.get("quote", ""), pno, chunk_pnos, allow_elision=True, view=raw_v)
                    by_target.setdefault(t, {"page_role": role, "facts": [], "views": [], "visual_gaps": []})["views"].append(raw_v)
                if not views_only:
                    bucket["visual_gaps"].extend(p_resp.get("visual_gaps") or [])
            for t in sorted(by_target):
                if t in pages:
                    _add_proj(t, project_page_extraction(
                        by_target[t], pages[t], sha, report_products=report_products,
                        view_repair_version=view_repair_version, view_guard_version=view_guard_version,
                    ))
        elif m_rec := _RECALL_RE.match(name):
            pno = int(m_rec.group(1))
            recalled: list[dict[str, Any]] = []
            for p_resp in resp.get("pages") or []:
                if p_resp.get("page_number") in (None, pno):
                    recalled.extend(p_resp.get("views") or [])
            if pno in pages:
                _add_proj(
                    pno,
                    project_page_extraction(
                        {"page_role": "viewpoint_summary", "facts": [], "views": recalled, "visual_gaps": []},
                        pages[pno], sha, report_products=report_products,
                        view_repair_version=view_repair_version, view_guard_version=view_guard_version,
                    ),
                )
        elif m_single := _SINGLE_RE.match(name):
            pno = int(m_single.group(1))
            if pno in pages:
                _add_proj(pno, project_page_extraction(
                    resp, pages[pno], sha, report_products=report_products,
                    view_repair_version=view_repair_version, view_guard_version=view_guard_version,
                ))

    # Optional table tasks (for full/tiered-long single-pass bundles)
    table_order = old_bundle.get("summary_table_tasks") or []
    allowed_tables = set(table_order)
    for ttask in route.get("table_tasks", []):
        tid = ttask["task_id"]
        if allowed_tables and tid not in allowed_tables:
            continue
        stage = tid + "-visual" if exact_pages and ttask.get("mode") == "visual_table" else tid
        rec_p = stages_dir / stage / "receipt.json"
        if not rec_p.exists():
            continue
        rec = read_json(rec_p)
        if rec.get("status") != "returned" or not isinstance(rec.get("response"), dict):
            continue
        pno = ttask["page_number"]
        tbl = tables_by_id.get(ttask["table_id"])
        if pno not in pages or tbl is None:
            continue
        if ttask.get("mode") == "visual_table":
            expanded = project_visual_table_facts(rec["response"], tbl, pages[pno], sha, report_products=report_products)
        else:
            expanded = materialize_table_facts(tbl, rec["response"], pages[pno], sha, report_products=report_products)
        for f in expanded["facts"]:
            if f["item_id"] not in seen_f:
                seen_f.add(f["item_id"])
                all_facts.append(f)

    excluded_claims = []
    interval_pending = {}
    if old_bundle.get("page_field_version") in page_field_evidence.CLAIM_REVIEW_VERSIONS:
        from .claim_review import review_extraction_claims
        claim_options = dict(report_products=report_products, view_repair_version=view_repair_version,
                             view_guard_version=view_guard_version)
        all_facts, all_views, excluded_claims, interval_pending = review_extraction_claims(
            all_facts, all_views, route, sha, claim_options, pdf=old_bundle.get("pdf_path"),
            version=old_bundle["page_field_version"],
        )

    if exact_pages:
        from .fresh_claim_evidence_v10 import reconcile_initial_facts
        all_facts = reconcile_initial_facts(all_facts, pages, old_bundle["pdf_path"], sha, claim_options)

    if page_text_guard:
        all_facts = fresh_page_text_evidence.reconcile_initial_facts(
            all_facts, pages, old_bundle["pdf_path"], sha, claim_options,
        )

    if percentage_guard:
        all_facts = historical_percentage_change.reconcile_initial_facts(
            all_facts, pages, old_bundle["pdf_path"], sha, report_products,
        )

    if issue_date_guard:
        all_facts, metadata_exclusions = historical_issue_date_facts.exclude_initial_facts(
            all_facts, old_bundle["pdf_path"], sha,
        )
        excluded_claims.extend(metadata_exclusions)

    if dated_grid:
        all_facts = historical_dated_ocr_cells.reconcile_dated_ocr_facts(all_facts, pages, old_bundle["pdf_path"], sha,
                                                                        claim_options)
    dated_close_prepared_ref = None
    from .fact_projection_policy import STRUCTURE_V32, STRUCTURE_V33

    if structure in (STRUCTURE_V32, STRUCTURE_V33):
        from .printed_dated_close_comparison import REFERENCE_KEY
        from .scanned_basis_prepared import load_scanned_basis_prepared_ref

        if REFERENCE_KEY not in route:
            raise ValueError("Dated close projection has no pinned original OCR reference")
        dated_close_prepared_ref = route[REFERENCE_KEY]
        if dated_close_prepared_ref:
            load_scanned_basis_prepared_ref(dated_close_prepared_ref)
    if structure:
        visual_tasks = route.get("table_tasks", [])
        if table_order:
            by_task = {task["task_id"]: task for task in visual_tasks}
            visual_tasks = [by_task[task_id] for task_id in table_order if task_id in by_task]
        all_facts, legends = apply_source_structure(all_facts, pages, old_bundle["pdf_path"], sha, report_products, structure,
                                                    scanned_return_prepared_ref=scanned_return_prepared_ref, visual_tasks=visual_tasks,
                                                    option_reference_prepared_ref=option_reference_prepared_ref,
                                                    dated_close_prepared_ref=dated_close_prepared_ref)
        excluded_claims.extend(legends)
    if view_section_guard:
        all_views = source_bound_view_sections.reconcile_initial_views(
            all_views, pages, old_bundle["pdf_path"], sha,
            {"report_products": report_products, "view_guard_version": view_guard_version},
        )

    if view_section_guard in view_projection_policy.PINNED_VERSIONS:
        from .view_field_reconciliation import reconcile_initial_views
        all_views = reconcile_initial_views(all_views, pages, old_bundle["pdf_path"], sha, report_products,
                                            view_guard_version, run_review=False, section_version=view_section_guard, route=route)

    if view_section_guard in view_projection_policy.METHOD_NOTE_VERSIONS:
        from .historical_view_method_note import exclude_initial_views
        all_views, method_exclusions = exclude_initial_views(all_views, pages, old_bundle["pdf_path"], sha)
        excluded_claims.extend(method_exclusions)
    if view_section_guard in view_projection_policy.VOLATILITY_RISK_VERSIONS:
        from .cached_view_evidence import load_cached_view_pages
        from . import divider_risk_exclusions, divider_source_scope

        broader = view_section_guard in view_projection_policy.DIVIDER_SOURCE_SCOPE_VERSIONS
        candidate = divider_source_scope.candidate if broader else divider_risk_exclusions.candidate
        selected = {task["page_number"] for task in route["page_tasks"]} & pages.keys()
        selected.difference_update(task["page_number"] for task in route.get("skipped_pages", ()))
        selected_pages = {number: page for number, page in pages.items() if number in selected}
        tables = {row["page_number"] for row in all_views if row["page_number"] in selected_pages
                  and candidate(row) and (row.get("evidence") or {}).get("source_kind") == "table_row"}
        if tables:
            selected_pages.update(load_cached_view_pages(
                bdir / "route.json", sha, page_numbers=tables, include_table_geometry=True,
            ))
        if broader:
            physical = {number: None for number in range(1, old_bundle["page_count"] + 1)}
            alternate_pages = active_report_edition_pages(physical, route, report_edition_version)
            all_views, divider_exclusions = divider_source_scope.reconcile(
                all_views, selected_pages, old_bundle["pdf_path"], sha, selected,
                alternate_pages=alternate_pages.keys(),
                with_short_context=view_section_guard in view_projection_policy.DIVIDER_SHORT_CONTEXT_VERSIONS,
            )
        else:
            all_views, divider_exclusions = divider_risk_exclusions.exclude_initial_views(
                all_views, selected_pages, old_bundle["pdf_path"], sha,
            )
        excluded_claims.extend(divider_exclusions)

    for item in all_facts + all_views:
        if item.get("review_status") == "ready_for_review" and not item.get("diagnostics"):
            item["review_status"] = "code_validated"
            item["review_reason"] = "single_pass_code_validated"

    patch_outcomes: list[dict[str, Any]] = []
    vp_receipt = stages_dir / "view-patch-0" / "receipt.json"
    if apply_cached_view_patch and vp_receipt.exists():
        vp_rec = read_json(vp_receipt)
        if vp_rec.get("status") == "returned" and isinstance(vp_rec.get("response"), dict):
            from .caption_strategy_location import DIAGNOSTIC as CAPTION_STRATEGY_SCOPE
            from .divider_source_scope import REBIND_DIAGNOSTIC
            from .itg_daily_strategy_product_hold import patch_protected as itg_product_hold_protected
            from .limited_price_projection import patch_protected

            from .native_driver_projection import has_receipt as native_driver_receipt

            flagged = [
                v for v in all_views
                if v.get("stance_type") in {"price_outlook", "trading_strategy"}
                and v["review_status"] == "needs_code_repair"
                and v["page_number"] in pages and not native_driver_receipt(v) and not patch_protected(v)
                and not (view_section_guard in view_projection_policy.ITG_PRODUCT_HOLD_VERSIONS
                         and itg_product_hold_protected(v))
                and not {REBIND_DIAGNOSTIC, CAPTION_STRATEGY_SCOPE}.intersection(v.get("diagnostics") or ())
            ][:12]
            if flagged:
                fields = tuple(page_extraction_schema()["properties"]["views"]["items"]["properties"])
                patch_input = [_patch_item_context(v, pages[v["page_number"]], fields) for v in flagged]
                all_views, patch_outcomes = _apply_view_patches(
                    all_views, patch_input, vp_rec["response"], pages, sha, report_products,
                    run_review=False, view_repair_version=view_repair_version,
                    view_guard_version=view_guard_version,
                )

    field_version = old_bundle.get("page_field_version")
    hits = old_bundle.get("duplicate_quote_pages")
    if field_version in page_field_evidence.VERSIONS[1:] and not isinstance(hits, dict):
        raise ValueError("Archived duplicate evidence is missing")
    all_facts, duplicate_facts = reconcile_facts(all_facts, pages, field_version, native_hits=hits or {})
    if field_version in page_field_evidence.CLAIM_REVIEW_VERSIONS:
        from .cross_page_claim_recovery import apply_review
        reconciled = apply_review({"facts": all_facts, "audit": []}, pages, sha, claim_options, old_bundle.get("pdf_path"), admitted=True)
        all_facts = reconciled["facts"]
        duplicate_facts.extend(reconciled.get("duplicates", []))

    if field_version in (page_field_evidence.V9_VERSION, page_field_evidence.V10_VERSION):
        from .claim_review import merge_view_copies
        view_result = {"views": all_views, "exclusions": excluded_claims}
        merge_view_copies(view_result, pages)
        all_views = view_result["views"]
        if exact_pages:
            from .fresh_claim_evidence_v10 import merge_fresh_view_copies
            all_views, copies = merge_fresh_view_copies(all_views, pages)
            excluded_claims.extend(copies)

    if interval_pending:
        from .claim_review import merge_interval_summaries
        intervals = {"facts": all_facts, "duplicates": duplicate_facts}
        merge_interval_summaries(intervals, interval_pending)
        all_facts = intervals["facts"]

    if copies_guard:
        from .historical_quote_claim_identity import reconcile_request_page_duplicates
        all_facts, all_views, copied_facts, copied_views = reconcile_request_page_duplicates(
            all_facts, all_views, pages, old_bundle["pdf_path"], sha, bdir / "route.json", claim_options)
        duplicate_facts.extend(copied_facts)
        excluded_claims.extend(copied_views)
    repair_needed = [x for x in all_facts + all_views if x.get("diagnostics")]
    cv_facts = [f for f in all_facts if f["review_status"] == "code_validated"]
    cv_views = [v for v in all_views if v["review_status"] == "code_validated"]
    prev_contract = old_bundle.get("fact_contract_version")
    updated = {
        **old_bundle,
        **({"view_guard_version": view_guard_version} if view_guard_version is not None else {}),
        **({"fact_contract_version": CONTRACT_VERSION} if (not views_only or old_bundle.get("fact_contract_version") is not None) else {}),
        "view_patch_outcomes": patch_outcomes,
        "counts": {
            **old_bundle.get("counts", {}),
            "facts_total": len(all_facts),
            "facts_verified": 0,
            "facts_code_validated": len(cv_facts),
            "views_total": len(all_views),
            "views_verified": 0,
            "views_code_validated": len(cv_views),
            "repair_needed": len(repair_needed),
            "visual_gaps": len(visual_gaps),
        },
        **({"duplicate_facts": duplicate_facts} if old_bundle.get("page_field_version") in page_field_evidence.VERSIONS[1:] else {}),
        **({"source_exclusions": excluded_claims} if old_bundle.get("page_field_version") in page_field_evidence.CLAIM_REVIEW_VERSIONS else {}),
        "facts": all_facts,
        "views": all_views,
        "repair_needed": repair_needed,
        "visual_gaps": visual_gaps,
        "reprojection_meta": {
            "previous_fact_contract_version": prev_contract,
            "contract_version": CONTRACT_VERSION,
            "reprojected_at": datetime.now(timezone.utc).isoformat(),
            "zero_model_calls": True,
        },
    }
    return updated


def apply_reprojection(
    bundle_dir: str | Path,
    *,
    report_products: list[str] | None = None,
    write_bundle: bool = False,
    store: Any = None,
) -> dict[str, Any]:
    """Re-project one bundle under `try_sha_lock`, archiving prior `bundle.json` before writing."""
    bdir = Path(bundle_dir)
    sha = read_json(bdir / "bundle.json")["pdf_sha256"]
    with try_sha_lock(sha) as locked:
        if not locked:
            return {"status": "locked_elsewhere", "pdf_sha256": sha}
        old_bundle = read_json(bdir / "bundle.json")
        new_bundle = reproject_bundle_dir(bdir, report_products=report_products)
        if write_bundle:
            prev_ver = old_bundle.get("fact_contract_version") or "pre-reproject"
            archive_path = bdir / f"bundle.archive.{prev_ver}.json"
            if not archive_path.exists() and prev_ver != CONTRACT_VERSION:
                write_json(archive_path, old_bundle, temp_dir=_TEMP_DIR)
            write_json(bdir / "bundle.json", new_bundle, temp_dir=_TEMP_DIR)
        if store is not None:
            if not write_bundle:
                raise ValueError("store import requires write_bundle=True so bundle.json matches DB")
            store.import_bundle(bdir / "bundle.json", dry_run=False)
    return {
        "status": "reprojected",
        "pdf_sha256": sha,
        "before_counts": old_bundle.get("counts", {}),
        "after_counts": new_bundle["counts"],
    }


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Zero-call re-projection of single-pass digest_v2 bundles.")
    ap.add_argument("bundle_dirs", nargs="*", help="Explicit bundle directories to re-project")
    ap.add_argument("--events-jsonl", help="JSONL events file with runner_version and pdf_sha256")
    ap.add_argument("--write-bundle", action="store_true", help="Archive prior bundle.json and write updated bundle.json")
    ap.add_argument("--import-db", action="store_true", help="Also upsert into DigestV2Store (requires --write-bundle)")
    args = ap.parse_args(argv)

    from .luna_digest_v2_store import DigestV2Store
    from .paths import ROOT

    dirs: list[Path] = [Path(p) for p in args.bundle_dirs]
    if args.events_jsonl:
        seen = set()
        for line in Path(args.events_jsonl).read_text().splitlines():
            if not line.strip():
                continue
            ev = json.loads(line)
            sha = ev["pdf_sha256"]
            if sha in seen:
                continue
            seen.add(sha)
            cand = ROOT / "data" / "digest_v2" / ev["runner_version"] / sha
            if (cand / "bundle.json").exists():
                dirs.append(cand)

    store = DigestV2Store() if args.import_db else None
    products_by_sha: dict[str, list[str]] = {}
    if dirs:
        try:
            s_check = store or DigestV2Store()
            with s_check.session() as con:
                shas = [read_json(d / "bundle.json")["pdf_sha256"] for d in dirs]
                rows = con.execute(
                    "SELECT sha256, array_agg(DISTINCT p) AS products FROM ima_reports.reports r, "
                    "unnest(coalesce(r.products, '{}'::text[])) p WHERE sha256 = ANY(%s) GROUP BY sha256",
                    (shas,),
                ).fetchall()
                products_by_sha = {
                    (r["sha256"] if isinstance(r, dict) else r[0]): sorted((r["products"] if isinstance(r, dict) else r[1]) or [])
                    for r in rows
                }
        except Exception:
            products_by_sha = {}

    summary = {"total": len(dirs), "reprojected": 0, "locked": 0, "before_facts_ok": 0, "after_facts_ok": 0,
               "facts_total": 0, "before_views_ok": 0, "after_views_ok": 0, "after_views_total": 0, "before_views_total": 0}
    for d in dirs:
        sha = read_json(d / "bundle.json")["pdf_sha256"]
        res = apply_reprojection(
            d, report_products=products_by_sha.get(sha), write_bundle=args.write_bundle, store=store,
        )
        if res["status"] != "reprojected":
            summary["locked"] += 1
            continue
        summary["reprojected"] += 1
        bc, ac = res["before_counts"], res["after_counts"]
        summary["before_facts_ok"] += bc.get("facts_code_validated", 0)
        summary["after_facts_ok"] += ac.get("facts_code_validated", 0)
        summary["facts_total"] += ac.get("facts_total", 0)
        summary["before_views_ok"] += bc.get("views_code_validated", 0)
        summary["before_views_total"] += bc.get("views_total", 0)
        summary["after_views_ok"] += ac.get("views_code_validated", 0)
        summary["after_views_total"] += ac.get("views_total", 0)
    print(json.dumps({"contract_version": CONTRACT_VERSION, **summary}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
