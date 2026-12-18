"""Return-free parse audit for numeric anchors and wording tiers (v2 step 1).

Uses only PIT information (reference price at T-1 14:59, sigma from returns <= T-1).
Writes research/view-numeric-tiers-v2/parse_audit.json and PARSE_SAMPLES.md (manual review).
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import numpy as np
import pandas as pd

from ..prob_cloud.events import PG_SERVICE_FILE
from .extract import run_extract

OUT = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/research/view-numeric-tiers-v2")


def _q(s: pd.Series) -> dict:
    s = s.dropna()
    if s.empty:
        return {}
    return {f"p{int(q*100)}": round(float(s.quantile(q)), 3) for q in (0.05, 0.25, 0.5, 0.75, 0.95)} | {"n": int(len(s))}


def run_audit(n_samples: int = 60, seed: int = 7) -> dict:
    OUT.mkdir(parents=True, exist_ok=True)
    df = run_extract()
    n = len(df)
    st_cols = [c for c in df.columns if c.startswith("st_")]
    role_cols = [c for c in df.columns if c.startswith("role_")]
    df[st_cols + role_cols] = df[st_cols + role_cols].fillna(0)
    res: dict = {"events": n}
    res["funnel"] = {
        "statement_has_digit": int(df["has_digit"].sum()),
        "any_anchor_parsed": int((df["n_anchor_raw"] > 0).sum()),
        "any_anchor_ok": int((df["n_ok"] > 0).sum()),
        "range_ok": int(df["range_lo"].notna().sum()) if "range_lo" in df else 0,
        "quote_has_number_but_statement_none": int((df["quote_has_number"] & ~df["has_digit"]).sum()),
    }
    res["anchor_status_totals"] = {c[3:]: int(df[c].sum()) for c in st_cols}
    res["ok_roles_totals"] = {c[5:]: int(df[c].sum()) for c in role_cols}
    res["clause_skips"] = {"other_product": int(df["skip_other_product"].sum()),
                           "multi_product": int(df["skip_multi_product"].sum())}
    res["wording"] = {
        "mag_tier": df["mag_tier"].value_counts().to_dict(),
        "rangebound_word": int(df["rangebound_word"].sum()),
        "width_word": df["width_word"].value_counts().to_dict(),
        "mag_tier_by_implication": pd.crosstab(df["price_implication"], df["mag_tier"]).to_dict(),
    }
    ok = df[df["n_ok"] > 0]
    res["coverage_ok"] = {
        "symbols": int(ok["symbol"].nunique()),
        "signal_days": int(ok["signal_day"].nunique()),
        "symbol_days": int(ok[["symbol", "signal_day"]].drop_duplicates().shape[0]),
        "per_symbol_days_p50": float(ok.groupby("symbol")["signal_day"].nunique().median()),
    }
    if "range_lo" in df:
        r = df[df["range_lo"].notna()]
        res["range"] = {
            "events": int(len(r)),
            "symbol_days": int(r[["symbol", "signal_day"]].drop_duplicates().shape[0]),
            "signal_days": int(r["signal_day"].nunique()),
            "symbols": int(r["symbol"].nunique()),
            "width_sigma": _q(r["range_width_sigma"]),
            "mid_dist_sigma": _q(r["range_mid_dist_sigma"]),
            "mid_dist_sigma_by_implication": {k: _q(g["range_mid_dist_sigma"]) for k, g in r.groupby("price_implication")},
            "width_sigma_by_implication": {k: _q(g["range_width_sigma"]) for k, g in r.groupby("price_implication")},
        }
    vc = df["view_contract"].fillna("").str.extract(r"(\d{3,4})$")[0]
    dc = df["dom_contract"].fillna("").str.extract(r"(\d{3,4})$")[0]
    has_both = vc.notna() & dc.notna() & (df["n_ok"] > 0)
    res["contract_month_mismatch_share_among_ok"] = float((vc[has_both].str[-2:] != dc[has_both].str[-2:]).mean()) if has_both.any() else None

    # manual-review samples: stratified (ok range / ok level / rejected) with text
    rng = np.random.default_rng(seed)
    strata = {
        "ok_range": df[df["range_lo"].notna()] if "range_lo" in df else df.iloc[:0],
        "ok_level_only": df[(df["n_ok"] > 0) & (df.get("range_lo").isna() if "range_lo" in df else True)],
        "rejected": df[(df["n_anchor_raw"] > 0) & (df["n_ok"] == 0)],
        "digit_no_anchor": df[df["has_digit"] & (df["n_anchor_raw"] == 0)],
    }
    picks = []
    for name, g in strata.items():
        if len(g):
            k = min(n_samples // len(strata), len(g))
            picks.append(g.iloc[rng.choice(len(g), size=k, replace=False)].assign(stratum=name))
    sample = pd.concat(picks)
    import psycopg

    os.environ.setdefault("PGSERVICEFILE", str(PG_SERVICE_FILE))
    keys = list(zip(sample["run_id"], sample["item_id"]))
    with psycopg.connect(service="ima_reports") as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        txt = {}
        for rid, iid in keys:
            r = conn.execute("SELECT statement, target_zone, stop_loss, entry_zone FROM ima_reports.digest_v2_views "
                             "WHERE run_id=%s AND item_id=%s", (rid, iid)).fetchone()
            txt[(rid, iid)] = r
    lines = ["# 数值锚点解析人工复核样本", "", "> 分层随机抽样；用于人工判断解析是否正确（不含任何未来收益）。", ""]
    for i, r in enumerate(sample.itertuples(index=False), 1):
        st, tz, sl, ez = txt[(r.run_id, r.item_id)]
        extra = "；".join(f"{k}={v}" for k, v in (("target", tz), ("stop", sl), ("entry", ez)) if v)
        lines += [f"## {i}. [{r.stratum}] {r.symbol} {r.signal_day} {r.price_implication} ref={r.ref_price:.6g}",
                  f"- 原文：{st}" + (f"（{extra}）" if extra else ""),
                  f"- 解析：{r.anchors_json}",
                  f"- 幅度词：{r.mag_tier}；震荡词：{r.rangebound_word}；宽窄：{r.width_word}", ""]
    (OUT / "PARSE_SAMPLES.md").write_text("\n".join(lines), encoding="utf-8")
    (OUT / "parse_audit.json").write_text(json.dumps(res, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return res


if __name__ == "__main__":  # pragma: no cover
    print(json.dumps(run_audit(), ensure_ascii=False, indent=1, default=str))
