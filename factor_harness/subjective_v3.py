"""Subjective Deep Re-Quantification Harness v3 (S01-S16).

Exploits the full untapped depth of 569k+ extracted digest_v2_views:
- Institution hierarchy & same-institution revisions (S01-S06)
- Explicit valuation levels & cross-commodity spread legs (S07-S09)
- Narrative topology, driver herding HHI, catalyst novelty & conditional fragility (S10-S16)

Strictly PIT (< T-1 20:55 Asia/Shanghai), zero-fill banned, evaluated on TRUE 14:59-to-14:59
executable held-contract returns for standalone Market-Neutral L/S, Sector-Neutral L/S,
and Independent Time-Series CTA absolute returns.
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
import re
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import psycopg

from .evaluator import _average_ranks, _max_drawdown, _rank_z, newey_west_tstat, spearman_ic
from .long_horizon_cache import CACHE_PARQUET_PATH
from .report_data import PG_SERVICE_FILE, build_commodity_product_map, resolve_pit_available_at

LOCAL_TZ = ZoneInfo("Asia/Shanghai")
NIGHT_CUTOFF = time(20, 55, 0)
OUT_DIR = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/research/subjective-deep-v3")
PERIOD_SPLIT = "2026-10-16"

GENERIC_TAGS = frozenset({
    "基本面", "供需", "供需格局", "市场情绪", "情绪", "宏观", "宏观情绪",
    "技术面", "资金面", "资金", "持仓", "价格", "走势", "短期", "中期", "长期",
    "震荡", "回调", "反弹", "预期", "预期差", "观望", "风险", "不确定性",
})

# Exact mapping for cross-commodity spread leg parsing (long_leg / short_leg)
SPREAD_LEG_ALIASES: list[tuple[str, str]] = [
    ("氧化铝", "AO"), ("铝合金", "AD"), ("电解铝", "AL"), ("沪铝", "AL"), ("铝", "AL"),
    ("工业硅", "SI"), ("多晶硅", "PS"), ("碳酸锂", "LC"), ("沪铜", "CU"), ("铜", "CU"),
    ("沪锌", "ZN"), ("锌", "ZN"), ("不锈钢", "SS"), ("沪镍", "NI"), ("镍", "NI"),
    ("沪锡", "SN"), ("锡", "SN"), ("沪铅", "PB"), ("铅", "PB"),
    ("黄金", "AU"), ("沪金", "AU"), ("白银", "AG"), ("沪银", "AG"), ("铂", "PT"), ("钯", "PD"),
    ("螺纹钢", "RB"), ("螺纹", "RB"), ("热轧卷板", "HC"), ("热卷", "HC"),
    ("铁矿石", "I"), ("铁矿", "I"), ("焦煤", "JM"), ("焦炭", "J"), ("硅铁", "SF"), ("锰硅", "SM"),
    ("合成橡胶", "BR"), ("20号胶", "NR"), ("天然橡胶", "RU"), ("天胶", "RU"), ("橡胶", "RU"),
    ("低硫燃料油", "LU"), ("燃料油", "FU"), ("原油", "SC"), ("沥青", "BU"), ("液化石油气", "PG"),
    ("对二甲苯", "PX"), ("PTA", "TA"), ("乙二醇", "EG"), ("甲醇", "MA"), ("纯碱", "SA"),
    ("玻璃", "FG"), ("聚氯乙烯", "V"), ("PVC", "V"), ("尿素", "UR"), ("苯乙烯", "EB"),
    ("烧碱", "SH"), ("聚丙烯", "PP"), ("聚乙烯", "L"), ("短纤", "PF"), ("瓶片", "PR"), ("纯苯", "BZ"),
    ("棕榈油", "P"), ("豆油", "Y"), ("菜油", "OI"), ("菜籽油", "OI"),
    ("豆粕", "M"), ("菜粕", "RM"), ("菜籽粕", "RM"), ("玉米淀粉", "CS"), ("玉米", "C"),
    ("棉花", "CF"), ("白糖", "SR"), ("生猪", "LH"), ("鸡蛋", "JD"), ("苹果", "AP"), ("红枣", "CJ"),
    ("金", "AU"), ("银", "AG"),
]
_SYM_CODE_RE = re.compile(r"(?<![A-Za-z])(CU|AL|AO|ZN|NI|SN|PB|AU|AG|PT|PD|RB|HC|JM|SF|SM|SS|SC|FU|LU|BU|RU|NR|BR|PG|TA|EG|MA|SA|FG|UR|EB|SH|PP|PX|PF|PR|BZ|OI|RM|CS|CF|SR|LH|JD|SI|PS|LC)(?![A-Za-z])")


def parse_leg_symbol(text: str | None, valid_syms: set[str]) -> str | None:
    if not text:
        return None
    s = str(text).strip()
    if not s or any(k in s for k in ("近月", "远月", "主力", "次主力", "NYMEX", "COMEX", "LME", "布伦特", "WTI", "月差")):
        return None
    m = _SYM_CODE_RE.search(s.upper())
    if m and m.group(1) in valid_syms:
        return m.group(1)
    for kw, sym in SPREAD_LEG_ALIASES:
        if kw in s and sym in valid_syms:
            return sym
    return None


@dataclass
class RichView:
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
    strategy_action: str
    price_level: str
    has_condition: bool
    driver_tags: tuple[str, ...]


@dataclass
class SpreadLegVote:
    available_at: datetime
    institution: str
    long_sym: str
    short_sym: str


def _view_score(pimp: str, mdir: str) -> float | None:
    if pimp == "bullish":
        return 1.0
    if pimp == "bearish":
        return -1.0
    if pimp in ("neutral", "range", "two_sided"):
        return 0.0
    if mdir == "tight_or_draw":
        return 1.0
    if mdir == "loose_or_build":
        return -1.0
    return None


def _conv_num(conv: str) -> float | None:
    if conv == "strong":
        return 2.0
    if conv == "moderate":
        return 1.0
    if conv == "hedged":
        return 0.0
    return None


def load_rich_subjective_corpus(
    prod_to_sym: dict[str, tuple[str, str]],
    valid_syms: set[str],
    *,
    min_date: str = "2026-07-25",
    max_date: str = "2026-11-30",
) -> tuple[dict[str, list[RichView]], list[SpreadLegVote]]:
    os.environ.setdefault("PGSERVICEFILE", str(PG_SERVICE_FILE))
    views_by_sym: dict[str, list[RichView]] = defaultdict(list)
    spread_votes: list[SpreadLegVote] = []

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
                       v.strategy_action, v.price_level, v.condition_text,
                       v.driver_tags, v.long_leg, v.short_leg
                FROM ima_reports.digest_v2_views v
                JOIN ima_reports.digest_v2_latest_runs r USING (run_id)
                LEFT JOIN ima_reports.digest_v2_report_identities i ON i.pdf_sha256 = r.pdf_sha256
                WHERE COALESCE(i.publish_date, r.report_date::text) >= %s
                  AND COALESCE(i.publish_date, r.report_date::text) <= %s
                  AND v.review_status IN ('verified', 'code_validated', 'pending')
                """,
                (min_date, max_date),
            )
            for (run_id, tprod, slot, stance, mdir, pimp, conv, act, plev, ctext, dtags, lleg, sleg) in cur:
                meta = run_meta.get(run_id)
                if meta is None:
                    continue
                sha, inst, dt, is_spec = meta
                # Capture cross-commodity relative-value legs even on multi-product reports!
                if lleg and sleg:
                    ls = parse_leg_symbol(lleg, valid_syms)
                    ss = parse_leg_symbol(sleg, valid_syms)
                    if ls and ss and ls != ss:
                        spread_votes.append(SpreadLegVote(dt, inst, ls, ss))

                if not tprod:
                    continue
                mapped = prod_to_sym.get(str(tprod).strip())
                if mapped is None:
                    continue
                sym = mapped[0]
                clean_tags = tuple(
                    str(t).strip() for t in (dtags or [])
                    if isinstance(t, str) and 2 <= len(t.strip()) <= 16 and t.strip() not in GENERIC_TAGS
                ) if isinstance(dtags, list) else ()
                views_by_sym[sym].append(
                    RichView(
                        pdf_sha256=sha,
                        symbol=sym,
                        institution=inst,
                        available_at=dt,
                        is_specialist=is_spec,
                        topic_slot=str(slot or "other"),
                        stance_type=str(stance or ""),
                        score=_view_score(str(pimp or "unknown"), str(mdir or "unknown")),
                        price_implication=str(pimp or "unknown"),
                        conviction=str(conv or "unknown"),
                        strategy_action=str(act or "none"),
                        price_level=str(plev or "unknown"),
                        has_condition=bool(ctext and len(str(ctext).strip()) >= 2),
                        driver_tags=clean_tags,
                    )
                )

    for sym in views_by_sym:
        views_by_sym[sym].sort(key=lambda r: r.available_at)
    spread_votes.sort(key=lambda r: r.available_at)
    return dict(views_by_sym), spread_votes


