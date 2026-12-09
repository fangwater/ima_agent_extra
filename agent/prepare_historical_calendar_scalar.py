"""Stage native fact field revisions from a read-only snapshot of the latest runs."""

import argparse
from collections import Counter, defaultdict

import psycopg
from psycopg.rows import dict_row

from . import calendar_scalar_fields, coarse_fact_date, named_period_flow, observation_window_fields, printed_percent_return, printed_operating_rate_level, quoted_futures_return, scanned_futures_return
from . import printed_futures_observation_window, printed_quantity_percentage, same_sentence_comparison_replay, weekly_inventory_list
from . import printed_contract_open_interest, printed_daily_lot_comparison, printed_warning_ratio, regional_inventory_delta
from . import printed_previous_session_lots, printed_previous_session_lot_levels, printed_previous_session_price_glyph, printed_previous_session_prices
from .historical_native_fact_revision import plausible, replay, screen_and_project
from . import printed_flat_comparison_level, printed_regional_profit_level, section_session_return, section_symbol_return
from . import printed_receipt_total_level
from .history_claim_readback import columns_match
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256, write_json


def prepare(directory, rule=calendar_scalar_fields, *, reopen=False):
    if reopen and rule not in (observation_window_fields, printed_previous_session_lots,
                               printed_previous_session_lot_levels, printed_previous_session_prices):
        raise ValueError("This rule does not support reopening single-pass rows")
    directory.mkdir(parents=True, exist_ok=False)
    counts, grouped = Counter(), defaultdict(list)
    with psycopg.connect("", row_factory=dict_row) as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        source = db.execute("""
            SELECT current_database() db, current_setting('port') port, inet_server_addr() ip,
                   transaction_timestamp()::text AS captured
        """).fetchone()
        if (source["db"], source["port"], source["ip"]) != ("ima_reports", "5435", None):
            raise ValueError("Expected the dedicated local project socket")
        if rule is printed_previous_session_prices:
            condition = """f.kind='observed' AND f.unit=ANY(%s) AND f.period_text='昨日' AND f.asof IS NOT NULL
                           AND f.evidence->>'source_kind'='ocr_line' AND f.review_status=%s"""
            args = (["元", "%"], "code_validated" if reopen else "needs_code_repair")
        elif reopen and rule is printed_previous_session_lot_levels:
            condition = """f.review_status='code_validated' AND f.review_reason='single_pass_code_validated'
                           AND f.period_text='昨日' AND f.asof IS NOT NULL
                           AND f.unit='手' AND f.measure_type='level'"""
            args = ()
        elif reopen and rule is printed_previous_session_lots:
            condition = """f.review_status='code_validated' AND f.review_reason='single_pass_code_validated'
                           AND f.period_text='昨日' AND f.comparison_basis_text='较前日' AND f.asof IS NOT NULL
                           AND f.unit='手' AND f.measure_type='absolute_change'"""
            args = ()
        elif reopen:
            condition = """f.review_status='code_validated' AND f.review_reason='single_pass_code_validated'
                           AND f.period_text=f.comparison_basis_text AND f.kind='observed'"""
            args = ()
        else:
            condition = "f.review_status='needs_code_repair' AND f.diagnostics ? %s"
            args = (rule.DIAGNOSTIC,)
        for entry in db.execute(f"""
            SELECT f.*, l.products, l.report_date::text AS catalog_day, r.bundle_path
            FROM ima_reports.digest_v2_facts f
            JOIN ima_reports.digest_v2_latest_runs l USING (pdf_sha256,run_id)
            JOIN ima_reports.digest_v2_runs r USING (pdf_sha256,run_id)
            WHERE {condition}
            ORDER BY f.pdf_sha256, f.item_id
        """, args):
            fact = {**entry, "item_type": "fact"} if rule is regional_inventory_delta else entry
            counts["prior_single_pass_candidates" if reopen else "diagnostic_union"] += 1
            if fact["diagnostics"] == [rule.DIAGNOSTIC]:
                counts["single_diagnostic"] += 1
            if rule.plausible(fact):
                counts["lexical_surface"] += 1
                if plausible(rule, fact):
                    counts["scanned_surface" if rule in (scanned_futures_return, printed_daily_lot_comparison, printed_previous_session_lots, printed_previous_session_lot_levels, printed_previous_session_prices) else "native_surface"] += 1
                    grouped[entry["bundle_path"]].append(entry)
    manifest, rejected, approved = [], [], []
    for path, candidates in sorted(grouped.items()):
        archive = read_json(local_path(path))
        by_id = {r["item_id"]: r for r in archive["facts"]}
        parent_run = candidates[0]["run_id"]
        product_scope = candidates[0]["products"]
        selected = []
        for candidate in candidates:
            fact = candidate
            key = fact["item_id"]
            if key not in by_id:
                raise ValueError("Latest fact missing from archived run")
            archived = by_id[key]
            if rule is coarse_fact_date:
                # The database date column cannot represent a year or month.
                # Compare the typed import with SQL and use the immutable raw
                # value for the period proof.
                if candidate["asof"] is not None or not coarse_fact_date.partial_asof(archived):
                    counts["archived_asof_differs_from_stored_period"] += 1
                    rejected.append({"parent_run": parent_run, "item_id": key,
                                     "reason": "asof_is_not_the_printed_year_or_month"})
                    continue
                columns_match(fact, {**archived, "asof": None})
            elif rule in (printed_percent_return, printed_warning_ratio):
                if candidate["value"] is not None or not isinstance(archived.get("value"), str):
                    rejected.append({"parent_run": parent_run, "item_id": key,
                                     "reason": "stored_value_or_archive_does_not_match_invalid_numeric"})
                    continue
                columns_match(fact, {**archived, "value": None})
            else:
                columns_match(fact, archived)
            selected.append(key)
        if not selected:
            continue
        try:
            child, blocked = screen_and_project(rule, path, parent_run, product_scope, selected, reopen=reopen)
        except ValueError as error:
            child, blocked = None, dict.fromkeys(selected, str(error))
        rejected.extend({"parent_run": parent_run, "item_id": key, "reason": why} for key, why in blocked.items())
        if child is None:
            continue
        child_run = compute_run_id(child)
        child_path = directory / "bundles" / child_run / "bundle.json"
        write_json(child_path, child)
        replay(rule, read_json(child_path))
        data = child["revision_projection"]
        changed = set(data["fact_ids"])
        status_counts = Counter(row["review_status"] for row in child["facts"] if row["item_id"] in changed)
        counts.update(status_counts)
        for key, receipt in data["proofs"].items():
            approved.append({"parent_run": parent_run, "item_id": key, "report_date": candidates[0]["catalog_day"],
                             "source_path": archive["pdf_path"], "source_proof": receipt["source_proof"],
                             "status": next(row["review_status"] for row in child["facts"] if row["item_id"] == key)})
        manifest.append({"parent_run": parent_run, "child_run": child_run, "pdf_sha256": child["pdf_sha256"],
                         "bundle_path": relative(child_path), "bundle_sha256": sha256(child_path),
                         "fact_ids": data["fact_ids"], "item_ids": [], "report_date": candidates[0]["catalog_day"]})
    counts.update(staged_runs=len(manifest), staged_facts=sum(len(r["fact_ids"]) for r in manifest),
                  rejected=len(rejected))
    write_json(directory / "screening.json", {"source": source, "counts": dict(counts), "rejected": rejected,
                                             "proofs": approved})
    write_json(directory / "manifest.json", {"pending_only": not reopen, "runs": manifest})
    print(dict(counts), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, help="New directory inside the project root")
    rules = {"calendar-scalar": calendar_scalar_fields, "observation-window": observation_window_fields,
             "coarse-date": coarse_fact_date, "percent-return": printed_percent_return,
             "quoted-futures-return": quoted_futures_return, "scanned-futures-return": scanned_futures_return,
             "section-session-return": section_session_return,
             "section-symbol-return": section_symbol_return,
             "printed-flat-comparison-level": printed_flat_comparison_level,
             "printed-regional-profit-level": printed_regional_profit_level,
             "printed-receipt-total-level": printed_receipt_total_level,
             "operating-rate-level": printed_operating_rate_level, "weekly-production": named_period_flow, "same-sentence-comparison": same_sentence_comparison_replay,
             "futures-observation-window": printed_futures_observation_window, "weekly-inventory-list": weekly_inventory_list,
             "quantity-percentage": printed_quantity_percentage,
             "contract-open-interest": printed_contract_open_interest,
             "previous-session-lots": printed_previous_session_lots,
             "previous-session-prices": printed_previous_session_prices,
             "previous-session-price-glyph": printed_previous_session_price_glyph,
             "previous-session-lot-levels": printed_previous_session_lot_levels,
             "daily-lot-comparison": printed_daily_lot_comparison,
             "warning-ratio": printed_warning_ratio,
             "regional-inventory-endpoints": regional_inventory_delta}
    parser.add_argument("--rule", choices=rules, default="calendar-scalar")
    parser.add_argument("--reopen-single-pass", action="store_true",
                        help="Recheck matching previously machine-validated observations against their original request")
    args = parser.parse_args()
    prepare(local_path(args.out, must_exist=False), rules[args.rule], reopen=args.reopen_single_pass)


if __name__ == "__main__":
    main()
