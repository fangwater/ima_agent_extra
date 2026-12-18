"""M3 dataset: one row per (symbol, signal day) with signals, controls and labels (PLAN §4-§5).

Columns (all PIT at signal day T):
  X_S, X_M, X_L, X_U        two-level weighted horizon-group states
  X_blind, N_blind          horizon-blind state mean and #sources
  blind_lag_{0,5,10,20}     mean X_blind over [T-l-5, T-l)
  W0: const, sector dummies, sigma, r5_prev_z, r20_prev_z, log_N_blind, daily_share, hedged_share
  F (C2 scale inputs): disp_blind, range_share, two_sided_share, log_N_blind
  S_prod                    production view_score daily mean (B0)
  z_k / q_k / mature_d_k    labels for k1, k2 (k3 kept for secondary use)
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .events import DATA_DIR, extract_events, load_trading_calendar
from .kernel import StateConfig, build_kernel
from .labels import WINDOWS, build_labels, load_market_panel, trailing_sum_prev

DATASET_PARQUET = DATA_DIR / "m3_dataset_v1.parquet"
BLIND_LAGS = (0, 5, 10, 20)
FIRST_ROW_DAY = "2025-03-20"   # state warm-up complete (AUDIT_M1 item 10)


def _blind_extras(state_blind: pd.DataFrame) -> pd.DataFrame:
    sb = state_blind.assign(
        is_daily=(state_blind["report_type"] == "daily").astype(float),
        is_hedged=((state_blind["V"].abs() > 0) & (state_blind["V"].abs() < 1)).astype(float),
    )
    return sb.groupby(["symbol", "d"]).agg(daily_share=("is_daily", "mean"), hedged_share=("is_hedged", "mean")).reset_index()


def _fresh_same_source_conflict(state_group: pd.DataFrame) -> pd.DataFrame:
    """Per (symbol, d): #sources whose S and M states were both (re)observed that day with opposite signs."""
    sg = state_group[(state_group["group"].isin(["S", "M"])) & (state_group["age_obs"] == 0)]
    w = sg.pivot_table(index=["src_key", "symbol", "d"], columns="group", values="V", aggfunc="first").dropna()
    opp = w[np.sign(w["S"]) * np.sign(w["M"]) < 0].reset_index()
    return opp.groupby(["symbol", "d"]).size().rename("n_fresh_src_conflict").reset_index()


def _b0_scores(events: pd.DataFrame) -> pd.DataFrame:
    from .b0_scores import extract_b0_scores

    sc = extract_b0_scores()
    ev = events[["run_id", "item_id", "symbol", "signal_day", "attribution_kind", "view_role",
                 "has_condition", "is_option_order"]]
    m = sc.merge(ev, on=["run_id", "item_id", "symbol"], how="inner")
    m = m[(m["attribution_kind"] == "author") & (m["view_role"] == "final_conclusion")
          & (~m["has_condition"]) & (~m["is_option_order"]) & m["signal_day"].notna()]
    return m.groupby(["symbol", "signal_day"])["view_score"].mean().rename("S_prod").reset_index()


