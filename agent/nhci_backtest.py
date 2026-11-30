"""Official 2026 Nanhua Commodity Index (NHCI) long-only analyst-gate backtest engine.

Strictly point-in-time: reports published on calendar date T < trading_day t
drive the long position multiplier (gate_long) held across trading_day t.
"""
from __future__ import annotations

import csv
from datetime import date, datetime, time, timedelta
import json
import math
from pathlib import Path
import re
from typing import Any

from .luna_digest_v2_labels import (
    LOCAL_TZ,
    NIGHT_SESSION_CUTOFF,
    PRODUCT_CATALOG,
    _to_local_dt,
)
from .paths import ROOT

ACTIVE_NEUTRAL_DEADBAND = 0.10
ACTIVE_NEUTRAL_LAMBDA = 0.5
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

NHCI_WEIGHTS_PATH = ROOT / "data/nanhua/nhci_2026_weights.json"
ROLL_RESULT_DIR = Path("/mnt/nvme-raid0-28t/fanghaizhou/cn_futures_data/roll/result")
COMMODITY_EXCHANGE_FILES = (
    "xsge_continuous_price.csv",
    "xdce_continuous_price.csv",
    "xzce_continuous_price.csv",
    "xsie_continuous_price.csv",
    "xgfe_continuous_price.csv",
)

# Map official NHCI symbol -> canonical product name used in ima_reports / digest_v2
_SYM_TO_PROD: dict[str, str] = {}
for _pname, _meta in PRODUCT_CATALOG.items():
    if _meta.get("symbol"):
        _SYM_TO_PROD[_meta["symbol"].upper()] = _pname
_SYM_TO_PROD.setdefault("OI", "菜油")
_ROLL_RETURNS_CACHE: dict[tuple[str, tuple[str, ...], str], tuple[list[str], dict[str, dict[str, dict[str, float]]]]] = {}


def load_nhci_weights() -> dict[str, Any]:
    return json.loads(NHCI_WEIGHTS_PATH.read_text(encoding="utf-8"))


def roll_data_mtime_token() -> str:
    parts = []
    for fn in COMMODITY_EXCHANGE_FILES:
        p = ROLL_RESULT_DIR / fn
        if p.is_file():
            st = p.stat()
            parts.append(f"{fn}:{int(st.st_mtime)}:{st.st_size}")
    return "|".join(parts)


