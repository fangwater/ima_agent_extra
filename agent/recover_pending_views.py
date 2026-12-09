"""Replay pending views using the current agent rules and existing bound page data."""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from datetime import date, datetime, timezone
import hashlib
import json
import os
import re
import pymupdf
from itertools import repeat
from pathlib import Path
from tempfile import NamedTemporaryFile

from .bound_view_recovery import fundamental_driver_patch, recover_view, with_publisher_page
from .cached_view_evidence import bind_unique_cached_view_quote, load_cached_view_pages
from .luna_digest_v2_contract import (
    SUPPLY_GUARD_VERSIONS, VIEW_GUARD_V10,
    DRIVER_GUARD_VERSIONS, INVENTORY_GUARD_VERSIONS, POSITION_ROW_GUARD_VERSIONS, VIEW_GUARD_V1, VIEW_GUARD_V2, VIEW_GUARD_V3, VIEW_GUARD_V4, VIEW_GUARD_V5, VIEW_GUARD_V6, VIEW_GUARD_V7, VIEW_GUARD_V8, VIEW_GUARD_V9, VIEW_GUARD_VERSION, _AUTHOR_PRICE_WORDS, _view_claim_key, _view_guard_diagnostics,
    non_price_direction_repair, project_page_extraction,
)
from .luna_digest_v2_labels import PRODUCT_SYNONYMS
from .luna_digest_v2_router import (
    REPORT_EDITION_VERSION, _DAILY_MASTHEAD_CUE, _detect_historical_daily_rolloff,
    _extract_header_date_and_masthead, compact_text, detect_page_products, normalize_binding_text,
)
from .repair_non_price_directions import VIEW_FIELDS
from .digest_sha_lock import try_sha_lock
from .luna_digest_v2_store import DigestV2Store, compute_run_id
from .paths import local_path, read_json, relative, sha256, write_json

VERSION = "cached-view-recovery-v10"
RECOVERY_VERSIONS = {VIEW_GUARD_V1: "cached-view-recovery-v1", VIEW_GUARD_V2: "cached-view-recovery-v2",
                     VIEW_GUARD_V3: "cached-view-recovery-v3", VIEW_GUARD_V4: "cached-view-recovery-v4",
                     VIEW_GUARD_V5: "cached-view-recovery-v5", VIEW_GUARD_V6: "cached-view-recovery-v6",
                     VIEW_GUARD_V7: "cached-view-recovery-v7", VIEW_GUARD_V8: "cached-view-recovery-v8", VIEW_GUARD_V9: "cached-view-recovery-v9", VIEW_GUARD_V10: VERSION}
GUARDS = {"footnote_not_analyst_view", "historical_price_recap_not_view", "technical_levels_only_not_view"}
SOURCE_GUARDS = {"spot_price_recap_not_futures_outlook", "cited_forecast_misattributed_to_author",
                 "short_spot_price_recap_not_outlook"}
FIELDS = {"quote_not_found_on_page", "non_price_topic_cannot_assert_price_direction",
          "trading_strategy_missing_action"}
ALLOWED_CHANGES = {"quote", "price_direction", "price_implication", "strategy_action"}
GEOMETRY = ("page_number", "block_ids", "bboxes")
SOURCE_CANDIDATE_PREDICATES = {
    VIEW_GUARD_V5: """(
        (v.assertion_role='forecast_or_view' AND v.topic_slot='price'
         AND v.stance_type IN ('price_outlook','fundamental_driver')
         AND length(v.quote)<=400
         AND regexp_replace(normalize(v.quote,NFKC), '[[:space:]　]+', '', 'g') ~
             '(价|报价)[^。；]{0,30}(上涨|下跌|上行|下行|上移|回落|走强|走弱|止跌)[^。；]{0,30}(现货|港口报价)')
        OR (length(v.quote)<=400 AND regexp_replace(normalize(v.quote,NFKC), '[[:space:]　]+', '', 'g') ~
            '(世界铂金投资协会|国际能源署|国际铜业研究组织)预计')
    )""",
    VIEW_GUARD_V6: """(
        v.assertion_role='forecast_or_view' AND v.topic_slot='price'
        AND v.stance_type IN ('price_outlook','fundamental_driver')
        AND length(v.quote)<=95
        AND regexp_replace(normalize(v.quote,NFKC), '[[:space:]　]+', '', 'g') ~
            '^[^。；]{1,16}现货价格(震荡)?(上涨|下跌|上行|下行|走强|走弱|冲高回落|回落|反弹|企稳)[。]?$'
    )""",
}
SOURCE_CANDIDATE_PREDICATES[VIEW_GUARD_V8] = SOURCE_CANDIDATE_PREDICATES[VIEW_GUARD_V7] = SOURCE_CANDIDATE_PREDICATES[VIEW_GUARD_V5]
SOURCE_CANDIDATE_PREDICATES[VIEW_GUARD_V9] = SOURCE_CANDIDATE_PREDICATES[VIEW_GUARD_V8]
SOURCE_CANDIDATE_PREDICATES[VIEW_GUARD_V10] = "(" + SOURCE_CANDIDATE_PREDICATES[VIEW_GUARD_V9] + """ OR (
    v.topic_slot='inventory' AND length(v.quote) <= 120 AND v.quote ~ '[：:]'
    AND v.evidence->>'source_kind'='native_block'
) OR (
    v.topic_slot IN ('demand','supply') AND v.price_implication IN ('bullish','bearish')
    AND v.quote ~ '(兑现|落地|体现)' AND v.quote ~ '(等待|有待|要到|需至)'
))"""


