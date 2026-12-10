"""Read cumulative historical dispositions against the latest runs after targeted releases."""

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
import csv
import gzip
import io
from itertools import islice
import json
import multiprocessing
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

import psycopg

from .history_claim_projection import _fingerprint, _lineage_meta
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sanitize_pg_value, sha256, write_json

_EXPECTED = {"unresolved":"needs_code_repair","review_required":"review_required","repaired":"code_validated"}


def _descendant(bundle_path, digest, current, previous):
    path = local_path(bundle_path)
    seen = set()
    result = None
    revision_rules = {}
    while current != previous:
        record = read_json(path)
        if current in seen or compute_run_id(record) != current or record["pdf_sha256"] != digest:
            raise ValueError("Invalid successor identity or cycle")
        if result is None:
            result = record
        meta = _lineage_meta(record)
        if not meta:
            raise ValueError("New run does not descend from the previously checked archive")
        if record.get("revision_projection"):
            from .historical_revision_projection import replay_projection
            replay_projection(record)
            for kind, key in (("views", "item_ids"), ("facts", "fact_ids")):
                for iid in meta.get(key, ()):
                    revision_rules.setdefault((kind, iid), meta["rule_version"])
        seen.add(current)
        path, current = local_path(meta["parent_bundle"]), meta["parent_run"]
        if sha256(path) != meta["parent_sha256"]:
            raise ValueError("Successor lineage checksum differs")
    parent = read_json(path)
    if compute_run_id(parent) != previous or parent["pdf_sha256"] != digest:
        raise ValueError("Original checked run differs")
    claims = {(kind, row["item_id"]):row for kind in ("facts","views") for row in result[kind]}
    parent_claims = {(kind, row["item_id"]):row for kind in ("facts","views") for row in parent[kind]}
    removals = {}
    duplicates = [entry for entry in result.get("duplicate_facts", [])
                  if entry.get("reason") == "duplicate_wrong_request_page"]
    for entry in (*result.get("source_exclusions", []), *duplicates):
        item = entry["item"]
        key = (item["item_type"] + "s", item["item_id"])
        if key not in parent_claims:
            continue
        if key in claims or key in removals or parent_claims[key] != item:
            raise ValueError("Exclusion conflicts with the checked original claim")
        if entry.get("reason") == "duplicate_wrong_request_page":
            anchor_key = (key[0], entry["canonical_item_id"])
            canonical = claims.get(anchor_key)
            if (not canonical or canonical != parent_claims.get(anchor_key)
                    or canonical["review_status"] not in {"verified", "code_validated"}
                    or canonical["page_number"] != entry["canonical_page"]
                    or not canonical.get("evidence") or canonical.get("diagnostics")):
                raise ValueError("Duplicate disposition lacks its unaltered admitted source")
            entry = {**entry, "outcome": "duplicate", "evidence": canonical["evidence"]}
        removals[key] = entry
    return claims, removals, revision_rules


def _edition_reviews(directory):
    if directory is None:
        return {}
    file = directory / "projection-preview.json"
    manifest = read_json(directory / "summary.json")
    if sha256(file) != manifest["artifact_sha256"][file.name]:
        raise ValueError("Targeted edition review differs from the source manifest")
    updates = {}
    for report in read_json(file):
        for note in report["notes"]:
            key = (note["pdf_sha256"],note["item_id"])
            if (key in updates or note["pdf_sha256"] != report["pdf_sha256"]
                    or note["parent_run"] != report["parent_run"]
                    or note["page"] not in note["edition_scope"]["active_pages"]):
                raise ValueError("Edition followup identity or active page differs")
            updates[key] = note
    if len(updates) != manifest["restored_pending_items_before_field_projection"]:
        raise ValueError("Edition followup did not cover restored items")
    return updates


def _reopened_archive(entry):
    digest, run, parent_run = entry["pdf_sha256"], entry["child_run"], entry["parent_run"]
    bundle_path = local_path(entry["bundle_path"])
    if sha256(bundle_path) != entry["bundle_sha256"]:
        raise ValueError("Reopened successor bundle differs from manifest")
    child = read_json(bundle_path)
    if compute_run_id(child) != run or child["pdf_sha256"] != digest:
        raise ValueError("Reopened successor identity differs")
    meta = _lineage_meta(child)
    if not meta or meta["parent_run"] != parent_run:
        raise ValueError("Reopened successor parent differs")
    parent_path = local_path(meta["parent_bundle"])
    if sha256(parent_path) != meta["parent_sha256"]:
        raise ValueError("Reopened parent checksum differs")
    parent = read_json(parent_path)
    if compute_run_id(parent) != parent_run or parent["pdf_sha256"] != digest:
        raise ValueError("Reopened parent identity differs")
    claims, _, rules = _descendant(bundle_path, digest, run, parent_run)
    return bundle_path, parent, meta, claims, rules


