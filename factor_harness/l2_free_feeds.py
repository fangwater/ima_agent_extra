"""Acquire, validate, and cache official free L2 fundamental feeds on NVMe with strict PIT mapping.

Sources (100% official, free, sanctioned):
1. FRED (Federal Reserve Bank of St. Louis) daily CSVs:
   - DFII10: 10-Year Treasury Inflation-Indexed Security (TIPS Real Yield)
   - DGS10: 10-Year Treasury Constant Maturity Rate (Nominal Yield)
   - T10YIE: 10-Year Breakeven Inflation Rate
   - DTWEXBGS: Nominal Broad U.S. Dollar Index
   - DEXCHUS: China / U.S. Foreign Exchange Rate (CNY per USD)
   - DCOILWTICO: Crude Oil Prices: West Texas Intermediate (WTI)
   - DCOILBRENTEU: Crude Oil Prices: Brent - Europe
   - BAMLH0A0HYM2: ICE BofA US High Yield Index Option-Adjusted Spread
   - VIXCLS: CBOE Volatility Index (VIX)
   Strict PIT rule: FRED date `d` -> `effective_cn_day = d + 2 calendar days`
   (conservative US close + 1 business day FRED publication lag before China 14:59 close).

2. EIA (U.S. Energy Information Administration) Weekly Petroleum Status Report official XLS:
   - WCESTUS1: Weekly U.S. Ending Stocks excluding SPR of Crude Oil (Thousand Barrels)
   - WCSSTUS1: Weekly Cushing, OK Ending Stocks excluding SPR of Crude Oil
   - WGTSTUS1: Weekly U.S. Ending Stocks of Total Motor Gasoline
   - WDISTUS1: Weekly U.S. Ending Stocks of Distillate Fuel Oil
   - WPULEUS3: Weekly U.S. Percent Utilization of Refinery Operable Capacity
   - WCRFPUS2: Weekly U.S. Field Production of Crude Oil
   Strict PIT rule: EIA week-ending Friday `d` is published the following Wednesday 10:30 ET
   (= Wed 22:30/23:30 Asia/Shanghai, after Wed 14:59 close & 20:55 night open).
   Therefore `effective_cn_day = friday_date + 6 calendar days` (Thursday).
"""
from __future__ import annotations

from datetime import date, timedelta
import hashlib
import json
from pathlib import Path
import subprocess
from typing import Any

import numpy as np
import pandas as pd
import xlrd

L2_DIR = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/data/fundamental_research/l2_feeds")
L2_PARQUET = L2_DIR / "l2_official_daily_pit_2019_2026.parquet"
L2_MANIFEST = L2_DIR / "manifest.json"

FRED_SERIES: dict[str, str] = {
    "DFII10": "US 10Y TIPS Real Yield (%)",
    "DGS10": "US 10Y Nominal Treasury Yield (%)",
    "T10YIE": "US 10Y Breakeven Inflation (%)",
    "DTWEXBGS": "Nominal Broad USD Index",
    "DEXCHUS": "CNY per USD FX Rate",
    "DCOILWTICO": "WTI Crude Oil Spot ($/bbl)",
    "DCOILBRENTEU": "Brent Crude Oil Spot ($/bbl)",
    "BAMLH0A0HYM2": "US High Yield OAS Spread (%)",
    "VIXCLS": "CBOE VIX Index",
}

EIA_SERIES: dict[str, str] = {
    "WCESTUS1": "US Commercial Crude Oil Stocks ex SPR (kbbl)",
    "WCSSTUS1": "Cushing OK Crude Oil Stocks (kbbl)",
    "WGTSTUS1": "US Total Motor Gasoline Stocks (kbbl)",
    "WDISTUS1": "US Distillate Fuel Oil Stocks (kbbl)",
    "WPULEUS3": "US Refinery Operable Capacity Utilization (%)",
    "WCRFPUS2": "US Field Production of Crude Oil (kbbl/d)",
}


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _fetch_bytes(url: str, dest: Path) -> bytes:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and dest.stat().st_size > 200:
        return dest.read_bytes()
    cmd = ["curl", "-fsSL", "--retry", "2", "--retry-delay", "1", "--max-time", "35", url, "-o", str(dest)]
    subprocess.run(cmd, check=True)
    return dest.read_bytes()


