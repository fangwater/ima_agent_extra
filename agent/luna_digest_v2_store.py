"""Transactional, repeatable PostgreSQL storage for luna_digest_v2 bundles."""
from __future__ import annotations

import argparse
from datetime import date
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import random
import threading
import time
from typing import Any

from .aluminum_inventory_series_scope import retain_stored_normalization
from .fact_projection_policy import ALUMINUM_SERIES_STRUCTURE_VERSIONS
from .luna_digest_v2_contract import (
    NON_PRICE_DIRECTION_REPAIR_V2, NON_PRICE_DIRECTION_REPAIR_VERSION, VIEW_GUARD_VERSION,
    TRADE_VIEW_FIELDS, VIEW_GUARD_VERSIONS, VIEW_OUTPUT_SCHEMA_VERSION,
)
from .luna_digest_v2_fact_norm import NORM_FIELDS, enrich_fact_normalization, resolve_fact_asof
from .report_identity import extract_report_identity
from .luna_digest_v2_labels import load_report_identities_from_db, preserve_unresolved_byline
from .horizon_source_date import first_page_issue_date, matching_page_quote_ids
from .luna_digest_v2_router import REPORT_EDITION_VERSION
from .luna_digest_v2_scale_sync import SCALE_SCHEMA_PATH, has_scale_tables, sync_single_sha_in_tx
from .horizon_v4_overlay import (
    INDEPENDENT_ISSUE_RULE, ISSUE_RULE_KEY, refresh_horizon_v4_overrides, run_issue_rule,
)
from .luna_digest_initial import _hash
from .byline_credentials import identity_cache_versions
from .ocr_single_credential_byline import cache_is_current
from .price_implication import derived_price_implication
from .view_usage import usage_patch
from .section_bylines import TAIL_VERSION, TAIL_VERSION_KEY, pdf_section_bylines
from . import section_headline_bylines
from .paths import ROOT, local_path, read_json, sanitize_pg_value, sha256
from .storage import AnalysisStore
from .page_field_evidence import CURRENT_VERSION as CURRENT_PAGE_FIELD_VERSION, VERSIONS as PAGE_FIELD_VERSIONS

VERSION = "luna-digest-v2-store-v2"
SCHEMA_PATH = ROOT / "db/digest_v2_schema.sql"
# Cap concurrent PG connections per worker process so 48-worker digestion bursts
# wait cleanly in Python RAM instead of exhausting max_connections or lock_timeout.
_IMPORT_RO_SEMAPHORE = threading.Semaphore(8)
_IMPORT_WRITE_SEMAPHORE = threading.Semaphore(2)


def _storage_version(bundle: dict[str, Any]) -> str:
    # Older archives (including published repair projections) used the original
    # identity scheme. Their run IDs are referenced by receipts and annotations.
    identity_version = bundle.get("run_identity_version", 1)
    if identity_version not in (1, 2):
        raise ValueError(f"Unsupported run identity version: {identity_version!r}")
    repair = bundle.get("view_repair_version") if identity_version == 2 else None
    if identity_version == 2 and not repair:
        raise ValueError("Version 2 run identity requires a pinned view repair version")
    return "+".join(filter(None, (bundle["version"], bundle.get("view_output_schema_version"),
                                  bundle.get("view_guard_version"), bundle.get("report_edition_version"), repair,
                                  bundle.get("page_field_version"),
                                  bundle.get(section_headline_bylines.VERSION_KEY),
                                  bundle.get(ISSUE_RULE_KEY), bundle.get(TAIL_VERSION_KEY))))


def compute_run_id(bundle: dict[str, Any]) -> str:
    return "v2-" + _hash({
        "pdf_sha256": bundle["pdf_sha256"],
        "version": _storage_version(bundle),
        "model": bundle["model"],
    })[:32]


def compatible_storage_versions(runner_version: str) -> list[str]:
    families = [runner_version, f"{runner_version}+{VIEW_OUTPUT_SCHEMA_VERSION}"]
    versions = families + [f"{family}+{guard}" for guard in VIEW_GUARD_VERSIONS for family in families]
    versions += [f"{version}+{REPORT_EDITION_VERSION}" for version in versions]
    versions += [f"{version}+{repair}" for version in versions
                 for repair in (NON_PRICE_DIRECTION_REPAIR_VERSION, NON_PRICE_DIRECTION_REPAIR_V2)]
    versions += [f"{version}+{field}" for version in versions for field in PAGE_FIELD_VERSIONS]
    versions += [f"{version}+{section_headline_bylines.VERSION}" for version in versions]
    current = "+".join((
        runner_version, VIEW_OUTPUT_SCHEMA_VERSION, VIEW_GUARD_VERSION, REPORT_EDITION_VERSION,
        NON_PRICE_DIRECTION_REPAIR_VERSION, CURRENT_PAGE_FIELD_VERSION,
        section_headline_bylines.VERSION, INDEPENDENT_ISSUE_RULE,
    ))
    return [*versions, current, f"{current}+{TAIL_VERSION}"]


def _parse_decimal(val: Any) -> Decimal | None:
    if val is None or val == "":
        return None
    try:
        d = Decimal(str(val))
    except (InvalidOperation, ValueError):
        return None
    return d if d.is_finite() else None


def _parse_date(val: Any) -> date | None:
    if val is None or val == "":
        return None
    try:
        return date.fromisoformat(str(val))
    except ValueError:
        return None


def _normalization_values(fact: dict[str, Any]) -> tuple:
    return tuple(_parse_decimal(fact[key]) if key == "value_std" else fact[key] for key in NORM_FIELDS)


def _guard_legacy_projection_edition(bundle: dict[str, Any], projection: dict[str, Any]) -> str | None:
    """Reject a fresh legacy projection that admits a historical daily tail page.

    Call only after projection_state handles already-published and superseded
    results. The archived replay payload is left unchanged.
    """
    if projection.get("report_edition_version"):
        return
    selected = set(projection.get("item_ids") or ())
    admitted = [v for v in bundle.get("views", []) if v.get("item_id") in selected
                and v.get("review_status") == "code_validated" and int(v.get("page_number") or 0) > 1]
    if not admitted:
        return
    from .recover_pending_views import _historical_edition_cutoff, _route_for

    parent_path = local_path(projection["parent_bundle"])
    parent = read_json(parent_path)
    if parent.get("pdf_sha256") != bundle.get("pdf_sha256"):
        raise ValueError("Legacy projection parent has a different source SHA")
    route_path = _route_for(parent_path, parent)
    cutoff = _historical_edition_cutoff(local_path(parent["pdf_path"]), route_path,
                                        bundle["pdf_sha256"], max(v["page_number"] for v in admitted))
    if cutoff is not None and any(v["page_number"] >= cutoff for v in admitted):
        return "historical_daily_edition"
    return None