def snapshot(store, year, directory, *, all_dates=False, position_rows_only=False, source_guards_only=False,
             inventory_pressure_only=False, supply_balance_only=False, admitted_supply_only=False, guard=None):
    """Pin the set of source runs and pending IDs in a single database snapshot."""
    if all_dates and year is not None:
        raise ValueError("--all-dates and --year are mutually exclusive")
    if not all_dates and (not isinstance(year, int) or year < 1 or year > 9998):
        raise ValueError("A valid snapshot year is required")
    if sum((position_rows_only, source_guards_only, inventory_pressure_only, supply_balance_only, admitted_supply_only)) > 1:
        raise ValueError("Choose one snapshot scope")
    if guard is None:
        guard = (VIEW_GUARD_V7 if inventory_pressure_only else
                 VIEW_GUARD_V8 if supply_balance_only or admitted_supply_only else VIEW_GUARD_VERSION)
    if inventory_pressure_only and guard != VIEW_GUARD_V7:
        raise ValueError("Inventory pressure recovery requires the v7 rule")
    if (supply_balance_only or admitted_supply_only) and guard not in (VIEW_GUARD_V8, VIEW_GUARD_V10):
        raise ValueError("Supply balance recovery requires the v8 or v10 rule")
    directory.mkdir(parents=True, exist_ok=True)
    out_path = directory / "sources.jsonl"
    date_scope = ({"mode": "all_dates", "includes_undated": True} if all_dates else
                  {"mode": "year", "year": year, "start": date(year, 1, 1).isoformat(),
                   "end_exclusive": date(year + 1, 1, 1).isoformat(), "includes_undated": False})
    if (directory / "snapshot.json").is_file():
        meta = read_json(directory / "snapshot.json")
        if (meta.get("year") != year or bool(meta.get("all_dates")) != all_dates
                or meta.get("date_scope", date_scope) != date_scope
                or bool(meta.get("position_rows_only")) != position_rows_only
                or bool(meta.get("source_guards_only")) != source_guards_only
                or bool(meta.get("inventory_pressure_only")) != inventory_pressure_only
                or bool(meta.get("supply_balance_only")) != supply_balance_only
                or bool(meta.get("admitted_supply_only")) != admitted_supply_only
                or meta.get("view_guard_version") != guard
                or sha256(out_path) != meta["sha256"]):
            raise ValueError("Snapshot date scope, version, flags or checksum differs")
        return meta
    if any((directory / name).exists() for name in ("sources.jsonl", "check.jsonl", "apply.jsonl")):
        raise ValueError("Snapshot directory already contains an unpinned manifest")
    if source_guards_only and guard not in SOURCE_CANDIDATE_PREDICATES:
        raise ValueError("Unsupported source-guard snapshot version")
    date_predicate = "(%s::boolean OR (r.report_date >= %s::date AND r.report_date < %s::date))"
    date_params = (True, None, None) if all_dates else (False, date(year, 1, 1), date(year + 1, 1, 1))
    reports = items = admitted = 0
    with NamedTemporaryFile("w", dir=directory, encoding="utf-8") as out, store.session() as con:
        # One server-side SELECT/portal pins the run set to one MVCC statement snapshot.
        time = datetime.now(timezone.utc).isoformat()
        with con.cursor("source_runs") as cur:
            if admitted_supply_only:
                surplus = "|仍(是|为|处于)供需过剩" if guard == VIEW_GUARD_V10 else ""
                cur.execute(f"""
                SELECT r.run_id,r.pdf_sha256,r.report_date,r.products,b.bundle_path,'{{}}'::jsonb AS pending,
                       array_agg(v.item_id ORDER BY v.item_id) AS admitted_supply_ids
                  FROM ima_reports.digest_v2_latest_runs r
                  JOIN ima_reports.digest_v2_views v USING(run_id)
                  JOIN ima_reports.digest_v2_runs b USING(run_id)
                 WHERE {date_predicate}
                   AND v.review_status='code_validated' AND v.diagnostics='[]'::jsonb
                   AND v.topic_slot='supply' AND v.stance_type='fundamental_driver'
                   AND v.assertion_role='forecast_or_view' AND v.attribution_kind='author'
                   AND length(v.quote) <= 200 AND regexp_replace(normalize(v.quote,NFKC),'[[:space:]　]+','','g')
                       ~ '(高位.*产业矛盾|供应压力.*宽松|平衡表.*过剩|(过剩|宽松).*(压制|承压)|供应宽松格局延续|海外供应前景偏宽松{surplus})'
                 GROUP BY r.run_id,r.pdf_sha256,r.report_date,r.products,b.bundle_path ORDER BY r.run_id
                """, date_params)
            elif inventory_pressure_only or supply_balance_only:
                filter_sql = (
                    "v.topic_slot='supply'" if supply_balance_only else
                    """v.topic_slot='inventory'
                       AND regexp_replace(normalize(v.quote,NFKC), '[[:space:]　]+', '', 'g') ~ '(累库|库存|仓单)'
                       AND regexp_replace(normalize(v.quote,NFKC), '[[:space:]　]+', '', 'g') ~ '承压'"""
                )
                cur.execute(f"""
                SELECT r.run_id,r.pdf_sha256,r.report_date,r.products,b.bundle_path,
                       jsonb_object_agg(v.item_id,v.diagnostics) AS pending
                  FROM ima_reports.digest_v2_latest_runs r
                  JOIN ima_reports.digest_v2_views v USING(run_id)
                  JOIN ima_reports.digest_v2_runs b USING(run_id)
                 WHERE {date_predicate}
                   AND v.review_status='needs_code_repair'
                   AND v.diagnostics ? 'non_price_topic_cannot_assert_price_direction'
                   AND v.stance_type='fundamental_driver'
                   AND v.assertion_role='forecast_or_view' AND v.attribution_kind='author'
                   AND {filter_sql}
                 GROUP BY r.run_id,r.pdf_sha256,r.report_date,r.products,b.bundle_path ORDER BY r.run_id
                """, date_params)
            elif source_guards_only:
                attribution = ("(v.attribution_kind='author' OR v.topic_slot='inventory')"
                               if guard == VIEW_GUARD_V10 else "v.attribution_kind='author'")
                cur.execute(f"""
                SELECT r.run_id,r.pdf_sha256,r.report_date,r.products,b.bundle_path,
                       '{{}}'::jsonb AS pending,
                       array_agg(v.item_id ORDER BY v.item_id) AS source_guard_ids
                  FROM ima_reports.digest_v2_latest_runs r
                  JOIN ima_reports.digest_v2_views v USING(run_id)
                  JOIN ima_reports.digest_v2_runs b USING(run_id)
                 WHERE {date_predicate}
                   AND v.review_status='code_validated' AND v.diagnostics='[]'::jsonb
                   AND {attribution}
                   AND {SOURCE_CANDIDATE_PREDICATES[guard]}
                 GROUP BY r.run_id,r.pdf_sha256,r.report_date,r.products,b.bundle_path ORDER BY r.run_id
                """, date_params)
            else:
                cur.execute(f"""
                SELECT r.run_id,r.pdf_sha256,r.report_date,r.products,b.bundle_path,
                       coalesce(jsonb_object_agg(v.item_id,v.diagnostics) FILTER (WHERE v.review_status='needs_code_repair'), '{{}}'::jsonb) AS pending,
                       coalesce(array_agg(v.item_id ORDER BY v.item_id) FILTER (WHERE v.review_status='code_validated'), '{{}}'::text[]) AS position_ids
                  FROM ima_reports.digest_v2_latest_runs r
                  JOIN ima_reports.digest_v2_views v USING(run_id)
                  JOIN ima_reports.digest_v2_runs b USING(run_id)
                 WHERE {date_predicate} AND (
                    (NOT %s AND v.review_status='needs_code_repair') OR
                    (v.review_status IN ('code_validated','needs_code_repair') AND length(v.quote)<=400 AND
                     regexp_replace(v.quote, '[[:space:]　]+', '', 'g') ~
                     '(主力(多头|空头|多空)|(多空|多头|空头)主力|主力[多空](头)?[增减](仓)?[、，,]?[多空](头)?[增减]|(多头|空头|多空)(增仓|减仓|分歧))'))
                 GROUP BY r.run_id,r.pdf_sha256,r.report_date,r.products,b.bundle_path ORDER BY r.run_id
                """, (*date_params, position_rows_only))
            for row in cur:
                if row["report_date"] is not None:
                    row["report_date"] = row["report_date"].isoformat()
                if source_guards_only:
                    row["source_guard_scope"] = f"admitted_author_views_{'all_dates' if all_dates else year}"
                if inventory_pressure_only:
                    row["inventory_pressure_only"] = True
                if supply_balance_only:
                    row["supply_balance_only"] = True
                out.write(json.dumps(row, ensure_ascii=False) + "\n")
                reports += 1
                items += len(row["pending"])
                admitted += len(row.get("admitted_supply_ids", row.get("source_guard_ids", row.get("position_ids", ()))))
        out.flush()
        os.link(out.name, out_path)
    result = dict(snapshot_at=time, year=year, date_scope=date_scope, reports=reports, pending=items,
                  admitted_position_items=0 if source_guards_only or admitted_supply_only else admitted,
                  view_guard_version=guard, report_edition_version=REPORT_EDITION_VERSION, sha256=sha256(out_path))
    if all_dates:
        result["all_dates"] = True
    if position_rows_only:
        result["position_rows_only"] = True
    if inventory_pressure_only:
        result["inventory_pressure_only"] = True
    if supply_balance_only:
        result["supply_balance_only"] = True
    if admitted_supply_only:
        result.update(admitted_supply_only=True, candidate_items=admitted)
    if source_guards_only:
        result["source_guards_only"] = True
        result["candidate_items"] = admitted
        result["source_guard_scope"] = f"admitted_author_views_{'all_dates' if all_dates else year}"
    write_json(directory / "snapshot.json", result)
    return result


