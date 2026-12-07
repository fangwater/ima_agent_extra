#!/usr/bin/env python3
"""Fetch and export pure, clean 2023-06-20..2026-12-04 GFEX official daily registered warrants.

- Fetches all 839 mainland trading days (2023-06-20..2026-12-04) from GFEX official public POST API
  `http://www.gfex.com.cn/u/interfacesWebTdWbillWeeklyQuotes/loadList` (resumable, SHA-256 archived).
- Strictly validates per-day detail sums == product subtotal and sum(subtotals) == grand total.
- Strictly cross-checks 100% exact match against PG 5435 `analysis_silicon_chart_values` AND PG 5433
  Eastmoney `cn_warrant_daily` (both READ ONLY).
- Outputs pure raw data tables with ZERO derived factors, ZERO audit columns, ZERO null cells in long tables.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import pandas as pd
import psycopg

ROOT = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra")
ARCHIVE_DIR = ROOT / "data/fundamental_research/gfex_stock_2023_2026"
RAW_DIR = ARCHIVE_DIR / "raw"
OUT_DIR = ROOT / "data/fundamental_research/gfex_warrants_2023_2026"

SHFE_DIRS = [
    ROOT / "data/fundamental_research/shfe_stock_20261119",
    ROOT / "data/fundamental_research/shfe_stock_2020_2026",
]

GFEX_URL = "http://www.gfex.com.cn/u/interfacesWebTdWbillWeeklyQuotes/loadList"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120.0 Safari/537.36",
    "Referer": "http://www.gfex.com.cn/",
    "Content-Type": "application/x-www-form-urlencoded",
}

PG5433_DSN = (
    "postgresql:///market_metadata"
    "?host=%2Fmnt%2Fnvme-raid0-28t%2Ffanghaizhou%2Fpostgresql%2Fdomestic_futures%2F16%2Frun"
    "&port=5433&user=u171"
)
PG5435_SERVICE_FILE = ROOT / "postgresql/pg_service.conf"

PROD_CN = {
    "SI": "工业硅",
    "LC": "碳酸锂",
    "PS": "多晶硅",
    "PT": "铂",
    "PD": "钯",
}


def get_trading_days() -> list[str]:
    # Exact verified mainland China futures trading days from our 1,678-day SHFE archive
    days = set()
    for folder in SHFE_DIRS:
        if folder.exists():
            for p in folder.glob("20*.json"):
                if "2023-06-20" <= p.stem <= "2026-12-04":
                    days.add(p.stem)
    return sorted(days)


def fetch_one_day(day: str) -> tuple[str, str, str | None]:
    receipt_path = ARCHIVE_DIR / f"{day}.json"
    if receipt_path.exists():
        return day, "reused", None

    compact = day.replace("-", "")
    payload = urlencode({"gen_date": compact, "variety": ""}).encode()
    last_err: str | None = None
    for attempt in range(4):
        try:
            req = Request(GFEX_URL, data=payload, headers=HEADERS)
            with urlopen(req, timeout=20) as resp:
                if resp.status != 200:
                    raise ValueError(f"HTTP {resp.status}")
                raw = resp.read(2_000_001)
            d = json.loads(raw.decode("utf-8"))
            if "data" not in d or not isinstance(d["data"], list):
                raise ValueError(f"Unexpected GFEX JSON payload keys: {list(d.keys())}")
            sha = hashlib.sha256(raw).hexdigest()
            raw_path = RAW_DIR / f"{sha}.json"
            if not raw_path.exists():
                tmp_r = RAW_DIR / f".{sha}.tmp"
                tmp_r.write_bytes(raw)
                tmp_r.replace(raw_path)
            meta = {
                "source_url": GFEX_URL,
                "gen_date": compact,
                "raw_path": str(raw_path.relative_to(ROOT)),
                "source_sha256": sha,
                "retrieved_at": datetime.now(timezone.utc).isoformat(),
            }
            tmp_m = ARCHIVE_DIR / f".{day}.json.tmp"
            tmp_m.write_text(json.dumps(meta, ensure_ascii=False, indent=2))
            tmp_m.replace(receipt_path)
            return day, "fetched", None
        except (HTTPError, URLError, TimeoutError, OSError, ValueError, json.JSONDecodeError) as exc:
            last_err = f"{type(exc).__name__}: {exc}"
            time.sleep(0.5 * (attempt + 1))
    return day, "error", last_err


def parse_gfex_day(raw: bytes, trade_date: str) -> tuple[list[dict], list[dict], int]:
    d = json.loads(raw.decode("utf-8"))
    rows = d.get("data") or []
    summary_rows = []
    detail_rows = []
    subtotals: dict[str, tuple[int, int]] = {}
    detail_sums: dict[str, int] = {}
    grand_total: int | None = None
    non_empty_trademark = 0

    for r in rows:
        var_code = str(r.get("varietyOrder") or "").strip().upper()
        var_name = str(r.get("variety") or "").strip()
        wh = str(r.get("whAbbr") or "").strip()
        tm = str(r.get("trademarkName") or "").strip()
        if tm:
            non_empty_trademark += 1

        qty = r.get("wbillQty")
        diff = r.get("diff")
        last_qty = r.get("lastWbillQty")

        if var_name == "总计":
            if qty is not None:
                grand_total = int(qty)
            continue

        if var_name.endswith("小计"):
            if not var_code:
                raise ValueError(f"Missing varietyOrder on subtotal {r} {trade_date}")
            if qty is None:
                continue
            q_int = int(qty)
            d_int = int(diff) if diff is not None else (q_int - int(last_qty or 0))
            subtotals[var_code] = (q_int, d_int)
            summary_rows.append(
                {
                    "trade_date": trade_date,
                    "exchange": "XGFE",
                    "product": var_code,
                    "product_cn": PROD_CN.get(var_code, var_name.removesuffix("小计")),
                    "warrant_qty": q_int,
                    "daily_change": d_int,
                    "unit": "手",
                }
            )
            continue

        # Detail warehouse/factory row
        if not var_code or not wh:
            raise ValueError(f"Unexpected GFEX detail row on {trade_date}: {r}")
        q_int = int(qty)
        d_int = int(diff) if diff is not None else (q_int - int(last_qty or 0))
        detail_sums[var_code] = detail_sums.get(var_code, 0) + q_int
        detail_rows.append(
            {
                "trade_date": trade_date,
                "exchange": "XGFE",
                "product": var_code,
                "product_cn": PROD_CN.get(var_code, var_name),
                "warehouse_name": wh,
                "warrant_qty": q_int,
                "daily_change": d_int,
                "unit": "手",
            }
        )

    # Strict arithmetic verification
    for prod, (sub_q, _) in subtotals.items():
        det_q = detail_sums.get(prod, 0)
        if det_q != sub_q:
            raise ValueError(f"GFEX detail sum mismatch {prod} {trade_date}: det={det_q} != sub={sub_q}")
    if grand_total is not None:
        sum_subs = sum(v[0] for v in subtotals.values())
        if sum_subs != grand_total:
            raise ValueError(f"GFEX grand total mismatch {trade_date}: sum_subs={sum_subs} != grand={grand_total}")

    return summary_rows, detail_rows, non_empty_trademark


def main() -> None:
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    days = get_trading_days()
    counts: dict[str, int] = {}
    errors: list[dict[str, str]] = []
    t0 = time.time()
    done = 0

    with ThreadPoolExecutor(max_workers=6) as pool:
        futs = [pool.submit(fetch_one_day, d) for d in days]
        for fut in as_completed(futs):
            day, status, err = fut.result()
            counts[status] = counts.get(status, 0) + 1
            if err:
                errors.append({"date": day, "error": err})
            done += 1
            if done % 200 == 0 or done == len(days):
                print(f"GFEX fetch {done}/{len(days)} ({time.time() - t0:.1f}s) | {counts}", flush=True)

    receipt = {
        "calendar_days": len(days),
        "range": [days[0], days[-1]],
        "elapsed_sec": round(time.time() - t0, 1),
        "counts": counts,
        "errors": sorted(errors, key=lambda x: x["date"]),
    }
    (ARCHIVE_DIR / "fetch_receipt.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2))
    assert not errors, f"GFEX fetch had errors: {errors[:5]}"

    # Parse all archived days
    all_summary = []
    all_detail = []
    tm_nonempty_total = 0
    for day in days:
        meta = json.loads((ARCHIVE_DIR / f"{day}.json").read_text())
        raw = (ROOT / meta["raw_path"]).read_bytes()
        s_rows, d_rows, tm_cnt = parse_gfex_day(raw, day)
        all_summary.extend(s_rows)
        all_detail.extend(d_rows)
        tm_nonempty_total += tm_cnt

    df_sum = (
        pd.DataFrame(all_summary)
        .sort_values(["trade_date", "product"])
        .reset_index(drop=True)
    )
    df_det = (
        pd.DataFrame(all_detail)
        .sort_values(["trade_date", "product", "warehouse_name"])
        .reset_index(drop=True)
    )

    # Zero-null & uniqueness assertions
    assert int(df_sum.isna().sum().sum()) == 0, "Nulls in GFEX summary"
    assert int(df_det.isna().sum().sum()) == 0, "Nulls in GFEX detail"
    assert int((df_det["warehouse_name"].astype(str).str.strip() == "").sum()) == 0, "Empty warehouse_name"
    assert not df_sum.duplicated(["trade_date", "product"]).any(), "Duplicate keys in GFEX summary"

    # Cross-check 1: vs PG 5433 Eastmoney (all XGFE rows)
    with psycopg.connect(PG5433_DSN) as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        em_pg = {
            (r[0], str(r[1])): int(round(r[2]))
            for r in conn.execute(
                "SELECT product, trade_date, warrant_qty FROM commodity_fundamentals.cn_warrant_daily "
                "WHERE is_latest AND exchange='XGFE'"
            ).fetchall()
        }
    local_map = {(r.product, r.trade_date): int(r.warrant_qty) for r in df_sum.itertuples(index=False)}
    ov_em = sorted(set(em_pg) & set(local_map))
    em_diffs = [k for k in ov_em if em_pg[k] != local_map[k]]
    assert len(em_diffs) == 0, f"GFEX vs Eastmoney diffs: {em_diffs[:5]}"

    # Cross-check 2: vs PG 5435 analysis_silicon_chart_values
    os.environ["PGSERVICEFILE"] = str(PG5435_SERVICE_FILE)
    with psycopg.connect(service="ima_reports") as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        pg5435 = {
            (r[0], str(r[1])): int(r[2])
            for r in conn.execute(
                "SELECT upper(split_part(s.code, '_', 2)), v.axis_date, v.value::bigint "
                "FROM ima_reports.analysis_silicon_chart_series s "
                "JOIN ima_reports.analysis_silicon_chart_values v ON v.series_id = s.id "
                "WHERE s.code LIKE 'gfex_%_warehouse_receipts'"
            ).fetchall()
        }
    ov_pg = sorted(set(pg5435) & set(local_map))
    pg_diffs = [k for k in ov_pg if pg5435[k] != local_map[k]]
    assert len(pg_diffs) == 0, f"GFEX vs PG5435 diffs: {pg_diffs[:5]}"

    # Write clean tables (pure raw data, 0 derived/audit columns)
    wide = df_sum.pivot(index="trade_date", columns="product", values="warrant_qty").sort_index()

    df_sum.to_parquet(OUT_DIR / "gfex_warrant_summary_2023_2026.parquet", index=False)
    df_sum.to_csv(OUT_DIR / "gfex_warrant_summary_2023_2026.csv", index=False)
    df_det.to_parquet(OUT_DIR / "gfex_warrant_detail_2023_2026.parquet", index=False)
    df_det.to_csv(OUT_DIR / "gfex_warrant_detail_2023_2026.csv", index=False)
    wide.to_csv(OUT_DIR / "gfex_warrant_wide_2023_2026.csv")

    prod_rows = []
    for prod, g in df_sum.groupby("product", sort=True):
        gd = df_det[df_det["product"] == prod]
        last = g.iloc[-1]
        prod_rows.append(
            {
                "exchange": "XGFE",
                "product": prod,
                "product_cn": last["product_cn"],
                "unit": last["unit"],
                "trading_days": int(len(g)),
                "min_date": str(g["trade_date"].min()),
                "max_date": str(g["trade_date"].max()),
                "n_warehouses": int(gd["warehouse_name"].nunique()),
                "detail_rows": int(len(gd)),
                "latest_qty": int(last["warrant_qty"]),
                "latest_daily_change": int(last["daily_change"]),
            }
        )
    pd.DataFrame(prod_rows).to_csv(OUT_DIR / "summary_by_product.csv", index=False)

    print("=== CLEAN 2023-2026 GFEX EXPORT COMPLETE ===")
    print(f"Trading days fetched: {len(days)} ({days[0]} .. {days[-1]}) | Products: {df_sum['product'].nunique()}")
    print(f"Summary rows (0 nulls): {len(df_sum):,}")
    print(f"Warehouse detail rows (0 nulls): {len(df_det):,} ({df_det['warehouse_name'].nunique()} unique warehouses)")
    print(f"Non-empty trademarkName rows across history: {tm_nonempty_total}")
    print(f"Verification: Eastmoney overlap {len(ov_em)}/{len(ov_em)} exact | PG5435 overlap {len(ov_pg)}/{len(ov_pg)} exact")


if __name__ == "__main__":
    main()
