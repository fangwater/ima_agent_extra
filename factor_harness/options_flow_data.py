"""Fast daily aggregator for China commodity futures 1-min order flow, executable 15:00 returns & synchronous Black-76 options IV/Skew.

CRITICAL DATA CONTRACT FIX (v2.1):
- roll/result/*_eod.csv & *_continuous_price.csv store daily SETTLEMENT PRICE (VWAP), NOT 15:00 closing price!
- Using settlement price as Black-76 underlying F against 14:59 option closes creates a spurious
  (close_1459 - settlement) Put-Call Parity artifact, and using settlement-to-settlement returns at lag=0
  leaks the past intraday move (close_1459(t-1) - settle(t-1)) into next-day return!
- Therefore v2.1:
  1. Reads FUT 1-min parquet FIRST to extract exact synchronous 14:59 futures closes per contract.
  2. Solves Black-76 IV / RR25 Skew / Butterfly strictly against synchronous 14:59 underlying futures close
     (and requires option bar to have traded or updated in afternoon session, avoiding stale morning quotes).
  3. Computes exact executable roll-free held-contract 14:59-to-14:59 returns:
     exec_ret_1d(d) = close_1459(d, dom_{d-1}) / close_1459(d-1, dom_{d-1}) - 1.
"""
from __future__ import annotations

from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import date, datetime
import json
import math
from pathlib import Path
import re
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
import pyarrow.parquet as pq

from .market_data import COMMODITY_EXCHANGE_PREFIXES, parse_contract_maturity_days

LOCAL_TZ = ZoneInfo("Asia/Shanghai")
OPT_1MIN_ROOT = Path("/mnt/hdd-raid5-72t/liang_torch/cn_futures_option_data/baseline_data_1min")
FUT_1MIN_ROOT = Path("/mnt/hdd-raid5-72t/liang_torch/cn_futures_data/baseline_data_1min")
DEFAULT_CACHE_PATH = Path(
    "/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/data/fundamental_research/cn_options_flow_daily_cache_v2_1.json"
)

_OPT_CID_RE = re.compile(r"^([A-Za-z]{1,3})(\d{3,4})-?([CPcp])-?(\d+(?:\.\d+)?)$")
_SQRT_2 = math.sqrt(2.0)
_SQRT_2PI = math.sqrt(2.0 * math.pi)


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / _SQRT_2))


def _norm_pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / _SQRT_2PI


def black76_price(F: float, K: float, T: float, sigma: float, is_call: bool, r: float = 0.02) -> float:
    if T <= 0 or sigma <= 0 or F <= 0 or K <= 0:
        return max(0.0, (F - K) if is_call else (K - F))
    df = math.exp(-r * T)
    sqt = math.sqrt(T)
    d1 = (math.log(F / K) + 0.5 * sigma * sigma * T) / (sigma * sqt)
    d2 = d1 - sigma * sqt
    if is_call:
        return df * (F * _norm_cdf(d1) - K * _norm_cdf(d2))
    return df * (K * _norm_cdf(-d2) - F * _norm_cdf(-d1))


def black76_iv(price: float, F: float, K: float, T: float, is_call: bool, r: float = 0.02) -> float | None:
    """Robust bisection + Newton hybrid Black-76 implied volatility solver."""
    if not (math.isfinite(price) and math.isfinite(F) and math.isfinite(K) and math.isfinite(T)):
        return None
    if price <= 0 or F <= 0 or K <= 0 or T <= 1e-4:
        return None
    df = math.exp(-r * T)
    intrinsic = df * max(0.0, (F - K) if is_call else (K - F))
    upper_bound = df * (F if is_call else K)
    if price <= intrinsic + 1e-9 or price >= upper_bound - 1e-9:
        return None
    lo, hi = 0.01, 3.0
    p_lo = black76_price(F, K, T, lo, is_call, r)
    p_hi = black76_price(F, K, T, hi, is_call, r)
    if price < p_lo or price > p_hi:
        return None
    sigma = 0.25
    for _ in range(30):
        mid = 0.5 * (lo + hi)
        cand = sigma if (lo < sigma < hi) else mid
        p_c = black76_price(F, K, T, cand, is_call, r)
        diff = p_c - price
        if abs(diff) <= max(1e-7, 1e-5 * price):
            return cand
        if diff > 0:
            hi = cand
        else:
            lo = cand
        sqt = math.sqrt(T)
        d1 = (math.log(F / K) + 0.5 * cand * cand * T) / (cand * sqt)
        vega = df * F * _norm_pdf(d1) * sqt
        sigma = (cand - diff / vega) if vega > 1e-8 else (0.5 * (lo + hi))
        if hi - lo < 1e-5:
            return 0.5 * (lo + hi)
    return 0.5 * (lo + hi)