def _route_for(path, parent):
    seen = set()
    while not path.with_name("route.json").is_file():
        meta = (parent.get("revision_projection") or parent.get("history_claim_projection") or parent.get("page_field_projection") or parent.get("view_recovery_projection") or parent.get("non_price_projection")
                or parent.get("report_edition_projection"))
        if not meta:
            raise ValueError("Parent has no archived page route")
        source = local_path(meta["parent_bundle"])
        seen.add(path)
        if source in seen or sha256(source) != meta["parent_sha256"]:
            raise ValueError("Parent lineage checksum differs")
        path, parent = source, read_json(source)
    return path.with_name("route.json")


def _candidate(old, guard):
    diagnostics = set(old["diagnostics"])
    if not diagnostics & (GUARDS | FIELDS):
        return False
    if diagnostics <= GUARDS:
        return not _view_guard_diagnostics(old, old.get("evidence"), version=guard)
    return True


def _guard_claim_supported(view, products):
    """Bulk admission of former guard failures needs a supported product and conclusion."""
    if view.get("attribution_kind") != "author" or view.get("condition_text") or view.get("topic_slot") != "price":
        return False
    quote, statement = (compact_text(view[k]) for k in ("quote", "statement"))
    target = PRODUCT_SYNONYMS.get(view["target_product"], view["target_product"])
    quote_names = set(detect_page_products({"text": quote}))
    statement_names = set(detect_page_products({"text": statement}))
    if (quote_names - {target} or statement_names - {target}
            or (target not in quote_names and set(products or ()) != {target})):
        return False
    if re.search(r"不足|不宜|难以|不再|不会|不可|不能|未必|若|一旦|如果|据.{1,12}(?:称|认为|预计)", quote + statement):
        return False
    direction = {"bullish": "up", "bearish": "down", "range": "range"}.get(view["price_implication"])
    if not direction or view["price_direction"] not in {None, "unknown", direction}:
        return False
    for text in (quote, statement):
        calls = {key for key, pattern in _AUTHOR_PRICE_WORDS.items() if pattern.search(text)}
        if calls != {direction}:
            return False
    return True


def _check_item(old, page, pdf_sha, products, guard, *, position_rows_only=False, admitted_supply=False):
    inputs = {key: old.get(key) for key in VIEW_FIELDS}
    cell_proof = None
    if guard in DRIVER_GUARD_VERSIONS:
        from .view_driver_cells import driver_cell, unsupported_position_evidence
        candidate = driver_cell(old, page, require_position_rating=guard != VIEW_GUARD_V2, combined=guard in POSITION_ROW_GUARD_VERSIONS)
        if position_rows_only and (candidate is None or not candidate[0]):
            return None
        if candidate is not None:
            cell_proof, driver_fields, diagnostic = candidate
            if diagnostic == "position_signal_conflicts_with_product_row":
                if diagnostic in old["diagnostics"]:
                    return None
                repair = {"code": diagnostic, "rule_version": guard, "previous_block_ids": (old.get("evidence") or {}).get("block_ids", [])}
                repairs = [*old.get("code_repairs", []), repair]
                return {**old, "diagnostics": [*old["diagnostics"], diagnostic], "review_status": "needs_code_repair",
                        "review_reason": RECOVERY_VERSIONS[guard], "code_repairs": repairs,
                        "evidence": {**unsupported_position_evidence(page["page_number"], cell_proof), "code_repairs": repairs}}
            if diagnostic:
                return None
    if old["review_status"] == "code_validated" and not (cell_proof or admitted_supply):
        return None
    if cell_proof:
        checked, = project_page_extraction({"views": [inputs]}, page, pdf_sha, report_products=products,
                                           view_guard_version=guard)["views"]
    elif "quote_not_found_on_page" in old["diagnostics"]:
        # Always require the strict unique binding even if the richer page makes
        # the older, more permissive binder return a match.
        checked = recover_view(old, page, pdf_sha, products, view_guard_version=guard)
    else:
        if (set(old["diagnostics"]) == {"non_price_topic_cannot_assert_price_direction"}
                and not non_price_direction_repair(old, old.get("evidence"))):
            checked = recover_view(old, page, pdf_sha, products, view_guard_version=guard)
        else:
            checked, = project_page_extraction(
                {"views": [inputs]}, page, pdf_sha, report_products=products,
                view_guard_version=guard,
            )["views"]
    if not checked or checked["diagnostics"]:
        return None
    if set(old["diagnostics"]) & GUARDS and not _guard_claim_supported(checked, products):
        return None
    proof = checked.get("evidence") or {}
    strict = cell_proof or bind_unique_cached_view_quote(checked["quote"], page)
    if not strict or any(proof.get(k) != strict[k] for k in GEOMETRY):
        return None
    previous = old.get("evidence")
    if previous and not cell_proof and any(previous.get(k) != proof.get(k) for k in GEOMETRY):
        return None
    allowed = ALLOWED_CHANGES | {"metric_direction", "topic_slot", "stance_type"} if cell_proof else ALLOWED_CHANGES
    if guard in INVENTORY_GUARD_VERSIONS:
        allowed = allowed | {r["field"] for r in checked.get("code_repairs", [])
                             if r.get("code") == "bound_inventory_level_cell" and r.get("rule_version") == guard
                             and r.get("field") in {"metric_direction", "price_level"} and r.get("to") == "unknown"}
    if guard in SUPPLY_GUARD_VERSIONS:
        allowed = allowed | {r["field"] for r in checked.get("code_repairs", [])
                             if r.get("rule_version") == guard and r.get("source_binding")
                             and ((r.get("code") == "bound_supply_balance_only"
                                   and (r.get("field") in {"metric_direction", "direction", "price_level"} and r.get("to") == "unknown"
                                        or r.get("field") == "driver_tags" and r["source_binding"].get("claim_kind") == "relative_global_balance"))
                                  or (r.get("code") == "bound_supply_balance_price_pressure"
                                      and r.get("field") in {"driver_tags", "direction"}))}
    if cell_proof and guard in (VIEW_GUARD_V3, *POSITION_ROW_GUARD_VERSIONS) and "direction" in driver_fields:
        allowed = allowed | {"direction"}
    if (old["review_status"] == "code_validated" and all(checked.get(k) == v for k, v in inputs.items())
            and previous and previous.get("product_binding") == proof.get("product_binding")
            and all(previous.get(k) == proof.get(k) for k in GEOMETRY)):
        return None
    if any(checked.get(k) != v for k, v in inputs.items() if k not in allowed):
        return None
    # An adjacent table can carry unrelated values even when the quote binds.
    numeric = r"[+-]?\d+(?:\.\d+)?(?:[%％])?"
    if set(re.findall(numeric, compact_text(checked["statement"]))) - set(re.findall(numeric, compact_text(checked["quote"]))):
        return None
    repairs = list(old.get("code_repairs", []))
    for repair in checked.get("code_repairs", []):
        if repair not in repairs:
            repairs.append(repair)
    audit = {"code": "source_bound_view_recheck", "rule_version": guard,
             "cleared_diagnostics": old["diagnostics"], "block_ids": strict["block_ids"]}
    repairs.append(audit)
    return {**old, **checked, "item_id": old["item_id"], "review_status": "code_validated",
            "review_reason": RECOVERY_VERSIONS[guard], "code_repairs": repairs, "evidence": {**proof, "code_repairs": repairs}}


