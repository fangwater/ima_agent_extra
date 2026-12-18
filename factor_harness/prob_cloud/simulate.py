"""M2A layer-1 simulations: design-matrix theory checks (PLAN §12).

Synthetic panel (days x symbols) with persistent, correlated horizon-group signals, a
common daily shock (so date-level inference matters) and known loadings on the q scale.
Each replication: fit B2/B3/C1 on the first part, score MSE on the rest, compute
  p_gain  : one-sided DM + block bootstrap on daily loss differences (B3 - C1)
  p_dir   : restricted simulation under rank(M)<=1 (B3 fit + date-block residuals -> refit C1)
  p_S+/M+ : date-block bootstrap of the training refit
and aggregates rejection rates with Wilson intervals.
"""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass, field
import json
import math
from pathlib import Path
from typing import Any

import numpy as np

from .stats import (
    binom_ci, block_bootstrap_pvalue, circular_block_indices, crps_empirical, daily_mean,
    det_contrast, dm_test, fit_full, fit_full_row_constrained, fit_rank1, fit_shared,
    intersection_union_p, positive_loading,
)

WINDOW_LENGTHS = (5, 15)


@dataclass
class Scenario:
    name: str
    Mq: list[list[float]]                 # rows S, M ; cols k1, k2 (q scale unless loading_space == "z")
    expect: str
    loading_space: str = "q"              # "z": Mq is given directly on the z (fitting) scale
    scale_coef: float = 0.0               # >0: residual scale depends on feature F (H3)
    n_days: int = 400
    n_sym: int = 60
    train_frac: float = 0.6
    signal_rho: float = 0.95              # AR(1) persistence of signals
    sm_corr: float = 0.5                  # correlation between S and M signals
    common_shock: float = 0.5             # share of residual variance common to all symbols per day


SCALE = 0.06  # per-day q-scale strength unit used by the scenarios


def scenarios() -> list[Scenario]:
    u = SCALE
    return [
        Scenario("null", [[0, 0], [0, 0]], "no H1/H2 findings"),
        Scenario("amplitude_only_round1", [[1 * u, 2 * u], [2 * u, 4 * u]], "B3 explains; H2 keeps nominal size; Q=0"),
        # H1's null (shared loading) lives on the z scale the models are fit on, so "equal strength"
        # must be symmetric there; on the q scale this matrix still has Q > 0.
        Scenario("shape_only_equal_strength", [[2 * u * 2.5, 1 * u * 2.5], [1 * u * 2.5, 2 * u * 2.5]],
                 "H1 ~ no gain; H2 detected with Q>0", loading_space="z"),
        Scenario("k1_near_zero", [[0.05 * u, 2 * u], [0.0, 3 * u]], "Q stays finite and near 0"),
        Scenario("reversed_semantics", [[1 * u, 2 * u], [2 * u, 1 * u]], "p_gain may reject but Q<0 -> no semantic support"),
        Scenario("scale_only", [[0, 0], [0, 0]], "H3 (CRPS) detects; H1/H2 null", scale_coef=0.4),
        # Astra round 4: one group with zero total loading (P_S = 0), the other positive, Q > 0.
        # Condition 3 fails -> the joint H2 test must not reject.
        Scenario("zero_total_loading_S", [[2 * u, -2 * u], [1 * u, 4 * u]], "p_S+ ~ nominal; H2 joint <= 5%"),
    ]


def _ar1(rng: np.random.Generator, n: int, m: int, rho: float) -> np.ndarray:
    x = np.empty((n, m))
    x[0] = rng.normal(size=m)
    s = math.sqrt(1 - rho * rho)
    for t in range(1, n):
        x[t] = rho * x[t - 1] + s * rng.normal(size=m)
    return x


def make_panel(sc: Scenario, rng: np.random.Generator) -> dict[str, np.ndarray]:
    n, m = sc.n_days, sc.n_sym
    zS = _ar1(rng, n, m, sc.signal_rho)
    zO = _ar1(rng, n, m, sc.signal_rho)
    XS = 0.5 * zS
    XM = 0.5 * (sc.sm_corr * zS + math.sqrt(1 - sc.sm_corr ** 2) * zO)
    XU = 0.5 * _ar1(rng, n, m, sc.signal_rho)
    F = np.abs(_ar1(rng, n, m, 0.9))
    day = np.repeat(np.arange(n), m)
    X = np.column_stack([XS.ravel(), XM.ravel()])
    C = np.column_stack([np.ones(n * m), XU.ravel()])
    Mz = np.asarray(sc.Mq, dtype=float)
    if sc.loading_space == "q":
        Mz = Mz * np.sqrt(np.asarray(WINDOW_LENGTHS, dtype=float))[None, :]
    gamma = np.array([[0.0, 0.0], [0.03, 0.03]])
    mu = C @ gamma + X @ Mz
    scale = np.exp(sc.scale_coef * (F.ravel() - F.mean()))
    scale = scale / math.sqrt(np.mean(scale ** 2))
    Y = np.empty_like(mu)
    for k in range(2):
        common = rng.normal(size=n)[day]
        idio = rng.normal(size=n * m)
        eps = math.sqrt(sc.common_shock) * common + math.sqrt(1 - sc.common_shock) * idio
        Y[:, k] = mu[:, k] + scale * eps
    return {"C": C, "X": X, "Y": Y, "day": day, "F": F.ravel(), "Mz": Mz}


