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

## Regenerating Stubs

Whenever `proto/analyst_db/v1/analyst_db.proto` changes:

```bash
./scripts/gen_proto.sh
```
