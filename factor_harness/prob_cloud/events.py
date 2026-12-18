"""Layer A, step 1: read-only extraction of admitted view events (PLAN §3.1, §4.1).

Row semantics (effective price implication, price-evidence holds, view_role, horizon_group,
product routing) are taken verbatim from the production exporter
`scripts/build_parquet_spec_preview.py::transform_db_row`, so the experiment measures the
same views that ship in `subjective_views`.

The PIT clock is re-derived here with an explicit evidence tier:
  * tier A `source_available_at`
  * tier B `pdf_created_at` (clamped to `first_seen_at` + 24h when PDF metadata is in the future)
  * tier C `first_seen_at`
  * tier D date only (doc_report_date / publish_date / report_date) -> conservative 23:59:59 local
A view enters signal day T iff `t_avail < prev_trading_day(T) 20:55 Asia/Shanghai`.
"""
from __future__ import annotations

from bisect import bisect_right
from datetime import date, datetime, time, timedelta
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
from typing import Any, Iterable
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

ROOT = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra")
DATA_DIR = ROOT / "data" / "view_prob_cloud"
EVENTS_PARQUET = DATA_DIR / "events_v1.parquet"
EVENTS_META = DATA_DIR / "events_v1.meta.json"
PG_SERVICE_FILE = ROOT / "postgresql" / "pg_service.conf"
EXPORTER_PATH = ROOT / "scripts" / "build_parquet_spec_preview.py"

LOCAL_TZ = ZoneInfo("Asia/Shanghai")
NIGHT_CUTOFF = time(20, 55)
CORPUS_MIN_DATE = "2025-02-15"
CORPUS_MAX_DATE = "2026-11-30"
EVENTS_VERSION = "prob-cloud-events-v1"

MAIN_ROLES = frozenset({"final_conclusion", "technical_level"})
MAIN_ROUTING = frozenset({"direct", "compound_split"})

DIR_VALUE = {"bullish": 1.0, "bearish": -1.0, "neutral": 0.0, "range": 0.0, "two_sided": 0.0}
CONV_VALUE = {"strong": 1.0, "moderate": 1.0, "hedged": 0.5}

GROUP_OF_BUCKET = {
    "daily": "D",
    "short_term": "S",
    "medium_term": "M",
    "long_term": "L",
    "unspecified": "U",
}

_REPORT_TYPE_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("daily", re.compile(r"日报|早报|晨报|晚报|日评|早评|晨会|晨间|夜盘|盘前|盘后|每日|日度|午评|收评|早盘|日刊")),
    ("weekly", re.compile(r"周报|周评|周度|周刊|周观点|周展望|一周|本周|下周|双周")),
    ("monthly", re.compile(r"月报|月度|月评|月刊|月展望")),
    ("quarterly_plus", re.compile(r"季报|季度|年报|年度|半年|中期策略|年中|展望20\d\d|20\d\d年.{0,6}(展望|策略)")),
    ("special", re.compile(r"专题|深度|调研|点评|报告|分析|研究")),
]


def classify_report_type(title: str | None) -> str:
    """Deterministic report-type classification from the title only (not a full-text review)."""
    t = (title or "").strip()
    if not t:
        return "unknown"
    for name, pat in _REPORT_TYPE_RULES:
        if pat.search(t):
            return name
    return "other"


def _load_exporter() -> Any:
    name = "_prob_cloud_exporter_semantics"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, EXPORTER_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _to_local(ts: datetime | None) -> datetime | None:
    if ts is None:
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=LOCAL_TZ)
    return ts.astimezone(LOCAL_TZ)


def _parse_iso_date(v: Any) -> date | None:
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    s = str(v).strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        try:
            return date.fromisoformat(s)
        except ValueError:
            return None
    return None


def resolve_available_at(
    source_available_at: datetime | None,
    pdf_created_at: datetime | None,
    first_seen_at: datetime | None,
    doc_report_date: Any,
    publish_date: Any,
    report_date: Any,
) -> tuple[datetime | None, str]:
    """Return (t_avail, tier). Conservative: date-only evidence is placed at 23:59:59 local."""
    sa = _to_local(source_available_at)
    if sa is not None:
        return sa, "A_source_available_at"
    pc = _to_local(pdf_created_at)
    fs = _to_local(first_seen_at)
    if pc is not None:
        if fs is not None and pc > fs + timedelta(hours=24):
            return fs, "C_first_seen_at_clamped"
        return pc, "B_pdf_created_at"
    if fs is not None:
        return fs, "C_first_seen_at"
    for v in (doc_report_date, publish_date, report_date):
        d = _parse_iso_date(v)
        if d is not None:
            return datetime.combine(d, time(23, 59, 59), LOCAL_TZ), "D_date_only_eod"
    return None, "missing"


