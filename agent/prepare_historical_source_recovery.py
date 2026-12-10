"""Screen the latest runs and stage source-proved revisions for the historical publisher."""

import argparse
from collections import Counter, defaultdict
import json

import psycopg
from psycopg.rows import dict_row

from . import basis_forecast_fields, market_side_attribution, printed_pulp_quotes, spread_evidence_recovery
from .contract_outlook_grid import short_term_surface, surface as contract_outlook_surface
from .historical_contract_outlook_revision import MORNING_VERSION, SIGNED_VERSION, project_contract_outlook
from .signed_period_rating import candidate as signed_period_candidate
from .morning_outlook_rows import surface as morning_surface
from .historical_paired_risk_revision import project_paired_risk_revisions
from .paired_risk_scope import surface as paired_risk_surface
from .historical_market_side_revision import project_market_side_revisions
from .historical_physical_driver_revision import project_physical_driver_revisions
from .historical_product_sentiment_revision import project_product_sentiment_revisions
from .historical_pulp_range_revision import project_ranges
from .historical_revision_projection import replay_projection
from .historical_scanned_basis_revision import project_scanned_basis_revisions
from .historical_spread_evidence_revision import project_spread_revisions
from .history_claim_readback import columns_match
from .luna_digest_v2_store import compute_run_id
from .paths import ROOT, local_path, read_json, relative, sha256, write_json
from .physical_driver_price_fields import surface as physical_driver_surface
from .price_read_protection import PHYSICAL_ONLY, PRODUCT_CONFLICT, UNPROVEN
from .product_sentiment_list_scope import surface as product_sentiment_surface


RULES = {
    "pulp_ranges": ("facts", printed_pulp_quotes.DIAGNOSTIC),
    "spread_legs": ("views", spread_evidence_recovery.DIAGNOSTIC),
    "scanned_basis": ("views", UNPROVEN),
    "market_side": ("views", None),
    "physical_driver_price": ("views", None),
    "product_sentiment": ("views", PRODUCT_CONFLICT),
    "paired_risk": ("views", PRODUCT_CONFLICT),
    "contract_outlook": ("views", PRODUCT_CONFLICT),
    "morning_outlook": ("views", PRODUCT_CONFLICT),
    "conditional_input_demand": ("views", None),
    "printed_energy_detail": ("views", None),
    "printed_calendar_spread": ("views", UNPROVEN),
    "printed_outlook_logic": ("views", None),
    "signed_period_rating": ("views", "invalid_contract_format"),
    "dated_inventory_summary": ("views", "supply_inventory_polarity_contradiction"),
    "printed_inventory_verdict": ("views", "supply_inventory_polarity_contradiction"),
    "numbered_inventory_block": ("views", "supply_inventory_polarity_contradiction"),
}


def _candidate(rule, row):
    if rule == "printed_calendar_spread":
        from .printed_calendar_spread import surface

        return bool(surface(row))
    if rule == "printed_energy_detail":
        from .printed_energy_detail import candidate
        return candidate(row)
    if rule == "conditional_input_demand":
        from .conditional_input_projection import candidate
        return candidate(row, price_labels=True)
    if rule == "printed_outlook_logic":
        from .printed_outlook_logic import candidate
        return candidate(row)
    if rule in {"printed_inventory_verdict", "numbered_inventory_block", "dated_inventory_summary"}:
        from .printed_inventory_verdict import candidate
        return candidate(row)
    if rule == "signed_period_rating":
        return signed_period_candidate(row)
    if rule == "morning_outlook":
        return morning_surface(row)
    if rule == "paired_risk":
        return paired_risk_surface(row)
    if rule == "contract_outlook":
        return contract_outlook_surface(row) or short_term_surface(row)
    if rule == "product_sentiment":
        return product_sentiment_surface(row)
    if rule == "market_side":
        return market_side_attribution.surface(row)
    if rule == "pulp_ranges":
        return printed_pulp_quotes.eligible(row)
    if rule == "spread_legs":
        return (row["diagnostics"] == [spread_evidence_recovery.DIAGNOSTIC]
                and spread_evidence_recovery.has_spread_form(row.get("quote")))
    return ((row.get("evidence") or {}).get("source_kind") in {"ocr_line", "ocr_adjacent_lines", "ocr_column_lines"}
            and basis_forecast_fields.surface(row))


