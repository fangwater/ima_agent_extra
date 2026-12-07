"""Transactional, repeatable PostgreSQL storage for luna_digest_v2 bundles."""
from __future__ import annotations

import argparse
from datetime import date
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import random
import threading
import time
from typing import Any

from .luna_digest_v2_contract import TRADE_VIEW_FIELDS, VIEW_OUTPUT_SCHEMA_VERSION
from .luna_digest_v2_fact_norm import NORM_FIELDS, enrich_fact_normalization, resolve_fact_asof
from .luna_digest_v2_labels import extract_report_identity, load_report_identities_from_db, preserve_unresolved_byline
from .luna_digest_v2_scale_sync import SCALE_SCHEMA_PATH, has_scale_tables, sync_single_sha_in_tx
from .luna_digest_initial import _hash
from .report_byline import native_cache_version
from .ocr_byline import OCR_VERSION
from .price_implication import derived_price_implication
from .view_usage import usage_patch
from .section_bylines import pdf_section_bylines
from .paths import ROOT, local_path, read_json, sanitize_pg_value
from .storage import AnalysisStore

VERSION = "luna-digest-v2-store-v2"
SCHEMA_PATH = ROOT / "db/digest_v2_schema.sql"
# Cap concurrent PG connections per worker process so 48-worker digestion bursts
# wait cleanly in Python RAM instead of exhausting max_connections or lock_timeout.
_IMPORT_RO_SEMAPHORE = threading.Semaphore(8)
_IMPORT_WRITE_SEMAPHORE = threading.Semaphore(2)


def _storage_version(bundle: dict[str, Any]) -> str:
    schema = bundle.get("view_output_schema_version")
    return f"{bundle['version']}+{schema}" if schema else bundle["version"]


def compute_run_id(bundle: dict[str, Any]) -> str:
    return "v2-" + _hash({
        "pdf_sha256": bundle["pdf_sha256"],
        "version": _storage_version(bundle),
        "model": bundle["model"],
    })[:32]


def _parse_decimal(val: Any) -> Decimal | None:
    if val is None or val == "":
        return None
    try:
        d = Decimal(str(val))
    except (InvalidOperation, ValueError):
        return None
    return d if d.is_finite() else None


def _parse_date(val: Any) -> date | None:
    if val is None or val == "":
        return None
    try:
        return date.fromisoformat(str(val))
    except ValueError:
        return None


def _normalization_values(fact: dict[str, Any]) -> tuple:
    return tuple(_parse_decimal(fact[key]) if key == "value_std" else fact[key] for key in NORM_FIELDS)


