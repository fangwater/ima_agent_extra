"""Reconcile historical fact, risk and sentiment revisions against the prior export."""

from collections import Counter, defaultdict
import csv
from datetime import datetime
import gzip
from hashlib import sha256 as hash_bytes
from io import StringIO
from itertools import zip_longest
import json
from pathlib import Path
import sys

from agent.paths import local_path, read_json, sha256, write_json
from agent.price_read_protection import price_evidence_hold
from scripts.verify_view_hold_downloads import (KEYS, TIMING, changes, chronological_trends,
                                                 compare_buckets, read_current_daily, read_current_daily_parallel)

EFFECTIVE = {
    "price_implication", "view_score", "score_basis", "signal_eligibility", "is_actionable_signal",
    "price_evidence_status", "price_evidence_version", "review_status",
}
SENTIMENT = EFFECTIVE | {
    "stance_type", "view_role", "quant_slot", "slot_weight", "metric_direction", "conviction", "template_statement",
    "extracted_price_implication", "extracted_price_direction",
}
NATIVE_DRIVER_COLUMNS = (
    "condition_text", "conviction", "driver_tags", "extracted_price_direction", "extracted_price_implication",
    "horizon_bucket", "horizon_days_est", "metric_direction", "quant_slot", "quote", "slot_weight",
    "stance_type", "template_statement", "view_role",
)
NATIVE_EXACT_SOURCE_GROUPS = {"native_driver_families", "native_driver_relations"}
NATIVE_DRIVER_GROUPS = {"native_driver_claims", "native_driver_coverage"} | NATIVE_EXACT_SOURCE_GROUPS
SOURCE_LABEL_COLUMNS = {
    "conditional_input_demand": ("attribution_name", "condition_text", "conviction", "driver_tags",
                                 "extracted_price_direction", "extracted_price_implication",
                                 "metric_direction", "template_statement", "view_role"),
    "signed_period_rating": ("attribution_name", "contract"),
    "printed_inventory_verdict": ("attribution_name", "driver_tags", "metric_direction", "template_statement"),
    "named_supply_price_support": ("attribution_name", "driver_tags", "extracted_price_direction",
                                   "metric_direction", "template_statement"),
    "printed_lithium_supply_ceiling": ("attribution_name", "driver_tags", "extracted_price_direction",
                                       "metric_direction", "template_statement"),
    "printed_calendar_spread": ("conviction", "driver_tags", "extracted_price_direction",
                                "extracted_price_implication", "metric_direction", "template_statement"),
    "printed_egg_summary_repeat": ("attribution_name", "driver_tags", "extracted_price_direction",
                                   "extracted_price_implication", "metric_direction", "template_statement"),
    "native_driver_claims": NATIVE_DRIVER_COLUMNS,
    "native_driver_coverage": NATIVE_DRIVER_COLUMNS,
    "native_driver_families": NATIVE_DRIVER_COLUMNS,
    "native_driver_relations": NATIVE_DRIVER_COLUMNS,
    "printed_energy_detail": ("template_statement",),
    "printed_energy_summary": ("template_statement",),
    "printed_outlook_logic": ("conviction", "driver_tags", "metric_direction", "template_statement"),
    "scanned_regional_supply": ("template_statement", "extracted_price_implication", "extracted_price_direction"),
    "printed_single_option_contract": ("contract", "metric_direction", "strategy_action", "template_statement",
                                      "extracted_price_implication", "extracted_price_direction"),
}
REOPENED_USAGE_COLUMNS = ("conviction", "view_score", "score_basis")
PRODUCT_COLUMNS = ("product", "product_sector", "product_symbol")
REPORT_AUTHOR_COLUMNS = {"analyst_name", "analyst_cert", "attribution_name"}
PRODUCT_MOVE_RULES = {
    "printed_energy_detail": "revision-projection-v1-printed-energy-detail-product",
    "printed_energy_summary": "revision-projection-v3-printed-energy-summary-product",
}
OPTION_FUTURES_EXCLUSION = "typed_single_option_order_excluded_from_futures_events"
SELECTED_CHANGES = {
    "numbered_risk": EFFECTIVE,
    "volatility_risk": EFFECTIVE | {
        "extracted_price_direction", "extracted_price_implication", "metric_direction", "template_statement",
    },
    "broader_divider_scope": EFFECTIVE,
    "invalid_ordinary_review": {"review_status", "signal_eligibility", "is_actionable_signal"},
    "scoped_patch_review": {"review_status", "signal_eligibility", "is_actionable_signal"},
    "caption_strategy_location": EFFECTIVE,
    "itg_cross_product_price_evidence": EFFECTIVE,
    "side_label_risk_scope": EFFECTIVE,
    "repeated_product_risk": EFFECTIVE,
    "repeated_risk_publisher_credit": EFFECTIVE | {"attribution_name"},
    "position_outlook_grid": EFFECTIVE | {"attribution_kind", "attribution_name", "metric_direction"},
    "side_label_risk_attribution": EFFECTIVE | {"attribution_name"},
    "conditional_supply_scope": SENTIMENT | {"attribution_name", "driver_tags"},
    "scanned_daily_comment_scope": EFFECTIVE | {
        "template_statement", "extracted_price_direction", "extracted_price_implication", "metric_direction",
    },
    "sentiment": SENTIMENT,
    **{group: EFFECTIVE | set(columns) for group, columns in SOURCE_LABEL_COLUMNS.items()},
}