def _restricted_q_pvalue(C, X, Y, day, lam, q_obs, n_sim, block, rng) -> float:
    b3 = fit_rank1(C, X, Y, lam)
    resid = Y - b3.predict(C, X)
    base = b3.predict(C, X)
    days = np.unique(day)
    rows_of = {d: np.flatnonzero(day == d) for d in days}
    nd = len(days)
    count = 0
    for _ in range(n_sim):
        idx = circular_block_indices(nd, block, rng)
        # map each original day to a resampled day's residual block (same symbol layout)
        Ys = base.copy()
        for tgt, src in zip(days, days[idx]):
            Ys[rows_of[tgt]] = base[rows_of[tgt]] + resid[rows_of[src]]
        q = det_contrast(fit_full(C, X, Ys, lam).M, WINDOW_LENGTHS)
        count += q >= q_obs
    return (count + 1) / (n_sim + 1)


def _positive_pvalues(C, X, Y, day, lam, n_sim, block, rng) -> np.ndarray:
    """p_g+ by restricted simulation at the boundary P_g = 0 (other rows free, M full rank).

    DGP: constrained C1 fit (cvec . M[g] = 0) + date-block resampled residuals; statistic: P_g of the
    unrestricted C1 refit; p = Pr*(P_g* >= P_g_obs).
    """
    cvec = 1.0 / np.sqrt(np.asarray(WINDOW_LENGTHS, dtype=float))
    P_obs = positive_loading(fit_full(C, X, Y, lam).M, WINDOW_LENGTHS)
    days = np.unique(day)
    rows_of = {d: np.flatnonzero(day == d) for d in days}
    nd = len(days)
    out = np.empty(X.shape[1])
    for g in range(X.shape[1]):
        f0 = fit_full_row_constrained(C, X, Y, lam, g, cvec)
        base = f0.predict(C, X)
        resid = Y - base
        count = 0
        for _ in range(n_sim):
            idx = circular_block_indices(nd, block, rng)
            Ys = base.copy()
            for tgt, src in zip(days, days[idx]):
                Ys[rows_of[tgt]] = base[rows_of[tgt]] + resid[rows_of[src]]
            count += positive_loading(fit_full(C, X, Ys, lam).M, WINDOW_LENGTHS)[g] >= P_obs[g]
        out[g] = (count + 1) / (n_sim + 1)
    return out


def _scale_fit(F_tr, resid_tr):
    """C2 scale: log(resid^2) ~ a + b F (per window), normalised so mean scale^2 = 1 on train."""
    A = np.column_stack([np.ones_like(F_tr), F_tr])
    coefs = []
    for k in range(resid_tr.shape[1]):
        y = np.log(resid_tr[:, k] ** 2 + 1e-12)
        coefs.append(np.linalg.lstsq(A, y, rcond=None)[0])
    return np.array(coefs)