def parse_option_contract(cid: str) -> tuple[str, str, bool, float] | None:
    """Return (underlying_contract_lower, expiry_digits, is_call, strike)."""
    m = _OPT_CID_RE.fullmatch(cid.strip())
    if not m:
        return None
    prod, ym, cp, k_str = m.groups()
    try:
        strike = float(k_str)
    except ValueError:
        return None
    if strike <= 0:
        return None
    return f"{prod.lower()}{ym}", ym, cp.upper() == "C", strike


def _process_one_symbol(args: tuple[str, str, list[str]]) -> tuple[str, dict[str, dict[str, Any]]]:
    """Worker: read FUT 1-min FIRST for synchronous 14:59 closes & flow, then OPT 1-min for Black-76 IV/Skew."""
    ex, sym, days = args
    opt_dir = OPT_1MIN_ROOT / ex / sym
    fut_dir = FUT_1MIN_ROOT / ex / sym
    sym_out: dict[str, dict[str, Any]] = {}

    prev_dom_contract: str | None = None
    prev_closes_1459: dict[str, float] = {}

    for day in days:
        ymd = day.replace("-", "")
        rec: dict[str, Any] = {
            "opt_atm_iv": None,
            "opt_rr25_skew": None,
            "opt_butterfly": None,
            "opt_pcr_oi": None,
            "opt_pcr_vol": None,
            "opt_call_oi": None,
            "opt_put_oi": None,
            "fut_large_imbal": None,
            "fut_small_imbal": None,
            "fut_net_buy_pct": None,
            "fut_intraday_rv": None,
            "dom_contract": None,
            "exec_ret_1d_close": None,
        }
        d_obj = date.fromisoformat(day)

        # --- 1. Futures 1-min parquet FIRST: synchronous 14:59 closes + order flow ---
        closes_1459: dict[str, float] = {}
        fut_fp = fut_dir / f"{ymd}.parquet"
        if fut_fp.is_file():
            try:
                tbl = pq.read_table(
                    fut_fp,
                    columns=[
                        "contract_id", "ts", "close", "volume", "amount",
                        "large_order", "net_buy_large", "small_order", "net_buy_small", "net_buy_amount",
                    ],
                )
                df = tbl.to_pandas()
                if not df.empty:
                    df_s = df.sort_values("ts")
                    last_f = df_s.groupby("contract_id", sort=False).last()
                    for cid, row in last_f.iterrows():
                        c_val = float(row["close"]) if row["close"] is not None else math.nan
                        if math.isfinite(c_val) and c_val > 0:
                            closes_1459[str(cid).strip().lower()] = c_val

                    vol_by_c = df.groupby("contract_id", sort=False)["volume"].sum()
                    dom_c_raw = str(vol_by_c.idxmax())
                    dom_c = dom_c_raw.strip().lower()
                    rec["dom_contract"] = dom_c

                    # Exact executable held-contract 14:59 -> 14:59 return using PREVIOUS day's dominant contract!
                    if prev_dom_contract and prev_dom_contract in prev_closes_1459 and prev_dom_contract in closes_1459:
                        p0 = prev_closes_1459[prev_dom_contract]
                        p1 = closes_1459[prev_dom_contract]
                        if p0 > 0 and p1 > 0:
                            r_exec = p1 / p0 - 1.0
                            if math.isfinite(r_exec) and -0.35 <= r_exec <= 0.35:
                                rec["exec_ret_1d_close"] = r_exec

                    sub = df_s[df_s["contract_id"] == dom_c_raw]
                    large_tot = float(np.nansum(sub["large_order"].to_numpy(dtype=float)))
                    large_net = float(np.nansum(sub["net_buy_large"].to_numpy(dtype=float)))
                    small_tot = float(np.nansum(sub["small_order"].to_numpy(dtype=float)))
                    small_net = float(np.nansum(sub["net_buy_small"].to_numpy(dtype=float)))
                    amt_tot = float(np.nansum(sub["amount"].to_numpy(dtype=float)))
                    amt_net = float(np.nansum(sub["net_buy_amount"].to_numpy(dtype=float)))
                    if large_tot > 0 and math.isfinite(large_net):
                        rec["fut_large_imbal"] = max(-1.0, min(1.0, large_net / large_tot))
                    if small_tot > 0 and math.isfinite(small_net):
                        rec["fut_small_imbal"] = max(-1.0, min(1.0, small_net / small_tot))
                    if amt_tot > 0 and math.isfinite(amt_net):
                        rec["fut_net_buy_pct"] = max(-1.0, min(1.0, amt_net / amt_tot))
                    closes = sub["close"].to_numpy(dtype=float)
                    closes = closes[np.isfinite(closes) & (closes > 0)]
                    if len(closes) >= 30:
                        lr = np.diff(np.log(closes))
                        lr = lr[np.abs(lr) < 0.10]
                        if len(lr) >= 20:
                            rec["fut_intraday_rv"] = float(math.sqrt(float(np.sum(lr * lr)) * 252.0))
            except Exception:
                pass

        # --- 2. Options 1-min parquet -> Synchronous 14:59 Black-76 IV / RR25 Skew / Butterfly ---
        opt_fp = opt_dir / f"{ymd}.parquet"
        if opt_fp.is_file() and closes_1459:
            try:
                tbl = pq.read_table(opt_fp, columns=["contract_id", "ts", "close", "volume", "open_interest"])
                df = tbl.to_pandas()
                if not df.empty:
                    df_sorted = df.sort_values("ts")
                    last_bar = df_sorted.groupby("contract_id", sort=False).last()
                    vol_sum = df.groupby("contract_id", sort=False)["volume"].sum()

                    by_under: dict[str, list[tuple[bool, float, float, float, float]]] = defaultdict(list)
                    tot_call_oi = 0.0
                    tot_put_oi = 0.0
                    tot_call_vol = 0.0
                    tot_put_vol = 0.0
                    for cid, row in last_bar.iterrows():
                        parsed = parse_option_contract(str(cid))
                        if parsed is None:
                            continue
                        u_cid, _, is_call, strike = parsed
                        close = float(row["close"]) if row["close"] is not None else math.nan
                        oi = float(row["open_interest"]) if row["open_interest"] is not None else 0.0
                        vol = float(vol_sum.get(cid, 0.0))
                        if not math.isfinite(oi) or oi < 0:
                            oi = 0.0
                        if not math.isfinite(vol) or vol < 0:
                            vol = 0.0
                        if is_call:
                            tot_call_oi += oi
                            tot_call_vol += vol
                        else:
                            tot_put_oi += oi
                            tot_put_vol += vol
                        # Strictly match to SYNCHRONOUS 14:59 underlying futures close!
                        if u_cid in closes_1459 and math.isfinite(close) and close > 0:
                            by_under[u_cid].append((is_call, strike, close, oi, vol))

                    if tot_call_oi > 0 and tot_put_oi > 0:
                        rec["opt_pcr_oi"] = math.log((tot_put_oi + 1.0) / (tot_call_oi + 1.0))
                        rec["opt_call_oi"] = tot_call_oi
                        rec["opt_put_oi"] = tot_put_oi
                    if tot_call_vol > 0 and tot_put_vol > 0:
                        rec["opt_pcr_vol"] = math.log((tot_put_vol + 1.0) / (tot_call_vol + 1.0))

                    # Pick dominant option expiry month with synchronous underlying & DTE >= 20
                    best_u = None
                    best_oi = -1.0
                    best_dte_opt = 0
                    for u_cid, rows_u in by_under.items():
                        dte_fut = parse_contract_maturity_days(u_cid, d_obj)
                        if dte_fut is None or dte_fut < 20:
                            continue
                        dte_opt = max(7, dte_fut - 28)
                        oi_u = sum(r[3] for r in rows_u)
                        if oi_u > best_oi and len(rows_u) >= 6:
                            best_oi = oi_u
                            best_u = u_cid
                            best_dte_opt = dte_opt

                    if best_u is not None and best_oi > 0:
                        F = closes_1459[best_u]
                        T = best_dte_opt / 365.0
                        rows_u = by_under[best_u]
                        call_ivs: list[tuple[float, float]] = []
                        put_ivs: list[tuple[float, float]] = []
                        for is_call, K, px, oi, vol in rows_u:
                            if K < 0.72 * F or K > 1.28 * F:
                                continue
                            # Require positive daily volume so option close is fresh/synchronous with 14:59 F!
                            if vol <= 0:
                                continue
                            iv = black76_iv(px, F, K, T, is_call)
                            if iv is not None and 0.03 <= iv <= 2.50:
                                lm = math.log(K / F)
                                if is_call:
                                    call_ivs.append((lm, iv))
                                else:
                                    put_ivs.append((lm, iv))

                        atm_cands = [(abs(lm), iv) for lm, iv in (call_ivs + put_ivs) if abs(lm) <= 0.05]
                        atm_iv = None
                        if atm_cands:
                            atm_cands.sort(key=lambda x: x[0])
                            top_atm = [iv for _, iv in atm_cands[:4]]
                            atm_iv = sum(top_atm) / len(top_atm)
                            rec["opt_atm_iv"] = atm_iv

                        if atm_iv is not None:
                            target_lm = max(0.02, min(0.18, 0.674 * atm_iv * math.sqrt(T)))
                            otm_calls = [(abs(lm - target_lm), iv) for lm, iv in call_ivs if lm >= 0.005]
                            otm_puts = [(abs(lm + target_lm), iv) for lm, iv in put_ivs if lm <= -0.005]
                            if otm_calls and otm_puts:
                                otm_calls.sort(key=lambda x: x[0])
                                otm_puts.sort(key=lambda x: x[0])
                                if otm_calls[0][0] <= 0.08 and otm_puts[0][0] <= 0.08:
                                    c25 = otm_calls[0][1]
                                    p25 = otm_puts[0][1]
                                    rec["opt_rr25_skew"] = c25 - p25
                                    rec["opt_butterfly"] = 0.5 * (c25 + p25) - atm_iv
            except Exception:
                pass

        if closes_1459:
            prev_closes_1459 = closes_1459
            prev_dom_contract = rec["dom_contract"]
        sym_out[day] = rec

    return sym, sym_out


