"""Objective China commodity futures market data loader & term-structure engine.

Reads strictly from /mnt/nvme-raid0-28t/fanghaizhou/cn_futures_data/roll/result/:
- *_continuous_price.csv -> exact roll-free held-contract returns
- *_eod.csv -> full daily contract curve (near/far roll yield, total OI, front OI share)
"""
from __future__ import annotations

from collections import defaultdict
import csv
from dataclasses import dataclass
from datetime import date, datetime, time
import math
from pathlib import Path
import re
from typing import Any
from zoneinfo import ZoneInfo

LOCAL_TZ = ZoneInfo("Asia/Shanghai")
ROLL_RESULT_DIR = Path("/mnt/nvme-raid0-28t/fanghaizhou/cn_futures_data/roll/result")
COMMODITY_EXCHANGE_PREFIXES = ("xsge", "xdce", "xzce", "xsie", "xgfe")
_CONTRACT_YM_RE = re.compile(r"^[A-Za-z]{1,3}(\d{2,4})$")


def parse_contract_maturity_days(instrument_id: str, trade_day: date) -> int | None:
    """Estimate calendar days from trade_day to approximate contract delivery (15th of expiry month)."""
    m = _CONTRACT_YM_RE.fullmatch(instrument_id.strip())
    if not m:
        return None
    digits = m.group(1)
    if len(digits) == 4:
        yy, mm = int(digits[:2]), int(digits[2:])
        year = 2000 + yy
    elif len(digits) == 3:
        # CZCE 3-digit style e.g. SR605 -> 2026-05 relative to trade_day decade
        y1, mm = int(digits[0]), int(digits[1:])
        base_decade = (trade_day.year // 10) * 10
        cand = base_decade + y1
        if cand < trade_day.year - 1:
            cand += 10
        elif cand > trade_day.year + 8:
            cand -= 10
        year = cand
    else:
        return None
    if not (1 <= mm <= 12):
        return None
    try:
        expiry = date(year, mm, 15)
    except ValueError:
        return None
    delta = (expiry - trade_day).days
    return delta if delta > 0 else None


@dataclass
class DailyMarketPoint:
    trading_day: str
    symbol: str
    raw_close: float
    adjusted_close: float
    price_adjustment: float
    ret_1d: float | None
    ret_5d: float | None = None
    ret_20d: float | None = None
    vol_20d: float | None = None
    roll_yield_ann: float | None = None
    roll_yield_chg_5d: float | None = None
    total_oi: float | None = None
    oi_chg_5d: float | None = None
    front_oi_share: float | None = None
    eod_ts: datetime | None = None


@dataclass
class MarketPanel:
    trading_days: list[str]
    prev_day: dict[str, str]
    day_index: dict[str, int]
    by_sym_day: dict[str, dict[str, DailyMarketPoint]]
    symbols: set[str]

    def forward_return(self, symbol: str, signal_day: str, horizon: int, *, lag: int = 0) -> float | None:
        """Exact compounded roll-adjusted forward return.

        - lag=0: enter before signal_day (at t-1 20:55 cutoff), earn returns on [t, t+1, ..., t+h-1]
        - lag=1: conservative delay, enter at signal_day close (t), earn returns on [t+1, ..., t+h]
        """
        idx = self.day_index.get(signal_day)
        if idx is None:
            return None
        start = idx + lag
        end = start + horizon
        if end > len(self.trading_days):
            return None
        sym_map = self.by_sym_day.get(symbol)
        if not sym_map:
            return None
        acc = 1.0
        for j in range(start, end):
            pt = sym_map.get(self.trading_days[j])
            if pt is None or pt.ret_1d is None or not math.isfinite(pt.ret_1d):
                return None
            acc *= (1.0 + pt.ret_1d)
        return acc - 1.0


def load_market_panel(
    symbols: set[str] | None = None,
    *,
    min_date: str = "2026-06-01",
    max_date: str = "2026-11-30",
    roll_dir: Path = ROLL_RESULT_DIR,
) -> MarketPanel:
    """Load roll-adjusted continuous returns and full EOD term-structure metrics."""
    raw_cont: dict[str, list[tuple[str, float, float, float]]] = defaultdict(list)
    for prefix in COMMODITY_EXCHANGE_PREFIXES:
        fp = roll_dir / f"{prefix}_continuous_price.csv"
        if not fp.is_file():
            continue
        with fp.open("r", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                sym = (row.get("product_id") or "").strip().upper()
                if symbols is not None and sym not in symbols:
                    continue
                day = (row.get("trading_day") or "").strip()
                if day < min_date or day > max_date:
                    continue
                try:
                    raw_c = float(row["raw_close"])
                    adj_f = float(row["price_adjustment"])
                    adj_c = float(row["adjusted_close"])
                except (KeyError, TypeError, ValueError):
                    continue
                if raw_c <= 0 or not (math.isfinite(raw_c) and math.isfinite(adj_f) and math.isfinite(adj_c)):
                    continue
                raw_cont[sym].append((day, raw_c, adj_f, adj_c))

    # Load EOD contract curves for roll yield & OI metrics
    eod_contracts: dict[tuple[str, str], list[tuple[str, float, float, float]]] = defaultdict(list)
    for prefix in COMMODITY_EXCHANGE_PREFIXES:
        fp = roll_dir / f"{prefix}_eod.csv"
        if not fp.is_file():
            continue
        with fp.open("r", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                sym = (row.get("product_id") or "").strip().upper()
                if symbols is not None and sym not in symbols:
                    continue
                if sym not in raw_cont:
                    continue
                day = (row.get("trad_day") or "").strip()
                if day < min_date or day > max_date:
                    continue
                if str(row.get("expired") or "0").strip() == "1":
                    continue
                inst = (row.get("instrument_id") or "").strip()
                try:
                    oi = float(row["open_int"])
                    vol = float(row["volume"])
                    close = float(row["close"])
                except (KeyError, TypeError, ValueError):
                    continue
                if close <= 0 or oi < 0 or vol < 0:
                    continue
                eod_contracts[(sym, day)].append((inst, oi, vol, close))

    all_days_set: set[str] = set()
    by_sym_day: dict[str, dict[str, DailyMarketPoint]] = {}

    for sym, pts in raw_cont.items():
        pts.sort(key=lambda x: x[0])
        sym_points: list[DailyMarketPoint] = []
        for i, (day, raw_c, adj_f, adj_c) in enumerate(pts):
            ret_1d: float | None = None
            if i > 0:
                _, _, _, prev_adj_c = pts[i - 1]
                denom = prev_adj_c - adj_f
                if denom > 0:
                    r = (adj_c - prev_adj_c) / denom
                    if math.isfinite(r) and -0.35 <= r <= 0.35:
                        ret_1d = r
            d_obj = date.fromisoformat(day)
            eod_ts = datetime.combine(d_obj, time(15, 30), LOCAL_TZ)

            # Compute objective term-structure roll yield & OI concentration from EOD curve
            contracts = eod_contracts.get((sym, day), [])
            total_oi = sum(c[1] for c in contracts) if contracts else None
            roll_yield_ann: float | None = None
            front_oi_share: float | None = None
            if contracts:
                with_mat = []
                for inst, oi, vol, close in contracts:
                    dte = parse_contract_maturity_days(inst, d_obj)
                    if dte is not None and dte >= 10 and oi > 0 and close > 0:
                        with_mat.append((dte, oi, vol, close, inst))
                if len(with_mat) >= 2:
                    # Pick top 2 contracts by open interest (dominant + sub-dominant) and order by maturity
                    top2 = sorted(with_mat, key=lambda x: (-x[1], -x[2], x[0]))[:2]
                    top2.sort(key=lambda x: x[0])
                    near, far = top2[0], top2[1]
                    delta_days = far[0] - near[0]
                    if delta_days >= 15 and near[3] > 0 and far[3] > 0:
                        ry = math.log(near[3] / far[3]) * (365.0 / delta_days)
                        if math.isfinite(ry):
                            # Clip extreme delivery-squeeze numerical outliers only at +/-300% annualized
                            roll_yield_ann = max(-3.0, min(3.0, ry))
                    if total_oi and total_oi > 0:
                        # Front-most liquid contract share
                        with_mat.sort(key=lambda x: x[0])
                        front_oi_share = with_mat[0][1] / total_oi

            pt = DailyMarketPoint(
                trading_day=day,
                symbol=sym,
                raw_close=raw_c,
                adjusted_close=adj_c,
                price_adjustment=adj_f,
                ret_1d=ret_1d,
                roll_yield_ann=roll_yield_ann,
                total_oi=total_oi if (total_oi is not None and total_oi > 0) else None,
                front_oi_share=front_oi_share,
                eod_ts=eod_ts,
            )
            sym_points.append(pt)
            all_days_set.add(day)

        # Compute strictly causal trailing momentum, volatility, roll-yield change, OI change
        for i, pt in enumerate(sym_points):
            if i >= 5:
                rets5 = [sym_points[j].ret_1d for j in range(i - 4, i + 1)]
                if all(r is not None for r in rets5):
                    acc = 1.0
                    for r in rets5:
                        acc *= (1.0 + r)  # type: ignore[operator]
                    pt.ret_5d = acc - 1.0
                ry_prev = sym_points[i - 5].roll_yield_ann
                if pt.roll_yield_ann is not None and ry_prev is not None:
                    pt.roll_yield_chg_5d = pt.roll_yield_ann - ry_prev
                oi_prev = sym_points[i - 5].total_oi
                if pt.total_oi is not None and oi_prev is not None and oi_prev > 0:
                    pt.oi_chg_5d = math.log(pt.total_oi / oi_prev)
            if i >= 20:
                rets20 = [sym_points[j].ret_1d for j in range(i - 19, i + 1)]
                if all(r is not None for r in rets20):
                    r_list = [float(r) for r in rets20]  # type: ignore[arg-type]
                    acc = 1.0
                    for r in r_list:
                        acc *= (1.0 + r)
                    pt.ret_20d = acc - 1.0
                    mu = sum(r_list) / len(r_list)
                    var = sum((r - mu) ** 2 for r in r_list) / (len(r_list) - 1)
                    std = math.sqrt(var)
                    pt.vol_20d = std if std > 1e-8 else None

        by_sym_day[sym] = {p.trading_day: p for p in sym_points}

    trading_days = sorted(all_days_set)
    day_index = {d: i for i, d in enumerate(trading_days)}
    prev_day = {trading_days[i]: trading_days[i - 1] for i in range(1, len(trading_days))}
    return MarketPanel(
        trading_days=trading_days,
        prev_day=prev_day,
        day_index=day_index,
        by_sym_day=by_sym_day,
        symbols=set(by_sym_day.keys()),
    )