class TradingCalendar:
    """Full-market trading calendar with the 20:55 night-session PIT cutoff."""

    def __init__(self, days: Iterable[str]):
        self.days: list[str] = sorted(set(days))
        self.index: dict[str, int] = {d: i for i, d in enumerate(self.days)}
        # cutoff(T_i) = days[i-1] 20:55 local; cutoff for i=0 is undefined (-inf)
        self._cutoff_ts: list[float] = [float("-inf")]
        for i in range(1, len(self.days)):
            dt = datetime.combine(date.fromisoformat(self.days[i - 1]), NIGHT_CUTOFF, LOCAL_TZ)
            self._cutoff_ts.append(dt.timestamp())

    def signal_day_index(self, t_avail: datetime) -> int | None:
        """Smallest i with t_avail < cutoff(T_i); None if beyond the calendar."""
        ts = t_avail.timestamp()
        i = bisect_right(self._cutoff_ts, ts)
        # bisect_right gives first cutoff strictly greater than ts
        if i >= len(self.days):
            return None
        return i

    def __len__(self) -> int:
        return len(self.days)


def load_trading_calendar() -> TradingCalendar:
    from ..long_horizon_cache import CACHE_PARQUET_PATH

    days = pd.read_parquet(CACHE_PARQUET_PATH, columns=["trading_day"])["trading_day"].unique()
    return TradingCalendar(str(d) for d in days)


def _extraction_sql(exporter: Any) -> str:
    base = exporter.BASE_SELECT
    base = base.replace(
        "v.derived_implication_v1,",
        "v.derived_implication_v1, v.horizon_bucket AS horizon_bucket_raw, lr.pdf_sha256,",
        1,
    )
    return base + """
WHERE v.review_status IN ('verified', 'code_validated')
  AND COALESCE(id.publish_date, lr.report_date::text) >= %(lo)s
  AND COALESCE(id.publish_date, lr.report_date::text) <= %(hi)s
"""


EVENT_COLUMNS = [
    "run_id", "item_id", "pdf_sha256", "symbol", "sector", "product_name", "routing_kind",
    "subject_chain_node", "institution", "attribution_kind", "cited_source_name",
    "src_key", "report_type", "view_role", "topic_slot", "stance_type",
    "price_implication", "conviction", "dir_value", "conv_value", "conv_missing",
    "horizon_group", "horizon_bucket_raw", "group", "horizon_end",
    "has_condition", "is_option_order", "t_avail_ts", "pit_tier", "signal_day",
    "main_eligible", "exclusion_reason",
]


def _event_from_transformed(
    raw: dict[str, Any],
    row: dict[str, Any],
    market_symbols: set[str],
    t_avail: datetime | None,
    tier: str,
    cal: TradingCalendar,
) -> dict[str, Any] | None:
    sym = str(row["product_code"]).upper()
    if sym not in market_symbols:
        return None
    imp = row["price_implication"]
    conv = row["conviction"] or "unknown"
    inst = (row.get("institution") or "").strip() or "未知机构"
    attr = row["attribution_kind"]
    cited = row.get("cited_source_name")
    if attr == "cited_source" and cited:
        src_key = f"cited:{cited}"  # common opinion source collapses across citing institutions (PLAN §4.2)
    else:
        src_key = f"inst:{inst}"
    bucket_raw = (raw.get("horizon_bucket_raw") or "").strip() or None
    hg = row["horizon_group"] or "unspecified"
    # Group follows the exporter's horizon_group (v4 overrides > v3); daily stays its own group D
    # (PLAN §4.1). The raw bucket is kept only for audit.
    group = GROUP_OF_BUCKET.get(hg, "U")
    sig_idx = cal.signal_day_index(t_avail) if t_avail is not None else None

    reason = ""
    if t_avail is None:
        reason = "no_pit_time"
    elif sig_idx is None:
        reason = "beyond_calendar"
    elif row["view_role"] not in MAIN_ROLES:
        reason = f"role:{row['view_role']}"
    elif row["product_routing_kind"] not in MAIN_ROUTING:
        reason = f"routing:{row['product_routing_kind']}"
    elif row["subject_chain_node"] is not None:
        reason = "chain_or_context_node"
    elif row["is_option_order"]:
        reason = "option_order"
    elif row["condition_text"]:
        reason = "conditional"
    elif imp not in DIR_VALUE:
        reason = "implication_unknown_or_held"

    h_end = row.get("horizon_end")
    return {
        "run_id": raw["run_id"],
        "item_id": raw["item_id"],
        "pdf_sha256": raw.get("pdf_sha256"),
        "symbol": sym,
        "sector": row["sector"],
        "product_name": row["product_name"],
        "routing_kind": row["product_routing_kind"],
        "subject_chain_node": row["subject_chain_node"],
        "institution": inst,
        "attribution_kind": attr,
        "cited_source_name": cited,
        "src_key": src_key,
        "report_type": classify_report_type(row.get("report_title")),
        "view_role": row["view_role"],
        "topic_slot": row["topic_slot"],
        "stance_type": row["stance_type"],
        "price_implication": imp,
        "conviction": conv,
        "dir_value": DIR_VALUE.get(imp, np.nan),
        "conv_value": CONV_VALUE.get(conv, 1.0),
        "conv_missing": conv not in CONV_VALUE,
        "horizon_group": hg,
        "horizon_bucket_raw": bucket_raw,
        "group": group,
        "horizon_end": h_end.isoformat() if isinstance(h_end, date) else None,
        "has_condition": bool(row["condition_text"]),
        "is_option_order": bool(row["is_option_order"]),
        "t_avail_ts": float(t_avail.timestamp()) if t_avail is not None else np.nan,
        "pit_tier": tier,
        "signal_day": cal.days[sig_idx] if sig_idx is not None else None,
        "main_eligible": reason == "",
        "exclusion_reason": reason or None,
    }


