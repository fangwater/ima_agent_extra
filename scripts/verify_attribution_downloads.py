"""Verify attribution-only and held market-role changes in frozen monthly export partitions."""

import argparse
import csv
import gzip
import json
from collections import Counter, defaultdict
from hashlib import sha256
from itertools import zip_longest

from agent.paths import local_path, read_json, write_json
from scripts.verify_view_hold_downloads import changes, read_current_daily

EVENT_KEY = ("pdf_sha256", "event_id", "product", "report_date")
TIMING = {"available_at", "ingest_time"}
BYLINE = {"analyst_name", "analyst_cert"}
DISPLAY = {"analyst_name", "author_display"}
PHYSICAL_ROLE = {
    "attribution_name",
    "template_statement",
    "extracted_price_implication",
    "extracted_price_direction",
    "price_evidence_status",
    "price_evidence_version",
    "score_basis",
    "signal_eligibility",
    "is_actionable_signal",
    "metric_direction",
}
ROLE_POLICY = "market_side_price_evidence_version"
ROLE_REPORT_CONTEXT = {"headline", "canonical_conclusions", "driver_highlights"}


def _member_index(items):
    mapping = {row["pdf_sha256"]: row for row in items}
    if len(mapping) != len(items):
        raise ValueError("Report occurs twice in the same daily bucket")
    return mapping


def verify_events(release, old, new, manifests, revision_targets, byline, roles):
    original_rows = read_json(release / "prior-affected-events.json")
    source = {tuple(r["key"]): r["events"] for r in original_rows["rows_by_key"]}
    target_pdfs = set(revision_targets) | byline.keys()
    if original_rows["reports"] != len(target_pdfs):
        raise ValueError("Frozen report membership differs")
    targets = defaultdict(list)
    unchanged = 0
    partition_deltas = {}
    prior, staged = (
        {part["month"]: part for part in m["event_partitions"]} for m in manifests
    )
    if prior.keys() != staged.keys():
        raise ValueError("Event monthly membership differs")
    for month, left in prior.items():
        right = staged[month]
        if left["rows"] != right["rows"]:
            raise ValueError(f"Event count changed in {month}")
        with (
            gzip.open(
                old / left["file"], "rt", encoding="utf-8-sig", newline=""
            ) as lstream,
            gzip.open(
                new / right["file"], "rt", encoding="utf-8-sig", newline=""
            ) as rstream,
        ):
            lreader, rreader = csv.DictReader(lstream), csv.DictReader(rstream)
            if (
                lreader.fieldnames != rreader.fieldnames
                or len(rreader.fieldnames) != 50
            ):
                raise ValueError(f"Event schema differs in {month}")

            def untouched_stage(rows):
                for row in rows:
                    if row["pdf_sha256"] in target_pdfs:
                        targets[tuple(row[k] for k in EVENT_KEY)].append(row)
                    else:
                        yield row

            if left["sha256"] == right["sha256"]:
                unchanged += 1
                for _ in untouched_stage(rreader):
                    pass
                continue
            signature, outside = sha256(), 0
            for p, q in zip_longest(
                (r for r in lreader if r["pdf_sha256"] not in target_pdfs),
                untouched_stage(rreader),
            ):
                if p != q:
                    raise ValueError(
                        f"Untouched report event changed in {month}: {p!r}, {q!r}"
                    )
                signature.update(
                    (
                        json.dumps(p, ensure_ascii=False, separators=(",", ":")) + "\n"
                    ).encode()
                )
                outside += 1
            partition_deltas[month] = {
                "partition_rows": right["rows"],
                "untouched_rows": outside,
                "untouched_rows_sha256": signature.hexdigest(),
            }
    if source.keys() != targets.keys():
        raise ValueError(
            "Published reports have different event IDs, products or dates"
        )
    counters, details, roles_seen, byline_seen, scoped_role_buckets = (
        Counter(),
        [],
        set(),
        set(),
        defaultdict(set),
    )
    for key, before in sorted(source.items()):
        h, item, product, day = key
        allowed = TIMING if h in revision_targets else BYLINE
        if (h, item) in roles:
            allowed = allowed | PHYSICAL_ROLE
            roles_seen.add((h, item))
            scoped_role_buckets[product, day].add(h)
        elif h in byline:
            byline_seen.add(h)
        after = targets[key]

        def order(row, allowed_fields=allowed):
            return (
                tuple(
                    value for field, value in row.items() if field not in allowed_fields
                ),
                tuple(row[field] for field in sorted(allowed_fields)),
            )

        if len(before) != len(after):
            raise ValueError(f"Event multiplicity changed for {key}")
        for p, q in zip(sorted(before, key=order), sorted(after, key=order)):
            delta = changes(p, q)
            if delta.keys() - allowed:
                raise ValueError(
                    f"Event fields changed outside the release policy for {key}: {delta}"
                )
            if h in byline:
                for k, target in (
                    ("analyst_name", "analyst_name"),
                    ("analyst_cert", "analyst_cert"),
                ):
                    if k in delta and delta[k][1] != (byline[h][target] or ""):
                        raise ValueError(
                            f"Exported byline differs from live readback for {key}"
                        )
            if (h, item) in roles and (
                p["view_score"]
                or q["view_score"]
                or q["price_implication"] != "unknown"
                or q["price_evidence_status"] != "cited_market_side"
                or q["price_evidence_version"] != "market-side-attribution-v1"
                or q["extracted_price_implication"] != p["extracted_price_implication"]
                or q["attribution_name"]
                != (roles[h, item].get("attribution_name") or "")
            ):
                raise ValueError(
                    f"Physical attribution gained an unsupported price score for {key}"
                )
            if delta:
                counters.update(delta.keys())
                details.append({"key": key, "changes": delta})
    if roles_seen != roles.keys():
        raise ValueError(
            f"Market-role items missing from exported events: {roles.keys() - roles_seen}"
        )
    output = {
        "before": manifests[0]["generated_at"],
        "after": manifests[1]["generated_at"],
        "reports": len(target_pdfs),
        "verified_events": sum(map(len, targets.values())),
        "byline_reports_with_exported_events": len(byline_seen),
        "selected_market_role_items": len(roles_seen),
        "market_role_score_changes": 0,
        "changed_fields": dict(counters),
        "changes": details,
    }
    write_json(release / "prior-current-event-diff.json", output)
    return unchanged, partition_deltas, scoped_role_buckets


