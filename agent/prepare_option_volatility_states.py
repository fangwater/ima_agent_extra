"""Freeze source-proved state observations from the option volatility reference census."""
import argparse
from collections import Counter, defaultdict

import psycopg
from psycopg.rows import dict_row

from . import named_option_volatility_state, option_volatility_state
from .historical_native_fact_revision import replay, screen_and_project
from .history_claim_readback import columns_match
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256, write_json
from .scanned_basis_prepared import archive_scanned_basis_prepared


def prepare(census_path, output, *, named_metrics=False):
    rule = named_option_volatility_state if named_metrics else option_volatility_state
    census = read_json(census_path)
    groups = defaultdict(list)
    for entry in census["rows"]:
        if (entry["source_proof"] and (named_metrics or entry["state_scalar"]) and entry.get("original_extraction")
                and entry["review_status"] in {"needs_code_repair", "code_validated"}):
            groups[entry["pdf_sha256"]].append(entry)
    output.mkdir(parents=True, exist_ok=False)
    manifest, rejected, states = [], {}, Counter()
    candidates = 0
    with psycopg.connect("", row_factory=dict_row) as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        source = db.execute("""SELECT current_database() db, current_setting('port') port,
                                     inet_server_addr() addr, transaction_timestamp()::text captured""").fetchone()
        if (source["db"], source["port"], source["addr"]) != ("ima_reports", "5435", None):
            raise ValueError("Expected the local reports database")
        for digest, rows in sorted(groups.items()):
            live = db.execute("""SELECT l.run_id,l.products,l.report_date::text AS report_day,r.bundle_path
                                 FROM ima_reports.digest_v2_latest_runs l JOIN ima_reports.digest_v2_runs r USING(run_id,pdf_sha256)
                                 WHERE l.pdf_sha256=%s""", (digest,)).fetchone()
            if not live or any((r["run_id"], r["bundle"]) != (live["run_id"], live["bundle_path"]) for r in rows):
                raise ValueError(f"Volatility census superseded for {digest}")
            path = local_path(live["bundle_path"])
            parent = read_json(path)
            archived = {f["item_id"]: f for f in parent["facts"]}
            if named_metrics:
                rows = [r for r in rows if rule.plausible(archived[r["item_id"]])]
                if not rows:
                    continue
            ids = [r["item_id"] for r in rows]
            candidates += len(ids)
            facts = db.execute("""SELECT * FROM ima_reports.digest_v2_facts WHERE run_id=%s AND item_id=ANY(%s)""",
                               (live["run_id"], ids)).fetchall()
            if len(facts) != len(ids):
                raise ValueError(f"Selected facts missing for {digest}")
            for fact in facts:
                columns_match(fact, archived[fact["item_id"]])
            refs = {(r["source_proof"]["prepared_path"],r["source_proof"]["prepared_sha256"]) for r in rows}
            if len(refs) != 1:
                rejected.update(dict.fromkeys(ids, "multiple_ocr_sources_in_report"))
                continue
            name, checksum = refs.pop()
            prepared_path = local_path(name)
            ref = archive_scanned_basis_prepared(read_json(prepared_path), prepared_path)
            if not ref or ref["sha256"] != checksum or ref["pdf_sha256"] != digest:
                raise ValueError(f"Frozen OCR source differs for {digest}")
            prior_run = live["run_id"]
            # When pending and formerly admitted items share a report, each origin retains its own transition.
            for status in ("needs_code_repair", "code_validated"):
                selected = [r["item_id"] for r in rows if r["review_status"] == status]
                if not selected:
                    continue
                child, blocked = screen_and_project(rule, path, prior_run, live["products"], selected,
                                                    reopen=status == "code_validated", prepared_ref=ref)
                rejected.update(blocked)
                if child is None:
                    continue
                meta = child["revision_projection"]
                for e in rows:
                    iid = e["item_id"]
                    if iid not in meta["proofs"]:
                        continue
                    expected = e["source_proof"]
                    saved = meta["proofs"][iid]
                    if (saved["source_proof"]["option_reference"] != {k:v for k,v in expected.items()
                            if k not in {"prepared_sha256", "prepared_path"}}
                            or saved["original_extraction"] != e["original_extraction"]):
                        raise ValueError("Volatility census and immutable original proof differ")
                run = compute_run_id(child)
                path = output / "bundles" / run / "bundle.json"
                write_json(path, child)
                replay(rule, read_json(path))
                manifest.append({"pdf_sha256": digest, "child_run": run, "parent_run": prior_run,
                                 "bundle_path": relative(path), "bundle_sha256": sha256(path),
                                 "report_date": live["report_day"], "fact_ids": meta["fact_ids"], "item_ids": []})
                states.update(f["review_status"] for f in child["facts"] if f["item_id"] in meta["fact_ids"])
                prior_run = run
    write_json(output / "screening.json", {"source": source, "census_sha256": sha256(census_path),
               "candidates": candidates, "states": dict(states), "rejected": rejected})
    write_json(output / "manifest.json", {"runs": manifest})
    print(len(manifest), dict(states), Counter(rejected.values()), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("census")
    parser.add_argument("output")
    parser.add_argument("--named-metrics", action="store_true")
    args = parser.parse_args()
    prepare(local_path(args.census), local_path(args.output, must_exist=False), named_metrics=args.named_metrics)
