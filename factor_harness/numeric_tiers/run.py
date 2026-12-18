"""v2 runner under the locked PLAN. Writes research/view-numeric-tiers-v2/v2_results.json."""
from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path

import numpy as np
import pandas as pd

from ..prob_cloud.events import LOCAL_TZ, extract_events
from .extract import run_extract
from .prices import load_eod
from .tiers import (
    BLOCK, WIN, build_range_events, centred, containment, d1_slopes, daily_mean, holm,
    studentized_block_bootstrap, v1_frame, v1_null_sim, v1_tests, v2_frame, v2_null_sim, v2_tests,
    v3_test, width_tiers,
)

OUT = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/research/view-numeric-tiers-v2")
A_END = "2026-11-30"
B_START = "2026-04-01"


def _continuous_paths(df: pd.DataFrame, eod, win: int) -> pd.DataFrame:
    """Sensitivity: path = P_T * exp(cumsum held log returns T+1..T+win) (rolling dominant)."""
    out = df.copy()
    for i, r in enumerate(df.itertuples(index=False)):
        h = eod.held.get(r.symbol)
        if h is None:
            continue
        seg = h[r.T + 1: r.T + 1 + win]
        if len(seg) < win:
            seg = np.r_[seg, np.full(win - len(seg), np.nan)]
        vals = r.p0 * np.exp(np.cumsum(seg))
        for j in range(win):
            out.iat[i, out.columns.get_loc(f"p{j + 1}")] = vals[j]
    return out


def _dir_events(anchors: pd.DataFrame, eod) -> pd.DataFrame:
    d = anchors[anchors["price_implication"].isin(["bullish", "bearish"]) & anchors["mag_tier"].isin(["strong", "weak"])]
    rows = []
    for r in d.itertuples(index=False):
        T = eod.day_index.get(r.signal_day)
        if T is None or r.signal_day > A_END:
            continue
        c = eod.contract_for(r.symbol, T)
        if c is None:
            continue
        a = eod.close.get((r.symbol, c))
        sig = eod.sigma.get(r.symbol, np.full(len(eod.days), np.nan))[T]
        if a is None or T + WIN >= len(a) or not (np.isfinite(a[T]) and np.isfinite(a[T + WIN]) and sig > 0):
            continue
        s = (1 if r.price_implication == "bullish" else -1) * np.log(a[T + WIN] / a[T]) / (sig * np.sqrt(WIN))
        rows.append((T, r.symbol, r.price_implication, r.mag_tier, s))
    return pd.DataFrame(rows, columns=["T", "symbol", "dir", "mag_tier", "s"])


def main(B: int = 9999, n_null: int = 1000, B_null: int = 999) -> dict:
    anchors = run_extract()
    events = extract_events()
    ev_main = events[events["main_eligible"]]
    eod = load_eod(set(anchors["symbol"].unique()))
    res: dict = {"generated_at": datetime.now(LOCAL_TZ).isoformat(), "eod_calendar": [eod.days[0], eod.days[-1]]}

    df_all, funnel = build_range_events(anchors[anchors["signal_day"] <= A_END], ev_main, eod)
    res["funnel"] = funnel
    new = df_all[df_all["is_new"]]
    selB = lambda f: f[np.array(eod.days)[f["T"].to_numpy()] >= B_START]

    # V1
    f1 = v1_frame(new)
    res["funnel"]["v1_events_with_full_window"] = int(len(f1))
    res["V1"] = v1_tests(f1, B, 11)
    res["V1_symbol_day_weight"] = v1_tests(f1, B, 12, symbol_day_weight=True)
    res["V1_all_events"] = v1_tests(v1_frame(df_all), B, 13)
    res["V1_continuous_path"] = v1_tests(v1_frame(_continuous_paths(new, eod, WIN)), B, 14)
    res["V1_B_layer"] = v1_tests(selB(f1), B, 15)
    medlong = new[new["horizon_group"].isin(["medium_term", "long_term"])]
    if len(medlong):
        res["V1_medlong_20d"] = v1_tests(v1_frame_win(medlong, 20), B, 16)

    # V2
    agg = v2_frame(new)
    res["funnel"]["v2_symbol_days"] = int(len(agg))
    res["V2"] = v2_tests(agg, B, 21)
    res["V2_all_events"] = v2_tests(v2_frame(df_all), B, 22)["main"]
    res["V2_B_layer"] = v2_tests(selB(agg), B, 23)["main"]
    res["width_tiers"] = width_tiers(agg)

    p1, p2 = res["V1"]["V1"]["p_one_sided"], res["V2"]["main"]["p_one_sided"]
    hp = holm([p1, p2])
    res["family1"] = {"V1_p": p1, "V2_p": p2, "V1_p_holm": hp[0], "V2_p_holm": hp[1],
                      "V1_two_sided_p": res["V1"]["V1"]["p_two_sided"],
                      "V1_incremental_IU_p": res["V1"]["incremental_IU_p"]}

    # V3, D1
    res["V3_strong_minus_weak"] = v3_test(_dir_events(anchors, eod), B, 31)
    res["D1"] = d1_slopes(new.dropna(subset=["p0", "p-1", "p-5", "sigma"]))

    # size checks and diagnostics
    res["null_V1"] = v1_null_sim(new, n_null, B_null, 41)
    res["null_V2"] = v2_null_sim(agg, n_null, B_null, 42)
    shifts = {}
    for k in range(60, 260, 10):
        dk, _ = build_range_events(anchors[anchors["signal_day"] <= A_END], ev_main, eod, shift=k)
        dk = dk[dk["is_new"]]
        fk = v1_frame(dk)
        _, dd = daily_mean((fk["C_analyst"] - fk["C_centred"]).to_numpy(), fk["T"].to_numpy())
        ak = v2_frame(dk)
        from .tiers import fama_macbeth
        fm = fama_macbeth(ak, ["log_w", "log_RVp", "log_sigma"])
        shifts[k] = {"V1_mean": float(dd.mean()) if len(dd) else None, "V2_bbar": float(fm["b"].mean()) if len(fm) else None}
    res["time_shift_diagnostic"] = shifts

    (OUT / "v2_results.json").write_text(json.dumps(res, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return res


def v1_frame_win(df: pd.DataFrame, win: int) -> pd.DataFrame:
    P = df[[f"p{o}" for o in range(1, win + 1)]].to_numpy(dtype=float)
    PT, P1, P5 = df["p0"].to_numpy(), df["p-1"].to_numpy(), df["p-5"].to_numpy()
    lo, hi = df["lo"].to_numpy(), df["hi"].to_numpy()
    w = np.log(hi / lo)
    mid = np.sqrt(lo * hi)
    out = pd.DataFrame({"T": df["T"].to_numpy(), "symbol": df["symbol"].to_numpy()})
    out["C_analyst"] = containment(P, lo, hi)
    out["C_centred"] = containment(P, *centred(PT, w))
    out["C_stale"] = containment(P, *centred(P1, w))
    out["C_mirror"] = containment(P, *centred(PT * np.exp(-np.log(mid / PT)), w))
    out["C_momentum"] = containment(P, *centred(PT * (PT / P5), w))
    out["C_reversion"] = containment(P, *centred(P5, w))
    return out[np.isfinite(PT) & np.isfinite(out["C_analyst"].to_numpy())].reset_index(drop=True)


if __name__ == "__main__":  # pragma: no cover
    ap = argparse.ArgumentParser()
    ap.add_argument("--B", type=int, default=9999)
    ap.add_argument("--n-null", type=int, default=1000)
    a = ap.parse_args()
    main(a.B, a.n_null)
    print("v2 results written (not printed)")
