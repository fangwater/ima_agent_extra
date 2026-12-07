#!/usr/bin/env python3
"""Offline full extraction of all 24 SHFE + INE products (summary + warehouse/factory/region details)
from the 828 archived official daily stock snapshots (2023-06-19..2026-11-18), stitched seamlessly
with PG 5433 Eastmoney daily warrants through 2026-12-04.

Strictly zero network requests; strictly READ-ONLY on PostgreSQL 5433.
"""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from html.parser import HTMLParser
import json
from pathlib import Path
import re
from typing import Any

import numpy as np
import pandas as pd
import psycopg

ROOT = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra")
SHFE_DIR = ROOT / "data/fundamental_research/shfe_stock_20261119"
OUT_DIR = ROOT / "data/fundamental_research/shfe_ine_warrants_2023_2026"

PG5433_DSN = (
    "postgresql:///market_metadata"
    "?host=%2Fmnt%2Fnvme-raid0-28t%2Ffanghaizhou%2Fpostgresql%2Fdomestic_futures%2F16%2Frun"
    "&port=5433&user=u171"
)

# Exact section label -> (exchange, product, product_cn, scope, unit)
SHFE_SECTION_MAP: dict[str, tuple[str, str, str, str, str]] = {
    "铸造铝合金": ("XSGE", "AD", "铸造铝合金", "combined", "吨"),
    "白银": ("XSGE", "AG", "白银", "combined", "千克"),
    "铝": ("XSGE", "AL", "铝", "combined", "吨"),
    "氧化铝仓库": ("XSGE", "AO", "氧化铝", "warehouse", "吨"),
    "氧化铝厂库": ("XSGE", "AO", "氧化铝", "factory", "吨"),
    "黄金": ("XSGE", "AU", "黄金", "combined", "千克"),
    "丁二烯橡胶仓库": ("XSGE", "BR", "丁二烯橡胶", "warehouse", "吨"),
    "丁二烯橡胶厂库": ("XSGE", "BR", "丁二烯橡胶", "factory", "吨"),
    "石油沥青仓库": ("XSGE", "BU", "石油沥青", "warehouse", "吨"),
    "石油沥青厂库": ("XSGE", "BU", "石油沥青", "factory", "吨"),
    "铜": ("XSGE", "CU", "铜", "combined", "吨"),
    "燃料油": ("XSGE", "FU", "燃料油", "combined", "吨"),
    "热轧卷板": ("XSGE", "HC", "热轧卷板", "combined", "吨"),
    "热轧卷板仓库": ("XSGE", "HC", "热轧卷板", "warehouse", "吨"),
    "热轧卷板厂库": ("XSGE", "HC", "热轧卷板", "factory", "吨"),
    "镍": ("XSGE", "NI", "镍", "combined", "吨"),
    "胶版印刷纸仓库": ("XSGE", "OP", "胶版印刷纸", "warehouse", "吨"),
    "胶版印刷纸厂库": ("XSGE", "OP", "胶版印刷纸", "factory", "吨"),
    "铅": ("XSGE", "PB", "铅", "combined", "吨"),
    "螺纹钢仓库": ("XSGE", "RB", "螺纹钢", "warehouse", "吨"),
    "螺纹钢厂库": ("XSGE", "RB", "螺纹钢", "factory", "吨"),
    "天然橡胶": ("XSGE", "RU", "天然橡胶", "combined", "吨"),
    "锡": ("XSGE", "SN", "锡", "combined", "吨"),
    "纸浆仓库": ("XSGE", "SP", "纸浆", "warehouse", "吨"),
    "纸浆厂库": ("XSGE", "SP", "纸浆", "factory", "吨"),
    "不锈钢仓库": ("XSGE", "SS", "不锈钢", "warehouse", "吨"),
    "不锈钢厂库": ("XSGE", "SS", "不锈钢", "factory", "吨"),
    "线材": ("XSGE", "WR", "线材", "combined", "吨"),
    "锌": ("XSGE", "ZN", "锌", "combined", "吨"),
    "铜BC": ("XSIE", "BC", "国际铜", "combined", "吨"),
    "低硫燃料油仓库": ("XSIE", "LU", "低硫燃料油", "warehouse", "吨"),
    "低硫燃料油厂库": ("XSIE", "LU", "低硫燃料油", "factory", "吨"),
    "20号胶": ("XSIE", "NR", "20号胶", "combined", "吨"),
    "20号胶仓库": ("XSIE", "NR", "20号胶", "warehouse", "吨"),
    "20号胶厂库": ("XSIE", "NR", "20号胶", "factory", "吨"),
    "中质含硫原油": ("XSIE", "SC", "原油", "combined", "桶"),
}

