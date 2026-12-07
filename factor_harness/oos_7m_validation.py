"""Frozen 7-Month (2026-05 to 2026-11) Blind Out-of-Sample Truth Test.

ZERO parameter changes, ZERO sign flips, ZERO formula edits from v3/v3.1/v4/ViewxPV!
Splits the expanded 1.09M-view corpus cleanly into:
- Causal warm-up:    2026-04-20 .. 2026-05-22 (strictly for 20d EMA / ts_z20 / prior-revision warm-up)
- TRUE BLIND OOS:    2026-05-25 .. 2026-08-21 (~64 trading days NEVER SEEN during v1-v4 discovery!)
- ORIGINAL WINDOW:   2026-08-24 .. 2026-11-30 (~65 trading days, now with 100% complete August)
- FULL 7-MONTH SPAN: 2026-05-25 .. 2026-11-30 (~129 trading days, 6 full months Jun-Nov + late May)

Persists the built strict-PIT panel to NVMe Parquet for instant future reuse.
"""
from __future__ import annotations

from bisect import bisect_left
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta
import json
import math
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from .admission_gates import simulate_with_stickiness_audit
from .evaluator import _average_ranks, _max_drawdown, _rank_z, newey_west_tstat, spearman_ic
from .long_horizon_cache import CACHE_PARQUET_PATH
from .long_horizon_eval import build_long_horizon_features
from .objective_l0_l2_eval import PANEL_OUT as L0_L2_PANEL_PATH
from .report_data import build_commodity_product_map
from .sector_breadth_audit import LARGE_SECTORS, _add_causal_ts_demeaned
from .subjective_v3 import _conv_num
from .subjective_v31_dual import L1Fact, V31View, _inst_mean, load_v31_corpus
from .view_pv_matching import _dir_div_pv_wins, _dir_resonance

LOCAL_TZ = ZoneInfo("Asia/Shanghai")
NIGHT_CUTOFF = time(20, 55, 0)

PANEL_CACHE_7M = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/data/fundamental_research/subj_vp_panel_7m_202605_202611.parquet")
OUT_DIR = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/research/oos-7month-truth-v5")
ATLAS_V5_JSON = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/research/factor-atlas-v4/atlas_v5_7m.json")

WARMUP_START = "2026-04-20"
EVAL_START = "2026-05-25"
OOS_SPLIT = "2026-08-24"  # Strictly < OOS_SPLIT is 100% BLIND OOS; >= OOS_SPLIT is Original Discovery Window!
EVAL_END = "2026-11-30"


