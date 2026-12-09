"""Prove queue-only date aliases while preserving before/after effective-day coverage."""
from argparse import ArgumentParser

import psycopg
from psycopg.rows import dict_row

from agent.paths import local_path, read_json, sha256, write_json
from scripts.verify_view_hold_downloads import read_current_daily


def reconcile(release):
    before_path = release / "daily-source-scope-before.json"
    after_path = release / "daily-source-scope-after.json"
    before, after = (read_json(path) for path in (before_path, after_path))
    if after["before_sha256"] != sha256(before_path) or before["dates"] != after["dates"]:
        raise ValueError("Effective dates differ from the pinned before scope")
    if after["selected_source_items_by_scope"]["verified"]:
        raise ValueError("Reopened IDs remain in verified-only analytics")
    effective = set(after["dates"])
    queue = read_json(release / "queued-source-dates.json")
    dates = set(queue["distinct_dates"])
    if not effective <= dates:
        raise ValueError("Effective dates missing from the refresh queue")
    aliases = dates - effective
    prior = read_json(release / "prior-affected-events.json")
    if any(row["key"][3] in aliases for row in prior["rows_by_key"]):
        raise ValueError("Queue-only alias contained a previous affected event")
    by_report = queue["source_dates_by_report"]
    alias_reports = {pdf: sorted(aliases.intersection(days)) for pdf, days in by_report.items()
                     if aliases.intersection(days)}
    if set().union(*map(set, alias_reports.values())) != aliases:
        raise ValueError("Date alias missing from report refresh provenance")
    with psycopg.connect("", row_factory=dict_row) as db:
        db.execute("set transaction isolation level repeatable read read only")
        identity = db.execute(
            "select current_database() as name,current_setting('port') as port,inet_server_addr() as address"
        ).fetchone()
        if identity != {"name": "ima_reports", "port": "5435", "address": None}:
            raise ValueError("Expected project PostgreSQL Unix socket")
        effective_pairs = db.execute(
            """SELECT DISTINCT report_date FROM ima_reports.digest_v2_run_product_days
               WHERE pdf_sha256=ANY(%s) AND report_date=ANY(%s)""",
            (list(by_report), sorted(aliases)),
        ).fetchall()
        if effective_pairs:
            raise ValueError("Queue-only alias has an affected terminal product-day")
        report_days = {}
        for row in db.execute(
            """SELECT l.pdf_sha256,l.report_date::text AS digest_date,i.publish_date AS identity_date,
                      ARRAY(SELECT DISTINCT p.report_date::text FROM ima_reports.reports p
                            WHERE p.sha256=l.pdf_sha256 AND p.report_date IS NOT NULL
                            ORDER BY 1) AS catalog_dates
               FROM ima_reports.digest_v2_latest_runs l
               LEFT JOIN ima_reports.digest_v2_report_identities i USING(pdf_sha256)
               WHERE l.pdf_sha256=ANY(%s)""", (list(alias_reports),)
        ):
            report_days[row["pdf_sha256"]] = {key: value for key, value in row.items() if key != "pdf_sha256"}
    if alias_reports.keys() != report_days.keys():
        raise ValueError("Date alias missing its production report")
    for pdf, days in alias_reports.items():
        row = report_days[pdf]
        if not set(days) <= ({row["digest_date"], row["identity_date"]} | set(row["catalog_dates"])):
            raise ValueError("Date alias has no independent production provenance")
    extra = read_current_daily(aliases) if aliases else dict.fromkeys(after["direct_recomputations"], 0)
    checked = after["direct_recomputations"]
    combined = {key: checked[key] + extra[key] for key in checked}
    if combined["dates"] != len(dates):
        raise ValueError("Daily source recomputations do not cover the refresh queue")
    result = {"dates": sorted(dates), "effective_dates": sorted(effective), "result": combined,
              "alias_dates": sorted(aliases), "alias_source_recomputations": extra,
              "alias_reports": {pdf: {"queued_aliases": days, **report_days[pdf]} for pdf, days in alias_reports.items()},
              "before_sha256": sha256(before_path), "after_sha256": sha256(after_path)}
    write_json(release / "daily-source-recomputations.json", result)
    print(combined, extra, alias_reports, flush=True)


if __name__ == "__main__":
    cli = ArgumentParser(description=__doc__)
    cli.add_argument("release", type=lambda path: local_path(path, must_exist=False))
    reconcile(cli.parse_args().release)