# Physical warrant units per 1 futures contract lot (verified against SHFE/INE rules & PG 5433 multipliers)
# Note: AU futures contract = 1,000 g/lot = 1 千克/lot; AG = 15 千克/lot; SC = 1,000 桶/lot; others in 吨/lot.
WARRANT_UNIT_PER_LOT: dict[str, int] = {
    "AD": 10, "AG": 15, "AL": 5, "AO": 20, "AU": 1, "BR": 5, "BU": 10,
    "CU": 5, "FU": 10, "HC": 10, "NI": 1, "OP": 40, "PB": 5, "RB": 10,
    "RU": 10, "SN": 1, "SP": 10, "SS": 5, "WR": 10, "ZN": 5,
    "BC": 5, "LU": 10, "NR": 10, "SC": 1000,
}

WGHTUNIT_TO_CN = {"1": "千克", "2": "吨", "3": "桶"}
HTML_UNIT_TO_CN = {"单位：千克": "千克", "单位：吨": "吨", "单位：桶": "桶"}

# In SHFE HTML (2025-11-13+), these 4 factory sections put [厂库名称, 地区, 期货, 增减]
# with rowspan on 厂库名称 (so 3-cell continuation rows are [地区, 期货, 增减]).
HTML_FACTORY_FIRST_SECTIONS = {"氧化铝厂库", "丁二烯橡胶厂库", "胶版印刷纸厂库", "石油沥青厂库"}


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
    return int(d) if d == d.to_integral_value() else float(d)