def build_dataset(*, force: bool = False) -> pd.DataFrame:
    if DATASET_PARQUET.exists() and not force:
        return pd.read_parquet(DATASET_PARQUET)
    cal = load_trading_calendar()
    days = cal.days
    ev = extract_events()
    kout = build_kernel(ev, days, StateConfig())
    panel = kout.panel
    symbols = sorted(panel["symbol"].dropna().unique())
    sector = ev.drop_duplicates("symbol").set_index("symbol")["sector"]

    d0 = days.index(FIRST_ROW_DAY)
    grid = pd.MultiIndex.from_product([symbols, range(d0, len(days))], names=["symbol", "d"]).to_frame(index=False)
    keep = ["symbol", "d", "X_S", "X_M", "X_L", "X_U", "n_S", "n_M", "n_L", "n_U", "N",
            "X_blind", "N_blind", "disp_blind", "range_share", "two_sided_share"]
    df = grid.merge(panel[[c for c in keep if c in panel.columns]], on=["symbol", "d"], how="left")
    df = df.merge(_blind_extras(kout.state_blind), on=["symbol", "d"], how="left")
    df = df.merge(_fresh_same_source_conflict(kout.state_group), on=["symbol", "d"], how="left")
    fill0 = ["X_S", "X_M", "X_L", "X_U", "n_S", "n_M", "n_L", "n_U", "N", "X_blind", "N_blind",
             "disp_blind", "range_share", "two_sided_share", "daily_share", "hedged_share", "n_fresh_src_conflict"]
    df[fill0] = df[fill0].fillna(0.0)

    # blind lags on the full calendar (state panel starts before FIRST_ROW_DAY)
    bp = panel.pivot_table(index="d", columns="symbol", values="X_blind").reindex(index=range(len(days)), columns=symbols).fillna(0.0)
    arr = bp.to_numpy()
    cs = np.vstack([np.zeros((1, arr.shape[1])), np.cumsum(arr, axis=0)])
    lag_frames = []
    for ell in BLIND_LAGS:
        lo = np.clip(np.arange(len(days)) - ell - 5, 0, None)
        hi = np.clip(np.arange(len(days)) - ell, 0, None)
        width = np.maximum(hi - lo, 1)
        m = (cs[hi] - cs[lo]) / width[:, None]
        lag_frames.append(pd.DataFrame(m, columns=symbols).stack().rename(f"blind_lag_{ell}"))
    lags = pd.concat(lag_frames, axis=1).reset_index().rename(columns={"level_0": "d", "level_1": "symbol"})
    df = df.merge(lags, on=["d", "symbol"], how="left")

    # labels and price controls
    mkt, _ = load_market_panel()
    lp = build_labels(mkt, days)
    lab = lp.to_long()
    lab = lab[lab["symbol"].isin(symbols)]
    sym_pos = {s: i for i, s in enumerate(lp.symbols)}
    r5 = trailing_sum_prev(lp.logret, 5)
    r20 = trailing_sum_prev(lp.logret, 20)
    lab["r5_prev"] = [r5[d, sym_pos[s]] for d, s in zip(lab["d"], lab["symbol"])]
    lab["r20_prev"] = [r20[d, sym_pos[s]] for d, s in zip(lab["d"], lab["symbol"])]
    df = df.merge(lab.drop(columns=["trading_day"]), on=["symbol", "d"], how="left")
    df["trading_day"] = np.array(days)[df["d"].to_numpy()]
    df["sector"] = df["symbol"].map(sector)

    df["r5_prev_z"] = (df["r5_prev"] / (df["sigma"] * np.sqrt(5))).clip(-5, 5)
    df["r20_prev_z"] = (df["r20_prev"] / (df["sigma"] * np.sqrt(20))).clip(-5, 5)
    df["log_N_blind"] = np.log1p(df["N_blind"])

    b0 = _b0_scores(ev)
    df = df.merge(b0.rename(columns={"signal_day": "trading_day"}), on=["symbol", "trading_day"], how="left")
    df["S_prod"] = df["S_prod"].fillna(0.0)

    df.to_parquet(DATASET_PARQUET, index=False)
    return df


def control_matrix(df: pd.DataFrame, sectors: list[str]) -> tuple[np.ndarray, list[str]]:
    """W0: const, sector dummies (first dropped), sigma, past returns, coverage, report/conviction mix."""
    cols = ["const"]
    mats = [np.ones(len(df))]
    for s in sectors[1:]:
        cols.append(f"sec_{s}")
        mats.append((df["sector"] == s).to_numpy(dtype=float))
    for c in ("sigma", "r5_prev_z", "r20_prev_z", "log_N_blind", "daily_share", "hedged_share"):
        v = df[c].to_numpy(dtype=float)
        if c == "sigma":
            v = v * 100.0
        cols.append(c)
        mats.append(np.nan_to_num(v))
    return np.column_stack(mats), cols


if __name__ == "__main__":  # pragma: no cover
    d = build_dataset(force=True)
    print(d.shape)
    print(d[["X_S", "X_M", "X_U", "X_blind", "S_prod", "z_k1", "z_k2"]].describe().T)
