"""Audit historical view evidence holds in staged monthly events and daily buckets."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
import csv
import gzip
from hashlib import sha256 as hash_bytes
from itertools import zip_longest
import json
import multiprocessing
from operator import itemgetter

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from agent.luna_digest_v2_labels import _institution_stance_delta
from agent.paths import ROOT, local_path, read_json, sha256, write_json
from agent.price_read_protection import VERSION as PRICE_READ_VERSION
from agent.publish_digest_days import _daily_buckets, _read_day

TIMING = {"ingest_time", "available_at"}
HOLD_FIELDS = {"price_implication", "view_score", "score_basis", "signal_eligibility",
               "is_actionable_signal", "price_evidence_status"}
DELTA_FIELDS = {"n_upgrades", "n_downgrades", "mean_score_delta", "turning_signal"}
EV_DELTA_FIELDS = {"prev_institution_score", "score_delta", "stance_change"}
EV_TREND_INPUT = {"pdf_sha256", "institution", "conclusion_score", "source_available_at", "pdf_created_at"}
KEYS = ("pdf_sha256", "event_id", "product", "report_date")


def changes(before, after):
    return {key: [before.get(key), after.get(key)] for key in sorted(before.keys() | after.keys())
            if before.get(key) != after.get(key)}


def context(release, previous, hold_dir):
    manifest = read_json(release / "combined-manifest.json")
    pinned = read_json(release / "known-manifests-preflight.json")
    if pinned["runs"] != manifest["runs"] or pinned["source_manifests"] != manifest["source_manifests"]:
        raise ValueError("Input manifests differ from the frozen scope")
    runs = {row["pdf_sha256"]: row["child_run"] for row in manifest["runs"]}
    before = read_json(release / "previous-downloads.json")
    if local_path(before["archive"], must_exist=False) != previous / "downloads":
        raise ValueError("Frozen prior download archive location differs")
    with ThreadPoolExecutor(max_workers=4) as pool:
        def verify(pair):
            name, checksum = pair
            if sha256(previous / "downloads" / name) != checksum or sha256(ROOT / "data/digest_v2" / name) != checksum:
                raise ValueError(f"Frozen download differs from canonical: {name}")
        list(pool.map(verify, before["files"].items()))
    preview = read_json(hold_dir / "field-and-score-preview.json")
    official = read_json(hold_dir / "production-readback.json")
    expected = {(r["pdf_sha256"], r["item_id"]): r for r in preview["checks"]}
    held = {(report["pdf_sha256"], r["item_id"]): r for report in official["reports"] for r in report["selected_items"]}
    declared = {(r["pdf_sha256"], item) for r in manifest["runs"] for item in r["item_ids"]}
    if expected.keys() != held.keys() or expected.keys() != declared:
        raise ValueError("View hold scope differs from the actual release")
    for key, item in held.items():
        if (item["gRPC_effective_price_implication"] != "unknown" or item["python_score"] is not None
                or item["gRPC_price_evidence_status"] != expected[key]["read_hold"]):
            raise ValueError(f"Independent readback of the effective hold differs: {key}")
    return runs, expected, held


def compare_events(release, prior, manifests, runs, expected, held):
    baseline = read_json(release / "prior-affected-events.json")
    pinned = {tuple(entry["key"]): entry["events"] for entry in baseline["rows_by_key"]}
    after = defaultdict(list)
    changed, identical = {}, 0
    counts = Counter()
    a, b = manifests
    old_parts, new_parts = ({part["month"]: part for part in m["event_partitions"]} for m in manifests)
    if old_parts.keys() != new_parts.keys():
        raise ValueError("Event partition membership changed")
    if a["generated_at"] != baseline["generated_at"] or baseline["reports"] != len(runs):
        raise ValueError("Prior event fixture differs")
    for month, old in old_parts.items():
        new = new_parts[month]
        if old["rows"] != new["rows"]:
            raise ValueError(f"Event row count changed in {month}")
        if old["sha256"] == new["sha256"]:
            identical += 1
        untouched, checksum = 0, hash_bytes()
        with gzip.open(prior / old["file"], "rt", encoding="utf-8-sig", newline="") as left, \
                gzip.open(release / "downloads/exports_monthly" / new["file"], "rt", encoding="utf-8-sig", newline="") as right:
            lhs, rhs = csv.DictReader(left), csv.DictReader(right)
            if lhs.fieldnames != rhs.fieldnames or len(rhs.fieldnames) != 50:
                raise ValueError(f"Frozen event schema changed in {month}")
            def staged_untouched():
                for row in rhs:
                    if row["pdf_sha256"] in runs:
                        after[tuple(row[k] for k in KEYS)].append(row)
                    else:
                        yield row
            if old["sha256"] == new["sha256"]:
                for _ in staged_untouched():
                    pass
                continue
            for p, q in zip_longest((r for r in lhs if r["pdf_sha256"] not in runs), staged_untouched()):
                if p != q:
                    raise ValueError(f"An untouched report event changed in {month}: {p}, {q}")
                untouched += 1
                checksum.update((json.dumps(p, ensure_ascii=False, separators=(",", ":")) + "\n").encode())
        if old["sha256"] != new["sha256"]:
            changed[month] = {"partition_rows":new["rows"], "unaffected_rows_identical":untouched,
                              "unaffected_rows_sha256":checksum.hexdigest()}
    if pinned.keys() != after.keys():
        raise ValueError(f"View event membership changed: {pinned.keys() ^ after.keys()}")
    diffs, actual = [], set()
    for key, lhs in sorted(pinned.items()):
        selection = key[:2]
        permitted = TIMING | (HOLD_FIELDS if selection in held else set())
        order = lambda row: tuple(v for k, v in row.items() if k not in permitted)
        rhs = after[key]
        if len(lhs) != len(rhs):
            raise ValueError(f"View event multiplicity changed: {key}")
        for p, q in zip(sorted(lhs, key=order), sorted(rhs, key=order)):
            delta = changes(p, q)
            if delta.keys() - permitted:
                raise ValueError(f"Event fields exceeded declared scope: {key}: {delta}")
            if selection in held:
                expected_row, current = expected[selection], held[selection]
                if (q["view_score"] or q["price_implication"] != current["gRPC_effective_price_implication"]
                        or q["price_evidence_status"] != current["gRPC_price_evidence_status"]
                        or q["review_status"] != expected_row["review_status"]
                        or q["extracted_price_implication"] != current["gRPC_extracted_price_implication"]
                        or (float(p["view_score"]) if p["view_score"] else None) != expected_row["old_score"]):
                    raise ValueError(f"Held event disagrees with effective SQL/gRPC fields: {key}")
                actual.add(selection)
                counts["removed_numeric_event_scores"] += bool(p["view_score"])
                counts["held_event_rows"] += 1
            if delta:
                diffs.append({"key": key, "changes": delta})
    if actual != held.keys():
        raise ValueError(f"Released held event did not appear in downloads: {held.keys() - actual}")
    result = {"before":a["generated_at"], "after":b["generated_at"], "reports":len(runs),
              "verified_events":sum(map(len, after.values())), "selected_view_items":len(actual),
              **counts, "changes":diffs}
    write_json(release / "prior-current-event-diff.json", result)
    return identical, changed


def chronological_trends(release, prior, manifests, products):
    """Recompute both archived trend chains from each generation's report scores."""
    for folder, manifest in ((prior, manifests[0]), (release / "downloads/exports_monthly", manifests[1])):
        by_product = defaultdict(list)
        for part in manifest["bucket_partitions"]:
            with gzip.open(folder / part["file"], "rt", encoding="utf-8-sig") as stream:
                for line in stream:
                    row = json.loads(line)
                    if row["product"] not in products or part["month"] == "unknown":
                        continue
                    quant = row["quant"]
                    projection = [{k:ev.get(k) for k in EV_TREND_INPUT | EV_DELTA_FIELDS}
                                  for ev in quant["report_events"]]
                    by_product[row["product"]].append((row["report_date"], projection, {k:quant.get(k) for k in DELTA_FIELDS}))
        for product, rows in by_product.items():
            previous = {}
            for day, all_events, quant in sorted(rows, key=itemgetter(0)):
                new_events = [dict(ev) for ev in all_events]
                today = {}
                summaries = _institution_stance_delta(new_events, previous, today)
                previous.update({institution:score for institution, (_,score) in today.items()})
                if new_events != all_events or summaries != quant:
                    raise ValueError(f"Chronological stance factors differ: {folder} {product} {day}")
    return len(products)


