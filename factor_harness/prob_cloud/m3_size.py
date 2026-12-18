"""M3 size calibration on the real design (PLAN §9.2).

Approximation (documented in RESULTS): ridge strengths are held at the values chosen on real data
for each monthly refit; the inner lambda search is not repeated inside simulations.

H0^pred (p_gain): DGP = C gamma_B3 + X M_scn + date-block residuals; full rolling B3 and C1 refits;
                  one-sided centred block bootstrap on daily loss differences.
H0^struct:
  p_dir : DGP rank-1; inner restricted simulation from a B3 fit on the simulated data.
  p_g+  : DGP with P_g = 0 (row-constrained fit); inner restricted simulation from the
          row-constrained fit on the simulated data.
"""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
import json
import multiprocessing as mp
from pathlib import Path
from typing import Any

import numpy as np

from .m3 import LAM_C, WLEN, Design, FixedDesign, MonthFit, _resid_cube
from .stats import (
    Suff, binom_ci, block_bootstrap_pvalue, circular_block_indices, daily_mean, det_contrast,
    fit_full_row_constrained, fit_full_suff, fit_rank1_suff, positive_loading,
)

_G: dict[str, Any] = {}


def _setup(D: Design, months: list[MonthFit], fx: FixedDesign, rows: np.ndarray, gamma: np.ndarray,
           M_b3: np.ndarray, resid: np.ndarray, M_c_S: np.ndarray, M_c_M: np.ndarray,
           base_c_S: np.ndarray, base_c_M: np.ndarray, resid_c_S: np.ndarray, resid_c_M: np.ndarray) -> None:
    cube, di, si = _resid_cube(D, rows, resid)
    row_di = np.full(len(D.Y), -1)
    row_si = np.full(len(D.Y), -1)
    row_di[rows] = [di[x] for x in D.d[rows]]
    row_si[rows] = [si[x] for x in D.sym[rows]]
    _G.update(dict(
        D=D, months=months, fx=fx, rows=rows, gamma=gamma, M_b3=M_b3, cube=cube,
        row_di=row_di, row_si=row_si,
        suff_m=[Suff.of(D.C_main[m.train_rows], D.X_main[m.train_rows], D.Y[m.train_rows]) for m in months],
        suff_all=Suff.of(D.C_main[rows], D.X_main[rows], D.Y[rows]),
        lam_b3=float(np.median([m.lam_mult["B3"] for m in months])) * len(rows),
        lam_c1=float(np.median([m.lam_mult["C1"] for m in months])) * len(rows),
        cubes_c={"P_S": _resid_cube(D, rows, resid_c_S)[0], "P_M": _resid_cube(D, rows, resid_c_M)[0]},
        base_c={"P_S": base_c_S, "P_M": base_c_M},
    ))


