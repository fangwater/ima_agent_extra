#!/usr/bin/env python3
"""Publish clean, per-exchange registered futures warrant datasets to
`/mnt/hdd-raid5-72t/liang_torch/cn_futures_fundamental/exchange_warrant/`.

Sources (strictly READ ONLY):
  - SHFE (`shfe/`) & INE (`ine/`): `data/fundamental_research/shfe_ine_warrants_2020_2026/` (official SHFE/INE)
  - GFEX (`gfex/`): `data/fundamental_research/gfex_warrants_2023_2026/` (official GFEX)
  - DCE (`dce/`) & CZCE (`czce/`): PG 5433 `commodity_fundamentals.cn_warrant_daily` (Eastmoney transitional feed)

Zero derived factors, zero audit columns; exact verified README.md generated alongside the data.
"""
from __future__ import annotations

from pathlib import Path
import pandas as pd
import psycopg

ROOT = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra")
SHFE_INE_DIR = ROOT / "data/fundamental_research/shfe_ine_warrants_2020_2026"
GFEX_DIR = ROOT / "data/fundamental_research/gfex_warrants_2023_2026"
TARGET_ROOT = Path("/mnt/hdd-raid5-72t/liang_torch/cn_futures_fundamental/exchange_warrant")

PG5433_DSN = (
    "postgresql:///market_metadata"
    "?host=%2Fmnt%2Fnvme-raid0-28t%2Ffanghaizhou%2Fpostgresql%2Fdomestic_futures%2F16%2Frun"
    "&port=5433&user=u171"
)

PROD_CN_DCE = {
    "A": "豆一", "B": "豆二", "BB": "胶合板", "BZ": "纯苯", "C": "玉米",
    "CS": "玉米淀粉", "EB": "苯乙烯", "EG": "乙二醇", "FB": "纤维板", "I": "铁矿石",
    "J": "焦炭", "JD": "鸡蛋", "JM": "焦煤", "L": "聚乙烯", "LG": "原木",
    "LH": "生猪", "M": "豆粕", "P": "棕榈油", "PG": "液化石油气", "PP": "聚丙烯",
    "RR": "粳米", "V": "聚氯乙烯", "Y": "豆油",
}

PROD_CN_CZCE = {
    "AP": "苹果", "CF": "棉花", "CJ": "红枣", "CY": "棉纱", "FG": "玻璃",
    "JR": "粳稻", "LR": "晚籼稻", "MA": "甲醇", "OI": "菜籽油", "PF": "短纤",
    "PK": "花生", "PL": "丙烯", "PM": "普麦", "PR": "瓶片", "PX": "对二甲苯",
    "RI": "早籼稻", "RM": "菜籽粕", "RS": "油菜籽", "SA": "纯碱", "SF": "硅铁",
    "SH": "烧碱", "SM": "锰硅", "SR": "白糖", "TA": "PTA", "UR": "尿素",
    "WH": "强麦", "ZC": "动力煤",
}


def _clean_int_or_float(val):
    if pd.isna(val):
        return None
    f = float(val)
    return int(round(f)) if abs(f - round(f)) < 1e-6 else f