class DigestV2Store:
    def __init__(self, connection=None, *, session_factory=None):
        self._store = AnalysisStore(connection=connection)
        self._session_factory = session_factory

    def session(self):
        if self._session_factory is not None:
            return self._session_factory()
        return self._store.session()

    def migrate(self, *, include_scale: bool = True) -> dict[str, Any]:
        ddl = SCHEMA_PATH.read_text(encoding="utf-8")
        scale_ddl = SCALE_SCHEMA_PATH.read_text(encoding="utf-8") if include_scale and SCALE_SCHEMA_PATH.is_file() else None
        with self.session() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(hashtext('ima_reports.digest_v2.schema'))")
            conn.execute(ddl)
            if scale_ddl:
                conn.execute(scale_ddl)
        return {"schema": "digest_v2", "scale": bool(scale_ddl), "status": "migrated"}

    def migrate_scale(self) -> dict[str, Any]:
        ddl = SCALE_SCHEMA_PATH.read_text(encoding="utf-8")
        with self.session() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(hashtext('ima_reports.digest_v2.scale_schema'))")
            conn.execute(ddl)
        return {"schema": "digest_v2_scale", "status": "migrated"}

    def import_bundle(
        self,
        bundle_path: str | Path,
        *,
        dry_run: bool = False,
        defer_scale_sync: bool = False,
    ) -> dict[str, Any]:
        from psycopg.types.json import Jsonb

        path = local_path(bundle_path)
        bundle = sanitize_pg_value(read_json(path))
        projection = bundle.get("non_price_projection")
        if projection:
            from .repair_non_price_directions import replay_projection
            replay_projection(bundle)
        pdf_sha = bundle["pdf_sha256"]
        run_id = compute_run_id(bundle)
        rel_bundle = str(path.relative_to(ROOT))
        facts = list({f["item_id"]: f for f in bundle.get("facts", [])}.values())
        views = list({v["item_id"]: v for v in bundle.get("views", [])}.values())

        # Pre-check metadata & extract PDF identity outside the write lock so PyMuPDF I/O never holds DB locks.
        precomputed_identity = None
        if not dry_run:
            with _IMPORT_RO_SEMAPHORE:
                with self.session() as ro_conn:
                    meta_row = ro_conn.execute(
                        """
                        SELECT
                            f.sha256,
                            (SELECT max(r.report_date) FROM ima_reports.reports r WHERE r.sha256 = f.sha256) AS report_date,
                            (SELECT min(r.title) FROM ima_reports.reports r WHERE r.sha256 = f.sha256) AS title,
                            (SELECT array_agg(DISTINCT r.publisher) FILTER (WHERE r.publisher IS NOT NULL AND r.publisher <> '')
                             FROM ima_reports.reports r WHERE r.sha256 = f.sha256) AS publishers,
                            (SELECT array_agg(DISTINCT p ORDER BY p)
                             FROM ima_reports.reports r, unnest(r.products) AS p
                             WHERE r.sha256 = f.sha256) AS products
                        FROM ima_reports.files f
                        WHERE f.sha256 = %s
                        """,
                        (pdf_sha,),
                    ).fetchone()
                    if meta_row is None:
                        raise ValueError(f"PDF sha256 {pdf_sha} is not registered in ima_reports.files")
                    db_cached = (
                        load_report_identities_from_db(ro_conn, [pdf_sha]).get(pdf_sha)
                        if has_scale_tables(ro_conn)
                        else None
                    )
            if db_cached and db_cached.get("identity_version") in (native_cache_version(meta_row["products"]), OCR_VERSION):
                precomputed_identity = db_cached
            else:
                fn_date = meta_row["report_date"].isoformat() if isinstance(meta_row["report_date"], date) else None
                precomputed_identity = extract_report_identity(
                    bundle["pdf_path"],
                    pdf_sha,
                    title=meta_row["title"],
                    db_publishers=list(meta_row["publishers"] or []),
                    products=list(meta_row["products"] or []),
                    filename_date=fn_date,
                    conn=None,
                    persist_file_cache=False,
                )

                if preserve_unresolved_byline(db_cached, precomputed_identity):
                    precomputed_identity = db_cached

        section_bylines = {}
        if (precomputed_identity is not None and not precomputed_identity.get("analyst_name")
                and precomputed_identity.get("byline_status") in (None, "section_or_roster")):
            section_bylines = pdf_section_bylines(bundle["pdf_path"], pdf_sha, views)

        def _run_write_tx() -> dict[str, Any]:
            with self.session() as conn:
                if not dry_run:
                    conn.execute("SET LOCAL lock_timeout = '120s'")
                if projection:
                    from .repair_non_price_directions import projection_state
                    state = projection_state(conn, bundle, run_id, lock=not dry_run)
                    if state:
                        return {"run_id": run_id, "pdf_sha256": pdf_sha, "projection_status": state,
                                "dry_run": dry_run}
                row = conn.execute(
                    """
                    SELECT
                        f.sha256,
                        (SELECT array_agg(DISTINCT p ORDER BY p)
                         FROM ima_reports.reports r, unnest(r.products) AS p
                         WHERE r.sha256 = f.sha256) AS products
                    FROM ima_reports.files f
                    WHERE f.sha256 = %s
                    """,
                    (pdf_sha,),
                ).fetchone()
                if row is None:
                    raise ValueError(f"PDF sha256 {pdf_sha} is not registered in ima_reports.files")

                if dry_run:
                    existing = conn.execute(
                        "SELECT run_id FROM ima_reports.digest_v2_runs WHERE run_id = %s",
                        (run_id,),
                    ).fetchone()
                    return {
                        "run_id": run_id,
                        "pdf_sha256": pdf_sha,
                        "dry_run": True,
                        "would_update": existing is not None,
                        "facts": len(facts),
                        "views": len(views),
                    }

                conn.execute(
                    """
                    INSERT INTO ima_reports.digest_v2_runs (
                        run_id, pdf_sha256, pdf_path, runner_version, model, page_count,
                        skipped_pages, admission_mode, counts, usage, visual_gaps,
                        review_omissions, stage_failures, bundle_path
                    ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    ON CONFLICT (run_id) DO UPDATE SET
                        pdf_path = EXCLUDED.pdf_path,
                        skipped_pages = EXCLUDED.skipped_pages,
                        admission_mode = EXCLUDED.admission_mode,
                        counts = EXCLUDED.counts,
                        usage = EXCLUDED.usage,
                        visual_gaps = EXCLUDED.visual_gaps,
                        review_omissions = EXCLUDED.review_omissions,
                        stage_failures = EXCLUDED.stage_failures,
                        bundle_path = EXCLUDED.bundle_path,
                        updated_at = now()
                    """,
                    (
                        run_id,
                        pdf_sha,
                        bundle["pdf_path"],
                        _storage_version(bundle),
                        bundle["model"],
                        int(bundle["page_count"]),
                        Jsonb(bundle.get("skipped_pages", [])),
                        bundle.get("admission_mode", "partial_item_level"),
                        Jsonb(bundle.get("counts", {})),
                        Jsonb(bundle.get("usage", {})),
                        Jsonb(bundle.get("visual_gaps", [])),
                        Jsonb(bundle.get("review_omissions", [])),
                        Jsonb(bundle.get("stage_failures", [])),
                        rel_bundle,
                    ),
                )

                conn.execute("DELETE FROM ima_reports.digest_v2_facts WHERE run_id = %s", (run_id,))
                conn.execute("DELETE FROM ima_reports.digest_v2_views WHERE run_id = %s", (run_id,))

                for f in facts:
                    legacy = any(key not in f for key in NORM_FIELDS)
                    norm = enrich_fact_normalization(f, row["products"] or bundle.get("products")) if legacy else f
                    asof = _parse_date(f.get("asof"))
                    if legacy and asof is None:
                        asof = _parse_date(resolve_fact_asof(
                            f.get("period_text"), f.get("quote"), raw_value_text=f.get("raw_value_text"),
                        ))
                    conn.execute(
                        f"""
                        INSERT INTO ima_reports.digest_v2_facts (
                            run_id, item_id, pdf_sha256, page_number, kind, subject, metric,
                            metric_category, raw_value_text, value, unit, measure_type,
                            comparison_kind, comparison_basis_text, period_text, asof,
                            source_name, source_role, statement, quote, evidence,
                            diagnostics, review_status, review_reason, {", ".join(NORM_FIELDS)}
                        ) VALUES ({", ".join(["%s"] * (24 + len(NORM_FIELDS)))})
                        """,
                        (
                            run_id,
                            f["item_id"],
                            pdf_sha,
                            int(f["page_number"]),
                            f["kind"],
                            f["subject"],
                            f["metric"],
                            f["metric_category"],
                            f.get("raw_value_text"),
                            _parse_decimal(f.get("value")),
                            f.get("unit"),
                            f["measure_type"],
                            f["comparison_kind"],
                            f.get("comparison_basis_text"),
                            f.get("period_text"),
                            asof,
                            f.get("source_name"),
                            f["source_role"],
                            f["statement"],
                            f["quote"],
                            Jsonb(f.get("evidence") or {}),
                            Jsonb(f.get("diagnostics") or []),
                            f["review_status"],
                            f.get("review_reason"),
                            *_normalization_values(norm),
                        ),
                    )

                for v in views:
                    conn.execute(
                        f"""
                        INSERT INTO ima_reports.digest_v2_views (
                            run_id, item_id, pdf_sha256, page_number, kind, subject, contract,
                            topic_slot, direction, price_direction, price_level, horizon_text,
                            horizon_start, horizon_end, condition_text, assertion_role,
                            attribution_kind, attribution_name, statement, quote, evidence,
                            diagnostics, review_status, review_reason,
                            target_product, stance_type, metric_direction, price_implication,
                            conviction, strategy_action, horizon_bucket, driver_tags, template_statement, derived_implication_v1, section_byline_v1,
                            {", ".join(TRADE_VIEW_FIELDS)}
                        ) VALUES ({", ".join(["%s"] * (35 + len(TRADE_VIEW_FIELDS)))})
                        """,
                        (
                            run_id,
                            v["item_id"],
                            pdf_sha,
                            int(v["page_number"]),
                            v["kind"],
                            v["subject"],
                            v.get("contract"),
                            v["topic_slot"],
                            v["direction"],
                            v.get("price_direction"),
                            v["price_level"],
                            v.get("horizon_text"),
                            _parse_date(v.get("horizon_start")),
                            _parse_date(v.get("horizon_end")),
                            v.get("condition_text"),
                            v["assertion_role"],
                            v["attribution_kind"],
                            v.get("attribution_name"),
                            v["statement"],
                            v["quote"],
                            Jsonb(v.get("evidence") or {}),
                            Jsonb(v.get("diagnostics") or []),
                            v["review_status"],
                            v.get("review_reason"),
                            v.get("target_product"),
                            v.get("stance_type"),
                            v.get("metric_direction"),
                            v.get("price_implication"),
                            v.get("conviction"),
                            v.get("strategy_action"),
                            v.get("horizon_bucket"),
                            Jsonb(v.get("driver_tags") or []),
                            v.get("template_statement"),
                            derived_price_implication(v),
                            Jsonb(section_bylines[v["item_id"]]) if v["item_id"] in section_bylines else None,
                            *(v.get(field) for field in TRADE_VIEW_FIELDS),
                        ),
                    )

                    patch = usage_patch({**v, "products": meta_row["products"]})
                    if patch:
                        conn.execute(
                            "INSERT INTO ima_reports.digest_v2_usage_v1 "
                            "(run_id,item_id,product,context_only,conviction,strategy_action) VALUES (%s,%s,%s,%s,%s,%s)",
                            (run_id, v["item_id"], *patch),
                        )

                if projection:
                    # Preserve separately audited labels that predate this projection.
                    conn.execute("""
                        UPDATE ima_reports.digest_v2_views v SET
                            section_byline_v1=coalesce(p.section_byline_v1,v.section_byline_v1),
                            derived_implication_v1=coalesce(p.derived_implication_v1,v.derived_implication_v1)
                        FROM ima_reports.digest_v2_views p WHERE p.run_id=%s AND v.run_id=%s
                          AND p.item_id=v.item_id AND
                          (p.section_byline_v1 IS NOT NULL OR p.derived_implication_v1 IS NOT NULL)
                        """, (projection["parent_run"],run_id))
                scale_sync_info = sync_single_sha_in_tx(
                    conn,
                    pdf_sha,
                    precomputed_identity=precomputed_identity,
                    defer_aggregates=defer_scale_sync,
                )
            return {
                "run_id": run_id,
                "pdf_sha256": pdf_sha,
                "dry_run": False,
                "facts": len(facts),
                "views": len(views),
                **scale_sync_info,
            }

        max_tx_attempts = 1 if dry_run else 3
        for tx_attempt in range(1, max_tx_attempts + 1):
            try:
                if dry_run:
                    return _run_write_tx()
                with _IMPORT_WRITE_SEMAPHORE:
                    return _run_write_tx()
            except Exception as exc:
                sqlstate = getattr(exc, "sqlstate", None)
                transient_lock = sqlstate in ("55P03", "40P01") or type(exc).__name__ in (
                    "LockNotAvailable",
                    "DeadlockDetected",
                )
                if not transient_lock or tx_attempt >= max_tx_attempts:
                    raise
                time.sleep(0.25 * tx_attempt + random.uniform(0.0, 0.25))
        raise RuntimeError("unreachable")

    def backfill_existing_facts(self, *, dry_run: bool = False) -> dict[str, Any]:
        """Refresh additive fields and fill missing dates in a single transaction."""
        columns = ", ".join(f"f.{key}" for key in NORM_FIELDS)
        assignments = ", ".join(f"{key} = %s" for key in NORM_FIELDS)
        with self.session() as conn:
            if not dry_run:
                conn.execute("SELECT pg_advisory_xact_lock(hashtext('ima_reports.digest_v2.schema'))")
            rows = conn.execute(
                f"""
                SELECT f.run_id, f.item_id, f.subject, f.metric, f.statement, f.value, f.unit,
                       f.measure_type, f.raw_value_text, f.period_text, f.quote, f.asof, m.products, {columns}
                FROM ima_reports.digest_v2_facts f
                LEFT JOIN ima_reports.digest_v2_report_meta m USING (pdf_sha256)
                ORDER BY f.run_id, f.item_id
                {"FOR UPDATE OF f" if not dry_run else ""}
                """
            ).fetchall()
            changes = []
            asof_filled = 0
            for row in rows:
                norm = _normalization_values(enrich_fact_normalization(row))
                asof = row["asof"]
                if asof is None:
                    asof = _parse_date(resolve_fact_asof(
                        row["period_text"], row["quote"], raw_value_text=row["raw_value_text"],
                    ))
                    asof_filled += int(asof is not None)
                if norm != _normalization_values(row) or asof != row["asof"]:
                    changes.append((*norm, asof, row["run_id"], row["item_id"]))
            if changes and not dry_run:
                with conn.cursor() as cursor:
                    cursor.executemany(
                        f"""
                        UPDATE ima_reports.digest_v2_facts
                        SET {assignments}, asof = COALESCE(asof, %s)
                        WHERE run_id = %s AND item_id = %s
                        """,
                        changes,
                    )
                    if cursor.rowcount != len(changes):
                        raise RuntimeError("Fact backfill update count differed from the computed changes")
        return {
            "dry_run": dry_run,
            "scanned": len(rows),
            "would_update": len(changes),
            "updated": 0 if dry_run else len(changes),
            "asof_filled": asof_filled,
        }

    def existing_shas(
        self, *, runner_version: str | None = None, model: str | None = None,
        exclude_stage_failures: bool = False,
    ) -> set[str]:
        clauses = []
        params: list[Any] = []
        if runner_version:
            clauses.append("runner_version = ANY(%s)")
            params.append([runner_version, f"{runner_version}+{VIEW_OUTPUT_SCHEMA_VERSION}"])
        if model:
            clauses.append("model = %s")
            params.append(model)
        if exclude_stage_failures:
            clauses.append("coalesce((counts->>'stage_failures')::int, 0) = 0")
        where_sql = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        with self.session() as conn:
            rows = conn.execute(
                f"SELECT DISTINCT pdf_sha256 FROM ima_reports.digest_v2_runs{where_sql}",
                params,
            ).fetchall()
        return {r["pdf_sha256"] for r in rows}

    def summary(self) -> dict[str, Any]:
        with self.session() as conn:
            runs = conn.execute("SELECT count(*) AS n FROM ima_reports.digest_v2_runs").fetchone()["n"]
            facts = conn.execute(
                "SELECT review_status, count(*) AS n FROM ima_reports.digest_v2_facts GROUP BY 1 ORDER BY 1"
            ).fetchall()
            views = conn.execute(
                "SELECT review_status, count(*) AS n FROM ima_reports.digest_v2_views GROUP BY 1 ORDER BY 1"
            ).fetchall()
        return {
            "runs": runs,
            "facts": {r["review_status"]: r["n"] for r in facts},
            "views": {r["review_status"]: r["n"] for r in views},
        }


def main():
    parser = argparse.ArgumentParser(description="Migrate, import and backfill luna_digest_v2 facts in PostgreSQL.")
    parser.add_argument("--migrate", action="store_true")
    parser.add_argument("--import-bundle", action="append", default=[])
    parser.add_argument("--backfill-facts", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--summary", action="store_true")
    args = parser.parse_args()

    store = DigestV2Store()
    out: dict[str, Any] = {}
    if args.migrate:
        out["migrate"] = store.migrate()
    if args.import_bundle:
        out["imports"] = [store.import_bundle(p, dry_run=args.dry_run) for p in args.import_bundle]
    if args.backfill_facts:
        out["backfill_facts"] = store.backfill_existing_facts(dry_run=args.dry_run)
    if args.summary or not (args.migrate or args.import_bundle or args.backfill_facts):
        out["summary"] = store.summary()
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