def _source_guard_withdrawal(old, page, products, pdf, *, guard=VIEW_GUARD_VERSION):
    """Append only a proven v5 diagnostic to an admitted machine view."""
    if old["review_status"] != "code_validated" or old["diagnostics"]:
        return None
    allow_contents = guard == VIEW_GUARD_V10 and old.get("topic_slot") == "inventory"
    if not allow_contents and old.get("attribution_kind") != "author":
        return None
    quote, proof = old.get("quote") or "", old.get("evidence") or {}
    if not quote or len(quote) > 400 or proof.get("page_number") != old["page_number"]:
        return None
    if allow_contents:
        from .inventory_contents_reference import inventory_contents_reference_binding

        reference = inventory_contents_reference_binding(old, page)
        if reference:
            # A short contents title can be below the general quote binder's
            # minimum length. Its exact row, page number and adjacent index
            # entries identify the source role independently of quote length.
            with pymupdf.open(pdf) as document:
                if not 1 <= page["page_number"] <= len(document):
                    return None
                text = normalize_binding_text(document[page["page_number"] - 1].get_text())
                if normalize_binding_text(quote).rstrip("。") not in text:
                    return None
            code = "inventory_contents_entry_requires_body"
            repairs = [*old.get("code_repairs", []), {"code": code, "rule_version": guard,
                       "source_binding": reference}]
            return {**old, "diagnostics": [code], "review_status": "needs_code_repair",
                    "review_reason": RECOVERY_VERSIONS[guard], "code_repairs": repairs,
                    "evidence": {**proof, "code_repairs": repairs}}
    if old.get("attribution_kind") != "author":
        return None
    strict = bind_unique_cached_view_quote(quote, page)
    if not strict or any(proof.get(key) != strict.get(key) for key in GEOMETRY):
        return None
    target = PRODUCT_SYNONYMS.get(old.get("target_product"), old.get("target_product"))
    named = {PRODUCT_SYNONYMS.get(p, p) for p in products or ()}
    quoted = set(detect_page_products({"text": quote}))
    bound_product = (proof.get("product_binding") or {}).get("label")
    source_text = normalize_binding_text(page.get("text") or "")
    bound_quote = normalize_binding_text(quote)
    at = source_text.find(bound_quote)
    prefix = source_text[:at] if at >= 0 and source_text.find(bound_quote, at + 1) < 0 else ""
    heading = re.findall(r"【([^】\n]{1,16})】", prefix)[-1:]
    section = re.findall(r"([\u4e00-\u9fff]{2,12})[：:]", prefix[-120:])[-1:]
    section_product = bool((heading and target in set(detect_page_products({"text": heading[0]}))) or
                           (section and target in set(detect_page_products({"text": section[0]}))))
    scoped_market = bool(target.endswith("现货") and not detect_page_products(page) and
                         target[:-2] in source_text[:at] and "价" in quote)
    single_page_product = set(detect_page_products(page)) == {target}
    if not (target in quoted or (target in named and len(named) == 1) or section_product or single_page_product or
            scoped_market or (bound_product and target in set(detect_page_products({"text": bound_product})))):
        return None
    with pymupdf.open(pdf) as doc:
        if old["page_number"] < 1 or old["page_number"] > len(doc):
            return None
        native = normalize_binding_text(quote) in normalize_binding_text(doc[old["page_number"] - 1].get_text())
        ocr_bound = (str(proof.get("source_kind") or "").startswith("ocr_") and
                     all(str(unit).startswith(f"p{old['page_number']}-ocr") for unit in proof.get("block_ids", ())) and
                     normalize_binding_text(quote) in normalize_binding_text(strict.get("matched_text") or ""))
        if not native and not ocr_bound:
            return None
    accepted = SOURCE_GUARDS
    if guard == VIEW_GUARD_V10:
        accepted = accepted | {"inventory_contents_entry_requires_body", "fundamental_delay_without_price_claim"}
    diagnostics = [d for d in _view_guard_diagnostics(old, proof, version=guard, page=page) if d in accepted]
    if len(diagnostics) != 1:
        return None
    return {**old, "diagnostics": diagnostics, "review_status": "needs_code_repair",
            "review_reason": RECOVERY_VERSIONS[guard]}


def _project_source_guard_parent(row, *, pinned_sources=None, guard=VIEW_GUARD_VERSION):
    path = local_path(row["bundle_path"])
    parent = read_json(path)
    sha = row["pdf_sha256"]
    if compute_run_id(parent) != row["run_id"] or parent["pdf_sha256"] != sha:
        raise ValueError("Archived bundle does not match selected source-guard run")
    if not parent["admission_mode"].endswith("_no_review"):
        return None, "existing_review_required"
    by_id = {v["item_id"]: v for v in parent["views"]}
    ids = row["source_guard_ids"]
    if len(ids) != len(set(ids)) or any(key not in by_id for key in ids):
        raise ValueError("Selected source-guard item IDs differ from archive")
    route = _route_for(path, parent)
    pages = load_cached_view_pages(route, sha, page_numbers={by_id[key]["page_number"] for key in ids},
                                   pinned_sources=pinned_sources)
    pdf = local_path(parent["pdf_path"])
    if sha256(pdf) != sha:
        raise ValueError("Source PDF checksum differs")
    fixed, sources = {}, {}
    for key in ids:
        old = by_id[key]
        page = pages.get(old["page_number"])
        if page is None:
            continue
        checked = _source_guard_withdrawal(old, page, row["products"], pdf, guard=guard)
        if checked:
            fixed[key] = checked
            sources[str(old["page_number"])] = page["cached_source"]
    if not fixed:
        return None, "insufficient_evidence"
    meta = {"parent_run": row["run_id"], "parent_bundle": relative(path), "parent_sha256": sha256(path),
            "route_sha256": sha256(route), "sources": sources, "item_ids": sorted(fixed),
            "source_guard_ids": sorted(ids), "products": row["products"], "source_guards_only": True,
            "scope": row.get("source_guard_scope") or (
                "admitted_author_views_2025_2026" if guard != VIEW_GUARD_V6
                else "admitted_author_short_spot_views")}
    digest = hashlib.sha256(json.dumps([meta, fixed], sort_keys=True).encode()).hexdigest()
    views = [fixed.get(v["item_id"], v) for v in parent["views"]]
    pending = [*parent["repair_needed"], *fixed.values()]
    usage = {key: 0 for key, value in parent["usage"].items() if type(value) is int}
    usage["source_extraction_usage"] = parent["usage"].get("source_extraction_usage", parent["usage"])
    successor = {**parent, "version": f"{parent['version']}+{RECOVERY_VERSIONS[guard]}.{digest[:24]}",
                 "view_guard_version": guard, "view_recovery_projection": meta,
                 "views": views, "repair_needed": pending, "usage": usage,
                 "counts": {**parent["counts"], "repair_needed": len(pending),
                            "views_code_validated": sum(v["review_status"] == "code_validated" for v in views)}}
    successor.pop("non_price_projection", None)
    successor.pop("report_edition_projection", None)
    return successor, "proposed"