def one_rep(sc: Scenario, seed: int, lam: float = 1.0, n_sim: int = 99, n_boot: int = 99, block: int = 20) -> dict[str, Any]:
    rng = np.random.default_rng(seed)
    p = make_panel(sc, rng)
    C, X, Y, day, F = p["C"], p["X"], p["Y"], p["day"], p["F"]
    cut = int(sc.n_days * sc.train_frac)
    tr, te = day < cut, day >= cut

    fits = {
        "B2": fit_shared(C[tr], X[tr], Y[tr], lam),
        "B3": fit_rank1(C[tr], X[tr], Y[tr], lam),
        "C1": fit_full(C[tr], X[tr], Y[tr], lam),
    }
    loss = {k: ((Y[te] - f.predict(C[te], X[te])) ** 2).sum(axis=1) for k, f in fits.items()}
    _, d_gain = daily_mean(loss["B3"] - loss["C1"], day[te])
    _, d_h1 = daily_mean(loss["B2"] - loss["B3"], day[te])
    p_gain_dm = dm_test(d_gain, lag=5)[1]
    p_gain_bb = block_bootstrap_pvalue(d_gain, block=block, n_boot=n_boot, seed=seed)[0]
    p_h1 = block_bootstrap_pvalue(d_h1, block=block, n_boot=n_boot, seed=seed + 1)[0]

    q_obs = det_contrast(fits["C1"].M, WINDOW_LENGTHS)
    p_dir = _restricted_q_pvalue(C[tr], X[tr], Y[tr], day[tr], lam, q_obs, n_sim, block, rng)
    p_pos = _positive_pvalues(C[tr], X[tr], Y[tr], day[tr], lam, n_sim, block, rng)
    p_h2 = intersection_union_p(p_gain_bb, p_dir, *p_pos)

    # H3: C1-cal (common residual scale) vs C2 (feature-driven scale), same location & residual shape
    res_tr = Y[tr] - fits["C1"].predict(C[tr], X[tr])
    mu_te = fits["C1"].predict(C[te], X[te])
    coefs = _scale_fit(F[tr], res_tr)
    crps_cal, crps_c2 = 0.0, 0.0
    d_h3 = np.zeros(int(te.sum()))
    for k in range(2):
        c_k = math.sqrt(np.mean(res_tr[:, k] ** 2))
        eps_cal = res_tr[:, k] / c_k
        s_tr = np.exp(0.5 * (coefs[k, 0] + coefs[k, 1] * F[tr]))
        norm = math.sqrt(np.mean((res_tr[:, k] / s_tr) ** 2))
        eps_c2 = res_tr[:, k] / (s_tr * norm)
        s_te = np.exp(0.5 * (coefs[k, 0] + coefs[k, 1] * F[te])) * norm
        l_cal = crps_empirical(Y[te][:, k], mu_te[:, k], c_k, eps_cal)
        l_c2 = crps_empirical(Y[te][:, k], mu_te[:, k], s_te, eps_c2)
        d_h3 += l_cal - l_c2
        crps_cal += l_cal.mean()
        crps_c2 += l_c2.mean()
    _, d_h3_day = daily_mean(d_h3, day[te])
    p_h3 = block_bootstrap_pvalue(d_h3_day, block=block, n_boot=n_boot, seed=seed + 2)[0]

    return {
        "seed": seed,
        "p_gain_dm": p_gain_dm, "p_gain_bb": p_gain_bb, "p_dir": p_dir,
        "p_S+": float(p_pos[0]), "p_M+": float(p_pos[1]), "p_H2": p_h2,
        "p_H1": p_h1, "p_H3": p_h3,
        "Q_true": det_contrast(p["Mz"], WINDOW_LENGTHS), "Q_hat": q_obs,
        "M_hat": fits["C1"].M.tolist(), "M_true": p["Mz"].tolist(),
        "mean_gain": float(d_gain.mean()), "crps_cal": crps_cal, "crps_c2": crps_c2,
    }


def _job(args):
    sc, seed, kw = args
    return one_rep(sc, seed, **kw)


def run(n_reps: dict[str, int] | None = None, workers: int = 16, out: Path | None = None,
        only: list[str] | None = None, **kw) -> dict[str, Any]:
    n_reps = n_reps or {}
    summary: dict[str, Any] = {}
    if out is not None and out.exists() and only:
        summary = json.loads(out.read_text(encoding="utf-8"))
    with ProcessPoolExecutor(max_workers=workers) as ex:
        for sc in scenarios():
            if only and sc.name not in only:
                continue
            n = n_reps.get(sc.name, 200)
            reps = list(ex.map(_job, [(sc, 10_000 + i, kw) for i in range(n)], chunksize=4))
            rej = {}
            for key in ("p_gain_dm", "p_gain_bb", "p_dir", "p_S+", "p_M+", "p_H2", "p_H1", "p_H3"):
                k = sum(r[key] < 0.05 for r in reps)
                lo, hi = binom_ci(k, n)
                rej[key] = {"rate": k / n, "ci95": [lo, hi]}
            Mh = np.array([r["M_hat"] for r in reps])
            Mt = np.array(reps[0]["M_true"])
            qh = np.array([r["Q_hat"] for r in reps])
            summary[sc.name] = {
                "scenario": asdict(sc), "n_reps": n, "rejection_rate_at_5pct": rej,
                "Q_true": reps[0]["Q_true"],
                "Q_hat_mean": float(qh.mean()), "Q_hat_sd": float(qh.std()),
                "Q_sign_positive_share": float((qh > 0).mean()),
                "M_bias": (Mh.mean(axis=0) - Mt).tolist(),
                "M_rmse": np.sqrt(((Mh - Mt) ** 2).mean(axis=0)).tolist(),
                "M_sign_recovery": float(((np.sign(Mh) == np.sign(Mt)) | (Mt == 0)).mean()),
            }
    if out is not None:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


if __name__ == "__main__":  # pragma: no cover
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--reps", type=int, default=200)
    ap.add_argument("--size-reps", type=int, default=500)
    ap.add_argument("--workers", type=int, default=16)
    ap.add_argument("--out", type=Path, default=Path("research/view-prob-cloud-v1/sim_layer1.json"))
    ap.add_argument("--only", nargs="*", default=None)
    a = ap.parse_args()
    reps = {s.name: a.reps for s in scenarios()}
    reps["null"] = reps["amplitude_only_round1"] = a.size_reps
    s = run(reps, workers=a.workers, out=a.out, only=a.only)
    for name, v in s.items():
        r = v["rejection_rate_at_5pct"]
        print(f"{name:28s} H1={r['p_H1']['rate']:.3f} gain={r['p_gain_bb']['rate']:.3f} "
              f"dir={r['p_dir']['rate']:.3f} H2={r['p_H2']['rate']:.3f} H3={r['p_H3']['rate']:.3f} "
              f"Q_true={v['Q_true']:.4f} Q_hat={v['Q_hat_mean']:.4f}±{v['Q_hat_sd']:.4f}")