def load_roll_adjusted_returns(symbols: set[str], min_date: str = "2026-09-01") -> tuple[list[str], dict[str, dict[str, dict[str, float]]]]:
    """Return sorted trading_days and {symbol: {day: {ret, raw_close, adjusted_close}}}."""
    cache_key = (roll_data_mtime_token(), tuple(sorted(symbols)), min_date)
    cached = _ROLL_RETURNS_CACHE.get(cache_key)
    if cached is not None:
        return cached
    raw_series: dict[str, list[tuple[str, float, float, float]]] = {s: [] for s in symbols}
    for fn in COMMODITY_EXCHANGE_FILES:
        fp = ROLL_RESULT_DIR / fn
        if not fp.is_file():
            continue
        with fp.open("r", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                sym = (row.get("product_id") or "").strip().upper()
                if sym not in symbols:
                    continue
                day = (row.get("trading_day") or "").strip()
                if day < min_date:
                    continue
                try:
                    raw_c = float(row["raw_close"])
                    adj_f = float(row["price_adjustment"])
                    adj_c = float(row["adjusted_close"])
                except (KeyError, TypeError, ValueError):
                    continue
                raw_series[sym].append((day, raw_c, adj_f, adj_c))

    returns: dict[str, dict[str, dict[str, float]]] = {s: {} for s in symbols}
    all_days: set[str] = set()
    for sym, pts in raw_series.items():
        pts.sort(key=lambda x: x[0])
        for i in range(1, len(pts)):
            day, raw_c, adj_f, adj_c = pts[i]
            _, _, _, prev_adj_c = pts[i - 1]
            # Exact roll-free denominator on held contract: prev_adj_c - adj_f
            denom = prev_adj_c - adj_f
            if denom <= 0:
                continue
            ret = (adj_c - prev_adj_c) / denom
            returns[sym][day] = {
                "ret": ret,
                "raw_close": raw_c,
                "adjusted_close": adj_c,
            }
            all_days.add(day)

    result = (sorted(all_days), returns)
    if len(_ROLL_RETURNS_CACHE) >= 8:
        _ROLL_RETURNS_CACHE.clear()
    _ROLL_RETURNS_CACHE[cache_key] = result
    return result


def _max_drawdown(navs: list[float]) -> float:
    if not navs:
        return 0.0
    peak = navs[0]
    mdd = 0.0
    for v in navs:
        if v > peak:
            peak = v
        dd = (v / peak) - 1.0 if peak > 0 else 0.0
        if dd < mdd:
            mdd = dd
    return mdd


def _summarize_curve(daily_rets: list[float], bench_rets: list[float], exposures: list[float]) -> dict[str, Any]:
    nav_s = 1.0
    nav_b = 1.0
    nav_s_list = [1.0]
    nav_b_list = [1.0]
    excess_list = []
    wins = 0
    for rs, rb in zip(daily_rets, bench_rets):
        nav_s *= (1.0 + rs)
        nav_b *= (1.0 + rb)
        nav_s_list.append(nav_s)
        nav_b_list.append(nav_b)
        ex = rs - rb
        excess_list.append(ex)
        if ex > 1e-12:
            wins += 1
    n = len(daily_rets)
    cum_s = nav_s - 1.0
    cum_b = nav_b - 1.0
    cum_ex = nav_s - nav_b
    mean_ex = sum(excess_list) / n if n else 0.0
    if n >= 2:
        var_ex = sum((x - mean_ex) ** 2 for x in excess_list) / (n - 1)
        std_ex = math.sqrt(var_ex)
        ir_ann = (mean_ex / std_ex) * math.sqrt(252.0) if std_ex > 1e-12 else None
    else:
        std_ex = 0.0
        ir_ann = None
    return {
        "n_days": n,
        "cum_strategy": round(cum_s, 6),
        "cum_benchmark": round(cum_b, 6),
        "cum_excess": round(cum_ex, 6),
        "cum_excess_bp": round(cum_ex * 10000.0, 2),
        "excess_win_days": wins,
        "excess_win_rate": round(wins / n, 4) if n else 0.0,
        "mdd_strategy": round(_max_drawdown(nav_s_list), 6),
        "mdd_benchmark": round(_max_drawdown(nav_b_list), 6),
        "avg_exposure": round(sum(exposures) / n, 4) if n else 1.0,
        "min_exposure": round(min(exposures), 4) if exposures else 1.0,
        "max_exposure": round(max(exposures), 4) if exposures else 1.0,
        "ir_ann": round(ir_ann, 3) if ir_ann is not None else None,
    }


def compute_nhci_backtest(
    matrix_data: dict[str, Any],
    catalog_counts: dict[str, tuple[int, int]],
    *,
    window_days: int = 20,
) -> dict[str, Any]:
    """Compute NHCI long-only analyst-gate backtest & constituent coverage audit."""
    cfg = load_nhci_weights()
    constituents = cfg["constituents"]
    symbols = {c["symbol"] for c in constituents}

    all_days, returns_by_sym = load_roll_adjusted_returns(symbols)
    # Require days where at least 18/20 constituents have valid returns
    valid_days = [d for d in all_days if sum(1 for s in symbols if d in returns_by_sym.get(s, {})) >= 18]
    if window_days > 0 and len(valid_days) > window_days:
        eval_days = valid_days[-window_days:]
    else:
        eval_days = valid_days

    factor_series = matrix_data.get("factor_series") or {}
    # Pre-sort each product's factor series by publish date ascending
    series_by_sym: dict[str, list[dict[str, Any]]] = {}
    for c in constituents:
        sym = c["symbol"]
        prod = _SYM_TO_PROD.get(sym, c["name"])
        pts = sorted(factor_series.get(prod) or [], key=lambda x: x["report_date"])
        series_by_sym[sym] = pts

    # Build previous-trading-day map for strict T-1 20:55 night-session Point-in-Time cutoff
    prev_trading_day_map: dict[str, str] = {}
    for idx, td in enumerate(all_days):
        if idx > 0:
            prev_trading_day_map[td] = all_days[idx - 1]
        else:
            d_prev = date.fromisoformat(td) - timedelta(days=1)
            while d_prev.weekday() >= 5:
                d_prev -= timedelta(days=1)
            prev_trading_day_map[td] = d_prev.isoformat()

    def _point_is_eligible(pt: dict[str, Any], trading_day: str, prev_td: str) -> bool:
        eff_day = pt.get("effective_trading_day")
        has_eff = bool(eff_day and _ISO_DATE_RE.fullmatch(str(eff_day)))
        if has_eff and str(eff_day) > trading_day:
            return False
        # Require ALL present primary PIT timestamps (e.g. mixed Hibor source_available_at_max +
        # IMA decision_ts_max in one bucket) to precede prev_td 20:55 Asia/Shanghai.
        primary_dts = []
        for key in ("source_available_at", "source_available_at_max", "decision_ts_max", "decision_ts"):
            val = pt.get(key)
            if val:
                dt = _to_local_dt(val)
                if dt is not None:
                    primary_dts.append(dt)
        if not primary_dts:
            for key in ("pdf_created_at", "available_at_max", "available_at"):
                val = pt.get(key)
                if val:
                    dt = _to_local_dt(val)
                    if dt is not None:
                        primary_dts.append(dt)
        if primary_dts:
            cutoff_dt = datetime.combine(date.fromisoformat(prev_td), NIGHT_SESSION_CUTOFF, LOCAL_TZ)
            return max(primary_dts) < cutoff_dt
        if has_eff:
            return str(eff_day) <= trading_day
        return (pt.get("report_date") or "") < trading_day

    alpha20 = 2.0 / (20.0 + 1.0)

    def _signal_before(sym: str, trading_day: str) -> dict[str, Any] | None:
        """Strictly point-in-time: eligible before trading_day's T-1 20:55 night session.

        When eligible points carry raw daily ratings (`rating_mean_effective`/`rating_mean`),
        recomputes causal EMA20 strictly over the eligible subset so delayed uploads (e.g.
        a report dated T-3 uploaded at T+3) can never leak through a pre-folded EMA20.
        """
        prev_td = prev_trading_day_map.get(trading_day)
        if prev_td is None:
            d_prev = date.fromisoformat(trading_day) - timedelta(days=1)
            while d_prev.weekday() >= 5:
                d_prev -= timedelta(days=1)
            prev_td = d_prev.isoformat()
        eligible_pts: list[dict[str, Any]] = []
        best = None
        best_key: tuple[str, str] | None = None
        for pt in series_by_sym.get(sym) or []:
            if not _point_is_eligible(pt, trading_day, prev_td):
                continue
            eligible_pts.append(pt)
            cand_key = (str(pt.get("effective_trading_day") or pt.get("report_date") or ""), str(pt.get("report_date") or ""))
            if best_key is None or cand_key >= best_key:
                best = pt
                best_key = cand_key
        if best is None:
            return None
        has_raw_ratings = any(
            (pt.get("rating_mean_effective") is not None or pt.get("rating_mean") is not None)
            for pt in eligible_pts
        )
        if not has_raw_ratings:
            return best
        ema20: float | None = None
        valid_obs = 0
        for pt in eligible_pts:
            val = pt.get("rating_mean_effective")
            if val is None:
                val = pt.get("rating_mean")
            if val is not None:
                fv = float(val)
                valid_obs += 1
                ema20 = fv if ema20 is None else (alpha20 * fv + (1.0 - alpha20) * ema20)
        ema20_ready = round(ema20, 4) if (ema20 is not None and valid_obs >= 3) else None
        sig = max(-1.0, min(1.0, ema20_ready / 2.0)) if ema20_ready is not None else None
        if sig is None or abs(sig) < 1e-6:
            gate_long = 1.0
        elif sig > 0:
            gate_long = round(1.0 + 0.5 * abs(sig), 3)
        else:
            gate_long = round(1.0 - 0.7 * abs(sig), 3)
        return {
            **best,
            "rating_ewm_20": ema20_ready,
            "norm_signal": round(sig, 4) if sig is not None else None,
            "gate_long": gate_long,
        }

    daily_rows: list[dict[str, Any]] = []
    raw_strat_rets: list[float] = []
    norm_strat_rets: list[float] = []
    active_neutral_rets: list[float] = []
    bench_rets: list[float] = []
    raw_exposures: list[float] = []
    norm_exposures: list[float] = []

    nav_bench = 1.0
    nav_raw = 1.0
    nav_norm = 1.0
    nav_active_neutral = 1.0

    # Per-constituent attribution accumulators
    attr: dict[str, dict[str, Any]] = {}
    for c in constituents:
        sym = c["symbol"]
        prod = _SYM_TO_PROD.get(sym, c["name"])
        done_n, tot_n = catalog_counts.get(prod, (0, 0))
        pts = series_by_sym.get(sym) or []
        latest_pt = pts[-1] if pts else None
        attr[sym] = {
            "symbol": sym,
            "name": c["name"],
            "product": prod,
            "weight": c["weight"],
            "reports_done": done_n,
            "reports_total": tot_n,
            "view_days": len(pts),
            "active_signal_days": 0,
            "latest_publish_date": latest_pt["report_date"] if latest_pt else None,
            "latest_ema20": latest_pt.get("rating_ewm_20") if latest_pt else None,
            "latest_norm_signal": latest_pt.get("norm_signal") if latest_pt else None,
            "latest_gate_long": latest_pt.get("gate_long", 1.0) if latest_pt else 1.0,
            "sum_gate_long": 0.0,
            "bench_cum_ret": 1.0,
            "bench_contrib": 0.0,
            "raw_contrib": 0.0,
            "norm_contrib": 0.0,
            "active_neutral_contrib": 0.0,
            "days_evaluated": 0,
        }

    for day in eval_days:
        w_sum_day = 0.0
        raw_w_sum = 0.0
        r_bench_num = 0.0
        r_raw_num = 0.0
        n_over = 0
        n_under = 0
        n_neu = 0
        active_w = 0.0
        day_raw: list[tuple[str, float, float, float, float | None]] = []

        for c in constituents:
            sym = c["symbol"]
            w = c["weight"]
            px = returns_by_sym.get(sym, {}).get(day)
            if not px:
                continue
            ret = px["ret"]
            pt = _signal_before(sym, day)
            raw_sig: float | None = None
            if pt is not None and pt.get("norm_signal") is not None:
                gate = float(pt.get("gate_long", 1.0))
                raw_sig = float(pt["norm_signal"])
                active_w += w
                attr[sym]["active_signal_days"] += 1
            else:
                gate = 1.0

            if gate > 1.001:
                n_over += 1
            elif gate < 0.999:
                n_under += 1
            else:
                n_neu += 1

            w_sum_day += w
            raw_w_sum += w * gate
            r_bench_num += w * ret
            r_raw_num += (w * gate) * ret
            day_raw.append((sym, w, gate, ret, raw_sig))

        # Cross-sectional demeaned active signal + real deadband (>= 0.10) for active_neutral.
        cs_mean = (
            sum(w * (sig if sig is not None else 0.0) for _, w, _, _, sig in day_raw) / w_sum_day
            if w_sum_day > 0
            else 0.0
        )
        tilt_weight = 0.0
        tilted_weight = 0.0
        n_active_tilted = 0
        n_active_deadbanded = 0
        day_comp: list[tuple[str, float, float, float, bool, float]] = []
        for sym, w, gate, ret, raw_sig in day_raw:
            if raw_sig is not None and abs(raw_sig) >= 1e-6:
                active_z = raw_sig - cs_mean
                has_tilt = abs(active_z) >= ACTIVE_NEUTRAL_DEADBAND
                if has_tilt:
                    active_mult = max(0.5, min(1.5, 1.0 + ACTIVE_NEUTRAL_LAMBDA * active_z))
                    tilt_weight += w
                    tilted_weight += w * active_mult
                    n_active_tilted += 1
                else:
                    active_mult = 1.0
                    n_active_deadbanded += 1
            else:
                has_tilt = False
                active_mult = 1.0
                n_active_deadbanded += 1
            day_comp.append((sym, w, gate, ret, has_tilt, active_mult))

        r_bench = r_bench_num / w_sum_day if w_sum_day > 0 else 0.0
        r_raw = r_raw_num / w_sum_day if w_sum_day > 0 else 0.0
        r_norm = r_raw_num / raw_w_sum if raw_w_sum > 0 else r_bench
        gross_exp = raw_w_sum / w_sum_day if w_sum_day > 0 else 1.0

        r_active_neutral = 0.0
        for sym, w, gate, ret, has_tilt, active_mult in day_comp:
            wn = w / w_sum_day if w_sum_day > 0 else 0.0
            w_raw_eff = (w * gate) / w_sum_day if w_sum_day > 0 else 0.0
            w_norm_eff = (w * gate) / raw_w_sum if raw_w_sum > 0 else wn
            # Keep the daily benchmark weight for neutral/deadbanded constituents.
            # Redistribute the active sleeve's benchmark weight symmetrically by demeaned z_i.
            w_active_eff = wn
            if has_tilt and tilted_weight > 0:
                w_active_eff *= active_mult * tilt_weight / tilted_weight
            r_active_neutral += w_active_eff * ret
            a = attr[sym]
            a["days_evaluated"] += 1
            a["sum_gate_long"] += gate
            a["bench_cum_ret"] *= (1.0 + ret)
            a["bench_contrib"] += wn * ret
            a["raw_contrib"] += w_raw_eff * ret
            a["norm_contrib"] += w_norm_eff * ret
            a["active_neutral_contrib"] += w_active_eff * ret

        nav_bench *= (1.0 + r_bench)
        nav_raw *= (1.0 + r_raw)
        nav_norm *= (1.0 + r_norm)
        nav_active_neutral *= (1.0 + r_active_neutral)

        bench_rets.append(r_bench)
        raw_strat_rets.append(r_raw)
        norm_strat_rets.append(r_norm)
        active_neutral_rets.append(r_active_neutral)
        raw_exposures.append(gross_exp)
        norm_exposures.append(1.0)

        daily_rows.append({
            "trading_day": day,
            "bench_ret": round(r_bench, 6),
            "raw_ret": round(r_raw, 6),
            "norm_ret": round(r_norm, 6),
            "active_neutral_ret": round(r_active_neutral, 6),
            "raw_excess": round(r_raw - r_bench, 6),
            "norm_excess": round(r_norm - r_bench, 6),
            "nav_bench": round(nav_bench, 6),
            "nav_raw": round(nav_raw, 6),
            "nav_norm": round(nav_norm, 6),
            "nav_active_neutral": round(nav_active_neutral, 6),
            "cum_excess_raw": round(nav_raw - nav_bench, 6),
            "cum_excess_norm": round(nav_norm - nav_bench, 6),
            "cum_excess_active_neutral": round(nav_active_neutral - nav_bench, 6),
            "gross_exposure": round(gross_exp, 4),
            "active_weight": round(active_w / w_sum_day, 4) if w_sum_day > 0 else 0.0,
            "n_overweight": n_over,
            "n_underweight": n_under,
            "n_neutral": n_neu,
            "n_active_tilted": n_active_tilted,
            "n_active_deadbanded": n_active_deadbanded,
        })

    constituent_rows = []
    covered_weight = 0.0
    missing_constituents = []
    for c in constituents:
        sym = c["symbol"]
        a = attr[sym]
        d_n = a["days_evaluated"]
        avg_gate = a["sum_gate_long"] / d_n if d_n else 1.0
        status = "covered" if a["view_days"] >= 3 else ("partial" if a["view_days"] > 0 else "missing")
        if status == "covered":
            covered_weight += a["weight"]
        else:
            missing_constituents.append({
                "symbol": sym,
                "name": a["name"],
                "product": a["product"],
                "weight": a["weight"],
                "reports_done": a["reports_done"],
                "reports_total": a["reports_total"],
                "view_days": a["view_days"],
            })
        constituent_rows.append({
            "symbol": sym,
            "name": a["name"],
            "product": a["product"],
            "weight": a["weight"],
            "status": status,
            "reports_done": a["reports_done"],
            "reports_total": a["reports_total"],
            "view_days": a["view_days"],
            "active_signal_days": a["active_signal_days"],
            "latest_publish_date": a["latest_publish_date"],
            "latest_ema20": a["latest_ema20"],
            "latest_norm_signal": a["latest_norm_signal"],
            "latest_gate_long": a["latest_gate_long"],
            "avg_gate_long": round(avg_gate, 4),
            "bench_cum_ret": round(a["bench_cum_ret"] - 1.0, 6),
            "bench_contrib": round(a["bench_contrib"], 6),
            "raw_contrib": round(a["raw_contrib"], 6),
            "raw_excess_contrib": round(a["raw_contrib"] - a["bench_contrib"], 6),
            "norm_contrib": round(a["norm_contrib"], 6),
            "norm_excess_contrib": round(a["norm_contrib"] - a["bench_contrib"], 6),
            "active_neutral_contrib": round(a["active_neutral_contrib"], 6),
            "active_neutral_excess_contrib": round(a["active_neutral_contrib"] - a["bench_contrib"], 6),
        })

    return {
        "index_meta": {
            "index_code": cfg["index_code"],
            "index_name": cfg["index_name"],
            "effective_date": cfg["effective_date"],
            "source": cfg["source"],
            "constituent_count": len(constituents),
            "weight_sum": cfg["weight_sum"],
            "covered_weight": round(covered_weight, 4),
            "missing_weight": round(1.0 - covered_weight, 4),
            "covered_count": len(constituents) - len(missing_constituents),
            "missing_count": len(missing_constituents),
        },
        "window": {
            "requested_days": window_days,
            "actual_days": len(eval_days),
            "start_date": eval_days[0] if eval_days else None,
            "end_date": eval_days[-1] if eval_days else None,
            "latest_market_date": valid_days[-1] if valid_days else None,
        },
        "summary_raw": _summarize_curve(raw_strat_rets, bench_rets, raw_exposures),
        "summary_norm": _summarize_curve(norm_strat_rets, bench_rets, norm_exposures),
        "summary_active_neutral": _summarize_curve(active_neutral_rets, bench_rets, norm_exposures),
        "daily": daily_rows,
        "constituents": constituent_rows,
        "missing_constituents": missing_constituents,
    }
