"""Package pending independent reviews from a pinned local snapshot, with no model calls."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
from itertools import groupby
import json
import sqlite3
import zlib

import psycopg
import pymupdf

from .historical_independent_review_audit import _FIELDS, _same
from .historical_quarterly_fact_revision import VERSION as QUARTERLY_REVISION_VERSION, replay_quarterly_projection
from .history_claim_projection import _archived_route, _read_archive
from .independent_review_v10 import _hash, prepare_review
from .luna_digest_v2_store import compute_run_id
from .paths import ROOT, local_path, read_json, relative, sanitize_pg_value, sha256, write_bytes_atomic, write_json
from .printed_dated_close_comparison import PROOF_KEY as DATED_CLOSE_PROOF


def capture(folder):
    pinned = folder / "worklist.sqlite"
    if pinned.exists():
        if sha256(pinned) != read_json(folder / "snapshot.json")["sha256"]:
            raise ValueError("Review packet snapshot changed")
        return
    temp = folder / "worklist.building"
    if temp.exists():
        raise ValueError("Unfinished review packet snapshot exists")
    with closing(sqlite3.connect(temp)) as work, psycopg.connect("") as pg:
        pg.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        pg.execute("SET LOCAL search_path=ima_reports,pg_catalog")
        db, port, address, timestamp = pg.execute(
            "SELECT current_database(), current_setting('port'), inet_server_addr(), transaction_timestamp()"
        ).fetchone()
        if (db, port, address) != ("ima_reports", "5435", None):
            raise ValueError("Expected the project PostgreSQL socket")
        work.execute("""CREATE TABLE items(run TEXT,kind TEXT,iid TEXT,pdf_sha TEXT,bundle_path TEXT,
                        payload TEXT NOT NULL,PRIMARY KEY(run,kind,iid))""")
        statuses = {}
        for kind in ("facts", "views"):
            statuses[kind] = dict(pg.execute(f"""SELECT review_status,count(*) FROM digest_v2_{kind}
                JOIN digest_v2_latest_runs USING(run_id,pdf_sha256) GROUP BY 1"""))
            with pg.cursor(name="packet_" + kind) as rows:
                rows.execute(f"""SELECT c.run_id,%s::text,c.item_id,c.pdf_sha256,r.bundle_path,to_jsonb(c)::text
                    FROM digest_v2_{kind} c JOIN digest_v2_latest_runs l USING(run_id,pdf_sha256)
                    JOIN digest_v2_runs r USING(run_id,pdf_sha256) WHERE c.review_status='review_required'""", (kind,))
                work.executemany("INSERT INTO items VALUES(?,?,?,?,?,?)", rows)
        if work.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("Review snapshot failed integrity check")
        work.commit()
    temp.rename(pinned)
    write_json(folder / "snapshot.json", {"transaction_at": timestamp.isoformat(), "statuses": statuses,
                                          "sha256": sha256(pinned)})


def jobs(folder, reviewer, rules):
    with closing(sqlite3.connect(f"file:{folder/'worklist.sqlite'}?mode=ro", uri=True)) as work:
        rows = work.execute("SELECT run,kind,iid,pdf_sha,bundle_path,payload FROM items ORDER BY run,kind,iid")
        for run, group in groupby(rows, lambda r: r[0]):
            yield folder, reviewer, rules, run, list(group)


def _quarterly_revisions(bundle, item_ids):
    meta = bundle.get("revision_projection") or {}
    if meta.get("rule_version") != QUARTERLY_REVISION_VERSION:
        return {}
    selected = item_ids.intersection(meta["fact_ids"])
    if not selected:
        return {}
    replay = replay_quarterly_projection(bundle)
    meta = replay["revision_projection"]
    parent, parent_sha = _read_archive(local_path(meta["parent_bundle"]))
    if parent_sha != meta["parent_sha256"] or compute_run_id(parent) != meta["parent_run"]:
        raise ValueError("Quarterly prior fields differ from the replayed parent")
    original = {row["item_id"]: row for row in parent["facts"]}
    return {
        iid: {
            "rule_version": meta["rule_version"],
            "comparison_rule_version": meta["comparison_rule_version"],
            "parent_run": meta["parent_run"],
            "parent_bundle_sha256": meta["parent_sha256"],
            "proof_sha256": _hash(meta["proofs"][iid]),
            "original_fields": {"comparison_kind": original[iid]["comparison_kind"]},
            "proof": meta["proofs"][iid],
        }
        for iid in selected
    }


def _separate_native_family_requests(rows, archive):
    """Keep each prior packet protocol intact when v4 items share its report."""
    from .native_driver_projection import REASON
    from .native_driver_families import VERSION as families
    from .native_driver_relations import VERSION as relations

    current, previous, native, other = [], [], [], []
    has_families = False
    for record in rows:
        _, kind, iid, *_ = record
        row = archive[kind, iid]
        is_native = kind == "views" and row.get("review_reason") == REASON
        repairs = row.get("code_repairs") if is_native else None
        version = repairs[-1].get("source", {}).get("projection_version") if repairs else None
        (current if version == relations else previous).append(record)
        (native if is_native else other).append(record)
        has_families |= version == families
    if current and previous:
        return previous, current
    if has_families and other:
        return other, native
    return ()


def _pack(job):
    folder, reviewer, rule_hashes, run, rows = job
    entries, packets = [], []
    try:
        _, _, _, digest, bundle_path, _ = rows[0]
        path = local_path(bundle_path)
        bundle = read_json(path)
        if compute_run_id(bundle) != run or bundle["pdf_sha256"] != digest:
            raise ValueError("Source bundle identity differs")
        archive = {(k,r["item_id"]):r for k in ("facts","views") for r in bundle[k]}
        batches = _separate_native_family_requests(rows, archive)
        if batches:
            for batch in batches:
                outcomes, requests = _pack((folder, reviewer, rule_hashes, run, batch))
                entries.extend(outcomes)
                packets.extend(requests)
            return entries, packets
        source = _archived_route(path, bundle)
        if not source:
            raise ValueError("Original page route unavailable")
        route_path, route, route_sha = source
        pdf = local_path(bundle["pdf_path"])
        if sha256(pdf) != digest or route["pdf_sha256"] != digest:
            raise ValueError("Source PDF identity differs")
        scanned_closes = {
            (kind, iid): archive[kind, iid]["page_number"] for _, kind, iid, *_ in rows
            if kind == "facts" and (archive[kind, iid].get(DATED_CLOSE_PROOF) or {}).get("scanned_proof")
        }
        if scanned_closes and len(rows) > 1:
            with pymupdf.open(pdf) as document:
                fallback_pages = {number for number in scanned_closes.values()
                                  if 1 <= number <= len(document) and not document[number - 1].get_text("text").strip()}
            groups_by_context = defaultdict(list)
            for row in rows:
                key = row[1], row[2]
                fallback = (archive[key][DATED_CLOSE_PROOF]["full_source"]
                            if scanned_closes.get(key) in fallback_pages else None)
                groups_by_context[fallback].append(row)
            if len(groups_by_context) > 1:
                # The fact's OCR clause fills an otherwise blank page context. Siblings
                # retain their own original text and image when a page is shared.
                for members in groups_by_context.values():
                    outcomes, requests = _pack((folder, reviewer, rule_hashes, run, members))
                    entries.extend(outcomes)
                    packets.extend(requests)
                return entries, packets
        deps = dict(pdf_sha256=digest, route_sha256=route_sha, parent_bundle_sha256=sha256(path), rule_sha256=rule_hashes)
        from .scoped_patch_review_policy import REASON as PATCH_REVIEW
        if any(kind == "views" and archive[kind, iid].get("review_reason") == PATCH_REVIEW
               for _, kind, iid, *_ in rows):
            sources = ["scoped_patch_review_policy"]
            if bundle.get("revision_projection", {}).get("rule_version") == "revision-projection-v1-scoped-patch-admission":
                sources.append("historical_scoped_patch_review")
            deps["rule_sha256"] = {**rule_hashes, **{
                name: sha256(ROOT / "agent" / (name + ".py")) for name in sources}}
        if any(kind == "facts" and archive[kind, iid].get("section_symbol_return_proof")
               for _, kind, iid, *_ in rows):
            deps["rule_sha256"] = {**deps["rule_sha256"], **{
                name: sha256(ROOT / "agent" / (name + ".py")) for name in
                ("section_symbol_return", "native_line_visibility", "historical_native_fact_revision")}}
        if any(kind == "facts" and archive[kind, iid].get("section_session_return_proof")
               for _, kind, iid, *_ in rows):
            deps["rule_sha256"] = {**deps["rule_sha256"], **{
                name: sha256(ROOT / "agent" / (name + ".py"))
                for name in ("section_session_return", "native_line_visibility", "historical_native_fact_revision")
            }}
        if any(kind == "facts" and archive[kind, iid].get("printed_flat_comparison_level_proof")
               for _, kind, iid, *_ in rows):
            deps["rule_sha256"] = {**deps["rule_sha256"], **{
                name: sha256(ROOT / "agent" / (name + ".py"))
                for name in ("printed_flat_comparison_level", "native_line_visibility", "historical_native_fact_revision")
            }}
        if any(kind == "facts" and archive[kind, iid].get("printed_regional_profit_level_proof")
               for _, kind, iid, *_ in rows):
            deps["rule_sha256"] = {**deps["rule_sha256"], **{
                name: sha256(ROOT / "agent" / (name + ".py"))
                for name in ("printed_regional_profit_level", "native_watermarked_text",
                             "native_line_visibility", "historical_native_fact_revision")
            }}
        if any(kind == "facts" and archive[kind, iid].get("printed_receipt_total_level_proof")
               for _, kind, iid, *_ in rows):
            deps["rule_sha256"] = {**deps["rule_sha256"], **{
                name: sha256(ROOT / "agent" / (name + ".py"))
                for name in ("printed_receipt_total_level", "native_watermarked_text",
                             "native_line_visibility", "historical_native_fact_revision")
            }}
        from .historical_egg_summary_repeat import review_support as egg_repeat_support
        egg_repeats = egg_repeat_support(bundle, [archive[kind, iid] for _, kind, iid, *_ in rows
                                                       if kind == "views"])
        if egg_repeats:
            deps["rule_sha256"] = {**deps["rule_sha256"], **{
                name: sha256(ROOT / "agent" / (name + ".py"))
                for name in ("historical_egg_summary_repeat", "printed_egg_summary_repeat", "native_line_visibility")
            }}
        from . import historical_native_fact_revision, printed_comparison_close_review
        from . import (printed_energy_unit_levels, printed_generic_quantity_comparison, printed_negative_level_tokens, printed_pct_rate_changes,
                       printed_percentage_intervals, printed_property_parallel_yoy, printed_rebased_inventory_breakdown, printed_yoy_movement_type)
        native_close_ids = {}
        native_close_pages = None
        for rule in (*printed_comparison_close_review.RULES, printed_energy_unit_levels, printed_generic_quantity_comparison, printed_negative_level_tokens, printed_pct_rate_changes, printed_percentage_intervals, printed_property_parallel_yoy, printed_rebased_inventory_breakdown, printed_yoy_movement_type):
            matched = [archive[kind, iid] for _, kind, iid, *_ in rows
                       if kind == "facts" and archive[kind, iid].get(rule.PROOF_KEY)]
            if not matched:
                continue
            required_rules = [historical_native_fact_revision, rule]
            ordinary = [row for row in matched if "ordinary_original_diagnostics" in row[rule.PROOF_KEY]]
            if ordinary:
                from .luna_digest_v2_reproject import build_pages_from_route

                native_close_ids.update({row["item_id"]: rule for row in ordinary})
                native_close_pages = build_pages_from_route(route)[0]
                required_rules.append(printed_comparison_close_review)
            historical = [row for row in matched if "ordinary_original_diagnostics" not in row[rule.PROOF_KEY]]
            if historical:
                from .historical_revision_projection import _ancestors

                candidates = [ancestor for ancestor in _ancestors(path, bundle, digest).values()
                              if ancestor.get("revision_projection", {}).get("rule_version") == rule.REVISION]
                for row in historical:
                    source = next((ancestor for ancestor in candidates if row in ancestor["facts"]), None)
                    if source is None:
                        raise ValueError("Original close comparison projection is missing")
                    historical_native_fact_revision.replay(rule, source)
            deps["rule_sha256"] = {**deps["rule_sha256"], **{
                module.__name__.rsplit(".", 1)[-1]: sha256(module.__file__) for module in required_rules
            }}
        from . import historical_dated_close_comparison, printed_dated_close_comparison
        dated_close_ids = {
            iid for _, kind, iid, *_ in rows
            if kind == "facts" and archive[kind, iid].get(printed_dated_close_comparison.PROOF_KEY)
        }
        dated_close_pages = None
        if dated_close_ids:
            if bundle.get("revision_projection", {}).get("rule_version") == historical_dated_close_comparison.REVISION:
                historical_dated_close_comparison.replay(bundle)
            else:
                from .luna_digest_v2_reproject import build_pages_from_route
                dated_close_pages = build_pages_from_route(route)[0]
            deps["rule_sha256"] = {**deps["rule_sha256"], **{
                module.__name__.rsplit(".", 1)[-1]: sha256(module.__file__)
                for module in (historical_dated_close_comparison, printed_dated_close_comparison)
            }}
        revisions = _quarterly_revisions(bundle, {iid for _, kind, iid, *_ in rows if kind == "facts"})
        from .price_read_protection import OUTLOOK_ROW_PENDING, PRODUCT_SENTIMENT_PENDING
        from .historical_sentiment_review import verified_scopes
        from .historical_outlook_review import support_pages as outlook_support_pages, verified_outlooks
        from .limited_price_projection import HOLD_DIAGNOSTIC as QUALIFIED_PRICE_PENDING, verify_review_source
        from . import contract_open_interest_review, emotion_logic_review, emotion_logic_scope
        from . import numbered_risk_product_review, option_volatility_reference_review
        from . import quantity_percentage_review, weekly_inventory_review, weekly_inventory_list
        from . import regional_inventory_endpoints_review, side_label_risk_review, repeated_product_risk_review
        from . import side_label_risk_attribution_review, publisher_credit_review, volatility_risk_review
        attribution_ids = {iid for _, kind, iid, *_ in rows
                           if kind == "views" and side_label_risk_attribution_review.applies(archive[kind, iid])}

        from . import printed_energy_product_review
        from . import conditional_input_demand_review, conditional_supply_review
        from . import position_outlook_grid, position_outlook_grid_review
        position_grid_ids = {iid for _, kind, iid, *_ in rows
                             if kind == "views" and position_outlook_grid_review.applies(archive[kind, iid])}
        if position_grid_ids:
            from .luna_digest_v2_reproject import build_pages_from_route
            from .scanned_basis_prepared import load_scanned_basis_prepared_ref

            meta = bundle.get("revision_projection") or {}
            if meta.get("prepared_path"):
                position_prepared_path = local_path(meta["prepared_path"])
                if sha256(position_prepared_path) != meta["prepared_sha256"]:
                    raise ValueError("Printed position opinion prepared artifact differs")
                position_prepared = read_json(position_prepared_path)
            else:
                _, position_prepared = load_scanned_basis_prepared_ref(route[position_outlook_grid.REFERENCE_KEY])
            position_pages, _ = build_pages_from_route(route)
            deps["rule_sha256"] = {**deps["rule_sha256"], **{
                name: sha256(ROOT / "agent" / (name + ".py")) for name in (
                    "position_outlook_grid", "position_outlook_grid_audit", "position_outlook_grid_review", "view_driver_cells")
            }}
        from . import scanned_daily_comment_review, scanned_daily_comment_scope, scanned_regional_supply_review
        scanned_comment_ids = {iid for _, kind, iid, *_ in rows
                               if kind == "views" and (scanned_daily_comment_review.applies(archive[kind, iid])
                                                      or scanned_regional_supply_review.applies(archive[kind, iid]))}
        if scanned_comment_ids:
            from .luna_digest_v2_reproject import build_pages_from_route
            from .scanned_basis_prepared import load_scanned_basis_prepared_ref

            scanned_comment_pages, _ = build_pages_from_route(route)
            meta = bundle.get("revision_projection") or {}
            if meta.get("prepared_path"):
                prepared_path = local_path(meta["prepared_path"])
                if sha256(prepared_path) != meta["prepared_sha256"]:
                    raise ValueError("Scanned commentary prepared artifact differs")
                scanned_comment_prepared = read_json(prepared_path)
            else:
                _, scanned_comment_prepared = load_scanned_basis_prepared_ref(route[scanned_daily_comment_scope.REFERENCE_KEY])
            deps["rule_sha256"] = {**deps["rule_sha256"], **{
                name: sha256(ROOT / "agent" / (name + ".py")) for name in (
                    "scanned_daily_comment_review", "scanned_daily_comment_scope", "scanned_daily_comment_rows",
                    *(("scanned_regional_supply", "scanned_regional_supply_review") if any(
                        scanned_regional_supply_review.applies(archive["views", iid]) for iid in scanned_comment_ids) else ()))
            }}
        if attribution_ids:
            from .numbered_risk_product_scope import _paper_lines

            deps["rule_sha256"] = {**deps["rule_sha256"], **{
                name: sha256(ROOT / "agent" / (name + ".py")) for name in
                ("side_label_risk_attribution", "side_label_risk_attribution_review", "side_label_risk_attribution_audit")
            }}
        energy_rows = [archive[kind, iid] for _, kind, iid, *_ in rows
                       if kind == "views" and printed_energy_product_review.applies(archive[kind, iid])]
        energy_ids = {r["item_id"] for r in energy_rows}
        if energy_ids:
            energy_deps = list(printed_energy_product_review.DEPENDENCIES)
            if any(printed_energy_product_review.is_summary(row) for row in energy_rows):
                energy_deps.extend(printed_energy_product_review.SUMMARY_DEPENDENCIES)
            deps["rule_sha256"] = {**deps["rule_sha256"], **{
                name: sha256(ROOT / "agent" / (name + ".py")) for name in energy_deps}}
        from . import printed_calendar_spread as spread_rule, printed_calendar_spread_review as spread_review
        spread_ids = {iid for _, kind, iid, *_ in rows if kind == "views" and spread_review.applies(archive[kind, iid])}
        spread_scopes = {}
        if spread_ids:
            from .historical_printed_outlook_logic import edition_scope, source_receipt
            from .historical_quote_claim_identity import _stage_outputs
            from .luna_digest_v2_reproject import build_pages_from_route

            _, spread_active = edition_scope(route, pdf, bundle)
            spread_pages, _ = build_pages_from_route(route)
            spread_stages = _stage_outputs(route_path, digest, spread_ids)
            deps["rule_sha256"] = {**deps["rule_sha256"], **{
                name: sha256(ROOT / "agent" / (name + ".py")) for name in spread_review.DEPENDENCIES}}
        demand_ids = {iid for _, kind, iid, *_ in rows if kind == "views" and conditional_input_demand_review.applies(archive[kind,iid])}
        demand_scopes = {}
        if demand_ids:
            from .historical_conditional_input_demand import first_receipt
            from .historical_printed_outlook_logic import edition_scope
            from .historical_quote_claim_identity import _stage_outputs
            from . import conditional_input_projection as demand_rule

            _, demand_active = edition_scope(route, pdf, bundle)
            demand_stages = _stage_outputs(route_path, digest, demand_ids)
            deps["rule_sha256"] = {**deps["rule_sha256"], **{
                name: sha256(ROOT / "agent" / (name + ".py")) for name in conditional_input_demand_review.DEPENDENCIES}}
        conditional_ids = {iid for _, kind, iid, *_ in rows if kind == "views" and conditional_supply_review.applies(archive[kind, iid])}
        if conditional_ids:
            from .luna_digest_v2_reproject import build_pages_from_route

            conditional_pages, _ = build_pages_from_route(route)
            deps["rule_sha256"] = {**deps["rule_sha256"], **{
                name: sha256(ROOT / "agent" / (name + ".py")) for name in
                ("conditional_supply_review", "conditional_supply_scope", "morning_outlook_rows", "historical_driver_fields")
            }}
        from . import native_driver_projection, native_driver_coverage_review
        native_ids = {iid for _, kind, iid, *_ in rows if kind == "views"
                      and archive[kind, iid].get("review_reason") == native_driver_projection.REASON}
        if native_ids:
            from .native_driver_relations import review_dependencies

            deps["rule_sha256"] = {**deps["rule_sha256"], **{
                name: sha256(ROOT / "agent" / (name + ".py"))
                for name in review_dependencies(archive["views", iid] for iid in native_ids)
            }}
        marked = [archive[kind, iid] for _, kind, iid, *_ in rows if kind == "views" and iid not in native_ids and iid not in attribution_ids and iid not in energy_ids
                  and not numbered_risk_product_review.applies(archive[kind, iid])
                  and not side_label_risk_review.applies(archive[kind, iid])
                  and not repeated_product_risk_review.applies(archive[kind, iid])
                  and not publisher_credit_review.applies(archive[kind, iid])
                  and not volatility_risk_review.applies(archive[kind, iid])
                  and not position_outlook_grid_review.applies(archive[kind, iid])
                  and PRODUCT_SENTIMENT_PENDING in (archive[kind, iid].get("diagnostics") or ())]
        numbered_ids = {iid for _, kind, iid, *_ in rows
                        if kind == "views" and numbered_risk_product_review.applies(archive[kind, iid])}
        side_label_ids = {iid for _, kind, iid, *_ in rows
                          if kind == "views" and side_label_risk_review.applies(archive[kind, iid])}
        repeated_risk_ids = {iid for _, kind, iid, *_ in rows
                             if kind == "views" and (repeated_product_risk_review.applies(archive[kind, iid])
                                                      or publisher_credit_review.applies(archive[kind, iid])
                                                      or volatility_risk_review.applies(archive[kind, iid]))}
        from . import printed_single_option_contract, single_option_order_review
        option_order_ids = {iid for _, kind, iid, *_ in rows if kind == "views"
                            and single_option_order_review.applies(archive[kind, iid])}
        if numbered_ids or side_label_ids or repeated_risk_ids or attribution_ids or option_order_ids:
            from .historical_continuous_issue import restore_continuous_issue
            from .historical_same_issue_pages import restore_same_issue_pages
            from .history_claim_projection import adapt_route
            from .luna_digest_v2_reproject import build_pages_from_route

            effective, edition = adapt_route(route, pdf, bundle)
            effective, edition = restore_continuous_issue(route, effective, edition, pdf, bundle)
            effective, edition = restore_same_issue_pages(route, effective, edition, pdf, bundle)
            numbered_pages, _ = build_pages_from_route(effective)
            excluded = {entry["page_number"] for artifact in (bundle, route)
                        for entry in artifact.get("skipped_pages", ())}
            numbered_active = set(edition["active_pages"]).intersection(numbered_pages) - excluded
            rule_sources = {"price_read_protection"}
            if option_order_ids:
                rule_sources.update(("printed_single_option_contract", "single_option_order_review",
                                     "native_line_visibility", "native_watermarked_text"))
            if numbered_ids:
                rule_sources.update(("numbered_risk_product_review", "numbered_risk_product_scope"))
            if side_label_ids:
                rule_sources.update(("side_label_risk_review", "side_label_risk_scope",
                                     "numbered_risk_product_scope"))
            if any(publisher_credit_review.applies(archive["views", iid]) for iid in repeated_risk_ids):
                rule_sources.update(("publisher_credit_risk", "publisher_credit_review", "native_line_visibility"))
            if any(volatility_risk_review.applies(archive["views", iid]) for iid in repeated_risk_ids):
                rule_sources.update(("ruled_two_sided_volatility_risk", "volatility_risk_review", "native_line_visibility"))
            if repeated_risk_ids:
                rule_sources.update(("repeated_product_risk_review", "repeated_product_risk_row",
                                     "numbered_risk_product_scope"))
            deps["rule_sha256"] = {**deps["rule_sha256"], **{
                name: sha256(ROOT / "agent" / (name + ".py")) for name in sorted(rule_sources)
            }}
        outlook_rows = [archive[kind, iid] for _, kind, iid, *_ in rows if kind == "views" and iid not in energy_ids
                        and OUTLOOK_ROW_PENDING in (archive[kind, iid].get("diagnostics") or ())]
        has_qualified_price = any(kind == "views" and QUALIFIED_PRICE_PENDING in archive[kind, iid].get("diagnostics", ())
                                  for _, kind, iid, *_ in rows)
        if has_qualified_price:
            from .luna_digest_v2_reproject import build_pages_from_route

            price_pages, _ = build_pages_from_route(route)
            if route.get("projection_pages"):
                from .luna_digest_initial import _hash as hash_projection

                raw_pages = route["projection_pages"]
                if hash_projection(raw_pages) != bundle.get("projection_pages_sha256"):
                    raise ValueError("Qualified price archived projection pages differ")
                price_pages = {p["page_number"]: p for p in raw_pages}
            deps["rule_sha256"] = {**deps["rule_sha256"], **{
                name: sha256(ROOT / "agent" / (name + ".py")) for name in ("limited_price_projection", "limited_price_outlook")
            }}
        contexts, images, qualified_prices, emotion_logic_scopes = {}, {}, {}, {}
        emotion_ids = {iid for _, kind, iid, *_ in rows if kind == "views" and emotion_logic_review.applies(archive[kind, iid])}
        if emotion_ids:
            deps["rule_sha256"] = {**deps["rule_sha256"], **{
                name: sha256(ROOT / "agent" / (name + ".py"))
                for name in ("emotion_logic_review", "emotion_logic_scope", "price_read_protection")
            }}
        inventory_ids = {iid for _, kind, iid, *_ in rows if kind == "facts" and weekly_inventory_review.applies(archive[kind, iid])}
        repeated_inventory = weekly_inventory_list.overlaps(bundle["facts"]) if inventory_ids else {}
        if inventory_ids:
            deps["rule_sha256"] = {**deps["rule_sha256"], **{
                name: sha256(ROOT / "agent" / (name + ".py")) for name in ("weekly_inventory_review", "weekly_inventory_list")
            }}
        quantity_ids = {iid for _, kind, iid, *_ in rows
                        if kind == "facts" and quantity_percentage_review.applies(archive[kind, iid])}
        if quantity_ids:
            deps["rule_sha256"] = {**deps["rule_sha256"], **{
                name: sha256(ROOT / "agent" / (name + ".py"))
                for name in ("quantity_percentage_review", "printed_quantity_percentage")
            }}
        position_ids = {iid for _, kind, iid, *_ in rows
                        if kind == "facts" and contract_open_interest_review.applies(archive[kind, iid])}
        if position_ids:
            deps["rule_sha256"] = {**deps["rule_sha256"], **{
                name: sha256(ROOT / "agent" / (name + ".py"))
                for name in ("contract_open_interest_review", "printed_contract_open_interest")
            }}
        from . import daily_lot_comparison_review, previous_session_lot_levels_review, previous_session_lots_review, previous_session_price_glyph_review, previous_session_price_review, warning_ratio_review

        lot_ids = {iid for _, kind, iid, *_ in rows
                   if kind == "facts" and daily_lot_comparison_review.applies(archive[kind, iid])}
        warning_ids = {iid for _, kind, iid, *_ in rows
                       if kind == "facts" and warning_ratio_review.applies(archive[kind, iid])}
        session_ids = {iid for _, kind, iid, *_ in rows
                       if kind == "facts" and previous_session_lots_review.applies(archive[kind, iid])}
        if session_ids:
            deps["rule_sha256"] = {**deps["rule_sha256"], **{
                name: sha256(ROOT / "agent" / (name + ".py")) for name in (
                    "previous_session_lots_review", "printed_previous_session_lots", "printed_daily_lot_comparison")
            }}
        level_ids = {iid for _, kind, iid, *_ in rows
                     if kind == "facts" and previous_session_lot_levels_review.applies(archive[kind, iid])}
        if level_ids:
            deps["rule_sha256"] = {**deps["rule_sha256"], **{
                name: sha256(ROOT / "agent" / (name + ".py")) for name in (
                    "previous_session_lot_levels_review", "printed_previous_session_lot_levels",
                    "previous_session_report_context", "printed_previous_session_lots", "printed_daily_lot_comparison",
                )
            }}
        closing_price_ids = {iid for _, kind, iid, *_ in rows
                             if kind == "facts" and previous_session_price_review.applies(archive[kind, iid])}
        if closing_price_ids:
            deps["rule_sha256"] = {**deps["rule_sha256"], **{
                name: sha256(ROOT / "agent" / (name + ".py")) for name in (
                    "previous_session_price_review", "printed_previous_session_prices", "previous_session_report_context",
                    "printed_previous_session_lots", "printed_daily_lot_comparison", "historical_option_comparison",
                )
            }}
        glyph_price_ids = {iid for _, kind, iid, *_ in rows
                           if kind == "facts" and previous_session_price_glyph_review.applies(archive[kind, iid])}
        if glyph_price_ids:
            deps["rule_sha256"] = {**deps["rule_sha256"], **{
                name: sha256(ROOT / "agent" / (name + ".py")) for name in (
                    "previous_session_price_glyph_review", "printed_previous_session_price_glyph",
                    "same_page_numeric_glyphs", "printed_previous_session_prices", "previous_session_report_context",
                )
            }}
        if lot_ids or warning_ids or session_ids or level_ids or closing_price_ids or glyph_price_ids:
            from .historical_same_issue_pages import restore_same_issue_pages
            from .history_claim_projection import adapt_route
            from .luna_digest_v2_reproject import build_pages_from_route

            effective, edition = adapt_route(route, pdf, bundle)
            effective, edition = restore_same_issue_pages(route, effective, edition, pdf, bundle)
            ratio_pages, _ = build_pages_from_route(effective)
            ratio_active = set(edition["active_pages"])
        if warning_ids:
            deps["rule_sha256"] = {**deps["rule_sha256"], **{
                name: sha256(ROOT / "agent" / (name + ".py"))
                for name in ("warning_ratio_review", "printed_warning_ratio")
            }}
        if lot_ids:
            deps["rule_sha256"] = {**deps["rule_sha256"], **{
                name: sha256(ROOT / "agent" / (name + ".py"))
                for name in ("daily_lot_comparison_review", "printed_daily_lot_comparison")
            }}
        option_ids = {iid for _, kind, iid, *_ in rows
                      if kind == "facts" and option_volatility_reference_review.applies(archive[kind, iid])}
        if option_ids:
            from .luna_digest_v2_reproject import build_pages_from_route
            from . import named_option_volatility_state

            option_pages, _ = build_pages_from_route(route)
            option_rules = ["option_volatility_reference_review", "option_volatility_state",
                            "scanned_option_volatility_reference"]
            if any(archive["facts", iid][option_volatility_reference_review.PROOF_KEY]["source_proof"]["rule_version"]
                   == named_option_volatility_state.VERSION for iid in option_ids):
                option_rules.append("named_option_volatility_state")
            deps["rule_sha256"] = {**deps["rule_sha256"], **{
                name: sha256(ROOT / "agent" / (name + ".py")) for name in option_rules
            }}
        regional_ids = {iid for _, kind, iid, *_ in rows
                        if kind == "facts" and regional_inventory_endpoints_review.applies(archive[kind, iid])}
        if regional_ids:
            from .historical_continuous_issue import restore_continuous_issue
            from .historical_same_issue_pages import restore_same_issue_pages
            from .history_claim_projection import adapt_route
            from .luna_digest_v2_reproject import build_pages_from_route

            effective, edition = adapt_route(route, pdf, bundle)
            effective, edition = restore_continuous_issue(route, effective, edition, pdf, bundle)
            effective, edition = restore_same_issue_pages(route, effective, edition, pdf, bundle)
            regional_pages, _ = build_pages_from_route(effective)
            excluded = {entry["page_number"] for artifact in (bundle, route)
                        for entry in artifact.get("skipped_pages", ())}
            regional_active = set(edition["active_pages"]).intersection(regional_pages) - excluded
            deps["rule_sha256"] = {**deps["rule_sha256"], **{
                name: sha256(ROOT / "agent" / (name + ".py"))
                for name in ("regional_inventory_endpoints_review", "regional_inventory_delta",
                             "inventory_endpoint_change", "printed_endpoint_decimal")
            }}
        from .dated_inventory_summary import VERSIONS as dated_versions
        groups = defaultdict(list)
        with pymupdf.open(pdf) as doc:
            if len(doc) != bundle["page_count"] or route["page_count"] != len(doc):
                raise ValueError("Physical page count differs")
            attribution_paper = [_paper_lines(page) if not page.rotation else [] for page in doc] if attribution_ids else None
            energy_scopes = printed_energy_product_review.historical_inputs(energy_rows, bundle, route_path, route, doc, digest, path)
            scopes = verified_scopes(marked, route_path, digest, doc)
            from . import named_supply_price_support_review
            if any(scope.get("rule_version") == named_supply_price_support_review.VERSION for scope in scopes.values()):
                deps["rule_sha256"].update({name: sha256(ROOT / "agent" / (name + ".py")) for name in
                    ("named_supply_price_support_review", "named_supply_price_support",
                     "historical_named_supply_price_support", "native_line_visibility")})
            from . import printed_lithium_supply_ceiling_review as lithium
            if any(scope.get("rule_version") == lithium.VERSION for scope in scopes.values()):
                deps["rule_sha256"].update({name: sha256(ROOT / "agent" / (name + ".py")) for name in
                    ("printed_lithium_supply_ceiling_review", "printed_lithium_supply_ceiling",
                     "historical_lithium_supply_ceiling", "historical_named_supply_price_support",
                     "native_line_visibility")})
            outlooks, outlook_error = {}, None
            try:
                outlooks = verified_outlooks(outlook_rows, path, bundle, route_path, route, route_sha, digest, doc)
            except (ValueError, OSError, TypeError, KeyError) as error:
                outlook_error = str(error)
            for scope in scopes.values():
                if scope.get("rule_version") in dated_versions:
                    deps["rule_sha256"] = {**deps["rule_sha256"], **scope["rule_sha256"]}
            if scopes:
                deps["rule_sha256"] = {**deps["rule_sha256"], **{
                    name: sha256(ROOT / "agent" / (name + ".py")) for name in (
                        "historical_sentiment_review", "product_sentiment_list_scope", "price_read_protection")
                }}
            for scope in outlooks.values():
                deps["rule_sha256"].update(scope.get("rule_sha256", {}))
            if outlooks:
                deps["rule_sha256"] = {**deps["rule_sha256"], **{
                    name: sha256(ROOT / "agent" / (name + ".py")) for name in (
                        "historical_outlook_review", "contract_outlook_grid",
                        "historical_contract_outlook_revision", "price_read_protection", "morning_outlook_rows",
                        *(("signed_period_rating", "native_line_visibility", "report_byline") if any(
                            s["source_proof"].get("rule_version") == "signed-period-rating-v1" for s in outlooks.values()) else ()))
                }}
            for _, kind, iid, _, _, raw in rows:
                try:
                    stored = json.loads(raw)
                    row = archive[kind,iid]
                    if iid in native_close_ids:
                        number = row["page_number"]
                        if not (1 <= number <= len(doc) and number in native_close_pages
                                and printed_comparison_close_review.verify_review_source(
                                    native_close_ids[iid], row, native_close_pages[number], doc[number - 1], digest,
                                    bundle.get("projection_report_products", route.get("projection_report_products", ())),
                                )):
                            raise ValueError("Native close comparison review evidence no longer reproduces")
                    if iid in dated_close_ids and dated_close_pages is not None:
                        number = row["page_number"]
                        if not (1 <= number <= len(doc) and number in dated_close_pages
                                and printed_dated_close_comparison.verify_review_source(
                                    row, dated_close_pages[number], doc[number - 1], digest,
                                    bundle.get("projection_report_products", route.get("projection_report_products", ())),
                                )):
                            raise ValueError("Dated close review evidence no longer reproduces")
                    fields = _FIELDS[kind] | {"page_number","evidence","review_status","diagnostics"}
                    if any(not _same(k, sanitize_pg_value(row.get(k)), stored.get(k)) for k in fields):
                        raise ValueError("Archive fields differ from stored item")
                    if outlook_error and iid not in energy_ids and OUTLOOK_ROW_PENDING in (row.get("diagnostics") or ()):
                        raise ValueError(outlook_error)
                    if QUALIFIED_PRICE_PENDING in (row.get("diagnostics") or ()):
                        number = row["page_number"]
                        if not 1 <= number <= len(doc) or number not in price_pages:
                            raise ValueError("Qualified price original page outside the archived route")
                        source = verify_review_source(row, price_pages[number], doc[number - 1])
                        if not source:
                            raise ValueError("Qualified price fields still require program repair")
                        qualified_prices[iid] = source
                    if iid in emotion_ids:
                        proof = emotion_logic_scope.review_source(row)
                        emotion_logic_review.verify_original(row, proof, doc, digest)
                        emotion_logic_scopes[iid] = proof
                    if iid in spread_ids:
                        if not {1, row["page_number"]} <= spread_active:
                            raise ValueError("Calendar spread falls outside the original edition")
                        raw = source_receipt(spread_rule.original(row), spread_stages.get(iid, ()))
                        if not raw:
                            raise ValueError("Calendar spread lacks its original extraction")
                        spread_scopes[iid] = {**spread_review.verify_original(row, spread_pages, doc, digest),
                                              "extraction_receipt": raw}
                    if iid in demand_ids:
                        if not {1,row["page_number"]} <= demand_active:
                            raise ValueError("Conditional demand source is outside its original edition")
                        old = demand_rule.original(row, demand_rule.receipt(row))
                        raw = first_receipt(old, demand_stages.get(iid, ()),
                                            price_labels=demand_rule.receipt(row)["rule_version"] == demand_rule.PRICE_LABEL_VERSION)
                        if not raw:
                            raise ValueError("Conditional demand lacks its original field-level receipt")
                        demand_scopes[iid] = {**conditional_input_demand_review.verify_original(row, doc, digest),
                                              "extraction_receipt": raw}
                    if iid in conditional_ids:
                        number = row["page_number"]
                        conditional_proof = conditional_supply_review.verify_original(row, conditional_pages[number], doc[number - 1], digest)
                    if iid in attribution_ids:
                        number = row["page_number"]
                        original_declarations = {
                            entry["page_number"] for artifact in (bundle, route)
                            for entry in artifact.get("skipped_pages", ())
                            if entry["reason"] == "disclaimer_or_legal_boilerplate"
                        }
                        if not side_label_risk_attribution_review.support_in_edition(
                            row, numbered_active, original_declarations,
                        ):
                            raise ValueError("Risk report authorship support is outside its original edition")
                        side_label_risk_attribution_review.verify_original(
                            row, numbered_pages[number], doc, attribution_paper, digest,
                        )
                    if iid in repeated_risk_ids:
                        number = row["page_number"]
                        if number not in numbered_active:
                            raise ValueError("Repeated product risk source page is outside its original edition")
                        volatility_risk_review.verify_original(row, numbered_pages[number], doc[number - 1])
                    if iid in side_label_ids:
                        number = row["page_number"]
                        if number not in numbered_active:
                            raise ValueError("Side-label risk source page is outside its original edition")
                        side_label_risk_review.verify_review_source(row, numbered_pages[number], doc[number - 1])
                    if iid in option_order_ids:
                        number = row["page_number"]
                        if (number not in numbered_active or not printed_single_option_contract.verify_review_source(
                                row, numbered_pages[number], doc[number-1])):
                            raise ValueError("Single-option order does not reproduce on its active original page")
                    if iid in numbered_ids:
                        number = row["page_number"]
                        if number not in numbered_active:
                            raise ValueError("Numbered risk review source page is outside the original edition")
                        numbered_risk_product_review.verify_review_source(row, numbered_pages[number], doc[number - 1])
                    if iid in regional_ids:
                        number = row["page_number"]
                        if number not in regional_active:
                            raise ValueError("Regional inventory source page is outside its original edition")
                        regional_inventory_endpoints_review.verify_original(row, regional_pages[number], doc[number - 1], digest)
                    evidence = row.get("evidence") or {}
                    pages = tuple(sorted({row["page_number"], *(s["page_number"] for s in evidence.get("page_spans", []))}))
                    if iid in native_ids:
                        pages = tuple(sorted(set(pages) | native_driver_coverage_review.support_pages(row)))
                    if iid in egg_repeats:
                        pages = tuple(sorted(set(pages) | set(egg_repeats[iid])))
                    if iid in session_ids or iid in level_ids or iid in closing_price_ids or iid in glyph_price_ids:
                        pages = tuple(sorted({1, *pages}))
                    if iid in attribution_ids:
                        pages = tuple(sorted(set(pages) | side_label_risk_attribution_review.support_pages(row)))
                    if iid in energy_ids:
                        pages = tuple(sorted(set(pages) | printed_energy_product_review.required_pages(energy_scopes[iid])))
                    if iid in demand_ids or iid in spread_ids:
                        pages = tuple(sorted({1, *pages}))
                    if iid in conditional_ids:
                        pages = tuple(sorted(set(pages) | conditional_supply_review.support_pages(conditional_proof)))
                    if "printed_quote_list" in evidence:
                        from .printed_pulp_quotes import support_pages
                        pages = tuple(sorted(set(pages) | support_pages(evidence)))
                    scope = scopes.get(iid)
                    if scope and scope.get("rule_version") == named_supply_price_support_review.VERSION:
                        pages = tuple(sorted(set(pages) | {int(n) for n in scope["page_hashes"]}))
                    if scope and scope.get("cover_attribution"):
                        pages = tuple(sorted({*pages, scope["cover_attribution"]["page_number"]}))
                    if scope and scope.get("rule_version") in dated_versions:
                        pages = tuple(sorted({*pages, scope["summary"]["page_number"]}))
                    outlook = outlooks.get(iid)
                    if outlook:
                        pages = tuple(sorted(set(pages) | outlook_support_pages(outlook)))
                    if iid in emotion_ids:
                        pages = tuple(sorted(set(pages) | emotion_logic_review.support_pages(emotion_logic_scopes[iid])))
                    if iid in option_ids:
                        number = row["page_number"]
                        if not 1 <= number <= len(doc) or number not in option_pages:
                            raise ValueError("Option volatility source page is missing from the original OCR route")
                        original = doc[number - 1]
                        source_page = option_pages[number]
                        option = option_volatility_reference_review.verify_original(row, source_page, original, digest)
                        contexts[number] = {"page_number": number,
                                            "text": "\n".join(line["text"] for line in source_page.get("ocr_lines", ()))}
                        images[number] = option_volatility_reference_review.render_image(
                            original, option, folder / "pages" / digest[:2] / digest,
                        )
                    if iid in scanned_comment_ids:
                        number = row["page_number"]
                        if number in {s["page_number"] for artifact in (bundle, route)
                                      for s in artifact.get("skipped_pages", ())}:
                            raise ValueError("Scanned daily comment page is outside the selected edition")
                        original = doc[number - 1]
                        adapter = (scanned_regional_supply_review if scanned_regional_supply_review.applies(row)
                                   else scanned_daily_comment_review)
                        contexts[number] = adapter.verify_original(
                            row, scanned_comment_pages[number], original, scanned_comment_prepared, bundle["views"],
                        )
                        images[number] = adapter.render_image(
                            original, row, folder / "pages" / digest[:2] / digest,
                        )
                    if iid in position_grid_ids:
                        number = row["page_number"]
                        if number in {s["page_number"] for artifact in (bundle, route)
                                      for s in artifact.get("skipped_pages", ())}:
                            raise ValueError("Printed position opinion chart lies outside the selected edition")
                        original, rendered = position_outlook_grid_review.original_contexts(
                            row, position_pages, doc, position_prepared, folder / "pages" / digest[:2] / digest, images,
                        )
                        contexts.update(original)
                        images.update(rendered)
                        pages = tuple(sorted(set(pages) | original.keys()))
                    for n in pages:
                        if n not in contexts:
                            if type(n) is not int or not 1 <= n <= len(doc):
                                raise ValueError("Physical page outside original")
                            original = doc[n-1]
                            page_text = original.get_text("text")
                            if not page_text.strip() and iid in dated_close_ids and n == row["page_number"]:
                                page_text = row[printed_dated_close_comparison.PROOF_KEY]["full_source"]
                            contexts[n] = {"page_number":n, "text":page_text}
                            dest = folder / "pages" / digest[:2] / digest / f"{n}.png"
                            dest.parent.mkdir(parents=True,exist_ok=True)
                            raw_image = original.get_pixmap(matrix=pymupdf.Matrix(1.5,1.5),alpha=False).tobytes("png")
                            if dest.exists() and dest.read_bytes() != raw_image:
                                raise ValueError("Pinned original page render differs")
                            if not dest.exists():
                                write_bytes_atomic(dest, raw_image, temp_dir=dest.parent)
                            images[n] = dest
                    args = dict(dependencies=deps, reviewer=reviewer, table_aware=True, images={n:images[n] for n in pages})
                    if iid in inventory_ids:
                        number = row["page_number"]
                        original_page = {**contexts[number], "image_sha256": sha256(images[number])}
                        weekly_inventory_review.verify_original(row, doc, original_page, repeated_inventory)
                    if iid in quantity_ids:
                        number = row["page_number"]
                        original_page = {**contexts[number], "image_sha256": sha256(images[number])}
                        quantity_percentage_review.verify_original(row, doc, original_page)
                    if iid in warning_ids:
                        number = row["page_number"]
                        if number not in ratio_active or number not in ratio_pages:
                            raise ValueError("Warning ratio is outside the routed edition")
                        warning_ratio_review.verify_original(row, ratio_pages[number], doc[number-1], digest)
                    if iid in glyph_price_ids:
                        if not {1, row["page_number"]} <= ratio_active:
                            raise ValueError("Previous-session price glyph evidence is outside the routed edition")
                        previous_session_price_glyph_review.verify_original(row, ratio_pages, doc, digest)
                    if iid in closing_price_ids:
                        if not {1, row["page_number"]} <= ratio_active:
                            raise ValueError("Previous-session price review is outside the routed edition")
                        previous_session_price_review.verify_original(row, ratio_pages, doc, digest)
                    if iid in level_ids:
                        if not {1, row["page_number"]} <= ratio_active:
                            raise ValueError("Previous-session lot levels are outside the routed edition")
                        previous_session_lot_levels_review.verify_original(row, ratio_pages, doc, digest)
                    if iid in session_ids:
                        if not {1, row["page_number"]} <= ratio_active:
                            raise ValueError("Previous-session lot counts are outside the routed edition")
                        previous_session_lots_review.verify_original(row, ratio_pages, doc, digest)
                    if iid in lot_ids:
                        number = row["page_number"]
                        if number not in ratio_active or number not in ratio_pages:
                            raise ValueError("Daily lot comparison is outside the routed edition")
                        original_page = {**contexts[number], "image_sha256": sha256(images[number])}
                        daily_lot_comparison_review.verify_original(row, doc, original_page, ratio_pages[number])
                    if iid in position_ids:
                        number = row["page_number"]
                        original_page = {**contexts[number], "image_sha256": sha256(images[number])}
                        contract_open_interest_review.verify_original(row, doc, original_page)
                    prepare_review([row], [contexts[n] for n in pages], **args,
                                   quarterly_revisions={iid: revisions[iid]} if iid in revisions else None,
                                   product_scopes={iid: scope} if scope else None,
                                   outlook_scopes={iid: outlook} if outlook else None,
                                   energy_scopes={iid: energy_scopes[iid]} if iid in energy_ids else None,
                                   spread_scopes={iid: spread_scopes[iid]} if iid in spread_ids else None,
                                   demand_scopes={iid: demand_scopes[iid]} if iid in demand_ids else None,
                                   qualified_price_scopes={iid: qualified_prices[iid]} if iid in qualified_prices else None,
                                   emotion_logic_scopes={iid: emotion_logic_scopes[iid]} if iid in emotion_ids else None)
                    groups[pages].append(row)
                except (ValueError, TypeError, KeyError) as e:
                    entries.append((run,kind,iid,None,str(e)))
            for pages, group in groups.items():
                for start in range(0,len(group),40):
                    batch = group[start:start+40]
                    request = prepare_review(
                        batch, [contexts[n] for n in pages], dependencies=deps, reviewer=reviewer, table_aware=True,
                        images={n: images[n] for n in pages},
                        product_scopes={r["item_id"]: scopes[r["item_id"]] for r in batch if r["item_id"] in scopes},
                        energy_scopes={r["item_id"]: energy_scopes[r["item_id"]] for r in batch if r["item_id"] in energy_ids},
                        spread_scopes={r["item_id"]: spread_scopes[r["item_id"]] for r in batch if r["item_id"] in spread_ids},
                        demand_scopes={r["item_id"]: demand_scopes[r["item_id"]] for r in batch if r["item_id"] in demand_ids},
                        outlook_scopes={r["item_id"]: outlooks[r["item_id"]] for r in batch if r["item_id"] in outlooks},
                        qualified_price_scopes={r["item_id"]: qualified_prices[r["item_id"]]
                                                for r in batch if r["item_id"] in qualified_prices},
                        emotion_logic_scopes={r["item_id"]: emotion_logic_scopes[r["item_id"]]
                                              for r in batch if r["item_id"] in emotion_logic_scopes},
                        quarterly_revisions={row["item_id"]: revisions[row["item_id"]]
                                             for row in batch if row["item_id"] in revisions},
                    )
                    receipt = {"request":request,"images":{n:relative(images[n]) for n in pages},
                               "pdf":relative(pdf),"route":relative(route_path),"bundle":bundle_path,
                               "extraction_model":bundle["model"]}
                    key = request["request_sha256"]
                    packets.append((key,zlib.compress(json.dumps(receipt,ensure_ascii=False).encode())))
                    entries.extend((run,row["item_type"]+"s",row["item_id"],key,None) for row in batch)
    except (ValueError, OSError, TypeError, KeyError) as e:
        return [(run,kind,iid,None,str(e)) for _,kind,iid,*_ in rows], []
    return entries, packets


def pack(folder, workers, reviewer):
    folder.mkdir(parents=True,exist_ok=True)
    capture(folder)
    names = ("independent_review_v10", "luna_digest_v2_contract", "luna_digest_v2_router", "historical_review_packets",
             "historical_quarterly_fact_revision", "quarterly_fact_comparison", "history_claim_projection",
             "historical_admitted_fact_geometry", "cached_view_evidence")
    rules = {n:sha256(ROOT/"agent"/(n+".py")) for n in names}
    path = folder / "packets.sqlite"
    tmp = path.with_suffix(".building")
    if path.exists() or tmp.exists():
        raise ValueError("Review packet build already exists")
    with closing(sqlite3.connect(tmp)) as ledger, ProcessPoolExecutor(max_workers=workers) as pool:
        ledger.executescript("""
            CREATE TABLE requests(id TEXT PRIMARY KEY, compressed_json BLOB NOT NULL);
            CREATE TABLE items(run TEXT,kind TEXT,iid TEXT,request TEXT REFERENCES requests(id),blocker TEXT,
                               CHECK((request IS NULL)!=(blocker IS NULL)),PRIMARY KEY(run,kind,iid));
            PRAGMA foreign_keys=ON;
        """)
        for entries, packets in pool.map(_pack,jobs(folder,reviewer,rules),chunksize=2,buffersize=workers*3):
            ledger.executemany("INSERT INTO requests VALUES(?,?)",packets)
            ledger.executemany("INSERT INTO items VALUES(?,?,?,?,?)",entries)
        ledger.commit()
        snapshot = read_json(folder/"snapshot.json")
        total = sum(s.get("review_required",0) for s in snapshot["statuses"].values())
        if ledger.execute("SELECT count(*) FROM items").fetchone()[0] != total:
            raise ValueError("Packet dispositions do not cover the snapshot")
        counts = Counter()
        images = set()
        for key,compressed in ledger.execute("SELECT id,compressed_json FROM requests"):
            packet = json.loads(zlib.decompress(compressed))
            req = packet["request"]
            material = {k:v for k,v in req.items() if k!="request_sha256"}
            if _hash(material) != req["request_sha256"] or req["request_sha256"] != key:
                raise ValueError("Packed review request hash differs")
            ids = {i for i, in ledger.execute("SELECT iid FROM items WHERE request=?",(key,))}
            if ids != set(req["context"]["items"]):
                raise ValueError("Packet index differs from required item IDs")
            counts["packet_items"] += len(ids)
            counts["packets"] += 1
            for page in req["context"]["pages"]:
                img = packet["images"][str(page["page_number"])]
                if (img,page["image_sha256"]) not in images and sha256(local_path(img)) != page["image_sha256"]:
                    raise ValueError("Original page render hash differs")
                images.add((img,page["image_sha256"]))
        blockers = list(ledger.execute("SELECT blocker,count(*) FROM items WHERE blocker IS NOT NULL GROUP BY 1"))
    tmp.rename(path)
    summary = {"total_review_required":total,**counts,"original_page_images":len(images),"blocked":total-counts["packet_items"],
               "blockers":blockers,"sha256":sha256(path),"new_calls":0,"production_writes":0,"independent_decisions":0}
    write_json(folder/"summary.json",summary)
    print({k:v for k,v in summary.items() if k!="blockers"},flush=True)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("folder")
    cli.add_argument("--workers",type=int,default=8)
    cli.add_argument("--reviewer",default="gpt-6-luna")
    a = cli.parse_args()
    pack(local_path(a.folder,must_exist=False),a.workers,a.reviewer)
