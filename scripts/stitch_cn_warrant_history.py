#!/usr/bin/env python3
"""Deterministically parse, audit, and stitch domestic 5-exchange daily registered warrants.

Sources (strictly READ-ONLY):
  1. Local official SHFE/INE dailystock archive (`data/fundamental_research/shfe_stock_20261119/`,
     828 trading days, 2023-06-19..2026-11-18, covering all 24 XSGE+XSIE products, with exact
     warehouse vs factory breakdown verified against row-level sums).
  2. Local PostgreSQL 5435 (`ima_reports.analysis_silicon_chart_values`) official GFEX warrants
     (5 XGFE products: SI/LC/PS/PT/PD, 2023-06-20..2026-11-11).
  3. Local PostgreSQL 5433 (`market_metadata.commodity_fundamentals.cn_warrant_daily`) Eastmoney
     5-exchange daily warrants (`RPT_FUTU_STOCKDATA`, 79 products across XDCE/XGFE/XSGE/XSIE/XZCE,
     up to 2026-12-04).

Key methodological safeguard (empirically audited on overlap):
  Eastmoney `RPT_FUTU_STOCKDATA` reports ONLY `仓库` (warehouse) warrants for SHFE/INE products
  that split `仓库` vs `厂库` (e.g., AO, BR, BU, HC, LU, NR, OP, RB, SP, SS). Mixing
  `warehouse + factory` before 2026-11-18 with `warehouse`-only after 2026-11-18 would create a
  false structural drop. Therefore this script preserves BOTH:
    - `warrant_qty_aligned`: scope-consistent series matched to Eastmoney (`warehouse` for split
      SHFE/INE products, official total for all others), seamlessly stitched through 2026-12-04.
    - `warehouse_qty`, `factory_qty`, `total_official_qty`: full official SHFE/INE breakdown
      (explicitly NULL when factory warrants are unobserved on post-archive Eastmoney-only days).
"""
from __future__ import annotations

import csv
from datetime import date, timedelta
from decimal import Decimal
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
from typing import Any

import pandas as pd
import psycopg

ROOT = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra")
SHFE_DIR = ROOT / "data/fundamental_research/shfe_stock_20261119"
OUT_DIR = ROOT / "data/fundamental_research/cn_warrant_stitched_2023_2026"

PG5433_DSN = (
    "postgresql:///market_metadata"
    "?host=%2Fmnt%2Fnvme-raid0-28t%2Ffanghaizhou%2Fpostgresql%2Fdomestic_futures%2F16%2Frun"
    "&port=5433&user=u171"
)
PG5435_SERVICE_FILE = ROOT / "postgresql/pg_service.conf"