def _inventory_pressure_change(old, checked):
    if (old["review_status"] != "needs_code_repair" or checked["review_status"] != "code_validated"
            or old["diagnostics"] != ["non_price_topic_cannot_assert_price_direction"] or checked["diagnostics"]
            or old["price_direction"] != "down" or checked["price_direction"] is not None):
        return False
    changes = {field for field in VIEW_FIELDS if old.get(field) != checked.get(field)}
    recorded = {r["field"]: r["code"] for r in checked.get("code_repairs", [])
                if r.get("rule_version") == VIEW_GUARD_V7 and r.get("field") in changes
                and r.get("code") in {"bound_inventory_price_pressure", "bound_inventory_level_cell"}
                and r.get("from") == old.get(r["field"]) and r.get("to") == checked.get(r["field"])
                and r not in old.get("code_repairs", [])}
    if changes != recorded.keys():
        return False
    if changes == {"price_direction"}:
        return True
    return (changes <= {"price_direction", "metric_direction", "price_level"}
            and all(checked[k] == "unknown" for k in changes - {"price_direction"})
            and set(recorded.values()) == {"bound_inventory_level_cell"})


def _supply_balance_change(old, checked, source_repairs, *, admitted=False, guard=VIEW_GUARD_V8):
    if (old["review_status"] != ("code_validated" if admitted else "needs_code_repair") or checked["review_status"] != "code_validated"
            or old["diagnostics"] != ([] if admitted else ["non_price_topic_cannot_assert_price_direction"]) or checked["diagnostics"]
            or old["topic_slot"] != "supply" or old["stance_type"] != "fundamental_driver"
            or (not admitted and old["price_direction"] in {None, "unknown"})
            or checked["price_direction"] not in {None, "unknown"}):
        return False
    changes = {field for field in VIEW_FIELDS if old.get(field) != checked.get(field)}
    recorded = {r["field"]: r for r in source_repairs
                if r in checked.get("code_repairs", []) and r.get("rule_version") == guard
                and r.get("field") in changes and r.get("source_binding")
                and r.get("from") == old.get(r["field"]) and r.get("to") == checked.get(r["field"])
                and r not in old.get("code_repairs", [])}
    if not changes or changes != recorded.keys() or len(source_repairs) != len(changes):
        return False
    codes = {r["code"] for r in recorded.values()}
    if codes == {"bound_supply_balance_price_pressure"}:
        if "driver_tags" in changes:
            old_tags, new_tags = old["driver_tags"], checked["driver_tags"]
            if (not set(new_tags) < set(old_tags)
                    or new_tags != [tag for tag in old_tags if tag in new_tags]):
                return False
        return (changes <= {"price_direction", "price_implication", "direction", "driver_tags"}
                and checked["price_implication"] == "bearish"
                and ("direction" not in changes or (old["direction"], checked["direction"]) == ("down", "unknown")))
    if "driver_tags" in changes:
        supported_tags = list(dict.fromkeys("相对过剩" if t in {"供需过剩", "供应过剩"} else t for t in old["driver_tags"]))
        if (recorded["driver_tags"]["source_binding"].get("claim_kind") != "relative_global_balance"
                or checked["driver_tags"] != supported_tags):
            return False
    return (codes == {"bound_supply_balance_only"} and checked["price_implication"] == "unknown"
            and changes <= {"price_direction", "price_implication", "metric_direction", "direction", "price_level", "driver_tags"}
            and all(checked[k] == "unknown" for k in changes - {"price_direction", "driver_tags"}))


def _recheck_supply_item(old, page, sha, products, guard, admitted):
    fields, source_repairs, diagnostic = fundamental_driver_patch(old, page, products, guard)
    if fields and not diagnostic:
        checked = _check_item(old, page, sha, products, guard, admitted_supply=admitted)
        if checked and _supply_balance_change(old, checked, source_repairs, admitted=admitted, guard=guard):
            return checked
    if (not admitted or old["review_status"] != "code_validated" or old["diagnostics"]
            or old["price_implication"] not in {"bullish", "bearish"}
            or diagnostic != "supply_balance_fields_not_bound"):
        return None
    from .supply_balance_only import supply_balance_source_binding
    binding = supply_balance_source_binding(old, page, products, persistent_surplus=guard == VIEW_GUARD_V10)
    original = old.get("evidence") or {}
    if not binding or any(binding.get(k) != original.get(k) for k in GEOMETRY):
        return None
    # Withdraw the machine decision only if the normal agent also flags this
    # exact claim on the same page. Preserve all substantive fields for review.
    inputs = {k: old.get(k) for k in VIEW_FIELDS}
    fresh, = project_page_extraction({"views": [inputs]}, page, sha, report_products=products,
                                     view_guard_version=guard)["views"]
    if (fresh["diagnostics"] != [diagnostic] or any(fresh.get(k) != v for k, v in inputs.items())
            or any((fresh.get("evidence") or {}).get(k) != binding[k] for k in GEOMETRY)):
        return None
    audit = {"code": diagnostic, "rule_version": guard, "source_binding": binding}
    repairs = [*old.get("code_repairs", []), audit]
    return {**old, "review_status": "needs_code_repair", "diagnostics": [diagnostic],
            "review_reason": RECOVERY_VERSIONS[guard], "code_repairs": repairs,
            "evidence": {**original, "code_repairs": repairs}}


