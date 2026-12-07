# IMA Commodity Analyst Database — Python gRPC SDK

Native HTTP/2 + Protobuf client generated directly from `proto/analyst_db/v1/analyst_db.proto`.

## Quick Start

```python
from sdk.python.ima_analyst_db import AnalystDbClient

with AnalystDbClient("172.16.30.38:50055") as db:
    # 1. Database overview
    ov = db.get_overview()
    print(ov.stats.live_runs, ov.stats.institutions_count, ov.stats.analysts_count)

    # 2. Stream full-history PIT daily factor series across multiple commodities
    for pt in db.iter_factor_series(products=["铜", "黄金"], date_from="2026-01-01"):
        print(pt.product, pt.report_date, pt.rating_ewm_20, pt.gate_long)

    # 3. Search institutions & analysts
    analysts = db.list_analysts(institution="国泰君安期货", limit=20)
    for a in analysts.analysts:
        print(a.analyst_name, a.analyst_cert, a.report_count, list(a.top_products))

    # 4. Strict PIT view stream (source_available_at <= as_of)
    for v in db.iter_views(
        product="铜",
        price_implication="bullish",
        as_of_available_at="2026-11-15T09:00:00Z",
        limit=500,
    ):
        print(v.report_date, v.institution, v.analyst_name, v.statement)
```

## 观点期限

`horizon_bucket` 保存原始抽取值，包含 `daily`。`horizon_group` 用于按短、中、长期汇总。`time_reference_role` 区分回顾（`lookback`）、展望（`outlook`）和待核（`unspecified`），`time_reference_text` 给出绑定引文中的时间词。回顾的展望期限为 `unspecified`。「后市」等表述可以确认展望，但跨度仍未说明。原标 `daily` 的记录在引文能确认单日展望时归入短期。

单独筛选时间粒度可传入 `time_granularity="day"` 或 `"week"`。例如「上周铜价探底回升」的时间粒度是周，时间含义是回顾。

```python
with AnalystDbClient("127.0.0.1:50055") as db:
    for v in db.iter_views(product="铜", horizon_group="short_term", time_reference_role="outlook", limit=20):
        print(v.report_date, v.time_reference_text, v.statement)
```

## 品种、操作建议与核验范围

观点查询的 `product` 按条目对象筛选。用 `report_product` 可查报告带该品种标签的全部条目。返回的 `target_product`、`conviction` 和 `strategy_action` 保留原始值，`item_product`、`effective_conviction` 和 `effective_strategy_action` 是用于筛选的分析值。原文对作者操作或价格判断有单一、明确的表述时可以补标。强、中等和有保留描述的是措辞；这些档位没有经过预测命中率校准。

```python
with AnalystDbClient("127.0.0.1:50055") as db:
    mine = db.query_views(product="铜精矿", review_status="code_validated", limit=20)
    advice = db.query_views(product="铜", strategy_action="wait_and_see", limit=20)
    context = db.query_views(report_product="铜", product="锗", limit=20)
```

`review_status` 按原始状态精确筛选。`code_validated` 表示程序校验通过，`verified` 表示抽取流程的模型复核通过，`needs_code_repair` 表示待修。日频接口的 `status_scope="admitted"` 包含前两种状态，兼容旧名 `"verified"`。日期单元格的 `counts.code_validated`、`counts.model_verified`、`counts.not_admitted` 分别计数。选择 `"all"` 可查看含未准入记录的结果。

## Regenerating Stubs

Whenever `proto/analyst_db/v1/analyst_db.proto` changes:

```bash
./scripts/gen_proto.sh
```