def _guard_legacy_projection_v9_views(bundle: dict[str, Any], projection: dict[str, Any]) -> str | None:
    """Apply two new semantic exclusions before publishing an old projection.

    This does not alter the archived projection or its replay. Only selected
    decisions newly marked code_validated are checked against their pinned route.
    """
    selected = set(projection.get("item_ids") or ())
    admitted = [v for v in bundle.get("views", []) if v.get("item_id") in selected
                and v.get("review_status") == "code_validated"]
    if not admitted:
        return None
    from .cost_profit_price_guard import profit_outlook_without_target_price

    if any(profit_outlook_without_target_price(v) for v in admitted):
        return "profit_outlook_not_target_price"

    # The archived route is authoritative for native block IDs.
    dated_candidates = []
    for view in admitted:
        evidence = view.get("evidence") or {}
        number = view.get("page_number")
        block_ids = evidence.get("block_ids") or []
        if (evidence.get("source_kind") in {"native_block", "native_adjacent_blocks"}
                and evidence.get("page_number") == number and block_ids
                and all(isinstance(block_id, str) and block_id for block_id in block_ids)):
            dated_candidates.append(view)
    if not dated_candidates:
        return None

    from .dated_research_reference import dated_research_reference_binding
    from .luna_digest_v2_reproject import build_pages_from_route
    from .recover_pending_views import _route_for

    parent_path = local_path(projection["parent_bundle"])
    parent = read_json(parent_path)
    if parent.get("pdf_sha256") != bundle.get("pdf_sha256"):
        raise ValueError("Legacy projection parent has a different source SHA")
    route = read_json(_route_for(parent_path, parent))
    if route.get("pdf_sha256") != bundle["pdf_sha256"]:
        raise ValueError("Legacy projection route has a different source SHA")
    page_numbers = {v["page_number"] for v in dated_candidates}
    route["page_tasks"] = [task for task in route.get("page_tasks", [])
                           if task.get("page_number") in page_numbers]
    route["table_tasks"] = [task for task in route.get("table_tasks", [])
                            if task.get("page_number") in page_numbers]
    pages, _ = build_pages_from_route(route)
    for view in dated_candidates:
        if dated_research_reference_binding(view, pages.get(view["page_number"])):
            return "dated_research_title_not_current_view"
    return None


def _guard_unpublished_v10_views(bundle, projection):
    from .cached_view_evidence import load_cached_view_pages
    from .delayed_fundamental_price_guard import is_delayed_fundamental_price_candidate
    from .luna_digest_v2_contract import (
        INVENTORY_GUARD_VERSIONS, SUPPLY_GUARD_VERSIONS, VIEW_GUARD_V10, _reference_view_diagnostics,
    )
    from .recover_pending_views import _route_for
    from .supply_balance_only import is_supply_balance_only_claim, supply_balance_only_patch

    if bundle.get("view_guard_version") == VIEW_GUARD_V10:
        return None  # The store has already reproduced every selected v10 decision.
    selected = set(projection.get("item_ids") or ())
    candidates = []
    for view in bundle.get("views", []):
        if view.get("item_id") not in selected or view.get("review_status") != "code_validated":
            continue
        persistent = (view.get("topic_slot") == "supply" and "供需过剩" in (view.get("quote") or "")
                      and is_supply_balance_only_claim(view, persistent_surplus=True)
                      and not is_supply_balance_only_claim(view))
        contents = (view.get("topic_slot") == "inventory" and (view.get("evidence") or {}).get("source_kind") == "native_block"
                    and any(mark in (view.get("quote") or "") for mark in ("：", ":")))
        if persistent or contents or is_delayed_fundamental_price_candidate(view):
            candidates.append((view, persistent))
    if not candidates:
        return None
    parent_path = local_path(projection["parent_bundle"])
    route = _route_for(parent_path, read_json(parent_path))
    guard = bundle.get("view_guard_version")
    pages = load_cached_view_pages(
        route, bundle["pdf_sha256"], pinned_sources=projection.get("sources"),
        page_numbers={v["page_number"] for v, _ in candidates},
        include_table_geometry=guard in INVENTORY_GUARD_VERSIONS and not projection.get("source_guards_only"),
        include_ocr_confidence=guard in SUPPLY_GUARD_VERSIONS and not projection.get("source_guards_only"),
    )
    for view, persistent in candidates:
        page = pages.get(view["page_number"])
        if not page:
            return "source_page_required_for_v10_recheck"
        diagnostics = _reference_view_diagnostics(view, view.get("evidence") or {}, page)
        if diagnostics:
            return diagnostics[0]
        if persistent:
            proposal = supply_balance_only_patch(view, page, projection.get("products"), persistent_surplus=True)
            if not proposal or proposal[0]:
                return "supply_balance_fields_not_bound"
    return None