def build_or_load_7m_panel(*, force_rebuild: bool = False) -> pd.DataFrame:
    if PANEL_CACHE_7M.exists() and not force_rebuild:
        print(f"  [Cache] Loading persisted 7-month strict-PIT panel from {PANEL_CACHE_7M}...")
        return pd.read_parquet(PANEL_CACHE_7M)

    print("[1/4] Loading market/1-min PV/L0/L2 panel (2026-01..2026-11 for clean 60d causal PV Z-scores)...")
    df_raw = pd.read_parquet(CACHE_PARQUET_PATH)
    df_raw = df_raw[(df_raw["trading_day"] >= "2026-01-01") & (df_raw["trading_day"] <= EVAL_END)].copy()
    df_mkt = build_long_horizon_features(df_raw)
    df_l0l2 = pd.read_parquet(
        L0_L2_PANEL_PATH,
        columns=["trading_day", "symbol", "L0_07_margin_x_carry", "L2_05_eia_cushing_refinery_tight"],
    )
    df_mkt = df_mkt.merge(df_l0l2, on=["trading_day", "symbol"], how="left")

    pv_cols = [
        "B03_mom_5d", "B04_mom_20d", "K05_oi_flow_5d",
        "M02_fut_smart_vs_retail_5d", "M03_fut_smart_vs_retail_20d",
        "M05_fut_intraday_rv_ratio", "M06_fut_close_vwap_gap_5d",
    ]
    df_mkt = _add_causal_ts_demeaned(df_mkt, pv_cols, win=60, min_p=20)

    print("[2/4] Loading FULL 7-month subjective corpus from PostgreSQL (2026-04-01..2026-11-30, READ ONLY)...")
    valid_syms = set(df_mkt["symbol"].unique())
    prod_to_sym, sym_to_prod = build_commodity_product_map(valid_syms)
    views_by_sym, facts_by_sym = load_v31_corpus(prod_to_sym, min_date="2026-04-01", max_date=EVAL_END)
    n_v = sum(len(v) for v in views_by_sym.values())
    n_f = sum(len(v) for v in facts_by_sym.values())
    print(f"      Loaded {n_v:,} commodity views + {n_f:,} L1 objective facts across {len(views_by_sym)} commodities.")

    print("[3/4] Computing strict-PIT subjective features across 2026-04-20..2026-11-30 (warm-up -> eval)...")
    days = sorted(d for d in df_mkt["trading_day"].unique() if WARMUP_START <= d <= EVAL_END)
    prev_day_map = {days[i]: days[i - 1] for i in range(1, len(days))}
    symbols = sorted(s for s in sym_to_prod if s in valid_syms)
    v_times = {s: [v.available_at for v in views_by_sym.get(s, [])] for s in symbols}
    f_times = {s: [f.available_at for f in facts_by_sym.get(s, [])] for s in symbols}

    sec_to_syms: dict[str, list[str]] = defaultdict(list)
    for s in symbols:
        sec_to_syms[sym_to_prod[s][1]].append(s)

    alpha_20 = 2.0 / 21.0
    b02_state: dict[str, tuple[float | None, int]] = {s: (None, 0) for s in symbols}
    f09_hist: dict[str, list[float]] = defaultdict(list)

    recs = []
    for day in days:
        prev_td = prev_day_map.get(day)
        if prev_td is None:
            continue
        cutoff = datetime.combine(date.fromisoformat(prev_td), NIGHT_CUTOFF, LOCAL_TZ)
        w1_s, w3_s, w5_s, w7_s, w20_s, w26_s = (
            cutoff - timedelta(days=d) for d in (2, 3, 5, 7, 20, 26)
        )

        # Pre-slice v5 for sector-shared tag filter (S19)
        v5_map: dict[str, list[V31View]] = {}
        sec_tag_cnt: dict[str, Counter[str]] = defaultdict(Counter)
        for s in symbols:
            vl = views_by_sym.get(s, [])
            vt = v_times[s]
            hi = bisect_left(vt, cutoff)
            lo5 = bisect_left(vt, w5_s, 0, hi)
            sl = vl[lo5:hi]
            v5_map[s] = sl
            sec = sym_to_prod[s][1]
            for t in {tg for v in sl for tg in v.driver_tags}:
                sec_tag_cnt[sec][t] += 1

        shared_tags: dict[str, set[str]] = {}
        for sec, cnt in sec_tag_cnt.items():
            thr = max(3, int(math.ceil(0.40 * len(sec_to_syms[sec]))))
            shared_tags[sec] = {t for t, c in cnt.items() if c >= thr}

        for s in symbols:
            vl = views_by_sym.get(s, [])
            vt = v_times[s]
            hi = bisect_left(vt, cutoff)
            lo1 = bisect_left(vt, w1_s, 0, hi)
            lo3 = bisect_left(vt, w3_s, 0, hi)
            lo5 = bisect_left(vt, w5_s, 0, hi)
            lo20 = bisect_left(vt, w20_s, 0, hi)
            lo26 = bisect_left(vt, w26_s, 0, hi)

            v1, v3, v5, v20, v_prior = vl[lo1:hi], vl[lo3:hi], v5_map[s], vl[lo20:hi], vl[lo26:lo5]

            conc5 = [v for v in v5 if v.stance_type in ("price_outlook", "trading_strategy")]
            b01 = _inst_mean(conc5, cutoff, 3.0)
            conc1 = [v for v in v1 if v.stance_type in ("price_outlook", "trading_strategy")]
            c1 = _inst_mean(conc1, cutoff, 1.0)
            pe, pc = b02_state[s]
            if c1 is not None:
                pe = c1 if pe is None else (alpha_20 * c1 + (1.0 - alpha_20) * pe)
                pc += 1
                b02_state[s] = (pe, pc)
            b02 = pe if (pe is not None and pc >= 3) else math.nan

            p_vals = []
            for slot in ("supply", "demand", "inventory"):
                pv = _inst_mean([v for v in v5 if v.topic_slot == slot and v.stance_type != "risk_watch"], cutoff, 3.0)
                if pv is not None:
                    p_vals.append(pv)
            f07 = (sum(p_vals) / len(p_vals)) if len(p_vals) >= 2 else None
            f09 = (f07 - b01) if (f07 is not None and b01 is not None) else None
            if f09 is not None:
                f09_hist[s].append(f09)
            f09z = math.nan
            if f09 is not None and len(f09_hist[s]) >= 6:
                win = f09_hist[s][-20:]
                mu_w = sum(win) / len(win)
                sd_w = math.sqrt(sum((x - mu_w) ** 2 for x in win) / (len(win) - 1))
                if sd_w > 1e-8:
                    f09z = max(-3.0, min(3.0, (f09 - mu_w) / sd_w))

            kc = [v for v in v5 if v.conviction in ("strong", "moderate", "hedged")]
            f13a = (sum(1 for v in kc if v.conviction == "hedged") / len(kc)) if len(kc) >= 3 else math.nan
            f14b = (sum(1 for v in v5 if v.stance_type == "risk_watch") / len(v5)) if len(v5) >= 5 else math.nan

            # Specialist vs brief (S01, S02)
            s_spec = _inst_mean([v for v in v5 if v.is_specialist and v.stance_type != "risk_watch"], cutoff, 3.0)
            s_brief = _inst_mean([v for v in v5 if (not v.is_specialist) and v.stance_type != "risk_watch"], cutoff, 3.0)
            s02 = s_spec if s_spec is not None else math.nan
            s01 = (s_spec - s_brief) if (s_spec is not None and s_brief is not None) else math.nan

            # Same-institution revisions & conviction shift (S03, S04, S05)
            cur_sc, cur_cv = defaultdict(list), defaultdict(list)
            for v in v5:
                if v.institution != "未知机构" and v.stance_type != "risk_watch":
                    if v.score is not None:
                        cur_sc[v.institution].append(v.score)
                    cn = _conv_num(v.conviction)
                    if cn is not None:
                        cur_cv[v.institution].append(cn)
            pri_sc, pri_cv = defaultdict(list), defaultdict(list)
            for v in v_prior:
                if v.institution != "未知机构" and v.stance_type != "risk_watch":
                    if v.score is not None:
                        pri_sc[v.institution].append(v.score)
                    cn = _conv_num(v.conviction)
                    if cn is not None:
                        pri_cv[v.institution].append(cn)
            revs = [(sum(cur_sc[i]) / len(cur_sc[i])) - (sum(pri_sc[i]) / len(pri_sc[i])) for i in cur_sc if i in pri_sc]
            s03 = (sum(revs) / len(revs)) if len(revs) >= 2 else math.nan
            s04 = ((sum(1 for r in revs if r >= 0.30) - sum(1 for r in revs if r <= -0.30)) / len(revs)) if len(revs) >= 2 else math.nan
            cvs = [(sum(cur_cv[i]) / len(cur_cv[i])) - (sum(pri_cv[i]) / len(pri_cv[i])) for i in cur_cv if i in pri_cv]
            s05 = (sum(cvs) / len(cvs)) if len(cvs) >= 2 else math.nan

            s10 = (sum(1 for v in v5 if v.has_condition) / len(v5)) if len(v5) >= 5 else math.nan

            old_tags = {t for v in v20 if v.available_at < w3_s for t in v.driver_tags}
            nov = [v.score for v in v3 if v.score is not None and v.stance_type != "risk_watch" and any(t not in old_tags for t in v.driver_tags)]
            s13 = (sum(nov) / len(nov)) if len(nov) >= 2 else math.nan

            s_short = _inst_mean([v for v in v5 if v.horizon_bucket in ("short_term", "daily") and v.stance_type != "risk_watch"], cutoff, 3.0)
            s_ml = _inst_mean([v for v in v5 if v.horizon_bucket in ("medium_term", "long_term") and v.stance_type != "risk_watch"], cutoff, 5.0)
            s17 = (s_ml - s_short) if (s_ml is not None and s_short is not None) else math.nan

            # L1 facts tightness & Data-vs-Narrative (S18a, S18b)
            fl = facts_by_sym.get(s, [])
            ft = f_times[s]
            fhi = bisect_left(ft, cutoff)
            flo = bisect_left(ft, w7_s, 0, fhi)
            f7 = fl[flo:fhi]
            fact_signs = []
            for fc in f7:
                if fc.canonical_metric in ("inventory", "operating_rate", "production") and fc.measure_type in ("change", "change_pct", "diff", "yoy_pct", "mom_pct", "wow_pct"):
                    if abs(fc.value_std) > 1e-9:
                        fact_signs.append(-1.0 if fc.value_std > 0 else 1.0)
                elif fc.canonical_metric == "basis_spread" and fc.measure_type in ("level", "value", "change"):
                    if abs(fc.value_std) > 1e-9:
                        fact_signs.append(1.0 if fc.value_std > 0 else -1.0)
            s18a = (sum(fact_signs) / len(fact_signs)) if len(fact_signs) >= 2 else math.nan
            s18b = (s18a - b01) if (math.isfinite(s18a) and b01 is not None) else math.nan

            # S19 idiosyncratic & S20 author-vs-cited
            sec = sym_to_prod[s][1]
            sh_t = shared_tags.get(sec, set())
            idio_v = [v for v in v5 if v.stance_type != "risk_watch" and v.driver_tags and any(t not in sh_t for t in v.driver_tags)]
            s19_v = _inst_mean(idio_v, cutoff, 3.0)
            s19 = s19_v if s19_v is not None else math.nan

            s_auth = _inst_mean([v for v in v5 if v.attribution_kind == "author" and v.stance_type != "risk_watch"], cutoff, 3.0)
            s_cite = _inst_mean([v for v in v5 if v.attribution_kind == "cited_source" and v.stance_type != "risk_watch"], cutoff, 5.0)
            s20 = (s_auth - s_cite) if (s_auth is not None and s_cite is not None) else math.nan

            recs.append({
                "trading_day": day, "symbol": s,
                "B02_conclusion_ema20": b02, "F13a_hedged_caution_ratio": f13a,
                "F14b_risk_crowding_share": f14b, "F09z_logic_gap_ts_z": f09z,
                "S01_specialist_vs_brief_gap": s01, "S02_specialist_only_score": s02,
                "S03_same_inst_revision_mean": s03, "S04_same_inst_revision_breadth": s04,
                "S05_conviction_shift_impulse": s05, "S10_conditional_fragility_ratio": s10,
                "S13_narrative_novelty_signed": s13, "S17_horizon_term_slope": s17,
                "S18a_l1_facts_tightness": s18a, "S18b_facts_minus_view_gap": s18b,
                "S19_idiosyncratic_driver_score": s19, "S20_author_minus_cited_gap": s20,
            })

    df_sub = pd.DataFrame(recs)
    # Causal 20d commodity demeaning across the full warm-up+eval timeline BEFORE slicing to EVAL_START!
    subj_dyn_cols = [
        "B02_conclusion_ema20", "F13a_hedged_caution_ratio", "F14b_risk_crowding_share",
        "S10_conditional_fragility_ratio", "S01_specialist_vs_brief_gap", "S03_same_inst_revision_mean",
        "S05_conviction_shift_impulse", "S20_author_minus_cited_gap",
    ]
    df_sub = _add_causal_ts_demeaned(df_sub, subj_dyn_cols, win=20, min_p=8)

    df = df_mkt[(df_mkt["trading_day"] >= EVAL_START) & (df_mkt["trading_day"] <= EVAL_END)].merge(
        df_sub, on=["trading_day", "symbol"], how="inner"
    ).reset_index(drop=True)

    # Attach the exact frozen View x PV interaction factors (ZERO formula changes from view_pv_matching.py!)
    v_cons = df["B02_conclusion_ema20__dyn"].to_numpy(dtype=float)
    v_spec = df["S01_specialist_vs_brief_gap__dyn"].to_numpy(dtype=float)
    v_cite = -df["S20_author_minus_cited_gap__dyn"].to_numpy(dtype=float)
    v_rev = df["S03_same_inst_revision_mean__dyn"].to_numpy(dtype=float)
    v_lowrisk = -df["F14b_risk_crowding_share__dyn"].to_numpy(dtype=float)

    p_mom5 = df["B03_mom_5d__dyn"].to_numpy(dtype=float)
    p_mom20 = df["B04_mom_20d__dyn"].to_numpy(dtype=float)
    p_oif5 = df["K05_oi_flow_5d__dyn"].to_numpy(dtype=float)
    p_sm5 = df["M02_fut_smart_vs_retail_5d__dyn"].to_numpy(dtype=float)
    p_vwap = df["M06_fut_close_vwap_gap_5d__dyn"].to_numpy(dtype=float)
    p_rv = df["M05_fut_intraday_rv_ratio__dyn"].to_numpy(dtype=float)

    df["VP01_res_cons_x_mom20"] = _dir_resonance(v_cons, p_mom20)
    df["VP02_res_cons_x_oiflow5"] = _dir_resonance(v_cons, p_oif5)
    df["VP03_res_cons_x_smartflow"] = _dir_resonance(v_cons, p_sm5)
    df["VP04_res_spec_x_mom5"] = _dir_resonance(v_spec, p_mom5)
    df["VP05_res_spec_x_smartflow"] = _dir_resonance(v_spec, p_sm5)
    df["VP06_res_rev_x_oiflow5"] = _dir_resonance(v_rev, p_oif5)
    df["VP07_div_pv_beats_cons_mom5"] = _dir_div_pv_wins(v_cons, p_mom5)
    df["VP08_div_pv_beats_cons_smart"] = _dir_div_pv_wins(v_cons, p_sm5)
    df["VP09_div_pv_beats_cons_vwap"] = _dir_div_pv_wins(v_cons, p_vwap)
    df["VP10_div_spec_beats_oversold"] = -_dir_div_pv_wins(v_spec, p_mom5)
    df["VP11_div_cite_beats_oversold"] = -_dir_div_pv_wins(v_cite, p_mom5)
    chase = _dir_resonance(v_rev, p_mom20)
    rv_boost = np.where(np.isfinite(p_rv), 1.0 + 0.25 * np.clip(p_rv, 0.0, 2.0), 1.0)
    df["VP12_chase_exhaustion_fade"] = -chase * rv_boost
    ok_lr = np.isfinite(v_lowrisk) & np.isfinite(p_mom20)
    df["VP13_lowrisk_x_mom20"] = np.where(ok_lr, np.where(v_lowrisk > 0, p_mom20 * (1.0 + 0.5 * v_lowrisk), -0.5 * p_mom20 * np.abs(v_lowrisk)), np.nan)
    df["VP14_div_pv_beats_rev_smart"] = _dir_div_pv_wins(v_rev, p_sm5)

    PANEL_CACHE_7M.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(PANEL_CACHE_7M, index=False)
    print(f"      Saved 7-month strict-PIT panel: {PANEL_CACHE_7M} ({len(df)} rows, {df['trading_day'].nunique()} trading days)")
    return df