def parse_shfe_day_full(
    raw: bytes, trade_date: str
) -> tuple[dict[tuple[str, str], dict[str, Any]], list[dict[str, Any]]]:
    """Return (product_summary_map, warehouse_detail_rows) for a single SHFE/INE trading day."""
    eff_day = (date.fromisoformat(trade_date) + timedelta(days=1)).isoformat()
    per_prod: dict[tuple[str, str], dict[str, Any]] = {}
    detail_rows: list[dict[str, Any]] = []

    if raw.lstrip().startswith(b"{"):
        data = json.loads(raw, parse_float=str)
        if data.get("o_code") not in ("0", 0, "0000") or data.get("o_tradingday") != trade_date.replace("-", ""):
            raise ValueError(f"SHFE JSON date mismatch on {trade_date}")

        sections: dict[str, dict[str, Any]] = {}
        for row in data["o_cursor"]:
            raw_name = row["VARNAME"].split("$$")[0].strip()
            key_name = _clean_label(raw_name)
            ex, prod, prod_cn, scope, expected_unit = SHFE_SECTION_MAP[key_name]
            unit = WGHTUNIT_TO_CN[str(row.get("WGHTUNIT"))]
            if unit != expected_unit:
                raise ValueError(f"Unit mismatch {key_name} {trade_date}: {unit} != {expected_unit}")

            sec = sections.setdefault(
                key_name,
                {
                    "ex": ex,
                    "prod": prod,
                    "prod_cn": prod_cn,
                    "scope": scope,
                    "unit": unit,
                    "totals": [],
                    "chg_totals": [],
                    "details": [],
                    "chg_details": [],
                },
            )
            wh_name = row["WHABBRNAME"].split("$$")[0].strip()
            reg_name = row.get("REGNAME", "").split("$$")[0].strip()
            qty = _parse_num(row["WRTWGHTS"])
            chg = _parse_num(row.get("WRTCHANGE", 0))
            if wh_name == "总计":
                sec["totals"].append(qty)
                sec["chg_totals"].append(chg)
            elif str(row.get("ROWSTATUS")) == "0":
                sec["details"].append(qty)
                sec["chg_details"].append(chg)
                detail_rows.append(
                    {
                        "exchange": ex,
                        "product": prod,
                        "product_cn": prod_cn,
                        "scope": scope,
                        "region": reg_name,
                        "warehouse_name": wh_name,
                        "trade_date": trade_date,
                        "effective_cn_day": eff_day,
                        "warrant_qty": _to_py_num(qty),
                        "daily_change": _to_py_num(chg),
                        "unit": unit,
                    }
                )

        for key_name, sec in sections.items():
            sum_det = sum(sec["details"], Decimal(0))
            sum_chg = sum(sec["chg_details"], Decimal(0))
            if len(sec["totals"]) == 1:
                total_qty = sec["totals"][0]
                total_chg = sec["chg_totals"][0]
                if sec["details"] and sum_det != total_qty:
                    raise ValueError(f"JSON sum mismatch {key_name} {trade_date}: {total_qty} != {sum_det}")
            elif len(sec["totals"]) == 0 and sec["details"]:
                total_qty = sum_det
                total_chg = sum_chg
            else:
                raise ValueError(f"Unexpected JSON totals {key_name} {trade_date}")

            entry = per_prod.setdefault(
                (sec["ex"], sec["prod"]),
                {"product_cn": sec["prod_cn"], "unit": sec["unit"], "scopes": {}, "scope_chgs": {}},
            )
            entry["scopes"][sec["scope"]] = total_qty
            entry["scope_chgs"][sec["scope"]] = total_chg
        return per_prod, detail_rows

    # HTML format (2025-11-13 onward)
    parser = _ShfeHtmlTableParser()
    parser.feed(raw.decode("utf-8-sig"))
    if not parser.rows or not parser.rows[0][1][0].startswith(trade_date + " "):
        raise ValueError(f"SHFE HTML date mismatch on {trade_date}")

    sections = {}
    current: str | None = None
    current_region: str = ""
    current_factory: str = ""
    for classes, values in parser.rows:
        if "end_table" in classes:
            current = None
            current_region = ""
            current_factory = ""
        elif "special_row_type" in classes:
            key_name = _clean_label(values[0])
            ex, prod, prod_cn, scope, expected_unit = SHFE_SECTION_MAP[key_name]
            unit = HTML_UNIT_TO_CN[values[1].strip()]
            if unit != expected_unit:
                raise ValueError(f"HTML unit mismatch {key_name} {trade_date}")
            current = key_name
            current_region = ""
            current_factory = ""
            sections[current] = {
                "ex": ex,
                "prod": prod,
                "prod_cn": prod_cn,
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
                if current in HTML_FACTORY_FIRST_SECTIONS:
                    if len(values) == 4:
                        current_factory = values[0].strip()
                        row_region = values[1].strip()
                        wh_name = current_factory
                    elif len(values) == 3:
                        row_region = values[0].strip()
                        wh_name = current_factory
                    else:
                        raise ValueError(f"Unexpected HTML factory row width {len(values)} on {trade_date} {current}: {values}")
                elif current == "黄金" and len(values) == 3:
                    row_region = "上海"
                    wh_name = values[0].strip()
                elif len(values) == 4:
                    current_region = values[0].strip()
                    row_region = current_region
                    wh_name = values[1].strip()
                elif len(values) == 3:
                    row_region = current_region
                    wh_name = values[0].strip()
                else:
                    raise ValueError(f"Unexpected HTML detail row width {len(values)} on {trade_date} {current}: {values}")
                sec["details"].append(qty)
                sec["chg_details"].append(chg)
                detail_rows.append(
                    {
                        "exchange": sec["ex"],
                        "product": sec["prod"],
                        "product_cn": sec["prod_cn"],
                        "scope": sec["scope"],
                        "region": row_region,
                        "warehouse_name": wh_name,
                        "trade_date": trade_date,
                        "effective_cn_day": eff_day,
                        "warrant_qty": _to_py_num(qty),
                        "daily_change": _to_py_num(chg),
                        "unit": sec["unit"],
                    }
                )
            elif values[0] == "总计":
                sec["totals"].append(qty)
                sec["chg_totals"].append(chg)
            elif values[0] == "合计":
                sec["subtotals"].append(qty)
                sec["chg_subtotals"].append(chg)

    for key_name, sec in sections.items():
        sum_det = sum(sec["details"], Decimal(0))
        sum_chg = sum(sec["chg_details"], Decimal(0))
        if len(sec["totals"]) == 1:
            total_qty = sec["totals"][0]
            total_chg = sec["chg_totals"][0]
            if sec["details"] and sum_det != total_qty:
                raise ValueError(f"HTML total mismatch {key_name} {trade_date}: {total_qty} != {sum_det}")
        elif len(sec["totals"]) == 0 and len(sec["subtotals"]) == 1:
            total_qty = sec["subtotals"][0]
            total_chg = sec["chg_subtotals"][0]
            if sec["details"] and sum_det != total_qty:
                raise ValueError(f"HTML subtotal mismatch {key_name} {trade_date}: {total_qty} != {sum_det}")
        elif len(sec["totals"]) == 0 and len(sec["subtotals"]) == 0:
            total_qty = sum_det
            total_chg = sum_chg
        else:
            raise ValueError(f"Ambiguous HTML totals {key_name} {trade_date}")

        entry = per_prod.setdefault(
            (sec["ex"], sec["prod"]),
            {"product_cn": sec["prod_cn"], "unit": sec["unit"], "scopes": {}, "scope_chgs": {}},
        )
        entry["scopes"][sec["scope"]] = total_qty
        entry["scope_chgs"][sec["scope"]] = total_chg

    return per_prod, detail_rows


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    # 1. Parse all 828 SHFE/INE official snapshots offline
    official_summary: dict[tuple[str, str, str], dict[str, Any]] = {}
    all_details: list[dict[str, Any]] = []
    prod_cn_map: dict[tuple[str, str], str] = {}

    date_files = sorted(SHFE_DIR.glob("20*.json"))
    for jf in date_files:
        td = jf.stem
        meta = json.loads(jf.read_text())
        raw = (ROOT / meta["raw_path"]).read_bytes()
        day_sum, day_det = parse_shfe_day_full(raw, td)
        all_details.extend(day_det)
        for (ex, prod), info in day_sum.items():
            prod_cn_map[(ex, prod)] = info["product_cn"]
            scopes = info["scopes"]
            chgs = info["scope_chgs"]
            if "combined" in scopes:
                wh_d = scopes["combined"]
                fc_d = None
                tot_d = wh_d
                wh_chg_d = chgs["combined"]
                tot_chg_d = wh_chg_d
            else:
                wh_d = scopes.get("warehouse")
                fc_d = scopes.get("factory")
                tot_d = (wh_d or Decimal(0)) + (fc_d or Decimal(0))
                wh_chg_d = chgs.get("warehouse")
                tot_chg_d = (wh_chg_d or Decimal(0)) + (chgs.get("factory") or Decimal(0))
            official_summary[(ex, prod, td)] = {
                "product_cn": info["product_cn"],
                "unit": info["unit"],
                "warehouse_qty": _to_py_num(wh_d),
                "factory_qty": _to_py_num(fc_d),
                "total_official_qty": _to_py_num(tot_d),
                "warehouse_chg": _to_py_num(wh_chg_d),
                "total_official_chg": _to_py_num(tot_chg_d),
            }

    # 2. Load Eastmoney XSGE/XSIE from PG 5433 (READ ONLY)
    em_map: dict[tuple[str, str, str], dict[str, Any]] = {}
    with psycopg.connect(PG5433_DSN) as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        rows = conn.execute(
            """
            SELECT exchange, product, trade_date::text, warrant_qty, daily_change, unit, effective_cn_day::text
            FROM commodity_fundamentals.cn_warrant_daily
            WHERE is_latest AND exchange IN ('XSGE', 'XSIE')
            ORDER BY exchange, product, trade_date
            """
        ).fetchall()
    for ex, prod, td, qty, chg, unit, eff_day in rows:
        em_map[(ex, prod, td)] = {
            "unit": unit,
            "warrant_qty": int(round(qty)) if abs(qty - round(qty)) < 1e-6 else float(qty),
            "daily_change": None if chg is None else (int(round(chg)) if abs(chg - round(chg)) < 1e-6 else float(chg)),
            "effective_cn_day": eff_day,
        }

    # 3. Verify 100% overlap match and stitch daily product panel
    split_products = {
        (ex, prod) for (ex, prod, _), rec in official_summary.items() if rec["factory_qty"] is not None
    }
    overlap_keys = sorted(set(official_summary) & set(em_map))
    overlap_mismatches = 0
    for k in overlap_keys:
        if official_summary[k]["warehouse_qty"] != em_map[k]["warrant_qty"]:
            overlap_mismatches += 1
    assert overlap_mismatches == 0, f"Unexpected overlap mismatches: {overlap_mismatches}"

    all_keys = sorted(set(official_summary) | set(em_map))
    daily_rows: list[dict[str, Any]] = []
    for ex, prod, td in all_keys:
        off = official_summary.get((ex, prod, td))
        emr = em_map.get((ex, prod, td))
        unit_per_lot = WARRANT_UNIT_PER_LOT[prod]
        eff_day = emr["effective_cn_day"] if emr else (date.fromisoformat(td) + timedelta(days=1)).isoformat()
        if off is not None:
            aligned_qty = off["warehouse_qty"]
            aligned_chg = off["warehouse_chg"]
            wh_qty = off["warehouse_qty"]
            fc_qty = off["factory_qty"]
            tot_qty = off["total_official_qty"]
            tot_chg = off["total_official_chg"]
            unit = off["unit"]
            src = "shfe_official_dailystock"
            ov_diff = (emr["warrant_qty"] - aligned_qty) if emr is not None else None
        else:
            assert emr is not None
            aligned_qty = emr["warrant_qty"]
            aligned_chg = emr["daily_change"]
            wh_qty = emr["warrant_qty"]
            fc_qty = None
            tot_qty = None if (ex, prod) in split_products else emr["warrant_qty"]
            tot_chg = None if (ex, prod) in split_products else emr["daily_change"]
            unit = emr["unit"]
            src = "eastmoney_warrant_pg5433"
            ov_diff = None

        daily_rows.append(
            {
                "exchange": ex,
                "product": prod,
                "product_cn": prod_cn_map[(ex, prod)],
                "trade_date": td,
                "effective_cn_day": eff_day,
                "unit": unit,
                "warrant_unit_per_lot": unit_per_lot,
                "warrant_qty_aligned": aligned_qty,
                "daily_change_aligned": aligned_chg,
                "warrant_lots_aligned": round(float(aligned_qty) / unit_per_lot, 4),
                "warehouse_qty": wh_qty,
                "factory_qty": fc_qty,
                "total_official_qty": tot_qty,
                "total_official_chg": tot_chg,
                "total_official_lots": None if tot_qty is None else round(float(tot_qty) / unit_per_lot, 4),
                "primary_source": src,
                "has_official": off is not None,
                "has_eastmoney": emr is not None,
                "overlap_diff_vs_eastmoney": ov_diff,
            }
        )

    df_daily = pd.DataFrame(daily_rows).sort_values(["exchange", "product", "trade_date"]).reset_index(drop=True)

    # Add causal 5d & 20d log destocking rates (positive = destocking / bullish)
    w_cur = df_daily["warrant_qty_aligned"].astype(float)
    grp_w = df_daily.groupby(["exchange", "product"])["warrant_qty_aligned"]
    w_lag5 = grp_w.shift(5).astype(float)
    w_lag20 = grp_w.shift(20).astype(float)
    df_daily["destock_5d_log"] = -(np.log(w_cur + 1.0) - np.log(w_lag5 + 1.0))
    df_daily["destock_20d_log"] = -(np.log(w_cur + 1.0) - np.log(w_lag20 + 1.0))

    # 4. Build warehouse detail & region aggregation DataFrames
    df_det = pd.DataFrame(all_details).sort_values(
        ["exchange", "product", "trade_date", "scope", "region", "warehouse_name"]
    ).reset_index(drop=True)

    df_reg = (
        df_det.groupby(
            ["exchange", "product", "product_cn", "scope", "region", "trade_date", "effective_cn_day", "unit"],
            as_index=False,
        )
        .agg(
            warrant_qty=("warrant_qty", "sum"),
            daily_change=("daily_change", "sum"),
            n_warehouses=("warehouse_name", "nunique"),
        )
        .sort_values(["exchange", "product", "trade_date", "scope", "region"])
        .reset_index(drop=True)
    )

    # 5. Cross-check detail sums vs official daily totals (must be 0 mismatches)
    det_check = (
        df_det.groupby(["exchange", "product", "trade_date"], as_index=False)["warrant_qty"]
        .sum()
        .rename(columns={"warrant_qty": "det_sum"})
    )
    merged_chk = df_daily[df_daily["has_official"]].merge(
        det_check, on=["exchange", "product", "trade_date"], how="left"
    )
    chk_diff = (merged_chk["total_official_qty"].astype(float) - merged_chk["det_sum"].fillna(0).astype(float)).abs()
    assert float(chk_diff.max()) == 0.0, f"Detail sum mismatch max={chk_diff.max()}"

    # 6. Build wide tables (trade_date x 24 products)
    wide_aligned = df_daily.pivot(index="trade_date", columns="product", values="warrant_qty_aligned").sort_index()
    wide_total = df_daily.pivot(index="trade_date", columns="product", values="total_official_qty").sort_index()
    wide_lots = df_daily.pivot(index="trade_date", columns="product", values="warrant_lots_aligned").sort_index()

    # 7. Save all outputs
    p_daily_pq = OUT_DIR / "shfe_ine_warrant_daily_2023_2026.parquet"
    p_daily_csv = OUT_DIR / "shfe_ine_warrant_daily_2023_2026.csv"
    p_det_pq = OUT_DIR / "shfe_ine_warrant_warehouse_detail_2023_2026.parquet"
    p_det_csv = OUT_DIR / "shfe_ine_warrant_warehouse_detail_2023_2026.csv"
    p_reg_pq = OUT_DIR / "shfe_ine_warrant_region_daily_2023_2026.parquet"
    p_reg_csv = OUT_DIR / "shfe_ine_warrant_region_daily_2023_2026.csv"
    p_wide_aligned = OUT_DIR / "shfe_ine_warrant_wide_aligned.csv"
    p_wide_total = OUT_DIR / "shfe_ine_warrant_wide_total_official.csv"
    p_wide_lots = OUT_DIR / "shfe_ine_warrant_wide_lots_aligned.csv"
    p_sum_csv = OUT_DIR / "summary_by_product.csv"
    p_manifest = OUT_DIR / "manifest.json"

    df_daily.to_parquet(p_daily_pq, index=False)
    df_daily.to_csv(p_daily_csv, index=False)
    df_det.to_parquet(p_det_pq, index=False)
    df_det.to_csv(p_det_csv, index=False)
    df_reg.to_parquet(p_reg_pq, index=False)
    df_reg.to_csv(p_reg_csv, index=False)
    wide_aligned.to_csv(p_wide_aligned)
    wide_total.to_csv(p_wide_total)
    wide_lots.to_csv(p_wide_lots)

    # Product summary
    prod_rows = []
    for (ex, prod), g in df_daily.groupby(["exchange", "product"], sort=True):
        gd = df_det[(df_det["exchange"] == ex) & (df_det["product"] == prod)]
        g_fc = g[g["factory_qty"].notna()]
        last = g.iloc[-1]
        prod_rows.append(
            {
                "exchange": ex,
                "product": prod,
                "product_cn": last["product_cn"],
                "unit": last["unit"],
                "unit_per_lot": int(last["warrant_unit_per_lot"]),
                "total_days": int(len(g)),
                "min_date": str(g["trade_date"].min()),
                "max_date": str(g["trade_date"].max()),
                "official_days": int(g["has_official"].sum()),
                "eastmoney_days": int(g["has_eastmoney"].sum()),
                "overlap_days": int((g["has_official"] & g["has_eastmoney"]).sum()),
                "has_factory_split": (ex, prod) in split_products,
                "n_regions": int(gd["region"].nunique()),
                "n_warehouses_ever": int(gd["warehouse_name"].nunique()),
                "detail_rows": int(len(gd)),
                "latest_aligned_qty": last["warrant_qty_aligned"],
                "latest_aligned_lots": last["warrant_lots_aligned"],
                "latest_factory_qty_1118": float(g_fc.iloc[-1]["factory_qty"]) if len(g_fc) else None,
            }
        )
    df_sum = pd.DataFrame(prod_rows)
    df_sum.to_csv(p_sum_csv, index=False)

    manifest = {
        "official_archive_files": len(date_files),
        "official_range": [date_files[0].stem, date_files[-1].stem],
        "stitched_range": [str(df_daily["trade_date"].min()), str(df_daily["trade_date"].max())],
        "n_products": int(df_daily["product"].nunique()),
        "n_exchanges": int(df_daily["exchange"].nunique()),
        "daily_panel_rows": int(len(df_daily)),
        "warehouse_detail_rows": int(len(df_det)),
        "region_daily_rows": int(len(df_reg)),
        "n_unique_warehouses": int(df_det["warehouse_name"].nunique()),
        "n_unique_regions": int(df_det["region"].nunique()),
        "overlap_pairs_verified_exact": len(overlap_keys),
        "overlap_mismatches": overlap_mismatches,
        "detail_sum_vs_official_total_max_diff": float(chk_diff.max()),
        "outputs": {
            "daily_parquet": str(p_daily_pq),
            "daily_csv": str(p_daily_csv),
            "warehouse_detail_parquet": str(p_det_pq),
            "warehouse_detail_csv": str(p_det_csv),
            "region_daily_parquet": str(p_reg_pq),
            "region_daily_csv": str(p_reg_csv),
            "wide_aligned_csv": str(p_wide_aligned),
            "wide_total_official_csv": str(p_wide_total),
            "wide_lots_aligned_csv": str(p_wide_lots),
            "summary_by_product_csv": str(p_sum_csv),
        },
    }
    p_manifest.write_text(json.dumps(manifest, ensure_ascii=False, indent=2))

    print("=== SHFE + INE FULL EXPORT COMPLETE ===")
    print(f"Products: {manifest['n_products']} | Daily rows: {manifest['daily_panel_rows']:,} ({manifest['stitched_range'][0]}..{manifest['stitched_range'][1]})")
    print(f"Warehouse/factory detail rows: {manifest['warehouse_detail_rows']:,} ({manifest['n_unique_warehouses']} unique warehouses across {manifest['n_unique_regions']} regions)")
    print(f"Region daily rows: {manifest['region_daily_rows']:,}")
    print(f"Checks: overlap={manifest['overlap_pairs_verified_exact']}/{manifest['overlap_pairs_verified_exact']} exact | detail_sum_max_diff={manifest['detail_sum_vs_official_total_max_diff']}")


if __name__ == "__main__":
    main()
