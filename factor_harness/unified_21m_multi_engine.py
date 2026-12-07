"""Unified 21-Month (2025-03..2026-11) Multi-Engine Backtest:
  - Engine A (AF_21M):      New 4-factor Analyst-Fundamental Deep Composite (+AF05, +AF19, +AF09, -AF13)
  - Engine B (VP_Frozen):   Frozen 7M View x PV Stars tested 100% BLIND on 14 earlier months (2025-03..2026-05)!
                            (S1_DivRev = 1/3*(VP10+VP11+VP12), VP15, VP18, VP23, VP24, F14b__dyn)
  - Engine C (OptDeep):     6-Year Deep Options Core (-OP08, +OP12, +OP04)
  - Engine D (Obj_PG_L2):   L0 Margin x Carry + LIVE PostgreSQL `market_metadata.commodity_fundamentals`
                            (Westmetall LME 6-metal stocks & Cash-3M spread + EIA true Cushing OK & Refinery Util)

Strict anti-overfitting protocol:
  - True 14:59-to-14:59 executable returns, lag=1, h=5, Double Equal-Weight (1/K), 10bp & 20bp costs
  - Strict PIT (< T-1 20:55 Asia/Shanghai for reports; effective_cn_day <= T for PG LME/EIA)
  - Zero weight optimization; exact Gate 3 orthogonal W = W_static + W_dyn audit & 4x4 engine correlation matrix
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, time, timedelta
import json
import math
import os
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import psycopg

from .admission_gates import simulate_with_stickiness_audit
from .analyst_deep_factors import (
    CORPUS_MIN_DATE,
    EVAL_END,
    EVAL_START,
    PANEL_21M_OUT,
    SPLIT_2026,
    SPLIT_LATE,
    WARMUP_START,
    _cs_ic_stats,
    _daily_sn_returns,
    _day_cutoffs,
    _parse_dir,
    _residual_ic_vs_core,
    _sector_breadth,
)
from .evaluator import _max_drawdown, _rank_z, newey_west_tstat, spearman_ic
from .long_horizon_cache import CACHE_PARQUET_PATH
from .long_horizon_eval import build_long_horizon_features
from .objective_l0_l2_eval import PANEL_OUT as L0_L2_PANEL_PATH
from .options_deep_v1 import build_op_features
from .report_data import PG_SERVICE_FILE, build_commodity_product_map, resolve_pit_available_at
from .sector_breadth_audit import LARGE_SECTORS, _add_causal_ts_demeaned
from .view_pv_matching import _dir_div_pv_wins, _dir_resonance

LOCAL_TZ = ZoneInfo("Asia/Shanghai")
DATA_DIR = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/data/fundamental_research")
VP_21M_CACHE = DATA_DIR / "vp_frozen_21m_cache.parquet"
OPT_DEEP_CACHE = DATA_DIR / "cn_options_deep_2020_2026_v1.parquet"
PG_L2_CACHE = DATA_DIR / "pg_lme_eia_pit_2019_2026.parquet"
OUT_DIR = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/research/unified-21m-multi-engine")

PG_MARKET_META_DSN = (
    "postgresql:///market_metadata"
    "?host=%2Fmnt%2Fnvme-raid0-28t%2Ffanghaizhou%2Fpostgresql%2Fdomestic_futures%2F16%2Frun"
    "&port=5433&user=u171"
)

# Exact 7M discovery boundary so 2025-03..2026-05-22 is 100% NEVER-SEEN BLIND OOS for VP!
VP_OLD_7M_START = "2026-05-25"


def build_or_load_vp_21m(
    panel_21m: pd.DataFrame,
    prod_to_sym: dict[str, tuple[str, str]],
    symbols: list[str],
    *,
    force_rebuild: bool = False,
) -> pd.DataFrame:
    """Compute exact frozen S01/S03/S17/S20/F14b & VP10/11/12/15/18/23/24 across all 21 months."""
    if VP_21M_CACHE.exists() and not force_rebuild:
        print(f"  [Cache] Loading 21M frozen VP features from {VP_21M_CACHE}...")
        return pd.read_parquet(VP_21M_CACHE)

    os.environ.setdefault("PGSERVICEFILE", str(PG_SERVICE_FILE))
    print("[1/4] Streaming 21M specialist/attribution/horizon/risk fields from PostgreSQL (READ ONLY)...")
    with psycopg.connect(service="ima_reports") as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        run_meta: dict[str, tuple[str, int, bool]] = {}
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT r.run_id, r.report_date, r.first_seen_at,
                       COALESCE(r.source_available_at, i.source_available_at) AS src_avail,
                       i.pdf_created_at, i.publish_date,
                       COALESCE(NULLIF(i.institution, ''), r.publishers[1], '未知机构') AS inst,
                       COALESCE(cardinality(r.products), 0) AS n_prods
                FROM ima_reports.digest_v2_latest_runs r
                LEFT JOIN ima_reports.digest_v2_report_identities i USING (pdf_sha256)
                WHERE COALESCE(i.publish_date, r.report_date::text) >= %s
                  AND COALESCE(i.publish_date, r.report_date::text) <= %s
                """,
                (CORPUS_MIN_DATE, EVAL_END),
            )
            for run_id, rdate, fseen, savail, pdf_ct, pub_d, inst, n_prods in cur:
                dt, _ = resolve_pit_available_at(savail, pdf_ct, fseen, pub_d, rdate)
                if dt is not None:
                    run_meta[run_id] = (str(inst or "未知机构"), int(dt.timestamp()), int(n_prods or 0) == 1)

        by_sym: dict[str, list[tuple[int, str, bool, str, str, str, float]]] = defaultdict(list)
        valid_sym_set = set(symbols)
        with conn.cursor(name="cur_vp_21m") as cur:
            cur.itersize = 50000
            cur.execute(
                """
                SELECT v.run_id, v.target_product, v.stance_type,
                       v.metric_direction, v.price_implication, v.derived_implication_v1,
                       v.horizon_bucket, v.attribution_kind
                FROM ima_reports.digest_v2_views v
                JOIN ima_reports.digest_v2_latest_runs r USING (run_id)
                LEFT JOIN ima_reports.digest_v2_report_identities i ON i.pdf_sha256 = r.pdf_sha256
                WHERE COALESCE(i.publish_date, r.report_date::text) >= %s
                  AND COALESCE(i.publish_date, r.report_date::text) <= %s
                  AND v.review_status IN ('verified', 'code_validated', 'pending')
                """,
                (CORPUS_MIN_DATE, EVAL_END),
            )
            for run_id, tprod, stype, mdir, pimp, dimp, hbuck, akind in cur:
                meta = run_meta.get(run_id)
                if meta is None:
                    continue
                pm = prod_to_sym.get(str(tprod or "").strip())
                if pm is None or pm[0] not in valid_sym_set:
                    continue
                inst, avail_ts, is_spec = meta
                sc = _parse_dir(pimp, dimp, mdir)
                by_sym[pm[0]].append((
                    avail_ts, inst, is_spec,
                    str(stype or "other"),
                    str(hbuck or ""),
                    str(akind or ""),
                    sc,
                ))

    days = sorted(d for d in panel_21m["trading_day"].unique() if WARMUP_START <= d <= EVAL_END)
    cutoffs = _day_cutoffs(days)

    sym_arrays = {}
    for sym, lst in by_sym.items():
        lst.sort(key=lambda x: x[0])
        sym_arrays[sym] = (
            np.array([x[0] for x in lst], dtype=np.int64),
            [x[1] for x in lst],
            np.array([x[2] for x in lst], dtype=bool),
            [x[3] for x in lst],
            [x[4] for x in lst],
            [x[5] for x in lst],
            np.array([x[6] for x in lst], dtype=np.float64),
        )

    def _inst_decay_mean(
        idxs: list[int], ts_arr: np.ndarray, insts: list[str], scores: np.ndarray, cut: int, half_life_d: float
    ) -> float:
        by_i: dict[str, tuple[float, float]] = {}
        lam = math.log(2.0) / (half_life_d * 86400.0)
        for k in idxs:
            sc = scores[k]
            if not np.isfinite(sc):
                continue
            age = max(0.0, float(cut - ts_arr[k]))
            w = math.exp(-lam * age)
            ins = insts[k]
            num, den = by_i.get(ins, (0.0, 0.0))
            by_i[ins] = (num + sc * w, den + w)
        vals = [num / den for num, den in by_i.values() if den > 0]
        return float(np.mean(vals)) if vals else float("nan")

    print(f"      Computing strict-PIT frozen S01/S03/S17/S20/F14b across {len(cutoffs)} days x {len(symbols)} symbols...")
    rows = []
    for day, cut in cutoffs:
        w5 = cut - 5 * 86400
        w26 = cut - 26 * 86400
        for sym in symbols:
            tup = sym_arrays.get(sym)
            if tup is None:
                continue
            ts_arr, insts, is_spec, stypes, hbucks, akinds, scores = tup
            hi = int(np.searchsorted(ts_arr, cut, side="left"))
            lo5 = int(np.searchsorted(ts_arr, w5, side="left"))
            lo26 = int(np.searchsorted(ts_arr, w26, side="left"))
            n5 = hi - lo5
            if n5 < 5:
                continue

            n_rw = 0
            spec_idx, brief_idx = [], []
            short_idx, ml_idx = [], []
            auth_idx, cite_idx = [], []
            cur_sc: dict[str, list[float]] = defaultdict(list)

            for k in range(lo5, hi):
                st = stypes[k]
                if st == "risk_watch":
                    n_rw += 1
                    continue
                if is_spec[k]:
                    spec_idx.append(k)
                else:
                    brief_idx.append(k)
                hb = hbucks[k]
                if hb in ("short_term", "daily"):
                    short_idx.append(k)
                elif hb in ("medium_term", "long_term"):
                    ml_idx.append(k)
                ak = akinds[k]
                if ak == "author":
                    auth_idx.append(k)
                elif ak == "cited_source":
                    cite_idx.append(k)
                ins = insts[k]
                sc = scores[k]
                if ins != "未知机构" and np.isfinite(sc):
                    cur_sc[ins].append(float(sc))

            f14b = float(n_rw / n5)
            s_spec = _inst_decay_mean(spec_idx, ts_arr, insts, scores, cut, 3.0)
            s_brief = _inst_decay_mean(brief_idx, ts_arr, insts, scores, cut, 3.0)
            s01 = (s_spec - s_brief) if (np.isfinite(s_spec) and np.isfinite(s_brief)) else float("nan")

            s_short = _inst_decay_mean(short_idx, ts_arr, insts, scores, cut, 3.0)
            s_ml = _inst_decay_mean(ml_idx, ts_arr, insts, scores, cut, 5.0)
            s17 = (s_ml - s_short) if (np.isfinite(s_ml) and np.isfinite(s_short)) else float("nan")

            s_auth = _inst_decay_mean(auth_idx, ts_arr, insts, scores, cut, 3.0)
            s_cite = _inst_decay_mean(cite_idx, ts_arr, insts, scores, cut, 3.0)
            s20 = (s_auth - s_cite) if (np.isfinite(s_auth) and np.isfinite(s_cite)) else float("nan")

            # Same-institution revision (S03) vs prior [-26d, -5d)
            pri_sc: dict[str, list[float]] = defaultdict(list)
            for k in range(lo26, lo5):
                if stypes[k] != "risk_watch":
                    ins = insts[k]
                    sc = scores[k]
                    if ins != "未知机构" and np.isfinite(sc):
                        pri_sc[ins].append(float(sc))
            revs = [
                (sum(cur_sc[i]) / len(cur_sc[i])) - (sum(pri_sc[i]) / len(pri_sc[i]))
                for i in cur_sc
                if i in pri_sc
            ]
            s03 = float(sum(revs) / len(revs)) if len(revs) >= 2 else float("nan")

            rows.append((day, sym, f14b, s01, s03, s17, s20))

    vp_df = pd.DataFrame(
        rows,
        columns=[
            "trading_day", "symbol",
            "F14b_risk_crowding_share", "S01_specialist_vs_brief_gap",
            "S03_same_inst_revision_mean", "S17_horizon_term_slope",
            "S20_author_minus_cited_gap",
        ],
    )
    vp_df.to_parquet(VP_21M_CACHE, index=False)
    print(f"      Persisted 21M base VP signals to {VP_21M_CACHE} ({len(vp_df):,} rows).")
    return vp_df