def ordered_release_entries(runs):
    by_pdf = defaultdict(list)
    for entry in runs:
        by_pdf[entry["pdf_sha256"]].append(entry)
    for pdf, edges in by_pdf.items():
        if len(edges) == 1:
            yield edges[0]
            continue
        by_child = {edge["child_run"]: edge for edge in edges}
        terminal = by_child.keys() - {edge["parent_run"] for edge in edges}
        if len(by_child) != len(edges) or len(terminal) != 1:
            raise ValueError(f"Expected one connected release chain for {pdf}")
        cursor, = terminal
        chain = []
        while cursor in by_child:
            edge = by_child.pop(cursor)
            chain.append(edge)
            cursor = edge["parent_run"]
        if by_child:
            raise ValueError(f"Disconnected release edges for {pdf}")
        yield from reversed(chain)


def csv_projection(row):
    from agent.luna_digest_v2_labels import enrich_view_labels, views_to_event_csv

    projected, = csv.DictReader(StringIO(views_to_event_csv([enrich_view_labels(row)])))
    return projected


def scoped_usage_proofs(release, manifest):
    receipt_path = release / "scoped-patch-production-receipts.json"
    if not receipt_path.is_file():
        return {}
    records = read_json(receipt_path)["derived_usage_changes"]
    by_id = {row["item_id"]: row for row in records}
    if len(records) != len(by_id):
        raise ValueError("Duplicate scoped usage reconciliation")
    result = {}
    for source in manifest["source_manifests"]:
        if source["group"] != "scoped_patch_review":
            continue
        source_manifest = local_path(source["path"])
        if sha256(source_manifest) != source["sha256"]:
            raise ValueError("Scoped usage source manifest differs")
        for entry in read_json(source_manifest)["runs"]:
            selected = by_id.keys() & set(entry["item_ids"])
            if not selected:
                continue
            filename = entry["child_run"] + ".json"
            official = read_json(source_manifest.parent / "transfer-production" / filename)
            isolated = read_json(source_manifest.parent / "transfer-isolated" / filename)
            if (official != isolated or not official["idempotent"]
                    or official["bundle_sha256"] != entry["bundle_sha256"]):
                raise ValueError("Scoped usage proof differs from isolated or frozen input")
            receipts = {row["item_id"]: row for row in official["derived_usage_changes"]}
            public = {row["iid"]: row["public_fields"] for row in official["changes"]}
            for iid in selected:
                old = by_id[iid]["previous"]
                exact = {"item_id": iid, "product": None, "context_only": False, "strategy_action": None,
                         "conviction": old["conviction"]}
                key = entry["pdf_sha256"], iid
                change = public[iid]["effective_conviction"]
                if (key in result or old != exact or by_id[iid]["current"] is not None
                        or receipts[iid] != by_id[iid] or change[0] != old["conviction"]):
                    raise ValueError(f"Unexpected scoped usage change: {key}")
                result[key] = change
    if len(result) != len(records):
        raise ValueError("Incomplete scoped usage proofs")
    return result


def exact_egg_summary_duplicate(lineage, record, original, selected):
    from agent.luna_digest_v2_router import normalize_binding_text

    canonical = selected.get(record.get("canonical_item_id"))
    return bool(canonical and lineage["rule_version"] == "revision-projection-v1-printed-egg-summary-repeat"
                and record.get("rule_version") == lineage["rule_version"]
                and record.get("reason") == "exact_printed_egg_summary_repeats_detail"
                and record.get("outcome") == "duplicate"
                and record.get("proofs_sha256") == lineage["proofs_sha256"]
                and record.get("canonical_page") == canonical["page_number"]
                and record.get("evidence") == original["evidence"]
                and normalize_binding_text(canonical["quote"]) == normalize_binding_text(original["quote"]))