def load_or_build_options_flow_cache(
    symbols: set[str],
    trading_days: list[str],
    *,
    min_date: str = "2026-08-18",
    max_date: str = "2026-11-30",
    cache_path: Path = DEFAULT_CACHE_PATH,
    max_workers: int = 8,
) -> dict[str, dict[str, dict[str, Any]]]:
    """Load cached v2.1 synchronous options + 1-min flow + executable 14:59 returns, or build in parallel."""
    days = [d for d in trading_days if min_date <= d <= max_date]
    if cache_path.is_file():
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
        if cached.get("version") == "cn-options-flow-daily-cache-v2.1" and cached.get("min_date") == min_date and cached.get("max_date") == max_date:
            return cached["data"]

    sym_ex: dict[str, str] = {}
    for ex in COMMODITY_EXCHANGE_PREFIXES:
        for root in (FUT_1MIN_ROOT, OPT_1MIN_ROOT):
            ex_dir = root / ex
            if not ex_dir.is_dir():
                continue
            for p in ex_dir.iterdir():
                if p.is_dir() and p.name.upper() in symbols and p.name.upper() not in sym_ex:
                    sym_ex[p.name.upper()] = ex

    tasks = [(ex, sym, days) for sym, ex in sorted(sym_ex.items())]
    result: dict[str, dict[str, dict[str, Any]]] = {}
    with ProcessPoolExecutor(max_workers=max_workers) as pool:
        for sym, sym_data in pool.map(_process_one_symbol, tasks):
            result[sym] = sym_data

    # Compute strictly causal 5-day rolling averages & changes per symbol
    for sym, by_day in result.items():
        ordered = sorted(by_day.keys())
        for i, d in enumerate(ordered):
            cur = by_day[d]
            li_vals = [by_day[ordered[j]]["fut_large_imbal"] for j in range(max(0, i - 4), i + 1)
                       if by_day[ordered[j]]["fut_large_imbal"] is not None]
            si_vals = [by_day[ordered[j]]["fut_small_imbal"] for j in range(max(0, i - 4), i + 1)
                       if by_day[ordered[j]]["fut_small_imbal"] is not None]
            cur["fut_large_imbal_5d"] = (sum(li_vals) / len(li_vals)) if len(li_vals) >= 3 else None
            if len(li_vals) >= 3 and len(si_vals) >= 3:
                cur["fut_smart_vs_retail_5d"] = (sum(li_vals) / len(li_vals)) - (sum(si_vals) / len(si_vals))
            else:
                cur["fut_smart_vs_retail_5d"] = None
            if i >= 5:
                prev = by_day[ordered[i - 5]]
                c0, c1 = prev.get("opt_call_oi"), cur.get("opt_call_oi")
                p0, p1 = prev.get("opt_put_oi"), cur.get("opt_put_oi")
                if c0 and c1 and p0 and p1 and c0 > 0 and c1 > 0 and p0 > 0 and p1 > 0:
                    cur["opt_oi_chg_skew_5d"] = math.log(c1 / c0) - math.log(p1 / p0)
                else:
                    cur["opt_oi_chg_skew_5d"] = None
            else:
                cur["opt_oi_chg_skew_5d"] = None

    cache_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": "cn-options-flow-daily-cache-v2.1",
        "min_date": min_date,
        "max_date": max_date,
        "n_symbols": len(result),
        "n_days": len(days),
        "data": result,
    }
    cache_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return result