def _historical_edition_cutoff(pdf_path, route_path, pdf_sha, last_page):
    """Honor archived exclusions and replay the current router on older daily compilations."""
    route = read_json(route_path)
    if route.get("pdf_sha256") != pdf_sha:
        raise ValueError("Archived edition route has a different source SHA")
    if sha256(pdf_path) != pdf_sha:
        raise ValueError("Source PDF checksum differs")
    excluded = [s["page_number"] for s in route.get("skipped_pages", [])
                if s.get("reason") == "historical_daily_compilation_tail"]
    with pymupdf.open(pdf_path) as document:
        count = len(document)
        if route.get("page_count", count) != count:
            raise ValueError("Archived edition route page count differs from source PDF")
        if type(last_page) is not int or not 1 <= last_page <= count:
            raise ValueError("Edition probe page outside source PDF")
        if any(type(n) is not int or not 2 <= n <= count for n in excluded):
            raise ValueError("Archived edition cutoff outside source PDF")
        cutoff = min(excluded, default=None)
        stop = min(last_page, cutoff - 1) if cutoff else last_page
        if stop < 2:
            return cutoff
        first = {"page_number": 1, "text": document[0].get_text("text")}
        stamp, template = _extract_header_date_and_masthead(first)
        if stamp and _DAILY_MASTHEAD_CUE.search(template):
            for index in range(1, stop):
                page = {"page_number": index + 1, "text": document[index].get_text("text")}
                earlier = _detect_historical_daily_rolloff([first, page])
                if earlier:
                    return earlier
    return cutoff


def project_parent(row, *, pinned_sources=None, guard=VIEW_GUARD_VERSION, position_rows_only=False,
                   report_edition_version=None):
    if report_edition_version not in {None, REPORT_EDITION_VERSION}:
        raise ValueError("Unsupported report edition rule")
    inventory_pressure_only = row.get("inventory_pressure_only", False)
    admitted_supply = "admitted_supply_ids" in row
    if admitted_supply and ((row.get("pending") and guard != VIEW_GUARD_V10) or row.get("supply_balance_only")):
        raise ValueError("Conflicting supply admission scopes")
    supply_balance_only = row.get("supply_balance_only", False) or admitted_supply
    if supply_balance_only and (guard not in (VIEW_GUARD_V8, VIEW_GUARD_V10) or inventory_pressure_only or position_rows_only
                                or row.get("position_ids") or "source_guard_ids" in row):
        raise ValueError("Supply balance recovery scope or version differs")
    if inventory_pressure_only and (guard != VIEW_GUARD_V7 or position_rows_only or row.get("position_ids")
                                    or "source_guard_ids" in row):
        raise ValueError("Inventory pressure recovery scope or version differs")
    if "source_guard_ids" in row:
        if guard not in SOURCE_CANDIDATE_PREDICATES:
            raise ValueError("Source guard withdrawals require v5 or later rules")
        return _project_source_guard_parent(row, pinned_sources=pinned_sources, guard=guard)
    path = local_path(row["bundle_path"])
    parent = read_json(path)
    sha = row["pdf_sha256"]
    if compute_run_id(parent) != row["run_id"] or parent["pdf_sha256"] != sha:
        raise ValueError("Archived bundle does not match the selected run")
    if parent.get("facts") or parent["admission_mode"] != "partial_item_level_text_views_only_no_review":
        return None, "existing_review_required"
    by_id = {v["item_id"]: v for v in parent["views"]}
    if len(by_id) != len(parent["views"]):
        raise ValueError("Duplicate archived item ID")
    admitted_ids = set(row.get("admitted_supply_ids", ())) if admitted_supply else set(row.get("position_ids", ()))
    if any(by_id[key]["review_status"] != "code_validated" or by_id[key]["diagnostics"] for key in admitted_ids):
        raise ValueError("Admitted audit must start from a machine-validated item")
    selected = admitted_ids.copy()
    for key, diagnostics in row["pending"].items():
        old = by_id[key]
        if old["review_status"] != "needs_code_repair" or old["diagnostics"] != diagnostics:
            raise ValueError("Selected database and archive decisions differ")
        if position_rows_only or _candidate(old, guard):
            selected.add(key)
    if not selected:
        return None, "diagnostics_unresolved"
    if supply_balance_only:
        from .supply_balance_effect import is_supply_price_pressure_claim
        from .supply_balance_only import is_supply_balance_only_claim
        selected = {key for key in selected if is_supply_balance_only_claim(by_id[key], persistent_surplus=guard == VIEW_GUARD_V10)
                    or is_supply_price_pressure_claim(by_id[key])}
        if not selected:
            return None, "insufficient_evidence"
    route = _route_for(path, parent)
    page_numbers = {by_id[key]["page_number"] for key in selected}
    use_cover = (guard in SUPPLY_GUARD_VERSIONS and (
        (pinned_sources is not None and "1" in pinned_sources)
        or (pinned_sources is None and any(
            by_id[key].get("attribution_name") and by_id[key]["page_number"] != 1
            and by_id[key].get("topic_slot") == "supply" for key in selected))))
    if use_cover:
        page_numbers.add(1)
    pages = load_cached_view_pages(route, sha, page_numbers=page_numbers,
                                   pinned_sources=pinned_sources, include_table_geometry=guard in INVENTORY_GUARD_VERSIONS,
                                   include_ocr_confidence=guard in SUPPLY_GUARD_VERSIONS)
    if use_cover:
        pages = with_publisher_page(pages, sha)
    occupied = Counter(_view_claim_key(v) for v in parent["views"] if v["review_status"] in {"code_validated", "verified"})
    fixed, sources = {}, {}
    edition_checked = False
    cutoff = None
    excluded_edition = False
    for old in parent["views"]:
        if old["item_id"] not in selected:
            continue
        page = pages.get(old["page_number"])
        if page is None:
            continue
        if supply_balance_only:
            checked = _recheck_supply_item(old, page, sha, row["products"], guard, old["item_id"] in admitted_ids)
        else:
            checked = _check_item(old, page, sha, row["products"], guard, position_rows_only=position_rows_only)
        if not checked or (inventory_pressure_only and not _inventory_pressure_change(old, checked)):
            continue
        if report_edition_version and old["page_number"] > 1 and checked["review_status"] == "code_validated":
            if not edition_checked:
                cutoff = _historical_edition_cutoff(local_path(parent["pdf_path"]), route, sha, max(page_numbers))
                edition_checked = True
            if cutoff and old["page_number"] >= cutoff:
                excluded_edition = True
                continue
        was_admitted = old["item_id"] in admitted_ids
        if was_admitted:
            occupied[_view_claim_key(old)] -= 1
        if checked["review_status"] == "code_validated":
            if occupied[_view_claim_key(checked)]:
                if was_admitted:
                    occupied[_view_claim_key(old)] += 1
                continue
            occupied[_view_claim_key(checked)] += 1
        fixed[old["item_id"]] = checked
        sources[str(old["page_number"])] = page["cached_source"]
        if use_cover and old.get("attribution_name") and old["page_number"] != 1 and 1 in pages:
            sources["1"] = pages[1]["cached_source"]
    if not fixed:
        return None, "historical_daily_edition" if excluded_edition else "insufficient_evidence"
    if not edition_checked and sha256(local_path(parent["pdf_path"])) != sha:
        raise ValueError("Source PDF checksum differs")
    parent_hash = sha256(path)
    views = [fixed.get(v["item_id"], v) for v in parent["views"]]
    pending = [v for v in parent["repair_needed"] if v["item_id"] not in fixed]
    pending.extend(v for v in fixed.values() if v["review_status"] == "needs_code_repair")
    usage = {key: 0 for key, value in parent["usage"].items() if type(value) is int}
    usage["source_extraction_usage"] = parent["usage"].get("source_extraction_usage", parent["usage"])
    meta = {"parent_run": row["run_id"], "parent_bundle": relative(path), "parent_sha256": parent_hash,
            "route_sha256": sha256(route), "sources": sources, "item_ids": sorted(fixed), "products": row["products"]}
    if report_edition_version:
        meta["report_edition_version"] = report_edition_version
    if position_rows_only:
        meta["position_rows_only"] = True
    if inventory_pressure_only:
        meta["inventory_pressure_only"] = True
    if supply_balance_only and not admitted_supply:
        meta["supply_balance_only"] = True
    if admitted_ids.intersection(fixed):
        meta["admitted_supply_ids" if admitted_supply else "position_ids"] = sorted(admitted_ids.intersection(fixed))
    digest = hashlib.sha256(json.dumps([meta, fixed], sort_keys=True).encode()).hexdigest()
    successor = {**parent, "version": f"{parent['version']}+{RECOVERY_VERSIONS[guard]}.{digest[:24]}",
                 "view_guard_version": guard, "view_recovery_projection": meta,
                 "views": views, "repair_needed": pending, "usage": usage,
                 "counts": {**parent["counts"], "repair_needed": len(pending),
                            "views_code_validated": sum(v["review_status"] == "code_validated" for v in views)}}
    successor.pop("non_price_projection", None)
    successor.pop("report_edition_projection", None)
    return successor, "proposed"