def _reopened_archives(entries, workers):
    if workers == 1:
        yield from map(_reopened_archive, entries)
        return
    with ProcessPoolExecutor(max_workers=workers, mp_context=multiprocessing.get_context("spawn")) as pool:
        yield from pool.map(_reopened_archive, entries, buffersize=workers * 2)


def _itg_product_hold(kind, rule, original, current, proof):
    if kind != "views" or rule != "revision-projection-v1-itg-daily-strategy-product-hold":
        return False
    from .itg_daily_strategy_product_hold import hold

    physical = proof.get("physical") or {}
    owner = physical.get("archived_owner")
    target = original.get("target_product")
    return bool(
        original.get("review_reason") == "single_pass_code_validated"
        and original.get("review_status") == "code_validated"
        and physical.get("admission") is False
        and physical.get("target_cell_contains_quote") is False
        and target and owner and owner != target and physical.get("target_product") == target
        and physical.get("original_binding") == original.get("evidence")
        and hold(original, physical) == current
    )


def _energy_product_reopening(kind, rule, original, current, proof):
    if kind != "views" or original["review_status"] != "code_validated" or current["review_status"] != "review_required":
        return False
    from .price_read_protection import OUTLOOK_ROW_PENDING, PRODUCT_SENTIMENT_PENDING

    reason = original.get("review_reason")
    if rule == "revision-projection-v1-printed-energy-detail-product":
        source = proof.get("source_proof") or {}
        first = proof.get("extraction_receipt") or {}
        prior_admission = reason == "single_pass_code_validated"
        complete = (source.get("owner") == current.get("target_product")
                    and source.get("original_product") == original.get("target_product")
                    and source.get("quote") == original["quote"]
                    and current["diagnostics"] == [PRODUCT_SENTIMENT_PENDING])
    elif rule == "revision-projection-v3-printed-energy-summary-product":
        from .printed_energy_summary_product import correct

        source = proof.get("source") or {}
        original_extraction = proof.get("original_extraction") or {}
        first = original_extraction.get("first") or {}
        patch = original_extraction.get("scoped_patch") or {}
        prior_admission = reason == "single_pass_code_validated" or (
            reason == "code_validated_after_scoped_patch" and patch.get("patched_item_id") == original["item_id"]
            and patch.get("original_item_id") and patch.get("request_file_sha256") and patch.get("receipt_file_sha256")
        )
        complete = (source.get("fields") and current["diagnostics"] == [OUTLOOK_ROW_PENDING]
                    and correct(original, source) == current)
    else:
        return False
    return bool(prior_admission and complete and source.get("admission") is False
                and first.get("request_file_sha256") and first.get("receipt_file_sha256")
                and source.get("original_binding") == original.get("evidence") == current.get("evidence")
                and original.get("target_product") != current.get("target_product")
                and original["quote"] == current["quote"] and original["page_number"] == current["page_number"])