def _inst_weighted_mean(views: list[RichView], cutoff: datetime, half_life: float = 3.0) -> tuple[float | None, int]:
    if not views:
        return None, 0
    k = math.log(2.0) / max(half_life, 0.25)
    by_inst: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for v in views:
        if v.score is None:
            continue
        age = max(0.0, (cutoff - v.available_at).total_seconds() / 86400.0)
        by_inst[v.institution].append((v.score, math.exp(-k * age)))
    if not by_inst:
        return None, 0
    num, den = 0.0, 0.0
    for inst, rows in by_inst.items():
        ws = sum(w for _, w in rows)
        sc = sum(s * w for s, w in rows) / ws
        rw = (0.5 if inst == "未知机构" else 1.0) * max(w for _, w in rows)
        num += sc * rw
        den += rw
    return (num / den if den > 0 else None), len(by_inst)


def build_subjective_v3_panel(
    df_mkt: pd.DataFrame,
    views_by_sym: dict[str, list[RichView]],
    spread_votes: list[SpreadLegVote],
    sym_to_prod: dict[str, tuple[str, str]],
    *,
    start_day: str = "2026-08-24",
    end_day: str = "2026-11-30",
) -> pd.DataFrame:
    """Compute v3 deep subjective factors (S01-S16) + core v1/v2 references strictly PIT."""
    days = sorted(d for d in df_mkt["trading_day"].unique() if "2026-08-10" <= d <= end_day)
    day_idx = {d: i for i, d in enumerate(days)}
    prev_day_map = {days[i]: days[i - 1] for i in range(1, len(days))}

    # Market lookup for causal skill tracking (S06) and forward returns
    mkt_ret_map: dict[tuple[str, str], float] = {}
    mkt_vol_map: dict[tuple[str, str], float] = {}
    mkt_fwd: dict[tuple[str, str, int, int], float] = {}

    for sym, g in df_mkt.groupby("symbol", sort=False):
        g = g.sort_values("trading_day")
        ds = g["trading_day"].to_numpy()
        r1 = g["exec_ret_1d"].to_numpy(dtype=float)
        v20 = pd.Series(r1).rolling(20, min_periods=12).std().shift(1).to_numpy(dtype=float)
        one_p = 1.0 + r1
        for i, d in enumerate(ds):
            if math.isfinite(r1[i]):
                mkt_ret_map[(sym, str(d))] = float(r1[i])
            if math.isfinite(v20[i]) and v20[i] > 1e-6:
                mkt_vol_map[(sym, str(d))] = float(v20[i])
            for h in (1, 5, 10):
                if i + h <= len(ds) and np.all(np.isfinite(one_p[i:i + h])):
                    mkt_fwd[(sym, str(d), h, 0)] = float(np.prod(one_p[i:i + h]) - 1.0)
                if i + 1 + h <= len(ds) and np.all(np.isfinite(one_p[i + 1:i + 1 + h])):
                    mkt_fwd[(sym, str(d), h, 1)] = float(np.prod(one_p[i + 1:i + 1 + h]) - 1.0)

    symbols = sorted(sym for sym in sym_to_prod if any((sym, d) in mkt_ret_map for d in days))
    view_times = {s: [v.available_at for v in views_by_sym.get(s, [])] for s in symbols}
    spread_times = [sv.available_at for sv in spread_votes]

    # Causal state trackers
    alpha_20 = 2.0 / 21.0
    b02_state: dict[str, tuple[float | None, int]] = {s: (None, 0) for s in symbols}
    f09_hist: dict[str, list[float]] = defaultdict(list)

    # Strictly causal institution skill tracker for S06:
    # pending_preds: list of (mature_day_idx, institution, sign_pred, symbol, signal_day)
    pending_preds: list[tuple[int, str, float, str, str]] = []
    inst_hits: Counter[str] = Counter()
    inst_trials: Counter[str] = Counter()

    rows_out: list[dict[str, Any]] = []

    for d_i, day in enumerate(days):
        prev_td = prev_day_map.get(day)
        if prev_td is None:
            continue
        cutoff = datetime.combine(date.fromisoformat(prev_td), NIGHT_CUTOFF, LOCAL_TZ)

        # Mature strictly past predictions whose 5d return exited BEFORE `day` (mature_idx < d_i)
        still_pending = []
        for mat_i, inst, pred_sgn, sym_p, sig_d in pending_preds:
            if mat_i < d_i:
                realized = mkt_fwd.get((sym_p, sig_d, 5, 0))
                if realized is not None and abs(realized) > 1e-6:
                    inst_trials[inst] += 1
                    if pred_sgn * realized > 0:
                        inst_hits[inst] += 1
            else:
                still_pending.append((mat_i, inst, pred_sgn, sym_p, sig_d))
        pending_preds = still_pending

        # Slice cross-commodity spread leg votes in trailing 10 days [< cutoff]
        sp_hi = bisect_left(spread_times, cutoff)
        sp_lo = bisect_left(spread_times, cutoff - timedelta(days=10), 0, sp_hi)
        leg_votes_by_sym: dict[str, list[float]] = defaultdict(list)
        k_sp = math.log(2.0) / 5.0
        for sv in spread_votes[sp_lo:sp_hi]:
            w = math.exp(-k_sp * max(0.0, (cutoff - sv.available_at).total_seconds() / 86400.0))
            leg_votes_by_sym[sv.long_sym].append(w)
            leg_votes_by_sym[sv.short_sym].append(-w)

        w1_start = cutoff - timedelta(days=2)
        w3_start = cutoff - timedelta(days=3)
        w5_start = cutoff - timedelta(days=5)
        w20_start = cutoff - timedelta(days=20)
        w26_start = cutoff - timedelta(days=26)

        day_recs: list[dict[str, Any]] = []
        for sym in symbols:
            v_list = views_by_sym.get(sym, [])
            vt = view_times[sym]
            hi = bisect_left(vt, cutoff)
            lo1 = bisect_left(vt, w1_start, 0, hi)
            lo3 = bisect_left(vt, w3_start, 0, hi)
            lo5 = bisect_left(vt, w5_start, 0, hi)
            lo20 = bisect_left(vt, w20_start, 0, hi)
            lo26 = bisect_left(vt, w26_start, 0, hi)

            v1 = v_list[lo1:hi]
            v3 = v_list[lo3:hi]
            v5 = v_list[lo5:hi]
            v20 = v_list[lo20:hi]
            v_prior = v_list[lo26:lo5]  # strictly prior [t-26d, t-5d) for same-institution revision!

            # --- Core References (B01, B02, F13a, F14b, F07, F09z, F12) ---
            conc5 = [v for v in v5 if v.stance_type in ("price_outlook", "trading_strategy")]
            b01, _ = _inst_weighted_mean(conc5, cutoff, 3.0)
            conc1 = [v for v in v1 if v.stance_type in ("price_outlook", "trading_strategy")]
            c1, _ = _inst_weighted_mean(conc1, cutoff, 1.0)
            pe, pc = b02_state[sym]
            if c1 is not None:
                pe = c1 if pe is None else (alpha_20 * c1 + (1.0 - alpha_20) * pe)
                pc += 1
                b02_state[sym] = (pe, pc)
            b02 = pe if (pe is not None and pc >= 3) else math.nan

            # Record daily institution predictions into causal skill tracker (S06)
            if conc1:
                by_i1: dict[str, list[float]] = defaultdict(list)
                for v in conc1:
                    if v.score is not None and v.institution != "未知机构":
                        by_i1[v.institution].append(v.score)
                for inst, scs in by_i1.items():
                    mu_i = sum(scs) / len(scs)
                    if abs(mu_i) >= 0.25:
                        pending_preds.append((d_i + 5, inst, 1.0 if mu_i > 0 else -1.0, sym, day))

            # F07 SDI & F09z
            p_vals = []
            for slot in ("supply", "demand", "inventory"):
                pv, _ = _inst_weighted_mean([v for v in v5 if v.topic_slot == slot and v.stance_type != "risk_watch"], cutoff, 3.0)
                if pv is not None:
                    p_vals.append(pv)
            f07 = (sum(p_vals) / len(p_vals)) if len(p_vals) >= 2 else None
            f09 = (f07 - b01) if (f07 is not None and b01 is not None) else None
            if f09 is not None:
                f09_hist[sym].append(f09)
            f09z = math.nan
            if f09 is not None and len(f09_hist[sym]) >= 6:
                win = f09_hist[sym][-20:]
                mu_w = sum(win) / len(win)
                sd_w = math.sqrt(sum((x - mu_w) ** 2 for x in win) / (len(win) - 1))
                if sd_w > 1e-8:
                    f09z = max(-3.0, min(3.0, (f09 - mu_w) / sd_w))

            kc = [v for v in v5 if v.conviction in ("strong", "moderate", "hedged")]
            f13a = (sum(1 for v in kc if v.conviction == "hedged") / len(kc)) if len(kc) >= 3 else math.nan
            f14b = (sum(1 for v in v5 if v.stance_type == "risk_watch") / len(v5)) if len(v5) >= 5 else math.nan
            acts = [v for v in v5 if v.strategy_action in ("long", "short", "wait_and_see", "range_trade")]
            f12 = ((sum(1 for v in acts if v.strategy_action == "long") - sum(1 for v in acts if v.strategy_action == "short")) / len(acts)) if len(acts) >= 2 else math.nan

            if day < start_day:
                continue

            # === NEW DEEP SUBJECTIVE FACTORS S01 - S16 ===
            # S01 & S02: Specialist reports vs Multi-product morning briefs
            spec_v = [v for v in v5 if v.is_specialist and v.stance_type != "risk_watch"]
            brief_v = [v for v in v5 if (not v.is_specialist) and v.stance_type != "risk_watch"]
            s_spec, _ = _inst_weighted_mean(spec_v, cutoff, 3.0)
            s_brief, _ = _inst_weighted_mean(brief_v, cutoff, 3.0)
            s02 = s_spec if s_spec is not None else math.nan
            s01 = (s_spec - s_brief) if (s_spec is not None and s_brief is not None) else math.nan

            # S03, S04, S05: Strictly Same-Institution Revision & Conviction Shift
            cur_inst_sc: dict[str, list[float]] = defaultdict(list)
            cur_inst_cv: dict[str, list[float]] = defaultdict(list)
            for v in v5:
                if v.institution == "未知机构" or v.stance_type == "risk_watch":
                    continue
                if v.score is not None:
                    cur_inst_sc[v.institution].append(v.score)
                cn = _conv_num(v.conviction)
                if cn is not None:
                    cur_inst_cv[v.institution].append(cn)

            prior_inst_sc: dict[str, list[float]] = defaultdict(list)
            prior_inst_cv: dict[str, list[float]] = defaultdict(list)
            for v in v_prior:
                if v.institution == "未知机构" or v.stance_type == "risk_watch":
                    continue
                if v.score is not None:
                    prior_inst_sc[v.institution].append(v.score)
                cn = _conv_num(v.conviction)
                if cn is not None:
                    prior_inst_cv[v.institution].append(cn)

            revs = []
            for inst, scs in cur_inst_sc.items():
                if inst in prior_inst_sc:
                    revs.append((sum(scs) / len(scs)) - (sum(prior_inst_sc[inst]) / len(prior_inst_sc[inst])))
            s03 = (sum(revs) / len(revs)) if len(revs) >= 2 else math.nan
            s04 = (
                (sum(1 for r in revs if r >= 0.30) - sum(1 for r in revs if r <= -0.30)) / len(revs)
            ) if len(revs) >= 2 else math.nan

            cv_shifts = []
            for inst, cvs in cur_inst_cv.items():
                if inst in prior_inst_cv:
                    cv_shifts.append((sum(cvs) / len(cvs)) - (sum(prior_inst_cv[inst]) / len(prior_inst_cv[inst])))
            s05 = (sum(cv_shifts) / len(cv_shifts)) if len(cv_shifts) >= 2 else math.nan

            # S06: Causal Skill-Weighted Institution Score (empirical Bayes shrinkage towards 0.5)
            sk_num, sk_den = 0.0, 0.0
            for inst, scs in cur_inst_sc.items():
                tr_n = inst_trials[inst]
                hit_n = inst_hits[inst]
                # Empirical Bayes hit rate shrunk towards 0.5 with prior strength 20
                eb_hit = (hit_n + 10.0) / (tr_n + 20.0)
                # Weight proportional to skill edge (positive weight above 0.35, clipped)
                w_sk = max(0.1, eb_hit - 0.30)
                sk_num += (sum(scs) / len(scs)) * w_sk
                sk_den += w_sk
            s06 = (sk_num / sk_den) if sk_den > 0 and len(cur_inst_sc) >= 2 else math.nan

            # S07: Cross-Commodity Spread Leg Net Vote
            lv = leg_votes_by_sym.get(sym, [])
            s07 = (sum(lv) / sum(abs(x) for x in lv)) if len(lv) >= 2 else math.nan

            # S08 & S09: Explicit Valuation Level & Valuation x Direction Asymmetry
            plev_v = [v for v in v5 if v.price_level in ("high", "low", "middle")]
            if len(plev_v) >= 2:
                lv_sc = [1.0 if v.price_level == "low" else (-1.0 if v.price_level == "high" else 0.0) for v in plev_v]
                s08 = sum(lv_sc) / len(lv_sc)
                vx_vals = []
                for v in plev_v:
                    pl, imp = v.price_level, v.price_implication
                    if pl == "low" and imp == "bullish":
                        vx_vals.append(1.5)
                    elif pl == "high" and imp == "bearish":
                        vx_vals.append(-1.5)
                    elif pl == "high" and imp == "bullish":
                        vx_vals.append(-0.4)  # late-cycle chasing warning
                    elif pl == "low" and imp == "bearish":
                        vx_vals.append(0.2)   # oversold/capitulation
                    elif pl == "middle" and imp == "bullish":
                        vx_vals.append(0.8)
                    elif pl == "middle" and imp == "bearish":
                        vx_vals.append(-0.8)
                s09 = (sum(vx_vals) / len(vx_vals)) if vx_vals else math.nan
            else:
                s08, s09 = math.nan, math.nan

            # S10: Conditional Fragility Ratio
            s10 = (sum(1 for v in v5 if v.has_condition) / len(v5)) if len(v5) >= 5 else math.nan

            # S11 & S12: Driver Herding Concentration (HHI) & Crowded Consensus Fade
            tag_cnt = Counter(t for v in v5 for t in v.driver_tags)
            tot_tags = sum(tag_cnt.values())
            if tot_tags >= 8:
                s11 = sum((c / tot_tags) ** 2 for c in tag_cnt.values())
            else:
                s11 = math.nan
            s12 = (-s11 * b01) if (math.isfinite(s11) and b01 is not None) else math.nan

            # S13: Narrative Novelty Shock (Signed new driver tags in last 3d not seen in [t-20d, t-3d))
            old_tags = {t for v in v20 if v.available_at < w3_start for t in v.driver_tags}
            nov_scores = []
            for v in v3:
                if v.score is None or v.stance_type == "risk_watch":
                    continue
                if any(t not in old_tags for t in v.driver_tags):
                    nov_scores.append(v.score)
            s13 = (sum(nov_scores) / len(nov_scores)) if len(nov_scores) >= 2 else math.nan

            # S14: Two-Sided Tug-of-War Conflict
            if len(v5) >= 5:
                n_ts = sum(1 for v in v5 if v.price_implication in ("two_sided", "range"))
                n_b = sum(1 for v in v5 if v.price_implication == "bullish")
                n_s = sum(1 for v in v5 if v.price_implication == "bearish")
                bal = (2.0 * min(n_b, n_s) / (n_b + n_s)) if (n_b + n_s) > 0 else 0.0
                s14 = 0.5 * (n_ts / len(v5)) + 0.5 * bal
            else:
                s14 = math.nan

            # S15: Attention Surge x Revision Direction
            reps_3d = len({v.pdf_sha256 for v in v3})
            reps_20d = len({v.pdf_sha256 for v in v20})
            avg_3d = reps_20d * (3.0 / 20.0)
            if reps_20d >= 5 and math.isfinite(s03):
                surge = math.log((reps_3d + 1.0) / (avg_3d + 1.0))
                s15 = surge * s03
            else:
                s15 = math.nan

            # S16: Fundamental Logic minus Actionable Strategy Gap
            s16 = (f07 - f12) if (f07 is not None and math.isfinite(f12)) else math.nan

            pname, sector = sym_to_prod[sym]
            day_recs.append({
                "trading_day": day,
                "symbol": sym,
                "product": pname,
                "sector": sector,
                "exec_ret_1d": mkt_ret_map.get((sym, day), math.nan),
                "vol_20d": mkt_vol_map.get((sym, day), math.nan),
                "fwd_h1_lag0": mkt_fwd.get((sym, day, 1, 0), math.nan),
                "fwd_h5_lag0": mkt_fwd.get((sym, day, 5, 0), math.nan),
                "fwd_h10_lag0": mkt_fwd.get((sym, day, 10, 0), math.nan),
                "fwd_h5_lag1": mkt_fwd.get((sym, day, 5, 1), math.nan),
                # Reference subjective baselines
                "B02_conclusion_ema20": b02,
                "F13a_hedged_caution_ratio": f13a,
                "F14b_risk_crowding_share": f14b,
                "F09z_logic_gap_ts_z": f09z,
                # New S01-S16
                "S01_specialist_vs_brief_gap": s01,
                "S02_specialist_only_score": s02,
                "S03_same_inst_revision_mean": s03,
                "S04_same_inst_revision_breadth": s04,
                "S05_conviction_shift_impulse": s05,
                "S06_causal_skill_weighted_score": s06,
                "S07_spread_leg_net_vote": s07,
                "S08_valuation_level_score": s08,
                "S09_value_x_direction_score": s09,
                "S10_conditional_fragility_ratio": s10,
                "S11_driver_herding_hhi": s11,
                "S12_crowded_consensus_fade": s12,
                "S13_narrative_novelty_signed": s13,
                "S14_two_sided_tug_of_war": s14,
                "S15_attention_surge_signed": s15,
                "S16_logic_minus_strategy_gap": s16,
            })
        rows_out.extend(day_recs)

    return pd.DataFrame(rows_out)


