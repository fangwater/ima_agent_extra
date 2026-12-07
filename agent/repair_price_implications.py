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
from .paths import ROOT, local_path
from .price_implication import derived_price_implication


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    mode = cli.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preview", type=Path)
    mode.add_argument("--apply", type=Path)
    args = cli.parse_args()
    os.environ.setdefault("PGSERVICEFILE", str(ROOT / "postgresql/pg_service.conf"))
    os.environ.setdefault("PGSERVICE", "ima_reports")
    path = local_path(args.preview or args.apply, must_exist=bool(args.apply))
    with psycopg.connect("", row_factory=dict_row) as conn:
        if args.preview:
            count = 0
            with (
                conn.cursor("price_candidates") as cur,
                path.open("x", encoding="utf-8") as out,
            ):
                cur.execute("""SELECT run_id,item_id,pdf_sha256,page_number,quote,statement,evidence,stance_type,
                    topic_slot,target_product,condition_text,price_implication,direction,price_direction,review_status
                    FROM ima_reports.digest_v2_views WHERE stance_type IN ('price_outlook','fundamental_driver','trading_strategy')
                    AND price_implication IN ('unknown','range') AND derived_implication_v1 IS NULL
                    AND condition_text IS NULL AND review_status IN ('verified','code_validated')
                    AND quote ~ '(震荡|多空|涨跌两难)'""")
                for row in cur:
                    result = derived_price_implication(row)
                    if result:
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
                key = (proposal["run_id"], proposal["item_id"])
                v = conn.execute(
                    "SELECT * FROM ima_reports.digest_v2_views WHERE (run_id,item_id)=(%s,%s) FOR UPDATE",
                    key,
                ).fetchone()
                if not v or any(
                    v[k] != val for k, val in proposal.items() if k != "derived"
                ):
                    raise ValueError(f"Preview stale for {key}")
                label = derived_price_implication(v)
                if not label or label != proposal["derived"]:
                    raise ValueError(f"Rule changed for {key}")
                if label == v["derived_implication_v1"]:
                    continue
                conn.execute(
                    """UPDATE ima_reports.digest_v2_views SET derived_implication_v1=%s
                    WHERE (run_id,item_id)=(%s,%s)""",
                    (label, *key),
                )
                days = conn.execute(
                    """SELECT product,report_date FROM ima_reports.digest_v2_run_product_days
                    WHERE run_id=%s""",
                    (key[0],),
                ).fetchall()
                affected.update((d["product"], d["report_date"]) for d in days)
                count += 1
        for prod, day in sorted(affected):
            _recompute_product_day_bucket(conn, prod, day)
        for prod in sorted({prod for prod, _ in affected}):
            _refresh_product_stance_deltas(conn, prod)
        print(f"updated={count} product_days={len(affected)}")


if __name__ == "__main__":
    main()
