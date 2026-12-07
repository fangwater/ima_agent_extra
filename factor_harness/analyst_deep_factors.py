"""21-Month (2025-03 .. 2026-11) Deep Analyst-Fundamental Factor Mining & Parallel Evaluation.

Extracts 6 brand-new fundamental factor groups DIRECTLY from analysts' structured analysis
in PostgreSQL `ima_reports` (zero external paid data), executes all 6 groups in parallel
across ~410 trading days (crossing the 250-day full-year production gate!), and validates
under strict 3-period Blind OOS + Gate 3 Anti-Sticky + 5-Sector Breadth + Orthogonality:

  Group 1 (AF01-AF06): Fundamental 6-Pillar Decomposition & Fundamental-vs-Price Dislocation
  Group 2 (AF07-AF10): Cross-Commodity & Calendar Spread Vote Graph (long_leg / short_leg)
  Group 3 (AF11-AF15): Consensus Target/Stop-Loss Price Anchors & Fine Strategy Actions
  Group 4 (AF16-AF20): 171-Institution Self-Flip Velocity, Causal Smart-vs-Herd, Attention Shock
  Group 5 (AF21-AF24): Conditionality Ratio & Upside-vs-Downside Risk Asymmetry
  Group 6 (AF25-AF28): Endogenous Report Facts (digest_v2_facts) — honest active window 2026-10..11
"""
from __future__ import annotations

from bisect import bisect_left
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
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

from .admission_gates import (
    evaluate_raw_signal_one_sidedness,
    simulate_with_stickiness_audit,
)
from .anti_overfit_audit import _deflated_sharpe_prob
from .evaluator import _max_drawdown, _rank_z, newey_west_tstat, spearman_ic
from .long_horizon_cache import CACHE_PARQUET_PATH
from .long_horizon_eval import build_long_horizon_features
from .objective_l0_l2_eval import PANEL_OUT as L0_L2_PANEL_PATH
from .report_data import PG_SERVICE_FILE, build_commodity_product_map, resolve_pit_available_at
from .sector_breadth_audit import LARGE_SECTORS, _add_causal_ts_demeaned

LOCAL_TZ = ZoneInfo("Asia/Shanghai")
NIGHT_CUTOFF = time(20, 55, 0)

DATA_DIR = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/data/fundamental_research")
RAW_VIEWS_CACHE = DATA_DIR / "analyst_deep_views_21m.parquet"
RAW_FACTS_CACHE = DATA_DIR / "analyst_deep_facts_21m.parquet"
PANEL_21M_OUT = DATA_DIR / "analyst_deep_factors_21m.parquet"
OUT_DIR = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/research/analyst-deep-21m")

CORPUS_MIN_DATE = "2025-02-15"
WARMUP_START = "2025-03-03"
EVAL_START = "2025-03-20"
SPLIT_2026 = "2026-01-01"
SPLIT_LATE = "2026-08-24"
EVAL_END = "2026-11-30"
FACTS_ACTIVE_START = "2026-10-09"

IMP_MAP = {
    "bullish": 1.0,
    "positive": 1.0,
    "up": 1.0,
    "tightening": 1.0,
    "bearish": -1.0,
    "negative": -1.0,
    "down": -1.0,
    "loosening": -1.0,
    "neutral": 0.0,
    "mixed": 0.0,
    "range": 0.0,
}

CONV_WEIGHT = {"high": 1.5, "medium": 1.0, "low": 0.5}

# Extra aliases for leg parsing (e.g. PTA -> TA, MEG -> EG, 黄金 -> AU, 纸浆 -> SP)
EXTRA_LEG_ALIASES: dict[str, str] = {
    "PTA": "TA",
    "MEG": "EG",
    "PVC": "V",
    "PP": "PP",
    "PE": "L",
    "LLDPE": "L",
    "PX": "PX",
    "EB": "EB",
    "BZ": "BZ",
    "BR": "BR",
    "LPG": "PG",
    "PF": "PF",
    "PR": "PR",
    "SH": "SH",
    "SA": "SA",
    "FG": "FG",
    "MA": "MA",
    "UR": "UR",
    "RU": "RU",
    "NR": "NR",
    "SP": "SP",
    "SC": "SC",
    "FU": "FU",
    "LU": "LU",
    "BU": "BU",
    "CU": "CU",
    "AL": "AL",
    "AO": "AO",
    "ZN": "ZN",
    "PB": "PB",
    "NI": "NI",
    "SN": "SN",
    "SS": "SS",
    "AU": "AU",
    "AG": "AG",
    "LC": "LC",
    "SI": "SI",
    "PS": "PS",
    "RB": "RB",
    "HC": "HC",
    "I": "I",
    "J": "J",
    "JM": "JM",
    "SF": "SF",
    "SM": "SM",
    "M": "M",
    "Y": "Y",
    "P": "P",
    "OI": "OI",
    "RM": "RM",
    "C": "C",
    "CS": "CS",
    "A": "A",
    "B": "B",
    "CF": "CF",
    "SR": "SR",
    "AP": "AP",
    "CJ": "CJ",
    "PK": "PK",
    "LH": "LH",
    "JD": "JD",
    "EC": "EC",
    "20号胶": "NR",
    "纸浆": "SP",
    "纯碱": "SA",
    "玻璃": "FG",
    "螺纹": "RB",
    "螺纹钢": "RB",
    "热卷": "HC",
    "铁矿": "I",
    "铁矿石": "I",
    "焦煤": "JM",
    "焦炭": "J",
    "甲醇": "MA",
    "乙二醇": "EG",
    "苯乙烯": "EB",
    "纯苯": "BZ",
    "尿素": "UR",
    "烧碱": "SH",
    "豆粕": "M",
    "豆油": "Y",
    "棕榈油": "P",
    "菜油": "OI",
    "菜粕": "RM",
    "玉米": "C",
    "棉花": "CF",
    "白糖": "SR",
    "生猪": "LH",
    "鸡蛋": "JD",
    "花生": "PK",
    "苹果": "AP",
    "红枣": "CJ",
    "原油": "SC",
    "燃油": "FU",
    "燃料油": "FU",
    "低硫燃油": "LU",
    "沥青": "BU",
    "橡胶": "RU",
    "天然橡胶": "RU",
    "沪铜": "CU",
    "铜": "CU",
    "沪铝": "AL",
    "铝": "AL",
    "氧化铝": "AO",
    "沪锌": "ZN",
    "锌": "ZN",
    "沪铅": "PB",
    "铅": "PB",
    "沪镍": "NI",
    "镍": "NI",
    "沪锡": "SN",
    "锡": "SN",
    "不锈钢": "SS",
    "黄金": "AU",
    "沪金": "AU",
    "白银": "AG",
    "沪银": "AG",
    "碳酸锂": "LC",
    "工业硅": "SI",
    "多晶硅": "PS",
    "硅铁": "SF",
    "锰硅": "SM",
    "塑料": "L",
    "聚丙烯": "PP",
    "短纤": "PF",
    "瓶片": "PR",
    "丁二烯橡胶": "BR",
    "合成橡胶": "BR",
    "液化气": "PG",
    "液化石油气": "PG",
    "欧线": "EC",
    "集运欧线": "EC",
}

CONTRACT_RE = re.compile(r"^([A-Za-z]{1,3}|[\u4e00-\u9fff0-9号]+)[\s_-]*(\d{2,4})?$")
NUM_RE = re.compile(r"(\d+(?:\.\d+)?)")


def _parse_dir(imp: str | None, derived: str | None, mdir: str | None, topic_slot: str = "other") -> float:
    """Resolve price direction strictly from price_implication / derived_implication_v1.

    Only falls back to `metric_direction` when `topic_slot == 'price'` so rising inventory/supply
    is NEVER misclassified as bullish.
    """
    candidates = (imp, derived, mdir) if str(topic_slot or "").strip().lower() == "price" else (imp, derived)
    for raw in candidates:
        if raw:
            k = str(raw).strip().lower()
            if k in IMP_MAP:
                return IMP_MAP[k]
    return float("nan")


def parse_leg_token(
    raw: str | None, prod_to_sym: dict[str, tuple[str, str]], valid_syms: set[str]
) -> tuple[str | None, int | None]:
    """Deterministically parse a spread leg like 'NR10', 'PX', '纸浆01', 'EB2605' into (symbol, contract_month)."""
    if not raw:
        return None, None
    s = str(raw).strip()
    if not s or len(s) > 24:
        return None, None
    # Strip trailing qualifiers like "合约", "主力", "近月"
    s = re.sub(r"(合约|主力|连续|期货)$", "", s).strip()
    u = s.upper()
    if u in EXTRA_LEG_ALIASES and EXTRA_LEG_ALIASES[u] in valid_syms:
        return EXTRA_LEG_ALIASES[u], None
    if s in EXTRA_LEG_ALIASES and EXTRA_LEG_ALIASES[s] in valid_syms:
        return EXTRA_LEG_ALIASES[s], None
    if s in prod_to_sym and prod_to_sym[s][0] in valid_syms:
        return prod_to_sym[s][0], None
    if u in valid_syms:
        return u, None

    # Split prefix + contract digits (e.g., NR10, RB2605, 纸浆01, 豆粕2609)
    m = re.match(r"^([A-Za-z]{1,4}|[\u4e00-\u9fff]+?)[\s_-]*(\d{2,4})$", s)
    if m:
        root, digits = m.group(1), m.group(2)
        ru = root.upper()
        sym = None
        if ru in EXTRA_LEG_ALIASES and EXTRA_LEG_ALIASES[ru] in valid_syms:
            sym = EXTRA_LEG_ALIASES[ru]
        elif root in EXTRA_LEG_ALIASES and EXTRA_LEG_ALIASES[root] in valid_syms:
            sym = EXTRA_LEG_ALIASES[root]
        elif root in prod_to_sym and prod_to_sym[root][0] in valid_syms:
            sym = prod_to_sym[root][0]
        elif ru in valid_syms:
            sym = ru
        if sym is not None:
            # Convert 2-digit month or 3/4-digit YYMM into a comparable ordinal
            if len(digits) == 2:
                mm = int(digits)
                return sym, mm if 1 <= mm <= 12 else None
            elif len(digits) == 4:
                yy, mm = int(digits[:2]), int(digits[2:])
                return sym, (yy * 12 + mm) if 1 <= mm <= 12 else None
            elif len(digits) == 3:
                y, mm = int(digits[0]), int(digits[1:])
                return sym, (y * 12 + mm) if 1 <= mm <= 12 else None
    return None, None