# Exact deterministic mapping of every SHFE/INE dailystock section label -> (exchange, product, scope, unit)
SHFE_SECTION_MAP: dict[str, tuple[str, str, str, str]] = {
    "铸造铝合金": ("XSGE", "AD", "combined", "吨"),
    "白银": ("XSGE", "AG", "combined", "千克"),
    "铝": ("XSGE", "AL", "combined", "吨"),
    "氧化铝仓库": ("XSGE", "AO", "warehouse", "吨"),
    "氧化铝厂库": ("XSGE", "AO", "factory", "吨"),
    "黄金": ("XSGE", "AU", "combined", "千克"),
    "丁二烯橡胶仓库": ("XSGE", "BR", "warehouse", "吨"),
    "丁二烯橡胶厂库": ("XSGE", "BR", "factory", "吨"),
    "石油沥青仓库": ("XSGE", "BU", "warehouse", "吨"),
    "石油沥青厂库": ("XSGE", "BU", "factory", "吨"),
    "铜": ("XSGE", "CU", "combined", "吨"),
    "燃料油": ("XSGE", "FU", "combined", "吨"),
    "热轧卷板": ("XSGE", "HC", "combined", "吨"),
    "热轧卷板仓库": ("XSGE", "HC", "warehouse", "吨"),
    "热轧卷板厂库": ("XSGE", "HC", "factory", "吨"),
    "镍": ("XSGE", "NI", "combined", "吨"),
    "胶版印刷纸仓库": ("XSGE", "OP", "warehouse", "吨"),
    "胶版印刷纸厂库": ("XSGE", "OP", "factory", "吨"),
    "铅": ("XSGE", "PB", "combined", "吨"),
    "螺纹钢仓库": ("XSGE", "RB", "warehouse", "吨"),
    "螺纹钢厂库": ("XSGE", "RB", "factory", "吨"),
    "天然橡胶": ("XSGE", "RU", "combined", "吨"),
    "锡": ("XSGE", "SN", "combined", "吨"),
    "纸浆仓库": ("XSGE", "SP", "warehouse", "吨"),
    "纸浆厂库": ("XSGE", "SP", "factory", "吨"),
    "不锈钢仓库": ("XSGE", "SS", "warehouse", "吨"),
    "不锈钢厂库": ("XSGE", "SS", "factory", "吨"),
    "线材": ("XSGE", "WR", "combined", "吨"),
    "锌": ("XSGE", "ZN", "combined", "吨"),
    "铜BC": ("XSIE", "BC", "combined", "吨"),
    "低硫燃料油仓库": ("XSIE", "LU", "warehouse", "吨"),
    "低硫燃料油厂库": ("XSIE", "LU", "factory", "吨"),
    "20号胶": ("XSIE", "NR", "combined", "吨"),
    "20号胶仓库": ("XSIE", "NR", "warehouse", "吨"),
    "20号胶厂库": ("XSIE", "NR", "factory", "吨"),
    "中质含硫原油": ("XSIE", "SC", "combined", "桶"),
}

WGHTUNIT_TO_CN = {"1": "千克", "2": "吨", "3": "桶"}
HTML_UNIT_TO_CN = {"单位：千克": "千克", "单位：吨": "吨", "单位：桶": "桶"}


class _ShfeHtmlTableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.rows: list[tuple[set[str], list[str]]] = []
        self._classes: set[str] = set()
        self._cells: list[str] = []
        self._cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "tr":
            self._classes = set((dict(attrs).get("class") or "").split())
            self._cells = []
        elif tag == "td":
            self._cell = []

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "td" and self._cell is not None:
            self._cells.append("".join(self._cell).strip())
            self._cell = None
        elif tag == "tr" and self._cells:
            self.rows.append((self._classes, self._cells))
        elif tag == "table":
            self.rows.append(({"end_table"}, []))


def _clean_label(text: str) -> str:
    return text.translate(str.maketrans("", "", "()（）")).strip()


def _parse_num(val: Any) -> Decimal:
    s = str(val).strip().replace(",", "")
    if not re.fullmatch(r"-?[0-9]+(\.[0-9]+)?", s):
        raise ValueError(f"Non-numeric warrant value: {val!r}")
    return Decimal(s)


def _to_py_num(d: Decimal | None) -> int | float | None:
    if d is None:
        return None
    if d == d.to_integral_value():
        return int(d)
    return float(d)