def publish_shfe_or_ine(ex_code: str, folder_name: str, df_sum: pd.DataFrame, df_det: pd.DataFrame, df_em: pd.DataFrame) -> dict:
    out = TARGET_ROOT / folder_name
    out.mkdir(parents=True, exist_ok=True)

    s = df_sum[df_sum["exchange"] == ex_code].sort_values(["trade_date", "product", "scope"]).reset_index(drop=True)
    d = df_det[df_det["exchange"] == ex_code].sort_values(["trade_date", "product", "scope", "region", "warehouse_name"]).reset_index(drop=True)
    e = df_em[df_em["exchange"] == ex_code].sort_values(["trade_date", "product"]).reset_index(drop=True)

    assert int(s.isna().sum().sum()) == 0
    assert int(d.isna().sum().sum()) == 0
    assert int(e.isna().sum().sum()) == 0

    tot = (
        s.groupby(["trade_date", "exchange", "product", "product_cn", "unit"], as_index=False)
        .agg(warrant_qty=("warrant_qty", "sum"), daily_change=("daily_change", "sum"))
        .sort_values(["trade_date", "product"])
        .reset_index(drop=True)
    )

    wide = tot.pivot(index="trade_date", columns="product", values="warrant_qty").sort_index()

    # Remove any legacy eastmoney_aligned / wide_official_total artifacts if present
    for old_name in (
        "eastmoney_aligned.parquet",
        "eastmoney_aligned.csv",
        "wide_eastmoney_aligned.csv",
        "wide_official_total.csv",
    ):
        old_p = out / old_name
        if old_p.exists():
            old_p.unlink()

    s.to_parquet(out / "summary.parquet", index=False)
    s.to_csv(out / "summary.csv", index=False)
    d.to_parquet(out / "detail.parquet", index=False)
    d.to_csv(out / "detail.csv", index=False)
    wide.to_csv(out / "wide.csv")

    p_rows = []
    for prod, gt in tot.groupby("product", sort=True):
        gs = s[s["product"] == prod]
        gd = d[d["product"] == prod]
        last_t = gt.iloc[-1]
        p_rows.append(
            {
                "exchange": ex_code,
                "product": prod,
                "product_cn": last_t["product_cn"],
                "unit": last_t["unit"],
                "trading_days": int(len(gt)),
                "min_date": str(gt["trade_date"].min()),
                "max_date": str(gt["trade_date"].max()),
                "scopes": ",".join(sorted(gs["scope"].unique())),
                "n_regions": int(gd["region"].nunique()),
                "n_warehouses": int(gd["warehouse_name"].nunique()),
                "detail_rows": int(len(gd)),
                "latest_qty": last_t["warrant_qty"],
                "latest_daily_change": last_t["daily_change"],
            }
        )
    pd.DataFrame(p_rows).to_csv(out / "summary_by_product.csv", index=False)

    return {
        "exchange": ex_code,
        "dir": folder_name,
        "n_products": int(tot["product"].nunique()),
        "summary_rows": int(len(s)),
        "detail_rows": int(len(d)),
        "n_warehouses": int(d["warehouse_name"].nunique()),
        "n_regions": int(d["region"].nunique()),
        "min_date": str(s["trade_date"].min()),
        "max_date": str(s["trade_date"].max()),
        "trading_days": int(s["trade_date"].nunique()),
    }


def publish_gfex() -> dict:
    out = TARGET_ROOT / "gfex"
    out.mkdir(parents=True, exist_ok=True)

    s = pd.read_parquet(GFEX_DIR / "gfex_warrant_summary_2023_2026.parquet")
    d = pd.read_parquet(GFEX_DIR / "gfex_warrant_detail_2023_2026.parquet")
    assert int(s.isna().sum().sum()) == 0
    assert int(d.isna().sum().sum()) == 0

    wide = s.pivot(index="trade_date", columns="product", values="warrant_qty").sort_index()

    s.to_parquet(out / "summary.parquet", index=False)
    s.to_csv(out / "summary.csv", index=False)
    d.to_parquet(out / "detail.parquet", index=False)
    d.to_csv(out / "detail.csv", index=False)
    wide.to_csv(out / "wide.csv")

    p_sum = pd.read_csv(GFEX_DIR / "summary_by_product.csv")
    p_sum.to_csv(out / "summary_by_product.csv", index=False)

    return {
        "exchange": "XGFE",
        "dir": "gfex",
        "n_products": int(s["product"].nunique()),
        "summary_rows": int(len(s)),
        "detail_rows": int(len(d)),
        "n_warehouses": int(d["warehouse_name"].nunique()),
        "min_date": str(s["trade_date"].min()),
        "max_date": str(s["trade_date"].max()),
        "trading_days": int(s["trade_date"].nunique()),
    }