def replay_projection(bundle):
    meta = bundle["view_recovery_projection"]
    if meta.get("pending_field_only"):
        from .publish_pending_price_direction import replay_projection as replay_pending_fields
        return replay_pending_fields(bundle)
    path = local_path(meta["parent_bundle"])
    if sha256(path) != meta["parent_sha256"]:
        raise ValueError("Archived parent bundle checksum differs")
    parent = read_json(path)
    wanted = set(meta["item_ids"])
    row = {"bundle_path": meta["parent_bundle"], "run_id": meta["parent_run"], "products": meta["products"],
           "pdf_sha256": bundle["pdf_sha256"], "pending": {v["item_id"]: v["diagnostics"] for v in parent["views"]
                                                          if v["item_id"] in wanted and v["review_status"] == "needs_code_repair"},
           "position_ids": meta.get("position_ids", [])}
    if meta.get("source_guards_only"):
        row["source_guard_ids"] = meta["source_guard_ids"]
        row["source_guard_scope"] = meta["scope"]
    if meta.get("inventory_pressure_only"):
        row["inventory_pressure_only"] = True
    if meta.get("supply_balance_only"):
        row["supply_balance_only"] = True
    if "admitted_supply_ids" in meta:
        row["admitted_supply_ids"] = meta["admitted_supply_ids"]
    result, _ = project_parent(row, pinned_sources=meta["sources"], guard=bundle["view_guard_version"],
                               report_edition_version=meta.get("report_edition_version"),
                               position_rows_only=meta.get("position_rows_only", False))
    if result != bundle:
        raise ValueError("Cached view projection no longer reproduces the archived decision")
    return result


def _preview(row, directory, guard=VIEW_GUARD_VERSION, position_rows_only=False, report_edition_version=None):
    summary = {"parent_run": row["run_id"], "examined": sum(len(row.get(key, ())) for key in
               ("pending", "position_ids", "source_guard_ids", "admitted_supply_ids"))}
    try:
        bundle, status = project_parent(row, guard=guard, position_rows_only=position_rows_only,
                                        report_edition_version=report_edition_version)
        if bundle:
            dest = directory / "bundles" / compute_run_id(bundle) / "bundle.json"
            if dest.exists():
                if read_json(dest) != bundle:
                    raise ValueError("Conflicting archived proposal")
            else:
                write_json(dest, bundle)
            summary.update(bundle=relative(dest), sha256=sha256(dest),
                           proposed=len(bundle["view_recovery_projection"]["item_ids"]))
    except (KeyError, OSError, ValueError, pymupdf.FileDataError) as exc:
        status = "source_error"
        summary["error"] = str(exc)
    return {**summary, "status": status}


def _apply(entry):
    if "bundle" not in entry:
        return entry
    path = local_path(entry["bundle"])
    if sha256(path) != entry["sha256"]:
        raise ValueError("Preview bundle checksum differs")
    with try_sha_lock(read_json(path)["pdf_sha256"]) as acquired:
        if not acquired:
            return {**entry, "status": "busy"}
        store = DigestV2Store()
        result = store.import_bundle(path, dry_run=True)
        status = result.get("projection_status")
        if not status:
            result = store.import_bundle(path, defer_scale_sync=True)
            status = result.get("projection_status", "published")
        return {**entry, "status": status}


def batch(directory, command, workers):
    meta = read_json(directory / "snapshot.json")
    if sha256(directory / "sources.jsonl") != meta["sha256"]:
        raise ValueError("Snapshot checksum differs")
    # The two earlier snapshot formats predate explicit rule version pinning.
    guard = meta.get("view_guard_version", VIEW_GUARD_V2 if "admitted_position_items" in meta else VIEW_GUARD_V1)
    if guard not in RECOVERY_VERSIONS:
        raise ValueError("Unsupported snapshot rule version")
    input_file = directory / ("sources.jsonl" if command == "check" else "check.jsonl")
    if command == "apply" and sha256(input_file) != read_json(directory / "check-summary.json")["sha256"]:
        raise ValueError("Preview manifest checksum differs")
    stats = Counter()
    with input_file.open() as lines, ProcessPoolExecutor(max_workers=workers) as pool:
        rows = map(json.loads, lines)
        results = (pool.map(_preview, rows, repeat(directory), repeat(guard),
                            repeat(meta.get("position_rows_only", False)), repeat(meta.get("report_edition_version")),
                            chunksize=8) if command == "check"
                   else pool.map(_apply, rows, chunksize=8))
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, delete=False) as output:
            for result in results:
                output.write(json.dumps(result, ensure_ascii=False) + "\n")
                stats[result["status"] + "_reports"] += 1
                stats["examined"] += result["examined"]
                if "proposed" in result:
                    stats[result["status"] + "_items"] += result["proposed"]
            output.flush()
            os.fsync(output.fileno())
        os.replace(output.name, directory / (command + ".jsonl"))
    stats["sha256"] = sha256(directory / (command + ".jsonl"))
    write_json(directory / (command + "-summary.json"), dict(stats))
    return dict(stats)


