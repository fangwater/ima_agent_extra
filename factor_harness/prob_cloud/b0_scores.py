"""Companion cache for the B0 baseline: exporter `view_score` per (run_id, item_id, symbol).

Kept separate from the locked `events_v1.parquet` so the locked event cache is untouched.
Semantics are the production exporter's (`transform_db_row`), incl. strong/long/short -> +/-2.
"""
from __future__ import annotations

import os

import pandas as pd

from .events import (
    CORPUS_MAX_DATE, CORPUS_MIN_DATE, DATA_DIR, PG_SERVICE_FILE, _extraction_sql, _load_exporter,
)

B0_PARQUET = DATA_DIR / "b0_view_scores_v1.parquet"


def extract_b0_scores(*, force: bool = False) -> pd.DataFrame:
    if B0_PARQUET.exists() and not force:
        return pd.read_parquet(B0_PARQUET)
    import psycopg
    from psycopg.rows import dict_row

    exporter = _load_exporter()
    os.environ.setdefault("PGSERVICEFILE", str(PG_SERVICE_FILE))
    rows = []
    with psycopg.connect(service="ima_reports", row_factory=dict_row) as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        with conn.cursor(name="prob_cloud_b0") as cur:
            cur.itersize = 20000
            cur.execute(_extraction_sql(exporter), {"lo": CORPUS_MIN_DATE, "hi": CORPUS_MAX_DATE})
            for raw in cur:
                for r in exporter.transform_db_row(raw):
                    if r["view_score"] is None:
                        continue
                    rows.append((raw["run_id"], raw["item_id"], str(r["product_code"]).upper(),
                                 float(r["view_score"]), r["strategy_action"]))
    df = pd.DataFrame(rows, columns=["run_id", "item_id", "symbol", "view_score", "strategy_action"])
    df.to_parquet(B0_PARQUET, index=False)
    return df


if __name__ == "__main__":  # pragma: no cover
    d = extract_b0_scores(force=True)
    print(len(d), d["view_score"].value_counts().to_dict())
