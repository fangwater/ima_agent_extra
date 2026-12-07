#!/usr/bin/env python3
"""Politely download and archive missing official SHFE/INE dailystock snapshots (2020-01-02..2026-12-04).

- Leaves existing immutable `data/fundamental_research/shfe_stock_20261119/` untouched (reuses its 828 days).
- Stores newly fetched raw bytes + SHA-256 receipts under `data/fundamental_research/shfe_stock_2020_2026/`.
- Strictly verifies response date identity before persisting; never fabricates values on HTTP 404/errors.
- Resumable and idempotent.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import pandas as pd
import psycopg

ROOT = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra")
EXISTING_DIR = ROOT / "data/fundamental_research/shfe_stock_20261119"
ARCHIVE_DIR = ROOT / "data/fundamental_research/shfe_stock_2020_2026"
RAW_DIR = ARCHIVE_DIR / "raw"

STOCK_JSON = "https://www.shfe.com.cn/data/tradedata/future/dailydata/{}dailystock.dat"
STOCK_HTML = "https://www.shfe.com.cn/data/tradedata/future/stockdata/dailystock_{}/ZH/all.html"

PG5433_DSN = (
    "postgresql:///market_metadata"
    "?host=%2Fmnt%2Fnvme-raid0-28t%2Ffanghaizhou%2Fpostgresql%2Fdomestic_futures%2F16%2Frun"
    "&port=5433&user=u171"
)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120.0 Safari/537.36",
    "Referer": "https://www.shfe.com.cn/reports/tradedata/dailyandweeklydata/",
}


def build_calendar() -> list[str]:
    df = pd.read_parquet(
        ROOT / "data/fundamental_research/cn_daily_panel_2019_2026_v1.parquet",
        columns=["trading_day"],
    )
    cal = set(df["trading_day"].astype(str))
    with psycopg.connect(PG5433_DSN) as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        cal |= {
            str(r[0])
            for r in conn.execute(
                "SELECT DISTINCT trade_date FROM commodity_fundamentals.cn_warrant_daily "
                "WHERE is_latest AND exchange='XSGE'"
            ).fetchall()
        }
    return sorted(d for d in cal if "2020-01-02" <= d <= "2026-12-04")


def validate_payload(raw: bytes, day: str) -> str:
    compact = day.replace("-", "")
    if raw.lstrip().startswith(b"{"):
        d = json.loads(raw, parse_float=str)
        if d.get("o_code") not in ("0", 0, "0000") or d.get("o_tradingday") != compact:
            raise ValueError(f"JSON date mismatch: o_code={d.get('o_code')} o_tradingday={d.get('o_tradingday')}")
        if not isinstance(d.get("o_cursor"), list) or not d["o_cursor"]:
            raise ValueError("Empty o_cursor in SHFE JSON")
        return "dat"
    txt = raw.decode("utf-8-sig", errors="replace")
    if day not in txt[:1200]:
        raise ValueError(f"HTML header missing date {day}")
    return "html"


def fetch_one_day(day: str) -> tuple[str, str, str | None]:
    if (EXISTING_DIR / f"{day}.json").exists():
        return day, "reused_20261119", None
    receipt_path = ARCHIVE_DIR / f"{day}.json"
    if receipt_path.exists():
        return day, "reused_2020_2026", None

    compact = day.replace("-", "")
    urls = (STOCK_JSON.format(compact), STOCK_HTML.format(compact)) if day < "2025-06-30" else (
        STOCK_HTML.format(compact),
        STOCK_JSON.format(compact),
    )

    last_err: str | None = None
    for url in urls:
        for attempt in range(3):
            try:
                req = Request(url, headers=HEADERS)
                with urlopen(req, timeout=20) as resp:
                    if resp.status != 200:
                        raise ValueError(f"HTTP {resp.status}")
                    raw = resp.read(2_000_001)
                if len(raw) > 2_000_000:
                    raise ValueError(f"Unexpected payload size {len(raw)}")
                fmt = validate_payload(raw, day)
                sha = hashlib.sha256(raw).hexdigest()
                raw_path = RAW_DIR / f"{sha}.dat"
                if not raw_path.exists():
                    tmp_raw = RAW_DIR / f".{sha}.tmp"
                    tmp_raw.write_bytes(raw)
                    tmp_raw.replace(raw_path)
                meta = {
                    "source_url": url,
                    "raw_path": str(raw_path.relative_to(ROOT)),
                    "source_sha256": sha,
                    "format": fmt,
                    "retrieved_at": datetime.now(timezone.utc).isoformat(),
                }
                tmp_meta = ARCHIVE_DIR / f".{day}.json.tmp"
                tmp_meta.write_text(json.dumps(meta, ensure_ascii=False, indent=2))
                tmp_meta.replace(receipt_path)
                return day, f"fetched_{fmt}", None
            except HTTPError as exc:
                last_err = f"HTTP {exc.code} ({url})"
                if exc.code == 404:
                    break  # try fallback url, don't retry 404
                time.sleep(0.5 * (attempt + 1))
            except (URLError, TimeoutError, OSError, ValueError) as exc:
                last_err = f"{type(exc).__name__}: {exc}"
                time.sleep(0.6 * (attempt + 1))

    if last_err and "HTTP 404" in last_err:
        return day, "http_404", last_err
    return day, "error", last_err


def main() -> None:
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    cal = build_calendar()
    counts: dict[str, int] = {}
    not_found: list[dict[str, str]] = []
    errors: list[dict[str, str]] = []

    t0 = time.time()
    done = 0
    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = [pool.submit(fetch_one_day, d) for d in cal]
        for fut in as_completed(futs):
            day, status, err = fut.result()
            counts[status] = counts.get(status, 0) + 1
            if status == "http_404":
                not_found.append({"date": day, "detail": err or ""})
            elif status == "error":
                errors.append({"date": day, "detail": err or ""})
            done += 1
            if done % 200 == 0 or done == len(cal):
                print(f"Progress {done}/{len(cal)} ({time.time() - t0:.1f}s) | counts={counts}", flush=True)

    receipt = {
        "calendar_days": len(cal),
        "range": [cal[0], cal[-1]],
        "elapsed_sec": round(time.time() - t0, 1),
        "counts": counts,
        "http_404_dates": sorted(not_found, key=lambda x: x["date"]),
        "errors": sorted(errors, key=lambda x: x["date"]),
    }
    (ARCHIVE_DIR / "fetch_receipt.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2))
    print("=== FETCH COMPLETE ===")
    print(json.dumps(receipt, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
