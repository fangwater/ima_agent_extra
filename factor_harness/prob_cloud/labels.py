"""Labels on the full-market trading calendar (PLAN §3).

Clock (verified against `long_horizon_cache.py`): `exec_ret_1d[d] = close_1459(d) / close_1459(d-1) - 1`
on the contract that was dominant on d-1, i.e. returns are labelled by their END day.
Signal day T uses information before (T-1) 20:55, the position is opened at T 14:59 (lag 1),
so window k=(a, b) earns exec_ret_1d[T+a .. T+b].
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Mapping, Sequence

import numpy as np
import pandas as pd

WINDOWS: dict[str, tuple[int, int]] = {"k1": (1, 5), "k2": (6, 20), "k3": (21, 60)}
MAIN_WINDOWS = ("k1", "k2")
SIGMA_HALFLIFE = 30
SIGMA_MIN_OBS = 20


def window_len(k: str) -> int:
    a, b = WINDOWS[k]
    return b - a + 1


@dataclass
class LabelPanel:
    days: list[str]
    symbols: list[str]
    logret: np.ndarray            # [day, sym], NaN when missing
    sigma: np.ndarray             # [day, sym], EWMA vol from returns <= T-1
    r: dict[str, np.ndarray]      # window log returns indexed by signal day T
    z: dict[str, np.ndarray]      # r / (sigma * sqrt(len))
    q: dict[str, np.ndarray]      # z / sqrt(len) (per-day strength scale)
    mature_idx: dict[str, int]    # label of T matures at day index T + b

    def to_long(self, windows: Sequence[str] = tuple(WINDOWS)) -> pd.DataFrame:
        nd, ns = self.logret.shape
        out = pd.DataFrame({
            "d": np.repeat(np.arange(nd), ns),
            "symbol": np.tile(np.array(self.symbols), nd),
            "sigma": self.sigma.ravel(),
        })
        for k in windows:
            out[f"r_{k}"] = self.r[k].ravel()
            out[f"z_{k}"] = self.z[k].ravel()
            out[f"q_{k}"] = self.q[k].ravel()
            out[f"mature_d_{k}"] = out["d"] + self.mature_idx[k]
        out["trading_day"] = np.array(self.days)[out["d"].to_numpy()]
        return out


def ewma_sigma_prev(logret: np.ndarray, halflife: float = SIGMA_HALFLIFE, min_obs: int = SIGMA_MIN_OBS) -> np.ndarray:
    """sigma[T] = sqrt(EWMA of r^2 over returns at days <= T-1), NaN-skipping, zero-mean."""
    df = pd.DataFrame(logret ** 2)
    ew = df.ewm(halflife=halflife, ignore_na=True, min_periods=min_obs).mean()
    sig = np.sqrt(ew.to_numpy())
    out = np.full_like(sig, np.nan)
    out[1:] = sig[:-1]
    return out


def forward_window_sum(logret: np.ndarray, a: int, b: int) -> np.ndarray:
    """S[T] = sum logret[T+a..T+b]; NaN if any day missing or beyond the calendar."""
    nd, ns = logret.shape
    finite = np.isfinite(logret)
    x = np.where(finite, logret, 0.0)
    cs = np.vstack([np.zeros((1, ns)), np.cumsum(x, axis=0)])
    cn = np.vstack([np.zeros((1, ns), dtype=np.int64), np.cumsum(~finite, axis=0)])
    out = np.full((nd, ns), np.nan)
    T = np.arange(nd)
    lo, hi = T + a, T + b + 1
    ok = hi <= nd
    Tv = T[ok]
    s = cs[hi[ok]] - cs[lo[ok]]
    miss = cn[hi[ok]] - cn[lo[ok]]
    out[Tv] = np.where(miss == 0, s, np.nan)
    return out


def trailing_sum_prev(logret: np.ndarray, n: int) -> np.ndarray:
    """Past n-day log return ending at T-1 (for W0 controls); NaN if any day missing."""
    return forward_window_sum(logret, -n, -1) if n > 0 else np.zeros_like(logret)


def build_labels(
    panel: pd.DataFrame,
    days: Sequence[str],
    windows: Mapping[str, tuple[int, int]] = WINDOWS,
) -> LabelPanel:
    """panel: long frame with trading_day, symbol, exec_ret_1d (simple return)."""
    days = list(days)
    symbols = sorted(panel["symbol"].unique())
    piv = panel.pivot_table(index="trading_day", columns="symbol", values="exec_ret_1d", aggfunc="first")
    piv = piv.reindex(index=days, columns=symbols)
    simple = piv.to_numpy(dtype=float)
    with np.errstate(invalid="ignore"):
        logret = np.where(np.isfinite(simple) & (simple > -1.0), np.log1p(simple), np.nan)
    sigma = ewma_sigma_prev(logret)
    r, z, q, mat = {}, {}, {}, {}
    for k, (a, b) in windows.items():
        L = b - a + 1
        r[k] = forward_window_sum(logret, a, b)
        with np.errstate(invalid="ignore", divide="ignore"):
            z[k] = r[k] / (sigma * math.sqrt(L))
        q[k] = z[k] / math.sqrt(L)
        mat[k] = b
    return LabelPanel(days, symbols, logret, sigma, r, z, q, mat)


def load_market_panel() -> tuple[pd.DataFrame, list[str]]:
    from ..long_horizon_cache import CACHE_PARQUET_PATH

    df = pd.read_parquet(CACHE_PARQUET_PATH, columns=["trading_day", "symbol", "exec_ret_1d"])
    days = sorted(df["trading_day"].unique())
    return df, days


def common_mask(long: pd.DataFrame, windows: Sequence[str] = MAIN_WINDOWS, fit_cutoff_d: int | None = None) -> pd.Series:
    """Rows where every main-window label exists (and, if given, matured strictly before the cutoff)."""
    m = pd.Series(True, index=long.index)
    for k in windows:
        m &= long[f"z_{k}"].notna()
        if fit_cutoff_d is not None:
            m &= long[f"mature_d_{k}"] < fit_cutoff_d
    return m