def verify_buckets(old, new, manifests, revision_targets, byline, scoped_roles):
    prior, staged = (
        {part["month"]: part for part in m["bucket_partitions"]} for m in manifests
    )
    if prior.keys() != staged.keys():
        raise ValueError("Monthly daily-bucket membership changed")
    unchanged, partition_deltas, role_days = 0, {}, set()
    for month, left in prior.items():
        right = staged[month]
        if left["rows"] != right["rows"]:
            raise ValueError(f"Daily bucket count changed in {month}")
        if left["sha256"] == right["sha256"]:
            unchanged += 1
            continue
        found = []
        with (
            gzip.open(old / left["file"], "rt", encoding="utf-8-sig") as lstream,
            gzip.open(new / right["file"], "rt", encoding="utf-8-sig") as rstream,
        ):
            for p_line, q_line in zip_longest(lstream, rstream):
                if p_line == q_line:
                    continue
                if p_line is None or q_line is None:
                    raise ValueError(f"Daily bucket missing in {month}")
                p, q = (json.loads(line) for line in (p_line, q_line))
                product, day = p["product"], p["report_date"]
                if (product, day) != (q["product"], q["report_date"]):
                    raise ValueError(f"Daily bucket identity changed in {month}")
                le, re = (_member_index(r["quant"]["report_events"]) for r in (p, q))
                lp, rp = (_member_index(r["reports"]) for r in (p, q))
                if le.keys() != re.keys() or lp.keys() != rp.keys():
                    raise ValueError(
                        f"Daily report membership changed in {product} {day}"
                    )
                roles = scoped_roles.get((product, day), set())
                members = le.keys() | lp.keys()
                named = members & byline.keys()
                changed_reports = {}
                for h in sorted(members):
                    delta = changes(le[h], re[h]) if h in le else {}
                    report_delta = changes(lp[h], rp[h]) if h in lp else {}
                    allowed = (DISPLAY if h in byline else set()) | (
                        ROLE_REPORT_CONTEXT if h in roles else set()
                    )
                    if delta.keys() - allowed or report_delta.keys() - (
                        DISPLAY if h in byline else set()
                    ):
                        raise ValueError(
                            f"Report's daily score, membership, or provenance changed in {product} {day} {h}: {delta.keys()}, {report_delta.keys()}"
                        )
                    for name in ("canonical_conclusions", "driver_highlights"):
                        if name in delta:
                            old_items, new_items = delta[name]
                            if {
                                (item["item_id"], item.get("view_score"))
                                for item in old_items
                            } != {
                                (item["item_id"], item.get("view_score"))
                                for item in new_items
                            }:
                                raise ValueError(
                                    f"Daily view-level score or membership changed: {product} {day} {h}"
                                )

                    for k, (_before, after) in {**delta, **report_delta}.items():
                        if k in DISPLAY and after != byline[h][k]:
                            raise ValueError(
                                f"Daily report byline does not match production identity for {h}"
                            )
                    if delta or report_delta:
                        changed_reports[h] = {"event": delta, "report": report_delta}
                qdelta = changes(p["quant"], q["quant"])
                qdelta.pop("report_events", None)
                allowed_quant = ({"authors"} if named else set()) | (
                    {ROLE_POLICY} if roles else set()
                )
                if le.keys() & revision_targets:
                    allowed_quant.add("available_at_max")
                if qdelta.keys() - allowed_quant:
                    raise ValueError(
                        f"Unexplained quant change in {product} {day}: {qdelta}"
                    )
                bist = changes(p, q)
                bist.pop("quant", None)
                bist.pop("reports", None)
                if bist.keys() - (
                    {"headline", "drivers", "actions"} if roles else set()
                ):
                    raise ValueError(
                        f"Unexpected daily top-level changes in {product} {day}: {bist.keys()}"
                    )
                if roles and (changed_reports or qdelta or bist):
                    role_days.add(day)
                found.append(
                    {
                        "product": product,
                        "date": day,
                        "quant_changes": qdelta,
                        "presentation_changes": bist,
                        "report_changes": changed_reports,
                    }
                )
        partition_deltas[month] = {
            "partition_rows": right["rows"],
            "changed_buckets": found,
        }
    return unchanged, partition_deltas, role_days