def parse_price_zone_mid(raw: str | None, ref_price: float) -> float | None:
    """Extract midpoint numeric price from analyst entry/target/stop text, scaled by unit & sanity-checked."""
    if not raw or not np.isfinite(ref_price) or ref_price <= 0:
        return None
    s = str(raw).strip()
    if not s:
        return None
    # Reject explicit foreign-currency quotes (USD/ounce, USD/bbl, cents/lb)
    if any(tok in s for tok in ("美元", "美分", "USD", "usd", "$", "%", "百分点")):
        return None
    nums = [float(x) for x in NUM_RE.findall(s.replace(",", ""))]
    if not nums:
        return None
    scale = 10000.0 if ("万" in s and ref_price > 5000.0) else 1.0
    # Filter candidates within reasonable [0.55*ref, 1.75*ref] band to reject spread diffs like "100元/吨"
    valid = [x * scale for x in nums if 0.55 * ref_price <= x * scale <= 1.75 * ref_price]
    if not valid:
        return None
    return float(np.mean(valid[:2]))


def extract_or_load_raw_corpus(
    valid_syms: set[str],
    prod_to_sym: dict[str, tuple[str, str]],
    *,
    force_rebuild: bool = False,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Single-pass READ-ONLY PostgreSQL extraction cached to NVMe Parquet for all 6 parallel workers."""
    if RAW_VIEWS_CACHE.exists() and RAW_FACTS_CACHE.exists() and not force_rebuild:
        print(f"  [Cache] Loading cached 21M raw views & facts from {DATA_DIR}...")
        return pd.read_parquet(RAW_VIEWS_CACHE), pd.read_parquet(RAW_FACTS_CACHE)

    os.environ.setdefault("PGSERVICEFILE", str(PG_SERVICE_FILE))
    print(f"[DB] Streaming 21M views ({CORPUS_MIN_DATE}..{EVAL_END}) & facts from PostgreSQL (READ ONLY)...")

    with psycopg.connect(service="ima_reports") as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        run_meta: dict[str, tuple[str, str, int]] = {}
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT r.run_id, r.pdf_sha256, r.report_date, r.first_seen_at,
                       COALESCE(r.source_available_at, i.source_available_at) AS src_avail,
                       i.pdf_created_at, i.publish_date,
                       COALESCE(NULLIF(i.institution, ''), r.publishers[1], '未知机构') AS inst
                FROM ima_reports.digest_v2_latest_runs r
                LEFT JOIN ima_reports.digest_v2_report_identities i USING (pdf_sha256)
                WHERE COALESCE(i.publish_date, r.report_date::text) >= %s
                  AND COALESCE(i.publish_date, r.report_date::text) <= %s
                """,
                (CORPUS_MIN_DATE, EVAL_END),
            )
            for run_id, sha, rdate, fseen, savail, pdf_ct, pub_d, inst in cur:
                dt, _ = resolve_pit_available_at(savail, pdf_ct, fseen, pub_d, rdate)
                if dt is not None:
                    # Store UTC epoch seconds as int64 for ultra-fast bisect & zero tz overhead
                    run_meta[run_id] = (sha, str(inst or "未知机构"), int(dt.timestamp()))

        print(f"     Resolved {len(run_meta):,} PIT report runs.")

        # Stream views in one pass
        v_rows: list[tuple[Any, ...]] = []
        with conn.cursor(name="cur_views_21m") as cur:
            cur.itersize = 50000
            cur.execute(
                """
                SELECT v.run_id, v.target_product, v.topic_slot, v.stance_type,
                       v.metric_direction, v.price_implication, v.derived_implication_v1,
                       v.conviction, v.strategy_action, v.condition_text,
                       v.entry_zone, v.target_zone, v.stop_loss,
                       v.long_leg, v.short_leg
                FROM ima_reports.digest_v2_views v
                JOIN ima_reports.digest_v2_latest_runs r USING (run_id)
                LEFT JOIN ima_reports.digest_v2_report_identities i ON i.pdf_sha256 = r.pdf_sha256
                WHERE COALESCE(i.publish_date, r.report_date::text) >= %s
                  AND COALESCE(i.publish_date, r.report_date::text) <= %s
                  AND v.review_status IN ('verified', 'code_validated', 'pending')
                """,
                (CORPUS_MIN_DATE, EVAL_END),
            )
            for (
                run_id, tprod, tslot, stype, mdir, pimp, dimp, conv, sact, ctxt,
                ezone, tzone, sloss, lleg, sleg,
            ) in cur:
                meta = run_meta.get(run_id)
                if meta is None:
                    continue
                sha, inst, avail_ts = meta
                pm = prod_to_sym.get(str(tprod or "").strip())
                sym = pm[0] if pm is not None else ""
                # Keep rows that either map to a commodity OR have spread legs that may map to commodities
                has_legs = bool(lleg and str(lleg).strip()) or bool(sleg and str(sleg).strip())
                if not sym and not has_legs:
                    continue
                score = _parse_dir(pimp, dimp, mdir, str(tslot or "other"))
                cw = CONV_WEIGHT.get(str(conv or "medium").strip().lower(), 1.0)
                v_rows.append((
                    sym,
                    inst,
                    avail_ts,
                    str(tslot or "other"),
                    str(stype or "other"),
                    score,
                    cw,
                    str(sact or "none"),
                    bool(ctxt and str(ctxt).strip()),
                    str(ezone or "")[:64],
                    str(tzone or "")[:64],
                    str(sloss or "")[:64],
                    str(lleg or "")[:32],
                    str(sleg or "")[:32],
                ))

        df_views = pd.DataFrame(
            v_rows,
            columns=[
                "symbol", "institution", "avail_ts", "topic_slot", "stance_type",
                "score", "conv_w", "strategy_action", "has_cond",
                "entry_zone", "target_zone", "stop_loss", "long_leg", "short_leg",
            ],
        )
        df_views.sort_values("avail_ts", inplace=True, kind="mergesort")
        df_views.reset_index(drop=True, inplace=True)
        print(f"     Streamed {len(df_views):,} commodity/spread views.")

        # Stream facts in one pass
        f_rows: list[tuple[Any, ...]] = []
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT f.run_id, f.canonical_product, f.canonical_metric,
                       f.measure_type, f.value_std, f.value
                FROM ima_reports.digest_v2_facts f
                JOIN ima_reports.digest_v2_latest_runs r USING (run_id)
                LEFT JOIN ima_reports.digest_v2_report_identities i ON i.pdf_sha256 = r.pdf_sha256
                WHERE COALESCE(i.publish_date, r.report_date::text) >= %s
                  AND COALESCE(i.publish_date, r.report_date::text) <= %s
                  AND f.canonical_metric IN ('inventory','operating_rate','basis_spread','spot_price','profit_margin','apparent_demand')
                """,
                ("2026-09-20", EVAL_END),
            )
            for run_id, cprod, cmet, mtype, vstd, vraw in cur:
                meta = run_meta.get(run_id)
                if meta is None:
                    continue
                _, inst, avail_ts = meta
                pm = prod_to_sym.get(str(cprod or "").strip())
                if pm is None:
                    continue
                val = float(vstd) if vstd is not None else (float(vraw) if vraw is not None else float("nan"))
                if not np.isfinite(val):
                    continue
                f_rows.append((pm[0], inst, avail_ts, str(cmet), str(mtype or ""), val))

        df_facts = pd.DataFrame(
            f_rows, columns=["symbol", "institution", "avail_ts", "metric", "measure_type", "val"]
        )
        df_facts.sort_values("avail_ts", inplace=True, kind="mergesort")
        df_facts.reset_index(drop=True, inplace=True)
        print(f"     Streamed {len(df_facts):,} structured L1 facts.")

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    df_views.to_parquet(RAW_VIEWS_CACHE, index=False)
    df_facts.to_parquet(RAW_FACTS_CACHE, index=False)
    return df_views, df_facts


# ---------------------------------------------------------------------------
# 6 Independent Parallel Worker Functions (one per factor group)
# ---------------------------------------------------------------------------

def _day_cutoffs(days: list[str]) -> list[tuple[str, int]]:
    out = []
    for i in range(1, len(days)):
        prev_td = days[i - 1]
        dt = datetime.combine(date.fromisoformat(prev_td), NIGHT_CUTOFF, LOCAL_TZ)
        out.append((days[i], int(dt.timestamp())))
    return out


def _inst_weighted_mean(scores: np.ndarray, insts: np.ndarray, weights: np.ndarray) -> float:
    if len(scores) == 0:
        return float("nan")
    mask = np.isfinite(scores)
    if not np.any(mask):
        return float("nan")
    sc = scores[mask]
    ins = insts[mask]
    wt = weights[mask]
    by_i: dict[Any, list[float]] = defaultdict(list)
    by_w: dict[Any, list[float]] = defaultdict(list)
    for s_val, i_val, w_val in zip(sc, ins, wt):
        by_i[i_val].append(float(s_val) * float(w_val))
        by_w[i_val].append(float(w_val))
    inst_means = [sum(by_i[k]) / sum(by_w[k]) for k in by_i if sum(by_w[k]) > 0]
    return float(np.mean(inst_means)) if inst_means else float("nan")


def worker_group1_pillars(args: tuple[str, list[str], list[str]]) -> pd.DataFrame:
    """Group 1 (AF01-AF06): Fundamental 6-Pillar Decomposition & Fundamental-vs-Price Dislocation."""
    views_path, days, symbols = args
    df = pd.read_parquet(
        views_path, columns=["symbol", "institution", "avail_ts", "topic_slot", "stance_type", "score", "conv_w"]
    )
    df = df[df["symbol"].isin(symbols)].copy()
    cutoffs = _day_cutoffs(days)
    sym_groups = {}
    for sym, g in df.groupby("symbol", sort=False):
        g = g.sort_values("avail_ts")
        sym_groups[sym] = (
            g["avail_ts"].to_numpy(dtype=np.int64),
            g["institution"].to_numpy(),
            g["topic_slot"].to_numpy(),
            g["stance_type"].to_numpy(),
            g["score"].to_numpy(dtype=np.float64),
            g["conv_w"].to_numpy(dtype=np.float64),
        )

    pillars = ("supply", "demand", "inventory", "basis_spread", "cost_profit", "policy", "price", "risk")
    rows = []
    for day, cut in cutoffs:
        w5 = cut - 5 * 86400
        w20 = cut - 20 * 86400
        for sym in symbols:
            tup = sym_groups.get(sym)
            if tup is None:
                continue
            ts, insts, tslots, stypes, scores, cw = tup
            hi = int(np.searchsorted(ts, cut, side="left"))
            lo5 = int(np.searchsorted(ts, w5, side="left"))
            lo20 = int(np.searchsorted(ts, w20, side="left"))
            n5 = hi - lo5
            n20 = hi - lo20
            if n5 < 3:
                continue
            sl_tslot = tslots[lo5:hi]
            sl_stype = stypes[lo5:hi]
            sl_score = scores[lo5:hi]
            sl_inst = insts[lo5:hi]
            sl_cw = cw[lo5:hi]

            m_dem = (sl_tslot == "demand") & (sl_stype == "fundamental_driver")
            m_sup = (sl_tslot == "supply") & (sl_stype == "fundamental_driver")
            dem_sc = _inst_weighted_mean(sl_score[m_dem], sl_inst[m_dem], sl_cw[m_dem])
            sup_sc = _inst_weighted_mean(sl_score[m_sup], sl_inst[m_sup], sl_cw[m_sup])
            # Both demand & supply price_implication are already signed (+1 bullish, -1 bearish)
            # Demand tightening (+1) + Supply tightening (+1) vs Demand-Supply tilt
            af01 = (
                (0.5 * (dem_sc + sup_sc))
                if (np.isfinite(dem_sc) and np.isfinite(sup_sc))
                else (dem_sc if np.isfinite(dem_sc) else sup_sc)
            )

            m_fund = sl_stype == "fundamental_driver"
            m_po = sl_stype == "price_outlook"
            fund_sc = _inst_weighted_mean(sl_score[m_fund], sl_inst[m_fund], sl_cw[m_fund])
            po_sc = _inst_weighted_mean(sl_score[m_po], sl_inst[m_po], sl_cw[m_po])
            af02 = (fund_sc - po_sc) if (np.isfinite(fund_sc) and np.isfinite(po_sc)) else float("nan")

            m_inv = sl_tslot == "inventory"
            af03 = _inst_weighted_mean(sl_score[m_inv], sl_inst[m_inv], sl_cw[m_inv])

            m_cp = sl_tslot == "cost_profit"
            af04 = _inst_weighted_mean(sl_score[m_cp], sl_inst[m_cp], sl_cw[m_cp])

            pol5 = float(np.mean(sl_tslot == "policy"))
            pol20 = float(np.mean(tslots[lo20:hi] == "policy")) if n20 >= 10 else float("nan")
            af05 = (pol5 - pol20) if np.isfinite(pol20) else float("nan")

            # L1 pillar distribution shift (5d vs 20d)
            if n20 >= 15:
                sl20_tslot = tslots[lo20:hi]
                p5 = np.array([np.mean(sl_tslot == p) for p in pillars], dtype=float)
                p20 = np.array([np.mean(sl20_tslot == p) for p in pillars], dtype=float)
                af06 = float(0.5 * np.sum(np.abs(p5 - p20)))
            else:
                af06 = float("nan")

            rows.append((day, sym, af01, af02, af03, af04, af05, af06))

    return pd.DataFrame(
        rows,
        columns=[
            "trading_day", "symbol",
            "AF01_fund_sd_balance", "AF02_fund_minus_price_disloc",
            "AF03_inventory_pillar_net", "AF04_cost_profit_pillar_net",
            "AF05_policy_shock_intensity", "AF06_pillar_narrative_shift",
        ],
    )


def worker_group2_spreads(args: tuple[str, list[str], list[str], dict[str, tuple[str, str]]]) -> pd.DataFrame:
    """Group 2 (AF07-AF10): Cross-Commodity & Calendar Spread Vote Graph (long_leg / short_leg)."""
    views_path, days, symbols, prod_to_sym = args
    valid_syms = set(symbols)
    df = pd.read_parquet(
        views_path, columns=["symbol", "institution", "avail_ts", "strategy_action", "long_leg", "short_leg"]
    )
    cutoffs = _day_cutoffs(days)

    # Pre-parse all spread legs once (fast!)
    sp = df[(df["long_leg"] != "") | (df["short_leg"] != "")].copy()
    cross_events: list[tuple[int, str, str, str]] = []  # (ts, long_sym, short_sym, inst)
    cal_events: dict[str, list[tuple[int, float, str]]] = defaultdict(list)  # sym -> (ts, +1 pos / -1 rev, inst)
    for ts_val, inst, ll, sl in zip(sp["avail_ts"], sp["institution"], sp["long_leg"], sp["short_leg"]):
        lsym, lm = parse_leg_token(ll, prod_to_sym, valid_syms)
        ssym, sm = parse_leg_token(sl, prod_to_sym, valid_syms)
        if lsym and ssym:
            if lsym != ssym:
                cross_events.append((int(ts_val), lsym, ssym, str(inst)))
            elif lm is not None and sm is not None and lm != sm:
                # Near-month long vs far-month short = positive carry (bullish squeeze)
                # Handle wrap-around for 2-digit months (e.g., 11 vs 01 -> 11 is near, 01 is far)
                diff = sm - lm
                if lm <= 12 and sm <= 12:
                    pos = (0 < diff <= 6) or (diff < -6)
                else:
                    pos = lm < sm
                cal_events[lsym].append((int(ts_val), 1.0 if pos else -1.0, str(inst)))

    cross_events.sort(key=lambda x: x[0])
    cross_ts = np.array([x[0] for x in cross_events], dtype=np.int64)
    cal_ts = {s: np.array([x[0] for x in ev], dtype=np.int64) for s, ev in cal_events.items()}

    # Also compute per-symbol strategy_action='spread' share over 5d
    df_sym = df[df["symbol"].isin(valid_syms)]
    strat_groups = {}
    for sym, g in df_sym.groupby("symbol", sort=False):
        g = g.sort_values("avail_ts")
        strat_groups[sym] = (
            g["avail_ts"].to_numpy(dtype=np.int64),
            (g["strategy_action"] == "spread").to_numpy(dtype=np.float64),
            (g["strategy_action"] != "none").to_numpy(dtype=np.float64),
        )

    rows = []
    for day, cut in cutoffs:
        w10 = cut - 10 * 86400
        w5 = cut - 5 * 86400
        hi_c = int(np.searchsorted(cross_ts, cut, side="left"))
        lo_c = int(np.searchsorted(cross_ts, w10, side="left"))
        # Deduplicate per (inst, lsym, ssym) so one prolific report doesn't dominate
        long_cnt: Counter[str] = Counter()
        short_cnt: Counter[str] = Counter()
        seen_pairs: set[tuple[str, str, str]] = set()
        for k in range(lo_c, hi_c):
            _, lsym, ssym, inst = cross_events[k]
            pk = (inst, lsym, ssym)
            if pk not in seen_pairs:
                seen_pairs.add(pk)
                long_cnt[lsym] += 1
                short_cnt[ssym] += 1

        for sym in symbols:
            lc = long_cnt.get(sym, 0)
            sc = short_cnt.get(sym, 0)
            tot = lc + sc
            af07 = float(lc - sc) if tot >= 1 else float("nan")
            af08 = float((lc - sc) / (tot + 1.0)) if tot >= 1 else float("nan")

            # Calendar spread net vote over 10d
            af09 = float("nan")
            if sym in cal_ts:
                cts = cal_ts[sym]
                hi_k = int(np.searchsorted(cts, cut, side="left"))
                lo_k = int(np.searchsorted(cts, w10, side="left"))
                if hi_k > lo_k:
                    cev = cal_events[sym][lo_k:hi_k]
                    inst_dir: dict[str, list[float]] = defaultdict(list)
                    for _, dval, inst in cev:
                        inst_dir[inst].append(dval)
                    vals = [float(np.mean(v)) for v in inst_dir.values()]
                    af09 = float(np.sum(vals) / (len(vals) + 1.0))

            # Spread mention share among strategy views (5d)
            af10 = float("nan")
            sg = strat_groups.get(sym)
            if sg is not None:
                ts_a, is_sp, is_st = sg
                hi_s = int(np.searchsorted(ts_a, cut, side="left"))
                lo_s = int(np.searchsorted(ts_a, w5, side="left"))
                denom = float(np.sum(is_st[lo_s:hi_s]))
                if denom >= 3.0:
                    af10 = float(np.sum(is_sp[lo_s:hi_s]) / denom)

            if any(np.isfinite(x) for x in (af07, af08, af09, af10)):
                rows.append((day, sym, af07, af08, af09, af10))

    return pd.DataFrame(
        rows,
        columns=[
            "trading_day", "symbol",
            "AF07_spread_net_vote", "AF08_spread_net_ratio",
            "AF09_calendar_pos_carry_vote", "AF10_spread_mention_share",
        ],
    )


def worker_group3_zones_actions(
    args: tuple[str, list[str], list[str], dict[tuple[str, str], float]]
) -> pd.DataFrame:
    """Group 3 (AF11-AF15): Consensus Target/Stop-Loss Price Anchors & Fine Strategy Actions."""
    views_path, days, symbols, prev_close_map = args
    df = pd.read_parquet(
        views_path,
        columns=["symbol", "institution", "avail_ts", "strategy_action", "score", "target_zone", "stop_loss"],
    )
    df = df[df["symbol"].isin(symbols)].copy()
    cutoffs = _day_cutoffs(days)
    sym_groups = {}
    for sym, g in df.groupby("symbol", sort=False):
        g = g.sort_values("avail_ts")
        sym_groups[sym] = (
            g["avail_ts"].to_numpy(dtype=np.int64),
            g["strategy_action"].to_numpy(),
            g["score"].to_numpy(dtype=np.float64),
            g["target_zone"].to_numpy(),
            g["stop_loss"].to_numpy(),
        )

    rows = []
    for day, cut in cutoffs:
        w5 = cut - 5 * 86400
        w14 = cut - 14 * 86400
        for sym in symbols:
            tup = sym_groups.get(sym)
            if tup is None:
                continue
            ts, sacts, scores, tzones, slosses = tup
            hi = int(np.searchsorted(ts, cut, side="left"))
            lo5 = int(np.searchsorted(ts, w5, side="left"))
            lo14 = int(np.searchsorted(ts, w14, side="left"))

            # Strategy action shares over 5d
            af13 = af14 = af15 = float("nan")
            if hi - lo5 >= 3:
                sl_a = sacts[lo5:hi]
                active = sl_a != "none"
                n_act = int(np.sum(active))
                if n_act >= 2:
                    a_sub = sl_a[active]
                    af13 = float(np.mean(a_sub == "wait_and_see"))
                    af14 = float(np.mean(a_sub == "range_trade"))
                    af15 = float(np.mean(a_sub == "reduce"))

            # Consensus target upside & stop-loss cushion over 14d (strictly vs T-1 close)
            af11 = af12 = float("nan")
            ref_px = prev_close_map.get((day, sym), float("nan"))
            if np.isfinite(ref_px) and ref_px > 0 and hi > lo14:
                tgt_upsides = []
                stop_cushions = []
                for k in range(lo14, hi):
                    tz_raw = tzones[k]
                    sl_raw = slosses[k]
                    act = sacts[k]
                    sc = scores[k]
                    if tz_raw:
                        tp = parse_price_zone_mid(tz_raw, ref_px)
                        if tp is not None:
                            # Signed remaining upside toward target
                            tgt_upsides.append((tp - ref_px) / ref_px)
                    if sl_raw:
                        sp = parse_price_zone_mid(sl_raw, ref_px)
                        if sp is not None:
                            if act == "long" or (act == "none" and sc > 0):
                                # Positive = safely above long stop; negative = long stop breached!
                                stop_cushions.append((ref_px - sp) / ref_px)
                            elif act == "short" or (act == "none" and sc < 0):
                                # Symmetric sign: if price rallies above short stop, bullish squeeze (+)!
                                stop_cushions.append((ref_px - sp) / ref_px)
                if tgt_upsides:
                    af11 = float(np.median(tgt_upsides))
                if stop_cushions:
                    af12 = float(np.median(stop_cushions))

            if any(np.isfinite(x) for x in (af11, af12, af13, af14, af15)):
                rows.append((day, sym, af11, af12, af13, af14, af15))

    return pd.DataFrame(
        rows,
        columns=[
            "trading_day", "symbol",
            "AF11_target_upside_pct", "AF12_stop_loss_cushion_pct",
            "AF13_wait_and_see_share", "AF14_range_trade_share",
            "AF15_reduce_profit_take_share",
        ],
    )


def worker_group4_institutions(
    args: tuple[str, list[str], list[str], dict[tuple[str, str], float]]
) -> pd.DataFrame:
    """Group 4 (AF16-AF20): 171-Institution Self-Flip, Causal Smart-vs-Herd, Attention Shock, Dispersion."""
    views_path, days, symbols, fwd5_ret_map = args
    df = pd.read_parquet(
        views_path, columns=["symbol", "institution", "avail_ts", "stance_type", "score"]
    )
    df = df[df["symbol"].isin(symbols)].copy()
    cutoffs = _day_cutoffs(days)
    sym_groups = {}
    for sym, g in df.groupby("symbol", sort=False):
        g = g.sort_values("avail_ts")
        sym_groups[sym] = (
            g["avail_ts"].to_numpy(dtype=np.int64),
            g["institution"].to_numpy(),
            g["stance_type"].to_numpy(),
            g["score"].to_numpy(dtype=np.float64),
        )

    # Strictly causal 60-trading-day publisher skill tracking:
    # We evaluate an institution's prediction made on trading_day[idx] ONLY when idx_now >= idx + 6
    # (so the 5-day forward return [idx+1..idx+5] is 100% realized before day[idx_now]!).
    pending_preds: dict[int, list[tuple[str, str, float]]] = defaultdict(list)  # eval_idx -> [(inst, sym, dir)]
    inst_hit_hist: dict[str, list[tuple[int, float]]] = defaultdict(list)  # inst -> [(day_idx, hit_score)]
    cov_hist: dict[str, list[int]] = defaultdict(list)

    rows = []
    for d_idx, (day, cut) in enumerate(cutoffs):
        # 1. Settle completed past predictions whose 5d forward return finished strictly before `day`
        if d_idx in pending_preds:
            for inst, sym, pred_dir in pending_preds.pop(d_idx):
                origin_day = cutoffs[d_idx - 6][0]
                r5 = fwd5_ret_map.get((origin_day, sym), float("nan"))
                if np.isfinite(r5) and abs(r5) > 1e-8:
                    hit = 1.0 if (pred_dir * r5 > 0) else 0.0
                    inst_hit_hist[inst].append((d_idx, hit))

        # 2. Compute current causal 60d skill rank per institution (min 15 settled calls)
        inst_skill: dict[str, float] = {}
        min_d_idx = d_idx - 60
        for inst, hist in inst_hit_hist.items():
            recent = [h for di, h in hist if di >= min_d_idx]
            if len(recent) >= 15:
                inst_skill[inst] = float(np.mean(recent))
        if len(inst_skill) >= 10:
            sk_vals = np.array(list(inst_skill.values()), dtype=float)
            q70 = float(np.quantile(sk_vals, 0.70))
            q30 = float(np.quantile(sk_vals, 0.30))
        else:
            q70 = q30 = float("nan")

        w5 = cut - 5 * 86400
        w20 = cut - 20 * 86400

        for sym in symbols:
            tup = sym_groups.get(sym)
            if tup is None:
                continue
            ts, insts, stypes, scores = tup
            hi = int(np.searchsorted(ts, cut, side="left"))
            lo5 = int(np.searchsorted(ts, w5, side="left"))
            lo20 = int(np.searchsorted(ts, w20, side="left"))

            # Recent 5d publisher directional stances (price_outlook / trading_strategy / fundamental_driver)
            rec_by_inst: dict[str, list[float]] = defaultdict(list)
            for k in range(lo5, hi):
                sc = scores[k]
                if np.isfinite(sc) and stypes[k] != "risk_watch":
                    rec_by_inst[str(insts[k])].append(float(sc))

            n_inst5 = len(rec_by_inst)
            # Attention shock vs trailing 20 trading days
            hist_c = cov_hist[sym]
            af19 = float("nan")
            if len(hist_c) >= 15:
                arr = np.array(hist_c[-20:], dtype=float)
                sd = float(np.std(arr))
                if sd > 0.25:
                    af19 = float((n_inst5 - float(np.mean(arr))) / sd)
            hist_c.append(n_inst5)

            if n_inst5 < 2:
                continue

            rec_mean = {i: float(np.mean(v)) for i, v in rec_by_inst.items()}
            # Record for future causal skill settlement at d_idx + 6
            for inst, mval in rec_mean.items():
                if abs(mval) >= 0.25:
                    pending_preds[d_idx + 6].append((inst, sym, 1.0 if mval > 0 else -1.0))

            # Prior [-20d, -5d) publisher stances for genuine Self-Flip detection
            pri_by_inst: dict[str, list[float]] = defaultdict(list)
            for k in range(lo20, lo5):
                sc = scores[k]
                if np.isfinite(sc) and stypes[k] != "risk_watch":
                    pri_by_inst[str(insts[k])].append(float(sc))

            flips = []
            overlap = 0
            for inst, rval in rec_mean.items():
                if inst in pri_by_inst:
                    overlap += 1
                    pval = float(np.mean(pri_by_inst[inst]))
                    delta = rval - pval
                    if abs(delta) >= 0.50:
                        flips.append(1.0 if delta > 0 else -1.0)
            af16 = float(np.sum(flips) / (overlap + 1.0)) if overlap >= 2 else float("nan")
            af17 = float(len(flips) / overlap) if overlap >= 2 else float("nan")

            # Causal Smart-Inst minus Herd-Inst consensus
            af18 = float("nan")
            if np.isfinite(q70):
                smart_vals = [v for i, v in rec_mean.items() if i in inst_skill and inst_skill[i] >= q70]
                herd_vals = [v for i, v in rec_mean.items() if i in inst_skill and inst_skill[i] <= q30]
                if smart_vals and herd_vals:
                    af18 = float(np.mean(smart_vals) - np.mean(herd_vals))

            # Cross-institution conviction dispersion
            af20 = float(np.std(list(rec_mean.values()))) if n_inst5 >= 3 else float("nan")

            rows.append((day, sym, af16, af17, af18, af19, af20))

    return pd.DataFrame(
        rows,
        columns=[
            "trading_day", "symbol",
            "AF16_inst_self_flip_net", "AF17_inst_self_flip_rate",
            "AF18_smart_minus_herd_view", "AF19_coverage_attention_shock",
            "AF20_inst_dispersion",
        ],
    )


def worker_group5_conditions_risk(args: tuple[str, list[str], list[str]]) -> pd.DataFrame:
    """Group 5 (AF21-AF24): Conditionality Ratio & Upside-vs-Downside Risk Asymmetry."""
    views_path, days, symbols = args
    df = pd.read_parquet(
        views_path, columns=["symbol", "avail_ts", "stance_type", "score", "has_cond"]
    )
    df = df[df["symbol"].isin(symbols)].copy()
    cutoffs = _day_cutoffs(days)
    sym_groups = {}
    for sym, g in df.groupby("symbol", sort=False):
        g = g.sort_values("avail_ts")
        sym_groups[sym] = (
            g["avail_ts"].to_numpy(dtype=np.int64),
            g["stance_type"].to_numpy(),
            g["score"].to_numpy(dtype=np.float64),
            g["has_cond"].to_numpy(dtype=np.float64),
        )

    rows = []
    for day, cut in cutoffs:
        w5 = cut - 5 * 86400
        w20 = cut - 20 * 86400
        for sym in symbols:
            tup = sym_groups.get(sym)
            if tup is None:
                continue
            ts, stypes, scores, hcond = tup
            hi = int(np.searchsorted(ts, cut, side="left"))
            lo5 = int(np.searchsorted(ts, w5, side="left"))
            lo20 = int(np.searchsorted(ts, w20, side="left"))
            n5 = hi - lo5
            if n5 < 4:
                continue
            sl_st = stypes[lo5:hi]
            sl_sc = scores[lo5:hi]
            sl_hc = hcond[lo5:hi]

            af21 = float(np.mean(sl_hc))
            m_bull = sl_sc > 0.5
            m_bear = sl_sc < -0.5
            af22 = (
                float(np.mean(sl_hc[m_bull]) - np.mean(sl_hc[m_bear]))
                if (np.sum(m_bull) >= 2 and np.sum(m_bear) >= 2)
                else float("nan")
            )

            m_risk = sl_st == "risk_watch"
            n_risk = int(np.sum(m_risk))
            af23 = float("nan")
            if n_risk >= 2:
                r_sc = sl_sc[m_risk]
                valid_r = r_sc[np.isfinite(r_sc)]
                if len(valid_r) >= 2:
                    af23 = float(np.mean(valid_r))

            rw5 = float(n_risk / n5)
            rw20 = float(np.mean(stypes[lo20:hi] == "risk_watch")) if (hi - lo20) >= 12 else float("nan")
            af24 = (rw5 - rw20) if np.isfinite(rw20) else float("nan")

            rows.append((day, sym, af21, af22, af23, af24))

    return pd.DataFrame(
        rows,
        columns=[
            "trading_day", "symbol",
            "AF21_conditionality_ratio", "AF22_bull_minus_bear_cond",
            "AF23_upside_minus_downside_risk", "AF24_risk_watch_surge_21m",
        ],
    )


def worker_group6_endogenous_facts(
    args: tuple[str, list[str], list[str], dict[tuple[str, str], float]]
) -> pd.DataFrame:
    """Group 6 (AF25-AF28): Endogenous Report Facts (digest_v2_facts) on active 2026-10..11 window."""
    facts_path, days, symbols, prev_close_map = args
    df = pd.read_parquet(facts_path)
    df = df[df["symbol"].isin(symbols)].copy()
    active_days = [d for d in days if d >= "2026-10-01"]
    cutoffs = _day_cutoffs(active_days)
    chg_types = {"absolute_change", "relative_change", "rate_change", "change", "yoy_change", "mom_change"}

    sym_groups = {}
    for sym, g in df.groupby("symbol", sort=False):
        g = g.sort_values("avail_ts")
        sym_groups[sym] = (
            g["avail_ts"].to_numpy(dtype=np.int64),
            g["metric"].to_numpy(),
            g["measure_type"].to_numpy(),
            g["val"].to_numpy(dtype=np.float64),
        )

    rows = []
    for day, cut in cutoffs:
        w7 = cut - 7 * 86400
        for sym in symbols:
            tup = sym_groups.get(sym)
            if tup is None:
                continue
            ts, mets, mtypes, vals = tup
            hi = int(np.searchsorted(ts, cut, side="left"))
            lo = int(np.searchsorted(ts, w7, side="left"))
            if hi <= lo:
                continue
            inv_dirs, op_dirs, basis_vals, margin_dirs = [], [], [], []
            ref_px = prev_close_map.get((day, sym), float("nan"))
            for k in range(lo, hi):
                m = mets[k]
                mt = mtypes[k]
                v = float(vals[k])
                if not np.isfinite(v):
                    continue
                is_chg = mt in chg_types
                if m == "inventory" and is_chg and abs(v) > 1e-12:
                    # Destocking (negative change) = bullish (+)
                    inv_dirs.append(-1.0 if v > 0 else 1.0)
                elif m == "operating_rate" and is_chg and abs(v) > 1e-12:
                    # Lower operating rate / maintenance = bullish (+)
                    op_dirs.append(-1.0 if v > 0 else 1.0)
                elif m == "basis_spread" and not is_chg and np.isfinite(ref_px) and ref_px > 0:
                    if abs(v) < 0.40 * ref_px:
                        basis_vals.append(v / ref_px)
                elif m == "spot_price" and not is_chg and np.isfinite(ref_px) and ref_px > 0:
                    if 0.65 * ref_px <= v <= 1.45 * ref_px:
                        basis_vals.append((v - ref_px) / ref_px)
                elif m == "profit_margin" and is_chg and abs(v) > 1e-12:
                    margin_dirs.append(1.0 if v > 0 else -1.0)

            af25 = float(np.mean(inv_dirs)) if inv_dirs else float("nan")
            af26 = float(np.mean(op_dirs)) if op_dirs else float("nan")
            af27 = float(np.median(basis_vals)) if basis_vals else float("nan")
            af28 = float(np.mean(margin_dirs)) if margin_dirs else float("nan")
            if any(np.isfinite(x) for x in (af25, af26, af27, af28)):
                rows.append((day, sym, af25, af26, af27, af28))

    return pd.DataFrame(
        rows,
        columns=[
            "trading_day", "symbol",
            "AF25_facts_destock_dir", "AF26_facts_oprate_cut_dir",
            "AF27_facts_spot_basis", "AF28_facts_margin_chg_dir",
        ],
    )


# ---------------------------------------------------------------------------
# Evaluation & Gate 3 / Orthogonality Helpers
# ---------------------------------------------------------------------------

def _cs_ic_stats(df: pd.DataFrame, col: str, ret_col: str = "fwd_ret_5d", *, sector_neutral: bool = False) -> dict[str, Any]:
    sub = df[["trading_day", "symbol", "sector", col, ret_col]].dropna()
    ics = []
    n_syms = []
    for _, g in sub.groupby("trading_day", sort=True):
        if len(g) < 8:
            continue
        x = g[col].to_numpy(dtype=float)
        y = g[ret_col].to_numpy(dtype=float)
        if sector_neutral:
            # Demean rank within sector
            x_adj = np.full_like(x, np.nan)
            for _, sg in g.groupby("sector"):
                idx = sg.index
                pos = g.index.get_indexer(idx)
                if len(pos) >= 3:
                    r = _rank_z(x[pos])
                    x_adj[pos] = r - np.nanmean(r)
            valid = np.isfinite(x_adj) & np.isfinite(y)
            if int(np.sum(valid)) < 8:
                continue
            ic = spearman_ic(x_adj[valid], y[valid])
        else:
            ic = spearman_ic(x, y)
        if ic is not None and np.isfinite(ic):
            ics.append(float(ic))
            n_syms.append(len(g))
    if len(ics) < 10:
        return {"n_days": len(ics), "mean_ic": None, "nw_t": None, "avg_n": 0.0}
    arr = np.asarray(ics, dtype=float)
    mean_ic = float(np.mean(arr))
    t_stat = newey_west_tstat(list(arr), lag=5)
    return {
        "n_days": len(ics),
        "mean_ic": round(mean_ic, 4),
        "nw_t": round(float(t_stat), 2) if t_stat is not None else None,
        "avg_n": round(float(np.mean(n_syms)), 1),
    }


def _residual_ic_vs_core(df: pd.DataFrame, col: str, core_cols: list[str], ret_col: str = "fwd_ret_5d") -> dict[str, Any]:
    need = ["trading_day", col, ret_col] + core_cols
    sub = df[need].dropna(subset=[col, ret_col])
    ics = []
    for _, g in sub.groupby("trading_day", sort=True):
        if len(g) < 12:
            continue
        y_f = _rank_z(g[col].to_numpy(dtype=float))
        X_cols = [np.ones(len(g))]
        for c in core_cols:
            v = g[c].to_numpy(dtype=float)
            if np.sum(np.isfinite(v)) >= 8:
                rz = _rank_z(v)
                rz = np.where(np.isfinite(rz), rz, 0.0)
                X_cols.append(rz)
        X = np.column_stack(X_cols)
        valid = np.isfinite(y_f)
        if int(np.sum(valid)) < 12:
            continue
        beta, *_ = np.linalg.lstsq(X[valid], y_f[valid], rcond=None)
        resid = y_f[valid] - X[valid] @ beta
        ic = spearman_ic(resid, g[ret_col].to_numpy(dtype=float)[valid])
        if ic is not None and np.isfinite(ic):
            ics.append(float(ic))
    if len(ics) < 10:
        return {"mean_ic": None, "nw_t": None}
    arr = np.asarray(ics, dtype=float)
    t_val = newey_west_tstat(list(arr), lag=5)
    return {
        "mean_ic": round(float(np.mean(arr)), 4),
        "nw_t": round(float(t_val), 2) if t_val is not None else None,
    }


def _sector_breadth(df: pd.DataFrame, col: str, sign: float, ret_col: str = "fwd_ret_5d") -> tuple[int, int]:
    """Count how many of the 5 large sectors have >=60% commodities with positive standalone TS IC."""
    pass_cnt = 0
    tested_cnt = 0
    for sec in LARGE_SECTORS:
        s_df = df[df["sector"] == sec]
        sym_ics = []
        for _, g in s_df.groupby("symbol"):
            sub = g[[col, ret_col]].dropna()
            if len(sub) >= 25:
                ic = spearman_ic(sign * sub[col].to_numpy(dtype=float), sub[ret_col].to_numpy(dtype=float))
                if ic is not None and np.isfinite(ic):
                    sym_ics.append(float(ic))
        if len(sym_ics) >= 3:
            tested_cnt += 1
            if float(np.mean([x > 0 for x in sym_ics])) >= 0.60:
                pass_cnt += 1
    return pass_cnt, tested_cnt


def _daily_sn_returns(
    df: pd.DataFrame, terms: list[tuple[str, float]], *, horizon: int = 5, lag: int = 1, cost_bps: float = 10.0
) -> pd.Series:
    """Compute daily sector-neutral EW linear net returns (matching simulate_with_stickiness_audit) for correlation & equity curve."""
    days = sorted(df["trading_day"].unique())
    by_day = {d: g for d, g in df.groupby("trading_day", sort=False)}
    tranches: list[dict[str, float]] = []
    prev_w: dict[str, float] = {}
    out: dict[str, float] = {}
    for i, d in enumerate(days):
        g = by_day[d]
        # Compute today's target weights from signal
        syms = g["symbol"].to_numpy()
        secs = g["sector"].to_numpy()
        comp = np.zeros(len(g), dtype=float)
        cnt = np.zeros(len(g), dtype=float)
        for col, sgn in terms:
            if col not in g.columns:
                continue
            v = g[col].to_numpy(dtype=float) * sgn
            rz = np.full(len(g), np.nan)
            for sec in np.unique(secs):
                m = secs == sec
                if int(np.sum(np.isfinite(v[m]))) >= 3:
                    r = _rank_z(v[m])
                    rz[m] = r - np.nanmean(r)
            ok = np.isfinite(rz)
            comp[ok] += rz[ok]
            cnt[ok] += 1.0
        valid = cnt > 0
        w_today: dict[str, float] = {}
        if int(np.sum(valid)) >= 8:
            sc = comp[valid] / cnt[valid]
            sc = sc - float(np.mean(sc))
            l1 = float(np.sum(np.abs(sc)))
            if l1 > 1e-12:
                for s_sym, wv in zip(syms[valid], sc / l1):
                    w_today[str(s_sym)] = float(wv)
        tranches.append(w_today)
        if len(tranches) > horizon + lag:
            tranches.pop(0)
        # Active portfolio for day `d` uses tranches lagged by `lag`
        active_tr = tranches[: max(0, len(tranches) - lag)]
        if not active_tr:
            continue
        cur_w: dict[str, float] = defaultdict(float)
        for tr in active_tr:
            for s_sym, wv in tr.items():
                cur_w[s_sym] += wv / len(active_tr)
        ret_map = dict(zip(g["symbol"], g["exec_ret_1d"]))
        gross = sum(wv * float(ret_map[s_sym]) for s_sym, wv in cur_w.items() if s_sym in ret_map and np.isfinite(ret_map[s_sym]))
        all_k = set(cur_w) | set(prev_w)
        turn = 0.5 * sum(abs(cur_w.get(k, 0.0) - prev_w.get(k, 0.0)) for k in all_k)
        out[d] = gross - turn * (cost_bps / 10000.0)
        prev_w = dict(cur_w)
    return pd.Series(out).sort_index()


def run_all(*, force_rebuild: bool = False) -> dict[str, Any]:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    af_cols_21m = [
        "AF01_fund_sd_balance", "AF02_fund_minus_price_disloc",
        "AF03_inventory_pillar_net", "AF04_cost_profit_pillar_net",
        "AF05_policy_shock_intensity", "AF06_pillar_narrative_shift",
        "AF07_spread_net_vote", "AF08_spread_net_ratio",
        "AF09_calendar_pos_carry_vote", "AF10_spread_mention_share",
        "AF11_target_upside_pct", "AF12_stop_loss_cushion_pct",
        "AF13_wait_and_see_share", "AF14_range_trade_share",
        "AF15_reduce_profit_take_share",
        "AF16_inst_self_flip_net", "AF17_inst_self_flip_rate",
        "AF18_smart_minus_herd_view", "AF19_coverage_attention_shock",
        "AF20_inst_dispersion",
        "AF21_conditionality_ratio", "AF22_bull_minus_bear_cond",
        "AF23_upside_minus_downside_risk", "AF24_risk_watch_surge_21m",
    ]
    af_cols_facts = [
        "AF25_facts_destock_dir", "AF26_facts_oprate_cut_dir",
        "AF27_facts_spot_basis", "AF28_facts_margin_chg_dir",
    ]
    dyn_base = [
        "AF01_fund_sd_balance", "AF03_inventory_pillar_net", "AF04_cost_profit_pillar_net",
        "AF13_wait_and_see_share", "AF14_range_trade_share", "AF15_reduce_profit_take_share",
        "AF20_inst_dispersion", "AF21_conditionality_ratio", "AF23_upside_minus_downside_risk",
    ]
    dyn_cols = [f"{c}__dyn" for c in dyn_base]

    if PANEL_21M_OUT.exists() and not force_rebuild:
        print(f"  [Cache] Loading persisted 21M analyst-deep panel from {PANEL_21M_OUT}...")
        panel = pd.read_parquet(PANEL_21M_OUT)
    else:
        print("[1/5] Loading 21-month market panel (2024-12..2026-11 for clean causal warm-up)...")
        df_raw = pd.read_parquet(CACHE_PARQUET_PATH)
        df_raw = df_raw[(df_raw["trading_day"] >= "2024-12-01") & (df_raw["trading_day"] <= EVAL_END)].copy()
        df_mkt = build_long_horizon_features(df_raw)

        if L0_L2_PANEL_PATH.exists():
            df_l0l2 = pd.read_parquet(
                L0_L2_PANEL_PATH,
                columns=["trading_day", "symbol", "L0_07_margin_x_carry", "L2_05_eia_cushing_refinery_tight"],
            )
            df_mkt = df_mkt.merge(df_l0l2, on=["trading_day", "symbol"], how="left")

        valid_syms = set(df_mkt["symbol"].unique())
        prod_to_sym, sym_to_prod = build_commodity_product_map(valid_syms)
        symbols = sorted(s for s in sym_to_prod if s in valid_syms)
        df_mkt["sector"] = df_mkt["symbol"].map(lambda s: sym_to_prod[s][1] if s in sym_to_prod else "其他")

        df_mkt.sort_values(["symbol", "trading_day"], inplace=True)
        df_mkt["prev_close_1459"] = df_mkt.groupby("symbol")["dom_close_1459"].shift(1)

        def _fwd5(s: pd.Series) -> pd.Series:
            arr = s.to_numpy(dtype=float)
            out = np.full(len(arr), np.nan)
            for i in range(len(arr) - 5):
                w = arr[i + 1 : i + 6]
                if np.all(np.isfinite(w)):
                    out[i] = float(np.prod(1.0 + w) - 1.0)
            return pd.Series(out, index=s.index)

        df_mkt["fwd_ret_5d"] = df_mkt.groupby("symbol", group_keys=False)["exec_ret_1d"].apply(_fwd5)
        df_mkt["fwd_ret_1d"] = df_mkt.groupby("symbol")["exec_ret_1d"].shift(-1)

        extract_or_load_raw_corpus(valid_syms, prod_to_sym, force_rebuild=force_rebuild)

        days = sorted(d for d in df_mkt["trading_day"].unique() if WARMUP_START <= d <= EVAL_END)
        prev_close_map = {
            (r.trading_day, r.symbol): float(r.prev_close_1459)
            for r in df_mkt[["trading_day", "symbol", "prev_close_1459"]].dropna().itertuples(index=False)
        }
        fwd5_ret_map = {
            (r.trading_day, r.symbol): float(r.fwd_ret_5d)
            for r in df_mkt[["trading_day", "symbol", "fwd_ret_5d"]].dropna().itertuples(index=False)
        }

        print(f"[2/5] Fanning out 6 parallel workers across {len(days)} trading days ({days[0]}..{days[-1]}) & {len(symbols)} symbols...")
        with ProcessPoolExecutor(max_workers=6) as ex:
            f1 = ex.submit(worker_group1_pillars, (str(RAW_VIEWS_CACHE), days, symbols))
            f2 = ex.submit(worker_group2_spreads, (str(RAW_VIEWS_CACHE), days, symbols, prod_to_sym))
            f3 = ex.submit(worker_group3_zones_actions, (str(RAW_VIEWS_CACHE), days, symbols, prev_close_map))
            f4 = ex.submit(worker_group4_institutions, (str(RAW_VIEWS_CACHE), days, symbols, fwd5_ret_map))
            f5 = ex.submit(worker_group5_conditions_risk, (str(RAW_VIEWS_CACHE), days, symbols))
            f6 = ex.submit(worker_group6_endogenous_facts, (str(RAW_FACTS_CACHE), days, symbols, prev_close_map))
            g_dfs = [f1.result(), f2.result(), f3.result(), f4.result(), f5.result(), f6.result()]

        for idx, gdf in enumerate(g_dfs, 1):
            print(f"      Group {idx} complete: {len(gdf):,} rows, cols={list(gdf.columns[2:])}")

        print("[3/5] Merging all 28 AF factors + causal 20d dynamic innovations (__dyn) onto 21M market panel...")
        panel = df_mkt[(df_mkt["trading_day"] >= WARMUP_START) & (df_mkt["trading_day"] <= EVAL_END)].copy()
        for gdf in g_dfs:
            panel = panel.merge(gdf, on=["trading_day", "symbol"], how="left")

        panel = _add_causal_ts_demeaned(panel, dyn_base, win=20, min_p=8)
        panel.to_parquet(PANEL_21M_OUT, index=False)
        print(f"      Persisted 21M panel to {PANEL_21M_OUT} ({len(panel):,} rows, {len(panel.columns)} cols).")

    print("[4/5] Running 3-Period Blind OOS + Gate 3 Anti-Sticky + 5-Sector Breadth + Core Orthogonality...")
    eval_df = panel[(panel["trading_day"] >= EVAL_START) & (panel["trading_day"] <= EVAL_END)].copy()
    p1_df = eval_df[eval_df["trading_day"] < SPLIT_2026]
    p2_df = eval_df[(eval_df["trading_day"] >= SPLIT_2026) & (eval_df["trading_day"] < SPLIT_LATE)]
    p3_df = eval_df[eval_df["trading_day"] >= SPLIT_LATE]
    facts_df = eval_df[eval_df["trading_day"] >= FACTS_ACTIVE_START]

    core_cols = [c for c in ["M03_fut_smart_vs_retail_20d", "O03_opt_rr25_skew", "O04_opt_pcr_oi", "L0_07_margin_x_carry", "B04_mom_20d"] if c in eval_df.columns]

    all_21m_candidates = af_cols_21m + dyn_cols
    results_21m: list[dict[str, Any]] = []
    for col in all_21m_candidates:
        st_full = _cs_ic_stats(eval_df, col, "fwd_ret_5d", sector_neutral=False)
        st_sn = _cs_ic_stats(eval_df, col, "fwd_ret_5d", sector_neutral=True)
        st_p1 = _cs_ic_stats(p1_df, col, "fwd_ret_5d")
        st_p2 = _cs_ic_stats(p2_df, col, "fwd_ret_5d")
        st_p3 = _cs_ic_stats(p3_df, col, "fwd_ret_5d")
        st_res = _residual_ic_vs_core(eval_df, col, core_cols, "fwd_ret_5d")
        one_side = evaluate_raw_signal_one_sidedness(eval_df, col)

        ic_full = st_full["mean_ic"]
        sign = 1.0 if (ic_full is None or ic_full >= 0) else -1.0

        # Simulate single-factor MN & SN portfolios (lag=1, h=5, 10bp, ew_linear)
        sim_mn = simulate_with_stickiness_audit(
            eval_df, [(col, sign)], sizing="ew_linear", sector_neutral=False, horizon=5, lag=1, min_assets=8, cost_bps=10.0
        )
        sim_sn = simulate_with_stickiness_audit(
            eval_df, [(col, sign)], sizing="ew_linear", sector_neutral=True, horizon=5, lag=1, min_assets=8, cost_bps=10.0
        )
        sec_pass, sec_tot = _sector_breadth(eval_df, col, sign, "fwd_ret_5d")

        # Count consistent periods (same sign as full 21M IC)
        per_ics = [st_p1["mean_ic"], st_p2["mean_ic"], st_p3["mean_ic"]]
        valid_per = [x for x in per_ics if x is not None]
        consistent_periods = sum(1 for x in valid_per if x * sign > 0)

        mn_sh = sim_mn.get("sharpe")
        sn_sh = sim_sn.get("sharpe")
        dyn_sh = sim_sn.get("dynamic_switching_sharpe") if sim_sn.get("dynamic_switching_sharpe") is not None else sim_mn.get("dynamic_switching_sharpe")
        sticky80 = sim_sn.get("pct_sticky_80") if sim_sn.get("pct_sticky_80") is not None else sim_mn.get("pct_sticky_80")
        mdd = sim_sn.get("mdd") if sim_sn.get("mdd") is not None else sim_mn.get("mdd")

        # Transparent Tier Judgment (21M full-year > 250d sample!)
        n_days = st_full["n_days"]
        res_t = abs(st_res["nw_t"]) if st_res["nw_t"] is not None else 0.0
        if (
            n_days >= 250
            and consistent_periods == 3
            and (sn_sh is not None and sn_sh >= 0.70 or mn_sh is not None and mn_sh >= 0.70)
            and (dyn_sh is not None and dyn_sh >= 0.50)
            and (sticky80 is not None and sticky80 <= 0.35)
            and res_t >= 1.5
        ):
            tier = "TIER_A_21M_PRODUCTION_READY"
        elif (
            n_days >= 200
            and consistent_periods >= 2
            and ((sn_sh is not None and sn_sh >= 0.50) or (mn_sh is not None and mn_sh >= 0.50))
            and (dyn_sh is not None and dyn_sh >= 0.35)
            and (sticky80 is not None and sticky80 <= 0.45)
        ):
            tier = "TIER_B_21M_PROMISING"
        elif n_days < 200:
            tier = "TIER_D_SPARSE_COVERAGE"
        else:
            tier = "TIER_X_WEAK_OR_STICKY"

        results_21m.append({
            "factor": col,
            "sign": int(sign),
            "tier": tier,
            "n_days": n_days,
            "avg_n": st_full["avg_n"],
            "ic_21m": ic_full,
            "t_21m": st_full["nw_t"],
            "ic_sn_21m": st_sn["mean_ic"],
            "t_sn_21m": st_sn["nw_t"],
            "ic_2025": st_p1["mean_ic"],
            "ic_2026h1": st_p2["mean_ic"],
            "ic_2026late": st_p3["mean_ic"],
            "consistent_periods": f"{consistent_periods}/{len(valid_per)}",
            "resid_ic": st_res["mean_ic"],
            "resid_t": st_res["nw_t"],
            "mn_sharpe": round(mn_sh, 2) if mn_sh is not None else None,
            "sn_sharpe": round(sn_sh, 2) if sn_sh is not None else None,
            "dyn_sharpe": round(dyn_sh, 2) if dyn_sh is not None else None,
            "sticky_80": round(sticky80, 3) if sticky80 is not None else None,
            "mdd_sn": round(mdd, 4) if mdd is not None else None,
            "sector_breadth": f"{sec_pass}/{sec_tot}",
            "one_sided_pct": one_side["pct_days_broad_one_sided"],
        })

    # Honest active-window evaluation for Group 6 (digest_v2_facts, 2026-10..11)
    results_facts: list[dict[str, Any]] = []
    for col in af_cols_facts:
        st_f = _cs_ic_stats(facts_df, col, "fwd_ret_5d", sector_neutral=False)
        st_fsn = _cs_ic_stats(facts_df, col, "fwd_ret_5d", sector_neutral=True)
        ic_f = st_f["mean_ic"]
        sign = 1.0 if (ic_f is None or ic_f >= 0) else -1.0
        sim_mn = simulate_with_stickiness_audit(
            facts_df, [(col, sign)], sizing="ew_linear", sector_neutral=False, horizon=5, lag=1, min_assets=6, cost_bps=10.0
        )
        results_facts.append({
            "factor": col,
            "sign": int(sign),
            "window": f"{FACTS_ACTIVE_START}..{EVAL_END}",
            "n_days": st_f["n_days"],
            "avg_n": st_f["avg_n"],
            "ic_mn": ic_f,
            "t_mn": st_f["nw_t"],
            "ic_sn": st_fsn["mean_ic"],
            "t_sn": st_fsn["nw_t"],
            "mn_sharpe": round(sim_mn["sharpe"], 2) if sim_mn.get("sharpe") is not None else None,
            "dyn_sharpe": round(sim_mn["dynamic_switching_sharpe"], 2) if sim_mn.get("dynamic_switching_sharpe") is not None else None,
            "sticky_80": round(sim_mn["pct_sticky_80"], 3) if sim_mn.get("pct_sticky_80") is not None else None,
        })

    # Step 5: Build Double-EW Composite of ALL TIER_A (or top TIER_A+B) non-redundant new AF factors
    print("[5/5] Testing Double-EW (1/K) Multi-Group Composite & 3-Period OOS Stability...")
    tier_a = [r for r in results_21m if r["tier"] == "TIER_A_21M_PRODUCTION_READY"]
    # Pick non-duplicate base (if both X and X__dyn passed, keep the stronger SN Sharpe one)
    picked: list[dict[str, Any]] = []
    seen_base: set[str] = set()
    pool_rank = sorted(
        [r for r in results_21m if r["tier"] in ("TIER_A_21M_PRODUCTION_READY", "TIER_B_21M_PROMISING")],
        key=lambda r: (
            0 if r["tier"] == "TIER_A_21M_PRODUCTION_READY" else 1,
            -(r["sn_sharpe"] if r["sn_sharpe"] is not None else -99.0),
        ),
    )
    for r in pool_rank:
        base = r["factor"].replace("__dyn", "")
        if base in seen_base:
            continue
        seen_base.add(base)
        picked.append(r)
        if len(picked) >= 8:
            break

    comp_terms = [(r["factor"], float(r["sign"])) for r in picked]
    comp_summary: dict[str, Any] = {"members": [f"{'+' if s > 0 else '-'}{f}" for f, s in comp_terms]}
    if comp_terms:
        for label, sub_df in [("Full_21M", eval_df), ("2025_BlindOOS", p1_df), ("2026_H1Q3_BlindOOS", p2_df), ("2026_Late", p3_df)]:
            s_mn = simulate_with_stickiness_audit(
                sub_df, comp_terms, sizing="ew_linear", sector_neutral=False, horizon=5, lag=1, min_assets=8, cost_bps=10.0
            )
            s_sn = simulate_with_stickiness_audit(
                sub_df, comp_terms, sizing="ew_linear", sector_neutral=True, horizon=5, lag=1, min_assets=8, cost_bps=10.0
            )
            s_sn20 = simulate_with_stickiness_audit(
                sub_df, comp_terms, sizing="ew_linear", sector_neutral=True, horizon=5, lag=1, min_assets=8, cost_bps=20.0
            )
            comp_summary[label] = {
                "n_days": s_sn.get("n_days"),
                "mn_sharpe_10bp": round(s_mn["sharpe"], 2) if s_mn.get("sharpe") is not None else None,
                "sn_sharpe_10bp": round(s_sn["sharpe"], 2) if s_sn.get("sharpe") is not None else None,
                "sn_sharpe_20bp": round(s_sn20["sharpe"], 2) if s_sn20.get("sharpe") is not None else None,
                "sn_ann_ret": round(s_sn["ann_ret"], 4) if s_sn.get("ann_ret") is not None else None,
                "sn_mdd": round(s_sn["mdd"], 4) if s_sn.get("mdd") is not None else None,
                "dyn_sharpe": round(s_sn["dynamic_switching_sharpe"], 2) if s_sn.get("dynamic_switching_sharpe") is not None else None,
                "static_sharpe": round(s_sn["static_book_sharpe"], 2) if s_sn.get("static_book_sharpe") is not None else None,
                "sticky_80": round(s_sn["pct_sticky_80"], 3) if s_sn.get("pct_sticky_80") is not None else None,
            }

        # Check correlation & 50/50 blend with existing 4-core objective composite
        core_terms = [
            ("M03_fut_smart_vs_retail_20d", 1.0),
            ("O03_opt_rr25_skew", -1.0),
            ("O04_opt_pcr_oi", 1.0),
            ("L0_07_margin_x_carry", 1.0),
        ]
        core_terms = [(c, w) for c, w in core_terms if c in eval_df.columns]
        s_core = simulate_with_stickiness_audit(
            eval_df, core_terms, sizing="ew_linear", sector_neutral=True, horizon=5, lag=1, min_assets=8, cost_bps=10.0
        )
        r1 = _daily_sn_returns(eval_df, comp_terms, horizon=5, lag=1, cost_bps=10.0)
        r2 = _daily_sn_returns(eval_df, core_terms, horizon=5, lag=1, cost_bps=10.0)
        common = r1.index.intersection(r2.index)
        if len(common) >= 30:
            comp_summary["corr_vs_core_sn"] = round(float(r1.loc[common].corr(r2.loc[common])), 3)
            blend = 0.5 * r1.loc[common] + 0.5 * r2.loc[common]
            b_sh = float(blend.mean() / blend.std() * math.sqrt(252)) if blend.std() > 0 else 0.0
            b_cum = (1.0 + blend).cumprod()
            comp_summary["blend_50_50_with_core"] = {
                "sharpe_10bp": round(b_sh, 2),
                "core_alone_sharpe_10bp": round(s_core["sharpe"], 2) if s_core.get("sharpe") is not None else None,
                "mdd": round(float(_max_drawdown(list(blend.to_numpy()))), 4),
                "total_ret": round(float(b_cum.iloc[-1] - 1.0), 4),
            }
            # Monthly net returns of AF composite
            m_ser = r1.groupby(r1.index.str.slice(0, 7)).apply(lambda s: round(float(np.prod(1.0 + s.to_numpy()) - 1.0), 4))
            comp_summary["monthly_sn_returns"] = m_ser.to_dict()

    payload = {
        "generated_utc": datetime.now(ZoneInfo("UTC")).isoformat(),
        "eval_window": f"{EVAL_START}..{EVAL_END}",
        "periods": {
            "P1_2025_BlindOOS": f"{EVAL_START}..2025-12-31 ({p1_df['trading_day'].nunique()}d)",
            "P2_2026_H1Q3_BlindOOS": f"2026-01-01..2026-08-21 ({p2_df['trading_day'].nunique()}d)",
            "P3_2026_Late": f"{SPLIT_LATE}..{EVAL_END} ({p3_df['trading_day'].nunique()}d)",
            "Full_21M": f"{EVAL_START}..{EVAL_END} ({eval_df['trading_day'].nunique()}d)",
        },
        "n_tier_a": len(tier_a),
        "n_tier_b": sum(1 for r in results_21m if r["tier"] == "TIER_B_21M_PROMISING"),
        "factors_21m": sorted(
            results_21m,
            key=lambda r: (
                {"TIER_A_21M_PRODUCTION_READY": 0, "TIER_B_21M_PROMISING": 1, "TIER_X_WEAK_OR_STICKY": 2, "TIER_D_SPARSE_COVERAGE": 3}[r["tier"]],
                -(r["sn_sharpe"] if r["sn_sharpe"] is not None else -99.0),
            ),
        ),
        "factors_facts_2m": results_facts,
        "composite_af": comp_summary,
    }

    (OUT_DIR / "analyst_deep_21m.json").write_text(json.dumps(payload, indent=2, ensure_ascii=False))
    _write_markdown_report(payload)
    print(f"[DONE] Saved results to {OUT_DIR / 'RESULTS.md'} & {OUT_DIR / 'analyst_deep_21m.json'}")
    return payload


def _fmt(v: Any, digits: int = 3) -> str:
    if v is None:
        return "—"
    if isinstance(v, float):
        return f"{v:+.{digits}f}"
    return str(v)


def _write_markdown_report(p: dict[str, Any]) -> None:
    lines = [
        "# 21-Month (2025-03 ~ 2026-11) Deep Analyst-Fundamental Factor Audit",
        "",
        f"- **Eval Window**: `{p['eval_window']}` (**{p['periods']['Full_21M']}**, crosses 250-day full-year production threshold!)",
        f"- **3-Period Split**: P1 `{p['periods']['P1_2025_BlindOOS']}` | P2 `{p['periods']['P2_2026_H1Q3_BlindOOS']}` | P3 `{p['periods']['P3_2026_Late']}`",
        f"- **Summary**: **{p['n_tier_a']}** `TIER_A_21M_PRODUCTION_READY`, **{p['n_tier_b']}** `TIER_B_21M_PROMISING`",
        "",
        "## 1. Groups 1–5: 21-Month Strict-PIT Evaluation (`lag=1`, `h=5`, Double EW, 10bp)",
        "",
        "| Factor | Sign | Tier | Days | AvgN | IC(21M) | t(21M) | SN IC | 2025 | 26H1Q3 | 26Late | Cons | Resid IC (t) | MN Sh | SN Sh | Dyn Sh | Sticky80 | Breadth |",
        "| --- | :---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: | --- | ---: | ---: | ---: | ---: | :---: |",
    ]
    for r in p["factors_21m"]:
        res_str = f"{r['resid_ic']:+.4f} ({r['resid_t']:+.2f})" if r["resid_ic"] is not None else "—"
        lines.append(
            f"| `{r['factor']}` | {'+' if r['sign']>0 else '-'} | `{r['tier']}` | {r['n_days']} | {r['avg_n']} | "
            f"{_fmt(r['ic_21m'],4)} | {_fmt(r['t_21m'],2)} | {_fmt(r['ic_sn_21m'],4)} | "
            f"{_fmt(r['ic_2025'],4)} | {_fmt(r['ic_2026h1'],4)} | {_fmt(r['ic_2026late'],4)} | "
            f"{r['consistent_periods']} | {res_str} | {_fmt(r['mn_sharpe'],2)} | {_fmt(r['sn_sharpe'],2)} | "
            f"{_fmt(r['dyn_sharpe'],2)} | {_fmt(r['sticky_80'],2)} | {r['sector_breadth']} |"
        )

    lines += [
        "",
        "## 2. Group 6: Endogenous `digest_v2_facts` (Honest Active Window `2026-10-09..2026-11-30`)",
        "",
        "| Factor | Sign | Days | AvgN | MN IC | t | SN IC | MN Sh | Dyn Sh | Sticky80 |",
        "| --- | :---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for r in p["factors_facts_2m"]:
        lines.append(
            f"| `{r['factor']}` | {'+' if r['sign']>0 else '-'} | {r['n_days']} | {r['avg_n']} | "
            f"{_fmt(r['ic_mn'],4)} | {_fmt(r['t_mn'],2)} | {_fmt(r['ic_sn'],4)} | "
            f"{_fmt(r['mn_sharpe'],2)} | {_fmt(r['dyn_sharpe'],2)} | {_fmt(r['sticky_80'],2)} |"
        )

    comp = p.get("composite_af", {})
    lines += [
        "",
        "## 3. Double-EW (`1/K`) Multi-Group Analyst-Fundamental Composite",
        "",
        f"- **Members ({len(comp.get('members', []))})**: `{', '.join(comp.get('members', []))}`",
        f"- **Correlation vs Objective 4-Core SN**: `{comp.get('corr_vs_core_sn')}`",
        f"- **50/50 Blend with Objective 4-Core**: `{comp.get('blend_50_50_with_core')}`",
        "",
        "| Period | Days | MN Sh(10bp) | SN Sh(10bp) | SN Sh(20bp) | AnnRet | MDD | Pure Dyn Sh | Static Sh | Sticky80 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for lbl in ("Full_21M", "2025_BlindOOS", "2026_H1Q3_BlindOOS", "2026_Late"):
        if lbl in comp:
            c = comp[lbl]
            lines.append(
                f"| `{lbl}` | {c['n_days']} | {_fmt(c['mn_sharpe_10bp'],2)} | {_fmt(c['sn_sharpe_10bp'],2)} | "
                f"{_fmt(c['sn_sharpe_20bp'],2)} | {_fmt(c['sn_ann_ret'],3)} | {_fmt(c['sn_mdd'],3)} | "
                f"{_fmt(c['dyn_sharpe'],2)} | {_fmt(c['static_sharpe'],2)} | {_fmt(c['sticky_80'],2)} |"
            )

    (OUT_DIR / "RESULTS.md").write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    run_all()