def _capture(rule):
    kind, diagnostic = RULES[rule]
    predicate, argument = "c.diagnostics @> %s::jsonb", json.dumps([diagnostic])
    statuses = ["needs_code_repair"]
    if rule == "printed_energy_detail":
        statuses.append("code_validated")
        predicate = """%s = ANY(l.publishers) AND c.page_number > 1 AND c.topic_slot IN ('risk','price')
                       AND c.evidence->>'source_kind' IN ('native_block','native_adjacent_blocks')
                       AND (l.title LIKE '%%能化%%' OR l.title LIKE '%%能源化工%%')"""
        argument = "中辉期货"
    elif rule in {"printed_inventory_verdict", "numbered_inventory_block", "dated_inventory_summary"}:
        predicate += " AND c.topic_slot='inventory' AND c.quote ~ '(偏多|偏空)[。；;！![:space:]]*$'"
    elif rule == "conditional_input_demand":
        predicate = "c.diagnostics @> %s::jsonb AND c.topic_slot='demand' AND c.quote ~ '(调整|优化)配方.{0,8}(增|减).{0,12}用量'"
        argument = json.dumps([UNPROVEN])
    elif rule == "printed_outlook_logic":
        from .contract_outlook_grid import UNPROVED_STATEMENT, UNPROVED_TAGS
        predicate = "c.diagnostics ?| %s AND c.evidence->>'source_kind'='native_outlook_table'"
        argument = [UNPROVED_STATEMENT, UNPROVED_TAGS]
    elif rule == "printed_calendar_spread":
        predicate += " AND c.topic_slot='basis_spread' AND c.quote ~ '(月差|跨期价差|跨月价差)'"
    elif rule == "scanned_basis":
        predicate += " AND c.topic_slot='basis_spread'"
    elif rule == "paired_risk":
        predicate += """ AND l.report_date >= DATE '2025-01-01' AND l.report_date < DATE '2027-01-01'
                             AND c.stance_type='risk_watch' AND c.topic_slot='risk'
                             AND c.evidence->>'source_kind'='native_block'
                             AND c.evidence->>'matched_text' ~ '上行风险[:：].*下行风险[:：]'"""
    elif rule == "product_sentiment":
        predicate += """ AND regexp_replace(c.evidence->>'matched_text','[[:space:]]','','g')
                              ~ '利[多空][:：]'"""
    elif rule == "morning_outlook":
        predicate += """ AND l.report_date >= DATE '2025-01-01' AND l.report_date < DATE '2026-01-01'
                             AND c.topic_slot='price' AND c.stance_type='price_outlook'
                             AND c.evidence->>'source_kind'='native_block'
                             AND char_length(regexp_replace(c.quote,'[[:space:]]','','g')) <= 4"""
    elif rule == "contract_outlook":
        predicate += """ AND c.topic_slot='price' AND c.stance_type='price_outlook'
                             AND char_length(regexp_replace(c.quote,'[[:space:]]','','g')) <= 9"""
    elif rule == "market_side":
        predicate = "regexp_replace(c.quote,'[[:space:]]','','g') ~ %s"
        argument = market_side_attribution.ROLE_PATTERN
    elif rule == "physical_driver_price":
        predicate = """c.diagnostics ?| %s AND c.topic_slot IN ('supply','demand','inventory','cost_profit')
            AND c.price_implication IN ('bullish','bearish')
            AND c.evidence->>'source_kind' IN ('native_block','native_adjacent_blocks','native_multi_blocks')"""
        argument = [UNPROVEN, PHYSICAL_ONLY]
    counts = Counter()
    grouped = defaultdict(list)
    with psycopg.connect("", row_factory=dict_row) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        state = conn.execute("""SELECT current_database() db, current_setting('port') port,
                                       inet_server_addr() ip, transaction_timestamp()::text captured""").fetchone()
        if (state["db"], state["port"], state["ip"]) != ("ima_reports", "5435", None):
            raise ValueError("Expected the dedicated project database socket")
        with conn.cursor(name="source_recovery") as cursor:
            cursor.execute(f"""
                SELECT c.*, l.products, l.report_date::text AS catalog_day, r.bundle_path
                FROM ima_reports.digest_v2_{kind} c
                JOIN ima_reports.digest_v2_latest_runs l USING (run_id,pdf_sha256)
                JOIN ima_reports.digest_v2_runs r USING (run_id,pdf_sha256)
                WHERE c.review_status=ANY(%s) AND {predicate}
                ORDER BY c.run_id,c.item_id
            """, (statuses, argument))
            for row in cursor:
                counts["matched_source_filter"] += 1
                if rule == "physical_driver_price":
                    result, proof = physical_driver_surface(row)
                    counts["surface:" + result] += 1
                    matches = bool(proof)
                else:
                    matches = _candidate(rule, row)
                if matches:
                    grouped[row["run_id"]].append(row)
                    counts["matching_field_form"] += 1
    return state, counts, grouped