def _simulate_Y(base_rows: np.ndarray, cube: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    D, rows = _G["D"], _G["rows"]
    src = circular_block_indices(cube.shape[0], 20, rng)
    Y = np.full_like(D.Y, np.nan)
    Y[rows] = base_rows + cube[src[_G["row_di"][rows]], _G["row_si"][rows]]
    return Y


def _agg_stat(Y: np.ndarray, stat: str) -> float:
    fx: FixedDesign = _G["fx"]
    vals = []
    for K, tr in zip(fx.K, fx.train):
        M = (K @ Y[tr])[fx.p_c:]
        if stat == "Q":
            vals.append(det_contrast(M, WLEN))
        else:
            vals.append(positive_loading(M, WLEN)[0 if stat == "P_S" else 1])
    return float(np.dot(vals, fx.weights) / fx.weights.sum())


def _inner_p(Y: np.ndarray, stat: str, n_inner: int, rng: np.random.Generator) -> float:
    D, rows = _G["D"], _G["rows"]
    obs = _agg_stat(Y, stat)
    C, X = D.C_main[rows], D.X_main[rows]
    if stat == "Q":
        f = fit_rank1_suff(_G["suff_all"].with_y(C, X, Y[rows]), _G["lam_b3"], LAM_C)
    else:
        g = 0 if stat == "P_S" else 1
        f = fit_full_row_constrained(C, X, Y[rows], _G["lam_c1"], g, 1.0 / np.sqrt(np.asarray(WLEN, float)), LAM_C)
    base = f.predict(C, X)
    cube, _, _ = _resid_cube(D, rows, Y[rows] - base)
    cnt = 0
    for _ in range(n_inner):
        cnt += _agg_stat(_simulate_Y(base, cube, rng), stat) >= obs
    return (cnt + 1) / (n_inner + 1)


def _p_gain(Y: np.ndarray, n_boot: int, seed: int) -> float:
    D, months = _G["D"], _G["months"]
    diffs, days = [], []
    for m, S0 in zip(months, _G["suff_m"]):
        tr, sc = m.train_rows, m.score_rows
        S = S0.with_y(D.C_main[tr], D.X_main[tr], Y[tr])
        b3 = fit_rank1_suff(S, m.lam_mult["B3"] * len(tr), LAM_C, n_starts=1,
                            init_b=None)
        c1 = fit_full_suff(S, m.lam_mult["C1"] * len(tr), LAM_C)
        y = Y[sc]
        l3 = ((y - b3.predict(D.C_main[sc], D.X_main[sc])) ** 2).sum(axis=1)
        l1 = ((y - c1.predict(D.C_main[sc], D.X_main[sc])) ** 2).sum(axis=1)
        diffs.append(l3 - l1)
        days.append(D.d[sc])
    _, dd = daily_mean(np.concatenate(diffs), np.concatenate(days))
    return block_bootstrap_pvalue(dd, block=20, n_boot=n_boot, seed=seed)[0]


def _job(args: tuple[str, str, np.ndarray | None, int, int, int]) -> float:
    kind, stat, M_scn, seed, n_inner, n_boot = args
    D, rows = _G["D"], _G["rows"]
    rng = np.random.default_rng(seed)
    if kind == "pred" or stat == "Q":
        base = D.C_main[rows] @ _G["gamma"] + D.X_main[rows] @ M_scn
        Y = _simulate_Y(base, _G["cube"], rng)
    else:
        Y = _simulate_Y(_G["base_c"][stat], _G["cubes_c"][stat], rng)
    if kind == "pred":
        return _p_gain(Y, n_boot, seed)
    return _inner_p(Y, stat, n_inner, rng)


def scenarios(M_b3: np.ndarray) -> list[tuple[str, str, str, np.ndarray | None]]:
    a_b = M_b3  # rank-1 estimate from real data
    boundary = M_b3.copy()
    boundary[1, :] = 0.0       # M group loading 0 -> Q = 0 and P_M = 0
    return [
        ("pred_rank0", "pred", "gain", np.zeros_like(M_b3)),
        ("pred_weak_rank1", "pred", "gain", 0.5 * a_b),
        ("pred_strong_rank1", "pred", "gain", 2.0 * a_b),
        ("struct_rank0", "struct", "Q", np.zeros_like(M_b3)),
        ("struct_weak_rank1", "struct", "Q", 0.5 * a_b),
        ("struct_direction_boundary", "struct", "Q", boundary),
        ("pos_boundary_S", "struct", "P_S", None),
        ("pos_boundary_M", "struct", "P_M", None),
    ]


def run_size(n_outer: int = 2000, n_inner: int = 199, n_boot: int = 499, workers: int = 16,
             out: Path | None = None, only: list[str] | None = None) -> dict[str, Any]:
    res: dict[str, Any] = {}
    if out is not None and out.exists() and only:
        res = json.loads(out.read_text(encoding="utf-8"))
    with ProcessPoolExecutor(max_workers=workers, mp_context=mp.get_context("fork")) as ex:  # workers inherit _G
        for name, kind, stat, M in scenarios(_G["M_b3"]):
            if only and name not in only:
                continue
            jobs = [(kind, stat, M, 50_000 + i, n_inner, n_boot) for i in range(n_outer)]
            ps = np.array(list(ex.map(_job, jobs, chunksize=8)))
            k = int((ps < 0.05).sum())
            lo, hi = binom_ci(k, n_outer)
            res[name] = {"kind": kind, "stat": stat, "n": n_outer, "rejections": k,
                         "rate": k / n_outer, "wilson95": [lo, hi], "accept": hi <= 0.07,
                         "p_quantiles": np.quantile(ps, [0.05, 0.25, 0.5, 0.75, 0.95]).tolist(),
                         "p_values": ps.round(6).tolist()}
            print(name, res[name]["rate"], res[name]["wilson95"], res[name]["accept"], flush=True)
            if out is not None:
                out.write_text(json.dumps(res, indent=2), encoding="utf-8")
    return res