def selected_rows(manifest, usage_proofs=None):
    selected, excluded = {}, {}
    groups = {row["pdf_sha256"]: "report_author_display" for row in manifest.get("display_only_reports", ())}
    usage_proofs = usage_proofs or {}
    for entry in ordered_release_entries(manifest["runs"]):
        if groups.get(entry["pdf_sha256"]) == "report_author_display":
            raise ValueError("Display-only report overlaps a successor edge")
        digest = entry["pdf_sha256"]
        group = groups[digest] = entry["release_group"]
        item_ids = set(entry["item_ids"])
        exclusion_ids = set(entry.get("excluded_ids", ()))
        if not item_ids and not exclusion_ids:
            continue
        child = read_json(local_path(entry["bundle_path"]))
        items = {row["item_id"]: row for row in child["views"] if row["item_id"] in item_ids}
        if items.keys() != item_ids or item_ids & exclusion_ids:
            raise ValueError(f"Selected or excluded views differ from child {digest}")
        if group in {"native_driver_coverage"} | NATIVE_EXACT_SOURCE_GROUPS:
            if group == "native_driver_relations":
                from agent.historical_native_driver_relations import VERSION
            elif group == "native_driver_families":
                from agent.historical_native_driver_families import VERSION
            else:
                from agent.historical_native_driver_coverage import VERSION

            lineage = child["revision_projection"]
            if (lineage["rule_version"] != VERSION or lineage["parent_run"] != entry["parent_run"]
                    or set(lineage["item_ids"]) != item_ids or exclusion_ids):
                raise ValueError(f"Native driver events differ from frozen source scope: {digest}")
            if group in NATIVE_EXACT_SOURCE_GROUPS:
                parent_path = local_path(lineage["parent_bundle"])
                if sha256(parent_path) != lineage["parent_sha256"]:
                    raise ValueError(f"Native driver source parent differs: {digest}")
                originals = {row["item_id"]: row for row in read_json(parent_path)["views"] if row["item_id"] in items}
                if originals.keys() != item_ids:
                    raise ValueError(f"Native driver source parent lacks selected views: {digest}")
        if group == "printed_single_option_contract":
            from agent.luna_digest_v2_labels import expand_compound_view_rows
            from agent.printed_single_option_contract import PROOF_KEY, pending_projection

            lineage = child["revision_projection"]
            source = local_path(lineage["parent_bundle"])
            if sha256(source) != lineage["parent_sha256"]:
                raise ValueError(f"Option route exclusion lacks its frozen parent: {digest}")
            originals = {row["item_id"]: row for row in read_json(source)["views"] if row["item_id"] in items}
            for iid, row in items.items():
                original = originals[iid]
                if (not row.get("evidence", {}).get("option_order") or not row.get(PROOF_KEY)
                        or pending_projection(original, row[PROOF_KEY]) != row
                        or expand_compound_view_rows(row)):
                    raise ValueError(f"Option item does not have its exact typed pending projection: {digest} {iid}")
        if exclusion_ids:
            lineage = child["revision_projection"]
            parent_path = local_path(lineage["parent_bundle"])
            if (group not in {"volatility_risk", "broader_divider_scope", "printed_egg_summary_repeat"}
                    or set(lineage["excluded_ids"]) != exclusion_ids
                    or sha256(parent_path) != lineage["parent_sha256"]):
                raise ValueError(f"Unproved exclusion scope {digest}")
            original = {row["item_id"]: row for row in read_json(parent_path)["views"]}
            proofs = {record["item"]["item_id"]: record for record in child["source_exclusions"]
                      if record["item"]["item_id"] in exclusion_ids}
            if (proofs.keys() != exclusion_ids or exclusion_ids & {row["item_id"] for row in child["views"]}
                    or any(record["item"] != original.get(iid) or not record.get("reason")
                           or not record["item"]["evidence"]["bboxes"] for iid, record in proofs.items())):
                raise ValueError(f"Excluded views lack their archived source {digest}")
            if group == "printed_egg_summary_repeat":
                from agent.historical_egg_summary_repeat import replay

                if replay(child) != child:
                    raise ValueError(f"Egg summary exclusion does not reproduce: {digest}")
            for iid, record in proofs.items():
                key = digest, iid
                if key in excluded or key in selected:
                    raise ValueError(f"View selected or excluded twice {key}")
                if group == "printed_egg_summary_repeat" and not exact_egg_summary_duplicate(lineage, record, original[iid], items):
                    raise ValueError(f"Egg summary exclusion lacks the corresponding source-bound detail: {key}")
                excluded[key] = record["reason"]
        for iid, row in items.items():
            key = digest, iid
            scope = group, row["review_status"], price_evidence_hold(row)
            if group in SOURCE_LABEL_COLUMNS:
                projected = csv_projection(row)
                if group == "printed_egg_summary_repeat":
                    scope = (*scope[:2], projected["price_evidence_status"])
                scope += tuple(projected[column] for column in SOURCE_LABEL_COLUMNS[group])
                if group in NATIVE_EXACT_SOURCE_GROUPS:
                    authorized = changes(csv_projection(originals[iid]), projected)
                    if authorized.keys() - SELECTED_CHANGES[group]:
                        raise ValueError(f"Native driver proof changes fields outside release scope: {key}")
                    scope += (authorized,)
            if group == "scoped_patch_review" and key in usage_proofs:
                previous, current = usage_proofs[key]
                if current != row["conviction"]:
                    raise ValueError(f"Scoped usage fallback differs from the frozen row: {key}")
                old = csv_projection({**row, "usage_conviction": previous, "usage_strategy_action": None})
                new = csv_projection({**row, "usage_conviction": current, "usage_strategy_action": None})
                scope += (tuple(old[column] for column in REOPENED_USAGE_COLUMNS),
                          tuple(new[column] for column in REOPENED_USAGE_COLUMNS))
            geometry_only = (
                group == "scoped_patch_review" and selected.get(key) == scope
                and child.get("revision_projection", {}).get("rule_version") == "revision-projection-v1-visible-page-quote-boxes"
            )
            if key in excluded or (key in selected and not geometry_only):
                raise ValueError(f"View selected or excluded twice {key}")
            selected[key] = scope
            if group == "printed_single_option_contract":
                excluded[key] = OPTION_FUTURES_EXCLUSION
    return selected, groups, excluded