def _page_projection_state(conn, bundle: dict[str, Any], run_id: str, *, lock: bool) -> str | None:
    """Check the current run and its stored facts and views before publishing a page projection."""
    meta = (bundle.get("revision_projection") or bundle.get("history_claim_projection")
            or bundle.get("page_field_projection") or bundle["report_edition_projection"])
    sha = bundle["pdf_sha256"]
    if lock:
        conn.execute("SELECT pg_advisory_xact_lock_shared(hashtext('ima_reports.digest_v2.scale_rebuild'))")
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('ima_reports.digest_v2.sha:' || %s))", (sha,))
    current = conn.execute(
        "SELECT run_id,products FROM ima_reports.digest_v2_latest_runs WHERE pdf_sha256=%s"
        + (" FOR UPDATE" if lock else ""), (sha,)
    ).fetchone()
    if current and current["run_id"] == run_id:
        return "already_published"
    if not current or current["run_id"] != meta["parent_run"]:
        return "parent_superseded"
    parent_path = local_path(meta["parent_bundle"])
    if sha256(parent_path) != meta["parent_sha256"]:
        raise ValueError("Page projection parent bundle checksum differs")
    parent = read_json(parent_path)
    if parent["pdf_sha256"] != sha or compute_run_id(parent) != meta["parent_run"]:
        raise ValueError("Page projection parent run differs")
    if meta.get("rule_version") == "revision-projection-v1-scoped-patch-admission":
        from .scoped_patch_publication_guard import check_live_scope
        check_live_scope(conn, meta, parent, lock=lock)
    if "products" in meta and set(current["products"] or ()) != set(meta["products"] or ()):
        return "parent_products_changed"

    from .repair_non_price_directions import VIEW_FIELDS, _check_parent_fact_rows

    stored_facts = conn.execute(
        "SELECT * FROM ima_reports.digest_v2_facts WHERE run_id=%s", (meta["parent_run"],)
    ).fetchall()
    _check_parent_fact_rows(stored_facts, parent.get("facts", []))
    stored_views = conn.execute(
        "SELECT * FROM ima_reports.digest_v2_views WHERE run_id=%s", (meta["parent_run"],)
    ).fetchall()
    originals = {v["item_id"]: v for v in parent.get("views", [])}
    if len(originals) != len(parent.get("views", [])) or len(stored_views) != len(originals):
        raise ValueError("Stored parent view item set differs from its bundle")
    checked_fields = (*VIEW_FIELDS, "page_number", "template_statement",
                      "review_status", "review_reason", "diagnostics", "evidence")
    for row in stored_views:
        old = originals.get(row["item_id"])
        if old is None:
            raise ValueError("Stored parent view item set differs from its bundle")
        for field in checked_fields:
            actual = row[field]
            expected = old.get(field)
            if isinstance(actual, date):
                actual = actual.isoformat()
            if field in {"horizon_start", "horizon_end"}:
                parsed = _parse_date(expected)
                expected = parsed.isoformat() if parsed is not None else None
            if field == "evidence" and expected is None:
                expected = {}
            if field in {"diagnostics", "driver_tags"} and expected is None:
                expected = []
            if actual != expected:
                raise ValueError(f"Stored parent view {row['item_id']} differs on {field}")
    return None


def _archived_projection_parent_state(conn, bundle: dict[str, Any], run_id: str, *, lock: bool) -> str | None:
    """Keep an archived parent retry from displacing its published successor."""
    sha = bundle["pdf_sha256"]
    current = conn.execute(
        "SELECT l.run_id,b.runner_version FROM ima_reports.digest_v2_latest_runs l "
        "JOIN ima_reports.digest_v2_runs b ON b.run_id=l.run_id WHERE l.pdf_sha256=%s"
        + (" FOR UPDATE OF l" if lock else ""), (sha,)
    ).fetchone()
    if not current or current["run_id"] == run_id:
        return None
    if not any(marker in current["runner_version"] for marker in
               ("+revision-projection-v", "+report-edition-projection-v", "+page-field-projection-v", "+history-claim-projection-v", "+cached-view-recovery-v",
                "+non-price-direction-repair-v", "+pending-price-field-v")):
        return None
    if not conn.execute("SELECT 1 FROM ima_reports.digest_v2_runs WHERE run_id=%s", (run_id,)).fetchone():
        return None
    descendant = current["run_id"]
    edition_seen = False
    v10_seen = False
    seen = set()
    while descendant not in seen:
        seen.add(descendant)
        row = conn.execute("SELECT bundle_path FROM ima_reports.digest_v2_runs WHERE run_id=%s",
                           (descendant,)).fetchone()
        if not row:
            return None
        path = local_path(row["bundle_path"])
        archived = read_json(path)
        if archived.get("pdf_sha256") != sha or compute_run_id(archived) != descendant:
            raise ValueError("Latest projection archive differs from stored run")
        meta = (archived.get("revision_projection") or archived.get("history_claim_projection") or archived.get("page_field_projection") or archived.get("report_edition_projection")
                or archived.get("view_recovery_projection") or archived.get("non_price_projection"))
        if not meta:
            return None
        if archived.get("report_edition_projection"):
            edition_seen = True
        if (archived.get("view_recovery_projection")
                and archived.get("view_guard_version") == "bound-view-guards-v10"):
            v10_seen = True
        parent_path = local_path(meta["parent_bundle"])
        if sha256(parent_path) != meta["parent_sha256"]:
            raise ValueError("Projection ancestor bundle checksum differs")
        parent = read_json(parent_path)
        if parent.get("pdf_sha256") != sha or compute_run_id(parent) != meta["parent_run"]:
            raise ValueError("Projection ancestor run differs")
        descendant = meta["parent_run"]
        if descendant == run_id:
            return ("archived_edition_parent" if edition_seen else
                    "archived_v10_parent" if v10_seen else "archived_repair_parent")
    raise ValueError("Projection ancestry contains a cycle")


_PRICE_ANNOTATION_INPUTS = (
    "quote", "statement", "review_status", "price_implication", "condition_text",
    "stance_type", "target_product", "price_direction", "direction", "topic_slot", "contract",
    "page_number", "attribution_kind", "evidence", "subject", "strategy_action",
)
_USAGE_PRODUCT_INPUTS = ("target_product", "subject", "statement", "quote", "contract", "page_number",
                         "topic_slot", "long_leg", "short_leg", "strategy_action", "evidence")
_USAGE_WORDING_INPUTS = (
    "quote", "statement", "attribution_kind", "condition_text", "stance_type", "review_status",
    "conviction", "strategy_action", "target_product", "page_number",
    "contract", "long_leg", "short_leg", "entry_zone", "stop_loss", "target_zone", "evidence",
)


def _usage_on_reimport(view, products, previous, report_date=None, source_date_kind=None):
    """Recompute labels, retaining saved decisions whose claim and evidence still match."""
    patch = usage_patch({**view, "products": products, "source_report_date": report_date,
                         "source_date_kind": source_date_kind})
    if not previous:
        return patch
    prod, context, conviction, action = patch or (None, False, None, None)
    if ((previous["product"] is not None or previous["context_only"])
            and all(previous.get(k) == view.get(k) for k in _USAGE_PRODUCT_INPUTS)):
        prod, context = previous["product"], previous["context_only"]
    if all(previous.get(k) == view.get(k) for k in (*_USAGE_WORDING_INPUTS, "diagnostics")):
        conviction = previous["usage_conviction"] or conviction
        action = previous["usage_strategy_action"] or action
    return (prod, context, conviction, action) if prod or context or conviction or action else None