def _parse_shfe_day(raw: bytes, trade_date: str) -> dict[tuple[str, str], dict[str, Any]]:
    """Parse one SHFE/INE dailystock snapshot (.dat JSON or .html) for ALL products."""
    per_prod: dict[tuple[str, str], dict[str, Any]] = {}

    if raw.lstrip().startswith(b"{"):
        data = json.loads(raw, parse_float=str)
        if data.get("o_code") not in ("0", 0, "0000") or data.get("o_tradingday") != trade_date.replace("-", ""):
            raise ValueError(f"SHFE JSON date mismatch on {trade_date}: {data.get('o_tradingday')}")
        sections: dict[str, dict[str, Any]] = {}
        for row in data["o_cursor"]:
            raw_name = row["VARNAME"].split("$$")[0].strip()
            key_name = _clean_label(raw_name)
            if key_name not in SHFE_SECTION_MAP:
                raise ValueError(f"Unmapped SHFE JSON product {raw_name!r} on {trade_date}")
            ex, prod, scope, expected_unit = SHFE_SECTION_MAP[key_name]
            unit = WGHTUNIT_TO_CN.get(str(row.get("WGHTUNIT")))
            if unit != expected_unit:
                raise ValueError(f"Unit mismatch for {key_name} on {trade_date}: {unit} != {expected_unit}")
            sec = sections.setdefault(
                key_name,
                {"ex": ex, "prod": prod, "scope": scope, "unit": unit, "totals": [], "details": [], "chg_totals": [], "chg_details": []},
            )
            wh_name = row["WHABBRNAME"].split("$$")[0].strip()
            qty = _parse_num(row["WRTWGHTS"])
            chg = _parse_num(row.get("WRTCHANGE", 0))
            if wh_name == "总计":
                sec["totals"].append(qty)
                sec["chg_totals"].append(chg)
            elif str(row.get("ROWSTATUS")) == "0":
                sec["details"].append(qty)
                sec["chg_details"].append(chg)

        for key_name, sec in sections.items():
            if len(sec["totals"]) == 1:
                total_qty = sec["totals"][0]
                total_chg = sec["chg_totals"][0]
                if sec["details"] and sum(sec["details"]) != total_qty:
                    raise ValueError(f"SHFE JSON sum mismatch {key_name} {trade_date}: {total_qty} != {sum(sec['details'])}")
            elif len(sec["totals"]) == 0 and sec["details"]:
                total_qty = sum(sec["details"])
                total_chg = sum(sec["chg_details"])
            else:
                raise ValueError(f"Unexpected SHFE JSON totals for {key_name} {trade_date}: {sec}")
            entry = per_prod.setdefault((sec["ex"], sec["prod"]), {"unit": sec["unit"], "scopes": {}, "scope_chgs": {}})
            entry["scopes"][sec["scope"]] = total_qty
            entry["scope_chgs"][sec["scope"]] = total_chg
        return per_prod

    # HTML format (2025-11-13 onward)
    parser = _ShfeHtmlTableParser()
    parser.feed(raw.decode("utf-8-sig"))
    if not parser.rows or not parser.rows[0][1][0].startswith(trade_date + " "):
        raise ValueError(f"SHFE HTML date mismatch on {trade_date}: {parser.rows[:1]}")

    sections = {}
    current: str | None = None
    for classes, values in parser.rows:
        if "end_table" in classes:
            current = None
        elif "special_row_type" in classes:
            key_name = _clean_label(values[0])
            if key_name not in SHFE_SECTION_MAP:
                raise ValueError(f"Unmapped SHFE HTML product {values[0]!r} on {trade_date}")
            ex, prod, scope, expected_unit = SHFE_SECTION_MAP[key_name]
            unit_raw = values[1].strip() if len(values) > 1 else ""
            unit = HTML_UNIT_TO_CN.get(unit_raw)
            if unit != expected_unit:
                raise ValueError(f"SHFE HTML unit mismatch {key_name} {trade_date}: {unit_raw!r}")
            current = key_name
            if current in sections:
                raise ValueError(f"Duplicate SHFE HTML section {current} on {trade_date}")
            sections[current] = {
                "ex": ex,
                "prod": prod,
                "scope": scope,
                "unit": unit,
                "totals": [],
                "subtotals": [],
                "details": [],
                "chg_totals": [],
                "chg_subtotals": [],
                "chg_details": [],
            }
        elif current and "tdBorder" in classes:
            sec = sections[current]
            qty = _parse_num(values[-2])
            chg = _parse_num(values[-1])
            if "isTotal" not in classes:
                sec["details"].append(qty)
                sec["chg_details"].append(chg)
            elif values[0] == "总计":
                sec["totals"].append(qty)
                sec["chg_totals"].append(chg)
            elif values[0] == "合计":
                sec["subtotals"].append(qty)
                sec["chg_subtotals"].append(chg)

    for key_name, sec in sections.items():
        sum_det = sum(sec["details"])
        sum_chg = sum(sec["chg_details"])
        if len(sec["totals"]) == 1:
            total_qty = sec["totals"][0]
            total_chg = sec["chg_totals"][0]
            if sec["details"] and sum_det != total_qty:
                raise ValueError(f"SHFE HTML total mismatch {key_name} {trade_date}: {total_qty} != {sum_det}")
        elif len(sec["totals"]) == 0 and len(sec["subtotals"]) == 1:
            total_qty = sec["subtotals"][0]
            total_chg = sec["chg_subtotals"][0]
            if sec["details"] and sum_det != total_qty:
                raise ValueError(f"SHFE HTML subtotal mismatch {key_name} {trade_date}: {total_qty} != {sum_det}")
        elif len(sec["totals"]) == 0 and len(sec["subtotals"]) == 0:
            total_qty = sum_det
            total_chg = sum_chg
        else:
            raise ValueError(f"Ambiguous SHFE HTML totals for {key_name} {trade_date}: {sec}")
        entry = per_prod.setdefault((sec["ex"], sec["prod"]), {"unit": sec["unit"], "scopes": {}, "scope_chgs": {}})
        entry["scopes"][sec["scope"]] = total_qty
        entry["scope_chgs"][sec["scope"]] = total_chg
    return per_prod