FROZEN_FACTORS: list[tuple[str, str, int]] = [
    # (col, title, frozen_expected_sign)
    ("B02_conclusion_ema20", "[基线] 原20日结论EMA", 1),
    ("F13a_hedged_caution_ratio", "[慢主观] 犹疑措辞占比", -1),
    ("F14b_risk_crowding_share", "[慢主观] 风险提示拥挤占比", -1),
    ("S10_conditional_fragility_ratio", "[慢主观] 条件前提句占比", -1),
    ("F09z_logic_gap_ts_z", "[v2主观] 逻辑-结论背离(时序Z)", 1),
    ("S01_specialist_vs_brief_gap", "[v3主观] 深度专题-晨会差(原始)", 1),
    ("S01_specialist_vs_brief_gap__dyn", "[v4动态] 深度专题-晨会差(去静态ts_z)", 1),
    ("S20_author_minus_cited_gap", "[v3.1主观] 原创-引用外部信源差(原始)", -1),
    ("S20_author_minus_cited_gap__dyn", "[v4动态] 原创-引用外部信源差(去静态ts_z)", -1),
    ("F14b_risk_crowding_share__dyn", "[v4动态] 风险提示拥挤(去静态ts_z)", -1),
    ("S05_conviction_shift_impulse", "[v3主观] 同机构确信度脉冲(反向过热)", -1),
    ("S18a_l1_facts_tightness", "[L1硬数据] 研报库存/开工/产量紧缺度", 1),
    ("S18b_facts_minus_view_gap", "[L1背离] 硬数据紧缺-主观叙事差", 1),
    # View x PV interaction family
    ("VP11_div_cite_beats_oversold", "[VP分歧反转] 一手信源胜5日超跌", 1),
    ("VP10_div_spec_beats_oversold", "[VP分歧反转] 深度专题胜5日超跌", 1),
    ("VP12_chase_exhaustion_fade", "[VP分歧反转] 暴涨+放量+卖方追多见顶反转", 1),
    ("VP03_res_cons_x_smartflow", "[VP大单共振] 动态共识×大单资金流M02", 1),
    ("VP05_res_spec_x_smartflow", "[VP大单共振] 深度专题×大单资金流M02", 1),
    ("VP01_res_cons_x_mom20", "[VP趋势共振] 动态共识×20日动量", 1),
    ("VP04_res_spec_x_mom5", "[VP趋势共振] 深度专题×5日动量(原陷阱)", -1),
    ("VP06_res_rev_x_oiflow5", "[VP趋势共振] 同机构调级×增仓突破(原陷阱)", -1),
    ("VP07_div_pv_beats_cons_mom5", "[VP分歧] 5日价格胜共识", -1),
]


