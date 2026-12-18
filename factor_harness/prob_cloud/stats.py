"""Model and inference primitives for PLAN §5-§9 (M2A).

Location models share one form for every window k:
    mu_k = C @ gamma_k + X @ M[:, k]
C = controls (identical across compared models), X = explicit horizon-group signals.
  * shared (B2): M[:, k] = beta_k * 1          (all groups share one loading)
  * rank1  (B3): rank(M) <= 1                  (M = a b^T)
  * full   (C1): M unconstrained
All models use the same ridge penalty lam * ||M||_F^2 on the signal loadings and
lam_c * ||gamma||^2 on controls.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Callable, Literal, Sequence

import numpy as np

Kind = Literal["shared", "rank1", "full"]


@dataclass
class LocationFit:
    kind: Kind
    gamma: np.ndarray   # [p_c, K]
    M: np.ndarray       # [p_x, K]
    n_iter: int = 0

    def predict(self, C: np.ndarray, X: np.ndarray) -> np.ndarray:
        return C @ self.gamma + X @ self.M


def _ridge(A: np.ndarray, y: np.ndarray, pen: np.ndarray) -> np.ndarray:
    G = A.T @ A + np.diag(pen)
    return np.linalg.solve(G, A.T @ y)


def fit_full(C: np.ndarray, X: np.ndarray, Y: np.ndarray, lam: float, lam_c: float = 1e-6) -> LocationFit:
    A = np.hstack([C, X])
    pen = np.r_[np.full(C.shape[1], lam_c), np.full(X.shape[1], lam)]
    coef = _ridge(A, Y, pen)
    return LocationFit("full", coef[: C.shape[1]], coef[C.shape[1]:])


def fit_shared(C: np.ndarray, X: np.ndarray, Y: np.ndarray, lam: float, lam_c: float = 1e-6) -> LocationFit:
    s = X.sum(axis=1, keepdims=True)
    A = np.hstack([C, s])
    # ||M||_F^2 = p_x * beta^2 for M = beta * 1
    pen = np.r_[np.full(C.shape[1], lam_c), lam * X.shape[1]]
    coef = _ridge(A, Y, pen)
    beta = coef[C.shape[1]:]                        # [1, K]
    return LocationFit("shared", coef[: C.shape[1]], np.repeat(beta, X.shape[1], axis=0))


@dataclass
class Suff:
    """Sufficient statistics for the location models (fixed design, possibly many Y)."""
    CtC: np.ndarray
    CtX: np.ndarray
    XtX: np.ndarray
    CtY: np.ndarray
    XtY: np.ndarray
    YtY: np.ndarray      # per-column sum of squares

    @staticmethod
    def of(C: np.ndarray, X: np.ndarray, Y: np.ndarray) -> "Suff":
        return Suff(C.T @ C, C.T @ X, X.T @ X, C.T @ Y, X.T @ Y, (Y ** 2).sum(axis=0))

    def with_y(self, C: np.ndarray, X: np.ndarray, Y: np.ndarray) -> "Suff":
        return Suff(self.CtC, self.CtX, self.XtX, C.T @ Y, X.T @ Y, (Y ** 2).sum(axis=0))


def fit_full_suff(S: Suff, lam: float, lam_c: float = 1e-6) -> LocationFit:
    pc, px = S.CtX.shape
    G = np.block([[S.CtC, S.CtX], [S.CtX.T, S.XtX]])
    G = G + np.diag(np.r_[np.full(pc, lam_c), np.full(px, lam)])
    coef = np.linalg.solve(G, np.vstack([S.CtY, S.XtY]))
    return LocationFit("full", coef[:pc], coef[pc:])


def _rank1_objective(S: Suff, g: np.ndarray, a: np.ndarray, b: np.ndarray, lam: float, lam_c: float) -> float:
    tot = 0.0
    Xa_X_a = a @ S.XtX @ a
    for k in range(len(b)):
        gk = g[:, k]
        tot += (S.YtY[k] - 2 * gk @ S.CtY[:, k] - 2 * b[k] * (a @ S.XtY[:, k])
                + gk @ S.CtC @ gk + 2 * b[k] * (gk @ S.CtX @ a) + b[k] ** 2 * Xa_X_a)
    return float(tot + lam * (a @ a) * (b @ b) + lam_c * (g ** 2).sum())


def fit_rank1_suff(
    S: Suff, lam: float, lam_c: float = 1e-6, max_iter: int = 500, tol: float = 1e-10,
    n_starts: int = 3, seed: int = 0, init_b: np.ndarray | None = None,
) -> LocationFit:
    """min sum_k ||Y_k - C g_k - b_k X a||^2 + lam ||a||^2 ||b||^2 + lam_c ||G||^2 via ALS.

    Multiple starts (SVD of the full solution + random, or a given warm start) guard against
    poor local optima. Can represent b = (0, b2): no first-window normalisation is imposed.
    """
    pc, px = S.CtX.shape
    K = S.CtY.shape[1]
    if init_b is not None:
        starts = [np.asarray(init_b, dtype=float)]
    else:
        full = fit_full_suff(S, lam, lam_c)
        _, Sv, Vt = np.linalg.svd(full.M, full_matrices=False)
        rng = np.random.default_rng(seed)
        starts = [Vt[0] * Sv[0]] + [rng.normal(size=K) for _ in range(n_starts - 1)]

    best: tuple[float, np.ndarray, np.ndarray, np.ndarray, int] | None = None
    for b in starts:
        b = np.asarray(b, dtype=float).copy()
        if np.allclose(b, 0):
            b = np.ones(K)
        prev = math.inf
        g = np.zeros((pc, K))
        a = np.zeros(px)
        it = 0
        for it in range(1, max_iter + 1):
            # (1) given b: joint solve for (g_1..g_K, a)
            dim = pc * K + px
            G = np.zeros((dim, dim))
            rhs = np.zeros(dim)
            for k in range(K):
                sl = slice(k * pc, (k + 1) * pc)
                G[sl, sl] += S.CtC
                G[sl, pc * K:] += b[k] * S.CtX
                G[pc * K:, sl] += b[k] * S.CtX.T
                G[pc * K:, pc * K:] += b[k] ** 2 * S.XtX
                rhs[sl] += S.CtY[:, k]
                rhs[pc * K:] += b[k] * S.XtY[:, k]
            G[: pc * K, : pc * K] += lam_c * np.eye(pc * K)
            G[pc * K:, pc * K:] += lam * (b @ b) * np.eye(px)
            sol = np.linalg.solve(G, rhs)
            g = sol[: pc * K].reshape(K, pc).T
            a = sol[pc * K:]
            # (2) given a: per-window solve for (g_k, b_k) on design [C, Xa]
            CtXa = S.CtX @ a
            G2 = np.block([[S.CtC, CtXa[:, None]], [CtXa[None, :], np.array([[a @ S.XtX @ a]])]])
            G2 = G2 + np.diag(np.r_[np.full(pc, lam_c), lam * (a @ a)])
            rhs2 = np.vstack([S.CtY, (a @ S.XtY)[None, :]])
            coef = np.linalg.solve(G2, rhs2)
            g, b = coef[:pc], coef[pc]
            obj = _rank1_objective(S, g, a, b, lam, lam_c)
            if prev - obj <= tol * max(1.0, abs(prev)):
                break
            prev = obj
        cand = (_rank1_objective(S, g, a, b, lam, lam_c), g, a, b, it)
        if best is None or cand[0] < best[0]:
            best = cand
    assert best is not None
    _, g, a, b, it = best
    nb = np.linalg.norm(b)
    if nb > 0:
        sgn = 1.0 if b.sum() >= 0 else -1.0
        a, b = a * nb * sgn, b / nb * sgn
    return LocationFit("rank1", g, np.outer(a, b), it)


def fit_rank1(
    C: np.ndarray, X: np.ndarray, Y: np.ndarray, lam: float, lam_c: float = 1e-6,
    max_iter: int = 500, tol: float = 1e-10, n_starts: int = 3, seed: int = 0,
) -> LocationFit:
    return fit_rank1_suff(Suff.of(C, X, Y), lam, lam_c, max_iter, tol, n_starts, seed)


def fit_full_row_constrained(
    C: np.ndarray, X: np.ndarray, Y: np.ndarray, lam: float, row: int, cvec: Sequence[float],
    lam_c: float = 1e-6,
) -> LocationFit:
    """Full (unconstrained-rank) fit subject to the linear restriction cvec . M[row, :] = 0.

    Used for the positive-loading null P_g = 0 (PLAN §9.2, Astra round 4): the restricted row is
    M[row] = t * v with v orthogonal to cvec; all other rows and controls stay free per window.
    """
    c = np.asarray(cvec, dtype=float)
    K = Y.shape[1]
    assert K == 2, "row restriction implemented for two windows"
    v = np.array([c[1], -c[0]])
    v = v / np.linalg.norm(v)
    pc, px = C.shape[1], X.shape[1]
    others = [j for j in range(px) if j != row]
    Xo, xr = X[:, others], X[:, row]
    blk = pc + len(others)
    dim = blk * K + 1
    G = np.zeros((dim, dim))
    rhs = np.zeros(dim)
    A = np.hstack([C, Xo])
    AtA, Atx, xtx = A.T @ A, A.T @ xr, xr @ xr
    for k in range(K):
        sl = slice(k * blk, (k + 1) * blk)
        G[sl, sl] += AtA
        G[sl, -1] += v[k] * Atx
        G[-1, sl] += v[k] * Atx
        G[-1, -1] += v[k] ** 2 * xtx
        rhs[sl] += A.T @ Y[:, k]
        rhs[-1] += v[k] * (xr @ Y[:, k])
    pen = np.r_[np.tile(np.r_[np.full(pc, lam_c), np.full(len(others), lam)], K), lam * (v @ v)]
    sol = np.linalg.solve(G + np.diag(pen), rhs)
    gamma = np.zeros((pc, K))
    M = np.zeros((px, K))
    for k in range(K):
        th = sol[k * blk:(k + 1) * blk]
        gamma[:, k] = th[:pc]
        M[others, k] = th[pc:]
    M[row] = sol[-1] * v
    return LocationFit("full", gamma, M)


FITTERS: dict[str, Callable[..., LocationFit]] = {"shared": fit_shared, "rank1": fit_rank1, "full": fit_full}


# ---------------------------------------------------------------------------
# H2 shape statistics (q scale)
# ---------------------------------------------------------------------------

def q_scale(M: np.ndarray, window_lengths: Sequence[int]) -> np.ndarray:
    """Convert z-scale loadings to per-day q-scale loadings: column k divided by sqrt(|k|)."""
    return M / np.sqrt(np.asarray(window_lengths, dtype=float))[None, :]


def det_contrast(M: np.ndarray, window_lengths: Sequence[int] = (5, 15), rows: tuple[int, int] = (0, 1)) -> float:
    """Q_SM = Mq[S,1] Mq[M,2] - Mq[S,2] Mq[M,1]; zero under pure amplitude differences."""
    Mq = q_scale(M, window_lengths)
    s, m = rows
    return float(Mq[s, 0] * Mq[m, 1] - Mq[s, 1] * Mq[m, 0])


def positive_loading(M: np.ndarray, window_lengths: Sequence[int] = (5, 15)) -> np.ndarray:
    """P_g = M[g,k1]/sqrt(5) + M[g,k2]/sqrt(15) for every row g."""
    return q_scale(M, window_lengths).sum(axis=1)


def aggregate_monthly(stats: Sequence[float], weights: Sequence[float]) -> float:
    """Weighted mean of per-refit statistics (never the statistic of an averaged matrix)."""
    w = np.asarray(weights, dtype=float)
    return float(np.dot(np.asarray(stats, dtype=float), w) / w.sum())


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------

def mse_loss(y: np.ndarray, mu: np.ndarray) -> np.ndarray:
    return (y - mu) ** 2


def crps_empirical(y: np.ndarray, mu: np.ndarray, scale: np.ndarray | float, eps: np.ndarray) -> np.ndarray:
    """Exact CRPS of the predictive mu + scale * eps_j (j = 1..m equally weighted) at y.

    CRPS = mean_j |x_j - y| - 0.5 * mean_{i,j} |x_i - x_j|, computed in O(n log m).
    """
    e = np.sort(np.asarray(eps, dtype=float))
    m = len(e)
    y = np.asarray(y, dtype=float)
    mu = np.broadcast_to(np.asarray(mu, dtype=float), y.shape)
    sc = np.broadcast_to(np.asarray(scale, dtype=float), y.shape)
    u = (y - mu) / sc                               # standardised observation
    cs = np.r_[0.0, np.cumsum(e)]
    j = np.searchsorted(e, u, side="right")         # count of e <= u
    term1 = (j * u - cs[j]) + ((cs[m] - cs[j]) - (m - j) * u)
    term1 = term1 / m
    i = np.arange(1, m + 1)
    gini = 2.0 * np.sum((2 * i - m - 1) * e) / (m * m)   # E|e - e'|
    return sc * (term1 - 0.5 * gini)


def daily_mean(values: np.ndarray, day: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Average a per-(day, symbol) quantity within each day; returns (unique days, means)."""
    u, inv = np.unique(day, return_inverse=True)
    s = np.bincount(inv, weights=values)
    c = np.bincount(inv)
    return u, s / c


