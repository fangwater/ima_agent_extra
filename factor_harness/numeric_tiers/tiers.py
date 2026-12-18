"""v2 statistics under the locked PLAN (research/view-numeric-tiers-v2/PLAN.md).

V1 range containment vs same-width ranges centred at P_T (+ diagnostics), V2 Fama–MacBeth of
raw log RV on raw log width with log RVp and log sigma_T controls, V3 strong−weak wording,
D1 anchoring slopes. Inference: centred, studentised circular date-block bootstrap.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Callable

import numpy as np
import pandas as pd

from .prices import EodPanel

WIN = 5
BLOCK = 20
EPS = 1e-12


# ---------------------------------------------------------------------------
# Inference
# ---------------------------------------------------------------------------

def block_se(x: np.ndarray, L: int) -> float:
    nb = len(x) // L
    if nb < 2:
        return float("nan")
    bm = x[: nb * L].reshape(nb, L).mean(axis=1)
    return float(bm.std(ddof=1) / math.sqrt(nb))


def studentized_block_bootstrap(x: np.ndarray, L: int = BLOCK, B: int = 9999, seed: int = 0) -> dict[str, float]:
    """Centred, studentised circular block bootstrap for H1: mean > 0 (and two-sided)."""
    x = np.asarray(x, dtype=float)
    n = len(x)
    m = float(x.mean())
    se = block_se(x, L)
    t_obs = m / se if se > 0 else 0.0
    rng = np.random.default_rng(seed)
    nblk = int(math.ceil(n / L))
    ge = ge_abs = 0
    for _ in range(B):
        st = rng.integers(0, n, size=nblk)
        idx = ((st[:, None] + np.arange(L)[None, :]) % n).ravel()[:n]
        xs = x[idx]
        se_s = block_se(xs, L)
        if not se_s > 0:
            continue
        t = (xs.mean() - m) / se_s
        ge += t >= t_obs
        ge_abs += abs(t) >= abs(t_obs)
    return {"mean": m, "se": se, "t": t_obs, "n_days": n, "blocks": n // L,
            "p_one_sided": (ge + 1) / (B + 1), "p_two_sided": (ge_abs + 1) / (B + 1)}


def holm(p: list[float]) -> list[float]:
    order = np.argsort(p)
    out = [0.0] * len(p)
    run = 0.0
    for r, i in enumerate(order):
        run = max(run, (len(p) - r) * p[i])
        out[i] = min(1.0, run)
    return out


def daily_mean(values: np.ndarray, day: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    u, inv = np.unique(day, return_inverse=True)
    return u, np.bincount(inv, weights=values) / np.bincount(inv)


# ---------------------------------------------------------------------------
# Event table
# ---------------------------------------------------------------------------

def _month(inst: str | None) -> str | None:
    if not isinstance(inst, str) or not inst:
        return None
    import re
    m = re.search(r"(\d{3,4})$", inst)
    return m.group(1)[-2:] if m else None


def build_range_events(anchors: pd.DataFrame, events: pd.DataFrame, eod: EodPanel, shift: int = 0) -> tuple[pd.DataFrame, dict]:
    """Single-explicit-range events with fixed-contract paths. `shift` moves price paths by k days."""
    import json

    a = anchors[(anchors.get("n_range_ok", 0) == 1)].copy() if "n_range_ok" in anchors else anchors.iloc[:0]
    meta = events[["run_id", "item_id", "symbol", "src_key", "horizon_group"]]
    a = a.merge(meta, on=["run_id", "item_id", "symbol"], how="left")
    funnel = {"single_range": int(len(a))}
    rows = []
    for r in a.itertuples(index=False):
        T = eod.day_index.get(r.signal_day)
        if T is None:
            continue
        c = eod.contract_for(r.symbol, T)
        if c is None:
            continue
        vm = _month(r.view_contract)
        rng_anchor = [x for x in json.loads(r.anchors_json) if x["role"] == "range" and x["status"] == "ok"]
        lo, hi = float(rng_anchor[0]["lo"]), float(rng_anchor[0]["hi"])
        Ts = T + shift
        path = eod.path(r.symbol, c, Ts, -6, 20)          # offsets -6..20
        sig = eod.sigma[r.symbol][T] if r.symbol in eod.sigma else np.nan
        rows.append((r.run_id, r.item_id, r.symbol, r.signal_day, T, r.src_key, r.horizon_group, r.price_implication,
                     c, vm is not None and vm != _month(c), lo, hi, sig, *path))
    cols = (["run_id", "item_id", "symbol", "signal_day", "T", "src_key", "horizon_group", "price_implication",
             "contract", "contract_mismatch", "lo", "hi", "sigma"] + [f"p{o}" for o in range(-6, 21)])
    df = pd.DataFrame(rows, columns=cols)
    funnel["with_contract"] = int(len(df))
    df = df[~df["contract_mismatch"]]
    funnel["contract_month_ok"] = int(len(df))
    # exact duplicates
    df = df.drop_duplicates(["src_key", "symbol", "signal_day", "contract", "lo", "hi"])
    funnel["exact_dedup"] = int(len(df))
    # new-range filter: same (src, symbol, lo, hi) within previous 5 trading days -> not new
    df = df.sort_values(["src_key", "symbol", "T"])
    key = df["src_key"].astype(str) + "|" + df["symbol"] + "|" + df["lo"].astype(str) + "|" + df["hi"].astype(str)
    df["key"] = key
    prevT = df.groupby("key")["T"].shift(1)
    df["is_new"] = prevT.isna() | ((df["T"] - prevT) > 5)
    funnel["new_ranges"] = int(df["is_new"].sum())
    return df, funnel


# ---------------------------------------------------------------------------
# V1
# ---------------------------------------------------------------------------

def containment(path: np.ndarray, lo: np.ndarray, hi: np.ndarray) -> np.ndarray:
    """Fraction of the WIN closes (offsets 1..WIN) inside [lo, hi]; NaN if any close missing."""
    P = path
    inside = (P >= lo[:, None]) & (P <= hi[:, None])
    out = inside.mean(axis=1).astype(float)
    out[~np.isfinite(P).all(axis=1)] = np.nan
    return out


def centred(center: np.ndarray, w: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    return center * np.exp(-w / 2), center * np.exp(w / 2)


def v1_frame(df: pd.DataFrame, win: int = WIN) -> pd.DataFrame:
    P = df[[f"p{o}" for o in range(1, win + 1)]].to_numpy(dtype=float)
    PT, P1, P5 = df["p0"].to_numpy(), df["p-1"].to_numpy(), df["p-5"].to_numpy()
    lo, hi = df["lo"].to_numpy(), df["hi"].to_numpy()
    w = np.log(hi / lo)
    mid = np.sqrt(lo * hi)
    out = pd.DataFrame({"T": df["T"].to_numpy(), "symbol": df["symbol"].to_numpy()})
    out["C_analyst"] = containment(P, lo, hi)
    out["C_centred"] = containment(P, *centred(PT, w))
    out["C_stale"] = containment(P, *centred(P1, w))
    off = np.log(mid / PT)
    out["C_mirror"] = containment(P, *centred(PT * np.exp(-off), w))
    out["C_momentum"] = containment(P, *centred(PT * (PT / P5), w))
    out["C_reversion"] = containment(P, *centred(P5, w))
    ok = np.isfinite(PT) & np.isfinite(out["C_analyst"].to_numpy())
    return out[ok].reset_index(drop=True)


def v1_tests(f: pd.DataFrame, B: int, seed: int, symbol_day_weight: bool = False) -> dict[str, Any]:
    g = f
    if symbol_day_weight:
        g = f.groupby(["T", "symbol"]).mean(numeric_only=True).reset_index()
    res = {}
    for name, base in (("V1", "C_centred"), ("vs_stale", "C_stale"), ("vs_mirror", "C_mirror"),
                       ("vs_momentum", "C_momentum"), ("vs_reversion", "C_reversion")):
        d = (g["C_analyst"] - g[base]).to_numpy()
        ok = np.isfinite(d)
        _, dd = daily_mean(d[ok], g["T"].to_numpy()[ok])
        res[name] = studentized_block_bootstrap(dd, BLOCK, B, seed)
    res["incremental_IU_p"] = max(res["V1"]["p_one_sided"], res["vs_momentum"]["p_one_sided"],
                                  res["vs_reversion"]["p_one_sided"])
    res["levels"] = {c: float(g[c].mean()) for c in g.columns if c.startswith("C_")}
    return res


# ---------------------------------------------------------------------------
# V2
# ---------------------------------------------------------------------------

def v2_frame(df: pd.DataFrame) -> pd.DataFrame:
    """Raw log width, future RV (returns T+1..T+5), past RV (returns T-5..T-1), log sigma_T.

    Return at offset k is ln(P_k / P_{k-1}) on the fixed contract; the day-T return is in neither window.
    """
    P = df[[f"p{o}" for o in range(-6, WIN + 1)]].to_numpy(dtype=float)   # offsets -6..5
    with np.errstate(divide="ignore", invalid="ignore"):
        lr = np.log(P[:, 1:] / P[:, :-1])                                  # offsets -5..5
    col = {k: i for i, k in enumerate(range(-5, WIN + 1))}
    fut = lr[:, [col[k] for k in range(1, WIN + 1)]]
    past = lr[:, [col[k] for k in range(-5, 0)]]
    out = pd.DataFrame({"T": df["T"].to_numpy(), "symbol": df["symbol"].to_numpy()})
    with np.errstate(divide="ignore", invalid="ignore"):
        out["log_w"] = np.log(np.log(df["hi"].to_numpy() / df["lo"].to_numpy()))
        out["log_RV"] = np.log(np.sqrt((fut ** 2).mean(axis=1)))
        out["log_RVp"] = np.log(np.sqrt((past ** 2).mean(axis=1)))
        out["log_sigma"] = np.log(df["sigma"].to_numpy())
    good = np.isfinite(out[["log_w", "log_RV", "log_RVp", "log_sigma"]]).all(axis=1)
    out = out[good]
    return out.groupby(["T", "symbol"]).agg(log_w=("log_w", "median"), log_RV=("log_RV", "first"),
                                            log_RVp=("log_RVp", "first"), log_sigma=("log_sigma", "first")).reset_index()


def fama_macbeth(agg: pd.DataFrame, cols: list[str], min_n: int = 8) -> pd.DataFrame:
    rows = []
    for T, g in agg.groupby("T"):
        if len(g) < min_n:
            continue
        X = np.column_stack([np.ones(len(g))] + [g[c].to_numpy() for c in cols])
        if np.linalg.cond(X) > 1e8:
            continue
        y = g["log_RV"].to_numpy()
        beta, *_ = np.linalg.lstsq(X, y, rcond=None)
        H = X @ np.linalg.pinv(X.T @ X) @ X.T
        rows.append((T, beta[1], float(np.max(np.diag(H))), len(g)))
    return pd.DataFrame(rows, columns=["T", "b", "max_leverage", "n"])


def within_symbol(agg: pd.DataFrame, min_hist: int = 20) -> pd.DataFrame:
    a = agg.sort_values(["symbol", "T"]).copy()
    for c in ("log_w", "log_RV", "log_RVp", "log_sigma"):
        g = a.groupby("symbol")[c]
        mean_prev = g.transform(lambda s: s.shift(1).expanding(min_periods=min_hist).mean())
        a[c] = a[c] - mean_prev
    return a.dropna(subset=["log_w", "log_RV", "log_RVp", "log_sigma"])


def v2_tests(agg: pd.DataFrame, B: int, seed: int) -> dict[str, Any]:
    cols = ["log_w", "log_RVp", "log_sigma"]
    fm = fama_macbeth(agg, cols)
    res = {"main": studentized_block_bootstrap(fm["b"].to_numpy(), BLOCK, B, seed) | {"n_days_fm": int(len(fm))}}
    for L in (10, 40):
        res[f"main_block{L}"] = studentized_block_bootstrap(fm["b"].to_numpy(), L, B, seed + L)["p_one_sided"]
    top5 = fm.reindex(fm["b"].abs().sort_values(ascending=False).index[5:])
    res["drop_top5_absb"] = studentized_block_bootstrap(top5.sort_values("T")["b"].to_numpy(), BLOCK, B, seed + 1)
    lev = fm[fm["max_leverage"] <= 0.9]
    res["drop_leverage_gt_0.9"] = studentized_block_bootstrap(lev["b"].to_numpy(), BLOCK, B, seed + 2) | {"n_days": int(len(lev))}
    ws = fama_macbeth(within_symbol(agg), cols)
    res["within_symbol"] = studentized_block_bootstrap(ws["b"].to_numpy(), BLOCK, B, seed + 3)
    return res


def width_tiers(agg: pd.DataFrame, warmup_days: int = 60) -> dict[str, Any]:
    """Expanding-tercile tiers of (log w - log sigma); descriptive mean log(RV/sigma) per tier."""
    a = agg.sort_values("T").copy()
    a["x"] = a["log_w"] - a["log_sigma"]
    a["y"] = a["log_RV"] - a["log_sigma"]
    Ts = np.sort(a["T"].unique())
    first = Ts[0] + warmup_days
    tier = np.full(len(a), None, dtype=object)
    xs = a["x"].to_numpy()
    tt = a["T"].to_numpy()
    for T in Ts[Ts >= first]:
        hist = xs[tt < T]
        q1, q2 = np.quantile(hist, [1 / 3, 2 / 3])
        idx = np.flatnonzero(tt == T)
        tier[idx] = np.where(xs[idx] <= q1, "narrow", np.where(xs[idx] <= q2, "mid", "wide"))
    a["tier"] = tier
    t = a.dropna(subset=["tier"])
    return {k: {"n": int(len(g)), "mean_log_RV_over_sigma": float(g["y"].mean())} for k, g in t.groupby("tier")}


# ---------------------------------------------------------------------------
# V3 and D1
# ---------------------------------------------------------------------------

def v3_test(dir_df: pd.DataFrame, B: int, seed: int) -> dict[str, Any]:
    """strong - weak within (T, symbol, direction) cells; cells equal-weighted within day."""
    d = dir_df[dir_df["mag_tier"].isin(["strong", "weak"]) & np.isfinite(dir_df["s"])]
    cell = d.groupby(["T", "symbol", "dir", "mag_tier"])["s"].mean().unstack("mag_tier")
    cell = cell.dropna(subset=["strong", "weak"]) if {"strong", "weak"} <= set(cell.columns) else cell.iloc[:0]
    if cell.empty:
        return {"cells": 0}
    diff = (cell["strong"] - cell["weak"]).to_numpy()
    _, dd = daily_mean(diff, cell.index.get_level_values("T").to_numpy())
    return studentized_block_bootstrap(dd, BLOCK, B, seed) | {"cells": int(len(cell))}


def d1_slopes(df: pd.DataFrame) -> dict[str, Any]:
    PT, P1, P5 = df["p0"].to_numpy(), df["p-1"].to_numpy(), df["p-5"].to_numpy()
    sig = df["sigma"].to_numpy()
    mid = np.sqrt(df["lo"].to_numpy() * df["hi"].to_numpy())
    m = np.log(mid / PT) / sig
    g = np.log(PT / P5) / sig
    ref1 = np.log(P1 / PT) / sig
    ref5 = np.log(P5 / PT) / sig
    out = {}
    for imp, sel in (("all", np.ones(len(df), bool)),) + tuple((k, (df["price_implication"] == k).to_numpy()) for k in ("bullish", "bearish", "range")):
        ok = sel & np.isfinite(m) & np.isfinite(g) & np.isfinite(ref1)
        if ok.sum() < 30:
            continue
        slope = lambda y: float(np.polyfit(g[ok], y[ok], 1)[0])
        out[imp] = {"n": int(ok.sum()), "analyst": slope(m), "fully_updated": 0.0,
                    "anchored_P_T-1": slope(ref1), "anchored_P_T-5": slope(ref5),
                    "mean_offset_sigma": float(np.mean(m[ok]))}
    return out


# ---------------------------------------------------------------------------
# Known-null simulations (size checks)
# ---------------------------------------------------------------------------

def v1_null_sim(df: pd.DataFrame, n_sim: int, B: int, seed: int) -> dict[str, Any]:
    P = df[[f"p{o}" for o in range(1, WIN + 1)]].to_numpy(dtype=float)
    PT = df["p0"].to_numpy()
    w = np.log(df["hi"].to_numpy() / df["lo"].to_numpy())
    sig = df["sigma"].to_numpy()
    T = df["T"].to_numpy()
    ok = np.isfinite(P).all(axis=1) & np.isfinite(PT) & np.isfinite(sig)
    P, PT, w, sig, T = P[ok], PT[ok], w[ok], sig[ok], T[ok]
    rng = np.random.default_rng(seed)
    base = containment(P, *centred(PT, w))
    rej = 0
    for s in range(n_sim):
        u = np.abs(rng.normal(0, 0.25 * sig))
        dp = containment(P, *centred(PT * np.exp(u), w)) - base
        dm = containment(P, *centred(PT * np.exp(-u), w)) - base
        sgn = rng.choice([-1, 1], size=len(u))
        stat = np.where(sgn > 0, dp, dm) - (dp + dm) / 2
        _, dd = daily_mean(stat, T)
        rej += studentized_block_bootstrap(dd, BLOCK, B, seed + 1000 + s)["p_one_sided"] < 0.05
    return {"n_sim": n_sim, "rejections": int(rej), "rate": rej / n_sim}


def v2_null_sim(agg: pd.DataFrame, n_sim: int, B: int, seed: int) -> dict[str, Any]:
    X = np.column_stack([np.ones(len(agg)), agg["log_sigma"], agg["log_RVp"]])
    y = agg["log_w"].to_numpy()
    coef, *_ = np.linalg.lstsq(X, y, rcond=None)
    resid_sd = float(np.std(y - X @ coef))
    rng = np.random.default_rng(seed)
    rej = 0
    for s in range(n_sim):
        a = agg.copy()
        a["log_w"] = X @ coef + rng.normal(0, resid_sd, len(a))
        fm = fama_macbeth(a, ["log_w", "log_RVp", "log_sigma"])
        rej += studentized_block_bootstrap(fm["b"].to_numpy(), BLOCK, B, seed + 1000 + s)["p_one_sided"] < 0.05
    return {"n_sim": n_sim, "rejections": int(rej), "rate": rej / n_sim, "dgp_coef": coef.tolist(), "resid_sd": resid_sd}