S_FACTOR_META: list[tuple[str, str, int]] = [
    ("B02_conclusion_ema20", "[基线] 原20日结论EMA", 1),
    ("F13a_hedged_caution_ratio", "[v2强基准] 犹疑对冲措辞占比", -1),
    ("F14b_risk_crowding_share", "[v2强基准] 风险提示拥挤占比", -1),
    ("F09z_logic_gap_ts_z", "[v2强基准] 逻辑-结论背离(时序Z)", 1),
    ("S01_specialist_vs_brief_gap", "深度专题 vs 晨会快讯预期差", 1),
    ("S02_specialist_only_score", "纯单品种深度研报得分", 1),
    ("S03_same_inst_revision_mean", "同机构同品种观点修正均值", 1),
    ("S04_same_inst_revision_breadth", "同机构净调级广度(ERR)", 1),
    ("S05_conviction_shift_impulse", "同机构确信度升级/软化脉冲", 1),
    ("S06_causal_skill_weighted_score", "因果机构历史胜率加权得分", 1),
    ("S07_spread_leg_net_vote", "跨品种套利多空腿净投票", 1),
    ("S08_valuation_level_score", "分析师显式估值高低分(低=+1)", 1),
    ("S09_value_x_direction_score", "估值位置×多空方向非对称分", 1),
    ("S10_conditional_fragility_ratio", "条件前提句占比(逻辑脆弱度)", -1),
    ("S11_driver_herding_hhi", "驱动标签叙事拥挤度(HHI)", -1),
    ("S12_crowded_consensus_fade", "叙事拥挤×共识反转预警", 1),
    ("S13_narrative_novelty_signed", "新驱动催化剂涌现冲击", 1),
    ("S14_two_sided_tug_of_war", "多空论证拉锯撕裂度", -1),
    ("S15_attention_surge_signed", "研报热度突增×修正方向", 1),
    ("S16_logic_minus_strategy_gap", "供需逻辑与策略实操脱节度", 1),
]