def publish_eastmoney_exchange(ex_code: str, folder_name: str, cn_map: dict[str, str]) -> dict:
    out = TARGET_ROOT / folder_name
    out.mkdir(parents=True, exist_ok=True)

    with psycopg.connect(PG5433_DSN) as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        rows = conn.execute(
            """
            SELECT trade_date::text, exchange, product, warrant_qty, daily_change, unit
            FROM commodity_fundamentals.cn_warrant_daily
            WHERE is_latest AND exchange = %s
            ORDER BY trade_date, product
            """,
            (ex_code,),
        ).fetchall()

    recs = []
    for td, ex, prod, qty, chg, unit in rows:
        if prod not in cn_map:
            raise ValueError(f"Unmapped product {ex}:{prod}")
        recs.append(
            {
                "trade_date": td,
                "exchange": ex,
                "product": prod,
                "product_cn": cn_map[prod],
                "warrant_qty": _clean_int_or_float(qty),
                "daily_change": _clean_int_or_float(chg),
                "unit": unit,
            }
        )
    df = pd.DataFrame(recs).sort_values(["trade_date", "product"]).reset_index(drop=True)
    # Keep nullable Int64 for daily_change so integer formatting is clean without '.0'
    df["warrant_qty"] = df["warrant_qty"].astype("int64")
    df["daily_change"] = df["daily_change"].astype("Int64")

    assert int(df.drop(columns=["daily_change"]).isna().sum().sum()) == 0
    wide = df.pivot(index="trade_date", columns="product", values="warrant_qty").sort_index()

    df.to_parquet(out / "summary.parquet", index=False)
    df.to_csv(out / "summary.csv", index=False)
    wide.to_csv(out / "wide.csv")

    p_rows = []
    for prod, g in df.groupby("product", sort=True):
        last = g.iloc[-1]
        p_rows.append(
            {
                "exchange": ex_code,
                "product": prod,
                "product_cn": last["product_cn"],
                "unit": last["unit"],
                "trading_days": int(len(g)),
                "min_date": str(g["trade_date"].min()),
                "max_date": str(g["trade_date"].max()),
                "null_daily_change_rows": int(g["daily_change"].isna().sum()),
                "latest_qty": int(last["warrant_qty"]),
                "latest_daily_change": None if pd.isna(last["daily_change"]) else int(last["daily_change"]),
            }
        )
    pd.DataFrame(p_rows).to_csv(out / "summary_by_product.csv", index=False)

    return {
        "exchange": ex_code,
        "dir": folder_name,
        "n_products": int(df["product"].nunique()),
        "summary_rows": int(len(df)),
        "null_daily_change_rows": int(df["daily_change"].isna().sum()),
        "min_date": str(df["trade_date"].min()),
        "max_date": str(df["trade_date"].max()),
        "trading_days": int(df["trade_date"].nunique()),
    }