def selected_product_moves(manifest):
    """Bind each event-key replacement to the original and revised product projections."""
    from agent.luna_digest_v2_labels import enrich_view_labels, expand_compound_view_rows

    moves = {}
    for entry in ordered_release_entries(manifest["runs"]):
        rule = PRODUCT_MOVE_RULES.get(entry["release_group"])
        if not rule:
            continue
        child_path = local_path(entry["bundle_path"])
        child = read_json(child_path)
        meta = child["revision_projection"]
        parent_path = local_path(meta["parent_bundle"])
        if (meta["rule_version"] != rule or sha256(child_path) != entry["bundle_sha256"]
                or sha256(parent_path) != meta["parent_sha256"]
                or set(meta["item_ids"]) != set(entry["item_ids"])):
            raise ValueError("Product move differs from its frozen parent and child")
        parents = {row["item_id"]: row for row in read_json(parent_path)["views"]}
        children = {row["item_id"]: row for row in child["views"]}
        for iid in entry["item_ids"]:
            old, new = parents[iid], children[iid]
            identity = entry["pdf_sha256"], iid
            if identity in moves or old["quote"] != new["quote"] or old["page_number"] != new["page_number"]:
                raise ValueError(f"Moved event must retain one source item and original page: {identity}")
            projected = []
            for row in (old, new):
                expanded = expand_compound_view_rows(enrich_view_labels(row))
                if len(expanded) != 1:
                    raise ValueError(f"Moved item must have one product projection: {identity}")
                projected.append(tuple(expanded[0][column if column != "product" else "resolved_product"]
                                       for column in PRODUCT_COLUMNS))
            if projected[0][0] == projected[1][0]:
                raise ValueError(f"Selected product move keeps its old event identity: {identity}")
            moves[identity] = tuple(projected)
    return moves


def ingestion_cutoff_matches(row):
    if row["source_available_at"] or row["time_precision"] != "minute_utc8":
        return False
    try:
        available, published, ingested = (datetime.fromisoformat(row[k])
                                          for k in ("available_at", "publish_time_est", "ingest_time"))
    except ValueError:
        return False
    return (available.tzinfo is not None and published.tzinfo is not None and ingested.tzinfo is not None
            and available == max(published, ingested) and row["after_0900_cutoff"] == str(available.hour >= 9))


def display_event_proof(release, manifest):
    descriptor = manifest.get("display_source")
    if not descriptor:
        return None
    source = local_path(descriptor["path"])
    if sha256(source) != descriptor["sha256"]:
        raise ValueError("Frozen report-display source changed")
    proof = read_json(source.with_name("authorized-event-diff.json"))
    baseline = read_json(release / "known-scope-preflight.json")
    if (proof["display_scope_sha256"] != descriptor["sha256"]
            or proof["previous_canonical_readback_sha256"] != baseline["previous_canonical_readback_sha256"]):
        raise ValueError("Report-display change proof does not match both frozen baselines")
    return proof["changes"]


