"""Pre-Registered Frozen E1 Zero-Capital Forward Shadow Ledger (Astra Action #3).

Strictly enforces forward-only, zero-hindsight tracking on NVMe:
  `/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/data/shadow_ledger_e1/`

Pre-registered books (FROZEN 2026-12-06; NEVER modify signs/members retroactively):
  1. `E1_raw`           : Exact canonical sector-neutral EW 4-factor (+AF05, +AF19, +AF09, -AF13)
  2. `E1_shadow_capped` : Same E1 under Astra hard Shadow caps (gross<=100%, |sym|<=5%, sector<=25%, sector net=0, excess cash)
  3. `E1_AF05_attr`     : Single-leg attribution book (+AF05 policy shock intensity)
  4. `E1_AF19_attr`     : Single-leg attribution book (+AF19 171-institution attention shock)
  5. `E1_AF21_valve`    : Pre-registered paired filter experiment (E1 with AF21 top-20% fragility 50% long shrink)

Formal Live Promotion Criteria (pre-registered in manifest.json):
  - >= 250 brand-new forward trading days (strictly > 2026-11-30 discovery cutoff)
  - 20bp RT (10bp/side) net Sharpe > 0 and moving-block bootstrap 95% lower bound > 0
  - Positive across Leave-One-Sector-Out & Top-1-Commodity-Per-Sector deletion on the SAME ledger
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta
import hashlib
import json
import os
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import psycopg

from .analyst_deep_factors import (
    CONV_WEIGHT,
    LOCAL_TZ,
    NIGHT_CUTOFF,
    _inst_weighted_mean,
    _parse_dir,
    parse_leg_token,
)
from .long_horizon_cache import CACHE_PARQUET_PATH
from .report_data import PG_SERVICE_FILE, build_commodity_product_map, resolve_pit_available_at
from .unified_ledger import RiskCaps, apply_risk_caps, build_daily_target_weights

SHADOW_DIR = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/data/shadow_ledger_e1")
MANIFEST_PATH = SHADOW_DIR / "manifest.json"
SIGNALS_JSONL = SHADOW_DIR / "daily_signals.jsonl"
LATEST_CSV = SHADOW_DIR / "latest_shadow_weights.csv"

FROZEN_SPEC: dict[str, Any] = {
    "spec_version": "e1_shadow_frozen_20261206",
    "discovery_cutoff_day": "2026-11-30",
    "live_capital_allocation": 0.0,
    "mode": "ZERO_CAPITAL_SHADOW_ONLY",
    "books": {
        "E1_raw": {
            "terms": [
                ["AF05_policy_shock_intensity", 1.0],
                ["AF19_coverage_attention_shock", 1.0],
                ["AF09_calendar_pos_carry_vote", 1.0],
                ["AF13_wait_and_see_share", -1.0],
            ],
            "risk_caps": None,
            "filter_col": None,
        },
        "E1_shadow_capped": {
            "terms": [
                ["AF05_policy_shock_intensity", 1.0],
                ["AF19_coverage_attention_shock", 1.0],
                ["AF09_calendar_pos_carry_vote", 1.0],
                ["AF13_wait_and_see_share", -1.0],
            ],
            "risk_caps": {"max_gross": 1.0, "max_sym_abs": 0.05, "max_sector_gross": 0.25},
            "filter_col": None,
        },
        "E1_AF05_attr": {
            "terms": [["AF05_policy_shock_intensity", 1.0]],
            "risk_caps": None,
            "filter_col": None,
        },
        "E1_AF19_attr": {
            "terms": [["AF19_coverage_attention_shock", 1.0]],
            "risk_caps": None,
            "filter_col": None,
        },
        "E1_AF21_valve": {
            "terms": [
                ["AF05_policy_shock_intensity", 1.0],
                ["AF19_coverage_attention_shock", 1.0],
                ["AF09_calendar_pos_carry_vote", 1.0],
                ["AF13_wait_and_see_share", -1.0],
            ],
            "risk_caps": None,
            "filter_col": "AF21_conditionality_ratio",
            "filter_quantile": 0.80,
            "filter_shrink": 0.50,
        },
    },
    "execution_contract": {
        "pit_cutoff": "prev_trading_day 20:55 Asia/Shanghai (strictly <)",
        "rebalance_clock": "14:59 Asia/Shanghai executable close",
        "lag_trading_days": 1,
        "tranches_horizon_days": 5,
        "cost_schedules_bps_per_side": [5.0, 10.0],
    },
    "live_promotion_criteria": {
        "min_new_forward_trading_days": 250,
        "require_20bp_rt_net_positive": True,
        "require_block_bootstrap_ci95_lower_positive": True,
        "require_same_ledger_loso_positive": True,
    },
}


def _spec_sha256() -> str:
    return hashlib.sha256(json.dumps(FROZEN_SPEC, sort_keys=True).encode("utf-8")).hexdigest()


def ensure_manifest() -> dict[str, Any]:
    SHADOW_DIR.mkdir(parents=True, exist_ok=True)
    sha = _spec_sha256()
    if MANIFEST_PATH.exists():
        cur = json.loads(MANIFEST_PATH.read_text())
        if cur.get("spec_sha256") != sha:
            raise RuntimeError(
                f"Frozen E1 Shadow spec mismatch! Existing sha={cur.get('spec_sha256')} != current sha={sha}. "
                "Start a new forward experiment directory rather than mutating a registered Shadow ledger."
            )
        return cur
    manifest = {
        "registered_utc": datetime.now(ZoneInfo("UTC")).isoformat(),
        "spec_sha256": sha,
        "spec": FROZEN_SPEC,
    }
    tmp = MANIFEST_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(manifest, indent=2, ensure_ascii=False))
    tmp.replace(MANIFEST_PATH)
    return manifest


def compute_shadow_day_features(
    target_day: str,
    prev_trading_days: list[str],
    symbols: list[str],
    prod_to_sym: dict[str, tuple[str, str]],
    sym_to_prod: dict[str, tuple[str, str]],
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Query strictly PIT-bounded views (< prev_trading_day 20:55 CST) from PG `ima_reports` and compute E1 + AF21 features."""
    os.environ.setdefault("PGSERVICEFILE", str(PG_SERVICE_FILE))
    valid_syms = set(symbols)
    prev_td = prev_trading_days[-1]
    cutoff_dt = datetime.combine(date.fromisoformat(prev_td), NIGHT_CUTOFF, LOCAL_TZ)
    cutoff_ts = int(cutoff_dt.timestamp())
    # Look back 45 calendar days so 20-trading-day coverage history for AF19 is complete
    min_query_date = (date.fromisoformat(prev_trading_days[0]) - timedelta(days=10)).isoformat()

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
                (min_query_date, target_day),
            )
            for run_id, sha, rdate, fseen, savail, pdf_ct, pub_d, inst in cur:
                dt, _ = resolve_pit_available_at(savail, pdf_ct, fseen, pub_d, rdate)
                if dt is not None and int(dt.timestamp()) < cutoff_ts:
                    run_meta[run_id] = (sha, str(inst or "未知机构"), int(dt.timestamp()))

        by_sym: dict[str, list[tuple[int, str, str, str, float, str, bool]]] = defaultdict(list)
        cal_events: dict[str, list[tuple[int, float, str]]] = defaultdict(list)
        used_runs: set[str] = set()
        used_shas: set[str] = set()

        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT v.run_id, v.target_product, v.topic_slot, v.stance_type,
                       v.metric_direction, v.price_implication, v.derived_implication_v1,
                       v.strategy_action, v.condition_text, v.long_leg, v.short_leg
                FROM ima_reports.digest_v2_views v
                JOIN ima_reports.digest_v2_latest_runs r USING (run_id)
                LEFT JOIN ima_reports.digest_v2_report_identities i ON i.pdf_sha256 = r.pdf_sha256
                WHERE COALESCE(i.publish_date, r.report_date::text) >= %s
                  AND COALESCE(i.publish_date, r.report_date::text) <= %s
                  AND v.review_status IN ('verified', 'code_validated', 'pending')
                """,
                (min_query_date, target_day),
            )
            for run_id, tprod, tslot, stype, mdir, pimp, dimp, sact, ctxt, lleg, sleg in cur:
                meta = run_meta.get(run_id)
                if meta is None:
                    continue
                sha, inst, avail_ts = meta
                used_runs.add(run_id)
                used_shas.add(sha)

                # Calendar spread legs for AF09
                if lleg and sleg:
                    lsym, lm = parse_leg_token(lleg, prod_to_sym, valid_syms)
                    ssym, sm = parse_leg_token(sleg, prod_to_sym, valid_syms)
                    if lsym and ssym and lsym == ssym and lm is not None and sm is not None and lm != sm:
                        diff = sm - lm
                        pos = ((0 < diff <= 6) or (diff < -6)) if (lm <= 12 and sm <= 12) else (lm < sm)
                        cal_events[lsym].append((avail_ts, 1.0 if pos else -1.0, inst))

                pm = prod_to_sym.get(str(tprod or "").strip())
                if pm is None or pm[0] not in valid_syms:
                    continue
                sc = _parse_dir(pimp, dimp, mdir, str(tslot or "other"))
                by_sym[pm[0]].append((
                    avail_ts, inst, str(tslot or "other"), str(stype or "other"),
                    sc, str(sact or "none"), bool(ctxt and str(ctxt).strip()),
                ))

    # Build trailing 20-trading-day institution coverage baseline for AF19
    hist_cutoffs = [
        int(datetime.combine(date.fromisoformat(d), NIGHT_CUTOFF, LOCAL_TZ).timestamp())
        for d in prev_trading_days[-21:-1]
    ]
    w5_cur = cutoff_ts - 5 * 86400
    w10_cur = cutoff_ts - 10 * 86400
    w20_cur = cutoff_ts - 20 * 86400

    rows = []
    for sym in symbols:
        sec = sym_to_prod[sym][1]
        evs = sorted(by_sym.get(sym, []), key=lambda x: x[0])
        ts_arr = np.array([x[0] for x in evs], dtype=np.int64) if evs else np.array([], dtype=np.int64)
        hi = int(np.searchsorted(ts_arr, cutoff_ts, side="left"))
        lo5 = int(np.searchsorted(ts_arr, w5_cur, side="left"))
        lo20 = int(np.searchsorted(ts_arr, w20_cur, side="left"))
        sl5 = evs[lo5:hi]
        sl20 = evs[lo20:hi]

        # AF05: policy shock intensity
        af05 = float("nan")
        if len(sl5) >= 3 and len(sl20) >= 10:
            p5 = sum(1 for x in sl5 if x[2] == "policy") / len(sl5)
            p20 = sum(1 for x in sl20 if x[2] == "policy") / len(sl20)
            af05 = p5 - p20

        # AF19: coverage attention shock vs trailing 20 trading days
        n_inst5 = len({x[1] for x in sl5 if np.isfinite(x[4]) and x[3] != "risk_watch"})
        hist_counts = []
        for hc in hist_cutoffs:
            h_hi = int(np.searchsorted(ts_arr, hc, side="left"))
            h_lo = int(np.searchsorted(ts_arr, hc - 5 * 86400, side="left"))
            hist_counts.append(len({x[1] for x in evs[h_lo:h_hi] if np.isfinite(x[4]) and x[3] != "risk_watch"}))
        af19 = float("nan")
        if len(hist_counts) >= 15:
            arr = np.array(hist_counts, dtype=float)
            sd = float(np.std(arr))
            if sd > 0.25:
                af19 = float((n_inst5 - float(np.mean(arr))) / sd)

        # AF09: 10d calendar positive-carry vote
        af09 = float("nan")
        cevs = [x for x in cal_events.get(sym, []) if w10_cur <= x[0] < cutoff_ts]
        if cevs:
            by_i: dict[str, list[float]] = defaultdict(list)
            for _, dv, ins in cevs:
                by_i[ins].append(dv)
            vals = [float(np.mean(v)) for v in by_i.values()]
            af09 = float(np.sum(vals) / (len(vals) + 1.0))

        # AF13: wait_and_see share among active strategy views (5d)
        af13 = float("nan")
        if len(sl5) >= 3:
            acts = [x[5] for x in sl5 if x[5] != "none"]
            if len(acts) >= 2:
                af13 = float(sum(1 for a in acts if a == "wait_and_see") / len(acts))

        # AF21: conditionality ratio (5d)
        af21 = float(sum(1 for x in sl5 if x[6]) / len(sl5)) if len(sl5) >= 4 else float("nan")

        rows.append(
            {
                "trading_day": target_day,
                "symbol": sym,
                "sector": sec,
                "AF05_policy_shock_intensity": af05,
                "AF19_coverage_attention_shock": af19,
                "AF09_calendar_pos_carry_vote": af09,
                "AF13_wait_and_see_share": af13,
                "AF21_conditionality_ratio": af21,
            }
        )

    provenance = {
        "target_day": target_day,
        "pit_cutoff_cst": cutoff_dt.isoformat(),
        "n_unique_runs": len(used_runs),
        "n_unique_pdfs": len(used_shas),
        "runs_digest_sha256": hashlib.sha256(",".join(sorted(used_runs)).encode("utf-8")).hexdigest()[:16],
    }
    return pd.DataFrame(rows), provenance


def record_shadow_day(target_day: str, *, dry_run: bool = False) -> dict[str, Any]:
    manifest = ensure_manifest()
    df_mkt = pd.read_parquet(CACHE_PARQUET_PATH, columns=["trading_day", "symbol"])
    valid_syms = set(df_mkt["symbol"].unique())
    prod_to_sym, sym_to_prod = build_commodity_product_map(valid_syms)
    symbols = sorted(s for s in sym_to_prod if s in valid_syms)

    # Build weekday trading calendar up to target_day (combining market cache + weekdays after cache max)
    known_days = sorted(d for d in df_mkt["trading_day"].unique() if d < target_day)
    last_known = date.fromisoformat(known_days[-1])
    t_date = date.fromisoformat(target_day)
    cur = last_known + timedelta(days=1)
    while cur < t_date:
        if cur.weekday() < 5:
            known_days.append(cur.isoformat())
        cur += timedelta(days=1)
    prev_25 = known_days[-25:]

    feat_df, prov = compute_shadow_day_features(target_day, prev_25, symbols, prod_to_sym, sym_to_prod)
    sym_sector = dict(zip(feat_df["symbol"], feat_df["sector"]))

    book_weights: dict[str, dict[str, float]] = {}
    book_checks: dict[str, dict[str, Any]] = {}
    for bname, bspec in FROZEN_SPEC["books"].items():
        terms = [(c, float(w)) for c, w in bspec["terms"]]
        fcol = bspec.get("filter_col")
        tw = build_daily_target_weights(
            feat_df,
            terms,
            sector_neutral=True,
            min_assets=8,
            filter_col=fcol,
            filter_quantile=float(bspec.get("filter_quantile", 0.80)),
            filter_shrink=float(bspec.get("filter_shrink", 0.50)),
        ).get(target_day, {})
        if bspec.get("risk_caps"):
            rc = RiskCaps(**bspec["risk_caps"])
            tw = apply_risk_caps(tw, sym_sector, rc)
        book_weights[bname] = {k: round(v, 6) for k, v in sorted(tw.items())}
        # Verify risk invariants
        sec_net: dict[str, float] = defaultdict(float)
        sec_gross: dict[str, float] = defaultdict(float)
        for s, w in tw.items():
            sc = sym_sector.get(s, "其他")
            sec_net[sc] += w
            sec_gross[sc] += abs(w)
        book_checks[bname] = {
            "n_pos": len(tw),
            "gross": round(sum(abs(v) for v in tw.values()), 4),
            "net": round(sum(tw.values()), 6),
            "max_sym_abs": round(max((abs(v) for v in tw.values()), default=0.0), 4),
            "max_sec_gross": round(max(sec_gross.values(), default=0.0), 4),
            "max_sec_abs_net": round(max((abs(v) for v in sec_net.values()), default=0.0), 6),
        }

    entry = {
        "recorded_utc": datetime.now(ZoneInfo("UTC")).isoformat(),
        "spec_sha256": manifest["spec_sha256"],
        "trading_day": target_day,
        "provenance": prov,
        "checks": book_checks,
        "books": book_weights,
    }

    if not dry_run:
        # Idempotent append: if trading_day already recorded, do NOT overwrite existing frozen forward signal!
        existing_days: set[str] = set()
        if SIGNALS_JSONL.exists():
            for line in SIGNALS_JSONL.read_text().splitlines():
                if line.strip():
                    existing_days.add(json.loads(line)["trading_day"])
        if target_day not in existing_days:
            with SIGNALS_JSONL.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
            entry["ledger_write_status"] = "appended_new_day"
        else:
            entry["ledger_write_status"] = "already_recorded_preserved_immutable"

        # Always refresh human-readable latest CSV snapshot for easy inspection
        csv_rows = []
        for sym in symbols:
            w_raw = book_weights["E1_raw"].get(sym, 0.0)
            w_cap = book_weights["E1_shadow_capped"].get(sym, 0.0)
            w_val = book_weights["E1_AF21_valve"].get(sym, 0.0)
            if any(abs(x) > 1e-6 for x in (w_raw, w_cap, w_val)):
                csv_rows.append(
                    {
                        "trading_day": target_day,
                        "symbol": sym,
                        "product": sym_to_prod[sym][0],
                        "sector": sym_to_prod[sym][1],
                        "E1_raw_w": w_raw,
                        "E1_shadow_capped_w": w_cap,
                        "E1_AF21_valve_w": w_val,
                        "E1_AF05_attr_w": book_weights["E1_AF05_attr"].get(sym, 0.0),
                        "E1_AF19_attr_w": book_weights["E1_AF19_attr"].get(sym, 0.0),
                    }
                )
        pd.DataFrame(csv_rows).sort_values("E1_shadow_capped_w", ascending=False).to_csv(LATEST_CSV, index=False)
    else:
        entry["ledger_write_status"] = "dry_run"

    return entry


def main() -> None:
    p = argparse.ArgumentParser(description="Pre-registered Frozen E1 Zero-Capital Forward Shadow Ledger")
    p.add_argument("--asof", required=True, help="Target forward trading day YYYY-MM-DD (e.g. 2026-12-01)")
    p.add_argument("--dry-run", action="store_true", help="Compute signals & risk checks without writing JSONL/CSV")
    args = p.parse_args()
    res = record_shadow_day(args.asof, dry_run=args.dry_run)
    print(json.dumps({k: v for k, v in res.items() if k != "books"}, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
