"""Read-only Point-in-Time loader for digest_v2 views & facts from PostgreSQL ima_reports.

Strictly enforces PIT availability resolution:
1. source_available_at (when present)
2. pdf_created_at (when present and not >24h after first_seen_at)
3. Conservative end-of-day publish_date 23:59:59+08:00 (ensures date-only reports
   are never used on their own publication day or same-evening night session).
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
import os
from pathlib import Path
import re
import sys
import types
from typing import Any
from zoneinfo import ZoneInfo

import psycopg

def _load_product_catalog() -> dict[str, dict[str, Any]]:
    try:
        from agent.luna_digest_v2_labels import PRODUCT_CATALOG
        return PRODUCT_CATALOG
    except ModuleNotFoundError as exc:
        if exc.name == "pymupdf":
            sys.modules.setdefault("pymupdf", types.ModuleType("pymupdf"))
            from agent.luna_digest_v2_labels import PRODUCT_CATALOG
            return PRODUCT_CATALOG
        raise

PRODUCT_CATALOG = _load_product_catalog()

LOCAL_TZ = ZoneInfo("Asia/Shanghai")
PG_SERVICE_FILE = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/postgresql/pg_service.conf")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# Exclude financial/index products — strictly commodity futures
EXCLUDED_SECTORS = frozenset({"股指", "金融", "其他"})


def build_commodity_product_map(available_market_symbols: set[str]) -> tuple[dict[str, tuple[str, str]], dict[str, tuple[str, str]]]:
    """Return (product_name -> (symbol, sector), symbol -> (canonical_product_name, sector)).

    Only keeps single-symbol commodity futures present in available_market_symbols.
    """
    prod_to_sym: dict[str, tuple[str, str]] = {}
    sym_to_prod: dict[str, tuple[str, str]] = {}
    for pname, meta in PRODUCT_CATALOG.items():
        sector = str(meta.get("sector") or "其他")
        if sector in EXCLUDED_SECTORS:
            continue
        sym_raw = str(meta.get("symbol") or "").strip().upper()
        if not sym_raw or "/" in sym_raw:
            continue
        if sym_raw not in available_market_symbols:
            continue
        prod_to_sym[pname] = (sym_raw, sector)
        if sym_raw not in sym_to_prod:
            sym_to_prod[sym_raw] = (pname, sector)
    # Explicit aliases commonly appearing in target_product / canonical_product
    alias_pairs = [
        ("PVC", "聚氯乙烯"),
        ("PP", "聚丙烯"),
        ("PE", "聚乙烯"),
        ("LLDPE", "聚乙烯"),
        ("LPG", "液化石油气"),
        ("MEG", "乙二醇"),
        ("PTA", "PTA"),
        ("橡胶", "天然橡胶"),
        ("沪铜", "铜"),
        ("沪铝", "铝"),
        ("沪锌", "锌"),
        ("沪镍", "镍"),
        ("沪锡", "锡"),
        ("沪铅", "铅"),
        ("沪金", "黄金"),
        ("沪银", "白银"),
        ("热卷", "热轧卷板"),
        ("螺纹", "螺纹钢"),
        ("铁矿", "铁矿石"),
        ("菜籽油", "菜油"),
        ("菜籽粕", "菜粕"),
    ]
    for alias, canon in alias_pairs:
        if canon in prod_to_sym and alias not in prod_to_sym:
            prod_to_sym[alias] = prod_to_sym[canon]
    return prod_to_sym, sym_to_prod


def resolve_pit_available_at(
    source_available_at: datetime | None,
    pdf_created_at: datetime | None,
    first_seen_at: datetime | None,
    publish_date: str | None,
    report_date: date | None,
) -> tuple[datetime | None, str]:
    """Resolve strictly conservative PIT available_at timestamp and provenance source."""
    if source_available_at is not None:
        return source_available_at.astimezone(LOCAL_TZ), "source_available_at"
    if pdf_created_at is not None:
        pdf_local = pdf_created_at.astimezone(LOCAL_TZ)
        # Guard against bogus future clock metadata in PDF headers
        if first_seen_at is not None:
            fs_local = first_seen_at.astimezone(LOCAL_TZ)
            if pdf_local <= fs_local + timedelta(hours=24):
                return pdf_local, "pdf_created_at"
            return fs_local, "first_seen_at_clamped"
        return pdf_local, "pdf_created_at"
    d_str = publish_date if (publish_date and _ISO_DATE_RE.fullmatch(publish_date)) else (
        report_date.isoformat() if report_date is not None else None
    )
    if d_str:
        # Conservative EOD timestamp so it can NEVER leak into same-day or same-evening night session
        d_obj = date.fromisoformat(d_str)
        return datetime.combine(d_obj, time(23, 59, 59), LOCAL_TZ), "publish_date_conservative_eod"
    if first_seen_at is not None:
        return first_seen_at.astimezone(LOCAL_TZ), "first_seen_at"
    return None, "missing"


@dataclass
class ViewRecord:
    pdf_sha256: str
    symbol: str
    institution: str
    available_at: datetime
    avail_source: str
    topic_slot: str
    stance_type: str
    metric_direction: str
    price_implication: str
    conviction: str
    strategy_action: str
    horizon_bucket: str
    assertion_role: str
    is_specialist: bool


@dataclass
class FactRecord:
    pdf_sha256: str
    symbol: str
    institution: str
    available_at: datetime
    canonical_metric: str
    metric_category: str
    measure_type: str
    comparison_kind: str
    value_std: float


@dataclass
class ReportCorpus:
    views_by_symbol: dict[str, list[ViewRecord]]
    facts_by_symbol: dict[str, list[FactRecord]]
    avail_source_counts: dict[str, int]
    total_runs_loaded: int
    total_views_loaded: int
    total_facts_loaded: int


def load_report_corpus(
    prod_to_sym: dict[str, tuple[str, str]],
    *,
    min_date: str = "2026-08-20",
    max_date: str = "2026-11-30",
) -> ReportCorpus:
    """Read-only load of latest-run views and objective facts for commodity futures."""
    os.environ.setdefault("PGSERVICEFILE", str(PG_SERVICE_FILE))
    conn_kwargs = {"service": "ima_reports"}
    views_by_symbol: dict[str, list[ViewRecord]] = defaultdict(list)
    facts_by_symbol: dict[str, list[FactRecord]] = defaultdict(list)
    avail_counts: Counter[str] = Counter()

    with psycopg.connect(**conn_kwargs) as conn:
        conn.execute("SET TRANSACTION READ ONLY")

        # 1. Load latest runs + identities metadata once into RAM
        run_meta: dict[str, tuple[str, str, datetime, str, bool]] = {}
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT r.run_id, r.pdf_sha256, r.report_date, r.first_seen_at,
                       COALESCE(r.source_available_at, i.source_available_at) AS src_avail,
                       i.pdf_created_at, i.publish_date,
                       COALESCE(NULLIF(i.institution, ''), r.publishers[1], '未知机构') AS inst,
                       COALESCE(cardinality(r.products), 0) AS n_prods
                FROM ima_reports.digest_v2_latest_runs r
                LEFT JOIN ima_reports.digest_v2_report_identities i USING (pdf_sha256)
                WHERE COALESCE(i.publish_date, r.report_date::text) >= %s
                  AND COALESCE(i.publish_date, r.report_date::text) <= %s
                """,
                (min_date, max_date),
            )
            for row in cur:
                run_id, sha, rdate, first_seen, src_avail, pdf_ct, pub_date, inst, n_prods = row
                avail_dt, src_tag = resolve_pit_available_at(src_avail, pdf_ct, first_seen, pub_date, rdate)
                if avail_dt is None:
                    continue
                avail_counts[src_tag] += 1
                run_meta[run_id] = (sha, str(inst or "未知机构"), avail_dt, src_tag, int(n_prods or 0) == 1)

        # 2. Load structured views joined to run_meta
        total_views = 0
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT v.run_id, v.target_product, v.topic_slot, v.stance_type,
                       v.metric_direction, v.price_implication, v.conviction,
                       v.strategy_action, v.horizon_bucket, v.assertion_role
                FROM ima_reports.digest_v2_views v
                JOIN ima_reports.digest_v2_latest_runs r USING (run_id)
                LEFT JOIN ima_reports.digest_v2_report_identities i ON i.pdf_sha256 = r.pdf_sha256
                WHERE COALESCE(i.publish_date, r.report_date::text) >= %s
                  AND COALESCE(i.publish_date, r.report_date::text) <= %s
                  AND v.review_status IN ('verified', 'code_validated', 'pending')
                """,
                (min_date, max_date),
            )
            for row in cur:
                run_id, target_prod, topic, stance, mdir, pimp, conv, act, hor, arole = row
                meta = run_meta.get(run_id)
                if meta is None or not target_prod:
                    continue
                mapped = prod_to_sym.get(str(target_prod).strip())
                if mapped is None:
                    continue
                sym = mapped[0]
                sha, inst, avail_dt, src_tag, is_spec = meta
                views_by_symbol[sym].append(
                    ViewRecord(
                        pdf_sha256=sha,
                        symbol=sym,
                        institution=inst,
                        available_at=avail_dt,
                        avail_source=src_tag,
                        topic_slot=str(topic or "other"),
                        stance_type=str(stance or ""),
                        metric_direction=str(mdir or "unknown"),
                        price_implication=str(pimp or "unknown"),
                        conviction=str(conv or "unknown"),
                        strategy_action=str(act or "none"),
                        horizon_bucket=str(hor or "unspecified"),
                        assertion_role=str(arole or "unknown"),
                        is_specialist=is_spec,
                    )
                )
                total_views += 1

        # 3. Load objective facts for inventory change & basis_spread
        total_facts = 0
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT f.run_id, f.canonical_product, f.canonical_metric, f.metric_category,
                       f.measure_type, f.comparison_kind, f.value_std
                FROM ima_reports.digest_v2_facts f
                JOIN ima_reports.digest_v2_latest_runs r USING (run_id)
                LEFT JOIN ima_reports.digest_v2_report_identities i ON i.pdf_sha256 = r.pdf_sha256
                WHERE COALESCE(i.publish_date, r.report_date::text) >= %s
                  AND COALESCE(i.publish_date, r.report_date::text) <= %s
                  AND f.canonical_metric IN ('inventory', 'basis_spread', 'operating_rate', 'profit_margin')
                  AND f.value_std IS NOT NULL
                  AND f.review_status IN ('verified', 'code_validated', 'pending')
                """,
                (min_date, max_date),
            )
            for row in cur:
                run_id, cprod, cmetric, mcat, mtype, ckind, val_std = row
                meta = run_meta.get(run_id)
                if meta is None or not cprod:
                    continue
                mapped = prod_to_sym.get(str(cprod).strip())
                if mapped is None:
                    continue
                sym = mapped[0]
                sha, inst, avail_dt, _, _ = meta
                try:
                    fv = float(val_std)
                except (TypeError, ValueError):
                    continue
                facts_by_symbol[sym].append(
                    FactRecord(
                        pdf_sha256=sha,
                        symbol=sym,
                        institution=inst,
                        available_at=avail_dt,
                        canonical_metric=str(cmetric),
                        metric_category=str(mcat),
                        measure_type=str(mtype),
                        comparison_kind=str(ckind),
                        value_std=fv,
                    )
                )
                total_facts += 1

    # Sort chronologically by available_at for fast causal sliding-window scans
    for sym in views_by_symbol:
        views_by_symbol[sym].sort(key=lambda r: r.available_at)
    for sym in facts_by_symbol:
        facts_by_symbol[sym].sort(key=lambda r: r.available_at)

    return ReportCorpus(
        views_by_symbol=dict(views_by_symbol),
        facts_by_symbol=dict(facts_by_symbol),
        avail_source_counts=dict(avail_counts),
        total_runs_loaded=len(run_meta),
        total_views_loaded=total_views,
        total_facts_loaded=total_facts,
    )