def _ic_stats(df: pd.DataFrame, col: str, ret_col: str = "fwd_ret_h5_lag1", *, sn: bool = False) -> dict[str, Any]:
    ics = []
    sub = df[["trading_day", "sector", col, ret_col]].dropna()
    for _, g in sub.groupby("trading_day", sort=True):
        if len(g) < 12 or g[col].nunique() < 5:
            continue
        if not sn:
            ic = spearman_ic(g[col].to_numpy(), g[ret_col].to_numpy())
        else:
            nx, ny = [], []
            for _, sg in g.groupby("sector", sort=False):
                if len(sg) >= 3 and sg[col].nunique() >= 2:
                    rx = _average_ranks(sg[col].to_numpy())
                    ry = _average_ranks(sg[ret_col].to_numpy())
                    nx.extend((rx - rx.mean()).tolist())
                    ny.extend((ry - ry.mean()).tolist())
            ic = spearman_ic(nx, ny) if len(nx) >= 10 else None
        if ic is not None:
            ics.append(ic)
    if len(ics) < 12:
        return {"n_days": len(ics), "mean_ic": None, "nw_t": None}
    h = 10 if "h10" in ret_col else 5
    return {"n_days": len(ics), "mean_ic": round(float(np.mean(ics)), 4), "nw_t": round(float(newey_west_tstat(ics, lag=h) or 0.0), 2)}