def _reopened_baseline(manifest_path, pg, *, workers=1):
    """Prove reopened source-backed items that were outside the old worklist."""
    if manifest_path is None:
        return {}, []
    if workers < 1:
        raise ValueError("Reopened archive worker count must be positive")
    entries = read_json(manifest_path)["runs"]
    if len({(row["pdf_sha256"], row["child_run"]) for row in entries}) != len(entries):
        raise ValueError("Duplicate successor in reopened baseline")
    reopened, receipts = {}, []
    for entry, archive in zip(entries, _reopened_archives(entries, workers), strict=True):
        digest, run, parent_run = entry["pdf_sha256"], entry["child_run"], entry["parent_run"]
        bundle_path, parent, meta, claims, rules = archive
        prior = {(kind, row["item_id"]): row for kind in ("facts", "views") for row in parent[kind]}
        for kind, field in (("facts", "fact_ids"), ("views", "item_ids")):
            for iid in entry.get(field, ()):
                original = prior[kind, iid]
                current = claims[kind, iid]
                old_state, new_state = original["review_status"], current["review_status"]
                rule = rules.get((kind, iid))
                malformed_review = (
                    old_state == "verified" and new_state == "review_required"
                    and rule == "revision-projection-v1-invalid-ordinary-review"
                )
                patched_without_review = (
                    kind == "views" and old_state == "verified" and new_state == "review_required"
                    and rule == "revision-projection-v1-scoped-patch-admission"
                )
                if not (malformed_review or patched_without_review) and (old_state, new_state) not in {
                    ("verified", "needs_code_repair"), ("code_validated", "needs_code_repair"),
                    ("code_validated", "review_required"),
                }:
                    continue
                if malformed_review:
                    proof = meta.get("proofs", {}).get(iid, {})
                    source = proof.get("source_proof", {})
                    if (proof.get("admission") is not False or source.get("original_status") != old_state
                            or source.get("original_reason") != original.get("review_reason")
                            or not source.get("accepted_stage") or not source.get("issue")):
                        raise ValueError("Reopened verified item lacks matched invalid review provenance")
                if patched_without_review:
                    proof = meta.get("proofs", {}).get(iid, {})
                    if (proof.get("admission") is not False or not proof.get("original_item_id")
                            or not proof.get("proposal_sha256") or proof.get("source_view_sha256") != _fingerprint(original)
                            or proof.get("original_review") != {"review_status": old_state,
                                                                 "review_reason": "verified_after_scoped_patch"}):
                        raise ValueError("Reopened patch lacks its independently audited original view")
                key = digest, iid
                if key in reopened:
                    raise ValueError("Duplicate reopened item identity")
                evidence = current.get("evidence") or {}
                proof = meta.get("proofs", {}).get(iid, {})
                unresolved = new_state == "needs_code_repair"
                energy_product = _energy_product_reopening(kind, rule, original, current, proof)
                held_for_review = energy_product
                if rule in ("revision-projection-v1-emotion-logic", "revision-projection-v2-emotion-logic") and new_state == "review_required":
                    from .emotion_logic_scope import review_source
                    from .price_read_protection import PHYSICAL_ONLY

                    bound = review_source(current)
                    held_for_review = (
                        kind == "views" and current["diagnostics"] == [PHYSICAL_ONLY] and bool(bound)
                        and bound == meta.get("proofs", {}).get(iid, {}).get("source_proof")
                    )
                if not rule or bool(current["diagnostics"]) != (unresolved or held_for_review):
                    raise ValueError("Reopened item has inconsistent diagnostics")
                if old_state == "code_validated" and not energy_product:
                    single_pass = original.get("review_reason") == "single_pass_code_validated"
                    trace = proof.get("scoped_patch") or {}
                    patched = (
                        kind == "views" and rule in ("revision-projection-v1-scoped-patch-price-outlook",
                                                     "revision-projection-v2-scoped-patch-price-outlook")
                        and original.get("review_reason") == "code_validated_after_scoped_patch"
                        and trace.get("patched_item_id") == iid
                        and trace.get("original_extraction") == proof.get("original_extraction")
                        and trace.get("patch_receipt", {}).get("receipt_file_sha256")
                        and trace.get("patch_receipt", {}).get("request_file_sha256")
                    )
                    visible_alternative = (
                        kind == "views" and rule == "revision-projection-v1-broader-hidden-divider-scope"
                        and single_pass and unresolved and bool(proof.get("geometry"))
                        and current.get("review_reason") == "occluded_quote_alternative_scope_pending"
                    )
                    archived_admission = proof.get("original_review", {}).get("review_status") == old_state
                    itg_product_hold = _itg_product_hold(kind, rule, original, current, proof)
                    if (not (single_pass or patched) or not (archived_admission or visible_alternative or itg_product_hold)
                            or not proof.get("original_extraction", {}).get("receipt_file_sha256")):
                        raise ValueError("Reopened code-validated item lacks its original admission evidence")
                live = pg.execute(f"""SELECT l.run_id,r.bundle_path,c.review_status,c.diagnostics,c.evidence,
                                             l.run_updated_at,l.report_date::text
                    FROM digest_v2_latest_runs l JOIN digest_v2_runs r USING(run_id,pdf_sha256)
                    JOIN digest_v2_{kind} c USING(run_id,pdf_sha256)
                    WHERE l.pdf_sha256=%s AND c.item_id=%s""", key).fetchone()
                if not live or live[2] != new_state or live[3] != current["diagnostics"]:
                    raise ValueError("Reopened archive and live database differ")
                latest = live[0]
                if latest == run:
                    if local_path(live[1]) != bundle_path:
                        raise ValueError("Reopened successor path differs from the live archive")
                else:
                    terminal_claims, _, terminal_rules = _descendant(live[1], digest, latest, run)
                    terminal = terminal_claims.get((kind, iid))
                    if terminal != current:
                        repaired_geometry = (
                            patched_without_review and terminal and not evidence.get("bboxes")
                            and terminal_rules.get((kind, iid)) == "revision-projection-v1-visible-page-quote-boxes"
                            and {**current, "evidence": terminal.get("evidence")} == terminal
                        )
                        if not repaired_geometry:
                            raise ValueError("Later successor changed the reopened claim")
                        evidence = terminal["evidence"]
                if not evidence.get("bboxes") or live[4] != sanitize_pg_value(evidence):
                    raise ValueError("Reopened item lacks live source geometry")
                row = {"报告日期": live[6] or "", "原PDF": parent["pdf_path"],
                       "PDF_SHA256": digest, "原运行": parent_run, "最新运行": latest, "类型": kind,
                       "条目ID": iid, "原页": original["page_number"], "原主语": original["subject"],
                       "原陈述": original["statement"], "原引文": original["quote"],
                       "原诊断": " | ".join(original["diagnostics"]), "最终状态": "unresolved" if unresolved else "review_required",
                       "处置规则": rule, "待处理原因": " | ".join(current["diagnostics"]),
                       "证据页": evidence["page_number"], "证据块": " | ".join(evidence["block_ids"]),
                       "证据坐标": json.dumps(evidence["bboxes"]), "证据文字": evidence["matched_text"]}
                reopened[key] = row
                receipts.append({"pdf_sha256": digest, "item_id": iid, "kind": kind,
                                 "previous_status": old_state, "current_status": new_state,
                                 "parent_run": parent_run, "child_run": run, "parent_bundle_sha256": meta["parent_sha256"],
                                 "child_bundle_sha256": entry["bundle_sha256"], "latest_run": latest,
                                 "rule_version": rule, "actual_import_at": live[5].isoformat()})
    return reopened, receipts