def compare_buckets(release, prior, manifests, runs, held_buckets, *, removed=None, added=None,
                    rebuilt_dates=()):
    removed = removed or {}
    added = added or {}
    before, after = ({part["month"]: part for part in manifest["bucket_partitions"]} for manifest in manifests)
    if before.keys() != after.keys():
        raise ValueError("Daily bucket partition membership changed")

    def rows_by_key(stream):
        rows = {}
        for line in stream:
            row = json.loads(line)
            key = row["product"], row["report_date"]
            if key in rows:
                raise ValueError(f"Duplicate daily bucket {key}")
            rows[key] = row
        return rows

    def report_ids(row):
        return {report["pdf_sha256"] for report in row["reports"]}

    changes_by_month, identical, changed_days, products = {}, 0, set(), set()
    for month, old in before.items():
        new = after[month]
        if old["sha256"] == new["sha256"]:
            identical += 1
            continue
        updates = []
        with gzip.open(prior / old["file"], "rt", encoding="utf-8-sig") as left,                 gzip.open(release / "downloads/exports_monthly" / new["file"], "rt", encoding="utf-8-sig") as right:
            previous, current = rows_by_key(left), rows_by_key(right)
        inserted = current.keys() - previous.keys()
        if (len(previous) != old["rows"] or len(current) != new["rows"] or inserted - added.keys()
                or tuple(key for key in previous if key in current) != tuple(key for key in current if key in previous)):
            raise ValueError(f"Daily bucket identity, row count or order changed in {month}")
        for (product, day), p in previous.items():
            q = current.get((product, day))
            if p == q:
                continue
            expected_holds = held_buckets.get((product, day), set())
            expected_removals = removed.get((product, day), set())
            expected_additions = added.get((product, day), set())
            lq = p["quant"]
            le = {event["pdf_sha256"]: event for event in lq["report_events"]}
            old_reports = report_ids(p)
            if q is None:
                deleted = old_reports | le.keys()
                if not deleted or deleted - expected_removals:
                    raise ValueError(f"Daily bucket missing outside proven exclusions: {product} {day}")
                changed_days.add(day)
                products.add(product)
                updates.append({"product": product, "report_date": day, "direct": True, "bucket_removed": True,
                                "removed_reports": sorted(deleted), "quant_changes": {}, "bucket_changes": {},
                                "report_event_changes": {}})
                continue
            summaries = changes(p, q)
            if not summaries:
                continue
            rq = q["quant"]
            re = {event["pdf_sha256"]: event for event in rq["report_events"]}
            new_reports = report_ids(q)
            deleted = (old_reports - new_reports) | (le.keys() - re.keys())
            inserted_reports = (new_reports - old_reports) | (re.keys() - le.keys())
            if inserted_reports - expected_additions or deleted - expected_removals:
                raise ValueError(f"Report membership changed outside proven exclusions or moves: {product} {day}")
            qdelta = changes(lq, rq)
            qdelta.pop("report_events", None)
            summaries.pop("quant", None)
            event_deltas = {digest: {"excluded_source": [le[digest], None]} for digest in le.keys() - re.keys()}
            event_deltas.update({digest: {"moved_source": [None, re[digest]]} for digest in re.keys() - le.keys()})
            if expected_holds - (le.keys() | (old_reports & expected_removals) | inserted_reports):
                raise ValueError(f"Held report missing from its daily bucket: {product} {day}")
            direct = bool(expected_holds)
            for digest in le.keys() & re.keys():
                delta = changes(le[digest], re[digest])
                if not delta:
                    continue
                if delta.keys() - EV_DELTA_FIELDS:
                    if digest not in expected_holds:
                        raise ValueError(f"Unselected report altered daily score or evidence: {digest} {product} {day}")
                    direct = True
                event_deltas[digest] = delta
            affected = bool(le.keys() & runs.keys())
            allowed = DELTA_FIELDS | ({"available_at_max"} if affected else set())
            if (day in rebuilt_dates and "price_read_policy_version" not in lq
                    and qdelta.get("price_read_policy_version") == [None, PRICE_READ_VERSION]):
                allowed = allowed | {"price_read_policy_version"}
            if not direct and (summaries or qdelta.keys() - allowed):
                raise ValueError(f"Unexpected direct daily field changes: {product} {day}: {list(summaries)}, {list(qdelta)}")
            if direct:
                changed_days.add(day)
            products.add(product)
            updates.append({"product": product, "report_date": day, "direct": direct,
                            "quant_changes": qdelta, "bucket_changes": summaries, "report_event_changes": event_deltas})
        for (product, day), row in current.items():
            if (product, day) not in inserted:
                continue
            reports = report_ids(row)
            events = {event["pdf_sha256"]: event for event in row["quant"]["report_events"]}
            if not reports or (reports | events.keys()) - added[product, day]:
                raise ValueError(f"New daily bucket contains reports outside proven moves: {product} {day}")
            changed_days.add(day)
            products.add(product)
            updates.append({"product": product, "report_date": day, "direct": True, "bucket_added": True,
                            "added_reports": sorted(reports | events.keys()),
                            "quant_changes": {}, "bucket_changes": {},
                            "report_event_changes": {pdf: {"moved_source": [None, event]}
                                                     for pdf, event in events.items()}})
        changes_by_month[month] = {"partition_rows": new["rows"], "changed_buckets": updates}
    return identical, changes_by_month, changed_days, products

