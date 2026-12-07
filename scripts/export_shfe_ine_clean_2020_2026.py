#!/usr/bin/env python3
"""Export pure, clean 2020-01-02..2026-12-04 SHFE + INE official daily registered warrant tables.

Design principles (per user specification):
  - Pure raw fundamental data ONLY: NO derived factors (no destocking rates), NO lot conversions,
    NO derived PIT date columns, NO audit columns inside data tables.
  - Long tables (summary, detail, eastmoney_aligned) have ZERO null cells.
  - Strict internal validation before writing:
      1. Every section's detail rows must sum to the official total (diff == 0.0).
      2. Every overlapping (exchange, product, trade_date) vs PG 5433 Eastmoney (READ ONLY)
         must match 100% identically on the Eastmoney-aligned scope.
"""
from __future__ import annotations

from decimal import Decimal
from html.parser import HTMLParser
import json
from pathlib import Path
import re
from typing import Any

import pandas as pd
import psycopg

ROOT = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra")
DIR_2023_2026 = ROOT / "data/fundamental_research/shfe_stock_20261119"
DIR_2020_2026 = ROOT / "data/fundamental_research/shfe_stock_2020_2026"
OUT_DIR = ROOT / "data/fundamental_research/shfe_ine_warrants_2020_2026"

PG5433_DSN = (
    "postgresql:///market_metadata"
    "?host=%2Fmnt%2Fnvme-raid0-28t%2Ffanghaizhou%2Fpostgresql%2Fdomestic_futures%2F16%2Frun"
    "&port=5433&user=u171"
)