def _eval_v3_factor(df: pd.DataFrame, key: str, title: str, hyp: int) -> dict[str, Any]:
    cov = float(df[key].notna().mean())
    controls = ["B02_conclusion_ema20", "F13a_hedged_caution_ratio", "F14b_risk_crowding_share"]

    def _ics(ret_col: str, *, sn: bool = False) -> list[tuple[str, float]]:
        out = []
        sub = df[["trading_day", "sector", key, ret_col]].dropna()
        for day, g in sub.groupby("trading_day", sort=True):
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
                out.append((str(day), ic))
        return out

    ic1 = _ics("fwd_h1_lag0")
    ic5 = _ics("fwd_h5_lag0")
    ic10 = _ics("fwd_h10_lag0")
    sn5 = _ics("fwd_h5_lag0", sn=True)
    l1 = _ics("fwd_h5_lag1")

    def _sum(pairs: list[tuple[str, float]], h: int) -> dict[str, Any]:
        vals = [v for _, v in pairs]
        if len(vals) < 10:
            return {"n_days": len(vals), "mean_ic": None, "nw_t": None}
        return {"n_days": len(vals), "mean_ic": round(float(np.mean(vals)), 4), "nw_t": round(float(newey_west_tstat(vals, lag=h) or 0.0), 2)}

    pa = _sum([(d, v) for d, v in ic5 if d < PERIOD_SPLIT], 5)
    pb = _sum([(d, v) for d, v in ic5 if d >= PERIOD_SPLIT], 5)

    # Incremental residual IC controlling for [B02, F13a, F14b]!
    resid_vals = []
    if key not in controls:
        sub_r = df[["trading_day", key, *controls, "fwd_h5_lag0"]].dropna()
        for _, g in sub_r.groupby("trading_day", sort=True):
            if len(g) < 12:
                continue
            yz = _rank_z(g[key].to_numpy(dtype=float))
            X = np.column_stack([np.ones(len(g))] + [_rank_z(g[c].to_numpy(dtype=float)) for c in controls])
            coef, *_ = np.linalg.lstsq(X, yz, rcond=None)
            res = yz - X @ coef
            if np.std(res) > 1e-8:
                ric = spearman_ic(res, g["fwd_h5_lag0"].to_numpy(dtype=float))
                if ric is not None:
                    resid_vals.append(ric)
    resid_sum = {
        "n_days": len(resid_vals),
        "mean_ic": round(float(np.mean(resid_vals)), 4) if len(resid_vals) >= 10 else None,
        "nw_t": round(float(newey_west_tstat(resid_vals, lag=5) or 0.0), 2) if len(resid_vals) >= 10 else None,
    }

    # Per-product time-series positive ratio
    ts_ics = []
    for _, g in df[["symbol", key, "fwd_h5_lag0"]].dropna().groupby("symbol", sort=False):
        if len(g) >= 15:
            ic = spearman_ic(g[key].to_numpy(), g["fwd_h5_lag0"].to_numpy())
            if ic is not None:
                ts_ics.append(ic)

    # Tail crash rate Q1 vs Q5 (-1.5 sigma)
    tsub = df[["trading_day", key, "fwd_h5_lag0", "vol_20d"]].dropna()
    q1c, q5c, q1n, q5n = 0, 0, 0, 0
    for _, g in tsub.groupby("trading_day", sort=False):
        if len(g) < 15:
            continue
        v = g[key].to_numpy(dtype=float)
        zr = g["fwd_h5_lag0"].to_numpy(dtype=float) / (np.maximum(g["vol_20d"].to_numpy(dtype=float), 0.004) * math.sqrt(5.0))
        lo, hi = np.quantile(v, [0.20, 0.80])
        m1, m5 = v <= lo, v >= hi
        q1c += int(np.sum(zr[m1] < -1.5)); q1n += int(np.sum(m1))
        q5c += int(np.sum(zr[m5] < -1.5)); q5n += int(np.sum(m5))
    t_sp = round(q1c / q1n - q5c / q5n, 4) if (q1n >= 40 and q5n >= 40) else None

    return {
        "key": key, "title": title, "hyp": hyp, "coverage": round(cov, 4),
        "h1": _sum(ic1, 1), "h5": _sum(ic5, 5), "h10": _sum(ic10, 10),
        "sn5": _sum(sn5, 5), "lag1_h5": _sum(l1, 5), "resid_vs_v2": resid_sum,
        "period_A": pa, "period_B": pb,
        "ts_pos_ratio": round(sum(1 for x in ts_ics if x > 0) / len(ts_ics), 4) if ts_ics else None,
        "ts_median_ic": round(float(np.median(ts_ics)), 4) if ts_ics else None,
        "tail_q1_minus_q5": t_sp,
    }