def read_current_daily(days, snapshot=None):
    """Recompute raw SQL view scores, membership and evidence for changed source dates."""
    read = Counter()
    with psycopg.connect("", row_factory=dict_row) as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        if snapshot is not None:
            db.execute(sql.SQL("SET TRANSACTION SNAPSHOT {}").format(sql.Literal(snapshot)))
        if tuple(db.execute("SELECT current_database(),current_setting('port'),inet_server_addr()").fetchone().values()) != ("ima_reports","5435",None):
            raise ValueError("Expected production project PostgreSQL socket")
        for day in sorted(days):
            coverage, views = _read_day(db, day)
            _, summaries, events = _daily_buckets(coverage, views, day)
            current = {(r["status_scope"],r["product"]):r for r in db.execute("""
                SELECT s.*,e.report_events AS physical_events,e.reports AS physical_reports,e.report_shas AS physical_shas
                FROM ima_reports.digest_v2_product_day_summary s
                JOIN ima_reports.digest_v2_product_day_events e USING(status_scope,product,report_date)
                WHERE s.report_date=%s
                """,(day,))}
            if current.keys() != {(s[0],s[1]) for s in summaries}:
                raise ValueError(f"Daily cache bucket membership differs from live sources on {day}")
            for s, e in zip(summaries, events, strict=True):
                row = current[s[0],s[1]]
                actual = [row[k] for k in ("net_stance","total_views","verified_views","code_validated_views","counts")]
                expected = [*s[3:7],s[7].obj]
                q = {k:v for k,v in row["quant_summary"].items() if k not in DELTA_FIELDS}
                live_q = {k:v for k,v in s[8].obj.items() if k not in DELTA_FIELDS}
                def before_chronology(reports):
                    return [{k: v for k, v in r.items() if k not in EV_DELTA_FIELDS} for r in reports]

                if (actual != expected or q != live_q
                        or before_chronology(row["physical_events"]) != before_chronology(e[4].obj)
                        or row["physical_reports"] != e[5].obj or row["physical_shas"] != e[6]):
                    raise ValueError(f"Daily scores, evidence, or members differ from live SQL {day} {s[:2]}")
                read["buckets"] += 1
                read[s[0]] += 1
            read["dates"] += 1
    return dict(read)