def compare_events(release, previous, manifests, selected, groups, excluded, product_moves=None, display_changes=None):
    product_moves = product_moves or {}
    baseline = read_json(release / "prior-affected-events.json")
    pinned = {tuple(entry["key"]): entry["events"] for entry in baseline["rows_by_key"]}
    if baseline["generated_at"] != manifests[0]["generated_at"] or set(baseline["selected_pdf_sha256"]) != groups.keys():
        raise ValueError("Previous event archive is outside the frozen report set")
    old_parts, new_parts = ({part["month"]:part for part in m["event_partitions"]} for m in manifests)
    if old_parts.keys() != new_parts.keys():
        raise ValueError("Event partition membership changed")
    after = defaultdict(list)
    changed_months = {}
    expected_display = Counter()
    for change in display_changes or ():
        key, fields = tuple(change["key"]), change["fields"]
        if (len(key) != 4 or groups.get(key[0]) != "report_author_display" or not fields
                or fields.keys() - REPORT_AUTHOR_COLUMNS
                or any(len(values) != 2 or values[0] == values[1]
                       or not all(isinstance(value, str) for value in values) for values in fields.values())):
            raise ValueError(f"Malformed approved report-display change: {key}")
        expected_display[key, json.dumps(fields, ensure_ascii=False, sort_keys=True)] += 1
    def month_of(key):
        day = key[3]
        return day[:7] if len(day) == 10 else "unknown"

    affected_months = {month_of(key) for key in pinned}
    removed = {key: rows for key, rows in pinned.items() if key[:2] in excluded}
    removal_counts = Counter()
    for key, rows in removed.items():
        removal_counts[month_of(key)] += len(rows)
    for month, old in old_parts.items():
        new = new_parts[month]
        if old["rows"] - new["rows"] != removal_counts[month]:
            raise ValueError(f"Event count differs from proven exclusions in {month}")
        same = old["sha256"] == new["sha256"]
        if same and month not in affected_months:
            continue
        with gzip.open(previous / old["file"],"rt",encoding="utf-8-sig",newline="") as a, \
                gzip.open(release/"downloads/exports_monthly"/new["file"],"rt",encoding="utf-8-sig",newline="") as b:
            left,right=csv.DictReader(a),csv.DictReader(b)
            if left.fieldnames != right.fieldnames or len(left.fieldnames) != 50:
                raise ValueError(f"Event schema differs in {month}")
            def unaffected(rows, *, staged=False):
                for row in rows:
                    if row["pdf_sha256"] not in groups:
                        yield row
                    elif staged:
                        after[tuple(row[k] for k in KEYS)].append(row)
            if same:
                for _ in unaffected(right, staged=True):
                    pass
            else:
                unchanged, digest=0,hash_bytes()
                for p,q in zip_longest(unaffected(left),unaffected(right,staged=True)):
                    if p != q:
                        raise ValueError(f"Untouched event changed in {month}: {p}, {q}")
                    unchanged += 1
                    digest.update((json.dumps(p,ensure_ascii=False,separators=(",",":"))+"\n").encode("utf-8"))
                changed_months[month] = {"rows":new["rows"],"untouched_rows":unchanged,
                                         "untouched_rows_sha256":digest.hexdigest()}
    retained = {}
    added_direct = defaultdict(set)
    moved_events = []
    for key in pinned.keys() - removed.keys():
        move = product_moves.get(key[:2])
        destination = key
        if move:
            old, new = move
            if key[2] != old[0]:
                raise ValueError(f"Frozen event product differs from the parent revision: {key}")
            destination = (*key[:2], new[0], key[3])
            added_direct[destination[2:]].add(key[0])
            moved_events.append({"from": key, "to": destination, "rows": len(pinned[key]),
                                 "group": selected[key[:2]][0]})
        if destination in retained:
            raise ValueError(f"Duplicate destination for product move: {destination}")
        retained[destination] = key
    if retained.keys() != after.keys():
        raise ValueError(f"Report event identities differ {retained.keys() ^ after.keys()}")
    log, direct, removed_direct, seen, counts = [], defaultdict(set), defaultdict(set), set(), defaultdict(Counter)
    excluded_events = []
    route_only = {key for key, reason in excluded.items() if reason == OPTION_FUTURES_EXCLUSION}
    for key, rows in sorted(removed.items()):
        pdf, iid, product, day = key
        direct[product, day].add(pdf)
        removed_direct[product, day].add(pdf)
        scores = sum(bool(row["view_score"]) for row in rows)
        reason_prefix = "futures_route_excluded" if key[:2] in route_only else "excluded"
        counts[groups[pdf]][f"{reason_prefix}_event_rows"] += len(rows)
        counts[groups[pdf]][f"{reason_prefix}_numeric_scores"] += scores
        excluded_events.append({"key": key, "rows": len(rows), "numeric_scores": scores, "reason": excluded[pdf, iid]})
    for destination, key in sorted(retained.items()):
        left = pinned[key]
        move = product_moves.get(key[:2])
        group=groups[key[0]]
        scope=selected.get(key[:2])
        before_type=scope[0] if scope else None
        timing = TIMING | ({"after_0900_cutoff"} if group == "scoped_patch_review" else set())
        allowed = timing | (SELECTED_CHANGES[before_type] if before_type else set())
        if before_type in NATIVE_EXACT_SOURCE_GROUPS:
            allowed = timing | scope[-1].keys()
        if group == "report_author_display":
            allowed = REPORT_AUTHOR_COLUMNS
        proven_usage = before_type == "scoped_patch_review" and len(scope) > 3
        if proven_usage:
            allowed |= set(REOPENED_USAGE_COLUMNS)
        if move:
            if not before_type or key[:2] in excluded:
                raise ValueError(f"Product move is outside selected scope: {key}")
            allowed |= set(PRODUCT_COLUMNS)
        def order(row):
            return tuple(v for k,v in row.items() if k not in allowed)
        for p,q in zip(sorted(left,key=order),sorted(after[destination],key=order),strict=True):
            diff=changes(p,q)
            if diff.keys()-allowed:
                raise ValueError(f"Unscoped changed fields {key}: {diff}")
            if group == "report_author_display":
                direct[key[2:]].add(key[0])
                if diff:
                    approval = key, json.dumps(diff, ensure_ascii=False, sort_keys=True)
                    if not expected_display[approval]:
                        raise ValueError(f"Report-display change differs from exact approved values: {key}")
                    expected_display[approval] -= 1
                    if not expected_display[approval]:
                        del expected_display[approval]
            if "after_0900_cutoff" in diff and not (ingestion_cutoff_matches(p) and ingestion_cutoff_matches(q)):
                raise ValueError(f"Changed cutoff lacks exact ingestion fallback timing: {key}")
            if move:
                if tuple(tuple(row[column] for column in PRODUCT_COLUMNS) for row in (p, q)) != move:
                    raise ValueError(f"Moved event product fields differ from source projections: {key}")
                direct[destination[2:]].add(key[0])
                removed_direct[key[2:]].add(key[0])
            counts[group]["events"]+=1
            if before_type:
                if before_type in {"invalid_ordinary_review", "scoped_patch_review"}:
                    unchanged = ("price_implication", "price_evidence_status")
                    if not proven_usage:
                        unchanged += ("view_score",)
                    if (q["review_status"] != scope[1] or q["is_actionable_signal"].lower() != "false"
                            or any(q[k] != p[k] for k in unchanged)):
                        raise ValueError(f"Reopened event changed its source evaluation or remains actionable: {key}")
                    if proven_usage and tuple(tuple(row[c] for c in REOPENED_USAGE_COLUMNS) for row in (p, q)) != scope[3:]:
                        raise ValueError(f"Reopened usage evaluation differs from source and archived usage: {key}")
                elif (q["view_score"] or q["price_implication"] != "unknown"
                        or q["review_status"] != scope[1] or q["price_evidence_status"] != scope[2]):
                    raise ValueError(f"Review-held event still scored {key}: {q}")
                if before_type in NATIVE_DRIVER_GROUPS and q["is_actionable_signal"].lower() != "false":
                    raise ValueError(f"Pending native driver event remains actionable: {key}")
                columns = SOURCE_LABEL_COLUMNS.get(before_type)
                if before_type in NATIVE_EXACT_SOURCE_GROUPS:
                    evidence = scope[-1]
                    if any(q[column] != values[1] for column, values in evidence.items()):
                        raise ValueError(f"Native driver event fields differ from the selected source: {key}")
                if columns and tuple(q[column] for column in columns) != scope[3:3 + len(columns)]:
                    raise ValueError(f"{before_type} labels differ from frozen source proof: {key}")
                counts[group]["selected_rows"]+=1
                counts[group]["numeric_scores_withdrawn"]+=bool(p["view_score"] and not q["view_score"])
                counts[group][f"status_{q['review_status']}"]+=1
                counts[group][f"previous_status_{p['review_status']}"]+=1
                counts[group][f"previous_price_{p['price_implication']}"]+=1
                if p["attribution_kind"]=="author":
                    counts[group]["author_events"]+=1
                    counts[group]["author_rows_with_old_numeric_score"]+=bool(p["view_score"])
                    counts[group]["author_effective_prices_withdrawn"] += (
                        p["price_implication"] not in {"unknown", "none", ""} and q["price_implication"] == "unknown")

                counts[group][f"price_evidence_{q['price_evidence_status']}"]+=1
                seen.add(key[:2])
                direct[key[2:]].add(key[0])
            if diff:
                counts[group]["changed_rows"]+=1
                if diff.keys()<=timing:
                    counts[group]["timing_only"]+=1
                log.append({"key":key,"group":group,"selected":bool(before_type),"changes":diff})
    missing=sorted(selected.keys()-seen)
    if expected_display:
        raise ValueError("Approved report-display changes are missing from staged events")
    outcome={"before":manifests[0]["generated_at"],"after":manifests[1]["generated_at"],"reports":len(groups),
             "verified_events":sum(map(len,after.values())),"selection_count":len(selected),"selected_items_in_events":len(seen),
             "selected_items_absent_from_events":missing,"groups":dict(counts),"changes":log,
             "excluded_items":len(excluded)-len(route_only),
             "excluded_event_rows":sum(row["rows"] for row in excluded_events if tuple(row["key"][:2]) not in route_only),
             "futures_route_excluded_items":sorted(route_only),
             "futures_route_excluded_event_rows":sum(row["rows"] for row in excluded_events if tuple(row["key"][:2]) in route_only),
             "product_key_moves": sorted(moved_events, key=lambda r: r["from"]),
             "display_only_reports": sum(group == "report_author_display" for group in groups.values()),
             "excluded_events":excluded_events,
             "excluded_items_absent_from_prior_events":sorted(excluded.keys() - route_only - {k[:2] for k in removed}),
             "futures_route_items_absent_from_prior_events":sorted(route_only - {k[:2] for k in removed})}
    write_json(release/"prior-current-event-diff.json",outcome)
    return changed_months,direct,removed_direct,added_direct

