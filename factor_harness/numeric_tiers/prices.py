"""Fixed-contract price paths from exchange EOD files (PLAN v2 §3).

* dominant(d, sym) = instrument with the largest volume on day d (ties: larger open interest)
* held return r_d  = close_d(dom_{d-1}) / close_{d-1}(dom_{d-1}) - 1   -> sigma_T (EWMA, <= T-1)
* for an event at signal day T: contract c = dom_{T-1}; path = closes of c on the calendar days
  T-5 .. T+20 (NaN when c has no quote that day).
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

EOD_DIR = Path("/mnt/nvme-raid0-28t/fanghaizhou/cn_futures_data/roll/result")
EXCHANGES = ("xsge", "xdce", "xzce", "xsie", "xgfe")
SIGMA_HALFLIFE = 30
SIGMA_MIN_OBS = 20


@dataclass
class EodPanel:
    days: list[str]
    day_index: dict[str, int]
    close: dict[tuple[str, str], np.ndarray]     # (symbol, instrument) -> closes on calendar
    dom: dict[str, list[str | None]]             # symbol -> dominant instrument per day
    sigma: dict[str, np.ndarray]                 # symbol -> sigma_T (daily log), PIT
    held: dict[str, np.ndarray]                  # symbol -> held (rolling) log return per day

    def contract_for(self, sym: str, T: int) -> str | None:
        if T < 1:
            return None
        return self.dom.get(sym, [None] * len(self.days))[T - 1]

    def path(self, sym: str, inst: str, T: int, lo: int, hi: int) -> np.ndarray:
        """Closes of `inst` at day offsets lo..hi relative to T (NaN outside calendar / no quote)."""
        arr = self.close.get((sym, inst))
        out = np.full(hi - lo + 1, np.nan)
        if arr is None:
            return out
        for j, off in enumerate(range(lo, hi + 1)):
            k = T + off
            if 0 <= k < len(arr):
                out[j] = arr[k]
        return out


def load_eod(symbols: set[str], min_day: str = "2024-06-01") -> EodPanel:
    frames = []
    for ex in EXCHANGES:
        fp = EOD_DIR / f"{ex}_eod.csv"
        d = pd.read_csv(fp, usecols=["trad_day", "product_id", "instrument_id", "open_int", "volume", "close"])
        d = d[(d["trad_day"] >= min_day) & d["product_id"].str.upper().isin(symbols)]
        frames.append(d)
    df = pd.concat(frames, ignore_index=True)
    df["symbol"] = df["product_id"].str.upper()
    df["inst"] = df["instrument_id"].str.lower()
    df = df[np.isfinite(df["close"]) & (df["close"] > 0)]
    days = sorted(df["trad_day"].unique())
    didx = {d: i for i, d in enumerate(days)}
    df["di"] = df["trad_day"].map(didx)

    close: dict[tuple[str, str], np.ndarray] = {}
    for (sym, inst), g in df.groupby(["symbol", "inst"], sort=False):
        a = np.full(len(days), np.nan)
        a[g["di"].to_numpy()] = g["close"].to_numpy(dtype=float)
        close[(sym, inst)] = a

    dom: dict[str, list[str | None]] = {}
    sigma: dict[str, np.ndarray] = {}
    held: dict[str, np.ndarray] = {}
    df = df.sort_values(["symbol", "di", "volume", "open_int"], ascending=[True, True, False, False])
    top = df.drop_duplicates(["symbol", "di"])
    for sym, g in top.groupby("symbol"):
        lst: list[str | None] = [None] * len(days)
        for di, inst, vol in zip(g["di"], g["inst"], g["volume"]):
            if vol and vol > 0:
                lst[int(di)] = inst
        dom[sym] = lst
        r = np.full(len(days), np.nan)
        for d in range(1, len(days)):
            c = lst[d - 1]
            if c is None:
                continue
            a = close.get((sym, c))
            if a is not None and np.isfinite(a[d]) and np.isfinite(a[d - 1]):
                r[d] = np.log(a[d] / a[d - 1])
        ew = pd.Series(r ** 2).ewm(halflife=SIGMA_HALFLIFE, ignore_na=True, min_periods=SIGMA_MIN_OBS).mean()
        s = np.sqrt(ew.to_numpy())
        sig = np.full(len(days), np.nan)
        sig[1:] = s[:-1]                      # sigma_T uses returns <= T-1
        sigma[sym] = sig
        held[sym] = r
    return EodPanel(days, didx, close, dom, sigma, held)