def _sim_pure_subjective_ls(
    df: pd.DataFrame,
    terms: list[tuple[str, float]],
    *,
    sector_neutral: bool = False,
    horizon: int = 5,
    lag: int = 0,
) -> dict[str, Any]:
    days = sorted(df["trading_day"].unique().tolist())
    by_day = {d: g for d, g in df.groupby("trading_day", sort=True)}

    ref_ret = {}
    for d in days:
        sub = by_day[d][["exec_ret_1d", "vol_20d"]].dropna()
        if len(sub) >= 10:
            w = 1.0 / np.maximum(sub["vol_20d"].to_numpy(dtype=float), 0.004)
            ref_ret[d] = float(np.sum(w * sub["exec_ret_1d"].to_numpy(dtype=float)) / np.sum(w))

    target_w: dict[str, dict[str, float]] = {}
    for d in days:
        g = by_day[d]
        syms = g["symbol"].to_numpy()
        secs = g["sector"].to_numpy()
        vols = np.maximum(np.nan_to_num(g["vol_20d"].to_numpy(dtype=float), nan=0.015), 0.004)
        snum, sden = np.zeros(len(g)), np.zeros(len(g))
        for fk, w in terms:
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
            snum[ok] += w * rz[ok]
            sden[ok] += abs(w)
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

    def _s(rows: list[dict[str, Any]], bps: float = 10.0) -> dict[str, Any]:
        if len(rows) < 8:
            return {"n_days": len(rows)}
        nr = [r["gross"] - r["turn"] * (bps / 10000.0) for r in rows]
        a = np.asarray(nr)
        ann = float(np.mean(a) * 252.0)
        vol = float(np.std(a, ddof=1) * math.sqrt(252.0))
        nr20 = [r["gross"] - r["turn"] * 0.002 for r in rows]
        a20 = np.asarray(nr20)
        v20 = float(np.std(a20, ddof=1) * math.sqrt(252.0))
        x = np.array([r["ref"] for r in rows])
        beta = float(np.cov(x, a, ddof=1)[0, 1] / np.var(x, ddof=1)) if np.var(x, ddof=1) > 1e-14 else 0.0
        return {
            "n_days": len(rows),
            "cum_10bp": round(float(math.prod(1.0 + v for v in nr) - 1.0), 4),
            "ann_10bp": round(ann, 4),
            "sharpe_10bp": round(ann / vol, 2) if vol > 1e-12 else None,
            "sharpe_20bp": round(float(np.mean(a20) * 252.0) / v20, 2) if v20 > 1e-12 else None,
            "mdd_10bp": round(_max_drawdown(nr), 4),
            "beta_mkt": round(beta, 2),
            "turn": round(float(np.mean([r["turn"] for r in rows])), 4),
            "long_rel": round(float(sum(r["ll"] - r["le"] * r["ref"] for r in rows)), 4),
            "short_rel": round(float(sum(r["sl"] + r["se"] * r["ref"] for r in rows)), 4),
        }

    return {
        "full": _s(recs),
        "period_A": _s([r for r in recs if r["day"] < PERIOD_SPLIT]),
        "period_B": _s([r for r in recs if r["day"] >= PERIOD_SPLIT]),
    }


