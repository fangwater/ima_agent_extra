"""Preview and publish evidence-bound derived labels without editing extracted assertions."""

import argparse
import json
import os
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from .luna_digest_v2_scale_sync import (
    _recompute_product_day_bucket,
    _refresh_product_stance_deltas,
)
from .cached_view_evidence import load_cached_view_pages, bind_unique_cached_view_quote
from .luna_digest_v2_store import compute_run_id
from .paths import ROOT, local_path, read_json, sha256
from .price_implication import (
    BALANCED_WATCH_VERSION, CONTRACT_OUTLOOK_VERSION, balanced_watch_implication, contract_price_implication,
    _derived_price_implication_v1,
)


_CONTRACT_INPUTS = ("run_id", "item_id", "pdf_sha256", "page_number", "quote", "statement", "evidence",
                    "attribution_kind", "stance_type", "topic_slot", "target_product", "contract",
                    "subject", "strategy_action", "condition_text", "price_implication", "direction", "price_direction", "review_status")


def source_proof(conn, view, rule):
    from .recover_pending_views import _route_for

    current = conn.execute("""
        SELECT b.bundle_path,b.pdf_path FROM ima_reports.digest_v2_runs b
        JOIN ima_reports.digest_v2_latest_runs lr USING(run_id) WHERE b.run_id=%s
    """, (view["run_id"],)).fetchone()
    if not current:
        return None
    path = local_path(current["bundle_path"])
    source = read_json(path)
    if (compute_run_id(source) != view["run_id"] or source["pdf_sha256"] != view["pdf_sha256"]
            or sha256(local_path(current["pdf_path"])) != view["pdf_sha256"]):
        raise ValueError("Price outlook archive or source PDF differs")
    item = next((v for v in source["views"] if v["item_id"] == view["item_id"]), {})
    if any(item.get(k) != view.get(k) for k in _CONTRACT_INPUTS if k not in ("run_id","pdf_sha256")):
        return None
    pages = load_cached_view_pages(_route_for(path, source), view["pdf_sha256"], page_numbers={view["page_number"]})
    page = pages.get(view["page_number"])
    binding = bind_unique_cached_view_quote(view["quote"], page) if page else None
    if not binding or any(binding.get(k) != view["evidence"].get(k) for k in ("page_number","block_ids","bboxes")):
        return None
    return {"rule": rule, "bundle_sha256": sha256(path), "source": binding["cached_source"]}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    mode = cli.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preview", type=Path)
    mode.add_argument("--apply", type=Path)
    rules = cli.add_mutually_exclusive_group()
    rules.add_argument("--contract-outlooks", action="store_true", help="Only versioned dated contract forecasts")
    rules.add_argument("--balanced-watch", action="store_true", help="Only source-bound final two-sided assessments")
    args = cli.parse_args()
    os.environ.setdefault("PGSERVICEFILE", str(ROOT / "postgresql/pg_service.conf"))
    os.environ.setdefault("PGSERVICE", "ima_reports")
    path = local_path(args.preview or args.apply, must_exist=bool(args.apply))
    rule = CONTRACT_OUTLOOK_VERSION if args.contract_outlooks else BALANCED_WATCH_VERSION if args.balanced_watch else None
    decide = {CONTRACT_OUTLOOK_VERSION: contract_price_implication, BALANCED_WATCH_VERSION: balanced_watch_implication,
              None: _derived_price_implication_v1}[rule]
    with psycopg.connect("", row_factory=dict_row) as conn:
        if args.preview:
            count = 0
            with (
                conn.cursor("price_candidates") as cur,
                path.open("x", encoding="utf-8") as out,
            ):
                if rule:
                    screen = ("v.quote LIKE '%大概率%' AND v.price_implication='unknown'" if args.contract_outlooks
                              else "v.quote LIKE '%多空%' AND v.quote ~ '观望|多看少动' AND v.price_implication IN ('unknown','range')")
                    cur.execute(f"""SELECT {','.join('v.' + k for k in _CONTRACT_INPUTS)}
                        FROM ima_reports.digest_v2_views v JOIN ima_reports.digest_v2_latest_runs lr USING(run_id)
                        WHERE v.review_status IN ('code_validated','verified') AND v.topic_slot='price'
                        AND v.derived_implication_v1 IS NULL AND v.attribution_kind='author' AND {screen}""")
                else:
                    cur.execute("""SELECT run_id,item_id,pdf_sha256,page_number,quote,statement,evidence,stance_type,
                    topic_slot,target_product,condition_text,price_implication,direction,price_direction,review_status
                    FROM ima_reports.digest_v2_views WHERE stance_type IN ('price_outlook','fundamental_driver','trading_strategy')
                    AND price_implication IN ('unknown','range') AND derived_implication_v1 IS NULL
                    AND condition_text IS NULL AND review_status IN ('verified','code_validated')
                    AND quote ~ '(震荡|多空|涨跌两难)'""")
                for row in cur:
                    result = decide(row)
                    if result:
                        if rule:
                            row["contract_proof"] = source_proof(conn, row, rule)
                            if not row["contract_proof"]:
                                continue
                        out.write(
                            json.dumps(dict(row, derived=result), ensure_ascii=False)
                            + "\n"
                        )
                        count += 1
            print(f"proposed={count}")
            return
        affected = set()
        count = 0
        with path.open(encoding="utf-8") as src:
            conn.execute(
                "SELECT pg_advisory_xact_lock(hashtext('ima_reports.digest_v2.scale_rebuild'))"
            )
            for line in src:
                proposal = json.loads(line)
                proof = proposal.pop("contract_proof", None)
                if (proof or {}).get("rule") != rule:
                    raise ValueError("Preview uses a different price rule")
                key = (proposal["run_id"], proposal["item_id"])
                v = conn.execute(
                    "SELECT * FROM ima_reports.digest_v2_views WHERE (run_id,item_id)=(%s,%s) FOR UPDATE",
                    key,
                ).fetchone()
                if not v or any(
                    v[k] != val for k, val in proposal.items() if k != "derived"
                ):
                    raise ValueError(f"Preview stale for {key}")
                if proof and source_proof(conn, v, rule) != proof:
                    raise ValueError(f"Price evidence changed for {key}")
                label = decide(v)
                if not label or label != proposal["derived"]:
                    raise ValueError(f"Rule changed for {key}")
                if label == v["derived_implication_v1"]:
                    continue
                if proof and v["derived_implication_v1"] is not None:
                    raise ValueError(f"Existing derived price decision for {key}")
                conn.execute(
                    """UPDATE ima_reports.digest_v2_views SET derived_implication_v1=%s
                    WHERE (run_id,item_id)=(%s,%s)""",
                    (label, *key),
                )
                days = conn.execute(
                    """SELECT product,report_date FROM ima_reports.digest_v2_run_product_days
                    WHERE run_id=%s AND (%s::text IS NULL OR product=%s)""",
                    (key[0], v["target_product"] if proof else None, v["target_product"]),
                ).fetchall()
                affected.update((d["product"], d["report_date"]) for d in days)
                count += 1
        for prod, day in sorted(affected):
            conn.execute("UPDATE ima_reports.digest_v2_pending_days SET generation=pg_current_xact_id() "
                         "WHERE report_date=%s", (day,))
            _recompute_product_day_bucket(conn, prod, day)
        for prod in sorted({prod for prod, _ in affected}):
            _refresh_product_stance_deltas(conn, prod)
        print(f"updated={count} product_days={len(affected)}")


if __name__ == "__main__":
    main()
