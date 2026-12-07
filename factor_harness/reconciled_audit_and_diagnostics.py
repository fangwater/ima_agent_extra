"""Reconciled 21-Month Single-Ledger Audit, VP11 Funnel, PIT Replay Proof, & LME/EIA De-duplicated Audit.

Directly executes Astra's Action #1 & Action #2:
  1. Single canonical calendar-driven ledger (`unified_ledger.py`) across ALL engines, correlation,
     unified-account netted blends, and true engine-budget LOSO — zero accounting gap.
  2. Exact 6-stage VP11 coverage funnel after fixing `attribution_kind == 'cited_source'`.
  3. Automated PIT truncate-at-T replay-invariance proof on E1 (`AF05`, `AF19`, `AF09`, `AF13`).
  4. De-duplicated 6-metal LME (1-to-1: CU, AL, ZN, NI, PB, SN) & independent-weekly-release EIA audit
     + PG staleness days report.
  5. Pre-registered paired `AF21` filter-valve test (`E1` raw vs `E1 + AF21` filter) & RiskCapped E1 preview.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime
import json
import math
import os
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import psycopg

from .analyst_deep_factors import (
    EVAL_END,
    EVAL_START,
    PANEL_21M_OUT,
    RAW_VIEWS_CACHE,
    SPLIT_2026,
    SPLIT_LATE,
    WARMUP_START,
    _cs_ic_stats,
    _day_cutoffs,
    worker_group1_pillars,
    worker_group2_spreads,
    worker_group3_zones_actions,
    worker_group4_institutions,
)
from .evaluator import newey_west_tstat, spearman_ic
from .long_horizon_cache import CACHE_PARQUET_PATH
from .options_deep_v1 import build_op_features
from .report_data import build_commodity_product_map
from .sector_breadth_audit import LARGE_SECTORS, _add_causal_ts_demeaned
from .unified_21m_multi_engine import (
    OPT_DEEP_CACHE,
    PG_L2_CACHE,
    PG_MARKET_META_DSN,
    VP_21M_CACHE,
    VP_OLD_7M_START,
    build_or_load_vp_21m,
)
from .unified_ledger import (
    RiskCaps,
    blend_target_weights,
    build_daily_target_weights,
    compute_calendar_forward_returns,
    simulate_canonical_from_targets,
    summarize_ledger_slice,
)
from .view_pv_matching import _dir_div_pv_wins, _dir_resonance

OUT_DIR = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/research/reconciled-audit-v1")


def run_pit_truncate_invariance_proof(
    days: list[str],
    symbols: list[str],
    prod_to_sym: dict[str, tuple[str, str]],
    prev_close_map: dict[tuple[str, str], float],
) -> dict[str, Any]:
    """Delete all views after cutoff(T) and verify bit-for-bit identical E1 signals on all days <= T."""
    raw = pd.read_parquet(RAW_VIEWS_CACHE)
    test_cutoff_day = "2026-06-15"
    sub_days = [d for d in days if "2026-05-01" <= d <= "2026-06-25"]
    cut_map = dict(_day_cutoffs(sub_days))
    cut_ts = cut_map[test_cutoff_day]

    tmp_full = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/tmp/pit_proof_full.parquet")
    tmp_trunc = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/tmp/pit_proof_trunc.parquet")
    tmp_full.parent.mkdir(parents=True, exist_ok=True)
    raw_sub = raw[raw["avail_ts"] >= cut_map[sub_days[1]] - 35 * 86400]
    raw_sub.to_parquet(tmp_full, index=False)
    raw_sub[raw_sub["avail_ts"] < cut_ts].to_parquet(tmp_trunc, index=False)

    check_days = [d for d in sub_days if d <= test_cutoff_day]
    diffs: dict[str, float] = {}
    for label, fn, extra in [
        ("AF05_policy_shock_intensity", worker_group1_pillars, ()),
        ("AF09_calendar_pos_carry_vote", worker_group2_spreads, (prod_to_sym,)),
        ("AF13_wait_and_see_share", worker_group3_zones_actions, (prev_close_map,)),
        ("AF19_coverage_attention_shock", worker_group4_institutions, ({},)),
    ]:
        df_a = fn((str(tmp_full), sub_days, symbols, *extra))
        df_b = fn((str(tmp_trunc), sub_days, symbols, *extra))
        m = df_a[df_a["trading_day"].isin(check_days)].merge(
            df_b[df_b["trading_day"].isin(check_days)],
            on=["trading_day", "symbol"],
            suffixes=("_full", "_trunc"),
            how="outer",
        )
        va = m[f"{label}_full"].to_numpy(dtype=float)
        vb = m[f"{label}_trunc"].to_numpy(dtype=float)
        both_nan = np.isnan(va) & np.isnan(vb)
        both_fin = np.isfinite(va) & np.isfinite(vb)
        mismatch_mask = ~(both_nan | both_fin)
        if np.any(mismatch_mask):
            diffs[label] = float("inf")
        else:
            diffs[label] = float(np.max(np.abs(va[both_fin] - vb[both_fin]))) if np.any(both_fin) else 0.0

    tmp_full.unlink(missing_ok=True)
    tmp_trunc.unlink(missing_ok=True)
    all_zero = all(v == 0.0 for v in diffs.values())
    return {
        "cutoff_day": test_cutoff_day,
        "days_checked": len(check_days),
        "max_abs_diff_by_factor": diffs,
        "exact_invariance_passed": all_zero,
    }


def run_dedup_lme_eia_audit() -> dict[str, Any]:
    """Audit LME on 6 independent primary metals (1-to-1) and EIA on independent weekly releases + staleness."""
    df_mkt = pd.read_parquet(CACHE_PARQUET_PATH)
    df_mkt = df_mkt[(df_mkt["trading_day"] >= "2019-10-08") & (df_mkt["trading_day"] <= EVAL_END)].copy()
    df_mkt = compute_calendar_forward_returns(df_mkt, horizon=5, lag=1)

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

    all_days = sorted(df_mkt["trading_day"].unique())
    td_idx = pd.Index(all_days, name="trading_day")
    eval_days_6y = [d for d in all_days if d >= "2020-01-02"]

    # Staleness stats per source
    staleness: dict[str, Any] = {}
    for src, g in df_obs.groupby("source"):
        eff_dates = sorted(g["effective_cn_day"].unique())
        eff_arr = np.array([date.fromisoformat(x) for x in eff_dates])
        gaps = []
        for d in eval_days_6y:
            dd = date.fromisoformat(d)
            pos = int(np.searchsorted(eff_arr, dd, side="right")) - 1
            if pos >= 0:
                gaps.append((dd - eff_arr[pos]).days)
        staleness[src] = {
            "median_stale_cal_days": round(float(np.median(gaps)), 1) if gaps else None,
            "p95_stale_cal_days": round(float(np.quantile(gaps, 0.95)), 1) if gaps else None,
            "max_stale_cal_days": int(max(gaps)) if gaps else None,
        }

    # 1. LME 6 independent metals ONLY (CU, AL, ZN, NI, PB, SN) — zero Al x 3 / Cu x 2 / Ni x 2 duplication!
    primary_6 = ["CU", "AL", "ZN", "NI", "PB", "SN"]
    df_pg = pd.read_parquet(PG_L2_CACHE)
    df_lme6 = df_mkt[df_mkt["symbol"].isin(primary_6)].merge(df_pg, on=["trading_day", "symbol"], how="left")
    df_lme6 = df_lme6[df_lme6["trading_day"] >= "2020-01-02"]
    lme_res = []
    for col in ("LME_destock_20d", "LME_cash3m_z60", "LME_tight_combo"):
        ics = []
        for _, g in df_lme6[["trading_day", col, "cal_fwd_ret_5d"]].dropna().groupby("trading_day"):
            if len(g) == 6:
                ic = spearman_ic(g[col].to_numpy(), g["cal_fwd_ret_5d"].to_numpy())
                if ic is not None and np.isfinite(ic):
                    ics.append(float(ic))
        t_val = newey_west_tstat(ics, lag=5)
        ts_by_m = {}
        for m in primary_6:
            gm = df_lme6[df_lme6["symbol"] == m][[col, "cal_fwd_ret_5d"]].dropna()
            if len(gm) >= 100:
                ic = spearman_ic(gm[col].to_numpy(), gm["cal_fwd_ret_5d"].to_numpy())
                if ic is not None:
                    ts_by_m[m] = round(float(ic), 4)
        lme_res.append(
            {
                "factor": col,
                "n_days_all6": len(ics),
                "cs_ic_6metals": round(float(np.mean(ics)), 4) if ics else None,
                "cs_t_6metals": round(float(t_val), 2) if t_val is not None else None,
                "per_metal_ts_ic": ts_by_m,
            }
        )

    # 2. EIA independent weekly release events ONLY (test SC 5-day forward return right on each new weekly release!)
    eia_cush = df_obs[df_obs["series_id"] == "W_EPC0_SAX_YCUOK_MBBL"].sort_values("effective_cn_day").drop_duplicates("effective_cn_day", keep="last")
    eia_util = df_obs[df_obs["series_id"] == "WPULEUS3"].sort_values("effective_cn_day").drop_duplicates("effective_cn_day", keep="last")
    eia_w = eia_cush[["effective_cn_day", "value"]].rename(columns={"value": "cush"}).merge(
        eia_util[["effective_cn_day", "value"]].rename(columns={"value": "util"}), on="effective_cn_day", how="inner"
    )
    eia_w["cush_z52"] = (eia_w["cush"] - eia_w["cush"].rolling(52, min_periods=20).mean()) / eia_w["cush"].rolling(52, min_periods=20).std()
    eia_w["util_z52"] = (eia_w["util"] - eia_w["util"].rolling(52, min_periods=20).mean()) / eia_w["util"].rolling(52, min_periods=20).std()
    eia_w["cush_wow"] = -(np.log(eia_w["cush"]) - np.log(eia_w["cush"].shift(1)))
    eia_w["tight_z52"] = -0.5 * eia_w["cush_z52"].clip(-3, 3) + 0.5 * eia_w["util_z52"].clip(-3, 3)

    # Map each weekly effective_cn_day to the FIRST China trading day >= effective_cn_day
    sc_mkt = df_mkt[df_mkt["symbol"] == "SC"].sort_values("trading_day")
    sc_days = sc_mkt["trading_day"].to_numpy()
    sc_ret5 = dict(zip(sc_mkt["trading_day"], sc_mkt["cal_fwd_ret_5d"]))
    ev_rows = []
    for r in eia_w[eia_w["effective_cn_day"] >= "2020-01-02"].itertuples(index=False):
        pos = int(np.searchsorted(sc_days, r.effective_cn_day, side="left"))
        if pos < len(sc_days):
            td = str(sc_days[pos])
            r5 = sc_ret5.get(td, float("nan"))
            if np.isfinite(r5):
                ev_rows.append((td, float(r.cush_wow), float(r.tight_z52), float(r5)))
    df_ev = pd.DataFrame(ev_rows, columns=["trading_day", "cush_wow", "tight_z52", "sc_fwd5"]).dropna()
    eia_event_res = {
        "n_independent_weekly_releases": len(df_ev),
        "cush_wow_ic_on_SC": round(float(spearman_ic(df_ev["cush_wow"].to_numpy(), df_ev["sc_fwd5"].to_numpy()) or 0.0), 4),
        "tight_z52_ic_on_SC": round(float(spearman_ic(df_ev["tight_z52"].to_numpy(), df_ev["sc_fwd5"].to_numpy()) or 0.0), 4),
        "cush_wow_dir_hit_rate": round(float(np.mean((df_ev["cush_wow"] * df_ev["sc_fwd5"]) > 0)), 3),
        "tight_z52_dir_hit_rate": round(float(np.mean((df_ev["tight_z52"] * df_ev["sc_fwd5"]) > 0)), 3),
    }

    return {"staleness": staleness, "lme_6_independent_metals": lme_res, "eia_independent_weekly_releases": eia_event_res}


def run_reconciled_audit() -> dict[str, Any]:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    panel = pd.read_parquet(PANEL_21M_OUT)
    # Replace row-shifted forward returns with exact calendar-aligned forward returns!
    panel = compute_calendar_forward_returns(panel, horizon=5, lag=1)

    valid_syms = set(panel["symbol"].unique())
    prod_to_sym, sym_to_prod = build_commodity_product_map(valid_syms)
    symbols = sorted(s for s in sym_to_prod if s in valid_syms)
    days = sorted(d for d in panel["trading_day"].unique() if WARMUP_START <= d <= EVAL_END)
    prev_close_map = {
        (r.trading_day, r.symbol): float(r.cal_prev_close_1459)
        for r in panel[["trading_day", "symbol", "cal_prev_close_1459"]].dropna().itertuples(index=False)
    }

    print("[1/5] Rebuilding 21M VP cache with fixed `attribution_kind == 'cited_source'` & logging VP11 funnel...")
    vp_base = build_or_load_vp_21m(panel, prod_to_sym, symbols, force_rebuild=True)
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
    p_skew = panel["O03_opt_rr25_skew__dyn"].to_numpy(dtype=float)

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

    # Exact VP11 coverage funnel after fix
    ev_sub = panel[(panel["trading_day"] >= EVAL_START) & (panel["trading_day"] <= EVAL_END)]
    vp11_funnel = {
        "root_cause_before_fix": "attribution_kind enum in PG is 'cited_source' (72,138 rows), not 'cited_external'/'cited'/'external'",
        "s20_valid_sym_days": int(ev_sub["S20_author_minus_cited_gap"].notna().sum()),
        "s20_dyn_valid_sym_days": int(ev_sub["S20_author_minus_cited_gap__dyn"].notna().sum()),
        "vp11_valid_sym_days": int(ev_sub["VP11_div_cite_beats_oversold"].notna().sum()),
        "vp11_days_ge8_syms": int((ev_sub.groupby("trading_day")["VP11_div_cite_beats_oversold"].count() >= 8).sum()),
        "vp11_21m_ic": _cs_ic_stats(ev_sub, "VP11_div_cite_beats_oversold", "cal_fwd_ret_5d"),
        "vp11_14m_blind_ic": _cs_ic_stats(ev_sub[ev_sub["trading_day"] < VP_OLD_7M_START], "VP11_div_cite_beats_oversold", "cal_fwd_ret_5d"),
        "vp11_14m_blind_sn_ic": _cs_ic_stats(ev_sub[ev_sub["trading_day"] < VP_OLD_7M_START], "VP11_div_cite_beats_oversold", "cal_fwd_ret_5d", sector_neutral=True),
    }

    # Merge Deep Options + PG LME/EIA
    panel = build_op_features(panel, pd.read_parquet(OPT_DEEP_CACHE))
    panel = panel.merge(pd.read_parquet(PG_L2_CACHE), on=["trading_day", "symbol"], how="left")

    print("[2/5] Running PIT Truncate-at-T Replay-Invariance Proof...")
    pit_proof = run_pit_truncate_invariance_proof(days, symbols, prod_to_sym, prev_close_map)

    print("[3/5] Running De-duplicated LME 6-Metal & Independent Weekly EIA Release Audit...")
    lme_eia_audit = run_dedup_lme_eia_audit()

    print("[4/5] Running Single Canonical Ledger across ALL engines, AF21 filter valve, RiskCaps, Blends, & True LOSO...")
    eval_df = panel[(panel["trading_day"] >= WARMUP_START) & (panel["trading_day"] <= EVAL_END)].copy()

    engine_defs: dict[str, tuple[list[tuple[str, float]], str | None, RiskCaps | None]] = {
        "E1_AF_4Core_Raw": ([("AF05_policy_shock_intensity", 1.0), ("AF19_coverage_attention_shock", 1.0), ("AF09_calendar_pos_carry_vote", 1.0), ("AF13_wait_and_see_share", -1.0)], None, None),
        "E1_AF_4Core_ShadowCapped": ([("AF05_policy_shock_intensity", 1.0), ("AF19_coverage_attention_shock", 1.0), ("AF09_calendar_pos_carry_vote", 1.0), ("AF13_wait_and_see_share", -1.0)], None, RiskCaps()),
        "E1_with_AF21_Valve": ([("AF05_policy_shock_intensity", 1.0), ("AF19_coverage_attention_shock", 1.0), ("AF09_calendar_pos_carry_vote", 1.0), ("AF13_wait_and_see_share", -1.0)], "AF21_conditionality_ratio", None),
        "E1_AF05_PolicyOnly": ([("AF05_policy_shock_intensity", 1.0)], None, None),
        "E1_AF19_AttentionOnly": ([("AF19_coverage_attention_shock", 1.0)], None, None),
        "E2a_VP_S1DivRev_FixedVP11": ([("VP10_div_spec_beats_oversold", 1.0), ("VP11_div_cite_beats_oversold", 1.0), ("VP12_chase_exhaustion_fade", 1.0)], None, None),
        "E2b_VP_Top5_FixedVP11": ([("VP10_div_spec_beats_oversold", 1.0), ("VP11_div_cite_beats_oversold", 1.0), ("VP12_chase_exhaustion_fade", 1.0), ("VP15_risk_surge_x_rally_fade", 1.0), ("VP23_highsig_beats_mom20", 1.0)], None, None),
        "E3_OptDeep_3Core": ([("OP08_call_put_wall_asym", -1.0), ("OP12_iv_shock_5d", 1.0), ("OP04_otm_put_call_vol_skew", 1.0)], None, None),
        "E4_Obj_L0_LME_EIA": ([("L0_07_margin_x_carry", 1.0), ("LME_tight_combo", 1.0), ("PG_EIA_cushing_tight", 1.0)], None, None),
    }

    targets_map: dict[str, dict[str, dict[str, float]]] = {}
    led10_map = {}
    led20_map = {}
    engine_reports: dict[str, Any] = {}

    slices = [
        ("Full_21M", EVAL_START, EVAL_END),
        ("Blind_14M_2503_2605", EVAL_START, "2026-05-22"),
        ("Old_7M_2605_2611", VP_OLD_7M_START, EVAL_END),
        ("2025_Slice", EVAL_START, "2025-12-31"),
        ("2026_H1Q3", SPLIT_2026, "2026-08-21"),
        ("2026_Late", SPLIT_LATE, EVAL_END),
    ]

    for ename, (terms, fcol, caps) in engine_defs.items():
        tw = build_daily_target_weights(eval_df, terms, sector_neutral=True, min_assets=8, filter_col=fcol)
        l10 = simulate_canonical_from_targets(eval_df, tw, horizon=5, lag=1, cost_bps_per_side=5.0, risk_caps=caps)
        l20 = simulate_canonical_from_targets(eval_df, tw, horizon=5, lag=1, cost_bps_per_side=10.0, risk_caps=caps)
        targets_map[ename] = tw
        led10_map[ename] = l10
        led20_map[ename] = l20
        engine_reports[ename] = {
            sl: summarize_ledger_slice(l10, start_day=s, end_day=e, ledger_20bp=l20) for sl, s, e in slices
        }

    # Exact reconciliation check on E4 & all blends using unified-account order netting!
    core_engines = ["E1_AF_4Core_Raw", "E2b_VP_Top5_FixedVP11", "E3_OptDeep_3Core", "E4_Obj_L0_LME_EIA"]
    ret_series = {
        k: led10_map[k].daily.set_index("trading_day")["net_ret"].loc[lambda s: (s.index >= EVAL_START) & (s.index <= EVAL_END)]
        for k in core_engines
    }
    corr_df = pd.DataFrame(ret_series).dropna()
    corr_mat = corr_df.corr().round(3).to_dict()

    blend_defs = {
        "Netted_E1_E4_AF_Obj": ["E1_AF_4Core_Raw", "E4_Obj_L0_LME_EIA"],
        "Netted_E1_E3_E4": ["E1_AF_4Core_Raw", "E3_OptDeep_3Core", "E4_Obj_L0_LME_EIA"],
        "Netted_All4": ["E1_AF_4Core_Raw", "E2b_VP_Top5_FixedVP11", "E3_OptDeep_3Core", "E4_Obj_L0_LME_EIA"],
    }
    blend_reports: dict[str, Any] = {}
    reconcile_check: dict[str, Any] = {}
    for bname, members in blend_defs.items():
        btw = blend_target_weights([targets_map[m] for m in members])
        bl10 = simulate_canonical_from_targets(eval_df, btw, horizon=5, lag=1, cost_bps_per_side=5.0)
        bl20 = simulate_canonical_from_targets(eval_df, btw, horizon=5, lag=1, cost_bps_per_side=10.0)
        blend_reports[bname] = {
            sl: summarize_ledger_slice(bl10, start_day=s, end_day=e, ledger_20bp=bl20) for sl, s, e in slices
        }
        # Exact gross-return identity proof: blended gross_ret == exact 1/K average of member gross_rets!
        g_blend = bl10.daily.set_index("trading_day")["gross_ret"]
        g_avg = pd.DataFrame({m: led10_map[m].daily.set_index("trading_day")["gross_ret"] for m in members}).mean(axis=1)
        common = g_blend.index.intersection(g_avg.index)
        max_gross_diff = float(np.max(np.abs(g_blend.loc[common] - g_avg.loc[common])))
        # Cost savings from unified-account order netting
        c_blend = float(bl10.daily.set_index("trading_day").loc[EVAL_START:EVAL_END, "cost"].sum())
        c_sep = float(pd.DataFrame({m: led10_map[m].daily.set_index("trading_day").loc[EVAL_START:EVAL_END, "cost"] for m in members}).mean(axis=1).sum())
        reconcile_check[bname] = {
            "max_daily_gross_diff_vs_avg": round(max_gross_diff, 12),
            "unified_netted_cost_bp": round(c_blend * 10000.0, 2),
            "separate_accounts_cost_bp": round(c_sep * 10000.0, 2),
            "netting_cost_saved_bp": round((c_sep - c_blend) * 10000.0, 2),
        }

    # True Engine-Budget LOSO on E1_AF_4Core_Raw AND Netted_All4
    print("[5/5] Running True Engine-Budget LOSO (re-building each engine cleanly on remaining sectors)...")
    loso_e1: dict[str, Any] = {}
    loso_all4: dict[str, Any] = {}
    for sec in LARGE_SECTORS:
        sub_df = eval_df[eval_df["sector"] != sec]
        tw_e1 = build_daily_target_weights(sub_df, engine_defs["E1_AF_4Core_Raw"][0], sector_neutral=True, min_assets=8)
        l10_e1 = simulate_canonical_from_targets(sub_df, tw_e1, horizon=5, lag=1, cost_bps_per_side=5.0)
        l20_e1 = simulate_canonical_from_targets(sub_df, tw_e1, horizon=5, lag=1, cost_bps_per_side=10.0)
        loso_e1[f"drop_{sec}"] = summarize_ledger_slice(l10_e1, start_day=EVAL_START, end_day=EVAL_END, ledger_20bp=l20_e1)

        sub_tws = [
            build_daily_target_weights(sub_df, engine_defs[m][0], sector_neutral=True, min_assets=8)
            for m in core_engines
        ]
        btw_sub = blend_target_weights(sub_tws)
        l10_a4 = simulate_canonical_from_targets(sub_df, btw_sub, horizon=5, lag=1, cost_bps_per_side=5.0)
        l20_a4 = simulate_canonical_from_targets(sub_df, btw_sub, horizon=5, lag=1, cost_bps_per_side=10.0)
        loso_all4[f"drop_{sec}"] = summarize_ledger_slice(l10_a4, start_day=EVAL_START, end_day=EVAL_END, ledger_20bp=l20_a4)

    # AF21 paired filter incremental difference (daily net_ret difference: E1_with_AF21 - E1_Raw)
    d_raw = led10_map["E1_AF_4Core_Raw"].daily.set_index("trading_day").loc[EVAL_START:EVAL_END, "net_ret"]
    d_val = led10_map["E1_with_AF21_Valve"].daily.set_index("trading_day").loc[EVAL_START:EVAL_END, "net_ret"]
    diff_af21 = (d_val - d_raw).dropna()
    t_diff = newey_west_tstat(list(diff_af21.to_numpy()), lag=5)
    af21_paired = {
        "n_days": len(diff_af21),
        "mean_daily_diff_bp": round(float(diff_af21.mean() * 10000.0), 3),
        "ann_diff": round(float(diff_af21.mean() * 252.0), 4),
        "nw_t_diff": round(float(t_diff), 2) if t_diff is not None else None,
        "raw_sh_10bp": engine_reports["E1_AF_4Core_Raw"]["Full_21M"]["sharpe_10bp_rt"],
        "valve_sh_10bp": engine_reports["E1_with_AF21_Valve"]["Full_21M"]["sharpe_10bp_rt"],
        "raw_mdd": engine_reports["E1_AF_4Core_Raw"]["Full_21M"]["mdd"],
        "valve_mdd": engine_reports["E1_with_AF21_Valve"]["Full_21M"]["mdd"],
    }

    payload = {
        "generated_utc": datetime.now(ZoneInfo("UTC")).isoformat(),
        "cost_convention": "cost = sum(|w_t - w_{t-1}|) * (cost_bps_per_side / 10000); 5bp/side = 10bp RT, 10bp/side = 20bp RT",
        "vp11_funnel": vp11_funnel,
        "pit_invariance_proof": pit_proof,
        "dedup_lme_eia_audit": lme_eia_audit,
        "reconcile_check": reconcile_check,
        "af21_paired_valve_test": af21_paired,
        "engines": engine_reports,
        "engine_corr": corr_mat,
        "blends": blend_reports,
        "loso_e1": loso_e1,
        "loso_all4": loso_all4,
    }
    (OUT_DIR / "reconciled_audit.json").write_text(json.dumps(payload, indent=2, ensure_ascii=False))
    _write_md(payload)
    print(f"[DONE] Saved reconciled single-ledger audit to {OUT_DIR / 'RESULTS.md'}")
    return payload


def _f(v: Any, d: int = 2) -> str:
    if v is None:
        return "—"
    return f"{float(v):+.{d}f}"


def _write_md(p: dict[str, Any]) -> None:
    vf = p["vp11_funnel"]
    pp = p["pit_invariance_proof"]
    af21 = p["af21_paired_valve_test"]
    lines = [
        "# Reconciled Single-Ledger 21M Audit & Astra Action #1/#2 Verification",
        "",
        f"- **Cost Convention**: `{p['cost_convention']}`",
        f"- **PIT Truncate-at-T Invariance Proof (`{pp['cutoff_day']}`, {pp['days_checked']}d)**: `PASS={pp['exact_invariance_passed']}` (`max_abs_diff={pp['max_abs_diff_by_factor']}`)",
        f"- **VP11 Funnel Fix**: `{vf['root_cause_before_fix']}` → restored `S20={vf['s20_valid_sym_days']:,}` sym-days, `VP11={vf['vp11_valid_sym_days']:,}` sym-days across **{vf['vp11_days_ge8_syms']}** days (`21M IC={vf['vp11_21m_ic']['mean_ic']}`, `14M Blind SN IC={vf['vp11_14m_blind_sn_ic']['mean_ic']} (t={vf['vp11_14m_blind_sn_ic']['nw_t']})`)",
        "",
        "## 1. Exact Accounting Reconciliation Proof (Unified-Account Blends vs Member Gross Avg)",
        "",
        "| Blend | Max Daily Gross Diff | Unified Netted Cost (bp) | Separate Accounts Cost (bp) | Netting Cost Saved (bp) |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    for b, rc in p["reconcile_check"].items():
        lines.append(f"| `{b}` | `{rc['max_daily_gross_diff_vs_avg']:.12f}` | {rc['unified_netted_cost_bp']:.1f} | {rc['separate_accounts_cost_bp']:.1f} | **+{rc['netting_cost_saved_bp']:.1f}** |")

    lines += [
        "",
        "## 2. Reconciled Single-Ledger Engines (Continuous Calendar -> Date Slice, 10bp RT / 20bp RT)",
        "",
        "| Engine | Full 21M Sh(10/20bp) | AnnRet / MDD | CI95 Low (bp/d) | DSR(50) | Sticky80 | 14M Blind | Old 7M | 2025 | 26H1Q3 | 26Late | PosMo | Gate |",
        "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: | --- |",
    ]
    for ename, d in p["engines"].items():
        f = d["Full_21M"]
        lines.append(
            f"| `{ename}` | {_f(f['sharpe_10bp_rt'])} / {_f(f['sharpe_20bp_rt'])} | {_f(f['ann_ret'],3)} / {_f(f['mdd'],3)} | "
            f"{_f(f['ci95_lower_daily_bp'],2)} | {_f(f['dsr_p50'],2)} | {_f(f['pct_sticky_80'],2)} | "
            f"{_f(d['Blind_14M_2503_2605']['sharpe_10bp_rt'])} | {_f(d['Old_7M_2605_2611']['sharpe_10bp_rt'])} | "
            f"{_f(d['2025_Slice']['sharpe_10bp_rt'])} | {_f(d['2026_H1Q3']['sharpe_10bp_rt'])} | {_f(d['2026_Late']['sharpe_10bp_rt'])} | "
            f"{f['pos_months']} | `{f['strict_gate_status']}` |"
        )

    lines += [
        "",
        "## 3. Unified-Account Netted Multi-Engine Blends (Exact Same Single Ledger)",
        "",
        "| Blend | Full 21M Sh(10/20bp) | AnnRet / MDD | CI95 Low (bp/d) | DSR(50) | 14M Blind | Old 7M | 2025 | 26H1Q3 | 26Late | PosMo |",
        "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: |",
    ]
    for bname, d in p["blends"].items():
        f = d["Full_21M"]
        lines.append(
            f"| `{bname}` | {_f(f['sharpe_10bp_rt'])} / {_f(f['sharpe_20bp_rt'])} | {_f(f['ann_ret'],3)} / {_f(f['mdd'],3)} | "
            f"{_f(f['ci95_lower_daily_bp'],2)} | {_f(f['dsr_p50'],2)} | {_f(d['Blind_14M_2503_2605']['sharpe_10bp_rt'])} | "
            f"{_f(d['Old_7M_2605_2611']['sharpe_10bp_rt'])} | {_f(d['2025_Slice']['sharpe_10bp_rt'])} | "
            f"{_f(d['2026_H1Q3']['sharpe_10bp_rt'])} | {_f(d['2026_Late']['sharpe_10bp_rt'])} | {f['pos_months']} |"
        )

    lines += [
        "",
        "## 4. Pre-Registered Paired `AF21` Filter-Valve Test (`E1_with_AF21_Valve` minus `E1_AF_4Core_Raw`)",
        "",
        f"- Raw Sh(10bp): `{af21['raw_sh_10bp']}` (MDD `{af21['raw_mdd']}`) vs Valve Sh(10bp): `{af21['valve_sh_10bp']}` (MDD `{af21['valve_mdd']}`)",
        f"- Paired daily incremental diff: `{af21['mean_daily_diff_bp']:+.3f} bp/day` (Ann `{af21['ann_diff']:+.4f}`, NW `t = {af21['nw_t_diff']}`)",
        "",
        "## 5. True Engine-Budget LOSO (Rebuilt Per Dropped Sector)",
        "",
        "| Dropped Sector | `E1_AF_4Core` Sh(10/20bp) | `Netted_All4` Sh(10/20bp) |",
        "| --- | --- | --- |",
    ]
    for k in p["loso_e1"]:
        e1 = p["loso_e1"][k]
        a4 = p["loso_all4"][k]
        lines.append(f"| `{k}` | {_f(e1['sharpe_10bp_rt'])} / {_f(e1['sharpe_20bp_rt'])} | {_f(a4['sharpe_10bp_rt'])} / {_f(a4['sharpe_20bp_rt'])} |")

    le = p["dedup_lme_eia_audit"]
    lines += [
        "",
        "## 6. De-duplicated LME 6 Metals & Independent Weekly EIA Releases (2020–2026)",
        "",
        f"- **PG Staleness (calendar days from last `effective_cn_day`)**: `{le['staleness']}`",
        f"- **EIA Independent Weekly Releases on `SC` (`N={le['eia_independent_weekly_releases']['n_independent_weekly_releases']}`)**: "
        f"`cush_wow IC={le['eia_independent_weekly_releases']['cush_wow_ic_on_SC']}` (hit `{le['eia_independent_weekly_releases']['cush_wow_dir_hit_rate']}`), "
        f"`tight_z52 IC={le['eia_independent_weekly_releases']['tight_z52_ic_on_SC']}` (hit `{le['eia_independent_weekly_releases']['tight_z52_dir_hit_rate']}`)",
        "",
        "| LME Factor (6 Primary Metals Only) | Days(all 6) | 6-Metal CS IC (t) | Per-Metal TS IC |",
        "| --- | ---: | --- | --- |",
    ]
    for r in le["lme_6_independent_metals"]:
        ts_s = ", ".join(f"{k}:{v:+.3f}" for k, v in r["per_metal_ts_ic"].items())
        lines.append(f"| `{r['factor']}` | {r['n_days_all6']} | {_f(r['cs_ic_6metals'],4)} ({_f(r['cs_t_6metals'],2)}) | {ts_s} |")

    (OUT_DIR / "RESULTS.md").write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    run_reconciled_audit()