def _monthly_series_and_stats(
    df: pd.DataFrame,
    terms: list[tuple[str, float]],
    *,
    sector_neutral: bool = False,
    horizon: int = 5,
    lag: int = 1,
    cost_bps: float = 10.0,
) -> tuple[pd.Series, list[dict[str, Any]], dict[str, float]]:
    days = sorted(df["trading_day"].unique().tolist())
    by_day = {d: g for d, g in df.groupby("trading_day", sort=True)}
    tw: dict[str, dict[str, float]] = {}
    for d in days:
        g = by_day[d]
        syms = g["symbol"].to_numpy()
        secs = g["sector"].to_numpy()
        snum, sden = np.zeros(len(g)), np.zeros(len(g))
        for fk, wt in terms:
            v = g[fk].to_numpy(dtype=float)
            m = np.isfinite(v)
            rz = np.full(len(g), np.nan)
            if not sector_neutral:
                if np.sum(m) >= 8:
                    rz[m] = _rank_z(v[m])
            else:
                for sec in np.unique(secs):
                    sm = m & (secs == sec)
                    if np.sum(sm) >= 3:
                        rz[sm] = _rank_z(v[sm])
            ok = np.isfinite(rz)
            snum[ok] += wt * rz[ok]
            sden[ok] += abs(wt)
        act = sden > 0
        if np.sum(act) < 8:
            continue
        sc = np.zeros(len(g))
        sc[act] = snum[act] / sden[act]
        w_day: dict[str, float] = {}
        if not sector_neutral:
            cen = sc[act] - float(np.mean(sc[act]))
            gr = float(np.sum(np.abs(cen)))
            if gr > 1e-12:
                w_day = {str(s): float(x) for s, x in zip(syms[act], cen / gr)}
        else:
            asecs = [sec for sec in np.unique(secs[act]) if np.sum(act & (secs == sec)) >= 3]
            if asecs:
                bud = 1.0 / len(asecs)
                for sec in asecs:
                    sm = act & (secs == sec)
                    cen = sc[sm] - float(np.mean(sc[sm]))
                    gs = float(np.sum(np.abs(cen)))
                    if gs > 1e-12:
                        for s, x in zip(syms[sm], bud * cen / gs):
                            w_day[str(s)] = float(x)
        if w_day:
            tw[d] = w_day

    prev_w: dict[str, float] = {}
    tranches: list[dict[str, float]] = []
    recs = {}
    eq = []
    nav = 1.0
    for i, d in enumerate(days):
        si = i - lag
        if si < 0 or days[si] not in tw:
            continue
        tranches.append(tw[days[si]])
        if len(tranches) > horizon:
            tranches.pop(0)
        cw: dict[str, float] = defaultdict(float)
        ik = 1.0 / len(tranches)
        for tm in tranches:
            for s, w in tm.items():
                cw[s] += w * ik
        turn = 0.5 * sum(abs(cw.get(s, 0.0) - prev_w.get(s, 0.0)) for s in (set(prev_w) | set(cw)))
        rm = dict(zip(by_day[d]["symbol"].to_numpy(), by_day[d]["exec_ret_1d"].to_numpy(dtype=float)))
        gross, vg = 0.0, 0.0
        for s, w in cw.items():
            r = rm.get(s)
            if r is not None and math.isfinite(r):
                gross += w * r
                vg += abs(w)
        if vg > 0.25:
            nr = gross - turn * (cost_bps / 10000.0)
            nav *= (1.0 + nr)
            recs[d] = nr
            eq.append({"day": d, "nav": round(nav, 5), "ret": round(nr, 5)})
            prev_w = dict(cw)

    ser = pd.Series(recs, dtype=float)
    monthly = {}
    for ym, grp in ser.groupby(ser.index.str.slice(0, 7)):
        if len(grp) >= 4:
            monthly[str(ym)] = round(float(math.prod(1.0 + float(x) for x in grp) - 1.0), 4)
    return ser, eq, monthly


