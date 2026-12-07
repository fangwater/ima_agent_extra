"""Subjective v3.1 Dual-Engine Harness & Unified Objective+Subjective All-Weather Synthesis.

Advances v3 along two structural discoveries:
1. New untapped subjective + L1-facts fields (S17-S21):
   - S17_horizon_term_slope: medium/long-term outlook minus short-term outlook (258k horizon_bucket tags)
   - S18a_l1_facts_tightness: physical tightness from digest_v2_facts (inventory/operating_rate/production/basis)
   - S18b_facts_minus_view_gap: hard PDF facts tightness minus narrative conclusion (Data-vs-Narrative Divergence)
   - S19_idiosyncratic_driver_score: view score strictly from non-shared idiosyncratic driver_tags within sector
   - S20_author_minus_cited_gap: author original judgment minus cited third-party source score
   - S21_conviction_overheat_fade: contrarian test of abrupt sell-side conviction upgrades (-S05, flagged as v3-derived)

2. Dual-Engine Pure-Subjective Architecture (ZERO market/options inputs):
   - Engine A (Cross-Sector MN, h=5): Pragmatic Triad (-F13a, -F14b, -S10) + Specialist Gap (+S01) + Logic Gap (+F09z) + Horizon Slope (+S17)
   - Engine B (Within-Sector SN, h=10): Pure Specialist (+S02) + Idiosyncratic Driver (+S19) + Novel Catalyst (+S13) + Same-Inst Revisions (+S03/+S04) + Valuation Asymmetry (+S09) + Horizon Slope (+S17)

3. Unified All-Weather Fusion (merging Subjective v3.1 + 6-Year-Proven Objective Core [M03, O03, O04] + New L0/L2 Fundamentals).
"""
from __future__ import annotations

from bisect import bisect_left
from collections import Counter, defaultdict
from dataclasses import dataclass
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

from .evaluator import _average_ranks, _max_drawdown, _rank_z, newey_west_tstat, spearman_ic
from .objective_l0_l2_eval import PANEL_OUT as L0_L2_PANEL_PATH
from .report_data import PG_SERVICE_FILE, build_commodity_product_map, resolve_pit_available_at
from .subjective_v3 import GENERIC_TAGS, _conv_num, _view_score

LOCAL_TZ = ZoneInfo("Asia/Shanghai")
NIGHT_CUTOFF = time(20, 55, 0)
OUT_DIR = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/research/subjective-v31-unified")
PERIOD_SPLIT = "2026-10-16"


@dataclass
class V31View:
    pdf_sha256: str
    symbol: str
    institution: str
    available_at: datetime
    is_specialist: bool
    topic_slot: str
    stance_type: str
    score: float | None
    price_implication: str
    conviction: str
    price_level: str
    horizon_bucket: str
    attribution_kind: str
    has_condition: bool
    driver_tags: tuple[str, ...]


@dataclass
class L1Fact:
    symbol: str
    institution: str
    available_at: datetime
    canonical_metric: str
    measure_type: str
    value_std: float