def load_shfe_official() -> dict[tuple[str, str, str], dict[str, Any]]:
    records: dict[tuple[str, str, str], dict[str, Any]] = {}
    date_files = sorted(p for p in SHFE_DIR.glob("20*.json"))
    for jf in date_files:
        trade_date = jf.stem
        meta = json.loads(jf.read_text())
        raw_path = ROOT / meta["raw_path"]
        raw = raw_path.read_bytes()
        day_map = _parse_shfe_day(raw, trade_date)
        for (ex, prod), info in day_map.items():
            scopes = info["scopes"]
            chgs = info["scope_chgs"]
            if "combined" in scopes:
                wh_qty = _to_py_num(scopes["combined"])
                fc_qty = None
                tot_qty = _to_py_num(scopes["combined"])
                wh_chg = _to_py_num(chgs["combined"])
                tot_chg = _to_py_num(chgs["combined"])
                scope_mode = "combined"
            else:
                wh_d = scopes.get("warehouse")
                fc_d = scopes.get("factory")
                wh_qty = _to_py_num(wh_d)
                fc_qty = _to_py_num(fc_d)
                tot_qty = _to_py_num((wh_d or Decimal(0)) + (fc_d or Decimal(0)))
                wh_chg_d = chgs.get("warehouse")
                fc_chg_d = chgs.get("factory")
                wh_chg = _to_py_num(wh_chg_d)
                tot_chg = _to_py_num((wh_chg_d or Decimal(0)) + (fc_chg_d or Decimal(0)))
                scope_mode = "split_wh_fc" if fc_qty is not None else "warehouse_only"
            records[(ex, prod, trade_date)] = {
                "unit": info["unit"],
                "warehouse_qty": wh_qty,
                "factory_qty": fc_qty,
                "total_official_qty": tot_qty,
                "warehouse_chg": wh_chg,
                "total_official_chg": tot_chg,
                "scope_mode": scope_mode,
                "source_detail": "shfe_official_dailystock",
            }
    return records