def compare_factors(release, previous, bucket_changes):
    filename="subjective_product_date_factors.csv"
    filepaths=previous/"downloads"/filename,release/"downloads"/filename
    bucket_scope={(b["product"],b["report_date"]):b for month in bucket_changes.values() for b in month["changed_buckets"]}
    count=0
    changed=[]
    removed = {key for key, bucket in bucket_scope.items() if bucket.get("bucket_removed")}
    added = {key for key, bucket in bucket_scope.items() if bucket.get("bucket_added")}
    removed_factors = []
    added_factors = []
    with filepaths[0].open(encoding="utf-8-sig",newline="") as a, filepaths[1].open(encoding="utf-8-sig",newline="") as b:
        lhs,rhs=csv.DictReader(a),csv.DictReader(b)
        if lhs.fieldnames!=rhs.fieldnames:
            raise ValueError("Daily factor schema changed")
        def retained_factors():
            for row in lhs:
                key = row["product"], row["trade_date"]
                if key in removed:
                    removed_factors.append({"product": key[0], "date": key[1]})
                else:
                    yield row

        def existing_factors():
            for row in rhs:
                key = row["product"], row["trade_date"]
                if key in added:
                    added_factors.append({"product": key[0], "date": key[1]})
                else:
                    yield row

        for p,q in zip_longest(retained_factors(),existing_factors()):
            if not p or not q or (p["product"],p["trade_date"])!=(q["product"],q["trade_date"]):
                raise ValueError("Daily factor identities changed")
            count+=1
            delta=changes(p,q)
            if delta:
                key=p["product"],p["trade_date"]
                bucket=bucket_scope[key]
                if not set(delta)<=set(bucket["quant_changes"])|set(bucket["bucket_changes"]):
                    raise ValueError(f"Factor changes differ from monthly bucket {key}: {delta}")
                changed.append({"product":key[0],"date":key[1],"changes":delta,"direct":bucket["direct"]})
    if (len(added_factors) != len(added) or {(r["product"], r["date"]) for r in added_factors} != added
            or len(removed_factors) != len(removed) or {(r["product"], r["date"]) for r in removed_factors} != removed):
        raise ValueError("Factor insertions and removals differ from proven daily buckets")
    write_json(release/"prior-current-factor-csv-diff.json",{
        "rows":count + len(added_factors),"before_sha256":sha256(filepaths[0]),"after_sha256":sha256(filepaths[1]),
        "changes":changed, "removed_rows":removed_factors,"added_rows":added_factors})