def _fmt(v: Any, d: int = 4, pct: bool = False) -> str:
    if v is None:
        return "—"
    return f"{float(v)*100:+.{d}f}%" if pct else f"{float(v):+.{d}f}"


def _fp(v: Any, d: int = 2) -> str:
    return "—" if v is None else f"{float(v):.{d}f}"


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    print("[1/4] Loading TRUE 14:59-to-14:59 market panel from NVMe parquet...")
    df_mkt = pd.read_parquet(CACHE_PARQUET_PATH)
    df_mkt = df_mkt[(df_mkt["trading_day"] >= "2026-07-01") & (df_mkt["trading_day"] <= "2026-11-30")].copy()
    valid_syms = set(df_mkt["symbol"].unique())
    prod_to_sym, sym_to_prod = build_commodity_product_map(valid_syms)

    print("[2/4] Loading full extracted subjective corpus (569k+ views, including spread legs, levels, tags, conditions)...")
    views_by_sym, spread_votes = load_rich_subjective_corpus(prod_to_sym, set(sym_to_prod.keys()))
    tot_v = sum(len(v) for v in views_by_sym.values())
    print(f"      Loaded {tot_v:,} commodity views across {len(views_by_sym)} symbols + {len(spread_votes):,} cross-commodity spread leg votes.")

    print("[3/4] Building strict PIT v3 deep subjective panel (2026-08-24..2026-11-30)...")
    df = build_subjective_v3_panel(df_mkt, views_by_sym, spread_votes, sym_to_prod, start_day="2026-08-24", end_day="2026-11-30")
    n_days = df["trading_day"].nunique()
    print(f"      Built {len(df)} rows across {n_days} trading days & {df['symbol'].nunique()} commodities.")

    print("[4/4] Running incremental ablation (vs B02 + F13a + F14b) & Pure-Subjective Standalone Absolute-Return Backtest...")
    factor_evals = [_eval_v3_factor(df, k, t, h) for k, t, h in S_FACTOR_META]

    # Standalone PURE-SUBJECTIVE portfolios (ZERO market/options data!)
    port_specs = {
        "Base_B02_Only": ("基线：原 B02 共识多空", [("B02_conclusion_ema20", 1.0)], False),
        "V2_Subj_CautionRisk": ("v2 主观基准：犹疑+风险拥挤 (-F13a-F14b)", [("F13a_hedged_caution_ratio", -0.5), ("F14b_risk_crowding_share", -0.5)], False),
        "V3_Revision_Only": ("v3 新主观：同机构修正+确信度脉冲 (S03+S04+S05)", [("S03_same_inst_revision_mean", 0.4), ("S04_same_inst_revision_breadth", 0.3), ("S05_conviction_shift_impulse", 0.3)], False),
        "V3_Topology_Only": ("v3 新主观：语用脆弱+叙事拥挤+拉锯 (-S10-S11+S12-S14)", [("S10_conditional_fragility_ratio", -0.35), ("S11_driver_herding_hhi", -0.25), ("S12_crowded_consensus_fade", 0.20), ("S14_two_sided_tug_of_war", -0.20)], False),
        "V3_Valuation_Spread": ("v3 新主观：估值位置+跨品种套利腿 (S07+S08+S09)", [("S07_spread_leg_net_vote", 0.35), ("S08_valuation_level_score", 0.35), ("S09_value_x_direction_score", 0.30)], False),
        "V3_Full_PureSubjective_MN": (
            "v3 全纯主观综合（市场中性，零行情/期权输入）",
            [
                ("F13a_hedged_caution_ratio", -0.18),
                ("F14b_risk_crowding_share", -0.15),
                ("F09z_logic_gap_ts_z", 0.12),
                ("S01_specialist_vs_brief_gap", 0.10),
                ("S03_same_inst_revision_mean", 0.10),
                ("S08_valuation_level_score", 0.10),
                ("S10_conditional_fragility_ratio", -0.15),
                ("S13_narrative_novelty_signed", 0.10),
            ],
            False,
        ),
        "V3_Full_PureSubjective_SN": (
            "v3 全纯主观综合（严格板块中性，市场β=0 & 板块β=0）",
            [
                ("F13a_hedged_caution_ratio", -0.18),
                ("F14b_risk_crowding_share", -0.15),
                ("F09z_logic_gap_ts_z", 0.12),
                ("S01_specialist_vs_brief_gap", 0.10),
                ("S03_same_inst_revision_mean", 0.10),
                ("S08_valuation_level_score", 0.10),
                ("S10_conditional_fragility_ratio", -0.15),
                ("S13_narrative_novelty_signed", 0.10),
            ],
            True,
        ),
    }

    port_out: dict[str, Any] = {"lag0": {}, "lag1": {}}
    for lag in (0, 1):
        for pk, (lbl, terms, sn) in port_specs.items():
            res = _sim_pure_subjective_ls(df, terms, sector_neutral=sn, horizon=5, lag=lag)
            res["label"] = lbl
            port_out[f"lag{lag}"][pk] = res

    (OUT_DIR / "results_subjective_v3.json").write_text(
        json.dumps({"n_days": int(n_days), "n_views": tot_v, "n_spread_votes": len(spread_votes), "factors": factor_evals, "portfolios": port_out}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    lines = [
        "# 主观基本面因子深度再量化 Harness v3 实证报告（S01–S16）",
        "",
        f"- **评估区间**：`2026-08-24` — `2026-11-30`（共 **{n_days}** 个交易日，**{df['symbol'].nunique()}** 个单品种商品期货，消费 **{tot_v:,}** 条已提取主观观点 + **{len(spread_votes):,}** 条跨品种套利多空腿）",
        "- **执行口径**：严格 PIT（`< T-1 20:55`）+ 真实可执行 **14:59-to-14:59 同合约收益**（0 结算价泄漏），聚焦**纯主观独立绝对收益**与相对 v2 主观强基准 `[B02, F13a, F14b]` 的**正交残差增量**。",
        "",
        "## 一、16 个新深度主观因子（S01–S16）vs 基线与 v2 主观强基准（h = 5，lag = 0）",
        "",
        "| 因子 Key | 中文名 | 覆盖率 | h=1 IC | h=5 IC (NW-t) | h=10 IC | 板块中性 IC | lag=1 IC | 剔除[B02+F13a+F14b]残差IC (NW-t) | Period A / B | 时序正占比 | 尾部隔离 |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    base_rows = [r for r in factor_evals if not r["key"].startswith("S")]
    new_rows = sorted([r for r in factor_evals if r["key"].startswith("S")], key=lambda r: -(abs(r["h5"]["mean_ic"]) if r["h5"]["mean_ic"] is not None else -1))
    for r in base_rows + new_rows:
        lines.append(
            f"| `{r['key']}` | {r['title']} | {r['coverage']:.1%} "
            f"| {_fmt(r['h1']['mean_ic'])} | **{_fmt(r['h5']['mean_ic'])}** ({_fp(r['h5']['nw_t'])}) "
            f"| {_fmt(r['h10']['mean_ic'])} | {_fmt(r['sn5']['mean_ic'])} | {_fmt(r['lag1_h5']['mean_ic'])} "
            f"| **{_fmt(r['resid_vs_v2']['mean_ic'])}** ({_fp(r['resid_vs_v2']['nw_t'])}) "
            f"| {_fmt(r['period_A']['mean_ic'], 2)} / {_fmt(r['period_B']['mean_ic'], 2)} "
            f"| {_fmt(r['ts_pos_ratio'], 1, pct=True)} | {_fmt(r['tail_q1_minus_q5'], 1, pct=True)} |"
        )

    lines.extend([
        "",
        "## 二、纯主观独立绝对收益组合（零行情/期权输入，总名义敞口 = 1.0，扣双边 10bp）",
        "",
        "### 2.1 主口径 `lag = 0`（5 日分仓，真实 14:59 收盘收益）",
        "",
        "| 纯主观独立组合 | 累计净收益 | 年化净收益 | 年化夏普 (20bp) | 最大回撤 | Period A / B | β_市场 | 多/空相对α | 日换手 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ])
    for pk, res in port_out["lag0"].items():
        f, pa, pb = res["full"], res["period_A"], res["period_B"]
        lines.append(
            f"| `{pk}` ({res['label']}) | {_fmt(f.get('cum_10bp'), 2, pct=True)} | {_fmt(f.get('ann_10bp'), 1, pct=True)} "
            f"| **{_fp(f.get('sharpe_10bp'))}** ({_fp(f.get('sharpe_20bp'))}) | {_fmt(f.get('mdd_10bp'), 2, pct=True)} "
            f"| {_fmt(pa.get('cum_10bp'), 2, pct=True)} / {_fmt(pb.get('cum_10bp'), 2, pct=True)} "
            f"| {_fmt(f.get('beta_mkt'), 2)} | {_fmt(f.get('long_rel'), 2, pct=True)} / {_fmt(f.get('short_rel'), 2, pct=True)} "
            f"| {_fmt(f.get('turn'), 1, pct=True)} |"
        )

    lines.extend([
        "",
        "### 2.2 保守延迟对照 `lag = 1`（次日 14:59 建仓）",
        "",
        "| 纯主观独立组合 | 累计净收益 | 年化净收益 | 年化夏普 (20bp) | 最大回撤 | Period A / B | β_市场 | 日换手 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ])
    for pk, res in port_out["lag1"].items():
        f, pa, pb = res["full"], res["period_A"], res["period_B"]
        lines.append(
            f"| `{pk}` ({res['label']}) | {_fmt(f.get('cum_10bp'), 2, pct=True)} | {_fmt(f.get('ann_10bp'), 1, pct=True)} "
            f"| **{_fp(f.get('sharpe_10bp'))}** ({_fp(f.get('sharpe_20bp'))}) | {_fmt(f.get('mdd_10bp'), 2, pct=True)} "
            f"| {_fmt(pa.get('cum_10bp'), 2, pct=True)} / {_fmt(pb.get('cum_10bp'), 2, pct=True)} "
            f"| {_fmt(f.get('beta_mkt'), 2)} | {_fmt(f.get('turn'), 1, pct=True)} |"
        )
    lines.append("")
    (OUT_DIR / "RESULTS.md").write_text("\n".join(lines), encoding="utf-8")
    print("Done! Subjective v3 report written to:", OUT_DIR / "RESULTS.md")


if __name__ == "__main__":
    main()