def _project(rule, report, item_ids):
    args = (report["bundle_path"], report["run_id"], report["products"], item_ids)
    day = report["catalog_day"]
    if rule == "conditional_input_demand":
        from .historical_conditional_input_demand import project
        child, rejected = project(report["bundle_path"], report["run_id"], item_ids, day, price_labels=True)
        if rejected:
            raise ValueError(", ".join(sorted(set(rejected.values()))))
        return child
    if rule == "printed_outlook_logic":
        from .historical_printed_outlook_logic import project
        child, rejected = project(report["bundle_path"], report["run_id"], item_ids, day)
        if rejected:
            raise ValueError(", ".join(sorted(set(rejected.values()))))
        return child
    if rule == "dated_inventory_summary":
        from .historical_dated_inventory_summary import project

        child, rejected = project(report["bundle_path"], report["run_id"], item_ids, day, allow_friday=True)
        if rejected:
            raise ValueError(", ".join(sorted(set(rejected.values()))))
        return child
    if rule in {"printed_inventory_verdict", "numbered_inventory_block"}:
        from .historical_printed_inventory_verdict import project
        child, rejected = project(report["bundle_path"], report["run_id"], item_ids, day,
                                  block_layout=rule == "numbered_inventory_block")
        if rejected:
            raise ValueError(", ".join(sorted(set(rejected.values()))))
        return child
    if rule == "signed_period_rating":
        return project_contract_outlook(*args, report_date=day, version=SIGNED_VERSION)
    if rule == "morning_outlook":
        return project_contract_outlook(*args, report_date=day, version=MORNING_VERSION)
    if rule == "paired_risk":
        return project_paired_risk_revisions(*args)
    if rule == "physical_driver_price":
        return project_physical_driver_revisions(*args)
    if rule == "product_sentiment":
        return project_product_sentiment_revisions(*args)
    if rule == "contract_outlook":
        return project_contract_outlook(*args, report_date=day)
    if rule == "market_side":
        return project_market_side_revisions(*args)
    if rule == "pulp_ranges":
        return project_ranges(*args, issue_hint=day)
    if rule == "spread_legs":
        return project_spread_revisions(*args, report_date=day)
    candidates = sorted((ROOT / "artifacts" / report["pdf_sha256"] / "parse").glob("*/prepared.json"))
    if len(candidates) != 1:
        raise ValueError("Scanned basis requires an unambiguous original OCR artifact")
    return project_scanned_basis_revisions(*args, candidates[0], report_date=day)


def _supported(rule, report, item_ids, rejected):
    """Check a whole report first, isolating claims only when evidence differs."""
    if rule in {"printed_calendar_spread", "printed_energy_detail"}:
        if rule == "printed_calendar_spread":
            from .historical_calendar_spread import project
        else:
            from .historical_printed_energy_detail import project
        child, reasons = project(report["bundle_path"], report["run_id"], item_ids, report["catalog_day"])
        rejected.extend({"run_id": report["run_id"], "item_id": iid, "reason": reason}
                        for iid, reason in reasons.items())
        return child
    try:
        return _project(rule, report, item_ids)
    except ValueError as error:
        if len(item_ids) == 1:
            rejected.append({"run_id": report["run_id"], "item_id": item_ids[0], "reason": str(error)})
            return None
    mid = len(item_ids) // 2
    accepted = []
    children = []
    field = "fact_ids" if rule == "pulp_ranges" else "item_ids"
    for subset in (item_ids[:mid], item_ids[mid:]):
        child = _supported(rule, report, subset, rejected)
        if child is not None:
            children.append(child)
            accepted.extend(child["revision_projection"][field])
    if len(children) < 2:
        return next(iter(children), None)
    return _project(rule, report, sorted(accepted))


def prepare(rule, directory):
    directory.mkdir(parents=True, exist_ok=False)
    state, counts, grouped = _capture(rule)
    kind, _ = RULES[rule]
    manifest, rejected = [], []
    for run, rows in grouped.items():
        report = rows[0]
        parent = read_json(local_path(report["bundle_path"]))
        if compute_run_id(parent) != run or parent["pdf_sha256"] != report["pdf_sha256"]:
            raise ValueError("Latest run differs from the archived report")
        originals = {r["item_id"]: r for r in parent[kind]}
        for row in rows:
            columns_match(row, originals[row["item_id"]])
        child = _supported(rule, report, [row["item_id"] for row in rows], rejected)
        if child is None:
            continue
        meta = child["revision_projection"]
        child_run = compute_run_id(child)
        path = directory / "bundles" / child_run / "bundle.json"
        write_json(path, child)
        replay_projection(read_json(path))
        manifest.append({"parent_run": run, "child_run": child_run, "pdf_sha256": child["pdf_sha256"],
                         "bundle_path": relative(path), "bundle_sha256": sha256(path),
                         "fact_ids": meta["fact_ids"], "item_ids": meta["item_ids"],
                         "report_date": report["catalog_day"]})
        counts["proved"] += len(meta["fact_ids"]) + len(meta["item_ids"])
        if rule == "physical_driver_price":
            for proof in meta["proofs"].values():
                counts["proof:" + proof["outcome"]] += 1
    screening = directory / "screening.json"
    write_json(screening, {"rule": rule, "source": state, "counts": counts, "rejected": rejected})
    write_json(directory / "manifest.json", {"screening_sha256": sha256(screening), "runs": manifest})
    print(dict(counts), flush=True)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("rule", choices=RULES)
    cli.add_argument("directory", help="New project directory for the immutable screening and manifest")
    args = cli.parse_args()
    prepare(args.rule, local_path(args.directory, must_exist=False))
