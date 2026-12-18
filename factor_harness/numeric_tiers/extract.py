"""Stream view text (read-only), parse anchors/wording, bind to PIT reference price and sigma.

Universe = M3 main-eligible events (`events_v1.parquet`, main_eligible) so both experiments share
the same views. Text parsed: `statement` + structured target/stop/entry fields. `quote` is only
checked for whether it contains digits (audit), never parsed.
"""
from __future__ import annotations

from collections import Counter, defaultdict
import json
import math
import os
from pathlib import Path
import re

import numpy as np
import pandas as pd

from ..prob_cloud.events import (
    CORPUS_MAX_DATE, CORPUS_MIN_DATE, DATA_DIR, PG_SERVICE_FILE, ROOT, extract_events, load_trading_calendar,
)
from .parse import check_magnitude, dedupe, parse_view_text

OUT_PARQUET = DATA_DIR / "numeric_anchors_v1.parquet"
CATALOG = ROOT / "config" / "cn_futures_product_catalog.json"

SQL = """
SELECT v.run_id, v.item_id, v.statement, v.target_zone, v.stop_loss, v.entry_zone, v.contract,
       (v.quote ~ '[0-9]{3,6}') AS quote_has_number
FROM ima_reports.digest_v2_views v
JOIN ima_reports.digest_v2_latest_runs lr ON lr.run_id = v.run_id
LEFT JOIN ima_reports.digest_v2_report_identities id ON id.pdf_sha256 = lr.pdf_sha256
WHERE v.review_status IN ('verified', 'code_validated')
  AND COALESCE(id.publish_date, lr.report_date::text) >= %(lo)s
  AND COALESCE(id.publish_date, lr.report_date::text) <= %(hi)s
"""


def alias_table() -> tuple[dict[str, list[str]], list[str]]:
    cat = json.loads(CATALOG.read_text(encoding="utf-8"))
    names = [p["name"] for p in cat["products"] if not p["code"].startswith("_")]
    aliases: dict[str, list[str]] = defaultdict(list)
    for n in names:
        aliases[n].append(n)
    for syn, target in cat["synonyms"].items():
        for t in str(target).split("/"):
            if t in aliases and len(syn) >= 2:
                aliases[t].append(syn)
    return dict(aliases), names


def reference_prices() -> pd.DataFrame:
    from ..long_horizon_cache import CACHE_PARQUET_PATH

    px = pd.read_parquet(CACHE_PARQUET_PATH, columns=["trading_day", "symbol", "dom_close_1459", "dom_contract"])
    return px


def run_extract(*, force: bool = False) -> pd.DataFrame:
    if OUT_PARQUET.exists() and not force:
        return pd.read_parquet(OUT_PARQUET)
    import psycopg
    from psycopg.rows import dict_row

    from ..prob_cloud.labels import build_labels, load_market_panel

    ev = extract_events()
    ev = ev[ev["main_eligible"]][["run_id", "item_id", "symbol", "product_name", "signal_day", "price_implication"]]
    by_key: dict[tuple[str, str], list[tuple[str, str, str, str]]] = defaultdict(list)
    for r in ev.itertuples(index=False):
        by_key[(r.run_id, r.item_id)].append((r.symbol, r.product_name, r.signal_day, r.price_implication))

    cal = load_trading_calendar()
    days = cal.days
    didx = {d: i for i, d in enumerate(days)}
    px = reference_prices()
    pmap = {(t, s): (c, dc) for t, s, c, dc in px.itertuples(index=False)}
    mkt, _ = load_market_panel()
    lp = build_labels(mkt, days)
    spos = {s: i for i, s in enumerate(lp.symbols)}

    aliases, names = alias_table()
    known_symbols = sorted({s for s in ev["symbol"].unique()})
    others = {n: [a for m, al in aliases.items() if m != n for a in al] for n in set(ev["product_name"]) | set(aliases)}

    os.environ.setdefault("PGSERVICEFILE", str(PG_SERVICE_FILE))
    rows = []
    with psycopg.connect(service="ima_reports", row_factory=dict_row) as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        with conn.cursor(name="numeric_anchor_text") as cur:
            cur.itersize = 20000
            cur.execute(SQL, {"lo": CORPUS_MIN_DATE, "hi": CORPUS_MAX_DATE})
            for raw in cur:
                targets = by_key.get((raw["run_id"], raw["item_id"]))
                if not targets:
                    continue
                text = raw["statement"] or ""
                structured = {k: raw.get(k) for k in ("target_zone", "stop_loss", "entry_zone")}
                for sym, pname, sday, imp in targets:
                    tgt = aliases.get(pname, [pname])
                    oth = others.get(pname, [])
                    res = parse_view_text(text, tgt, oth, structured, sym, known_symbols)
                    anchors = dedupe(res.anchors)
                    i = didx.get(sday)
                    prev_day = days[i - 1] if i else None
                    ref, dom = pmap.get((prev_day, sym), (np.nan, None))
                    sigma = lp.sigma[i, spos[sym]] if (i is not None and sym in spos) else np.nan
                    check_magnitude(anchors, float(ref) if ref == ref else float("nan"))
                    st = Counter(a.status for a in anchors)
                    okk = [a for a in anchors if a.status == "ok"]
                    rng = [a for a in okk if a.role == "range"]
                    roles = Counter(a.role for a in okk)
                    rec = {
                        "run_id": raw["run_id"], "item_id": raw["item_id"], "symbol": sym, "signal_day": sday,
                        "price_implication": imp, "mag_tier": res.mag_tier, "rangebound_word": res.rangebound_word,
                        "width_word": res.width_word, "has_digit": bool(re.search(r"\d", text)),
                        "quote_has_number": bool(raw["quote_has_number"]),
                        "n_anchor_raw": len(anchors), "n_ok": len(okk),
                        **{f"st_{k}": int(v) for k, v in st.items()},
                        **{f"role_{k}": int(v) for k, v in roles.items()},
                        "skip_other_product": res.skipped_clauses.get("other_product", 0),
                        "skip_multi_product": res.skipped_clauses.get("multi_product", 0),
                        "ref_price": float(ref) if ref == ref else np.nan, "dom_contract": dom,
                        "view_contract": raw.get("contract"), "sigma": float(sigma),
                        "anchors_json": json.dumps([
                            {"role": a.role, "lo": str(a.lo), "hi": str(a.hi), "unit": a.unit, "status": a.status,
                             "note": a.note} for a in anchors], ensure_ascii=False),
                    }
                    if rng and ref == ref and ref > 0 and np.isfinite(sigma) and sigma > 0:
                        lo = min(float(a.lo) for a in rng)
                        hi = max(float(a.hi) for a in rng)
                        rec["range_lo"], rec["range_hi"] = lo, hi
                        rec["range_mid_dist_sigma"] = math.log((lo + hi) / 2 / ref) / sigma
                        rec["range_width_sigma"] = math.log(hi / lo) / sigma
                        rec["n_range_ok"] = len(rng)
                    rows.append(rec)
    df = pd.DataFrame(rows)
    df.to_parquet(OUT_PARQUET, index=False)
    return df


if __name__ == "__main__":  # pragma: no cover
    d = run_extract(force=True)
    print(len(d), int((d["n_ok"] > 0).sum()))