def reconcile(previous, destination, *, edition=None, reopened_manifest=None, reopened_workers=1):
    destination.mkdir(parents=True,exist_ok=True)
    old = read_json(previous/"dispositions.json")
    source = previous/old["file"]
    if sha256(source) != old["sha256"]:
        raise ValueError("Original cumulative CSV has changed")
    if (destination/"history-items.csv.gz").exists():
        raise FileExistsError("Destination already has a cumulative readback")
    totals, years = Counter(), Counter()
    partial = Counter()
    restored_dates = []
    successors = {}
    updates = _edition_reviews(edition)
    reviewed_pages_items = len(updates)
    global_status = {}
    statuses = {v:k for k,v in _EXPECTED.items()}
    with psycopg.connect("") as pg, gzip.open(source,"rt",encoding="utf-8-sig",newline="") as input_file:
        pg.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        pg.execute("SET LOCAL search_path=ima_reports,pg_catalog")
        db,port,ip,stamp = pg.execute("SELECT current_database(),current_setting('port'),inet_server_addr(),transaction_timestamp()").fetchone()
        if (db,port,ip) != ("ima_reports","5435",None):
            raise ValueError("Expected project PostgreSQL socket")
        latest = pg.execute("SELECT count(*) FROM digest_v2_latest_runs").fetchone()[0]
        for kind in ("facts","views"):
            global_status[kind] = dict(pg.execute(f"""SELECT i.review_status,count(*) FROM digest_v2_{kind} i
                JOIN digest_v2_latest_runs USING(run_id,pdf_sha256) GROUP BY 1"""))
        reopened, reopened_receipts = _reopened_baseline(reopened_manifest, pg, workers=reopened_workers)
        reader = csv.DictReader(input_file)
        with NamedTemporaryFile(dir=destination,delete=False) as temp:
            name = Path(temp.name)
        try:
            with name.open("wb") as raw, gzip.GzipFile(fileobj=raw,filename="",mtime=0,mode="wb") as gz, io.TextIOWrapper(gz,encoding="utf-8-sig",newline="") as output:
                writer = csv.DictWriter(output,fieldnames=reader.fieldnames)
                writer.writeheader()
                while chunk := list(islice(reader,1750)):
                    found = {}
                    for kind in ("facts","views"):
                        group = [r for r in chunk if r["类型"] == kind]
                        if not group:
                            continue
                        for sha,iid,run,path,state,day in pg.execute(f"""
                            SELECT x.sha,x.iid,l.run_id,r.bundle_path,i.review_status,l.report_date::text
                            FROM unnest(%s::text[],%s::text[]) x(sha,iid)
                            JOIN digest_v2_latest_runs l ON l.pdf_sha256=x.sha
                            JOIN digest_v2_runs r ON r.run_id=l.run_id
                            LEFT JOIN digest_v2_{kind} i ON (i.run_id,i.item_id)=(l.run_id,x.iid)
                        """, ([r["PDF_SHA256"] for r in group],[r["条目ID"] for r in group])):
                            found[sha,iid] = run,path,state,day
                    if len(found) != len(chunk):
                        raise ValueError("Missing or duplicated original item identity")
                    for row in chunk:
                        sha,iid,prev,kind = (row[key] for key in ("PDF_SHA256","条目ID","最新运行","类型"))
                        if (sha,iid) in reopened:
                            raise ValueError("Reopened item already exists in prior cumulative baseline")
                        run,path,state,day = found[sha,iid]
                        if not row["报告日期"] and day:
                            restored_dates.append({"pdf_sha256":sha,"item_id":iid,"catalog_date":day})
                            row["报告日期"] = day
                        old_status = row["最终状态"]
                        removal = claim = None
                        if run != prev:
                            if (prev,run) not in successors:
                                successors[prev,run] = _descendant(path,sha,run,prev)
                            claims, removals, revision_rules = successors[prev,run]
                            claim, removal = claims.get((kind,iid)), removals.get((kind,iid))
                            if (claim or {}).get("review_status") != state:
                                raise ValueError("Latest bundle and current database disagree")
                            row["最新运行"] = run
                        normalized = statuses.get(state)
                        if state is None:
                            normalized = removal.get("outcome", "excluded") if removal else (
                                old_status if old_status in ("excluded", "duplicate") else None)
                        if normalized is None:
                            raise ValueError(f"Unexpected official status {state} for {iid}")
                        note = updates.pop((sha,iid),None)
                        if note:
                            if note["parent_run"] != prev or note["outcome"] != normalized:
                                raise ValueError("Targeted item disposition conflicts with the live readback")
                            if normalized == "unresolved":
                                blockers = list(dict.fromkeys(step["blocked"] for step in note["steps"] if step.get("blocked")))
                                if not blockers:
                                    raise ValueError("Targeted pending item lacks a source blocker")
                                row["待处理原因"] = " | ".join(blockers)
                        partial_rule = revision_rules.get((kind, iid)) if run != prev and normalized == "unresolved" else None
                        if partial_rule:
                            if not claim or not claim.get("diagnostics"):
                                raise ValueError("Pending field correction lacks its current blockers")
                            stored = pg.execute(f"SELECT diagnostics,evidence FROM digest_v2_{kind} WHERE run_id=%s AND item_id=%s",
                                                (run, iid)).fetchone()
                            if stored != (claim["diagnostics"], sanitize_pg_value(claim["evidence"])):
                                raise ValueError("Partial field correction differs between the archive and current row")
                            evidence = claim["evidence"]
                            row.update({"处置规则":partial_rule, "待处理原因":" | ".join(claim["diagnostics"]),
                                        "证据页":evidence["page_number"], "证据块":" | ".join(evidence["block_ids"]),
                                        "证据坐标":json.dumps(evidence["bboxes"]), "证据文字":evidence["matched_text"]})
                            partial[kind, partial_rule] += 1
                        if normalized != old_status:
                            if run == prev or old_status != "unresolved":
                                raise ValueError("Unexplained change in a cumulative disposition")
                            if removal and normalized in {"excluded", "duplicate"}:
                                evidence = removal["evidence"]
                                rules = [removal["rule_version"], removal["reason"]]
                                if normalized == "duplicate":
                                    rules.append(removal["canonical_item_id"])
                            elif claim and normalized in ("repaired", "review_required"):
                                evidence = claim["evidence"]
                                stored = pg.execute(f"SELECT evidence FROM digest_v2_{kind} WHERE run_id=%s AND item_id=%s",(run,iid)).fetchone()[0]
                                if stored != sanitize_pg_value(evidence):
                                    raise ValueError("New evidence differs in the archive and live database")
                                if revision_rule := revision_rules.get((kind, iid)):
                                    rules = [revision_rule]
                                else:
                                    repair = claim["code_repairs"][-1]
                                    rules = ([step["rule"] for step in repair.get("steps", []) if step.get("rule")]
                                             or [repair.get("rule_version") or repair["code"]])
                            else:
                                raise ValueError("New outcome lacks a supported archive disposition")
                            if not evidence["bboxes"] or not rules:
                                raise ValueError("New disposition lacks evidence geometry or a rule")
                            row.update({"最终状态":normalized,"处置规则":" | ".join(rules),
                                        "待处理原因":"","证据页":evidence["page_number"],"证据块":" | ".join(evidence["block_ids"]),
                                        "证据坐标":json.dumps(evidence["bboxes"]),"证据文字":evidence["matched_text"]})
                        totals[kind,normalized] += 1
                        years[(row["报告日期"] or "无刊期")[:4],normalized] += 1
                        writer.writerow(row)
                if updates or sum(totals.values()) != old["baseline_items"]:
                    raise ValueError("Cumulative readback lost original items")
                for row in reopened.values():
                    writer.writerow(row)
                    totals[row["类型"],row["最终状态"]] += 1
                    years[(row["报告日期"] or "无刊期")[:4],row["最终状态"]] += 1
            for kind, states in global_status.items():
                if states["needs_code_repair"] != totals[kind,"unresolved"]:
                    raise ValueError("New historical pending items need a separate baseline")
            catalog_years = Counter()
            for kind in ("facts", "views"):
                catalog_years.update(dict(pg.execute(f"""
                    SELECT coalesce(to_char(l.report_date,'YYYY'),'无刊期'), count(*)
                    FROM digest_v2_{kind} c JOIN digest_v2_latest_runs l USING(run_id,pdf_sha256)
                    WHERE c.review_status='needs_code_repair' GROUP BY 1
                """)))
            if catalog_years != {year:n for (year, status),n in years.items() if status == "unresolved"}:
                raise ValueError("Cumulative pending counts per catalog year differ from the latest runs")
            output_path = destination/"history-items.csv.gz"
            os.replace(name,output_path)
        finally:
            name.unlink(missing_ok=True)
    summary = {"as_of":stamp.isoformat(),"latest_reports":latest,"baseline_items":sum(totals.values()),
               "outcomes":[[k,s,n] for (k,s),n in sorted(totals.items())],
               "by_year":[[y,s,n] for (y,s),n in sorted(years.items())],
               "all_latest_statuses":global_status,"checked_new_parent_chains":len(successors),"restored_page_items_checked":reviewed_pages_items,
               "new_partial_corrections_still_unresolved":[[k,r,n] for (k,r),n in sorted(partial.items())],
               "new_reopened_baseline_items": len(reopened_receipts), "restored_catalog_dates":len(restored_dates),
               "reopened_baseline_manifest": relative(reopened_manifest) if reopened_manifest else None,
               "previous":relative(source),"previous_sha256":old["sha256"],"file":output_path.name,"sha256":sha256(output_path)}
    write_json(destination/"dispositions.json",summary)
    if restored_dates:
        write_json(destination/"restored-catalog-dates.json",restored_dates)
    if reopened_manifest:
        write_json(destination/"reopened-baseline.json", {"items": reopened_receipts,
                   "manifest_sha256": sha256(reopened_manifest), "count": len(reopened_receipts)})
    print(json.dumps(summary,ensure_ascii=False),flush=True)


if __name__ == "__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("previous")
    cli.add_argument("destination")
    cli.add_argument("--edition-review")
    cli.add_argument("--reopened-manifest")
    cli.add_argument("--reopened-workers", type=int, default=1)
    args=cli.parse_args()
    reconcile(local_path(args.previous,must_exist=False),local_path(args.destination,must_exist=False),
              edition=local_path(args.edition_review,must_exist=False) if args.edition_review else None,
              reopened_manifest=local_path(args.reopened_manifest) if args.reopened_manifest else None,
              reopened_workers=args.reopened_workers)