def _fmt(v: Any, d: int = 4, pct: bool = False) -> str:
    if v is None:
        return "—"
    return f"{float(v)*100:+.{d}f}%" if pct else f"{float(v):+.{d}f}"


def _fp(v: Any, d: int = 2) -> str:
    return "—" if v is None else f"{float(v):.{d}f}"


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    df = build_or_load_7m_panel(force_rebuild=False)
    df_oos = df[df["trading_day"] < OOS_SPLIT].copy()
    df_orig = df[df["trading_day"] >= OOS_SPLIT].copy()

    n_oos = int(df_oos["trading_day"].nunique())
    n_orig = int(df_orig["trading_day"].nunique())
    n_all = int(df["trading_day"].nunique())
    print(f"[4/4] Running ZERO-MODIFICATION Blind OOS ({n_oos}d: {df_oos['trading_day'].min()}..{df_oos['trading_day'].max()}) vs Original ({n_orig}d) vs Full 7M ({n_all}d)...")

    # 1. Factor-level Blind OOS Truth Table
    factor_rows = []
    for col, title, exp_sgn in FROZEN_FACTORS:
        oos_h5 = _ic_stats(df_oos, col, "fwd_ret_h5_lag1")
        orig_h5 = _ic_stats(df_orig, col, "fwd_ret_h5_lag1")
        all_h5 = _ic_stats(df, col, "fwd_ret_h5_lag1")
        all_h10 = _ic_stats(df, col, "fwd_ret_h10_lag0")
        all_sn = _ic_stats(df, col, "fwd_ret_h5_lag1", sn=True)

        # 5-sector breadth over FULL 7 months
        sec_pass, sec_tot = 0, 0
        for sec in LARGE_SECTORS:
            sub_s = df[df["sector"] == sec][["symbol", col, "fwd_ret_h5_lag1"]].dropna()
            sics = []
            for _, g in sub_s.groupby("symbol", sort=False):
                if len(g) >= 40 and g[col].nunique() >= 5:
                    c = spearman_ic(g[col].to_numpy(), g["fwd_ret_h5_lag1"].to_numpy())
                    if c is not None:
                        sics.append(c * exp_sgn)
            if len(sics) >= 4:
                sec_tot += 1
                if sum(1 for x in sics if x > 0) / len(sics) >= 0.60:
                    sec_pass += 1

        oos_ic = oos_h5["mean_ic"]
        if oos_ic is None:
            verdict = "LOW_COV_OOS"
        elif oos_ic * exp_sgn >= 0.020:
            verdict = "SURVIVED_OOS"
        elif oos_ic * exp_sgn > 0:
            verdict = "WEAK_POS_OOS"
        else:
            verdict = "FALSIFIED_OOS"

        factor_rows.append({
            "key": col, "title": title, "expected_sign": exp_sgn,
            "cov_oos": round(float(df_oos[col].notna().mean()), 3),
            "cov_7m": round(float(df[col].notna().mean()), 3),
            "oos_h5": oos_h5, "orig_h5": orig_h5, "full7m_h5": all_h5,
            "full7m_h10": all_h10, "full7m_sn": all_sn,
            "sectors_ge60_7m": f"{sec_pass}/{sec_tot}",
            "oos_verdict": verdict,
        })

    # 2. Frozen Equal-Weight Strategy Truth Table (ALL at lag=1, strict Double EW, 10bp & 20bp)
    strat_specs: list[tuple[str, str, list[tuple[str, float]], bool, int]] = [
        ("Subj_Old_EW4_Raw_MN", "慢周期低风险主观 (-F13a,-F14b,-S10,+S01) MN",
         [("F13a_hedged_caution_ratio", -0.25), ("F14b_risk_crowding_share", -0.25), ("S10_conditional_fragility_ratio", -0.25), ("S01_specialist_vs_brief_gap", 0.25)], False, 5),
        ("Subj_Clean_DynEW2_MN", "纯动态零静态主观 (S01__dyn, -S20__dyn) MN",
         [("S01_specialist_vs_brief_gap__dyn", 0.5), ("S20_author_minus_cited_gap__dyn", -0.5)], False, 5),
        ("Subj_Clean_DynEW2_SN", "纯动态零静态主观 (S01__dyn, -S20__dyn) 板块中性SN",
         [("S01_specialist_vs_brief_gap__dyn", 0.5), ("S20_author_minus_cited_gap__dyn", -0.5)], True, 5),
        ("Subj_Clean_DynEW3_MN", "纯动态主观3因子 (S01,-S20,-F14b 去静态) MN",
         [("S01_specialist_vs_brief_gap__dyn", 1/3), ("S20_author_minus_cited_gap__dyn", -1/3), ("F14b_risk_crowding_share__dyn", -1/3)], False, 5),
        ("S1_DivRev_h5_MN", "View×PV Sleeve1 分歧反转 (VP10+VP11+VP12) MN",
         [("VP10_div_spec_beats_oversold", 1/3), ("VP11_div_cite_beats_oversold", 1/3), ("VP12_chase_exhaustion_fade", 1/3)], False, 5),
        ("S1_DivRev_h5_SN", "View×PV Sleeve1 分歧反转 (VP10+VP11+VP12) SN",
         [("VP10_div_spec_beats_oversold", 1/3), ("VP11_div_cite_beats_oversold", 1/3), ("VP12_chase_exhaustion_fade", 1/3)], True, 5),
        ("S2_FlowRes_h10_MN", "View×PV Sleeve2 大单共振 (VP03+VP05, h=10) MN",
         [("VP03_res_cons_x_smartflow", 0.5), ("VP05_res_spec_x_smartflow", 0.5)], False, 10),
        ("Obj_EW5_MN", "6年客观核心 (M03,-O03,O04,L0_07,L2_05) MN",
         [("M03_fut_smart_vs_retail_20d", 0.2), ("O03_opt_rr25_skew", -0.2), ("O04_opt_pcr_oi", 0.2), ("L0_07_margin_x_carry", 0.2), ("L2_05_eia_cushing_refinery_tight", 0.2)], False, 5),
    ]

    strat_results = {}
    daily_sers = {}
    eq_curves = {}
    for sk, lbl, terms, sn, hz in strat_specs:
        r_oos = simulate_with_stickiness_audit(df_oos, terms, sizing="ew_linear", sector_neutral=sn, horizon=hz, lag=1, cost_bps=10.0)
        r_orig = simulate_with_stickiness_audit(df_orig, terms, sizing="ew_linear", sector_neutral=sn, horizon=hz, lag=1, cost_bps=10.0)
        r_all = simulate_with_stickiness_audit(df, terms, sizing="ew_linear", sector_neutral=sn, horizon=hz, lag=1, cost_bps=10.0)
        r_all20 = simulate_with_stickiness_audit(df, terms, sizing="ew_linear", sector_neutral=sn, horizon=hz, lag=1, cost_bps=20.0)
        ser, eq, monthly = _monthly_series_and_stats(df, terms, sector_neutral=sn, horizon=hz, lag=1, cost_bps=10.0)
        daily_sers[sk] = ser
        eq_curves[sk] = eq
        strat_results[sk] = {
            "label": lbl, "oos": r_oos, "orig": r_orig, "full7m_10bp": r_all, "full7m_20bp": r_all20, "monthly": monthly,
        }

    # Add 50/50 Blends computed cleanly from daily return series (ZERO lookahead, exact aligned dates!)
    def _add_blend(bkey: str, lbl: str, k1: str, k2: str) -> None:
        c = daily_sers[k1].index.intersection(daily_sers[k2].index)
        b = 0.5 * daily_sers[k1].loc[c] + 0.5 * daily_sers[k2].loc[c]
        def _s(sub_s: pd.Series) -> dict[str, Any]:
            if len(sub_s) < 10:
                return {"n_days": len(sub_s), "sharpe": None}
            a = sub_s.to_numpy(dtype=float)
            ann, vol = float(np.mean(a) * 252.0), float(np.std(a, ddof=1) * math.sqrt(252.0))
            return {
                "n_days": len(a), "cum_ret": round(float(math.prod(1.0 + x for x in a) - 1.0), 4),
                "ann_ret": round(ann, 4), "sharpe": round(ann / vol, 2) if vol > 1e-12 else None,
                "mdd": round(_max_drawdown(a.tolist()), 4),
            }
        nav = 1.0
        eq = []
        for d, r in b.items():
            nav *= (1.0 + float(r))
            eq.append({"day": str(d), "nav": round(nav, 5), "ret": round(float(r), 5)})
        monthly = {str(ym): round(float(math.prod(1.0 + float(x) for x in g) - 1.0), 4) for ym, g in b.groupby(b.index.str.slice(0, 7)) if len(g) >= 4}
        eq_curves[bkey] = eq
        strat_results[bkey] = {
            "label": lbl,
            "oos": _s(b[b.index < OOS_SPLIT]),
            "orig": _s(b[b.index >= OOS_SPLIT]),
            "full7m_10bp": {**_s(b), "corr_legs": round(float(daily_sers[k1].loc[c].corr(daily_sers[k2].loc[c])), 3)},
            "full7m_20bp": {"sharpe": None},
            "monthly": monthly,
        }

    _add_blend("Dual_VP_MN", "View×PV 双引擎 50/50 融合 MN (S1+S2)", "S1_DivRev_h5_MN", "S2_FlowRes_h10_MN")
    _add_blend("Dual_VP_SN_Plus_S2", "View×PV 双引擎 50/50 (S1板块中性 + S2大单共振MN)", "S1_DivRev_h5_SN", "S2_FlowRes_h10_MN")
    _add_blend("Grand_Obj_Plus_SubjOld", "全天候 50% 客观EW5 + 50% 慢主观EW4", "Obj_EW5_MN", "Subj_Old_EW4_Raw_MN")
    _add_blend("Grand_Obj_Plus_DualVP", "全天候 50% 客观EW5 + 50% View×PV双引擎MN", "Obj_EW5_MN", "S1_DivRev_h5_SN")

    payload = {
        "meta": {
            "eval_start": EVAL_START, "oos_split": OOS_SPLIT, "eval_end": EVAL_END,
            "n_days_oos": n_oos, "n_days_orig": n_orig, "n_days_7m": n_all,
            "n_symbols": int(df["symbol"].nunique()),
        },
        "factors": factor_rows,
        "strategies": strat_results,
        "equity_curves": eq_curves,
    }
    (OUT_DIR / "oos_7m_results.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    ATLAS_V5_JSON.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    # Render Markdown Truth Report
    months_hdr = ["2026-06", "2026-07", "2026-08", "2026-09", "2026-10", "2026-11"]
    lines = [
        "# 7 个月完整语料（2026-05 至 2026-11）零改动盲测 OOS 终审报告",
        "",
        f"- **语料规模**：已入库完整 7 个月（**108.7 万条**结构化观点 + **24.6 万条**事实），经 `2026-04-20`–`2026-05-22` 严格因果预热后，形成 **{n_all} 个交易日 × {df['symbol'].nunique()} 品种** 完整面板。",
        f"- **严格盲测切分（零改公式、零改权重、零翻号）**：",
        f"  - **真·盲测样本外（Blind OOS）**：`{EVAL_START}` — `2026-08-21`（**{n_oos} 交易日**，此前 v1–v4 研发期间 100% 未曾见过！）",
        f"  - **原发现区间（Original）**：`{OOS_SPLIT}` — `{EVAL_END}`（**{n_orig} 交易日**，含补全后的 8 月数据）",
        "- **执行口径**：全表统一保守延迟 **`lag = 1`**（次日 14:59 建仓）、真实 14:59-to-14:59 收益、**严格双等权**、扣双边 10bp。",
        "",
        "## 一、22 个冻结因子：真盲测 OOS（5–8月）vs 原区间（8–11月）vs 全 7 个月（`lag=1, h=5`）",
        "",
        "| 因子 Key | 中文名 | 预期方向 | **真盲测 OOS IC (NW-t)** | 原发现区间 IC (NW-t) | **全7月 IC (NW-t)** | 全7月 h=10 | 全7月 板块中性 | 7月达标板块 | **OOS 裁决** |",
        "| --- | --- | :---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for r in factor_rows:
        lines.append(
            f"| `{r['key']}` | {r['title']} | {'+' if r['expected_sign']>0 else '-'} "
            f"| **{_fmt(r['oos_h5']['mean_ic'])}** ({_fp(r['oos_h5']['nw_t'])}) "
            f"| {_fmt(r['orig_h5']['mean_ic'])} ({_fp(r['orig_h5']['nw_t'])}) "
            f"| **{_fmt(r['full7m_h5']['mean_ic'])}** ({_fp(r['full7m_h5']['nw_t'])}) "
            f"| {_fmt(r['full7m_h10']['mean_ic'])} | {_fmt(r['full7m_sn']['mean_ic'])} "
            f"| {r['sectors_ge60_7m']} | **`{r['oos_verdict']}`** |"
        )

    lines.extend([
        "",
        "## 二、冻结双等权策略：真盲测 OOS vs 全 7 个月 & Gate 3 动态拆解（`lag=1`, 10bp）",
        "",
        "| 冻结策略（严格双等权, `lag=1`） | **真盲测 OOS 夏普 (累计)** | 原区间 夏普 | **全7月夏普 (20bp)** | 全7月累计 / 回撤 | **7月纯动态切换夏普** | 7月粘滞占比 | DSR(N=50) |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ])
    for sk, d in strat_results.items():
        oo, og, f7, f20 = d["oos"], d["orig"], d["full7m_10bp"], d["full7m_20bp"]
        lines.append(
            f"| `{sk}` ({d['label']}) "
            f"| **{_fp(oo.get('sharpe'))}** ({_fmt(oo.get('cum_ret'), 2, pct=True)}) "
            f"| {_fp(og.get('sharpe'))} "
            f"| **{_fp(f7.get('sharpe'))}** ({_fp(f20.get('sharpe'))}) "
            f"| {_fmt(f7.get('cum_ret'), 2, pct=True)} / {_fmt(f7.get('mdd'), 2, pct=True)} "
            f"| **{_fp(f7.get('dynamic_switching_sharpe'))}** "
            f"| {_fmt(f7.get('pct_sticky_80'), 1, pct=True)} "
            f"| {_fmt(f7.get('dsr_p50'), 1, pct=True)} |"
        )

    lines.extend([
        "",
        "## 三、逐月净收益解剖（2026-06 至 2026-11，前 3 个月为真盲测 OOS，扣 10bp）",
        "",
        "| 策略 | " + " | ".join(months_hdr) + " | 正收益月数 |",
        "| --- | " + " | ".join(["---:"] * len(months_hdr)) + " | ---: |",
    ])
    for sk, d in strat_results.items():
        m = d["monthly"]
        vals = [m.get(ym) for ym in months_hdr]
        pos_m = sum(1 for v in vals if v is not None and v > 0)
        tot_m = sum(1 for v in vals if v is not None)
        cells = " | ".join(_fmt(v, 2, pct=True) for v in vals)
        lines.append(f"| `{sk}` | {cells} | **{pos_m}/{tot_m}** |")
    lines.append("")

    (OUT_DIR / "RESULTS.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"Done! 7-Month Blind OOS Truth Report written to: {OUT_DIR / 'RESULTS.md'}")


if __name__ == "__main__":
    main()