def supplemental_daily_proof(path, cache_path):
    if path.name != "product-hold-production-readback.json":
        return None
    imported = read_json(path)
    if not imported.get("daily_readback_pending_shared_refresh"):
        return None
    expected_path = path.with_name("confirmed-cross-product-daily-impact.json")
    daily_path = path.with_name("product-hold-production-daily-readback.json")
    daily = read_json(daily_path)
    if (daily["production_readback_sha256"] != sha256(path)
            or daily["expected_daily_sha256"] != imported["expected_daily_sha256"]
            or daily["expected_daily_sha256"] != sha256(expected_path)
            or daily["shared_cache_readback_sha256"] != sha256(cache_path)
            or daily["production_writes"] != 0):
        raise ValueError("ITG daily receipt does not match its production import and frozen forecast")
    expected = [{"scope": row["scope"], "product": row["product"], "date": row["date"],
                 "before_verified_in_frozen_snapshot": {name: values[0] for name, values in row["fields_changed"].items()},
                 "after": {name: values[1] for name, values in row["fields_changed"].items()}}
                for row in read_json(expected_path)["buckets"]]
    if not expected or expected != daily["daily_readback"]:
        raise ValueError("ITG daily receipt does not cover the exact affected product/date/scope rows")
    return daily_path


def verify_product_move_cache(release):
    """Ensure projected product keys reach all-scope only after an evidence-bound move."""
    import psycopg

    moved = read_json(release / "prior-current-event-diff.json")["product_key_moves"]
    heads = read_json(release / "final-published-runs.json")
    expected = {(heads[pdf], iid, product, day) for entry in moved for pdf, iid, product, day in (entry["to"],)}
    identities = {(run, iid) for run, iid, _, _ in expected}
    products = sorted({entry[key][2] for entry in moved for key in ("from", "to")})
    dates = read_json(release / "queued-source-dates.json")["distinct_dates"]
    found = defaultdict(set)
    with psycopg.connect("") as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        if db.execute("select current_database(),current_setting('port'),inet_server_addr()").fetchone() != (
            "ima_reports", "5435", None
        ):
            raise ValueError("Expected project PostgreSQL Unix socket")
        for scope, product, day, events in db.execute(
            """SELECT status_scope, product, report_date, report_events
               FROM ima_reports.digest_v2_product_day_events
               WHERE product=ANY(%s) AND report_date=ANY(%s)""", (products, dates),
        ):
            for event in events:
                for run, iid in event.get("source_items_v1") or ():
                    if (run, iid) in identities:
                        found[scope].add((run, iid, product, day))
    if set(found) - {"all"} or found["all"] != expected:
        raise ValueError("Moved source events have incorrect product/date or verified scope membership")
    return {"all_scope_moved_sources": len(expected), "verified_scope_moved_sources": 0,
            "products": products, "dates_checked": len(dates)}

