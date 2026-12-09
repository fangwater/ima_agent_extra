"""Reconcile historical fact, risk and sentiment revisions against the prior export."""

from collections import Counter, defaultdict
import csv
import gzip
from hashlib import sha256 as hash_bytes
from itertools import zip_longest
import json
from pathlib import Path
import sys

from agent.paths import local_path, read_json, sha256, write_json
from agent.price_read_protection import price_evidence_hold
from scripts.verify_view_hold_downloads import (KEYS, TIMING, changes, chronological_trends,
                                                 compare_buckets, read_current_daily)

EFFECTIVE = {
    "price_implication", "view_score", "score_basis", "signal_eligibility", "is_actionable_signal",
    "price_evidence_status", "price_evidence_version", "review_status",
}
SENTIMENT = EFFECTIVE | {
    "stance_type", "view_role", "quant_slot", "slot_weight", "metric_direction", "conviction", "template_statement",
    "extracted_price_implication", "extracted_price_direction",
}
INVENTORY_LABELS = ("attribution_name", "driver_tags", "metric_direction", "template_statement")
SELECTED_CHANGES = {
    "numbered_risk": EFFECTIVE,
    "volatility_risk": EFFECTIVE | {
        "extracted_price_direction", "extracted_price_implication", "metric_direction", "template_statement",
    },
    "broader_divider_scope": EFFECTIVE,
    "invalid_ordinary_review": {"review_status", "signal_eligibility", "is_actionable_signal"},
    "scoped_patch_review": {"review_status", "signal_eligibility", "is_actionable_signal"},
    "caption_strategy_location": EFFECTIVE,
    "signed_period_rating": EFFECTIVE | {"attribution_name", "contract"},
    "printed_inventory_verdict": EFFECTIVE | set(INVENTORY_LABELS),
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


def selected_rows(manifest):
    selected, groups, excluded = {}, {}, {}
    for entry in ordered_release_entries(manifest["runs"]):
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
        if exclusion_ids:
            lineage = child["revision_projection"]
            parent_path = local_path(lineage["parent_bundle"])
            if (group not in {"volatility_risk", "broader_divider_scope"} or set(lineage["excluded_ids"]) != exclusion_ids
                    or sha256(parent_path) != lineage["parent_sha256"]):
                raise ValueError(f"Unproved exclusion scope {digest}")
            original = {row["item_id"]: row for row in read_json(parent_path)["views"]}
            proofs = {record["item"]["item_id"]: record for record in child["source_exclusions"]
                      if record["item"]["item_id"] in exclusion_ids}
            if (proofs.keys() != exclusion_ids or exclusion_ids & {row["item_id"] for row in child["views"]}
                    or any(record["item"] != original.get(iid) or not record.get("reason")
                           or not record["item"]["evidence"]["bboxes"] for iid, record in proofs.items())):
                raise ValueError(f"Excluded views lack their archived source {digest}")
            for iid, record in proofs.items():
                key = digest, iid
                if key in excluded or key in selected:
                    raise ValueError(f"View selected or excluded twice {key}")
                excluded[key] = record["reason"]
        for iid, row in items.items():
            key = digest, iid
            scope = group, row["review_status"], price_evidence_hold(row)
            if group == "signed_period_rating":
                scope += (row["attribution_name"], row["contract"])
            elif group == "printed_inventory_verdict":
                from agent.luna_digest_v2_labels import enrich_view_labels

                labels = enrich_view_labels(row)
                scope += (labels.get("attribution_name") or "", "|".join(labels.get("driver_tags") or []),
                          labels.get("metric_direction") or labels.get("direction") or "",
                          labels.get("template_statement") or labels.get("statement") or "")
            geometry_only = (
                group == "scoped_patch_review" and selected.get(key) == scope
                and child.get("revision_projection", {}).get("rule_version") == "revision-projection-v1-visible-page-quote-boxes"
            )
            if key in excluded or (key in selected and not geometry_only):
                raise ValueError(f"View selected or excluded twice {key}")
            selected[key] = scope
    return selected, groups, excluded


def compare_events(release, previous, manifests, selected, groups, excluded):
    baseline = read_json(release / "prior-affected-events.json")
    pinned = {tuple(entry["key"]): entry["events"] for entry in baseline["rows_by_key"]}
    if baseline["generated_at"] != manifests[0]["generated_at"] or set(baseline["selected_pdf_sha256"]) != groups.keys():
        raise ValueError("Previous event archive is outside the frozen report set")
    old_parts, new_parts = ({part["month"]:part for part in m["event_partitions"]} for m in manifests)
    if old_parts.keys() != new_parts.keys():
        raise ValueError("Event partition membership changed")
    after = defaultdict(list)
    changed_months = {}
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
    retained = pinned.keys() - removed.keys()
    if retained != after.keys():
        raise ValueError(f"Report event identities differ {retained ^ after.keys()}")
    log, direct, removed_direct, seen, counts = [], defaultdict(set), defaultdict(set), set(), defaultdict(Counter)
    excluded_events = []
    for key, rows in sorted(removed.items()):
        pdf, iid, product, day = key
        direct[product, day].add(pdf)
        removed_direct[product, day].add(pdf)
        scores = sum(bool(row["view_score"]) for row in rows)
        counts[groups[pdf]]["excluded_event_rows"] += len(rows)
        counts[groups[pdf]]["excluded_numeric_scores"] += scores
        excluded_events.append({"key": key, "rows": len(rows), "numeric_scores": scores, "reason": excluded[pdf, iid]})
    for key in sorted(retained):
        left = pinned[key]
        group=groups[key[0]]
        scope=selected.get(key[:2])
        before_type=scope[0] if scope else None
        allowed = TIMING | (SELECTED_CHANGES[before_type] if before_type else set())
        def order(row):
            return tuple(v for k,v in row.items() if k not in allowed)
        for p,q in zip(sorted(left,key=order),sorted(after[key],key=order),strict=True):
            diff=changes(p,q)
            if diff.keys()-allowed:
                raise ValueError(f"Unscoped changed fields {key}: {diff}")
            counts[group]["events"]+=1
            if before_type:
                if before_type in {"invalid_ordinary_review", "scoped_patch_review"}:
                    if (q["review_status"] != scope[1] or q["is_actionable_signal"].lower() != "false"
                            or any(q[k] != p[k] for k in ("view_score", "price_implication", "price_evidence_status"))):
                        raise ValueError(f"Reopened event changed its source evaluation or remains actionable: {key}")
                elif (q["view_score"] or q["price_implication"] != "unknown"
                        or q["review_status"] != scope[1] or q["price_evidence_status"] != scope[2]):
                    raise ValueError(f"Review-held event still scored {key}: {q}")
                if before_type == "signed_period_rating" and (q["attribution_name"], q["contract"]) != scope[3:]:
                    raise ValueError(f"Signed rating author or contract differs from its source proof: {key}")
                if before_type == "printed_inventory_verdict" and tuple(q[k] for k in INVENTORY_LABELS) != scope[3:]:
                    raise ValueError(f"Inventory verdict labels differ from their frozen source proof: {key}")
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
                if diff.keys()<=TIMING:
                    counts[group]["timing_only"]+=1
                log.append({"key":key,"group":group,"selected":bool(before_type),"changes":diff})
    missing=sorted(selected.keys()-seen)
    outcome={"before":manifests[0]["generated_at"],"after":manifests[1]["generated_at"],"reports":len(groups),
             "verified_events":sum(map(len,after.values())),"selection_count":len(selected),"selected_items_in_events":len(seen),
             "selected_items_absent_from_events":missing,"groups":dict(counts),"changes":log,
             "excluded_items":len(excluded),"excluded_event_rows":sum(removal_counts.values()),
             "excluded_events":excluded_events,
             "excluded_items_absent_from_prior_events":sorted(excluded.keys() - {k[:2] for k in removed})}
    write_json(release/"prior-current-event-diff.json",outcome)
    return changed_months,direct,removed_direct

def compare_factors(release, previous, bucket_changes):
    filename="subjective_product_date_factors.csv"
    filepaths=previous/"downloads"/filename,release/"downloads"/filename
    bucket_scope={(b["product"],b["report_date"]):b for month in bucket_changes.values() for b in month["changed_buckets"]}
    count=0
    changed=[]
    removed = {key for key, bucket in bucket_scope.items() if bucket.get("bucket_removed")}
    removed_factors = []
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

        for p,q in zip_longest(retained_factors(),rhs):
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
    write_json(release/"prior-current-factor-csv-diff.json",{
        "rows":count,"before_sha256":sha256(filepaths[0]),"after_sha256":sha256(filepaths[1]),"changes":changed,
        "removed_rows":removed_factors})

def main(release, previous):
    selected, groups, excluded = selected_rows(read_json(release/"combined-manifest.json"))
    prior=previous/"downloads/exports_monthly"
    manifests=tuple(read_json(path/"manifest.json") for path in (prior,release/"downloads/exports_monthly"))
    changed_events, direct, removed = compare_events(release, prior, manifests, selected, groups, excluded)
    same_buckets,bucket_changes,days,products=compare_buckets(release,prior,manifests,groups,direct,removed=removed)
    compare_factors(release,previous,bucket_changes)
    queued=read_json(release/"queued-source-dates.json")["distinct_dates"]
    daily_file=release/"daily-source-recomputations.json"
    if daily_file.is_file() and days<=set(queued):
        recorded=read_json(daily_file)
        assert recorded["dates"]==queued
        daily=recorded["result"]
    else:
        daily=read_current_daily(set(queued)|days)
    chronology=chronological_trends(release,prior,manifests,products)
    result={"unchanged_partition_hashes":{"event_partitions":len(manifests[0]["event_partitions"])-len(changed_events),
                                          "bucket_partitions":same_buckets},
            "changed_event_partitions":changed_events,"changed_bucket_partitions":bucket_changes,
            "daily_source_recomputations":daily,"chronology_products":chronology}
    write_json(release/"partition-scope-readback.json",result)
    print({"event_partitions_changed":len(changed_events),"bucket_partitions_changed":len(bucket_changes),
           "daily_source_recomputations":daily,"chronology_products":chronology},flush=True)

if __name__=="__main__":
    main(*(Path(p).resolve() for p in sys.argv[1:]))