def extract_events(*, force: bool = False, limit: int | None = None) -> pd.DataFrame:
    """Stream admitted views (read-only), apply exporter semantics, cache to NVMe Parquet."""
    if EVENTS_PARQUET.exists() and not force and limit is None:
        return pd.read_parquet(EVENTS_PARQUET)

    import psycopg
    from psycopg.rows import dict_row

    exporter = _load_exporter()
    cal = load_trading_calendar()
    from ..long_horizon_cache import CACHE_PARQUET_PATH

    market_symbols = set(pd.read_parquet(CACHE_PARQUET_PATH, columns=["symbol"])["symbol"].unique())
    os.environ.setdefault("PGSERVICEFILE", str(PG_SERVICE_FILE))

    out: list[dict[str, Any]] = []
    run_ids: set[str] = set()
    n_raw = 0
    sql = _extraction_sql(exporter)
    if limit is not None:
        sql += f" LIMIT {int(limit)}"
    with psycopg.connect(service="ima_reports", row_factory=dict_row) as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        with conn.cursor(name="prob_cloud_events") as cur:
            cur.itersize = 20000
            cur.execute(sql, {"lo": CORPUS_MIN_DATE, "hi": CORPUS_MAX_DATE})
            for raw in cur:
                n_raw += 1
                run_ids.add(raw["run_id"])
                t_avail, tier = resolve_available_at(
                    raw.get("source_available_at"), raw.get("pdf_created_at"), raw.get("first_seen_at"),
                    raw.get("doc_report_date"), raw.get("publish_date"), raw.get("report_date"),
                )
                for row in exporter.transform_db_row(raw):
                    ev = _event_from_transformed(raw, row, market_symbols, t_avail, tier, cal)
                    if ev is not None:
                        out.append(ev)

    df = pd.DataFrame(out, columns=EVENT_COLUMNS)
    if limit is None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        df.to_parquet(EVENTS_PARQUET, index=False)
        meta = {
            "version": EVENTS_VERSION,
            "built_at": datetime.now(LOCAL_TZ).isoformat(),
            "corpus_dates": [CORPUS_MIN_DATE, CORPUS_MAX_DATE],
            "raw_view_rows": n_raw,
            "event_rows": int(len(df)),
            "run_id_set_sha256": hashlib.sha256("\n".join(sorted(run_ids)).encode()).hexdigest(),
            "exporter_sha256": hashlib.sha256(EXPORTER_PATH.read_bytes()).hexdigest(),
            "calendar": [cal.days[0], cal.days[-1], len(cal)],
        }
        EVENTS_META.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return df


if __name__ == "__main__":  # pragma: no cover
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--limit", type=int, default=None)
    a = ap.parse_args()
    d = extract_events(force=a.force, limit=a.limit)
    print(len(d))
    print(d["exclusion_reason"].fillna("MAIN").value_counts().head(20).to_string())