def native_source_non_futures(release, manifest):
    """Reproduce both source routes for selected native views absent from futures CSV."""
    from agent.luna_digest_v2_labels import BASKETS, enrich_view_labels, expand_compound_view_rows, product_scope

    entries = {row["pdf_sha256"]: row for row in manifest["runs"]
               if row["release_group"] in NATIVE_EXACT_SOURCE_GROUPS}
    if not entries:
        return []
    missing = read_json(release / "prior-current-event-diff.json")["selected_items_absent_from_events"]
    proofs = []
    for digest, iid in missing:
        if digest not in entries:
            continue
        entry = entries[digest]
        child = read_json(local_path(entry["bundle_path"]))
        parent = read_json(local_path(child["revision_projection"]["parent_bundle"]))
        routes = []
        for bundle in (parent, child):
            row, = (view for view in bundle["views"] if view["item_id"] == iid)
            labels = enrich_view_labels(row)
            product = labels["resolved_product"]
            context = labels["usage_context_only"] if "usage_context_only" in labels else product_scope(labels)[1]
            if expand_compound_view_rows(labels) or not (context or product in BASKETS):
                raise ValueError(f"Native driver source is missing its futures export: {(digest, iid)}")
            routes.append({"resolved_product": product, "context_only": context, "basket": product in BASKETS})
        if routes[0] != routes[1]:
            raise ValueError(f"Native driver source changed the non-futures route: {(digest, iid)}")
        proofs.append({"pdf_sha256": digest, "item_id": iid, **routes[0]})
    return proofs


def main(release, previous):
    manifest = read_json(release/"combined-manifest.json")
    selected, groups, excluded = selected_rows(manifest, scoped_usage_proofs(release, manifest))
    prior=previous/"downloads/exports_monthly"
    manifests=tuple(read_json(path/"manifest.json") for path in (prior,release/"downloads/exports_monthly"))
    moves = selected_product_moves(manifest)
    display = display_event_proof(release, manifest)
    changed_events, direct, removed, added = compare_events(
        release, prior, manifests, selected, groups, excluded, moves, display)
    non_futures = native_source_non_futures(release, manifest)
    queued=read_json(release/"queued-source-dates.json")["distinct_dates"]
    same_buckets,bucket_changes,days,products=compare_buckets(
        release,prior,manifests,groups,direct,removed=removed,added=added,rebuilt_dates=set(queued))
    compare_factors(release,previous,bucket_changes)
    daily_file=release/"daily-source-recomputations.json"
    if daily_file.is_file() and days<=set(queued):
        recorded=read_json(daily_file)
        assert recorded["dates"]==queued
        daily=recorded["result"]
    else:
        source_dates = set(queued) | days
        daily = read_current_daily_parallel(source_dates) if len(source_dates) >= 120 else read_current_daily(source_dates)
    chronology=chronological_trends(release,prior,manifests,products)
    result={"unchanged_partition_hashes":{"event_partitions":len(manifests[0]["event_partitions"])-len(changed_events),
                                          "bucket_partitions":same_buckets},
            "changed_event_partitions":changed_events,"changed_bucket_partitions":bucket_changes,
            "daily_source_recomputations":daily,"chronology_products":chronology}
    if moves:
        result["product_move_cache_readback"] = verify_product_move_cache(release)
    if non_futures:
        result["native_family_non_futures" if all(row["release_group"] == "native_driver_families"
                                                  for row in manifest["runs"])
               else "native_source_non_futures"] = non_futures
    write_json(release/"partition-scope-readback.json",result)
    print({"event_partitions_changed":len(changed_events),"bucket_partitions_changed":len(bucket_changes),
           "daily_source_recomputations":daily,"chronology_products":chronology},flush=True)

if __name__=="__main__":
    main(*(Path(p).resolve() for p in sys.argv[1:]))