def _carry_v10_projection_annotations(conn, bundle: dict[str, Any], projection: dict[str, Any],
                                      run_id: str) -> None:
    """Preserve untouched DB annotations; rederive only inputs changed by v10."""
    from psycopg.types.json import Jsonb

    parent_run = projection["parent_run"]
    changed = set(projection.get("item_ids") or ())
    parent = read_json(local_path(projection["parent_bundle"]))
    old_by_id = {view["item_id"]: view for view in parent["views"]}
    new_by_id = {view["item_id"]: view for view in bundle["views"]}
    if changed - (old_by_id.keys() & new_by_id.keys()):
        raise ValueError("Projection changed item set differs from parent")
    ids = sorted(changed)
    parent_annotations = {row["item_id"]: row for row in conn.execute(
        "SELECT item_id,derived_implication_v1,section_byline_v1 FROM ima_reports.digest_v2_views "
        "WHERE run_id=%s AND item_id=ANY(%s)", (parent_run, ids)).fetchall()}
    parent_usage = {row["item_id"]: row for row in conn.execute(
        "SELECT * FROM ima_reports.digest_v2_usage_v1 WHERE run_id=%s AND item_id=ANY(%s)",
        (parent_run, ids)).fetchall()}
    generated_usage = {row["item_id"]: row for row in conn.execute(
        "SELECT * FROM ima_reports.digest_v2_usage_v1 WHERE run_id=%s AND item_id=ANY(%s)",
        (run_id, ids)).fetchall()}

    # Unchanged items carry exact DB values, including NULL and absent usage.
    conn.execute("""
        UPDATE ima_reports.digest_v2_views v SET
            derived_implication_v1=p.derived_implication_v1,
            section_byline_v1=p.section_byline_v1
        FROM ima_reports.digest_v2_views p
        WHERE p.run_id=%s AND v.run_id=%s AND p.item_id=v.item_id
          AND NOT (v.item_id=ANY(%s))
    """, (parent_run, run_id, ids))
    conn.execute("DELETE FROM ima_reports.digest_v2_usage_v1 WHERE run_id=%s", (run_id,))
    conn.execute("""
        INSERT INTO ima_reports.digest_v2_usage_v1
            (run_id,item_id,product,context_only,conviction,strategy_action)
        SELECT %s,u.item_id,u.product,u.context_only,u.conviction,u.strategy_action
        FROM ima_reports.digest_v2_usage_v1 u
        JOIN ima_reports.digest_v2_views v ON v.run_id=%s AND v.item_id=u.item_id
        WHERE u.run_id=%s AND NOT (u.item_id=ANY(%s))
    """, (run_id, run_id, parent_run, ids))

    for item_id in ids:
        old, new = old_by_id[item_id], new_by_id[item_id]
        annotation = parent_annotations[item_id]
        old_evidence, new_evidence = old.get("evidence") or {}, new.get("evidence") or {}
        price_same = (all(old.get(key) == new.get(key) for key in _PRICE_ANNOTATION_INPUTS)
                      and old_evidence.get("matched_text") == new_evidence.get("matched_text")
                      and old.get("diagnostics") == new.get("diagnostics"))
        byline_same = (old.get("quote") == new.get("quote")
                       and old.get("page_number") == new.get("page_number")
                       and old_evidence.get("block_ids") == new_evidence.get("block_ids")
                       and old_evidence.get("bboxes") == new_evidence.get("bboxes")
                       and old.get("attribution_kind") == new.get("attribution_kind")
                       and old.get("attribution_name") == new.get("attribution_name"))
        if (annotation["section_byline_v1"] or {}).get("version") in {section_headline_bylines.VERSION, TAIL_VERSION}:
            byline_same = (byline_same
                           and old.get("target_product") == new.get("target_product")
                           and old.get("review_status") == new.get("review_status")
                           and old_evidence.get("page_number") == new_evidence.get("page_number")
                           and old_evidence.get("matched_text") == new_evidence.get("matched_text"))
        if price_same or byline_same:
            conn.execute("""
                UPDATE ima_reports.digest_v2_views SET
                    derived_implication_v1=CASE WHEN %s THEN %s ELSE derived_implication_v1 END,
                    section_byline_v1=CASE WHEN %s THEN %s ELSE section_byline_v1 END
                WHERE run_id=%s AND item_id=%s
            """, (price_same, annotation["derived_implication_v1"], byline_same,
                  Jsonb(annotation["section_byline_v1"]) if annotation["section_byline_v1"] is not None else None,
                  run_id, item_id))

        # Product scope and author wording have different dependency sets.
        # A withdrawn view keeps a valid product patch but loses stale advice.
        product_same = all(old.get(key) == new.get(key) for key in _USAGE_PRODUCT_INPUTS)
        wording_same = (all(old.get(key) == new.get(key) for key in _USAGE_WORDING_INPUTS)
                        and old_evidence.get("matched_text") == new_evidence.get("matched_text")
                        and old_evidence.get("page_number") == new_evidence.get("page_number")
                        and old.get("diagnostics") == new.get("diagnostics"))
        parent_row = parent_usage.get(item_id)
        generated = generated_usage.get(item_id)
        product_source = parent_row if product_same else generated
        wording_source = parent_row if wording_same else generated
        if product_source is None and wording_source is None:
            continue
        product = product_source["product"] if product_source else None
        context_only = (product_source["context_only"] if product_source else
                        generated["context_only"] if generated else False)
        conviction = wording_source["conviction"] if wording_source else None
        action = wording_source["strategy_action"] if wording_source else None
        if not (product is not None or conviction is not None or action is not None
                or (parent_row is not None and product_same and context_only)):
            continue
        conn.execute("""
            INSERT INTO ima_reports.digest_v2_usage_v1
                (run_id,item_id,product,context_only,conviction,strategy_action)
            VALUES (%s,%s,%s,%s,%s,%s)
        """, (run_id, item_id, product, context_only, conviction, action))