def load_v31_corpus(
    prod_to_sym: dict[str, tuple[str, str]],
    *,
    min_date: str = "2026-07-25",
    max_date: str = "2026-11-30",
) -> tuple[dict[str, list[V31View]], dict[str, list[L1Fact]]]:
    os.environ.setdefault("PGSERVICEFILE", str(PG_SERVICE_FILE))
    views_by_sym: dict[str, list[V31View]] = defaultdict(list)
    facts_by_sym: dict[str, list[L1Fact]] = defaultdict(list)

    with psycopg.connect(service="ima_reports") as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        run_meta: dict[str, tuple[str, str, datetime, bool]] = {}
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT r.run_id, r.pdf_sha256, r.report_date, r.first_seen_at,
                       COALESCE(r.source_available_at, i.source_available_at) AS src_avail,
                       i.pdf_created_at, i.publish_date,
                       COALESCE(NULLIF(i.institution, ''), r.publishers[1], '未知机构') AS inst,
                       COALESCE(cardinality(r.products), 0) AS n_prods
                FROM ima_reports.digest_v2_latest_runs r
                LEFT JOIN ima_reports.digest_v2_report_identities i USING (pdf_sha256)
                WHERE COALESCE(i.publish_date, r.report_date::text) >= %s
                  AND COALESCE(i.publish_date, r.report_date::text) <= %s
                """,
                (min_date, max_date),
            )
            for run_id, sha, rdate, fseen, savail, pdf_ct, pub_d, inst, n_prods in cur:
                dt, _ = resolve_pit_available_at(savail, pdf_ct, fseen, pub_d, rdate)
                if dt is not None:
                    run_meta[run_id] = (sha, str(inst or "未知机构"), dt, int(n_prods or 0) == 1)

        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT v.run_id, v.target_product, v.topic_slot, v.stance_type,
                       v.metric_direction, v.price_implication, v.conviction,
                       v.price_level, v.horizon_bucket, v.attribution_kind,
                       v.condition_text, v.driver_tags
                FROM ima_reports.digest_v2_views v
                JOIN ima_reports.digest_v2_latest_runs r USING (run_id)
                LEFT JOIN ima_reports.digest_v2_report_identities i ON i.pdf_sha256 = r.pdf_sha256
                WHERE COALESCE(i.publish_date, r.report_date::text) >= %s
                  AND COALESCE(i.publish_date, r.report_date::text) <= %s
                  AND v.review_status IN ('verified', 'code_validated', 'pending')
                """,
                (min_date, max_date),
            )
            for (run_id, tprod, slot, stance, mdir, pimp, conv, plev, hbuk, akind, ctext, dtags) in cur:
                meta = run_meta.get(run_id)
                if meta is None or not tprod:
                    continue
                mapped = prod_to_sym.get(str(tprod).strip())
                if mapped is None:
                    continue
                sym = mapped[0]
                sha, inst, dt, is_spec = meta
                clean_tags = tuple(
                    str(t).strip() for t in (dtags or [])
                    if isinstance(t, str) and 2 <= len(t.strip()) <= 16 and t.strip() not in GENERIC_TAGS
                ) if isinstance(dtags, list) else ()
                views_by_sym[sym].append(
                    V31View(
                        pdf_sha256=sha, symbol=sym, institution=inst, available_at=dt,
                        is_specialist=is_spec, topic_slot=str(slot or "other"),
                        stance_type=str(stance or ""),
                        score=_view_score(str(pimp or "unknown"), str(mdir or "unknown")),
                        price_implication=str(pimp or "unknown"),
                        conviction=str(conv or "unknown"),
                        price_level=str(plev or "unknown"),
                        horizon_bucket=str(hbuk or "unspecified"),
                        attribution_kind=str(akind or "unknown"),
                        has_condition=bool(ctext and len(str(ctext).strip()) >= 2),
                        driver_tags=clean_tags,
                    )
                )

        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT f.run_id, f.canonical_product, f.canonical_metric, f.measure_type, f.value_std
                FROM ima_reports.digest_v2_facts f
                JOIN ima_reports.digest_v2_latest_runs r USING (run_id)
                LEFT JOIN ima_reports.digest_v2_report_identities i ON i.pdf_sha256 = r.pdf_sha256
                WHERE COALESCE(i.publish_date, r.report_date::text) >= %s
                  AND COALESCE(i.publish_date, r.report_date::text) <= %s
                  AND f.canonical_metric IN ('inventory', 'operating_rate', 'production', 'basis_spread')
                  AND f.value_std IS NOT NULL
                  AND f.review_status IN ('verified', 'code_validated', 'pending')
                """,
                (min_date, max_date),
            )
            for run_id, cprod, cmet, mtype, val_std in cur:
                meta = run_meta.get(run_id)
                if meta is None or not cprod:
                    continue
                mapped = prod_to_sym.get(str(cprod).strip())
                if mapped is None:
                    continue
                try:
                    fv = float(val_std)
                except (TypeError, ValueError):
                    continue
                if not math.isfinite(fv):
                    continue
                _, inst, dt, _ = meta
                facts_by_sym[mapped[0]].append(
                    L1Fact(
                        symbol=mapped[0], institution=inst, available_at=dt,
                        canonical_metric=str(cmet), measure_type=str(mtype or ""), value_std=fv,
                    )
                )

    for s in views_by_sym:
        views_by_sym[s].sort(key=lambda r: r.available_at)
    for s in facts_by_sym:
        facts_by_sym[s].sort(key=lambda r: r.available_at)
    return dict(views_by_sym), dict(facts_by_sym)


def _inst_mean(views: list[V31View], cutoff: datetime, hl: float = 3.0) -> float | None:
    if not views:
        return None
    k = math.log(2.0) / max(hl, 0.25)
    by_i: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for v in views:
        if v.score is None:
            continue
        age = max(0.0, (cutoff - v.available_at).total_seconds() / 86400.0)
        by_i[v.institution].append((v.score, math.exp(-k * age)))
    if not by_i:
        return None
    num, den = 0.0, 0.0
    for inst, rows in by_i.items():
        ws = sum(w for _, w in rows)
        sc = sum(s * w for s, w in rows) / ws
        rw = (0.5 if inst == "未知机构" else 1.0) * max(w for _, w in rows)
        num += sc * rw
        den += rw
    return num / den if den > 0 else None


def build_v31_panel(
    df_obj: pd.DataFrame,
    views_by_sym: dict[str, list[V31View]],
    facts_by_sym: dict[str, list[L1Fact]],
    sym_to_prod: dict[str, tuple[str, str]],
    *,
    start_day: str = "2026-08-24",
    end_day: str = "2026-11-30",
) -> pd.DataFrame:
    days = sorted(d for d in df_obj["trading_day"].unique() if "2026-08-10" <= d <= end_day)
    prev_day_map = {days[i]: days[i - 1] for i in range(1, len(days))}
    symbols = sorted(s for s in sym_to_prod if s in set(df_obj["symbol"].unique()))
    v_times = {s: [v.available_at for v in views_by_sym.get(s, [])] for s in symbols}
    f_times = {s: [f.available_at for f in facts_by_sym.get(s, [])] for s in symbols}

    # Sector membership for S19 idiosyncratic driver tag filtering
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

        # Pre-slice v5 across all symbols so we can identify shared sector-wide tags strictly PIT for S19!
        v5_map: dict[str, list[V31View]] = {}
        sec_tag_sym_counts: dict[str, Counter[str]] = defaultdict(Counter)
        for s in symbols:
            vl = views_by_sym.get(s, [])
            vt = v_times[s]
            hi = bisect_left(vt, cutoff)
            lo5 = bisect_left(vt, w5_s, 0, hi)
            sl = vl[lo5:hi]
            v5_map[s] = sl
            sec = sym_to_prod[s][1]
            sym_tags = {t for v in sl for t in v.driver_tags}
            for t in sym_tags:
                sec_tag_sym_counts[sec][t] += 1

        # Shared sector tags = tags appearing in >= 40% of active commodities in the same sector (min 3 symbols)
        shared_sec_tags: dict[str, set[str]] = {}
        for sec, cnt in sec_tag_sym_counts.items():
            thresh = max(3, int(math.ceil(0.40 * len(sec_to_syms[sec]))))
            shared_sec_tags[sec] = {t for t, c in cnt.items() if c >= thresh}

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

            # Core references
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

            if day < start_day:
                continue

            # v3 proven factors
            s_spec = _inst_mean([v for v in v5 if v.is_specialist and v.stance_type != "risk_watch"], cutoff, 3.0)
            s_brief = _inst_mean([v for v in v5 if (not v.is_specialist) and v.stance_type != "risk_watch"], cutoff, 3.0)
            s02 = s_spec if s_spec is not None else math.nan
            s01 = (s_spec - s_brief) if (s_spec is not None and s_brief is not None) else math.nan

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
            s21 = (-s05) if math.isfinite(s05) else math.nan

            plev_v = [v for v in v5 if v.price_level in ("high", "low", "middle")]
            vx_vals = []
            for v in plev_v:
                pl, imp = v.price_level, v.price_implication
                if pl == "low" and imp == "bullish":
                    vx_vals.append(1.5)
                elif pl == "high" and imp == "bearish":
                    vx_vals.append(-1.5)
                elif pl == "high" and imp == "bullish":
                    vx_vals.append(-0.4)
                elif pl == "low" and imp == "bearish":
                    vx_vals.append(0.2)
                elif pl == "middle" and imp == "bullish":
                    vx_vals.append(0.8)
                elif pl == "middle" and imp == "bearish":
                    vx_vals.append(-0.8)
            s09 = (sum(vx_vals) / len(vx_vals)) if len(vx_vals) >= 2 else math.nan
            s10 = (sum(1 for v in v5 if v.has_condition) / len(v5)) if len(v5) >= 5 else math.nan

            old_tags = {t for v in v20 if v.available_at < w3_s for t in v.driver_tags}
            nov = [v.score for v in v3 if v.score is not None and v.stance_type != "risk_watch" and any(t not in old_tags for t in v.driver_tags)]
            s13 = (sum(nov) / len(nov)) if len(nov) >= 2 else math.nan

            # === NEW v3.1 FACTORS (S17 - S20) ===
            # S17: Horizon Term Structure Slope (medium/long-term minus short-term/daily)
            s_short = _inst_mean([v for v in v5 if v.horizon_bucket in ("short_term", "daily") and v.stance_type != "risk_watch"], cutoff, 3.0)
            s_ml = _inst_mean([v for v in v5 if v.horizon_bucket in ("medium_term", "long_term") and v.stance_type != "risk_watch"], cutoff, 5.0)
            s17 = (s_ml - s_short) if (s_ml is not None and s_short is not None) else math.nan

            # S18a & S18b: L1 PDF Facts Physical Tightness & Facts-minus-View Divergence
            fl = facts_by_sym.get(s, [])
            ft = f_times[s]
            fhi = bisect_left(ft, cutoff)
            flo = bisect_left(ft, w7_s, 0, fhi)
            f7 = fl[flo:fhi]
            fact_signs = []
            for fc in f7:
                if fc.canonical_metric in ("inventory", "operating_rate", "production") and fc.measure_type in ("change", "change_pct", "diff", "yoy_pct", "mom_pct", "wow_pct"):
                    if abs(fc.value_std) > 1e-9:
                        # Inventory/operating_rate/production falling -> physically tight (+1); rising -> loose (-1)
                        fact_signs.append(-1.0 if fc.value_std > 0 else 1.0)
                elif fc.canonical_metric == "basis_spread" and fc.measure_type in ("level", "value", "change"):
                    if abs(fc.value_std) > 1e-9:
                        fact_signs.append(1.0 if fc.value_std > 0 else -1.0)
            s18a = (sum(fact_signs) / len(fact_signs)) if len(fact_signs) >= 2 else math.nan
            s18b = (s18a - b01) if (math.isfinite(s18a) and b01 is not None) else math.nan

            # S19: Intra-Sector Idiosyncratic Driver Score (exclude shared sector-wide macro/beta tags!)
            sec = sym_to_prod[s][1]
            sh_tags = shared_sec_tags.get(sec, set())
            idio_v = [
                v for v in v5
                if v.stance_type != "risk_watch" and v.driver_tags and any(t not in sh_tags for t in v.driver_tags)
            ]
            s19_val = _inst_mean(idio_v, cutoff, 3.0)
            s19 = s19_val if s19_val is not None else math.nan

            # S20: Author Original vs Cited Source Gap
            s_auth = _inst_mean([v for v in v5 if v.attribution_kind == "author" and v.stance_type != "risk_watch"], cutoff, 3.0)
            s_cite = _inst_mean([v for v in v5 if v.attribution_kind == "cited_source" and v.stance_type != "risk_watch"], cutoff, 5.0)
            s20 = (s_auth - s_cite) if (s_auth is not None and s_cite is not None) else math.nan

            recs.append({
                "trading_day": day, "symbol": s,
                "B02_conclusion_ema20": b02, "F13a_hedged_caution_ratio": f13a,
                "F14b_risk_crowding_share": f14b, "F09z_logic_gap_ts_z": f09z,
                "S01_specialist_vs_brief_gap": s01, "S02_specialist_only_score": s02,
                "S03_same_inst_revision_mean": s03, "S04_same_inst_revision_breadth": s04,
                "S05_conviction_shift_impulse": s05, "S09_value_x_direction_score": s09,
                "S10_conditional_fragility_ratio": s10, "S13_narrative_novelty_signed": s13,
                "S17_horizon_term_slope": s17, "S18a_l1_facts_tightness": s18a,
                "S18b_facts_minus_view_gap": s18b, "S19_idiosyncratic_driver_score": s19,
                "S20_author_minus_cited_gap": s20, "S21_conviction_overheat_fade": s21,
            })

    df_sub = pd.DataFrame(recs)
    # Merge cleanly onto the 2026-08-24..2026-11-30 slice of the Objective L0+L2+Core panel!
    df_m = df_obj[(df_obj["trading_day"] >= start_day) & (df_obj["trading_day"] <= end_day)].copy()
    return df_m.merge(df_sub, on=["trading_day", "symbol"], how="inner")


NEW_V31_SPECS = [
    ("S17_horizon_term_slope", "分析师长短周期预期斜率(中长期-短期)", 1),
    ("S18a_l1_facts_tightness", "研报硬数据(库存/开工/产量/基差)物理紧缺度", 1),
    ("S18b_facts_minus_view_gap", "硬数据紧缺 vs 主观叙事背离(Data-vs-Narrative)", 1),
    ("S19_idiosyncratic_driver_score", "剔除板块共性标签后的品种独占驱动得分", 1),
    ("S20_author_minus_cited_gap", "分析师原创判断 vs 引用外部消息差", 1),
    ("S21_conviction_overheat_fade", "同机构确信度过热反向预警(-S05, v3结构验证)", 1),
]


def _eval_factor_v31(df: pd.DataFrame, key: str, title: str, hyp: int) -> dict[str, Any]:
    cov = float(df[key].notna().mean())
    controls = ["B02_conclusion_ema20", "F13a_hedged_caution_ratio", "F14b_risk_crowding_share"]

    def _ics(ret_col: str, *, sn: bool = False) -> list[tuple[str, float]]:
        out = []
        sub = df[["trading_day", "sector", key, ret_col]].dropna()
        for d, g in sub.groupby("trading_day", sort=True):
            if len(g) < 10:
                continue
            if not sn:
                ic = spearman_ic(g[key].to_numpy(), g[ret_col].to_numpy())
            else:
                nx, ny = [], []
                for _, sg in g.groupby("sector", sort=False):
                    if len(sg) >= 3:
                        rx = _average_ranks(sg[key].to_numpy())
                        ry = _average_ranks(sg[ret_col].to_numpy())
                        nx.extend((rx - rx.mean()).tolist())
                        ny.extend((ry - ry.mean()).tolist())
                ic = spearman_ic(nx, ny) if len(nx) >= 10 else None
            if ic is not None:
                out.append((str(d), ic))
        return out

    def _s(pairs: list[tuple[str, float]], h: int) -> dict[str, Any]:
        vals = [v for _, v in pairs]
        if len(vals) < 10:
            return {"n_days": len(vals), "mean_ic": None, "nw_t": None}
        return {"n_days": len(vals), "mean_ic": round(float(np.mean(vals)), 4), "nw_t": round(float(newey_west_tstat(vals, lag=h) or 0.0), 2)}

    ic5 = _ics("fwd_ret_h5_lag0")
    ic10 = _ics("fwd_ret_h10_lag0")
    sn5 = _ics("fwd_ret_h5_lag0", sn=True)
    sn10 = _ics("fwd_ret_h10_lag0", sn=True)
    l1 = _ics("fwd_ret_h5_lag1")

    resid_vals = []
    sub_r = df[["trading_day", key, *controls, "fwd_ret_h5_lag0"]].dropna()
    for _, g in sub_r.groupby("trading_day", sort=True):
        if len(g) < 12:
            continue
        yz = _rank_z(g[key].to_numpy(dtype=float))
        X = np.column_stack([np.ones(len(g))] + [_rank_z(g[c].to_numpy(dtype=float)) for c in controls])
        coef, *_ = np.linalg.lstsq(X, yz, rcond=None)
        res = yz - X @ coef
        if np.std(res) > 1e-8:
            ric = spearman_ic(res, g["fwd_ret_h5_lag0"].to_numpy(dtype=float))
            if ric is not None:
                resid_vals.append(ric)

    return {
        "key": key, "title": title, "hyp": hyp, "coverage": round(cov, 4),
        "h5": _s(ic5, 5), "h10": _s(ic10, 10), "sn5": _s(sn5, 5), "sn10": _s(sn10, 10), "lag1_h5": _s(l1, 5),
        "resid_vs_v2": {
            "n_days": len(resid_vals),
            "mean_ic": round(float(np.mean(resid_vals)), 4) if len(resid_vals) >= 10 else None,
            "nw_t": round(float(newey_west_tstat(resid_vals, lag=5) or 0.0), 2) if len(resid_vals) >= 10 else None,
        },
        "period_A": _s([(d, v) for d, v in ic5 if d < PERIOD_SPLIT], 5),
        "period_B": _s([(d, v) for d, v in ic5 if d >= PERIOD_SPLIT], 5),
    }


def _sim_sleeve(
    df: pd.DataFrame,
    terms: list[tuple[str, float]],
    *,
    sector_neutral: bool = False,
    horizon: int = 5,
    lag: int = 0,
) -> tuple[dict[str, Any], pd.Series]:
    days = sorted(df["trading_day"].unique().tolist())
    by_day = {d: g for d, g in df.groupby("trading_day", sort=True)}

    ref_ret = {}
    for d in days:
        sub = by_day[d][["exec_ret_1d", "vol_20d_prev"]].dropna()
        if len(sub) >= 10:
            w = 1.0 / np.maximum(sub["vol_20d_prev"].to_numpy(dtype=float), 0.004)
            ref_ret[d] = float(np.sum(w * sub["exec_ret_1d"].to_numpy(dtype=float)) / np.sum(w))

    target_w: dict[str, dict[str, float]] = {}
    for d in days:
        g = by_day[d]
        syms = g["symbol"].to_numpy()
        secs = g["sector"].to_numpy()
        vols = np.maximum(np.nan_to_num(g["vol_20d_prev"].to_numpy(dtype=float), nan=0.015), 0.004)
        snum, sden = np.zeros(len(g)), np.zeros(len(g))
        for fk, wt in terms:
            vals = g[fk].to_numpy(dtype=float)
            vm = np.isfinite(vals)
            rz = np.full(len(g), np.nan)
            if not sector_neutral:
                if np.sum(vm) >= 10:
                    rz[vm] = _rank_z(vals[vm])
            else:
                for sec in np.unique(secs):
                    sm = vm & (secs == sec)
                    if np.sum(sm) >= 3:
                        rz[sm] = _rank_z(vals[sm])
            ok = np.isfinite(rz)
            snum[ok] += wt * rz[ok]
            sden[ok] += abs(wt)
        act = sden > 0
        if np.sum(act) < 12:
            continue
        sc = np.zeros(len(g))
        sc[act] = snum[act] / sden[act]
        w_day: dict[str, float] = {}
        if not sector_neutral:
            inv_v = 1.0 / vols[act]
            raw = sc[act] * inv_v
            cen = raw - (np.sum(raw) / np.sum(inv_v)) * inv_v
            gr = float(np.sum(np.abs(cen)))
            if gr > 1e-12:
                w_day = {str(s): float(v) for s, v in zip(syms[act], cen / gr)}
        else:
            asecs = [sec for sec in np.unique(secs[act]) if np.sum(act & (secs == sec)) >= 3]
            if asecs:
                bud = 1.0 / len(asecs)
                for sec in asecs:
                    sm = act & (secs == sec)
                    inv_v = 1.0 / vols[sm]
                    raw = sc[sm] * inv_v
                    cen = raw - (np.sum(raw) / np.sum(inv_v)) * inv_v
                    gs = float(np.sum(np.abs(cen)))
                    if gs > 1e-12:
                        for s, v in zip(syms[sm], bud * cen / gs):
                            w_day[str(s)] = float(v)
        if w_day:
            target_w[d] = w_day

    prev_w: dict[str, float] = {}
    tranches: list[dict[str, float]] = []
    recs = []
    for i, d in enumerate(days):
        si = i - lag
        if si < 0 or days[si] not in target_w:
            continue
        tranches.append(target_w[days[si]])
        if len(tranches) > horizon:
            tranches.pop(0)
        cw: dict[str, float] = defaultdict(float)
        ik = 1.0 / len(tranches)
        for tm in tranches:
            for s, w in tm.items():
                cw[s] += w * ik
        turn = 0.5 * sum(abs(cw.get(s, 0.0) - prev_w.get(s, 0.0)) for s in (set(prev_w) | set(cw)))
        rmap = dict(zip(by_day[d]["symbol"].to_numpy(), by_day[d]["exec_ret_1d"].to_numpy(dtype=float)))
        gross, ll, sl, le, se, vg = 0.0, 0.0, 0.0, 0.0, 0.0, 0.0
        for s, w in cw.items():
            r = rmap.get(s)
            if r is None or not math.isfinite(r):
                continue
            p = w * r
            gross += p; vg += abs(w)
            if w > 0:
                ll += p; le += w
            elif w < 0:
                sl += p; se += (-w)
        if vg > 0.25:
            recs.append({"day": d, "gross": gross, "turn": turn, "ll": ll, "sl": sl, "le": le, "se": se, "ref": ref_ret.get(d, 0.0)})
            prev_w = dict(cw)

    def _s(rows: list[dict[str, Any]]) -> dict[str, Any]:
        if len(rows) < 8:
            return {"n_days": len(rows)}
        nr10 = [r["gross"] - r["turn"] * 0.001 for r in rows]
        nr20 = [r["gross"] - r["turn"] * 0.002 for r in rows]
        a10, a20 = np.asarray(nr10), np.asarray(nr20)
        ann10, vol10 = float(np.mean(a10) * 252.0), float(np.std(a10, ddof=1) * math.sqrt(252.0))
        ann20, vol20 = float(np.mean(a20) * 252.0), float(np.std(a20, ddof=1) * math.sqrt(252.0))
        x = np.array([r["ref"] for r in rows])
        beta = float(np.cov(x, a10, ddof=1)[0, 1] / np.var(x, ddof=1)) if np.var(x, ddof=1) > 1e-14 else 0.0
        return {
            "n_days": len(rows),
            "cum_10bp": round(float(math.prod(1.0 + v for v in nr10) - 1.0), 4),
            "ann_10bp": round(ann10, 4),
            "sharpe_10bp": round(ann10 / vol10, 2) if vol10 > 1e-12 else None,
            "sharpe_20bp": round(ann20 / vol20, 2) if vol20 > 1e-12 else None,
            "mdd_10bp": round(_max_drawdown(nr10), 4),
            "beta_mkt": round(beta, 2),
            "turn": round(float(np.mean([r["turn"] for r in rows])), 4),
            "long_rel": round(float(sum(r["ll"] - r["le"] * r["ref"] for r in rows)), 4),
            "short_rel": round(float(sum(r["sl"] + r["se"] * r["ref"] for r in rows)), 4),
        }

    daily_ser = pd.Series({r["day"]: r["gross"] - r["turn"] * 0.001 for r in recs}, dtype=float)
    return {
        "full": _s(recs),
        "period_A": _s([r for r in recs if r["day"] < PERIOD_SPLIT]),
        "period_B": _s([r for r in recs if r["day"] >= PERIOD_SPLIT]),
    }, daily_ser


def _fmt(v: Any, d: int = 4, pct: bool = False) -> str:
    if v is None:
        return "—"
    return f"{float(v)*100:+.{d}f}%" if pct else f"{float(v):+.{d}f}"


def _fp(v: Any, d: int = 2) -> str:
    return "—" if v is None else f"{float(v):.{d}f}"


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    print("[1/4] Loading Objective L0+L2+Core 2020-2026 panel...")
    df_obj = pd.read_parquet(L0_L2_PANEL_PATH)
    valid_syms = set(df_obj["symbol"].unique())
    prod_to_sym, sym_to_prod = build_commodity_product_map(valid_syms)

    print("[2/4] Loading full v3.1 subjective corpus (views + horizon_bucket + attribution + L1 digest_v2_facts)...")
    views_by_sym, facts_by_sym = load_v31_corpus(prod_to_sym)
    n_v = sum(len(v) for v in views_by_sym.values())
    n_f = sum(len(v) for v in facts_by_sym.values())
    print(f"      Loaded {n_v:,} commodity views + {n_f:,} L1 objective facts across {len(views_by_sym)} commodities.")

    print("[3/4] Building strictly PIT v3.1 Dual-Engine + Unified panel (2026-08-24..2026-11-30)...")
    df = build_v31_panel(df_obj, views_by_sym, facts_by_sym, sym_to_prod)
    print(f"      Built {len(df)} rows across {df['trading_day'].nunique()} trading days & {df['symbol'].nunique()} commodities.")

    print("[4/4] Evaluating S17-S21 + Dual-Engine Pure Subjective + Unified All-Weather Fusion...")
    new_evals = [_eval_factor_v31(df, k, t, h) for k, t, h in NEW_V31_SPECS]

    # Sleeve Definitions (strictly pre-declared)
    engine_a_terms = [
        ("F13a_hedged_caution_ratio", -0.22),
        ("F14b_risk_crowding_share", -0.18),
        ("S10_conditional_fragility_ratio", -0.20),
        ("S01_specialist_vs_brief_gap", 0.16),
        ("F09z_logic_gap_ts_z", 0.10),
        ("S17_horizon_term_slope", 0.08),
        ("S18a_l1_facts_tightness", 0.06),
    ]
    engine_b_sn_terms = [
        ("S02_specialist_only_score", 0.22),
        ("S19_idiosyncratic_driver_score", 0.18),
        ("S13_narrative_novelty_signed", 0.16),
        ("S04_same_inst_revision_breadth", 0.14),
        ("S03_same_inst_revision_mean", 0.12),
        ("S09_value_x_direction_score", 0.10),
        ("S17_horizon_term_slope", 0.08),
    ]
    obj_core_terms = [
        ("M03_fut_smart_vs_retail_20d", 0.40),
        ("O03_opt_rr25_skew", -0.30),
        ("O04_opt_pcr_oi", 0.30),
    ]
    obj_full_terms = [
        ("M03_fut_smart_vs_retail_20d", 0.30),
        ("O03_opt_rr25_skew", -0.20),
        ("O04_opt_pcr_oi", 0.20),
        ("L0_01_margin_level_meanrev", 0.08),
        ("L0_04_subst_val_meanrev_252d", 0.08),
        ("L2_02_fx_import_parity_push", 0.07),
        ("L2_04_eia_petrol_surp_draw", 0.07),
    ]
    unified_mn_terms = [(k, w * 0.50) for k, w in engine_a_terms] + [(k, w * 0.50) for k, w in obj_full_terms]
    unified_sn_terms = [(k, w * 0.50) for k, w in engine_b_sn_terms] + [(k, w * 0.50) for k, w in obj_full_terms]

    sleeves = {
        "Obj_Core_FlowOpt_MN": ("纯客观6年强核 (M03+O03(-)+O04, MN, h=5)", obj_core_terms, False, 5),
        "Obj_Core_Plus_L0L2_MN": ("客观强核 + L0/L2基本面 (MN, h=5)", obj_full_terms, False, 5),
        "PureSubj_EngineA_MN_h5": ("纯主观 Engine A：跨板块语用+深度预期差+周期斜率 (MN, h=5)", engine_a_terms, False, 5),
        "PureSubj_EngineB_SN_h5": ("纯主观 Engine B：板块内深度+独占驱动+修正+催化剂 (SN, h=5)", engine_b_sn_terms, True, 5),
        "PureSubj_EngineB_SN_h10": ("纯主观 Engine B：板块内专属双周持仓 (SN, h=10)", engine_b_sn_terms, True, 10),
        "Unified_AllWeather_MN": ("全天候融合 MN (50% 主观Engine A + 50% 客观Core+L0/L2, h=5)", unified_mn_terms, False, 5),
        "Unified_AllWeather_SN": ("全天候融合 严格板块中性 SN (50% 主观Engine B + 50% 客观Core+L0/L2, h=10)", unified_sn_terms, True, 10),
    }

    port_res: dict[str, Any] = {"lag0": {}, "lag1": {}}
    ser_lag0: dict[str, pd.Series] = {}
    for lag in (0, 1):
        for sk, (lbl, terms, sn, hz) in sleeves.items():
            res, ser = _sim_sleeve(df, terms, sector_neutral=sn, horizon=hz, lag=lag)
            res["label"] = lbl
            port_res[f"lag{lag}"][sk] = res
            if lag == 0:
                ser_lag0[sk] = ser

    # Daily net return correlation matrix across independent sleeves!
    corr_keys = ["Obj_Core_FlowOpt_MN", "Obj_Core_Plus_L0L2_MN", "PureSubj_EngineA_MN_h5", "PureSubj_EngineB_SN_h10"]
    df_corr = pd.DataFrame({k: ser_lag0[k] for k in corr_keys}).dropna().corr()

    (OUT_DIR / "results_v31_unified.json").write_text(
        json.dumps(
            {
                "n_days": int(df["trading_day"].nunique()),
                "n_views": n_v,
                "n_facts": n_f,
                "new_factors": new_evals,
                "portfolios": port_res,
                "sleeve_corr": df_corr.round(3).to_dict(),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    lines = [
        "# 主观 v3.1 双引擎深化（跨板块 + 板块内）与全天候融合实证报告",
        "",
        f"- **共同评估区间**：`2026-08-24` — `2026-11-30`（**{df['trading_day'].nunique()}** 个交易日，**{df['symbol'].nunique()}** 品种，消费 **{n_v:,}** 条主观观点 + **{n_f:,}** 条 L1 硬数据事实）",
        "- **严格口径**：所有主观与 L1 事实 `< T-1 20:55`；L0/L2 与资金流/期权严格 `<= T-1`；真实可执行 14:59-to-14:59 同合约收益，扣双边 10bp（括号内 20bp）。",
        "",
        "## 一、v3.1 新增 6 维深度主观/L1-Facts 因子评估（S17–S21）",
        "",
        "| 因子 Key | 中文名 | 覆盖率 | h=5 IC (NW-t) | h=10 IC (NW-t) | **板块中性 h=5 / h=10** | lag=1 h=5 | 剔除[B02+F13a+F14b]残差IC (NW-t) | Period A / B |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for r in new_evals:
        lines.append(
            f"| `{r['key']}` | {r['title']} | {r['coverage']:.1%} "
            f"| **{_fmt(r['h5']['mean_ic'])}** ({_fp(r['h5']['nw_t'])}) "
            f"| {_fmt(r['h10']['mean_ic'])} ({_fp(r['h10']['nw_t'])}) "
            f"| **{_fmt(r['sn5']['mean_ic'])} / {_fmt(r['sn10']['mean_ic'])}** "
            f"| {_fmt(r['lag1_h5']['mean_ic'])} "
            f"| **{_fmt(r['resid_vs_v2']['mean_ic'])}** ({_fp(r['resid_vs_v2']['nw_t'])}) "
            f"| {_fmt(r['period_A']['mean_ic'], 2)} / {_fmt(r['period_B']['mean_ic'], 2)} |"
        )

    lines.extend([
        "",
        "## 二、双引擎纯主观组合 & 全天候主客观融合组合（扣 10bp，真实 14:59 收益）",
        "",
        "### 2.1 主口径 `lag = 0` vs 保守延迟 `lag = 1`",
        "",
        "| 组合 | lag=0 累计 | lag=0 年化 | **lag=0 夏普 (20bp)** | **lag=1 夏普 (20bp)** | lag=0 / lag=1 回撤 | β_市场 | Period A / B (lag=0) | 多/空相对α | 日换手 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ])
    for sk in sleeves:
        r0, r1 = port_res["lag0"][sk], port_res["lag1"][sk]
        f0, pa0, pb0, f1 = r0["full"], r0["period_A"], r0["period_B"], r1["full"]
        lines.append(
            f"| `{sk}` ({r0['label']}) | {_fmt(f0.get('cum_10bp'), 2, pct=True)} | {_fmt(f0.get('ann_10bp'), 1, pct=True)} "
            f"| **{_fp(f0.get('sharpe_10bp'))}** ({_fp(f0.get('sharpe_20bp'))}) "
            f"| **{_fp(f1.get('sharpe_10bp'))}** ({_fp(f1.get('sharpe_20bp'))}) "
            f"| {_fmt(f0.get('mdd_10bp'), 2, pct=True)} / {_fmt(f1.get('mdd_10bp'), 2, pct=True)} "
            f"| {_fmt(f0.get('beta_mkt'), 2)} "
            f"| {_fmt(pa0.get('cum_10bp'), 2, pct=True)} / {_fmt(pb0.get('cum_10bp'), 2, pct=True)} "
            f"| {_fmt(f0.get('long_rel'), 2, pct=True)} / {_fmt(f0.get('short_rel'), 2, pct=True)} "
            f"| {_fmt(f0.get('turn'), 1, pct=True)} |"
        )

    lines.extend([
        "",
        "### 2.2 独立策略引擎日收益相关性矩阵（验证真正正交性）",
        "",
        "| 引擎 | " + " | ".join(corr_keys) + " |",
        "| --- | " + " | ".join(["---:"] * len(corr_keys)) + " |",
    ])
    for k in corr_keys:
        vals = " | ".join(f"{df_corr.loc[k, c]:+.2f}" for c in corr_keys)
        lines.append(f"| `{k}` | {vals} |")
    lines.append("")

    (OUT_DIR / "RESULTS.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"Done! Subjective v3.1 & Unified Fusion report written to: {OUT_DIR / 'RESULTS.md'}")


if __name__ == "__main__":
    main()