def load_gfex_official() -> dict[tuple[str, str, str], dict[str, Any]]:
    os.environ["PGSERVICEFILE"] = str(PG5435_SERVICE_FILE)
    records: dict[tuple[str, str, str], dict[str, Any]] = {}
    with psycopg.connect(service="ima_reports") as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        rows = conn.execute(
            """
            SELECT upper(split_part(s.code, '_', 2)) AS prod,
                   v.axis_date::text AS trade_date,
                   v.value::bigint AS qty
            FROM ima_reports.analysis_silicon_chart_series s
            JOIN ima_reports.analysis_silicon_chart_values v ON v.series_id = s.id
            WHERE s.code LIKE 'gfex_%_warehouse_receipts'
            ORDER BY 1, 2
            """
        ).fetchall()
    for prod, trade_date, qty in rows:
        records[("XGFE", prod, trade_date)] = {
            "unit": "手",
            "warehouse_qty": int(qty),
            "factory_qty": None,
            "total_official_qty": int(qty),
            "warehouse_chg": None,
            "total_official_chg": None,
            "scope_mode": "official_total",
            "source_detail": "gfex_official_pg5435",
        }
    return records


def load_eastmoney() -> dict[tuple[str, str, str], dict[str, Any]]:
    records: dict[tuple[str, str, str], dict[str, Any]] = {}
    with psycopg.connect(PG5433_DSN) as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        rows = conn.execute(
            """
            SELECT exchange, product, trade_date::text, warrant_qty, daily_change, unit, effective_cn_day::text
            FROM commodity_fundamentals.cn_warrant_daily
            WHERE is_latest
            ORDER BY exchange, product, trade_date
            """
        ).fetchall()
    for ex, prod, trade_date, qty, chg, unit, eff_day in rows:
        records[(ex, prod, trade_date)] = {
            "unit": unit,
            "warrant_qty": int(round(qty)) if abs(qty - round(qty)) < 1e-6 else float(qty),
            "daily_change": (
                None if chg is None else (int(round(chg)) if abs(chg - round(chg)) < 1e-6 else float(chg))
            ),
            "effective_cn_day": eff_day,
            "source_detail": "eastmoney_warrant_pg5433",
        }
    return records


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    shfe = load_shfe_official()
    gfex = load_gfex_official()
    em = load_eastmoney()

    official: dict[tuple[str, str, str], dict[str, Any]] = {}
    official.update(shfe)
    official.update(gfex)

    # 1. Exhaustive overlap audit (official vs Eastmoney)
    overlap_keys = sorted(set(official) & set(em))
    overlap_stats_by_prod: dict[str, dict[str, Any]] = {}
    mismatches_aligned: list[dict[str, Any]] = []
    factory_nonzero_days: dict[str, int] = {}

    for k in overlap_keys:
        ex, prod, dt = k
        off = official[k]
        emr = em[k]
        pkey = f"{ex}:{prod}"
        st = overlap_stats_by_prod.setdefault(
            pkey,
            {
                "exchange": ex,
                "product": prod,
                "overlap_days": 0,
                "exact_match_wh": 0,
                "exact_match_total": 0,
                "diff_vs_wh": 0,
                "diff_vs_total": 0,
                "factory_gt0_days": 0,
                "min_overlap": dt,
                "max_overlap": dt,
            },
        )
        st["overlap_days"] += 1
        st["max_overlap"] = dt
        wh_q = off["warehouse_qty"]
        tot_q = off["total_official_qty"]
        fc_q = off["factory_qty"]
        em_q = emr["warrant_qty"]

        if fc_q is not None and fc_q > 0:
            st["factory_gt0_days"] += 1
            factory_nonzero_days[pkey] = factory_nonzero_days.get(pkey, 0) + 1

        if em_q == wh_q:
            st["exact_match_wh"] += 1
        else:
            st["diff_vs_wh"] += 1
            mismatches_aligned.append(
                {
                    "exchange": ex,
                    "product": prod,
                    "trade_date": dt,
                    "official_wh": wh_q,
                    "official_fc": fc_q,
                    "official_total": tot_q,
                    "eastmoney": em_q,
                }
            )
        if em_q == tot_q:
            st["exact_match_total"] += 1
        else:
            st["diff_vs_total"] += 1

    # 2. Identify products that ever had a factory split in SHFE/INE
    split_products = {
        (ex, prod) for (ex, prod, _), off in shfe.items() if off["factory_qty"] is not None
    }

    # 3. Stitch unified panel
    all_keys = sorted(set(official) | set(em))
    rows_out: list[dict[str, Any]] = []
    for k in all_keys:
        ex, prod, dt = k
        off = official.get(k)
        emr = em.get(k)

        eff_day = (
            emr["effective_cn_day"]
            if emr is not None
            else (date.fromisoformat(dt) + timedelta(days=1)).isoformat()
        )

        if off is not None:
            unit = off["unit"]
            aligned_qty = off["warehouse_qty"]
            wh_qty = off["warehouse_qty"]
            fc_qty = off["factory_qty"]
            tot_off_qty = off["total_official_qty"]
            primary_source = off["source_detail"]
            raw_daily_chg = (
                off["warehouse_chg"]
                if off["warehouse_chg"] is not None
                else (emr["daily_change"] if emr is not None else None)
            )
            overlap_diff_wh = (emr["warrant_qty"] - wh_qty) if emr is not None else None
        else:
            assert emr is not None
            unit = emr["unit"]
            aligned_qty = emr["warrant_qty"]
            wh_qty = emr["warrant_qty"]
            fc_qty = None
            tot_off_qty = None if (ex, prod) in split_products else emr["warrant_qty"]
            primary_source = emr["source_detail"]
            raw_daily_chg = emr["daily_change"]
            overlap_diff_wh = None

        rows_out.append(
            {
                "exchange": ex,
                "product": prod,
                "trade_date": dt,
                "effective_cn_day": eff_day,
                "warrant_qty_aligned": aligned_qty,
                "daily_change_aligned": raw_daily_chg,
                "warehouse_qty": wh_qty,
                "factory_qty": fc_qty,
                "total_official_qty": tot_off_qty,
                "unit": unit,
                "primary_source": primary_source,
                "has_official": off is not None,
                "has_eastmoney": emr is not None,
                "overlap_diff_vs_eastmoney": overlap_diff_wh,
            }
        )

    df = pd.DataFrame(rows_out).sort_values(["exchange", "product", "trade_date"]).reset_index(drop=True)

    # Compute causal daily_change_calc where official source (e.g., GFEX) didn't store native daily_change
    df["prev_qty_aligned"] = df.groupby(["exchange", "product"])["warrant_qty_aligned"].shift(1)
    df["daily_change_calc"] = df["warrant_qty_aligned"] - df["prev_qty_aligned"]
    df["daily_change_aligned"] = df["daily_change_aligned"].where(
        df["daily_change_aligned"].notna(), df["daily_change_calc"]
    )
    df = df.drop(columns=["prev_qty_aligned"])

    # Save parquet & CSV
    pq_path = OUT_DIR / "cn_warrant_stitched_daily.parquet"
    csv_path = OUT_DIR / "cn_warrant_stitched_daily.csv"
    df.to_parquet(pq_path, index=False)
    df.to_csv(csv_path, index=False)

    # Product summary table
    prod_summaries = []
    for (ex, prod), g in df.groupby(["exchange", "product"], sort=True):
        g_off = g[g["has_official"]]
        g_em = g[g["has_eastmoney"]]
        g_fc = g[g["factory_qty"].notna()]
        latest = g.iloc[-1]
        prod_summaries.append(
            {
                "exchange": ex,
                "product": prod,
                "unit": latest["unit"],
                "total_days": int(len(g)),
                "min_date": str(g["trade_date"].min()),
                "max_date": str(g["trade_date"].max()),
                "official_days": int(len(g_off)),
                "official_min": str(g_off["trade_date"].min()) if len(g_off) else "",
                "official_max": str(g_off["trade_date"].max()) if len(g_off) else "",
                "eastmoney_days": int(len(g_em)),
                "eastmoney_min": str(g_em["trade_date"].min()) if len(g_em) else "",
                "eastmoney_max": str(g_em["trade_date"].max()) if len(g_em) else "",
                "overlap_days": int((g["has_official"] & g["has_eastmoney"]).sum()),
                "has_factory_split": (ex, prod) in split_products,
                "factory_obs_days": int(len(g_fc)),
                "latest_aligned_qty": latest["warrant_qty_aligned"],
                "latest_factory_qty_maxdate": (
                    float(g_fc.iloc[-1]["factory_qty"]) if len(g_fc) else None
                ),
                "latest_factory_date": str(g_fc.iloc[-1]["trade_date"]) if len(g_fc) else "",
            }
        )
    df_sum = pd.DataFrame(prod_summaries)
    sum_csv = OUT_DIR / "summary_by_product.csv"
    df_sum.to_csv(sum_csv, index=False)

    # Exchange summary
    ex_summary = {}
    for ex, g in df.groupby("exchange", sort=True):
        ex_summary[ex] = {
            "n_products": int(g["product"].nunique()),
            "total_rows": int(len(g)),
            "official_rows": int(g["has_official"].sum()),
            "eastmoney_rows": int(g["has_eastmoney"].sum()),
            "overlap_rows": int((g["has_official"] & g["has_eastmoney"]).sum()),
            "min_date": str(g["trade_date"].min()),
            "max_date": str(g["trade_date"].max()),
        }

    audit = {
        "total_rows": int(len(df)),
        "total_products": int(df.groupby(["exchange", "product"]).ngroups),
        "total_exchanges": int(df["exchange"].nunique()),
        "global_min_date": str(df["trade_date"].min()),
        "global_max_date": str(df["trade_date"].max()),
        "sources_raw_counts": {
            "shfe_ine_official_rows": len(shfe),
            "gfex_official_rows": len(gfex),
            "eastmoney_rows": len(em),
        },
        "overlap_audit": {
            "total_overlap_pairs": len(overlap_keys),
            "exact_match_warehouse_scope": len(overlap_keys) - len(mismatches_aligned),
            "mismatches_warehouse_scope": len(mismatches_aligned),
            "sample_mismatches_warehouse_scope": mismatches_aligned[:20],
            "products_with_nonzero_factory_on_overlap": factory_nonzero_days,
            "by_product": overlap_stats_by_prod,
        },
        "by_exchange": ex_summary,
        "outputs": {
            "parquet": str(pq_path),
            "csv": str(csv_path),
            "summary_by_product": str(sum_csv),
        },
    }
    audit_path = OUT_DIR / "stitch_audit_report.json"
    audit_path.write_text(json.dumps(audit, ensure_ascii=False, indent=2))

    print("=== STITCH COMPLETE ===")
    print(f"Total rows: {audit['total_rows']:,} | Products: {audit['total_products']} | Exchanges: {audit['total_exchanges']}")
    print(f"Range: {audit['global_min_date']} .. {audit['global_max_date']}")
    print(
        f"Overlap audit: {audit['overlap_audit']['exact_match_warehouse_scope']}/{audit['overlap_audit']['total_overlap_pairs']} "
        f"exact matches on aligned (warehouse) scope | mismatches={audit['overlap_audit']['mismatches_warehouse_scope']}"
    )
    if mismatches_aligned:
        print("Sample mismatches:", mismatches_aligned[:5])
    print("\nBy exchange:")
    for ex, info in ex_summary.items():
        print(f"  {ex}: {info['n_products']:2d} products | {info['total_rows']:6,} rows | official={info['official_rows']:6,} | em={info['eastmoney_rows']:5,} | overlap={info['overlap_rows']:4,} | {info['min_date']}..{info['max_date']}")


if __name__ == "__main__":
    main()