def download_fred_series(series_id: str) -> tuple[pd.DataFrame, dict[str, Any]]:
    raw_path = L2_DIR / "raw_fred" / f"{series_id}.csv"
    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}&cosd=2018-01-01"
    data = _fetch_bytes(url, raw_path)

    df = pd.read_csv(raw_path)
    date_col = df.columns[0]
    val_col = df.columns[1]
    df = df.rename(columns={date_col: "obs_date", val_col: series_id})
    df[series_id] = pd.to_numeric(df[series_id], errors="coerce")
    df = df.dropna(subset=[series_id]).copy()
    df = df[df["obs_date"] >= "2018-01-01"].copy()
    # Strict PIT: US date + 2 calendar days before China trading day T
    df["effective_cn_day"] = (pd.to_datetime(df["obs_date"]) + pd.Timedelta(days=2)).dt.strftime("%Y-%m-%d")
    meta = {
        "source": "FRED",
        "series_id": series_id,
        "description": FRED_SERIES[series_id],
        "url": url,
        "sha256": _sha256_bytes(data),
        "n_obs_2018plus": int(len(df)),
        "min_date": str(df["obs_date"].min()),
        "max_date": str(df["obs_date"].max()),
        "pit_rule": "effective_cn_day = obs_date + 2 calendar days",
    }
    return df[["obs_date", "effective_cn_day", series_id]], meta


def download_eia_weekly_series(series_id: str) -> tuple[pd.DataFrame, dict[str, Any]]:
    raw_path = L2_DIR / "raw_eia" / f"{series_id}w.xls"
    url = f"https://www.eia.gov/dnav/pet/hist_xls/{series_id}w.xls"
    data = _fetch_bytes(url, raw_path)

    wb = xlrd.open_workbook(file_contents=data)
    sh = wb.sheet_by_name("Data 1")
    rows = []
    for i in range(3, sh.nrows):
        c0 = sh.cell_value(i, 0)
        c1 = sh.cell_value(i, 1)
        if not isinstance(c0, (int, float)) or c0 <= 0:
            continue
        if c1 == "" or c1 is None:
            continue
        try:
            dt = xlrd.xldate_as_datetime(c0, wb.datemode).date()
            val = float(c1)
        except Exception:
            continue
        if dt >= date(2014, 1, 1):
            # Week ending Friday `dt` -> published Wed 10:30 ET (= Wed 22:30/23:30 BJT) -> effective Thursday (`dt + 6d`)
            eff = dt + timedelta(days=6)
            rows.append((dt.isoformat(), eff.isoformat(), val))
    df = pd.DataFrame(rows, columns=["obs_date", "effective_cn_day", series_id]).sort_values("obs_date").reset_index(drop=True)
    meta = {
        "source": "EIA Weekly Petroleum Status Report",
        "series_id": series_id,
        "description": EIA_SERIES[series_id],
        "url": url,
        "sha256": _sha256_bytes(data),
        "n_obs_2014plus": int(len(df)),
        "min_date": str(df["obs_date"].min()),
        "max_date": str(df["obs_date"].max()),
        "pit_rule": "effective_cn_day = week_ending_friday + 6 calendar days (Thursday after Wed 10:30 ET release)",
    }
    return df, meta


def _compute_eia_causal_seasonal_features(df_w: pd.DataFrame, col: str) -> pd.DataFrame:
    """Compute strictly causal 1w/4w stock changes and 5-year same-ISO-week seasonal surprise."""
    d = df_w.copy().sort_values("obs_date").reset_index(drop=True)
    dt = pd.to_datetime(d["obs_date"])
    d["iso_week"] = dt.dt.isocalendar().week.astype(int)
    d["year"] = dt.dt.year.astype(int)
    d[f"{col}_chg1w"] = d[col] - d[col].shift(1)
    d[f"{col}_chg4w"] = d[col] - d[col].shift(4)
    d[f"{col}_pct1w"] = np.log(d[col] / d[col].shift(1))

    # Strictly causal 5-year prior seasonal baseline for the SAME ISO week (years [y-5 .. y-1])
    surp_1w = np.full(len(d), np.nan)
    lvl_z5y = np.full(len(d), np.nan)
    chg_arr = d[f"{col}_chg1w"].to_numpy(dtype=float)
    val_arr = d[col].to_numpy(dtype=float)
    wk_arr = d["iso_week"].to_numpy(dtype=int)
    yr_arr = d["year"].to_numpy(dtype=int)

    for i in range(len(d)):
        y, w = yr_arr[i], wk_arr[i]
        # Match strictly prior 5 years within +/- 1 week window for robust seasonal benchmark
        mask = (yr_arr >= y - 5) & (yr_arr <= y - 1) & (np.abs(wk_arr - w) <= 1)
        prior_chg = chg_arr[mask]
        prior_chg = prior_chg[np.isfinite(prior_chg)]
        if len(prior_chg) >= 5 and np.isfinite(chg_arr[i]):
            sd = float(np.std(prior_chg, ddof=1))
            if sd > 1e-8:
                surp_1w[i] = float(np.clip((chg_arr[i] - float(np.median(prior_chg))) / sd, -4.0, 4.0))

        prior_val = val_arr[mask]
        prior_val = prior_val[np.isfinite(prior_val)]
        if len(prior_val) >= 5 and np.isfinite(val_arr[i]):
            sd_v = float(np.std(prior_val, ddof=1))
            if sd_v > 1e-8:
                lvl_z5y[i] = float(np.clip((val_arr[i] - float(np.mean(prior_val))) / sd_v, -4.0, 4.0))

    d[f"{col}_seas_surp1w"] = surp_1w
    d[f"{col}_seas_lvl_z5y"] = lvl_z5y
    return d[["effective_cn_day", col, f"{col}_chg1w", f"{col}_chg4w", f"{col}_seas_surp1w", f"{col}_seas_lvl_z5y"]]


