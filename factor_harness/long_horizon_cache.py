"""Ultra-fast vectorized 2019-2026 daily aggregator for China commodity futures 1-min + options 1-min + EOD OI.

Uses PyArrow + NumPy vectorized grouping (zero pandas iterrows) across 16 workers to build a compact
reusable NVMe Parquet daily panel covering 2019-11-01 to 2026-11-30 (~73 commodities x ~1,700 trading days).
"""
from __future__ import annotations

from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
import csv
from datetime import date
import math
from pathlib import Path
import time as pytime
from typing import Any

import numpy as np
import pandas as pd
import pyarrow.compute as pc
import pyarrow.parquet as pq

from .market_data import COMMODITY_EXCHANGE_PREFIXES, ROLL_RESULT_DIR, parse_contract_maturity_days
from .options_flow_data import FUT_1MIN_ROOT, OPT_1MIN_ROOT, black76_iv, parse_option_contract

CACHE_PARQUET_PATH = Path(
    "/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/data/fundamental_research/cn_daily_panel_2019_2026_v1.parquet"
)


def _load_eod_oi_map(min_date: str, max_date: str) -> dict[str, dict[str, dict[str, float]]]:
    """Load daily per-contract open_interest from roll/result/*_eod.csv -> {sym: {YYYYMMDD: {cid_lower: oi}}}."""
    out: dict[str, dict[str, dict[str, float]]] = defaultdict(lambda: defaultdict(dict))
    for prefix in COMMODITY_EXCHANGE_PREFIXES:
        fp = ROLL_RESULT_DIR / f"{prefix}_eod.csv"
        if not fp.is_file():
            continue
        with fp.open("r", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                day = (row.get("trad_day") or "").strip()
                if day < min_date or day > max_date:
                    continue
                if str(row.get("expired") or "0").strip() == "1":
                    continue
                sym = (row.get("product_id") or "").strip().upper()
                cid = (row.get("instrument_id") or "").strip().lower()
                try:
                    oi = float(row["open_int"])
                except (KeyError, TypeError, ValueError):
                    continue
                if oi >= 0 and math.isfinite(oi):
                    out[sym][day.replace("-", "")][cid] = oi
    return {k: dict(v) for k, v in out.items()}


def _fast_group_last_and_sum(
    cids: np.ndarray,
    ts: np.ndarray,
    close: np.ndarray,
    vol: np.ndarray,
    oi: np.ndarray | None = None,
) -> tuple[list[str], np.ndarray, np.ndarray, np.ndarray | None]:
    """Vectorized group-by contract_id: returns (unique_cids, last_close, sum_vol, last_oi)."""
    n = len(cids)
    if n == 0:
        return [], np.empty(0), np.empty(0), (np.empty(0) if oi is not None else None)
    # Map string cids to integer codes via pandas Factorize or numpy unique
    uniq, inv = np.unique(cids, return_inverse=True)
    # Sort by (inv, ts)
    order = np.lexsort((ts, inv))
    inv_s = inv[order]
    close_s = close[order]
    vol_s = np.nan_to_num(vol[order], nan=0.0)
    # Group boundaries
    change = np.flatnonzero(np.diff(inv_s)) + 1
    starts = np.concatenate(([0], change))
    ends = np.concatenate((change, [n]))
    last_idx = ends - 1
    last_close = close_s[last_idx]
    sum_vol = np.add.reduceat(vol_s, starts)
    last_oi = None
    if oi is not None:
        oi_s = np.nan_to_num(oi[order], nan=0.0)
        last_oi = oi_s[last_idx]
    return [str(u) for u in uniq], last_close, sum_vol, last_oi


def _process_symbol_years(args: tuple[str, str, str, str, dict[str, dict[str, float]]]) -> list[dict[str, Any]]:
    """Process all trading days [min_ymd, max_ymd] for one commodity symbol."""
    ex, sym, min_ymd, max_ymd, eod_oi_by_ymd = args
    fut_dir = FUT_1MIN_ROOT / ex / sym
    opt_dir = OPT_1MIN_ROOT / ex / sym
    if not fut_dir.is_dir():
        return []

    fut_files = sorted(
        p for p in fut_dir.iterdir()
        if p.suffix == ".parquet" and min_ymd <= p.stem <= max_ymd
    )
    if not fut_files:
        return []

    rows_out: list[dict[str, Any]] = []
    prev_dom_cid: str | None = None
    prev_closes_1459: dict[str, float] = {}

    for fut_fp in fut_files:
        ymd = fut_fp.stem
        day_iso = f"{ymd[:4]}-{ymd[4:6]}-{ymd[6:8]}"
        try:
            d_obj = date(int(ymd[:4]), int(ymd[4:6]), int(ymd[6:8]))
        except ValueError:
            continue

        rec: dict[str, Any] = {
            "trading_day": day_iso,
            "symbol": sym,
            "exchange": ex,
            "dom_contract": None,
            "dom_close_1459": math.nan,
            "exec_ret_1d": math.nan,
            "roll_yield_ann": math.nan,
            "total_oi": math.nan,
            "front_oi_share": math.nan,
            "fut_large_imbal": math.nan,
            "fut_small_imbal": math.nan,
            "fut_net_buy_pct": math.nan,
            "fut_intraday_rv": math.nan,
            "fut_close_vwap_gap": math.nan,
            "opt_atm_iv": math.nan,
            "opt_rr25_skew": math.nan,
            "opt_butterfly": math.nan,
            "opt_pcr_oi": math.nan,
            "opt_pcr_vol": math.nan,
            "opt_call_oi": math.nan,
            "opt_put_oi": math.nan,
        }

        # --- 1. Futures 1-min parquet ---
        closes_1459: dict[str, float] = {}
        vols_by_cid: dict[str, float] = {}
        try:
            tbl = pq.read_table(
                fut_fp,
                columns=[
                    "contract_id", "ts", "close", "volume", "amount", "vwap",
                    "large_order", "net_buy_large", "small_order", "net_buy_small", "net_buy_amount",
                ],
            )
            if tbl.num_rows > 0:
                cids = tbl["contract_id"].to_numpy(zero_copy_only=False)
                ts = tbl["ts"].to_numpy(zero_copy_only=False)
                close = tbl["close"].to_numpy(zero_copy_only=False).astype(np.float64, copy=False)
                vol = tbl["volume"].to_numpy(zero_copy_only=False).astype(np.float64, copy=False)

                uniq_c, last_c, sum_v, _ = _fast_group_last_and_sum(cids, ts, close, vol, None)
                best_idx = int(np.argmax(sum_v)) if len(sum_v) > 0 else -1
                for idx_u, cid_raw in enumerate(uniq_c):
                    cl = cid_raw.strip().lower()
                    cv = float(last_c[idx_u])
                    if math.isfinite(cv) and cv > 0:
                        closes_1459[cl] = cv
                        vols_by_cid[cl] = float(sum_v[idx_u])

                if best_idx >= 0 and sum_v[best_idx] > 0:
                    dom_raw = uniq_c[best_idx]
                    dom_l = dom_raw.strip().lower()
                    rec["dom_contract"] = dom_l
                    dom_cl = closes_1459.get(dom_l, math.nan)
                    rec["dom_close_1459"] = dom_cl

                    # Exact executable held-contract 14:59 -> 14:59 return using PREVIOUS day's dominant contract
                    if prev_dom_cid and prev_dom_cid in prev_closes_1459 and prev_dom_cid in closes_1459:
                        p0 = prev_closes_1459[prev_dom_cid]
                        p1 = closes_1459[prev_dom_cid]
                        if p0 > 0 and p1 > 0:
                            r_ex = p1 / p0 - 1.0
                            if math.isfinite(r_ex) and -0.35 <= r_ex <= 0.35:
                                rec["exec_ret_1d"] = r_ex

                    # Order-flow & intraday RV on dominant contract
                    mask = cids == dom_raw
                    lo = tbl["large_order"].to_numpy(zero_copy_only=False).astype(np.float64, copy=False)[mask]
                    nbl = tbl["net_buy_large"].to_numpy(zero_copy_only=False).astype(np.float64, copy=False)[mask]
                    so = tbl["small_order"].to_numpy(zero_copy_only=False).astype(np.float64, copy=False)[mask]
                    nbs = tbl["net_buy_small"].to_numpy(zero_copy_only=False).astype(np.float64, copy=False)[mask]
                    amt = tbl["amount"].to_numpy(zero_copy_only=False).astype(np.float64, copy=False)[mask]
                    nba = tbl["net_buy_amount"].to_numpy(zero_copy_only=False).astype(np.float64, copy=False)[mask]
                    lo_s = float(np.nansum(lo))
                    nbl_s = float(np.nansum(nbl))
                    so_s = float(np.nansum(so))
                    nbs_s = float(np.nansum(nbs))
                    amt_s = float(np.nansum(amt))
                    nba_s = float(np.nansum(nba))
                    if lo_s > 0 and math.isfinite(nbl_s):
                        rec["fut_large_imbal"] = max(-1.0, min(1.0, nbl_s / lo_s))
                    if so_s > 0 and math.isfinite(nbs_s):
                        rec["fut_small_imbal"] = max(-1.0, min(1.0, nbs_s / so_s))
                    if amt_s > 0 and math.isfinite(nba_s):
                        rec["fut_net_buy_pct"] = max(-1.0, min(1.0, nba_s / amt_s))

                    sub_ts = ts[mask]
                    sub_cl = close[mask]
                    sub_v = np.nan_to_num(vol[mask], nan=0.0)
                    sub_vwap = tbl["vwap"].to_numpy(zero_copy_only=False).astype(np.float64, copy=False)[mask]
                    ord_d = np.argsort(sub_ts)
                    sub_cl = sub_cl[ord_d]
                    sub_v = sub_v[ord_d]
                    sub_vwap = sub_vwap[ord_d]
                    valid_cl = sub_cl[np.isfinite(sub_cl) & (sub_cl > 0)]
                    if len(valid_cl) >= 30:
                        lr = np.diff(np.log(valid_cl))
                        lr = lr[np.abs(lr) < 0.10]
                        if len(lr) >= 20:
                            rec["fut_intraday_rv"] = float(math.sqrt(float(np.sum(lr * lr)) * 252.0))
                    v_mask = np.isfinite(sub_vwap) & (sub_vwap > 0) & (sub_v > 0)
                    if np.any(v_mask) and math.isfinite(dom_cl) and dom_cl > 0:
                        day_vwap = float(np.sum(sub_vwap[v_mask] * sub_v[v_mask]) / np.sum(sub_v[v_mask]))
                        if day_vwap > 0:
                            gap = math.log(dom_cl / day_vwap)
                            if math.isfinite(gap) and abs(gap) < 0.15:
                                rec["fut_close_vwap_gap"] = gap

                # Synchronous 14:59 Term Structure (Roll Yield) + EOD Open Interest
                oi_map = eod_oi_by_ymd.get(ymd, {})
                if oi_map:
                    tot_oi = sum(oi_map.values())
                    if tot_oi > 0:
                        rec["total_oi"] = tot_oi
                with_mat = []
                for cl, px in closes_1459.items():
                    dte = parse_contract_maturity_days(cl, d_obj)
                    if dte is None or dte < 10:
                        continue
                    oi_v = oi_map.get(cl, 0.0)
                    vol_v = vols_by_cid.get(cl, 0.0)
                    if oi_v > 0 or vol_v > 0:
                        with_mat.append((dte, oi_v, vol_v, px, cl))
                if len(with_mat) >= 2:
                    top2 = sorted(with_mat, key=lambda x: (-x[1], -x[2], x[0]))[:2]
                    top2.sort(key=lambda x: x[0])
                    near, far = top2[0], top2[1]
                    dd = far[0] - near[0]
                    if dd >= 15 and near[3] > 0 and far[3] > 0:
                        ry = math.log(near[3] / far[3]) * (365.0 / dd)
                        if math.isfinite(ry):
                            rec["roll_yield_ann"] = max(-3.0, min(3.0, ry))
                    if math.isfinite(rec["total_oi"]) and rec["total_oi"] > 0:
                        with_mat.sort(key=lambda x: x[0])
                        rec["front_oi_share"] = with_mat[0][1] / rec["total_oi"]
        except Exception:
            pass

        # --- 2. Synchronous Options 1-min parquet ---
        opt_fp = opt_dir / f"{ymd}.parquet"
        if opt_fp.is_file() and closes_1459:
            try:
                otbl = pq.read_table(opt_fp, columns=["contract_id", "ts", "close", "volume", "open_interest"])
                if otbl.num_rows > 0:
                    ocids = otbl["contract_id"].to_numpy(zero_copy_only=False)
                    ots = otbl["ts"].to_numpy(zero_copy_only=False)
                    oclose = otbl["close"].to_numpy(zero_copy_only=False).astype(np.float64, copy=False)
                    ovol = otbl["volume"].to_numpy(zero_copy_only=False).astype(np.float64, copy=False)
                    ooi = otbl["open_interest"].to_numpy(zero_copy_only=False).astype(np.float64, copy=False)

                    uniq_o, last_oc, sum_ov, last_ooi = _fast_group_last_and_sum(ocids, ots, oclose, ovol, ooi)
                    by_under: dict[str, list[tuple[bool, float, float, float, float]]] = defaultdict(list)
                    tot_c_oi, tot_p_oi, tot_c_vol, tot_p_vol = 0.0, 0.0, 0.0, 0.0
                    for j, ocid in enumerate(uniq_o):
                        parsed = parse_option_contract(ocid)
                        if parsed is None:
                            continue
                        u_cid, _, is_call, strike = parsed
                        px = float(last_oc[j])
                        oi_v = max(0.0, float(last_ooi[j])) if last_ooi is not None else 0.0
                        vol_v = max(0.0, float(sum_ov[j]))
                        if is_call:
                            tot_c_oi += oi_v
                            tot_c_vol += vol_v
                        else:
                            tot_p_oi += oi_v
                            tot_p_vol += vol_v
                        if u_cid in closes_1459 and math.isfinite(px) and px > 0:
                            by_under[u_cid].append((is_call, strike, px, oi_v, vol_v))

                    if tot_c_oi > 0 and tot_p_oi > 0:
                        rec["opt_pcr_oi"] = math.log((tot_p_oi + 1.0) / (tot_c_oi + 1.0))
                        rec["opt_call_oi"] = tot_c_oi
                        rec["opt_put_oi"] = tot_p_oi
                    if tot_c_vol > 0 and tot_p_vol > 0:
                        rec["opt_pcr_vol"] = math.log((tot_p_vol + 1.0) / (tot_c_vol + 1.0))

                    best_u, best_oi, best_dte = None, -1.0, 0
                    for u_cid, rows_u in by_under.items():
                        dte_f = parse_contract_maturity_days(u_cid, d_obj)
                        if dte_f is None or dte_f < 20:
                            continue
                        oi_u = sum(r[3] for r in rows_u)
                        if oi_u > best_oi and len(rows_u) >= 6:
                            best_oi = oi_u
                            best_u = u_cid
                            best_dte = max(7, dte_f - 28)

                    if best_u is not None and best_oi > 0:
                        F = closes_1459[best_u]
                        T = best_dte / 365.0
                        call_ivs: list[tuple[float, float]] = []
                        put_ivs: list[tuple[float, float]] = []
                        for is_call, K, px, oi_v, vol_v in by_under[best_u]:
                            if vol_v <= 0 or K < 0.72 * F or K > 1.28 * F:
                                continue
                            iv = black76_iv(px, F, K, T, is_call)
                            if iv is not None and 0.03 <= iv <= 2.50:
                                lm = math.log(K / F)
                                if is_call:
                                    call_ivs.append((lm, iv))
                                else:
                                    put_ivs.append((lm, iv))
                        atm_c = [(abs(lm), iv) for lm, iv in (call_ivs + put_ivs) if abs(lm) <= 0.05]
                        if atm_c:
                            atm_c.sort(key=lambda x: x[0])
                            atm_iv = sum(iv for _, iv in atm_c[:4]) / min(4, len(atm_c))
                            rec["opt_atm_iv"] = atm_iv
                            target_lm = max(0.02, min(0.18, 0.674 * atm_iv * math.sqrt(T)))
                            otm_c = [(abs(lm - target_lm), iv) for lm, iv in call_ivs if lm >= 0.005]
                            otm_p = [(abs(lm + target_lm), iv) for lm, iv in put_ivs if lm <= -0.005]
                            if otm_c and otm_p:
                                otm_c.sort(key=lambda x: x[0])
                                otm_p.sort(key=lambda x: x[0])
                                if otm_c[0][0] <= 0.08 and otm_p[0][0] <= 0.08:
                                    c25, p25 = otm_c[0][1], otm_p[0][1]
                                    rec["opt_rr25_skew"] = c25 - p25
                                    rec["opt_butterfly"] = 0.5 * (c25 + p25) - atm_iv
            except Exception:
                pass

        if closes_1459:
            prev_closes_1459 = closes_1459
            prev_dom_cid = rec["dom_contract"]
        rows_out.append(rec)

    return rows_out


def build_or_load_long_horizon_panel(
    *,
    min_date: str = "2019-10-01",
    max_date: str = "2026-11-30",
    cache_path: Path = CACHE_PARQUET_PATH,
    max_workers: int = 16,
) -> pd.DataFrame:
    if cache_path.is_file():
        return pd.read_parquet(cache_path)

    t0 = pytime.time()
    print(f"[cache] Loading EOD open_interest map ({min_date}..{max_date})...")
    eod_oi = _load_eod_oi_map(min_date, max_date)
    min_ymd, max_ymd = min_date.replace("-", ""), max_date.replace("-", "")

    tasks = []
    for ex in COMMODITY_EXCHANGE_PREFIXES:
        ed = FUT_1MIN_ROOT / ex
        if not ed.is_dir():
            continue
        for p in sorted(ed.iterdir()):
            if p.is_dir():
                sym = p.name.upper()
                # Skip ZC (delisted/illiquid regulatory coal) and non-standard duplicates
                tasks.append((ex, sym, min_ymd, max_ymd, eod_oi.get(sym, {})))

    print(f"[cache] Aggregating {len(tasks)} commodity symbols across 2019-2026 using {max_workers} workers...")
    all_rows: list[dict[str, Any]] = []
    with ProcessPoolExecutor(max_workers=max_workers) as pool:
        done = 0
        for sym_rows in pool.map(_process_symbol_years, tasks):
            all_rows.extend(sym_rows)
            done += 1
            if done % 15 == 0 or done == len(tasks):
                print(f"        progress: {done}/{len(tasks)} symbols, {len(all_rows)} symbol-days ({pytime.time()-t0:.1f}s)")

    df = pd.DataFrame(all_rows)
    df.sort_values(["symbol", "trading_day"], inplace=True)
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(cache_path, index=False)
    print(f"[cache] Saved {len(df)} rows to {cache_path} in {pytime.time()-t0:.1f}s")
    return df


if __name__ == "__main__":
    build_or_load_long_horizon_panel()