def read_current_daily_parallel(days, workers=4):
    """Recompute all days against the same exported PostgreSQL snapshot."""
    ordered = sorted(days)
    totals = Counter()
    with psycopg.connect("") as coordinator:
        coordinator.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        database, port, address, snapshot = coordinator.execute(
            "SELECT current_database(),current_setting('port'),inet_server_addr(),pg_export_snapshot()"
        ).fetchone()
        if (database, port, address) != ("ima_reports", "5435", None):
            raise ValueError("Expected production project PostgreSQL socket")
        with ProcessPoolExecutor(max_workers=workers, mp_context=multiprocessing.get_context("spawn")) as pool:
            checks = [pool.submit(read_current_daily, ordered[offset::workers], snapshot)
                      for offset in range(min(workers, len(ordered)))]
            for check in checks:
                totals.update(check.result())
    if totals["dates"] != len(ordered):
        raise ValueError("Parallel daily proof did not cover every requested date")
    return dict(totals)


def main(release, previous, hold_dir):
    runs, expected, held = context(release, previous, hold_dir)
    prior = previous / "downloads/exports_monthly"
    new = release / "downloads/exports_monthly"
    manifests = tuple(read_json(p / "manifest.json") for p in (prior, new))
    same_events, event_deltas = compare_events(release, prior, manifests, runs, expected, held)
    held_buckets = defaultdict(set)
    for entry in read_json(release / "prior-affected-events.json")["rows_by_key"]:
        digest, item, product, date = entry["key"]
        if (digest, item) in held:
            held_buckets[product, date].add(digest)
    same_buckets, bucket_deltas, days, products = compare_buckets(release, prior, manifests, runs, held_buckets)
    recomputed = read_current_daily(days)
    chronology = chronological_trends(release, prior, manifests, products)
    outcome = {"unchanged_partition_hashes":{"event_partitions":same_events,"bucket_partitions":same_buckets},
               "changed_event_partitions":event_deltas,"changed_bucket_partitions":bucket_deltas,
               "direct_daily_source_recomputations":recomputed,"chronology_products":chronology}
    write_json(release / "partition-scope-readback.json", outcome)
    print({"event_months_changed":len(event_deltas), "bucket_months_changed":len(bucket_deltas),
           "daily_source_recomputations":recomputed, "chronology_products":chronology}, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("release", "previous", "hold_dir"):
        parser.add_argument(name, type=lambda path:local_path(path, must_exist=False))
    args = parser.parse_args()
    main(args.release,args.previous,args.hold_dir)