def verify(store, directory):
    manifest = directory / "apply.jsonl"
    if sha256(manifest) != read_json(directory / "apply-summary.json")["sha256"]:
        raise ValueError("Published manifest checksum differs")
    stats = Counter()
    reasons = Counter()
    with store.session() as conn, manifest.open() as records:
        for line in records:
            item = json.loads(line)
            if item["status"] not in {"published", "already_published"}:
                continue
            path = local_path(item["bundle"])
            if sha256(path) != item["sha256"]:
                raise ValueError("Published bundle checksum differs")
            bundle = read_json(path)
            meta = bundle["view_recovery_projection"]
            if meta.get("source_guards_only"):
                from .repair_non_price_directions import _check_parent_fact_rows
                archived_parent = read_json(local_path(meta["parent_bundle"]))
                if bundle["facts"] != archived_parent["facts"]:
                    raise ValueError("Withdrawal changed archived facts")
                child_facts = conn.execute("SELECT * FROM ima_reports.digest_v2_facts WHERE run_id=%s",
                                           (compute_run_id(bundle),)).fetchall()
                _check_parent_fact_rows(child_facts, archived_parent["facts"])
            current = conn.execute(
                "SELECT run_id,usage FROM ima_reports.digest_v2_latest_runs WHERE pdf_sha256=%s",
                (bundle["pdf_sha256"],),
            ).fetchone()
            if (not current or current["run_id"] != compute_run_id(bundle)
                    or current["usage"] != bundle["usage"] or current["usage"]["calls"] != 0):
                raise ValueError("Latest run or usage differs from the published bundle")
            rows = conn.execute("""
                SELECT v.item_id,v.review_status,v.evidence,v.quote,v.statement,v.price_implication,
                       v.price_direction,v.price_level,v.direction,v.strategy_action,v.metric_direction,v.stance_type,v.topic_slot,v.driver_tags,v.diagnostics,p.review_status AS parent_status,p.diagnostics AS previous
                  FROM ima_reports.digest_v2_views v JOIN ima_reports.digest_v2_views p USING(item_id)
                 WHERE v.run_id=%s AND p.run_id=%s AND v.item_id=ANY(%s)
            """, (current["run_id"], meta["parent_run"], meta["item_ids"])).fetchall()
            expected = {v["item_id"]: v for v in bundle["views"] if v["item_id"] in meta["item_ids"]}
            if {r["item_id"] for r in rows} != set(expected):
                raise ValueError("Published or parent items are missing")
            for row in rows:
                was_admitted = row["item_id"] in (*meta.get("position_ids", ()), *meta.get("source_guard_ids", ()),
                                                  *meta.get("admitted_supply_ids", ()))
                if (row["parent_status"] != ("code_validated" if was_admitted else "needs_code_repair")
                        or row["review_status"] != expected[row["item_id"]]["review_status"]
                        or any(row[k] != expected[row["item_id"]][k] for k in (
                            "evidence", "quote", "statement", "price_implication", "price_direction", "price_level", "direction", "strategy_action",
                            "stance_type", "metric_direction", "topic_slot", "driver_tags", "diagnostics"))):
                    raise ValueError("Database decision or source evidence differs from the published item")
                if not was_admitted and row["review_status"] == "needs_code_repair":
                    stats["pending_with_conflicting_evidence"] += 1
                elif not was_admitted:
                    stats["newly_admitted"] += 1
                elif row["review_status"] == "needs_code_repair":
                    stats["returned_to_pending"] += 1
                else:
                    stats["corrected_admitted"] += 1
                reasons.update(set(row["previous"]) - set(row["diagnostics"]))
                if meta.get("source_guards_only"):
                    stats["source_guard_withdrawals"] += int(row["review_status"] == "needs_code_repair")
            stats["reports"] += 1
            stats["items"] += len(rows)
    result = {**stats, "cleared_diagnostics": dict(reasons)}
    write_json(directory / "verified-publication.json", result)
    return result


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("command", choices=["snapshot", "check", "apply", "verify"])
    cli.add_argument("directory", type=Path)
    cli.add_argument("--position-rows-only", action="store_true", help="Limit a new snapshot to position-row candidates; replay uses the saved scope")
    cli.add_argument("--source-guards-only", action="store_true", help="Snapshot admitted author views for source-bound v5 withdrawal")
    cli.add_argument("--experimental-v6", action="store_true", help="Pin the experimental v6 short-spot guard in a new snapshot")
    cli.add_argument("--guard-version", choices=tuple(RECOVERY_VERSIONS),
                     help="Pin a specific rule set when creating a new snapshot")
    cli.add_argument("--inventory-pressure-only", action="store_true",
                     help="Pin v7 and select pending source-bound inventory price pressure candidates")
    cli.add_argument("--supply-balance-only", action="store_true",
                     help="Pin v8 and select pending author supply drivers with a non-price direction diagnostic")
    cli.add_argument("--admitted-supply-only", action="store_true",
                     help="Pin v8 and check machine-validated supply drivers for unsupported price effects")
    dates = cli.add_mutually_exclusive_group()
    dates.add_argument("--year", type=int, help="Select one report year (default: 2025 for a new snapshot)")
    dates.add_argument("--all-dates", action="store_true", help="Include every report date, including undated runs")
    cli.add_argument("--workers", type=int, default=8)
    args = cli.parse_args()
    if args.workers < 1:
        cli.error("--workers must be positive")
    if args.guard_version and (args.command != "snapshot" or args.experimental_v6):
        cli.error("--guard-version selects a new snapshot and is incompatible with --experimental-v6")
    if (sum((args.source_guards_only, args.position_rows_only, args.inventory_pressure_only,
             args.supply_balance_only, args.admitted_supply_only)) > 1
            or ((args.inventory_pressure_only or args.supply_balance_only or args.admitted_supply_only) and args.experimental_v6)):
        cli.error("Choose one snapshot scope")
    directory = local_path(args.directory, must_exist=False)
    if args.command != "snapshot" and (args.all_dates or args.year is not None):
        meta = read_json(directory / "snapshot.json")
        if (args.all_dates and not meta.get("all_dates")) or (args.year is not None and meta.get("year") != args.year):
            cli.error("This snapshot has a different date scope")
    if args.admitted_supply_only and args.command != "snapshot" and not read_json(directory / "snapshot.json").get("admitted_supply_only"):
        cli.error("This snapshot has a different scope")
    if args.supply_balance_only and args.command != "snapshot" and not read_json(directory / "snapshot.json").get("supply_balance_only"):
        cli.error("This snapshot has a different scope")
    if args.inventory_pressure_only and args.command != "snapshot":
        if not read_json(directory / "snapshot.json").get("inventory_pressure_only"):
            cli.error("This snapshot has a different scope")
    if args.position_rows_only and args.command != "snapshot":
        if not read_json(directory / "snapshot.json").get("position_rows_only"):
            cli.error("This snapshot includes other views; use the position-row snapshot directory")
    if args.command == "snapshot":
        guard = VIEW_GUARD_VERSION
        if args.inventory_pressure_only:
            guard = VIEW_GUARD_V7
        elif args.supply_balance_only or args.admitted_supply_only:
            guard = VIEW_GUARD_V8
        elif args.experimental_v6:
            guard = VIEW_GUARD_V6
        if args.guard_version:
            guard = args.guard_version
        year = None if args.all_dates else (args.year if args.year is not None else 2025)
        result = snapshot(DigestV2Store(), year, directory, all_dates=args.all_dates,
                          position_rows_only=args.position_rows_only,
                          source_guards_only=args.source_guards_only,
                          inventory_pressure_only=args.inventory_pressure_only,
                          supply_balance_only=args.supply_balance_only, admitted_supply_only=args.admitted_supply_only, guard=guard)
    elif args.command == "verify":
        result = verify(DigestV2Store(), directory)
    else:
        result = batch(directory, args.command, args.workers)
    print(json.dumps(result,ensure_ascii=False,sort_keys=True), flush=True)


if __name__ == "__main__":
    main()