# Complete 2020-2026 deterministic mapping -> (exchange, product, product_cn, scope, unit)
SHFE_SECTION_MAP: dict[str, tuple[str, str, str, str, str]] = {
    "铸造铝合金": ("XSGE", "AD", "铸造铝合金", "combined", "吨"),
    "白银": ("XSGE", "AG", "白银", "combined", "千克"),
    "铝": ("XSGE", "AL", "铝", "combined", "吨"),
    "氧化铝仓库": ("XSGE", "AO", "氧化铝", "warehouse", "吨"),
    "氧化铝厂库": ("XSGE", "AO", "氧化铝", "factory", "吨"),
    "黄金": ("XSGE", "AU", "黄金", "combined", "千克"),
    "丁二烯橡胶仓库": ("XSGE", "BR", "丁二烯橡胶", "warehouse", "吨"),
    "丁二烯橡胶厂库": ("XSGE", "BR", "丁二烯橡胶", "factory", "吨"),
    "沥青仓库": ("XSGE", "BU", "石油沥青", "warehouse", "吨"),
    "沥青厂库": ("XSGE", "BU", "石油沥青", "factory", "吨"),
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
    "螺纹钢": ("XSGE", "RB", "螺纹钢", "combined", "吨"),
    "螺纹钢仓库": ("XSGE", "RB", "螺纹钢", "warehouse", "吨"),
    "螺纹钢厂库": ("XSGE", "RB", "螺纹钢", "factory", "吨"),
    "天然橡胶": ("XSGE", "RU", "天然橡胶", "combined", "吨"),
    "锡": ("XSGE", "SN", "锡", "combined", "吨"),
    "纸浆": ("XSGE", "SP", "纸浆", "combined", "吨"),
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

WGHTUNIT_TO_CN = {"1": "千克", "2": "吨", "3": "桶"}
HTML_UNIT_TO_CN = {"单位：千克": "千克", "单位：吨": "吨", "单位：桶": "桶"}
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


def _to_py_num(d: Decimal) -> int | float:
    return int(d) if d == d.to_integral_value() else float(d)


def parse_shfe_day(
    raw: bytes, trade_date: str
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return (summary_rows_by_scope, detail_rows) for one SHFE/INE trading day."""
    summary_rows: list[dict[str, Any]] = []
    detail_rows: list[dict[str, Any]] = []

    if raw.lstrip().startswith(b"{"):
        data = json.loads(raw, parse_float=str)
        if data.get("o_code") not in ("0", 0, "0000") or data.get("o_tradingday") != trade_date.replace("-", ""):
            raise ValueError(f"SHFE JSON date mismatch on {trade_date}")

        sections: dict[str, dict[str, Any]] = {}
        for row in data["o_cursor"]:
            raw_name = row["VARNAME"].split("$$")[0].strip()
            key_name = _clean_label(raw_name)
            if key_name not in SHFE_SECTION_MAP:
                raise ValueError(f"Unmapped SHFE JSON product {raw_name!r} on {trade_date}")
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
                if not reg_name and prod == "AU":
                    reg_name = "上海"
                sec["details"].append(qty)
                sec["chg_details"].append(chg)
                detail_rows.append(
                    {
                        "trade_date": trade_date,
                        "exchange": ex,
                        "product": prod,
                        "product_cn": prod_cn,
                        "scope": scope,
                        "region": reg_name,
                        "warehouse_name": wh_name,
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

            summary_rows.append(
                {
                    "trade_date": trade_date,
                    "exchange": sec["ex"],
                    "product": sec["prod"],
                    "product_cn": sec["prod_cn"],
                    "scope": sec["scope"],
                    "warrant_qty": _to_py_num(total_qty),
                    "daily_change": _to_py_num(total_chg),
                    "unit": sec["unit"],
                }
            )
        return summary_rows, detail_rows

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
            if key_name not in SHFE_SECTION_MAP:
                raise ValueError(f"Unmapped SHFE HTML product {values[0]!r} on {trade_date}")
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
                        raise ValueError(f"Unexpected HTML factory row width {len(values)} on {trade_date} {current}")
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
                    raise ValueError(f"Unexpected HTML detail row width {len(values)} on {trade_date} {current}")

                sec["details"].append(qty)
                sec["chg_details"].append(chg)
                detail_rows.append(
                    {
                        "trade_date": trade_date,
                        "exchange": sec["ex"],
                        "product": sec["prod"],
                        "product_cn": sec["prod_cn"],
                        "scope": sec["scope"],
                        "region": row_region,
                        "warehouse_name": wh_name,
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

        summary_rows.append(
            {
                "trade_date": trade_date,
                "exchange": sec["ex"],
                "product": sec["prod"],
                "product_cn": sec["prod_cn"],
                "scope": sec["scope"],
                "warrant_qty": _to_py_num(total_qty),
                "daily_change": _to_py_num(total_chg),
                "unit": sec["unit"],
            }
        )
    return summary_rows, detail_rows


def collect_snapshot_files() -> list[tuple[str, Path]]:
    by_day: dict[str, Path] = {}
    for folder in (DIR_2023_2026, DIR_2020_2026):
        if not folder.exists():
            continue
        for jf in sorted(folder.glob("20*.json")):
            by_day.setdefault(jf.stem, jf)
    return sorted(by_day.items())


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    snapshots = collect_snapshot_files()
    all_summary: list[dict[str, Any]] = []
    all_detail: list[dict[str, Any]] = []

    for td, jf in snapshots:
        meta = json.loads(jf.read_text())
        raw = (ROOT / meta["raw_path"]).read_bytes()
        s_rows, d_rows = parse_shfe_day(raw, td)
        all_summary.extend(s_rows)
        all_detail.extend(d_rows)

    df_sum = (
        pd.DataFrame(all_summary)
        .sort_values(["trade_date", "exchange", "product", "scope"])
        .reset_index(drop=True)
    )
    df_det = (
        pd.DataFrame(all_detail)
        .sort_values(["trade_date", "exchange", "product", "scope", "region", "warehouse_name"])
        .reset_index(drop=True)
    )

    # 1. Eastmoney-aligned table: keep `combined` or `warehouse` rows (exclude `factory`)
    df_em_aligned = (
        df_sum[df_sum["scope"].isin(["combined", "warehouse"])]
        .drop(columns=["scope"])
        .sort_values(["trade_date", "exchange", "product"])
        .reset_index(drop=True)
    )

    # 2. Strict zero-null & uniqueness assertions on all long tables
    for name, frame in [
        ("summary", df_sum),
        ("detail", df_det),
        ("eastmoney_aligned", df_em_aligned),
    ]:
        nulls = int(frame.isna().sum().sum())
        assert nulls == 0, f"{name} has {nulls} null cells: {frame.isna().sum().to_dict()}"
    assert int((df_det["region"].astype(str).str.strip() == "").sum()) == 0, "Empty region in detail"
    assert int((df_det["warehouse_name"].astype(str).str.strip() == "").sum()) == 0, "Empty warehouse_name in detail"
    assert not df_em_aligned.duplicated(["trade_date", "exchange", "product"]).any(), "Duplicate keys in eastmoney_aligned"

    # 3. Verify 100% exact match vs PG 5433 Eastmoney (READ ONLY) on all overlapping days
    with psycopg.connect(PG5433_DSN) as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        em_pg = {
            (r[0], r[1], str(r[2])): int(round(r[3]))
            for r in conn.execute(
                "SELECT exchange, product, trade_date, warrant_qty "
                "FROM commodity_fundamentals.cn_warrant_daily "
                "WHERE is_latest AND exchange IN ('XSGE', 'XSIE')"
            ).fetchall()
        }
    em_local = {
        (r.exchange, r.product, r.trade_date): int(round(r.warrant_qty))
        for r in df_em_aligned.itertuples(index=False)
    }
    ov_keys = sorted(set(em_pg) & set(em_local))
    ov_diffs = [k for k in ov_keys if em_pg[k] != em_local[k]]
    assert len(ov_diffs) == 0, f"Eastmoney overlap mismatches: {len(ov_diffs)}, sample={ov_diffs[:5]}"

    # 4. Detail sum vs summary check (must be 0.0)
    det_grp = (
        df_det.groupby(["trade_date", "exchange", "product", "scope"], as_index=False)["warrant_qty"]
        .sum()
        .rename(columns={"warrant_qty": "det_sum"})
    )
    chk = df_sum.merge(det_grp, on=["trade_date", "exchange", "product", "scope"], how="left")
    max_det_diff = float((chk["warrant_qty"].astype(float) - chk["det_sum"].fillna(0).astype(float)).abs().max())
    assert max_det_diff == 0.0, f"Detail sum mismatch: {max_det_diff}"

    # 5. Official total per product-day (warehouse + factory) for wide table
    df_tot = (
        df_sum.groupby(["trade_date", "exchange", "product", "product_cn", "unit"], as_index=False)
        .agg(warrant_qty=("warrant_qty", "sum"), daily_change=("daily_change", "sum"))
        .sort_values(["trade_date", "exchange", "product"])
        .reset_index(drop=True)
    )

    wide_em = df_em_aligned.pivot(index="trade_date", columns="product", values="warrant_qty").sort_index()
    wide_tot = df_tot.pivot(index="trade_date", columns="product", values="warrant_qty").sort_index()

    # 6. Write clean files
    df_sum.to_parquet(OUT_DIR / "shfe_ine_warrant_summary_2020_2026.parquet", index=False)
    df_sum.to_csv(OUT_DIR / "shfe_ine_warrant_summary_2020_2026.csv", index=False)

    df_det.to_parquet(OUT_DIR / "shfe_ine_warrant_detail_2020_2026.parquet", index=False)
    df_det.to_csv(OUT_DIR / "shfe_ine_warrant_detail_2020_2026.csv", index=False)

    df_em_aligned.to_parquet(OUT_DIR / "shfe_ine_warrant_eastmoney_aligned_2020_2026.parquet", index=False)
    df_em_aligned.to_csv(OUT_DIR / "shfe_ine_warrant_eastmoney_aligned_2020_2026.csv", index=False)

    wide_em.to_csv(OUT_DIR / "shfe_ine_warrant_wide_eastmoney_aligned_2020_2026.csv")
    wide_tot.to_csv(OUT_DIR / "shfe_ine_warrant_wide_official_total_2020_2026.csv")

    # 7. Product coverage summary
    prod_rows = []
    for (ex, prod), g in df_em_aligned.groupby(["exchange", "product"], sort=True):
        gs = df_sum[(df_sum["exchange"] == ex) & (df_sum["product"] == prod)]
        gd = df_det[(df_det["exchange"] == ex) & (df_det["product"] == prod)]
        scopes = sorted(gs["scope"].unique())
        last = g.iloc[-1]
        last_tot = df_tot[(df_tot["exchange"] == ex) & (df_tot["product"] == prod)].iloc[-1]
        prod_rows.append(
            {
                "exchange": ex,
                "product": prod,
                "product_cn": last["product_cn"],
                "unit": last["unit"],
                "trading_days": int(len(g)),
                "min_date": str(g["trade_date"].min()),
                "max_date": str(g["trade_date"].max()),
                "scopes": ",".join(scopes),
                "n_regions": int(gd["region"].nunique()),
                "n_warehouses": int(gd["warehouse_name"].nunique()),
                "detail_rows": int(len(gd)),
                "latest_eastmoney_aligned_qty": last["warrant_qty"],
                "latest_official_total_qty": last_tot["warrant_qty"],
            }
        )
    pd.DataFrame(prod_rows).to_csv(OUT_DIR / "summary_by_product.csv", index=False)

    print("=== CLEAN 2020-2026 SHFE+INE EXPORT COMPLETE ===")
    print(f"Trading days: {len(snapshots)} ({snapshots[0][0]} .. {snapshots[-1][0]}) | Products: {df_em_aligned['product'].nunique()}")
    print(f"Summary rows (by scope, 0 nulls): {len(df_sum):,}")
    print(f"Eastmoney-aligned rows (0 nulls): {len(df_em_aligned):,}")
    print(f"Warehouse/factory detail rows (0 nulls): {len(df_det):,} ({df_det['warehouse_name'].nunique()} warehouses, {df_det['region'].nunique()} regions)")
    print(f"Verification: Eastmoney overlap {len(ov_keys)}/{len(ov_keys)} exact (0 diffs) | detail sum max diff = {max_det_diff}")


if __name__ == "__main__":
    main()