def verify_daily_csv(release, previous, buckets):
    allowed = {}
    for month in buckets.values():
        for row in month["changed_buckets"]:
            fields = set(row["quant_changes"]) | set(row["presentation_changes"])
            allowed[row["product"], row["date"]] = fields
    counts = Counter()
    rows = 0
    files = (
        previous / "downloads/subjective_product_date_factors.csv",
        release / "downloads/subjective_product_date_factors.csv",
    )
    with (
        files[0].open(encoding="utf-8-sig", newline="") as left,
        files[1].open(encoding="utf-8-sig", newline="") as right,
    ):
        a, b = csv.DictReader(left), csv.DictReader(right)
        if a.fieldnames != b.fieldnames:
            raise ValueError("Daily factor column schema differs")
        for p, q in zip_longest(a, b):
            if p is None or q is None:
                raise ValueError("Daily factor membership changed")
            key = p["product"], p["trade_date"]
            if key != (q["product"], q["trade_date"]):
                raise ValueError("Daily factor order or membership changed")
            delta = changes(p, q)
            if delta.keys() - allowed.get(key, set()):
                raise ValueError(f"Unexplained daily factor changes for {key}: {delta}")
            counts.update(delta.keys())
            rows += 1
    write_json(
        release / "prior-current-factor-csv-diff.json",
        {"rows": rows, "changed_fields": dict(counts)},
    )


def main(release, previous):
    manifest = read_json(release / "combined-manifest.json")
    chain = read_json(release / "export-chain-audit.json")
    byline = {r["pdf_sha256"]: r for r in chain["current_identities"]}
    revisions = {r["pdf_sha256"] for r in chain["successors"]}
    if revisions & byline.keys() or revisions | byline.keys() != {
        r["pdf_sha256"] for r in manifest["runs"]
    }:
        raise ValueError("Combined release scopes differ from the export input")
    roles = {}
    for e in chain["successors"]:
        if e["item_ids"]:
            b = read_json(local_path(e["bundle_path"]))
            for row in b["views"]:
                if row["item_id"] in e["item_ids"]:
                    roles[e["pdf_sha256"], row["item_id"]] = row
    before, after = (
        directory / "downloads/exports_monthly" for directory in (previous, release)
    )
    manifests = tuple(read_json(p / "manifest.json") for p in (before, after))
    same_e, events, scope = verify_events(
        release, before, after, manifests, revisions, byline, roles
    )
    same_b, buckets, days = verify_buckets(
        before, after, manifests, revisions, byline, scope
    )
    verify_daily_csv(release, previous, buckets)
    recomputed = read_current_daily(days)
    result = {
        "unchanged_partition_hashes": {
            "event_partitions": same_e,
            "bucket_partitions": same_b,
        },
        "changed_event_partitions": events,
        "changed_bucket_partitions": buckets,
        "market_role_live_source_recomputation": recomputed,
        "price_score_changes": 0,
    }
    write_json(release / "partition-scope-readback.json", result)
    print(
        {
            "changed_event_months": len(events),
            "changed_bucket_months": len(buckets),
            "market_role_direct_recomputation": recomputed,
            "byte_identical_partitions": same_e + same_b,
        },
        flush=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("release", type=lambda p: local_path(p, must_exist=False))
    parser.add_argument("previous", type=lambda p: local_path(p, must_exist=False))
    args = parser.parse_args()
    main(args.release, args.previous)