def build_or_load_l2_feeds(trading_days: list[str], *, force_refresh: bool = False) -> pd.DataFrame:
    if L2_PARQUET.exists() and not force_refresh:
        df_cached = pd.read_parquet(L2_PARQUET)
        if set(trading_days).issubset(set(df_cached["trading_day"])):
            return df_cached[df_cached["trading_day"].isin(trading_days)].copy()

    L2_DIR.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, Any] = {"fred": {}, "eia": {}}
    base = pd.DataFrame({"trading_day": sorted(trading_days)})
    base["td_dt"] = pd.to_datetime(base["trading_day"])

    # 1. FRED daily series (strict merge_asof backward on effective_cn_day <= trading_day)
    for sid in FRED_SERIES:
        print(f"  [FRED] Fetching {sid} ({FRED_SERIES[sid]})...", flush=True)
        df_s, meta = download_fred_series(sid)
        manifest["fred"][sid] = meta
        df_s = df_s.sort_values("effective_cn_day").drop_duplicates("effective_cn_day", keep="last").copy()
        df_s["eff_dt"] = pd.to_datetime(df_s["effective_cn_day"])
        # Compute 5d & 20d changes strictly on the FRED calendar BEFORE aligning to CN trading_day
        df_s[f"{sid}_chg5d"] = df_s[sid] - df_s[sid].shift(5)
        df_s[f"{sid}_chg20d"] = df_s[sid] - df_s[sid].shift(20)
        if sid in ("DTWEXBGS", "DEXCHUS", "DCOILWTICO", "DCOILBRENTEU"):
            df_s[f"{sid}_ret5d"] = np.log(df_s[sid] / df_s[sid].shift(5))
            df_s[f"{sid}_ret20d"] = np.log(df_s[sid] / df_s[sid].shift(20))
        keep_cols = ["eff_dt"] + [c for c in df_s.columns if c.startswith(sid)]
        base = pd.merge_asof(
            base.sort_values("td_dt"),
            df_s[keep_cols].sort_values("eff_dt"),
            left_on="td_dt",
            right_on="eff_dt",
            direction="backward",
            tolerance=pd.Timedelta(days=15),
        ).drop(columns=["eff_dt"])

    # 2. EIA weekly petroleum series (strict merge_asof backward on effective_cn_day <= trading_day)
    for sid in EIA_SERIES:
        print(f"  [EIA]  Fetching {sid} ({EIA_SERIES[sid]})...", flush=True)
        df_w, meta = download_eia_weekly_series(sid)
        manifest["eia"][sid] = meta
        df_feat = _compute_eia_causal_seasonal_features(df_w, sid)
        df_feat["eff_dt"] = pd.to_datetime(df_feat["effective_cn_day"])
        keep_cols = ["eff_dt"] + [c for c in df_feat.columns if c.startswith(sid)]
        base = pd.merge_asof(
            base.sort_values("td_dt"),
            df_feat[keep_cols].sort_values("eff_dt"),
            left_on="td_dt",
            right_on="eff_dt",
            direction="backward",
            tolerance=pd.Timedelta(days=14),
        ).drop(columns=["eff_dt"])

    base = base.drop(columns=["td_dt"]).sort_values("trading_day").reset_index(drop=True)
    base.to_parquet(L2_PARQUET, index=False)
    L2_MANIFEST.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"  Saved L2 PIT panel: {L2_PARQUET} ({len(base)} trading days x {len(base.columns)} columns)")
    return base


if __name__ == "__main__":
    from .long_horizon_cache import CACHE_PARQUET_PATH
    df_m = pd.read_parquet(CACHE_PARQUET_PATH, columns=["trading_day"])
    tds = sorted(df_m["trading_day"].unique().tolist())
    build_or_load_l2_feeds(tds, force_refresh=True)