class DigestV2Store:
    def __init__(self, connection=None, *, session_factory=None):
        self._store = AnalysisStore(connection=connection)
        self._session_factory = session_factory

    def session(self):
        if self._session_factory is not None:
            return self._session_factory()
        return self._store.session()

    def migrate(self, *, include_scale: bool = True) -> dict[str, Any]:
        ddl = SCHEMA_PATH.read_text(encoding="utf-8")
        scale_ddl = SCALE_SCHEMA_PATH.read_text(encoding="utf-8") if include_scale and SCALE_SCHEMA_PATH.is_file() else None
        with self.session() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(hashtext('ima_reports.digest_v2.schema'))")
            conn.execute(ddl)
            if scale_ddl:
                conn.execute(scale_ddl)
        return {"schema": "digest_v2", "scale": bool(scale_ddl), "status": "migrated"}

    def migrate_scale(self) -> dict[str, Any]:
        ddl = SCALE_SCHEMA_PATH.read_text(encoding="utf-8")
        with self.session() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(hashtext('ima_reports.digest_v2.scale_schema'))")
            conn.execute(ddl)
        return {"schema": "digest_v2_scale", "status": "migrated"}

    def import_bundle(
        self,
        bundle_path: str | Path,
        *,
        dry_run: bool = False,
        defer_scale_sync: bool = False,
    ) -> dict[str, Any]:
        from psycopg.types.json import Jsonb

        path = local_path(bundle_path)
        raw_bundle = read_json(path)
        tail_version = raw_bundle.get(TAIL_VERSION_KEY)
        if tail_version not in {None, TAIL_VERSION}:
            raise ValueError(f"Unsupported tail section byline version: {tail_version!r}")
        headline_version = raw_bundle.get(section_headline_bylines.VERSION_KEY)
        if headline_version not in {None, section_headline_bylines.VERSION}:
            raise ValueError(f"Unsupported section byline version: {headline_version!r}")
        revision_projection = raw_bundle.get("revision_projection")
        history_projection = raw_bundle.get("history_claim_projection")
        edition_projection = raw_bundle.get("report_edition_projection") if not history_projection else None
        field_projection = raw_bundle.get("page_field_projection") if not history_projection else None
        projection = (revision_projection or history_projection or field_projection or edition_projection or raw_bundle.get("view_recovery_projection")
                      or raw_bundle.get("non_price_projection"))
        v10_view_projection = bool(revision_projection or history_projection or (
            (field_projection or raw_bundle.get("view_recovery_projection"))
            and raw_bundle.get("view_guard_version") == "bound-view-guards-v10"
        ))
        if revision_projection:
            from .historical_revision_projection import replay_projection
            replay_projection(raw_bundle)
        elif history_projection:
            from .history_claim_projection import replay_projection
            replay_projection(raw_bundle)
        elif field_projection:
            from .repair_page_fields import replay_projection
            replay_projection(raw_bundle)
        elif edition_projection:
            from .report_edition_projection import replay_projection
            replay_projection(raw_bundle)
        elif "view_recovery_projection" in raw_bundle:
            from .recover_pending_views import replay_projection
            replay_projection(raw_bundle)
        elif projection:
            from .repair_non_price_directions import replay_projection
            replay_projection(raw_bundle)
        bundle = sanitize_pg_value(raw_bundle)
        pdf_sha = bundle["pdf_sha256"]
        run_id = compute_run_id(bundle)
        rel_bundle = str(path.relative_to(ROOT))
        facts = list({f["item_id"]: f for f in bundle.get("facts", [])}.values())
        views = list({v["item_id"]: v for v in bundle.get("views", [])}.values())
        source_issue_date = None
        dated_view_ids = set()
        dated_candidates = []
        for view in views:
            if view.get("conviction") == "moderate" and view.get("stance_type") == "price_outlook":
                quote = "".join((view.get("quote") or "").split())
                if "大概率" in quote and (view.get("contract") or "主力连续合约" in quote):
                    dated_candidates.append(view)
        if dated_candidates:
            source_pdf = local_path(bundle["pdf_path"])
            if sha256(source_pdf) != pdf_sha:
                raise ValueError("Bundle PDF checksum differs from original source")
            source_issue_date, _ = first_page_issue_date(source_pdf)
            if source_issue_date:
                dated_view_ids = set(matching_page_quote_ids(source_pdf, dated_candidates))

        # Pre-check metadata & extract PDF identity outside the write lock so PyMuPDF I/O never holds DB locks.
        precomputed_identity = None
        if not dry_run:
            with _IMPORT_RO_SEMAPHORE:
                with self.session() as ro_conn:
                    meta_row = ro_conn.execute(
                        """
                        SELECT
                            f.sha256,
                            (SELECT max(r.report_date) FROM ima_reports.reports r WHERE r.sha256 = f.sha256) AS report_date,
                            (SELECT min(r.title) FROM ima_reports.reports r WHERE r.sha256 = f.sha256) AS title,
                            (SELECT array_agg(DISTINCT r.publisher) FILTER (WHERE r.publisher IS NOT NULL AND r.publisher <> '')
                             FROM ima_reports.reports r WHERE r.sha256 = f.sha256) AS publishers,
                            (SELECT array_agg(DISTINCT p ORDER BY p)
                             FROM ima_reports.reports r, unnest(r.products) AS p
                             WHERE r.sha256 = f.sha256) AS products
                        FROM ima_reports.files f
                        WHERE f.sha256 = %s
                        """,
                        (pdf_sha,),
                    ).fetchone()
                    if meta_row is None:
                        raise ValueError(f"PDF sha256 {pdf_sha} is not registered in ima_reports.files")
                    db_cached = (
                        load_report_identities_from_db(ro_conn, [pdf_sha]).get(pdf_sha)
                        if has_scale_tables(ro_conn)
                        else None
                    )
            if db_cached and (v10_view_projection or cache_is_current(
                db_cached, identity_cache_versions(meta_row["products"]), bundle["pdf_path"], pdf_sha,
            )):
                precomputed_identity = db_cached
            else:
                fn_date = meta_row["report_date"].isoformat() if isinstance(meta_row["report_date"], date) else None
                precomputed_identity = extract_report_identity(
                    bundle["pdf_path"],
                    pdf_sha,
                    title=meta_row["title"],
                    db_publishers=list(meta_row["publishers"] or []),
                    products=list(meta_row["products"] or []),
                    filename_date=fn_date,
                    conn=None,
                    persist_file_cache=False,
                )

                if preserve_unresolved_byline(db_cached, precomputed_identity):
                    precomputed_identity = db_cached

        section_bylines = {}
        if (not v10_view_projection and precomputed_identity is not None and not precomputed_identity.get("analyst_name")
                and precomputed_identity.get("byline_status") in (None, "section_or_roster")):
            section_bylines = pdf_section_bylines(bundle["pdf_path"], pdf_sha, views)
        if (not projection and headline_version == section_headline_bylines.VERSION
                and precomputed_identity is not None):
            headline_bylines = section_headline_bylines.pdf_headline_bylines(
                bundle["pdf_path"], pdf_sha, views,
                institution=precomputed_identity.get("institution"), title=meta_row["title"],
                report_analyst=precomputed_identity.get("analyst_name"),
            )
            section_bylines = headline_bylines | section_bylines

        tail_bylines = {}
        tail_day = None
        if (not projection and tail_version and precomputed_identity is not None
                and not precomputed_identity.get("analyst_name") and meta_row["report_date"]):
            from .tail_section_bylines import from_ordinary_bundle

            tail_day = meta_row["report_date"]
            tail_bylines = from_ordinary_bundle(path, bundle, run_id, tail_day.isoformat(),
                                                precomputed_identity.get("institution"))

        def _run_write_tx() -> dict[str, Any]:
            with self.session() as conn:
                if not dry_run:
                    conn.execute("SET LOCAL lock_timeout = '120s'")
                    if not projection:
                        # Match projection_state's lock order before inspecting
                        # latest; an old original import must not race the CAS.
                        conn.execute("SELECT pg_advisory_xact_lock_shared(hashtext('ima_reports.digest_v2.scale_rebuild'))")
                        conn.execute("SELECT pg_advisory_xact_lock(hashtext('ima_reports.digest_v2.sha:' || %s))", (pdf_sha,))
                if projection:
                    if revision_projection or history_projection or edition_projection or field_projection:
                        state = _page_projection_state(conn, bundle, run_id, lock=not dry_run)
                    else:
                        from .repair_non_price_directions import projection_state
                        state = projection_state(conn, bundle, run_id, lock=not dry_run)
                    if state:
                        return {"run_id": run_id, "pdf_sha256": pdf_sha, "projection_status": state,
                                "dry_run": dry_run}
                    if not (revision_projection or history_projection or edition_projection or field_projection):
                        edition_status = _guard_legacy_projection_edition(bundle, projection)
                        if edition_status:
                            return {"run_id": run_id, "pdf_sha256": pdf_sha,
                                    "projection_status": edition_status, "dry_run": dry_run}
                        semantic_status = (_guard_legacy_projection_v9_views(bundle, projection)
                                           or _guard_unpublished_v10_views(bundle, projection))
                        if semantic_status:
                            return {"run_id": run_id, "pdf_sha256": pdf_sha,
                                    "projection_status": semantic_status, "dry_run": dry_run}
                elif has_scale_tables(conn):
                    archived_status = _archived_projection_parent_state(conn, bundle, run_id, lock=not dry_run)
                    if archived_status:
                        return {"run_id": run_id, "pdf_sha256": pdf_sha,
                                "projection_status": archived_status, "dry_run": dry_run}
                row = conn.execute(
                    """
                    SELECT
                        f.sha256,
                        (SELECT max(r.report_date) FROM ima_reports.reports r WHERE r.sha256 = f.sha256) AS report_date,
                        (SELECT array_agg(DISTINCT p ORDER BY p)
                         FROM ima_reports.reports r, unnest(r.products) AS p
                         WHERE r.sha256 = f.sha256) AS products
                    FROM ima_reports.files f
                    WHERE f.sha256 = %s
                    """,
                    (pdf_sha,),
                ).fetchone()
                if row is None:
                    raise ValueError(f"PDF sha256 {pdf_sha} is not registered in ima_reports.files")

                if dry_run:
                    existing = conn.execute(
                        "SELECT run_id FROM ima_reports.digest_v2_runs WHERE run_id = %s",
                        (run_id,),
                    ).fetchone()
                    return {
                        "run_id": run_id,
                        "pdf_sha256": pdf_sha,
                        "dry_run": True,
                        "would_update": existing is not None,
                        "facts": len(facts),
                        "views": len(views),
                    }

                usable_tail_bylines = tail_bylines
                if usable_tail_bylines:
                    from .tail_section_bylines import read_protection_ready
                    if not read_protection_ready(conn):
                        raise ValueError("Tail section byline read protection must be installed before normal import")
                    current_identity = conn.execute(
                        "SELECT analyst_name FROM ima_reports.digest_v2_report_identities WHERE pdf_sha256=%s", (pdf_sha,),
                    ).fetchone()
                    if row["report_date"] != tail_day or (current_identity and current_identity["analyst_name"]):
                        usable_tail_bylines = {}
                active_issue_rule = run_issue_rule(conn, bundle, run_id, projection)
                conn.execute(
                    """
                    INSERT INTO ima_reports.digest_v2_runs (
                        run_id, pdf_sha256, pdf_path, runner_version, model, page_count,
                        skipped_pages, admission_mode, counts, usage, visual_gaps,
                        review_omissions, stage_failures, bundle_path
                    ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    ON CONFLICT (run_id) DO UPDATE SET
                        pdf_path = EXCLUDED.pdf_path,
                        skipped_pages = EXCLUDED.skipped_pages,
                        admission_mode = EXCLUDED.admission_mode,
                        counts = EXCLUDED.counts,
                        usage = EXCLUDED.usage,
                        visual_gaps = EXCLUDED.visual_gaps,
                        review_omissions = EXCLUDED.review_omissions,
                        stage_failures = EXCLUDED.stage_failures,
                        bundle_path = EXCLUDED.bundle_path,
                        updated_at = now()
                    """,
                    (
                        run_id,
                        pdf_sha,
                        bundle["pdf_path"],
                        _storage_version(bundle),
                        bundle["model"],
                        int(bundle["page_count"]),
                        Jsonb(bundle.get("skipped_pages", [])),
                        bundle.get("admission_mode", "partial_item_level"),
                        Jsonb(bundle.get("counts", {})),
                        Jsonb(bundle.get("usage", {})),
                        Jsonb(bundle.get("visual_gaps", [])),
                        Jsonb(bundle.get("review_omissions", [])),
                        Jsonb(bundle.get("stage_failures", [])),
                        rel_bundle,
                    ),
                )

                previous_annotations = {r["item_id"]: r for r in conn.execute("""
                    SELECT v.*,u.product,u.context_only,u.conviction AS usage_conviction,
                           u.strategy_action AS usage_strategy_action
                    FROM ima_reports.digest_v2_views v LEFT JOIN ima_reports.digest_v2_usage_v1 u USING(run_id,item_id)
                    WHERE v.run_id=%s AND (u.item_id IS NOT NULL OR v.derived_implication_v1 IS NOT NULL
                                           OR v.section_byline_v1 IS NOT NULL)
                """, (run_id,))}
                conn.execute("DELETE FROM ima_reports.digest_v2_facts WHERE run_id = %s", (run_id,))
                conn.execute("DELETE FROM ima_reports.digest_v2_views WHERE run_id = %s", (run_id,))

                for f in facts:
                    legacy = any(key not in f for key in NORM_FIELDS)
                    norm = f
                    if legacy:
                        norm = retain_stored_normalization(
                            f, enrich_fact_normalization(f, row["products"] or bundle.get("products")),
                            legacy_v21=bundle.get("source_structure_fact_version") in ALUMINUM_SERIES_STRUCTURE_VERSIONS,
                        )
                    asof = _parse_date(f.get("asof"))
                    if legacy and asof is None:
                        asof = _parse_date(resolve_fact_asof(
                            f.get("period_text"), f.get("quote"), raw_value_text=f.get("raw_value_text"),
                        ))
                    conn.execute(
                        f"""
                        INSERT INTO ima_reports.digest_v2_facts (
                            run_id, item_id, pdf_sha256, page_number, kind, subject, metric,
                            metric_category, raw_value_text, value, unit, measure_type,
                            comparison_kind, comparison_basis_text, period_text, asof,
                            source_name, source_role, statement, quote, evidence,
                            diagnostics, review_status, review_reason, {", ".join(NORM_FIELDS)}
                        ) VALUES ({", ".join(["%s"] * (24 + len(NORM_FIELDS)))})
                        """,
                        (
                            run_id,
                            f["item_id"],
                            pdf_sha,
                            int(f["page_number"]),
                            f["kind"],
                            f["subject"],
                            f["metric"],
                            f["metric_category"],
                            f.get("raw_value_text"),
                            _parse_decimal(f.get("value")),
                            f.get("unit"),
                            f["measure_type"],
                            f["comparison_kind"],
                            f.get("comparison_basis_text"),
                            f.get("period_text"),
                            asof,
                            f.get("source_name"),
                            f["source_role"],
                            f["statement"],
                            f["quote"],
                            Jsonb(f.get("evidence") or {}),
                            Jsonb(f.get("diagnostics") or []),
                            f["review_status"],
                            f.get("review_reason"),
                            *_normalization_values(norm),
                        ),
                    )

                source_issue_matches_catalog = bool(
                    source_issue_date and row["report_date"] == source_issue_date)
                identity_date = source_issue_date.isoformat() if source_issue_matches_catalog else None
                for v in views:
                    previous = previous_annotations.get(v["item_id"])
                    price = derived_price_implication(v)
                    byline = section_bylines.get(v["item_id"]) or usable_tail_bylines.get(v["item_id"])
                    if previous and previous["derived_implication_v1"] and all(
                        previous.get(k) == v.get(k) for k in (*_PRICE_ANNOTATION_INPUTS, "diagnostics")
                    ):
                        price = previous["derived_implication_v1"]
                    if previous and previous["section_byline_v1"] and all(
                        previous.get(k) == v.get(k) for k in ("quote", "page_number", "target_product", "evidence",
                            "attribution_kind", "attribution_name", "review_status")
                    ):
                        byline = previous["section_byline_v1"]
                    conn.execute(
                        f"""
                        INSERT INTO ima_reports.digest_v2_views (
                            run_id, item_id, pdf_sha256, page_number, kind, subject, contract,
                            topic_slot, direction, price_direction, price_level, horizon_text,
                            horizon_start, horizon_end, condition_text, assertion_role,
                            attribution_kind, attribution_name, statement, quote, evidence,
                            diagnostics, review_status, review_reason,
                            target_product, stance_type, metric_direction, price_implication,
                            conviction, strategy_action, horizon_bucket, driver_tags, template_statement, derived_implication_v1, section_byline_v1,
                            {", ".join(TRADE_VIEW_FIELDS)}
                        ) VALUES ({", ".join(["%s"] * (35 + len(TRADE_VIEW_FIELDS)))})
                        """,
                        (
                            run_id,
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
                            price,
                            Jsonb(byline) if byline else None,
                            *(v.get(field) for field in TRADE_VIEW_FIELDS),
                        ),
                    )

                    dated_source = identity_date and v["item_id"] in dated_view_ids
                    patch = _usage_on_reimport(v, row["products"], previous,
                                               identity_date if dated_source else None,
                                               "first_page_issue_date" if dated_source else None)
                    if patch:
                        conn.execute(
                            "INSERT INTO ima_reports.digest_v2_usage_v1 "
                            "(run_id,item_id,product,context_only,conviction,strategy_action) VALUES (%s,%s,%s,%s,%s,%s)",
                            (run_id, v["item_id"], *patch),
                        )

                if edition_projection:
                    # Edition filtering removes rows only. Preserve retained DB
                    # annotations exactly, including NULLs and absent usage rows.
                    conn.execute("""
                        UPDATE ima_reports.digest_v2_views v SET
                            derived_implication_v1=p.derived_implication_v1,
                            section_byline_v1=p.section_byline_v1
                        FROM ima_reports.digest_v2_views p
                        WHERE p.run_id=%s AND v.run_id=%s AND p.item_id=v.item_id
                    """, (projection["parent_run"], run_id))
                    conn.execute("DELETE FROM ima_reports.digest_v2_usage_v1 WHERE run_id=%s", (run_id,))
                    conn.execute("""
                        INSERT INTO ima_reports.digest_v2_usage_v1
                            (run_id,item_id,product,context_only,conviction,strategy_action)
                        SELECT %s,u.item_id,u.product,u.context_only,u.conviction,u.strategy_action
                        FROM ima_reports.digest_v2_usage_v1 u
                        JOIN ima_reports.digest_v2_views v ON v.run_id=%s AND v.item_id=u.item_id
                        WHERE u.run_id=%s
                    """, (run_id, run_id, projection["parent_run"]))
                elif projection and (revision_projection or history_projection or bundle.get("view_guard_version") == "bound-view-guards-v10"):
                    _carry_v10_projection_annotations(conn, bundle, projection, run_id)
                elif projection:
                    # Preserve separately audited labels that predate this projection.
                    conn.execute("""
                        UPDATE ima_reports.digest_v2_views v SET
                            section_byline_v1=CASE WHEN p.quote=v.quote AND p.page_number=v.page_number
                                AND p.evidence->'block_ids' IS NOT DISTINCT FROM v.evidence->'block_ids'
                                AND (COALESCE(p.section_byline_v1->>'version','') <> ALL(%s) OR (
                                    p.target_product IS NOT DISTINCT FROM v.target_product
                                    AND p.evidence IS NOT DISTINCT FROM v.evidence
                                    AND p.attribution_kind IS NOT DISTINCT FROM v.attribution_kind
                                    AND p.attribution_name IS NOT DISTINCT FROM v.attribution_name
                                    AND p.review_status IS NOT DISTINCT FROM v.review_status
                                ))
                                THEN coalesce(p.section_byline_v1,v.section_byline_v1) ELSE v.section_byline_v1 END,
                            derived_implication_v1=CASE WHEN p.quote=v.quote AND p.review_status=v.review_status
                                AND p.price_implication IS NOT DISTINCT FROM v.price_implication
                                AND p.price_direction IS NOT DISTINCT FROM v.price_direction
                                THEN coalesce(p.derived_implication_v1,v.derived_implication_v1) ELSE v.derived_implication_v1 END
                        FROM ima_reports.digest_v2_views p WHERE p.run_id=%s AND v.run_id=%s
                          AND p.item_id=v.item_id AND
                          (p.section_byline_v1 IS NOT NULL OR p.derived_implication_v1 IS NOT NULL)
                        """, ([section_headline_bylines.VERSION, TAIL_VERSION], projection["parent_run"], run_id))
                scale_sync_info = sync_single_sha_in_tx(
                    conn,
                    pdf_sha,
                    precomputed_identity=precomputed_identity,
                    defer_aggregates=defer_scale_sync,
                    preserve_existing_identity=v10_view_projection,
                )
                horizon_v4_info = refresh_horizon_v4_overrides(
                    conn, pdf_sha, run_id, rule_version=active_issue_rule,
                )
            return {
                "run_id": run_id,
                "pdf_sha256": pdf_sha,
                "dry_run": False,
                "facts": len(facts),
                "views": len(views),
                "horizon_v4": horizon_v4_info,
                **scale_sync_info,
            }

        max_tx_attempts = 1 if dry_run else 3
        for tx_attempt in range(1, max_tx_attempts + 1):
            try:
                if dry_run:
                    return _run_write_tx()
                with _IMPORT_WRITE_SEMAPHORE:
                    return _run_write_tx()
            except Exception as exc:
                sqlstate = getattr(exc, "sqlstate", None)
                transient_lock = sqlstate in ("55P03", "40P01") or type(exc).__name__ in (
                    "LockNotAvailable",
                    "DeadlockDetected",
                )
                if not transient_lock or tx_attempt >= max_tx_attempts:
                    raise
                time.sleep(0.25 * tx_attempt + random.uniform(0.0, 0.25))
        raise RuntimeError("unreachable")

    def backfill_existing_facts(self, *, dry_run: bool = False) -> dict[str, Any]:
        """Refresh additive fields and fill missing dates in a single transaction."""
        columns = ", ".join(f"f.{key}" for key in NORM_FIELDS)
        assignments = ", ".join(f"{key} = %s" for key in NORM_FIELDS)
        with self.session() as conn:
            if not dry_run:
                conn.execute("SELECT pg_advisory_xact_lock(hashtext('ima_reports.digest_v2.schema'))")
            rows = conn.execute(
                f"""
                SELECT f.run_id, f.item_id, f.subject, f.metric, f.statement, f.value, f.unit,
                       f.measure_type, f.raw_value_text, f.period_text, f.quote, f.evidence, f.diagnostics, f.asof, m.products, {columns}
                FROM ima_reports.digest_v2_facts f
                LEFT JOIN ima_reports.digest_v2_report_meta m USING (pdf_sha256)
                ORDER BY f.run_id, f.item_id
                {"FOR UPDATE OF f" if not dry_run else ""}
                """
            ).fetchall()
            changes = []
            asof_filled = 0
            for row in rows:
                norm = _normalization_values(retain_stored_normalization(row, enrich_fact_normalization(row)))
                asof = row["asof"]
                if asof is None:
                    asof = _parse_date(resolve_fact_asof(
                        row["period_text"], row["quote"], raw_value_text=row["raw_value_text"],
                    ))
                    asof_filled += int(asof is not None)
                if norm != _normalization_values(row) or asof != row["asof"]:
                    changes.append((*norm, asof, row["run_id"], row["item_id"]))
            if changes and not dry_run:
                with conn.cursor() as cursor:
                    cursor.executemany(
                        f"""
                        UPDATE ima_reports.digest_v2_facts
                        SET {assignments}, asof = COALESCE(asof, %s)
                        WHERE run_id = %s AND item_id = %s
                        """,
                        changes,
                    )
                    if cursor.rowcount != len(changes):
                        raise RuntimeError("Fact backfill update count differed from the computed changes")
        return {
            "dry_run": dry_run,
            "scanned": len(rows),
            "would_update": len(changes),
            "updated": 0 if dry_run else len(changes),
            "asof_filled": asof_filled,
        }

    def existing_shas(
        self, *, runner_version: str | None = None, model: str | None = None,
        exclude_stage_failures: bool = False,
    ) -> set[str]:
        clauses = []
        params: list[Any] = []
        if runner_version:
            clauses.append("runner_version = ANY(%s)")
            params.append(compatible_storage_versions(runner_version))
        if model:
            clauses.append("model = %s")
            params.append(model)
        if exclude_stage_failures:
            clauses.append("coalesce((counts->>'stage_failures')::int, 0) = 0")
        where_sql = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        with self.session() as conn:
            rows = conn.execute(
                f"SELECT DISTINCT pdf_sha256 FROM ima_reports.digest_v2_runs{where_sql}",
                params,
            ).fetchall()
        return {r["pdf_sha256"] for r in rows}

    def summary(self) -> dict[str, Any]:
        with self.session() as conn:
            runs = conn.execute("SELECT count(*) AS n FROM ima_reports.digest_v2_runs").fetchone()["n"]
            facts = conn.execute(
                "SELECT review_status, count(*) AS n FROM ima_reports.digest_v2_facts GROUP BY 1 ORDER BY 1"
            ).fetchall()
            views = conn.execute(
                "SELECT review_status, count(*) AS n FROM ima_reports.digest_v2_views GROUP BY 1 ORDER BY 1"
            ).fetchall()
        return {
            "runs": runs,
            "facts": {r["review_status"]: r["n"] for r in facts},
            "views": {r["review_status"]: r["n"] for r in views},
        }


def main():
    parser = argparse.ArgumentParser(description="Migrate, import and backfill luna_digest_v2 facts in PostgreSQL.")
    parser.add_argument("--migrate", action="store_true")
    parser.add_argument("--import-bundle", action="append", default=[])
    parser.add_argument("--backfill-facts", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--summary", action="store_true")
    args = parser.parse_args()

    store = DigestV2Store()
    out: dict[str, Any] = {}
    if args.migrate:
        out["migrate"] = store.migrate()
    if args.import_bundle:
        out["imports"] = [store.import_bundle(p, dry_run=args.dry_run) for p in args.import_bundle]
    if args.backfill_facts:
        out["backfill_facts"] = store.backfill_existing_facts(dry_run=args.dry_run)
    if args.summary or not (args.migrate or args.import_bundle or args.backfill_facts):
        out["summary"] = store.summary()
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