# ---------------------------------------------------------------------------
# Inference
# ---------------------------------------------------------------------------

def newey_west_se(x: np.ndarray, lag: int) -> float:
    x = np.asarray(x, dtype=float)
    n = len(x)
    e = x - x.mean()
    v = e @ e / n
    for L in range(1, min(lag, n - 1) + 1):
        w = 1.0 - L / (lag + 1.0)
        v += 2.0 * w * (e[L:] @ e[:-L]) / n
    return math.sqrt(max(v, 0.0) / n)


def dm_test(diff: np.ndarray, lag: int) -> tuple[float, float]:
    """One-sided DM on a daily loss-difference series (H1: mean > 0). Returns (t, p)."""
    from scipy.stats import norm

    se = newey_west_se(diff, lag)
    t = float(np.mean(diff) / se) if se > 0 else 0.0
    return t, float(1.0 - norm.cdf(t))


def circular_block_indices(n: int, block: int, rng: np.random.Generator) -> np.ndarray:
    n_blocks = int(math.ceil(n / block))
    starts = rng.integers(0, n, size=n_blocks)
    idx = (starts[:, None] + np.arange(block)[None, :]) % n
    return idx.ravel()[:n]


def block_bootstrap_pvalue(diff: np.ndarray, block: int = 20, n_boot: int = 2000, seed: int = 0) -> tuple[float, np.ndarray]:
    """One-sided p for mean(diff) > 0 using the centred circular block bootstrap."""
    rng = np.random.default_rng(seed)
    d = np.asarray(diff, dtype=float)
    m = d.mean()
    boots = np.array([d[circular_block_indices(len(d), block, rng)].mean() for _ in range(n_boot)])
    p = float((np.sum(boots - m >= m) + 1) / (n_boot + 1))
    return p, boots


def holm(pvals: Sequence[float]) -> np.ndarray:
    p = np.asarray(pvals, dtype=float)
    order = np.argsort(p)
    m = len(p)
    adj = np.empty(m)
    running = 0.0
    for r, i in enumerate(order):
        running = max(running, (m - r) * p[i])
        adj[i] = min(1.0, running)
    return adj


def intersection_union_p(*pvals: float) -> float:
    """Joint H2 decision: all one-sided component nulls must be rejected -> max p."""
    return float(max(pvals))


def binom_ci(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """Wilson interval for an empirical rejection rate."""
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    den = 1 + z * z / n
    c = (p + z * z / (2 * n)) / den
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return (c - h, c + h)
