"""M3: rolling out-of-sample evaluation under the locked PLAN v1.0.

Monthly expanding-window refits; at each refit only labels that matured before the month's
first signal day are used (purge at every boundary). Ridge strength for B2/B3/C1 is chosen by an
inner time-series validation (last 20% of training dates, 20-day purge) from a fixed grid.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import Any

import numpy as np
import pandas as pd

from .labels import window_len
from .m3_data import BLIND_LAGS, control_matrix
from .stats import (
    LocationFit, block_bootstrap_pvalue, crps_empirical, daily_mean, det_contrast, dm_test,
    fit_full, fit_full_row_constrained, fit_rank1, fit_shared, positive_loading,
)

WINDOWS = ("k1", "k2")
WLEN = tuple(window_len(k) for k in WINDOWS)          # (5, 15)
LAM_GRID = (1e-4, 1e-3, 1e-2, 1e-1, 1.0, 10.0)        # multipliers of n_train
LAM_C = 1e-6
MIN_TRAIN_DATES = 60
PURGE = 20
VAL_FRAC = 0.2
POOL_MAX = 5000
A_START = None    # first OOS month determined by MIN_TRAIN_DATES
B_START = "2026-04-01"


@dataclass
class Design:
    df: pd.DataFrame
    Y: np.ndarray
    W: np.ndarray
    W_cols: list[str]
    C_main: np.ndarray      # W + blind lags + X_U
    X_main: np.ndarray      # X_S, X_M
    C_b1: np.ndarray        # W + X_blind(T) + blind lags
    C_b0: np.ndarray        # const + S_prod
    F: np.ndarray           # C2 scale inputs
    d: np.ndarray
    sym: np.ndarray
    mat_k2: np.ndarray
    ok: np.ndarray          # labels + sigma available


def make_design(df: pd.DataFrame) -> Design:
    df = df.reset_index(drop=True)
    sectors = sorted(df["sector"].dropna().unique())
    W, W_cols = control_matrix(df, sectors)
    lags = df[[f"blind_lag_{l}" for l in BLIND_LAGS]].to_numpy(dtype=float)
    C_main = np.column_stack([W, lags, df["X_U"].to_numpy(dtype=float)])
    X_main = df[["X_S", "X_M"]].to_numpy(dtype=float)
    C_b1 = np.column_stack([W, df["X_blind"].to_numpy(dtype=float), lags])
    C_b0 = np.column_stack([np.ones(len(df)), df["S_prod"].to_numpy(dtype=float)])
    F = np.column_stack([np.ones(len(df)), df[["disp_blind", "range_share", "two_sided_share", "log_N_blind"]].to_numpy(dtype=float)])
    Y = df[["z_k1", "z_k2"]].to_numpy(dtype=float)
    ok = np.isfinite(Y).all(axis=1) & np.isfinite(df["sigma"].to_numpy()) & np.isfinite(W).all(axis=1)
    return Design(df, Y, W, W_cols, C_main, X_main, C_b1, C_b0, F,
                  df["d"].to_numpy(), df["symbol"].to_numpy(), df["mature_d_k2"].to_numpy(), ok)


def _ols(C: np.ndarray, Y: np.ndarray) -> np.ndarray:
    return np.linalg.solve(C.T @ C + LAM_C * np.eye(C.shape[1]), C.T @ Y)


FIT = {"B2": fit_shared, "B3": fit_rank1, "C1": fit_full}


def _choose_lambda(kind: str, C: np.ndarray, X: np.ndarray, Y: np.ndarray, d: np.ndarray) -> float:
    dates = np.unique(d)
    n_val = max(1, int(round(len(dates) * VAL_FRAC)))
    val_start = dates[-n_val]
    tr = d < val_start - PURGE
    va = d >= val_start
    if tr.sum() < 100 or va.sum() < 50:
        return 1e-2
    best, best_m = math.inf, 1e-2
    for m in LAM_GRID:
        f = FIT[kind](C[tr], X[tr], Y[tr], m * tr.sum(), LAM_C)
        loss = float(((Y[va] - f.predict(C[va], X[va])) ** 2).mean())
        if loss < best:
            best, best_m = loss, m
    return best_m


@dataclass
class MonthFit:
    month: str
    cutoff_d: int
    train_rows: np.ndarray
    score_rows: np.ndarray
    lam_mult: dict[str, float]
    fits: dict[str, Any]
    n_train_dates: int
    n_score_dates: int
    c_k: np.ndarray = field(default_factory=lambda: np.ones(2))
    theta: np.ndarray | None = None
    scale_norm: np.ndarray | None = None
    eps_pool: np.ndarray | None = None


def month_schedule(D: Design) -> list[tuple[str, int, np.ndarray, np.ndarray]]:
    td = D.df["trading_day"].to_numpy()
    months = sorted(set(t[:7] for t in td))
    out = []
    for m in months:
        in_m = np.flatnonzero((np.char.startswith(td.astype(str), m)) & D.ok)
        if len(in_m) == 0:
            continue
        c = int(D.d[in_m].min())
        tr = np.flatnonzero(D.ok & (D.mat_k2 < c))
        if len(np.unique(D.d[tr])) < MIN_TRAIN_DATES:
            continue
        out.append((m, c, tr, in_m))
    return out


def fit_month(D: Design, month: str, c: int, tr: np.ndarray, sc: np.ndarray) -> MonthFit:
    Y = D.Y[tr]
    fits: dict[str, Any] = {}
    lam: dict[str, float] = {}
    fits["Wonly"] = _ols(D.W[tr], Y)
    fits["B1"] = _ols(D.C_b1[tr], Y)
    fits["B0"] = _ols(D.C_b0[tr], Y)
    for kind in ("B2", "B3", "C1"):
        lam[kind] = _choose_lambda(kind, D.C_main[tr], D.X_main[tr], Y, D.d[tr])
        fits[kind] = FIT[kind](D.C_main[tr], D.X_main[tr], Y, lam[kind] * len(tr), LAM_C)
    mf = MonthFit(month, c, tr, sc, lam, fits, len(np.unique(D.d[tr])), len(np.unique(D.d[sc])))
    # H3 scale models on C1 in-sample residuals (z space)
    res = Y - fits["C1"].predict(D.C_main[tr], D.X_main[tr])
    mf.c_k = np.sqrt((res ** 2).mean(axis=0))
    Ftr = D.F[tr]
    theta = np.vstack([np.linalg.lstsq(Ftr, np.log(res[:, k] ** 2 + 1e-12), rcond=None)[0] for k in range(2)])
    s_tr = np.exp(0.5 * (Ftr @ theta.T))
    mf.theta = theta
    # C2 scale s = exp(0.5 F theta) * norm, normalised so that mean (res / s)^2 == 1 on training rows
    mf.scale_norm = np.sqrt(((res / s_tr) ** 2).mean(axis=0))
    rng = np.random.default_rng(int(c))
    pick = rng.choice(len(res), size=min(POOL_MAX, len(res)), replace=False)
    mf.eps_pool = res[pick] / mf.c_k
    return mf


def predict_month(D: Design, mf: MonthFit) -> dict[str, np.ndarray]:
    sc = mf.score_rows
    f = mf.fits
    out = {
        "Clim": np.zeros((len(sc), 2)),
        "Wonly": D.W[sc] @ f["Wonly"],
        "B1": D.C_b1[sc] @ f["B1"],
        "B0": D.C_b0[sc] @ f["B0"],
    }
    for kind in ("B2", "B3", "C1"):
        out[kind] = f[kind].predict(D.C_main[sc], D.X_main[sc])
    return out


def run_rolling(D: Design) -> tuple[list[MonthFit], pd.DataFrame]:
    months = []
    rows = []
    for m, c, tr, sc in month_schedule(D):
        mf = fit_month(D, m, c, tr, sc)
        months.append(mf)
        pred = predict_month(D, mf)
        Ysc = D.Y[sc]
        rec = pd.DataFrame({"row": sc, "d": D.d[sc], "symbol": D.sym[sc], "month": m})
        for name, mu in pred.items():
            rec[f"mse_{name}"] = ((Ysc - mu) ** 2).sum(axis=1)
            for k in range(2):
                rec[f"mu_{name}_{WINDOWS[k]}"] = mu[:, k]
        # secondary CRPS for location models: shared reference (C1-cal scale and residual pool)
        for name, mu in pred.items():
            rec[f"crps_{name}"] = sum(
                crps_empirical(Ysc[:, k], mu[:, k], mf.c_k[k], mf.eps_pool[:, k]) for k in range(2)
            )
        # H3: C1-cal vs C2 share location (C1) and standardized residual pool
        mu = pred["C1"]
        s_c2 = np.exp(0.5 * (D.F[sc] @ mf.theta.T)) * mf.scale_norm
        rec["crps_C1cal"] = sum(crps_empirical(Ysc[:, k], mu[:, k], mf.c_k[k], mf.eps_pool[:, k]) for k in range(2))
        rec["crps_C2"] = sum(crps_empirical(Ysc[:, k], mu[:, k], s_c2[:, k], mf.eps_pool[:, k]) for k in range(2))
        rec["abs_res_C1_k1"] = np.abs(Ysc[:, 0] - mu[:, 0])
        rec["abs_res_C1_k2"] = np.abs(Ysc[:, 1] - mu[:, 1])
        rows.append(rec)
    return months, pd.concat(rows, ignore_index=True)


# ---------------------------------------------------------------------------
# Shape statistics aggregated over monthly refits
# ---------------------------------------------------------------------------

def shape_stats(months: list[MonthFit], subset: set[str] | None = None) -> dict[str, float]:
    ms = [m for m in months if subset is None or m.month in subset]
    w = np.array([m.n_score_dates for m in ms], dtype=float)
    Q = np.array([det_contrast(m.fits["C1"].M, WLEN) for m in ms])
    P = np.array([positive_loading(m.fits["C1"].M, WLEN) for m in ms])
    return {
        "Q_bar": float((Q * w).sum() / w.sum()),
        "P_S_bar": float((P[:, 0] * w).sum() / w.sum()),
        "P_M_bar": float((P[:, 1] * w).sum() / w.sum()),
        "Q_by_month": dict(zip([m.month for m in ms], Q.round(8).tolist())),
        "Q_positive_months": int((Q > 0).sum()),
        "n_months": len(ms),
    }


# ---------------------------------------------------------------------------
# Restricted simulation with fixed design (PLAN §9.2)
# ---------------------------------------------------------------------------

@dataclass
class FixedDesign:
    """Per-month linear smoothers for C1 so a refit on new Y is one matrix product."""
    K: list[np.ndarray]          # (p, n_train_m)
    train: list[np.ndarray]
    weights: np.ndarray
    p_c: int


def build_fixed(D: Design, months: list[MonthFit]) -> FixedDesign:
    K, tr = [], []
    for m in months:
        A = np.hstack([D.C_main[m.train_rows], D.X_main[m.train_rows]])
        pen = np.r_[np.full(D.C_main.shape[1], LAM_C), np.full(2, m.lam_mult["C1"] * len(m.train_rows))]
        K.append(np.linalg.solve(A.T @ A + np.diag(pen), A.T))
        tr.append(m.train_rows)
    return FixedDesign(K, tr, np.array([m.n_score_dates for m in months], dtype=float), D.C_main.shape[1])


def _resid_cube(D: Design, rows: np.ndarray, resid: np.ndarray) -> tuple[np.ndarray, dict, dict]:
    dates = np.unique(D.d[rows])
    syms = np.unique(D.sym[rows])
    di = {d: i for i, d in enumerate(dates)}
    si = {s: i for i, s in enumerate(syms)}
    cube = np.zeros((len(dates), len(syms), 2))
    cube[[di[x] for x in D.d[rows]], [si[x] for x in D.sym[rows]]] = resid
    return cube, di, si


def restricted_sim(
    D: Design, fx: FixedDesign, base: np.ndarray, rows: np.ndarray, resid: np.ndarray,
    stat: str, n_sim: int, block: int, seed: int,
) -> np.ndarray:
    """Distribution of the aggregated statistic under DGP base + date-block resampled residuals."""
    from .stats import circular_block_indices

    cube, di, si = _resid_cube(D, rows, resid)
    nd = cube.shape[0]
    row_di = np.full(len(D.Y), -1)
    row_si = np.full(len(D.Y), -1)
    row_di[rows] = [di[x] for x in D.d[rows]]
    row_si[rows] = [si[x] for x in D.sym[rows]]
    base_full = np.zeros_like(D.Y)
    base_full[rows] = base
    rng = np.random.default_rng(seed)
    out = np.empty(n_sim)
    pc = fx.p_c
    for b in range(n_sim):
        src = circular_block_indices(nd, block, rng)
        vals = []
        for K, tr in zip(fx.K, fx.train):
            Ys = base_full[tr] + cube[src[row_di[tr]], row_si[tr]]
            M = (K @ Ys)[pc:]
            if stat == "Q":
                vals.append(det_contrast(M, WLEN))
            elif stat == "P_S":
                vals.append(positive_loading(M, WLEN)[0])
            else:
                vals.append(positive_loading(M, WLEN)[1])
        out[b] = float(np.dot(vals, fx.weights) / fx.weights.sum())
    return out


def dgp_fits(D: Design, months: list[MonthFit]) -> dict[str, tuple[np.ndarray, np.ndarray, np.ndarray]]:
    """Full-sample DGP fits over all rows used in training or scoring."""
    rows = np.unique(np.concatenate([np.concatenate([m.train_rows, m.score_rows]) for m in months]))
    C, X, Y = D.C_main[rows], D.X_main[rows], D.Y[rows]
    lam_b3 = float(np.median([m.lam_mult["B3"] for m in months])) * len(rows)
    lam_c1 = float(np.median([m.lam_mult["C1"] for m in months])) * len(rows)
    out = {}
    b3 = fit_rank1(C, X, Y, lam_b3, LAM_C)
    out["Q"] = (rows, b3.predict(C, X), Y - b3.predict(C, X))
    cvec = 1.0 / np.sqrt(np.asarray(WLEN, dtype=float))
    for g, name in ((0, "P_S"), (1, "P_M")):
        f0 = fit_full_row_constrained(C, X, Y, lam_c1, g, cvec, LAM_C)
        out[name] = (rows, f0.predict(C, X), Y - f0.predict(C, X))
    out["_b3"] = b3
    return out


# ---------------------------------------------------------------------------
# Inference on daily loss differences
# ---------------------------------------------------------------------------

def daily_diff(scores: pd.DataFrame, a: str, b: str, sel: np.ndarray | None = None) -> tuple[np.ndarray, np.ndarray]:
    s = scores if sel is None else scores[sel]
    return daily_mean((s[a] - s[b]).to_numpy(), s["d"].to_numpy())


def test_diff(diff: np.ndarray, seed: int, n_boot: int = 2000) -> dict[str, Any]:
    out: dict[str, Any] = {"mean": float(diff.mean()), "n_days": int(len(diff))}
    for blk in (10, 20, 40):
        p, boots = block_bootstrap_pvalue(diff, block=blk, n_boot=n_boot, seed=seed + blk)
        out[f"p_block{blk}"] = p
        if blk == 20:
            c = boots - boots.mean() + diff.mean()
            out["ci95_block20"] = [float(np.quantile(c, 0.025)), float(np.quantile(c, 0.975))]
            out["effective_blocks"] = int(len(diff) // blk)
    t, p = dm_test(diff, lag=20)
    out["dm_t"], out["p_dm_nw20"] = t, p
    return out