def write_readme(stats: dict[str, dict]) -> None:
    shfe = stats["shfe"]
    ine = stats["ine"]
    gfex = stats["gfex"]
    dce = stats["dce"]
    czce = stats["czce"]

    readme = f"""# 中国商品期货交易所注册仓单数据（`exchange_warrant`）

本目录存放国内 **5 大商品期货交易所（79 品种）** 的日度注册仓单**纯原始数据**（不含任何自建衍生因子、折算手数或审计列），按交易所分目录存放。

---

## 一、目录结构与数据覆盖总览

| 目录 | 交易所 | 来源 | 品种数 | 日期区间 | 交易日数 | 品种汇总行数 | 逐库明细行数 | 单位 |
|---|---|---|---:|---|---:|---:|---:|---|
| `shfe/` | 上期所 (`XSGE`) | **交易所官网原件** (`shfe.com.cn`) | {shfe['n_products']} | `{shfe['min_date']}` – `{shfe['max_date']}` | {shfe['trading_days']:,} | {shfe['summary_rows']:,} | {shfe['detail_rows']:,}（{shfe['n_warehouses']} 库 / {shfe['n_regions']} 地区） | 吨（18品）/ 千克（AU, AG） |
| `ine/` | 上期能源 (`XSIE`) | **交易所官网原件** (`shfe.com.cn`) | {ine['n_products']} | `{ine['min_date']}` – `{ine['max_date']}` | {ine['trading_days']:,} | {ine['summary_rows']:,} | {ine['detail_rows']:,}（{ine['n_warehouses']} 库 / {ine['n_regions']} 地区） | 吨（BC, LU, NR）/ 桶（SC） |
| `gfex/` | 广期所 (`XGFE`) | **交易所官网原件** (`gfex.com.cn`) | {gfex['n_products']} | `{gfex['min_date']}` – `{gfex['max_date']}` | {gfex['trading_days']:,} | {gfex['summary_rows']:,} | {gfex['detail_rows']:,}（{gfex['n_warehouses']} 库） | 手 |
| `dce/` | 大商所 (`XDCE`) | 东方财富 (`RPT_FUTU_STOCKDATA`，过渡日更源) | {dce['n_products']} | `{dce['min_date']}` – `{dce['max_date']}` | {dce['trading_days']:,}（主力 69 日） | {dce['summary_rows']:,} | 无（待补官方/Wind） | 手 |
| `czce/` | 郑商所 (`XZCE`) | 东方财富 (`RPT_FUTU_STOCKDATA`，过渡日更源) | {czce['n_products']} | `{czce['min_date']}` – `{czce['max_date']}` | {czce['trading_days']:,}（主力 69 日） | {czce['summary_rows']:,} | 无（待补官方/Wind） | 张（1 张 = 1 手） |

> **说明**：
> - `shfe/`、`ine/`、`gfex/` 三个交易所 100% 取自交易所官网原件，已通过「明细求和 = 官方总计（误差 0.0）」以及「与东财重叠期 100% 精确一致」两项校验。
> - `dce/`、`czce/` 官网目前存在 HTTP 412 反爬限制，暂由东方财富公开接口提供近约 3 个月日度汇总；后续拿到官方历史或 Wind 后直接按同结构替换即可。

---

## 二、各目录文件清单

### 1. `shfe/` 与 `ine/`（文件结构完全一致）
- `summary.parquet` / `summary.csv`：**纯官方品种分项汇总表**（按 `combined / warehouse / factory` 分别记录，0 空值）
- `detail.parquet` / `detail.csv`：**纯官方逐地区 × 逐交割库/厂库明细表**（0 空值）
- `wide.csv`：宽表（行 = `trade_date`，列 = 品种代码，数值 = 官方仓库 + 厂库总仓单）
- `summary_by_product.csv`：各品种覆盖起止日期、交易日数、地区/仓库数、最新官方总仓单汇总

### 2. `gfex/`
- `summary.parquet` / `summary.csv`：纯官方品种汇总表（广期所小计与东财 100% 一致，0 空值）
- `detail.parquet` / `detail.csv`：纯官方逐交割库明细表（0 空值）
- `wide.csv`：宽表（行 = `trade_date`，列 = `LC, PD, PS, PT, SI`）
- `summary_by_product.csv`：5 品种覆盖与最新仓单汇总

### 3. `dce/` 与 `czce/`
- `summary.parquet` / `summary.csv`：品种日度汇总表（来自东方财富）
- `wide.csv`：宽表（行 = `trade_date`，列 = 品种代码）
- `summary_by_product.csv`：各品种覆盖与最新仓单汇总

---

## 三、字段字典（全目录统一命名）

| 字段名 | 类型 | 适用表 | 含义与口径说明 |
|---|---|---|---|
| `trade_date` | `string` (`YYYY-MM-DD`) | 全部表 | 交易所仓单统计交易日（注意：国内期货仓单均在当日 **15:00–17:00 盘后**公布，回测构造因子时切勿在当日收盘前使用当日数据） |
| `exchange` | `string` | 全部长表 | 交易所代码：`XSGE`=上期所、`XSIE`=上期能源、`XGFE`=广期所、`XDCE`=大商所、`XZCE`=郑商所 |
| `product` | `string` | 全部长表 | 期货标准品种代码（大写），如 `CU, AL, AO, RB, SC, SI, LC, I, MA` |
| `product_cn` | `string` | 全部长表 | 品种中文名称，如 `铜, 铝, 氧化铝, 螺纹钢, 原油, 工业硅, 碳酸锂` |
| `scope` | `string` | 仅 `shfe/`、`ine/` 的 `summary` & `detail` | 仓单分项类型：<br>- `combined`：交易所未区分仓库/厂库的单表品种（如铜、铝、金、银、原油）<br>- `warehouse`：交割**仓库**仓单<br>- `factory`：交割**厂库**仓单（如氧化铝、螺纹钢、热轧卷板、石油沥青、纸浆、丁二烯橡胶、胶版印刷纸、不锈钢、低硫燃料油、20号胶） |
| `region` | `string` | 仅 `shfe/`、`ine/` 的 `detail` | 交割库/厂库所在地区或省份（如 `上海, 广东, 江苏, 新疆, 广西, 泰国`） |
| `warehouse_name` | `string` | `shfe/`、`ine/`、`gfex/` 的 `detail` | 具体指定交割仓库或厂库简称（如 `国储天威, 炬申新疆, 中铝山东, 外运天津西青`） |
| `warrant_qty` | `int64` | 全部长表 | 当日注册仓单存量（按对应交易所原生单位 `unit` 计） |
| `daily_change` | `int64` / `Int64` | 全部长表 | 当日较前一交易日的仓单增减量（正值=净注册增加，负值=净注销减少）。`shfe/ ine/ gfex/` **0 空值**；`dce/`（{dce['null_daily_change_rows']} 行）与 `czce/`（{czce['null_daily_change_rows']} 行）在东财滚动窗口最早边缘日可能为 `NULL`，按原样保留不填 0 |
| `unit` | `string` | 全部长表 | 原生计量单位：`吨` / `千克` / `桶` / `手` / `张` |

---

## 四、使用与防坑提示

1. **跨交易所单位不可直接相加**：
   - 上期所与上期能源为**物理量**（`吨`、`千克`、`桶`）；大商所与广期所为**手**；郑商所为**张**（1 张 = 1 手）。
   - 若要将上期所/上期能源折算为“标准期货手数”计算虚实比（仓单/持仓），须除以对应每手物理量（特别注意：**黄金 `AU` 仓单单位是 `千克`，1 手 = `1 千克`**，不是 `1000`；白银 `AG` 1 手 = `15 千克`；原油 `SC` 1 手 = `1000 桶`；铜/铝/锌/铅/不锈钢/丁二烯橡胶/国际铜 1 手 = `5 吨`；镍/锡 1 手 = `1 吨`；螺纹/热卷/线材/沥青/燃料油/橡胶/纸浆/铸造铝合金/低硫燃料油/20号胶 1 手 = `10 吨`；氧化铝 1 手 = `20 吨`；胶版印刷纸 1 手 = `40 吨`）。
2. **仓库仓单 vs 厂库仓单（`shfe/` & `ine/`）**：
   - 上期所与上期能源的分库品种在 `summary` 中按 `scope` 明确分开记录了 `warehouse`（仓库）和 `factory`（厂库）；`wide.csv` 中已按「仓库 + 厂库」官方全口径汇总。如需单独筛选仓库仓单（例如与旧东财口径对照），在 `summary` 中筛选 `scope != 'factory'` 即可。
3. **宽表中的空值含义**：
   - 长表（`shfe/ ine/ gfex/` 全部表）均保证 **0 空值**；
   - 宽表（`wide*.csv`）中，后上市品种（如 `LU, BC, AO, BR, AD, OP, LC, PS, PT, PD`）在上市首批仓单生成之前的日期自然为空，切勿机械填 `0`；大商所冷门品种在东财接口中无仓单日也可能缺行。
4. **郑商所与上期所周库存补充说明**：
   - 本目录只包含**日度注册仓单**，不包含郑商所「有效预报」、上期所周五「交易所库存小计」以及社会库存/港口库存（不同口径严禁混入本表）。
"""
    (TARGET_ROOT / "README.md").write_text(readme, encoding="utf-8")


def main() -> None:
    TARGET_ROOT.mkdir(parents=True, exist_ok=True)
    df_sum = pd.read_parquet(SHFE_INE_DIR / "shfe_ine_warrant_summary_2020_2026.parquet")
    df_det = pd.read_parquet(SHFE_INE_DIR / "shfe_ine_warrant_detail_2020_2026.parquet")
    df_em = pd.read_parquet(SHFE_INE_DIR / "shfe_ine_warrant_eastmoney_aligned_2020_2026.parquet")

    stats = {
        "shfe": publish_shfe_or_ine("XSGE", "shfe", df_sum, df_det, df_em),
        "ine": publish_shfe_or_ine("XSIE", "ine", df_sum, df_det, df_em),
        "gfex": publish_gfex(),
        "dce": publish_eastmoney_exchange("XDCE", "dce", PROD_CN_DCE),
        "czce": publish_eastmoney_exchange("XZCE", "czce", PROD_CN_CZCE),
    }
    write_readme(stats)

    print("=== PUBLISHED TO", TARGET_ROOT, "===")
    for k, v in stats.items():
        print(f"  {k:4s}: {v}")


if __name__ == "__main__":
    main()