def build_or_load_pg_lme_eia(
    df_mkt_dates: list[str],
    *,
    force_rebuild: bool = False,
) -> pd.DataFrame:
    """Read LIVE 2018-2026 Westmetall LME + EIA Petroleum directly from PostgreSQL 5433 `commodity_fundamentals` (READ ONLY)."""
    if PG_L2_CACHE.exists() and not force_rebuild:
        print(f"  [Cache] Loading PG LME+EIA PIT features from {PG_L2_CACHE}...")
        return pd.read_parquet(PG_L2_CACHE)

    print("[2/4] Reading 2018-2026 LME 6-metal & EIA Cushing/Refinery from PG 5433 `commodity_fundamentals` (READ ONLY)...")
    with psycopg.connect(PG_MARKET_META_DSN) as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT source, series_id, obs_date, effective_cn_day, value
                FROM commodity_fundamentals.observations
                WHERE is_latest AND pit_grade = 'strict_pit'
                  AND source IN ('westmetall_lme', 'eia_petroleum')
                ORDER BY series_id, effective_cn_day, obs_date
                """
            )
            obs = cur.fetchall()

    df_obs = pd.DataFrame(obs, columns=["source", "series_id", "obs_date", "effective_cn_day", "value"])
    df_obs["effective_cn_day"] = df_obs["effective_cn_day"].astype(str)
    print(f"      Loaded {len(df_obs):,} strict-PIT observations across {df_obs['series_id'].nunique()} series from PG 5433.")

    td_idx = pd.Index(sorted(set(df_mkt_dates)), name="trading_day")
    # Build causal PIT daily series by as-of aligning on `effective_cn_day <= trading_day`
    series_daily: dict[str, pd.Series] = {}
    for sid, g in df_obs.groupby("series_id"):
        g = g.sort_values(["effective_cn_day", "obs_date"]).drop_duplicates("effective_cn_day", keep="last")
        s = pd.Series(g["value"].to_numpy(dtype=float), index=g["effective_cn_day"].to_numpy())
        # Strictly causal forward-fill onto China trading days (only using effective_cn_day <= trading_day)
        all_idx = sorted(set(td_idx) | set(s.index))
        aligned = s.reindex(all_idx).ffill().reindex(td_idx)
        series_daily[sid] = aligned

    # 1. LME 6-metal factors mapped to China base metals
    metal_map = {
        "CU": ["CU", "BC"],
        "AL": ["AL", "AO", "AD"],
        "ZN": ["ZN"],
        "NI": ["NI", "SS"],
        "PB": ["PB"],
        "SN": ["SN"],
    }
    recs = []
    for mcode, cn_syms in metal_map.items():
        s_stk = series_daily.get(f"LME_{mcode}_STOCK")
        s_spr = series_daily.get(f"LME_{mcode}_CASH_3M_SPREAD")
        s_3m = series_daily.get(f"LME_{mcode}_3M")
        if s_stk is None or s_spr is None or s_3m is None:
            continue
        # Destocking rate: -Δ20d(log(stock)) -> positive = destocking (bullish)
        destock_20d = -(np.log(s_stk.clip(lower=1.0)) - np.log(s_stk.clip(lower=1.0).shift(20)))
        # Relative Cash-3M spread causal 60d Z-score -> positive = tightening backwardation
        rel_spr = s_spr / s_3m.replace(0.0, np.nan)
        spr_mu = rel_spr.rolling(60, min_periods=20).mean()
        spr_sd = rel_spr.rolling(60, min_periods=20).std().replace(0.0, np.nan)
        spr_z60 = ((rel_spr - spr_mu) / spr_sd).clip(-3.0, 3.0)
        # Combined LME tightness
        comb = 0.5 * (destock_20d / destock_20d.rolling(60, min_periods=20).std().replace(0.0, np.nan)).clip(-3.0, 3.0) + 0.5 * spr_z60
        for d, v1, v2, v3 in zip(td_idx, destock_20d, spr_z60, comb):
            if np.isfinite(v1) or np.isfinite(v2):
                for sym in cn_syms:
                    recs.append((d, sym, float(v1) if np.isfinite(v1) else np.nan, float(v2) if np.isfinite(v2) else np.nan, float(v3) if np.isfinite(v3) else np.nan, np.nan))

    # 2. EIA TRUE Cushing OK (`W_EPC0_SAX_YCUOK_MBBL`) + US Commercial Crude (`WCESTUS1`) + Refinery Util (`WPULEUS3`)
    s_cush = series_daily.get("W_EPC0_SAX_YCUOK_MBBL")
    s_comm = series_daily.get("WCESTUS1")
    s_util = series_daily.get("WPULEUS3")
    if s_cush is not None and s_util is not None:
        cush_z = (s_cush - s_cush.rolling(252, min_periods=60).mean()) / s_cush.rolling(252, min_periods=60).std().replace(0.0, np.nan)
        comm_chg = -(np.log(s_comm.clip(lower=1.0)) - np.log(s_comm.clip(lower=1.0).shift(20))) if s_comm is not None else 0.0
        util_z = (s_util - s_util.rolling(252, min_periods=60).mean()) / s_util.rolling(252, min_periods=60).std().replace(0.0, np.nan)
        eia_tight = (-0.5 * cush_z.clip(-3.0, 3.0) + 0.5 * util_z.clip(-3.0, 3.0)).clip(-3.0, 3.0)
        # Signed exposure: energy/oil chain benefits directly from US crude tightening
        eng_beta = {
            "SC": 1.0, "FU": 0.9, "LU": 0.9, "BU": 0.8,
            "PG": 0.6, "TA": 0.5, "EG": 0.5, "EB": 0.5, "PP": 0.4, "L": 0.4, "MA": 0.4,
        }
        eia_recs = []
        for d, et in zip(td_idx, eia_tight):
            if np.isfinite(et):
                for sym, b in eng_beta.items():
                    eia_recs.append((d, sym, np.nan, np.nan, np.nan, float(et * b)))
        recs.extend(eia_recs)

    df_pg = pd.DataFrame(
        recs,
        columns=["trading_day", "symbol", "LME_destock_20d", "LME_cash3m_z60", "LME_tight_combo", "PG_EIA_cushing_tight"],
    )
    # Collapse if any symbol appeared twice
    df_pg = df_pg.groupby(["trading_day", "symbol"], as_index=False).first()
    df_pg.to_parquet(PG_L2_CACHE, index=False)
    print(f"      Persisted PG LME+EIA strict-PIT panel to {PG_L2_CACHE} ({len(df_pg):,} rows).")
    return df_pg


def run_unified_audit() -> dict[str, Any]:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    panel = pd.read_parquet(PANEL_21M_OUT)
    valid_syms = set(panel["symbol"].unique())
    prod_to_sym, sym_to_prod = build_commodity_product_map(valid_syms)
    symbols = sorted(s for s in sym_to_prod if s in valid_syms)

    # 1. Merge 21M frozen VP features & construct exact VP10/11/12/15/18/23/24
    vp_base = build_or_load_vp_21m(panel, prod_to_sym, symbols)
    panel = panel.merge(vp_base, on=["trading_day", "symbol"], how="left")

    pv_dyn_cols = ["B03_mom_5d", "B04_mom_20d", "M05_fut_intraday_rv_ratio", "O03_opt_rr25_skew"]
    subj_dyn_cols = [
        "F14b_risk_crowding_share", "S01_specialist_vs_brief_gap",
        "S03_same_inst_revision_mean", "S17_horizon_term_slope", "S20_author_minus_cited_gap",
    ]
    need_pv = [c for c in pv_dyn_cols if f"{c}__dyn" not in panel.columns and c in panel.columns]
    if need_pv:
        panel = _add_causal_ts_demeaned(panel, need_pv, win=60, min_p=20)
    need_sub = [c for c in subj_dyn_cols if f"{c}__dyn" not in panel.columns and c in panel.columns]
    if need_sub:
        panel = _add_causal_ts_demeaned(panel, need_sub, win=20, min_p=8)

    f14_d = panel["F14b_risk_crowding_share__dyn"].to_numpy(dtype=float)
    s01_d = panel["S01_specialist_vs_brief_gap__dyn"].to_numpy(dtype=float)
    s03_d = panel["S03_same_inst_revision_mean__dyn"].to_numpy(dtype=float)
    s17_d = panel["S17_horizon_term_slope__dyn"].to_numpy(dtype=float)
    s20_d = panel["S20_author_minus_cited_gap__dyn"].to_numpy(dtype=float)
    p_m5 = panel["B03_mom_5d__dyn"].to_numpy(dtype=float)
    p_m20 = panel["B04_mom_20d__dyn"].to_numpy(dtype=float)
    p_rv = panel["M05_fut_intraday_rv_ratio__dyn"].to_numpy(dtype=float)
    p_skew = panel["O03_opt_rr25_skew__dyn"].to_numpy(dtype=float) if "O03_opt_rr25_skew__dyn" in panel.columns else np.full(len(panel), np.nan)

    # Exact frozen formulas from generate_factor_library.py & view_pv_matching.py (ZERO edits!)
    panel["VP10_div_spec_beats_oversold"] = -_dir_div_pv_wins(s01_d, p_m5)
    panel["VP11_div_cite_beats_oversold"] = -_dir_div_pv_wins(-s20_d, p_m5)
    rv_amp = 1.0 + 0.25 * np.clip(np.where(np.isfinite(p_rv), p_rv, 0.0), 0.0, 2.5)
    panel["VP12_chase_exhaustion_fade"] = -_dir_resonance(s03_d, p_m20) * rv_amp
    panel["VP15_risk_surge_x_rally_fade"] = -_dir_div_pv_wins(-f14_d, p_m5)
    panel["VP18_risk_x_optskew_crowd"] = -_dir_resonance(f14_d, p_skew)
    ok_v = np.isfinite(s01_d) & np.isfinite(f14_d)
    v_comp = np.where(ok_v, 0.5 * s01_d - 0.5 * f14_d, np.where(np.isfinite(f14_d), -f14_d, s01_d))
    panel["VP23_highsig_beats_mom20"] = -_dir_div_pv_wins(v_comp, p_m20)
    panel["VP24_horizon_slope_beats_dip"] = -_dir_div_pv_wins(s17_d, p_m5)

    # 2. Merge Deep Options (`OP01-OP15`) from persisted cache using exact `build_op_features`
    opt_raw = pd.read_parquet(OPT_DEEP_CACHE)
    panel = build_op_features(panel, opt_raw)

    # 3. Load & test PG LME + EIA on BOTH 6-Year (2020-2026) AND 21-Month (2025-03..2026-11)
    df_full_mkt = pd.read_parquet(CACHE_PARQUET_PATH)
    df_full_mkt = df_full_mkt[(df_full_mkt["trading_day"] >= "2019-10-08") & (df_full_mkt["trading_day"] <= EVAL_END)].copy()
    df_pg = build_or_load_pg_lme_eia(sorted(df_full_mkt["trading_day"].unique()))
    panel = panel.merge(df_pg, on=["trading_day", "symbol"], how="left")

    # Quick 6-Year (2020-2026) standalone check of PG LME + EIA on full 6-year market panel
    print("[3/4] Running 6-Year (2020-2026) validation of new PG `commodity_fundamentals` LME & EIA factors...")
    df_full_mkt["sector"] = df_full_mkt["symbol"].map(lambda s: sym_to_prod[s][1] if s in sym_to_prod else "其他")
    df_full_mkt.sort_values(["symbol", "trading_day"], inplace=True)

    def _fwd5(s: pd.Series) -> pd.Series:
        arr = s.to_numpy(dtype=float)
        out = np.full(len(arr), np.nan)
        for i in range(len(arr) - 5):
            w = arr[i + 1 : i + 6]
            if np.all(np.isfinite(w)):
                out[i] = float(np.prod(1.0 + w) - 1.0)
        return pd.Series(out, index=s.index)

    df_full_mkt["fwd_ret_5d"] = df_full_mkt.groupby("symbol", group_keys=False)["exec_ret_1d"].apply(_fwd5)
    df_full_mkt = df_full_mkt.merge(df_pg, on=["trading_day", "symbol"], how="left")
    df_6y = df_full_mkt[(df_full_mkt["trading_day"] >= "2020-01-02") & (df_full_mkt["trading_day"] <= EVAL_END)]

    pg_6y_eval = []
    for col, sub_filter in [
        ("LME_destock_20d", ["CU", "BC", "AL", "AO", "AD", "ZN", "NI", "SS", "PB", "SN"]),
        ("LME_cash3m_z60", ["CU", "BC", "AL", "AO", "AD", "ZN", "NI", "SS", "PB", "SN"]),
        ("LME_tight_combo", ["CU", "BC", "AL", "AO", "AD", "ZN", "NI", "SS", "PB", "SN"]),
        ("PG_EIA_cushing_tight", ["SC", "FU", "LU", "BU", "PG", "TA", "EG", "EB", "PP", "L", "MA"]),
    ]:
        sub = df_6y[df_6y["symbol"].isin(sub_filter)]
        # Time-series IC per commodity (since LME is 6 metals / EIA is energy macro)
        ts_ics = {}
        for sym, g in sub.groupby("symbol"):
            g2 = g[[col, "fwd_ret_5d"]].dropna()
            if len(g2) >= 100:
                ic = spearman_ic(g2[col].to_numpy(), g2["fwd_ret_5d"].to_numpy())
                if ic is not None and np.isfinite(ic):
                    ts_ics[sym] = round(float(ic), 4)
        # Cross-sectional within-group (min 5 assets)
        cs_ics = []
        for _, g in sub[["trading_day", col, "fwd_ret_5d"]].dropna().groupby("trading_day"):
            if len(g) >= 5:
                ic = spearman_ic(g[col].to_numpy(), g["fwd_ret_5d"].to_numpy())
                if ic is not None and np.isfinite(ic):
                    cs_ics.append(float(ic))
        cs_mean = round(float(np.mean(cs_ics)), 4) if len(cs_ics) >= 30 else None
        cs_t = newey_west_tstat(cs_ics, lag=5) if len(cs_ics) >= 30 else None
        # Yearly CS IC sign consistency
        yr_ics = {}
        for yr in range(2020, 2027):
            ys = sub[sub["trading_day"].str.startswith(str(yr))][["trading_day", col, "fwd_ret_5d"]].dropna()
            y_list = []
            for _, g in ys.groupby("trading_day"):
                if len(g) >= 5:
                    ic = spearman_ic(g[col].to_numpy(), g["fwd_ret_5d"].to_numpy())
                    if ic is not None and np.isfinite(ic):
                        y_list.append(float(ic))
            if len(y_list) >= 20:
                yr_ics[str(yr)] = round(float(np.mean(y_list)), 4)
        pg_6y_eval.append({
            "factor": col,
            "n_cs_days_6y": len(cs_ics),
            "cs_ic_6y": cs_mean,
            "cs_t_6y": round(float(cs_t), 2) if cs_t is not None else None,
            "yearly_cs_ic": yr_ics,
            "mean_ts_ic": round(float(np.mean(list(ts_ics.values()))), 4) if ts_ics else None,
            "pct_syms_pos_ts": round(float(np.mean([v > 0 for v in ts_ics.values()])), 2) if ts_ics else None,
            "per_sym_ts_ic": ts_ics,
        })

    # 4. Evaluate ALL Frozen VP Stars across 21 Months (14M 100% NEVER-SEEN BLIND OOS vs Old 7M!)
    print("[4/4] Running 21M Blind OOS truth test on frozen VP stars + 4-Engine Unified Fusion...")
    eval_df = panel[(panel["trading_day"] >= EVAL_START) & (panel["trading_day"] <= EVAL_END)].copy()
    blind_14m = eval_df[eval_df["trading_day"] < VP_OLD_7M_START]
    old_7m = eval_df[eval_df["trading_day"] >= VP_OLD_7M_START]
    p1_2025 = eval_df[eval_df["trading_day"] < SPLIT_2026]
    p2_26h1 = eval_df[(eval_df["trading_day"] >= SPLIT_2026) & (eval_df["trading_day"] < SPLIT_LATE)]
    p3_26late = eval_df[eval_df["trading_day"] >= SPLIT_LATE]

    core_cols = [c for c in ["M03_fut_smart_vs_retail_20d", "O03_opt_rr25_skew", "O04_opt_pcr_oi", "L0_07_margin_x_carry", "B04_mom_20d"] if c in eval_df.columns]

    vp_specs = [
        ("F14b_risk_crowding_share__dyn", -1.0),
        ("VP10_div_spec_beats_oversold", 1.0),
        ("VP11_div_cite_beats_oversold", 1.0),
        ("VP12_chase_exhaustion_fade", 1.0),
        ("VP15_risk_surge_x_rally_fade", 1.0),
        ("VP18_risk_x_optskew_crowd", 1.0),
        ("VP23_highsig_beats_mom20", 1.0),
        ("VP24_horizon_slope_beats_dip", 1.0),
    ]
    vp_audit = []
    for col, exp_sign in vp_specs:
        st_full = _cs_ic_stats(eval_df, col, "fwd_ret_5d", sector_neutral=False)
        st_sn = _cs_ic_stats(eval_df, col, "fwd_ret_5d", sector_neutral=True)
        st_b14 = _cs_ic_stats(blind_14m, col, "fwd_ret_5d")
        st_b14_sn = _cs_ic_stats(blind_14m, col, "fwd_ret_5d", sector_neutral=True)
        st_o7 = _cs_ic_stats(old_7m, col, "fwd_ret_5d")
        st_res = _residual_ic_vs_core(eval_df, col, core_cols, "fwd_ret_5d")
        sim_full = simulate_with_stickiness_audit(
            eval_df, [(col, exp_sign)], sizing="ew_linear", sector_neutral=True, horizon=5, lag=1, min_assets=8, cost_bps=10.0
        )
        sim_b14 = simulate_with_stickiness_audit(
            blind_14m, [(col, exp_sign)], sizing="ew_linear", sector_neutral=True, horizon=5, lag=1, min_assets=8, cost_bps=10.0
        )
        sec_p, sec_t = _sector_breadth(eval_df, col, exp_sign, "fwd_ret_5d")
        # Strict frozen-sign verdict on 14M NEVER-SEEN BLIND OOS
        b14_ic = st_b14_sn["mean_ic"] if st_b14_sn["mean_ic"] is not None else st_b14["mean_ic"]
        b14_sh = sim_b14.get("sharpe")
        if b14_ic is not None and (b14_ic * exp_sign > 0.005) and (b14_sh is not None and b14_sh >= 0.40):
            verdict = "SURVIVED_14M_BLIND_OOS"
        elif b14_ic is not None and (b14_ic * exp_sign > 0.0):
            verdict = "WEAK_POS_14M_BLIND"
        else:
            verdict = "FAILED_14M_BLIND_OOS"

        vp_audit.append({
            "factor": col,
            "frozen_sign": int(exp_sign),
            "verdict": verdict,
            "n_days_21m": st_full["n_days"],
            "ic_21m": st_full["mean_ic"],
            "t_21m": st_full["nw_t"],
            "sn_ic_21m": st_sn["mean_ic"],
            "b14_ic": st_b14["mean_ic"],
            "b14_sn_ic": st_b14_sn["mean_ic"],
            "b14_sn_t": st_b14_sn["nw_t"],
            "o7_ic": st_o7["mean_ic"],
            "resid_ic": st_res["mean_ic"],
            "resid_t": st_res["nw_t"],
            "sn_sh_21m": sim_full.get("sharpe"),
            "dyn_sh_21m": sim_full.get("dynamic_switching_sharpe"),
            "b14_sn_sh": b14_sh,
            "sticky_80": sim_full.get("pct_sticky_80"),
            "breadth_21m": f"{sec_p}/{sec_t}",
        })

    # 5. Four Engines + Unified Multi-Engine Fusion on 21M (412 trading days)
    engines: dict[str, list[tuple[str, float]]] = {
        "E1_AF_4Core": [
            ("AF05_policy_shock_intensity", 1.0),
            ("AF19_coverage_attention_shock", 1.0),
            ("AF09_calendar_pos_carry_vote", 1.0),
            ("AF13_wait_and_see_share", -1.0),
        ],
        "E2a_VP_S1DivRev_Frozen": [
            ("VP10_div_spec_beats_oversold", 1.0),
            ("VP11_div_cite_beats_oversold", 1.0),
            ("VP12_chase_exhaustion_fade", 1.0),
        ],
        "E2b_VP_Top5_Frozen": [
            ("VP10_div_spec_beats_oversold", 1.0),
            ("VP11_div_cite_beats_oversold", 1.0),
            ("VP12_chase_exhaustion_fade", 1.0),
            ("VP15_risk_surge_x_rally_fade", 1.0),
            ("VP23_highsig_beats_mom20", 1.0),
        ],
        "E3_OptDeep_3Core": [
            ("OP08_call_put_wall_asym", -1.0),
            ("OP12_iv_shock_5d", 1.0),
            ("OP04_otm_put_call_vol_skew", 1.0),
        ],
        "E4_Obj_L0_LME_EIA": [
            ("L0_07_margin_x_carry", 1.0),
            ("LME_tight_combo", 1.0),
            ("PG_EIA_cushing_tight", 1.0),
        ],
    }

    # Evaluate every standalone engine across all periods
    engine_stats: dict[str, Any] = {}
    engine_daily: dict[str, pd.Series] = {}
    for ename, terms in engines.items():
        valid_terms = [(c, w) for c, w in terms if c in eval_df.columns]
        per_res = {}
        for plbl, sdf in [
            ("Full_21M", eval_df),
            ("Blind_14M_2503_2605", blind_14m),
            ("Old_7M_2605_2611", old_7m),
            ("2025_Blind", p1_2025),
            ("2026_H1Q3", p2_26h1),
            ("2026_Late", p3_26late),
        ]:
            s_sn = simulate_with_stickiness_audit(
                sdf, valid_terms, sizing="ew_linear", sector_neutral=True, horizon=5, lag=1, min_assets=8, cost_bps=10.0
            )
            s_sn20 = simulate_with_stickiness_audit(
                sdf, valid_terms, sizing="ew_linear", sector_neutral=True, horizon=5, lag=1, min_assets=8, cost_bps=20.0
            )
            per_res[plbl] = {
                "n_days": s_sn.get("n_days"),
                "sn_sh_10bp": s_sn.get("sharpe"),
                "sn_sh_20bp": s_sn20.get("sharpe"),
                "ann_ret": s_sn.get("ann_ret"),
                "mdd": s_sn.get("mdd"),
                "dyn_sh": s_sn.get("dynamic_switching_sharpe"),
                "static_sh": s_sn.get("static_book_sharpe"),
                "sticky_80": s_sn.get("pct_sticky_80"),
                "dsr_p50": s_sn.get("dsr_p50"),
                "prod_status": s_sn.get("production_status"),
            }
        engine_stats[ename] = per_res
        engine_daily[ename] = _daily_sn_returns(eval_df, valid_terms, horizon=5, lag=1, cost_bps=10.0)

    # 4x4 Correlation Matrix
    ret_df = pd.DataFrame(engine_daily).dropna()
    corr_mat = ret_df.corr().round(3).to_dict()

    # Build Equal-Weight Multi-Engine Blends (1/K across orthogonal engines, zero parameter fitting!)
    blends_def = {
        "Blend_AF_OptDeep": ["E1_AF_4Core", "E3_OptDeep_3Core"],
        "Blend_AF_OptDeep_Obj": ["E1_AF_4Core", "E3_OptDeep_3Core", "E4_Obj_L0_LME_EIA"],
        "Blend_All4_AF_VP_Opt_Obj": ["E1_AF_4Core", "E2b_VP_Top5_Frozen", "E3_OptDeep_3Core", "E4_Obj_L0_LME_EIA"],
        "Blend_3Dyn_AF_VP_Opt": ["E1_AF_4Core", "E2b_VP_Top5_Frozen", "E3_OptDeep_3Core"],
    }
    blend_stats: dict[str, Any] = {}
    for bname, members in blends_def.items():
        b_ret = ret_df[members].mean(axis=1)
        # Also compute 20bp daily net series for honest stress test
        b_ret20 = pd.DataFrame({
            m: _daily_sn_returns(eval_df, [(c, w) for c, w in engines[m] if c in eval_df.columns], horizon=5, lag=1, cost_bps=20.0)
            for m in members
        }).dropna().mean(axis=1)

        def _stats_slice(s10: pd.Series, s20: pd.Series) -> dict[str, Any]:
            if len(s10) < 15:
                return {"n_days": len(s10)}
            arr = s10.to_numpy(dtype=float)
            ann = float(np.mean(arr) * 252.0)
            vol = float(np.std(arr, ddof=1) * math.sqrt(252.0))
            sh10 = round(ann / vol, 2) if vol > 1e-12 else None
            arr20 = s20.reindex(s10.index).dropna().to_numpy(dtype=float)
            sh20 = round(float(np.mean(arr20) / np.std(arr20, ddof=1) * math.sqrt(252.0)), 2) if len(arr20) > 10 and np.std(arr20, ddof=1) > 1e-12 else None
            return {
                "n_days": len(s10),
                "sh_10bp": sh10,
                "sh_20bp": sh20,
                "ann_ret": round(ann, 4),
                "cum_ret": round(float(np.prod(1.0 + arr) - 1.0), 4),
                "mdd": round(float(_max_drawdown(list(arr))), 4),
            }

        m_ser = b_ret.groupby(b_ret.index.str.slice(0, 7)).apply(lambda s: round(float(np.prod(1.0 + s.to_numpy()) - 1.0), 4))
        pos_m = int(sum(1 for v in m_ser.values if v > 0))
        blend_stats[bname] = {
            "members": members,
            "Full_21M": _stats_slice(b_ret, b_ret20),
            "Blind_14M_2503_2605": _stats_slice(b_ret[b_ret.index < VP_OLD_7M_START], b_ret20),
            "Old_7M_2605_2611": _stats_slice(b_ret[b_ret.index >= VP_OLD_7M_START], b_ret20),
            "2025_Blind": _stats_slice(b_ret[b_ret.index < SPLIT_2026], b_ret20),
            "2026_All": _stats_slice(b_ret[b_ret.index >= SPLIT_2026], b_ret20),
            "pos_months": f"{pos_m}/{len(m_ser)}",
            "monthly_returns": m_ser.to_dict(),
        }

    # LOSO (Leave-One-Sector-Out) on the flagship All4 & AF+Opt+Obj blends
    loso_res = {}
    all4_terms = (
        engines["E1_AF_4Core"] + engines["E2b_VP_Top5_Frozen"] + engines["E3_OptDeep_3Core"] + engines["E4_Obj_L0_LME_EIA"]
    )
    for sec in LARGE_SECTORS:
        sub = eval_df[eval_df["sector"] != sec]
        s_loso = simulate_with_stickiness_audit(
            sub, all4_terms, sizing="ew_linear", sector_neutral=True, horizon=5, lag=1, min_assets=8, cost_bps=10.0
        )
        loso_res[f"drop_{sec}"] = {
            "sn_sh_10bp": s_loso.get("sharpe"),
            "dyn_sh": s_loso.get("dynamic_switching_sharpe"),
            "mdd": s_loso.get("mdd"),
        }

    payload = {
        "generated_utc": datetime.now(ZoneInfo("UTC")).isoformat(),
        "eval_window": f"{EVAL_START}..{EVAL_END}",
        "vp_14m_blind_oos_window": f"{EVAL_START}..2026-05-22",
        "vp_21m_audit": vp_audit,
        "pg_lme_eia_6y_audit": pg_6y_eval,
        "engines_21m": engine_stats,
        "engine_corr_21m": corr_mat,
        "blends_21m": blend_stats,
        "loso_all4_21m": loso_res,
    }
    (OUT_DIR / "unified_21m.json").write_text(json.dumps(payload, indent=2, ensure_ascii=False))
    _write_report(payload)
    print(f"[DONE] Saved unified 21M audit to {OUT_DIR / 'RESULTS.md'}")
    return payload


def _fmt(v: Any, d: int = 3) -> str:
    if v is None:
        return "—"
    if isinstance(v, float):
        return f"{v:+.{d}f}"
    return str(v)


def _write_report(p: dict[str, Any]) -> None:
    lines = [
        "# Unified 21-Month (2025-03 ~ 2026-11) Multi-Engine Audit & Frozen VP 14M Blind OOS Truth Test",
        "",
        f"- **Full Eval Window**: `{p['eval_window']}` (~412 trading days, exceeds 250-day full-year production gate)",
        f"- **100% Never-Seen Blind OOS for Frozen VP Stars**: `{p['vp_14m_blind_oos_window']}` (~283 trading days NEVER seen during v1–v5 discovery!)",
        "- **Protocol**: True 14:59-to-14:59 executable returns, strict PIT (`< T-1 20:55 CST` / `effective_cn_day <= T`), `lag=1`, `h=5`, Double EW, 10bp & 20bp cost, zero weight fitting.",
        "",
        "## 1. Frozen VP Stars — 14-Month NEVER-SEEN Blind OOS Truth Test (`2025-03..2026-05` vs Old 7M)",
        "",
        "| Factor | Sign | Verdict (14M Blind) | Days | 21M IC(t) | 21M SN IC | 14M Blind IC | 14M Blind SN(t) | Old 7M IC | Resid IC(t) | 21M SN Sh | 21M Dyn Sh | 14M Blind Sh | Sticky80 | Breadth |",
        "| --- | :---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: |",
    ]
    for r in p["vp_21m_audit"]:
        res_s = f"{r['resid_ic']:+.4f} ({r['resid_t']:+.2f})" if r["resid_ic"] is not None else "—"
        b14sn = f"{r['b14_sn_ic']:+.4f} ({r['b14_sn_t']:+.2f})" if r["b14_sn_ic"] is not None else "—"
        ic21 = f"{r['ic_21m']:+.4f} ({r['t_21m']:+.2f})" if r["ic_21m"] is not None else "—"
        lines.append(
            f"| `{r['factor']}` | {'+' if r['frozen_sign']>0 else '-'} | `{r['verdict']}` | {r['n_days_21m']} | "
            f"{ic21} | {_fmt(r['sn_ic_21m'],4)} | {_fmt(r['b14_ic'],4)} | {b14sn} | {_fmt(r['o7_ic'],4)} | "
            f"{res_s} | {_fmt(r['sn_sh_21m'],2)} | {_fmt(r['dyn_sh_21m'],2)} | {_fmt(r['b14_sn_sh'],2)} | "
            f"{_fmt(r['sticky_80'],2)} | {r['breadth_21m']} |"
        )

    lines += [
        "",
        "## 2. Live PostgreSQL 5433 `commodity_fundamentals` (LME 6 Metals + EIA Cushing) — 6-Year Audit (`2020–2026`)",
        "",
        "| Factor | 6Y CS Days | 6Y Within-Group CS IC (t) | Mean TS IC | % Syms Pos TS | Yearly CS IC (2020..2026) |",
        "| --- | ---: | --- | ---: | ---: | --- |",
    ]
    for r in p["pg_lme_eia_6y_audit"]:
        cs_s = f"{r['cs_ic_6y']:+.4f} ({r['cs_t_6y']:+.2f})" if r["cs_ic_6y"] is not None else "—"
        y_s = ", ".join(f"{k}:{v:+.3f}" for k, v in r["yearly_cs_ic"].items())
        lines.append(f"| `{r['factor']}` | {r['n_cs_days_6y']} | {cs_s} | {_fmt(r['mean_ts_ic'],4)} | {_fmt(r['pct_syms_pos_ts'],2)} | {y_s} |")

    lines += [
        "",
        "## 3. Standalone Engines (21M Sector-Neutral EW, `lag=1`, 10bp / 20bp)",
        "",
        "| Engine | Full 21M Sh(10/20bp) | 21M AnnRet / MDD | 21M Pure Dyn Sh | Sticky80 | DSR(50) | 14M Blind Sh | Old 7M Sh | 2025 Sh | 2026 H1Q3 Sh | 2026 Late Sh | Gate Status |",
        "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for ename, d in p["engines_21m"].items():
        f = d["Full_21M"]
        lines.append(
            f"| `{ename}` | {_fmt(f['sn_sh_10bp'],2)} / {_fmt(f['sn_sh_20bp'],2)} | "
            f"{_fmt(f['ann_ret'],3)} / {_fmt(f['mdd'],3)} | {_fmt(f['dyn_sh'],2)} | {_fmt(f['sticky_80'],2)} | "
            f"{_fmt(f['dsr_p50'],2)} | {_fmt(d['Blind_14M_2503_2605']['sn_sh_10bp'],2)} | "
            f"{_fmt(d['Old_7M_2605_2611']['sn_sh_10bp'],2)} | {_fmt(d['2025_Blind']['sn_sh_10bp'],2)} | "
            f"{_fmt(d['2026_H1Q3']['sn_sh_10bp'],2)} | {_fmt(d['2026_Late']['sn_sh_10bp'],2)} | `{f['prod_status']}` |"
        )

    lines += [
        "",
        "## 4. Pairwise Engine Daily Return Correlation Matrix (21M SN)",
        "",
    ]
    enames = list(p["engine_corr_21m"].keys())
    lines.append("| Engine | " + " | ".join(f"`{e}`" for e in enames) + " |")
    lines.append("| --- | " + " | ".join(["---:"] * len(enames)) + " |")
    for e1 in enames:
        lines.append(f"| `{e1}` | " + " | ".join(f"{p['engine_corr_21m'][e1][e2]:+.3f}" for e2 in enames) + " |")

    lines += [
        "",
        "## 5. Equal-Weight (`1/E`) Unified Multi-Engine Blends (Zero Weight Optimization)",
        "",
        "| Blend | Members | Full 21M Sh(10/20bp) | 21M AnnRet / MDD | 14M Blind Sh | Old 7M Sh | 2025 Sh | 2026 Sh | Pos Months |",
        "| --- | --- | --- | --- | ---: | ---: | ---: | ---: | :---: |",
    ]
    for bname, b in p["blends_21m"].items():
        f = b["Full_21M"]
        lines.append(
            f"| `{bname}` | {', '.join(b['members'])} | {_fmt(f['sh_10bp'],2)} / {_fmt(f['sh_20bp'],2)} | "
            f"{_fmt(f['ann_ret'],3)} / {_fmt(f['mdd'],3)} | {_fmt(b['Blind_14M_2503_2605']['sh_10bp'],2)} | "
            f"{_fmt(b['Old_7M_2605_2611']['sh_10bp'],2)} | {_fmt(b['2025_Blind']['sh_10bp'],2)} | "
            f"{_fmt(b['2026_All']['sh_10bp'],2)} | {b['pos_months']} |"
        )

    lines += [
        "",
        "## 6. Leave-One-Sector-Out (LOSO) Robustness on `Blend_All4` (21M SN, 10bp)",
        "",
        "| Dropped Sector | 21M SN Sharpe | Pure Dyn Sharpe | MDD |",
        "| --- | ---: | ---: | ---: |",
    ]
    for k, v in p["loso_all4_21m"].items():
        lines.append(f"| `{k}` | {_fmt(v['sn_sh_10bp'],2)} | {_fmt(v['dyn_sh'],2)} | {_fmt(v['mdd'],3)} |")

    (OUT_DIR / "RESULTS.md").write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    run_unified_audit()
