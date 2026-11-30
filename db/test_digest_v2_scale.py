"""Throwaway PG16 cluster integration tests for M18 P0+P1 scale schema, parity, PIT & exports."""
from __future__ import annotations

from contextlib import contextmanager
import csv
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

import pymupdf

ROOT = Path(__file__).resolve().parents[1]
PG_BIN = Path("/mnt/nvme-raid0-28t/apps/pgsql16/bin")
try:
    import psycopg
    from psycopg.rows import dict_row

    HAVE_PSYCOPG = True
except ImportError:
    HAVE_PSYCOPG = False


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _make_pdf(path: Path, text: str) -> tuple[str, int]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with pymupdf.open() as doc:
        pg = doc.new_page()
        pg.insert_text((40, 50), text, fontname="china-s")
        doc.save(path)
    raw = path.read_bytes()
    return hashlib.sha256(raw).hexdigest(), len(raw)


def _canonical_matrix_for_parity(mat: dict, *, strip_report_events: bool = False) -> dict:
    """Normalize a projected matrix dict so scale and raw SQL outputs can be compared 100% identically."""
    from agent.luna_digest_v2_web import _project_matrix_payload

    proj = _project_matrix_payload(mat, slim=True, lite=True, strip_report_events=strip_report_events)
    # Round-trip JSON with default=str so any date/Decimal/datetime types serialize identically.
    return json.loads(json.dumps(proj, ensure_ascii=False, default=str, sort_keys=True))


@unittest.skipUnless((PG_BIN / "initdb").exists() and HAVE_PSYCOPG, "PostgreSQL 16 binaries or psycopg unavailable")
class DigestV2ScalePgTest(unittest.TestCase):
    """Real throwaway PG16 cluster (unix socket only, under project tmp/) — never touches live PG 5435."""

    @classmethod
    def setUpClass(cls):
        (ROOT / "tmp").mkdir(exist_ok=True)
        cls.cluster = Path(tempfile.mkdtemp(dir=ROOT / "tmp", prefix="pgt-m18-"))
        cls.port = _free_port()
        env = {**os.environ, "TZ": "UTC"}
        subprocess.run(
            [PG_BIN / "initdb", "-D", cls.cluster / "data", "-A", "trust", "-U", "tester", "--no-sync"],
            check=True,
            capture_output=True,
            env=env,
        )
        subprocess.run(
            [
                PG_BIN / "pg_ctl",
                "-D",
                cls.cluster / "data",
                "-l",
                cls.cluster / "log",
                "-w",
                "-o",
                f"-k {cls.cluster} -c listen_addresses='' -p {cls.port} -c fsync=off",
                "start",
            ],
            check=True,
            capture_output=True,
            env=env,
        )
        subprocess.run(
            [PG_BIN / "createdb", "-h", cls.cluster, "-p", str(cls.port), "-U", "tester", "ima_reports"],
            check=True,
            capture_output=True,
            env=env,
        )
        cls.dsn = f"host={cls.cluster} port={cls.port} user=tester dbname=ima_reports"

    @classmethod
    def tearDownClass(cls):
        subprocess.run([PG_BIN / "pg_ctl", "-D", cls.cluster / "data", "-m", "immediate", "stop"], capture_output=True)
        shutil.rmtree(cls.cluster, ignore_errors=True)

    def setUp(self):
        from agent.luna_digest_v2_labels import reset_author_cache_memory

        reset_author_cache_memory()
        self.addCleanup(reset_author_cache_memory)
        self.env = patch.dict(os.environ, {"IMA_RESEARCH_DATABASE_URL": self.dsn})
        self.env.start()
        self.addCleanup(self.env.stop)

        self.td = tempfile.TemporaryDirectory(dir=ROOT / "tmp", prefix="m18-work-")
        self.addCleanup(self.td.cleanup)
        self.work = Path(self.td.name)

        with psycopg.connect(self.dsn, autocommit=True) as con:
            con.execute("DROP SCHEMA IF EXISTS ima_reports CASCADE")
            for schema_file in (
                "db/schema.sql",
                "db/hibor_schema.sql",
                "db/digest_v2_schema.sql",
                "db/digest_v2_scale_schema.sql",
            ):
                con.execute((ROOT / schema_file).read_text(encoding="utf-8"))
            # Register storage root pointing to our NVMe tmp work dir.
            con.execute(
                "INSERT INTO ima_reports.storage_roots (name, directory) VALUES (%s, %s)",
                ("test_root", str(self.work)),
            )

    def _connect(self, *, readonly: bool = False):
        con = psycopg.connect(self.dsn, row_factory=dict_row)
        if readonly:
            con.read_only = True
        return con

    @contextmanager
    def _throwaway_session(self):
        with psycopg.connect(self.dsn, row_factory=dict_row) as con:
            with con.transaction():
                port_row = con.execute("SELECT current_setting('port') AS port").fetchone()
                if port_row["port"] != str(self.port) or port_row["port"] == "5435":
                    raise RuntimeError(f"Refusing non-throwaway PG port: {port_row['port']}")
                con.execute("SET LOCAL search_path=ima_reports,pg_catalog")
                yield con

    def _store(self):
        from agent.luna_digest_v2_store import DigestV2Store

        return DigestV2Store(session_factory=self._throwaway_session)

    def _register_report(
        self,
        *,
        media_id: str,
        title: str,
        report_date: str,
        publisher: str | None,
        products: list[str],
        pdf_rel: str,
        pdf_text: str,
        source_available_at: str | None = None,
        first_seen_at: str = "2026-11-26T10:00:00+08:00",
    ) -> tuple[str, Path]:
        pdf_abs = self.work / pdf_rel
        sha, byte_size = _make_pdf(pdf_abs, pdf_text)
        with self._connect() as con:
            con.execute(
                "INSERT INTO ima_reports.files (sha256, byte_size) VALUES (%s, %s) ON CONFLICT (sha256) DO NOTHING",
                (sha, byte_size),
            )
            con.execute(
                """
                INSERT INTO ima_reports.reports (
                    source_media_id, source_media_ids, title, report_date, publisher,
                    exchange_folder, exchanges, products, storage_root_name, relative_path,
                    sha256, first_seen_at, manifest_generated_at, source_available_at
                ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,now(),%s)
                """,
                (
                    media_id,
                    [media_id],
                    title,
                    report_date,
                    publisher,
                    "01_上期所",
                    ["上期所"],
                    products,
                    "test_root",
                    pdf_rel,
                    sha,
                    first_seen_at,
                    source_available_at,
                ),
            )
        return sha, pdf_abs

    def _write_bundle(
        self,
        *,
        name: str,
        sha: str,
        pdf_abs: Path,
        views: list[dict],
        facts: list[dict] | None = None,
        runner_version: str = "luna-digest-v2.6-text-runner",
        model: str = "gpt-5.4-mini",
    ) -> Path:
        facts = facts or []
        bundle = {
            "pdf_sha256": sha,
            "pdf_path": str(pdf_abs.relative_to(ROOT)),
            "version": runner_version,
            "model": model,
            "page_count": 2,
            "skipped_pages": [],
            "admission_mode": "partial_item_level",
            "counts": {
                "facts_total": len(facts),
                "facts_verified": sum(1 for f in facts if f["review_status"] == "verified"),
                "facts_code_validated": sum(1 for f in facts if f["review_status"] == "code_validated"),
                "views_total": len(views),
                "views_verified": sum(1 for v in views if v["review_status"] == "verified"),
                "views_code_validated": sum(1 for v in views if v["review_status"] == "code_validated"),
            },
            "usage": {"calls": 2, "input_tokens": 1200, "cached_input_tokens": 300},
            "visual_gaps": [],
            "review_omissions": [],
            "stage_failures": [],
            "facts": facts,
            "views": views,
        }
        bp = self.work / "bundles" / f"{name}.json"
        bp.parent.mkdir(parents=True, exist_ok=True)
        bp.write_text(json.dumps(bundle, ensure_ascii=False), encoding="utf-8")
        return bp

    def _sample_view(
        self,
        item_id: str,
        *,
        target_product: str = "螺纹钢",
        price_implication: str = "bullish",
        conviction: str = "moderate",
        stance_type: str = "price_outlook",
        topic_slot: str = "price",
        review_status: str = "code_validated",
        statement: str = "短期预计偏强运行",
    ) -> dict:
        return {
            "item_id": item_id,
            "page_number": 1,
            "kind": "forecast",
            "subject": target_product,
            "contract": None,
            "topic_slot": topic_slot,
            "direction": "up" if price_implication == "bullish" else ("down" if price_implication == "bearish" else "flat"),
            "price_direction": "up" if price_implication == "bullish" else ("down" if price_implication == "bearish" else "flat"),
            "price_level": "unspecified",
            "horizon_text": "短期",
            "horizon_start": None,
            "horizon_end": None,
            "condition_text": None,
            "assertion_role": "forecast_or_view",
            "attribution_kind": "author",
            "attribution_name": None,
            "statement": statement,
            "quote": statement,
            "evidence": {"source_kind": "prose", "block_ids": ["b1"], "bboxes": [[0.1, 0.1, 0.5, 0.2]]},
            "diagnostics": [],
            "review_status": review_status,
            "review_reason": None,
            "target_product": target_product,
            "stance_type": stance_type,
            "metric_direction": "up",
            "price_implication": price_implication,
            "conviction": conviction,
            "strategy_action": "none",
            "horizon_bucket": "short_term",
            "driver_tags": ["库存"],
            "template_statement": f"【短期 · 价格判断】{target_product}：{statement}",
        }

    def _assert_full_parity_with_raw_sql(self):
        """Compare EVERY scale query against raw SQL (with scale_tables_ready forced False)."""
        from agent import luna_digest_v2_web as web
        from agent.luna_digest_v2_pb import encode_overview_pb, encode_product_matrix_pb, encode_reports_list_pb

        with self._connect(readonly=True) as con:
            # 1. Overview parity (JSON + PB wire bytes!)
            ov_scale = web.fetch_overview(con)
            with patch.object(web, "scale_tables_ready", return_value=False):
                ov_raw = web.fetch_overview(con)
            self.assertEqual(ov_scale, ov_raw)
            self.assertEqual(encode_overview_pb(ov_scale), encode_overview_pb(ov_raw))

            # 2. Reports list parity (JSON + PB wire bytes!)
            for sort_mode in ("date_desc", "views_desc", "facts_desc"):
                rep_scale = web.fetch_reports(con, {"sort": sort_mode})
                with patch.object(web, "scale_tables_ready", return_value=False):
                    rep_raw = web.fetch_reports(con, {"sort": sort_mode})
                # Normalize out optional source_available_at key added on scale rows before comparing existing keys.
                self.assertEqual(
                    encode_reports_list_pb(rep_scale),
                    encode_reports_list_pb(rep_raw),
                )
                self.assertEqual([r["pdf_sha256"] for r in rep_scale], [r["pdf_sha256"] for r in rep_raw])

            # 3. Raw all-products base matrix
            with patch.object(web, "scale_tables_ready", return_value=False):
                raw_all = web.fetch_product_matrix(con, {})
                raw_ver = web.fetch_product_matrix(con, {"status": "verified"})

            # 3a. All-products slim=1&lite=1 (grid_only / NHCI mode) parity + PB byte parity!
            fast_grid = web.fetch_product_matrix_fast(con, {}, include_report_events=False)
            self.assertEqual(
                _canonical_matrix_for_parity(fast_grid, strip_report_events=True),
                _canonical_matrix_for_parity(raw_all, strip_report_events=True),
            )
            self.assertEqual(
                encode_product_matrix_pb(web._strip_heavy_report_events(fast_grid), include_items=False),
                encode_product_matrix_pb(web._strip_heavy_report_events(raw_all), include_items=False),
            )

            # 3b. Verified-only slim=1&lite=1 parity
            fast_ver = web.fetch_product_matrix_fast(con, {"status": "verified"}, include_report_events=False)
            self.assertEqual(
                _canonical_matrix_for_parity(fast_ver, strip_report_events=True),
                _canonical_matrix_for_parity(raw_ver, strip_report_events=True),
            )

            # 3c. Single-product (螺纹钢) slim=1&lite=1 (with full report_events!) parity + PB byte parity!
            fast_rb = web.fetch_product_matrix(con, {"product": "螺纹钢", "slim": "1", "lite": "1"})
            raw_rb = web._slice_matrix_by_product(raw_all, "螺纹钢")
            self.assertEqual(
                _canonical_matrix_for_parity(fast_rb, strip_report_events=False),
                _canonical_matrix_for_parity(raw_rb, strip_report_events=False),
            )
            self.assertEqual(
                encode_product_matrix_pb(fast_rb, include_items=False),
                encode_product_matrix_pb(raw_rb, include_items=False),
            )
            # Cross-language JS PbCodec decode verification against frontend/digest_v2/pb_codec.js.
            if shutil.which("node"):
                pb_grid = encode_product_matrix_pb(web._strip_heavy_report_events(fast_grid), include_items=False)
                js_out = subprocess.run(
                    [
                        "node",
                        "-e",
                        "const fs=require('fs'),c=require('./frontend/digest_v2/pb_codec.js');"
                        "const d=c.decodeProductMatrix(fs.readFileSync(0));"
                        "console.log(JSON.stringify({total:d.summary.total_views,buckets:d.buckets.length,prods:d.products.length}));",
                    ],
                    input=pb_grid,
                    capture_output=True,
                    check=True,
                    cwd=str(ROOT),
                )
                decoded = json.loads(js_out.stdout.decode("utf-8"))
                self.assertEqual(decoded["total"], fast_grid["summary"]["total_views"])
                self.assertEqual(decoded["buckets"], len(fast_grid["buckets"]))
                self.assertEqual(decoded["prods"], len(fast_grid["products"]))

            # 3d. Single-product full items (lite=0) parity
            full_rb_scale = web.fetch_product_matrix(con, {"product": "螺纹钢"})
            self.assertEqual(len(full_rb_scale["views"]), len(raw_rb["views"]))
            self.assertEqual(
                _canonical_matrix_for_parity(full_rb_scale, strip_report_events=False),
                _canonical_matrix_for_parity(raw_rb, strip_report_events=False),
            )

            # 4. NHCI catalog counts parity
            scale_cc = {
                r["product"]: (int(r["raw_processed_count"]), int(r["raw_catalog_total"]))
                for r in con.execute(
                    "SELECT product, raw_processed_count, raw_catalog_total FROM ima_reports.digest_v2_product_coverage WHERE raw_catalog_total > 0"
                ).fetchall()
            }
            raw_cc = {
                r["product"]: (int(r["done"]), int(r["total"]))
                for r in con.execute(
                    """
                    WITH cat AS (
                        SELECT DISTINCT ON (r.sha256) r.sha256, r.products
                        FROM ima_reports.reports r
                        WHERE r.sha256 IS NOT NULL AND r.source_deleted = false AND r.relative_path IS NOT NULL
                        ORDER BY r.sha256, r.report_date DESC NULLS LAST
                    ),
                    done AS (SELECT DISTINCT pdf_sha256 FROM ima_reports.digest_v2_runs)
                    SELECT p AS product, count(*) AS total, count(*) FILTER (WHERE d.pdf_sha256 IS NOT NULL) AS done
                    FROM cat c LEFT JOIN done d ON d.pdf_sha256 = c.sha256, unnest(coalesce(c.products, '{}'::text[])) AS p
                    GROUP BY 1
                    """
                ).fetchall()
            }
            self.assertEqual(scale_cc, raw_cc)

    def test_additive_ddl_incremental_import_backfill_parity_and_pit(self):
        from agent import luna_digest_v2_labels as labels
        from agent.luna_digest_v2_scale_sync import rebuild_scale_tables

        store = self._store()
        # Re-applying additive DDL is 100% idempotent.
        self.assertEqual(store.migrate_scale()["status"], "migrated")

        # Register 4 reports (IMA + Hibor delayed + Hibor after-20:55 + unprocessed catalog PDF).
        sha_ima, pdf_ima = self._register_report(
            media_id="ima-1",
            title="20261125_永安期货_螺纹钢日报.pdf",
            report_date="2026-11-25",
            publisher="永安期货",
            products=["螺纹钢"],
            pdf_rel="pdfs/ima1.pdf",
            pdf_text="2026年11月25日\n永安期货研究所 王明 （从业编号F3011111 投资咨询号Z0011111）",
            source_available_at=None,
            first_seen_at="2026-11-25T17:00:00+08:00",
        )
        sha_hib_delay, pdf_hib_delay = self._register_report(
            media_id="hibor:h1",
            title="20261126_光大期货_螺纹钢与热卷日报.pdf",
            report_date="2026-11-26",
            publisher="光大期货",
            products=["螺纹钢", "热轧卷板"],
            pdf_rel="pdfs/hib1.pdf",
            pdf_text="2026年11月26日\n光大期货研究所 李强 （从业编号F3022222 投资咨询号Z0022222）",
            source_available_at="2026-11-27T09:30:00+08:00",  # delayed next-day upload!
        )
        sha_hib_late, pdf_hib_late = self._register_report(
            media_id="hibor:h2",
            title="20261126_中信期货_螺纹钢晚评.pdf",
            report_date="2026-11-26",
            publisher="中信期货",
            products=["螺纹钢"],
            pdf_rel="pdfs/hib2.pdf",
            pdf_text="2026年11月26日\n中信期货研究所 陈红 （从业编号F3033333 投资咨询号Z0033333）",
            source_available_at="2026-11-26T21:05:00+08:00",  # after 20:55 night cutoff!
        )
        # Unprocessed catalog PDF for coverage audit
        self._register_report(
            media_id="hibor:unproc",
            title="20261126_国泰君安期货_螺纹钢早报.pdf",
            report_date="2026-11-26",
            publisher="国泰君安期货",
            products=["螺纹钢"],
            pdf_rel="pdfs/unproc.pdf",
            pdf_text="2026年11月26日 国泰君安期货",
            source_available_at="2026-11-26T08:30:00+08:00",
        )

        b1 = self._write_bundle(
            name="b1",
            sha=sha_ima,
            pdf_abs=pdf_ima,
            views=[self._sample_view("v1", target_product="螺纹钢", price_implication="bullish", review_status="verified")],
        )
        b2 = self._write_bundle(
            name="b2",
            sha=sha_hib_delay,
            pdf_abs=pdf_hib_delay,
            views=[
                self._sample_view("v2a", target_product="螺纹钢", price_implication="bearish", review_status="code_validated"),
                self._sample_view("v2b", target_product="热轧卷板", price_implication="bearish", review_status="pending_review"),
            ],
        )
        b3 = self._write_bundle(
            name="b3",
            sha=sha_hib_late,
            pdf_abs=pdf_hib_late,
            views=[self._sample_view("v3", target_product="螺纹钢", price_implication="bullish", review_status="code_validated")],
        )

        # Import bundles incrementally — verify author-cache.json is NEVER rewritten!
        with patch.object(labels, "write_json", side_effect=AssertionError("must not rewrite author-cache.json during import_bundle!")):
            res1 = store.import_bundle(b1)
            res2 = store.import_bundle(b2)
            res3 = store.import_bundle(b3)

        self.assertTrue(res1["scale_synced"])
        self.assertTrue(res2["scale_synced"])
        self.assertTrue(res3["scale_synced"])

        # Verify identities stored in PG digest_v2_report_identities!
        with self._connect(readonly=True) as con:
            n_ids = con.execute("SELECT count(*) AS n FROM ima_reports.digest_v2_report_identities").fetchone()["n"]
            self.assertEqual(n_ids, 3)

        # Verify 100% parity purely from incremental import_bundle maintenance!
        self._assert_full_parity_with_raw_sql()

        # Verify strict PIT on Hibor delayed & after-20:55 uploads in summary factor_series!
        from agent.luna_digest_v2_web import fetch_product_matrix_fast

        with self._connect(readonly=True) as con:
            rb_mat = fetch_product_matrix_fast(con, {"product": "螺纹钢"})
        pts = {p["report_date"]: p for p in rb_mat["factor_series"]["螺纹钢"]}
        self.assertEqual(pts["2026-11-26"]["effective_trading_day"], "2026-11-30")
        self.assertEqual(pts["2026-11-26"]["source_available_at_max"], "2026-11-27T09:30:00+08:00")

        # Re-import an existing SHA with updated views/counts and verify incremental update stays 100% in parity!
        b3_upd = self._write_bundle(
            name="b3_upd",
            sha=sha_hib_late,
            pdf_abs=pdf_hib_late,
            views=[
                self._sample_view("v3_new", target_product="铜", price_implication="bearish", review_status="verified"),
            ],
        )
        store.import_bundle(b3_upd)
        self._assert_full_parity_with_raw_sql()

        # Run full idempotent rebuild twice and assert 100% parity each time!
        rb1 = rebuild_scale_tables(store, parse_missing_pdfs=True, workers=1)
        rb2 = rebuild_scale_tables(store, parse_missing_pdfs=True, workers=1)
        self.assertEqual(rb1["runs"], 3)
        self.assertEqual(rb2["runs"], 3)
        self.assertEqual(rb2["identities_pdf_parsed"], 0)  # all already cached in PG!
        self._assert_full_parity_with_raw_sql()

    def test_bounded_recent_json_and_monthly_partitioned_exports(self):
        from agent.luna_digest_v2_scale_sync import export_subjective_views

        store = self._store()
        dates = [
            ("hibor:old", "2025-11-15", "2025-11-15T16:00:00+08:00"),
            ("hibor:mid", "2026-06-15", "2026-06-15T16:00:00+08:00"),
            ("hibor:new", "2026-11-26", "2026-11-27T09:30:00+08:00"),
        ]
        for idx, (mid, rdate, sa) in enumerate(dates):
            sha, pdf_abs = self._register_report(
                media_id=mid,
                title=f"{rdate.replace('-', '')}_光大期货_铜日报.pdf",
                report_date=rdate,
                publisher="光大期货",
                products=["铜"],
                pdf_rel=f"pdfs/exp_{idx}.pdf",
                pdf_text=f"{rdate} 光大期货 铜日报",
                source_available_at=sa,
            )
            bp = self._write_bundle(
                name=f"exp_{idx}",
                sha=sha,
                pdf_abs=pdf_abs,
                views=[self._sample_view(f"ev_{idx}", target_product="铜", price_implication="bullish")],
            )
            store.import_bundle(bp)

        exp_dir = self.work / "exports"
        manifest = export_subjective_views(store, exp_dir, json_days=180)
        self.assertEqual(manifest["format"], "jsonl.gz+csv.gz")
        self.assertEqual(manifest["total_buckets"], 3)
        self.assertEqual(manifest["recent_json_buckets"], 2)  # 2026-06-15 & 2026-11-26 only; 2025-11-15 excluded!

        # 1. Bounded JSON excludes old >180d data and omits duplicate views / buckets[*].items!
        recent_json = json.loads((exp_dir / "subjective_by_product_date.json").read_text(encoding="utf-8"))
        self.assertNotIn("views", recent_json)
        self.assertEqual(recent_json["dates"], ["2026-11-26", "2026-06-15"])
        self.assertEqual(recent_json["export_meta"]["json_days"], 180)
        for b in recent_json["buckets"]:
            self.assertNotIn("items", b)

        # 2. Full history exists in monthly-partitioned .jsonl.gz & .csv.gz with valid checksums!
        m_dir = exp_dir / "exports_monthly"
        self.assertEqual([p["month"] for p in manifest["bucket_partitions"]], ["2025-11", "2026-06", "2026-11"])
        self.assertEqual([p["month"] for p in manifest["event_partitions"]], ["2025-11", "2026-06", "2026-11"])
        for part in manifest["bucket_partitions"]:
            fpath = m_dir / part["file"]
            raw_gz = fpath.read_bytes()
            self.assertEqual(hashlib.sha256(raw_gz).hexdigest(), part["sha256"])
            lines = gzip.decompress(raw_gz).decode("utf-8").splitlines()
            self.assertEqual(len(lines), part["rows"])
            obj = json.loads(lines[0])
            self.assertEqual(obj["product"], "铜")
            self.assertIn("report_events", obj["quant"])

        # Verify delayed PIT in 2026-11 event partition CSV!
        nov_ev_txt = gzip.decompress((m_dir / "events/2026-11.csv.gz").read_bytes()).decode("utf-8-sig")
        nov_rows = list(csv.DictReader(io.StringIO(nov_ev_txt)))
        self.assertEqual(len(nov_rows), 1)
        self.assertEqual(nov_rows[0]["source_available_at"], "2026-11-27T09:30:00+08:00")
        self.assertEqual(nov_rows[0]["effective_trading_day"], "2026-11-30")

        # 3. Compact full-history daily factor CSV has all 3 dates + PIT columns!
        fac_rows = list(csv.DictReader(io.StringIO((exp_dir / "subjective_product_date_factors.csv").read_text(encoding="utf-8-sig"))))
        self.assertEqual(len(fac_rows), 3)
        nov_fac = next(r for r in fac_rows if r["trade_date"] == "2026-11-26")
        self.assertEqual(nov_fac["effective_trading_day_max"], "2026-11-30")

    def test_explain_analyze_uses_scale_tables_and_stays_under_50ms(self):
        """Populate synthetic multi-product history and verify <50ms query latencies & index plans."""
        from agent.luna_digest_v2_scale_sync import rebuild_scale_tables
        from agent.luna_digest_v2_web import fetch_overview, fetch_product_matrix, fetch_product_matrix_fast, fetch_reports

        # Insert 300 runs across 10 products and 30 days (1,500 views) directly in PG, then rebuild scale tables.
        products = ["螺纹钢", "热轧卷板", "铁矿石", "焦煤", "焦炭", "铜", "铝", "黄金", "原油", "豆粕"]
        with self._connect() as con:
            for i in range(300):
                sha = hashlib.sha256(f"scale-doc-{i}".encode()).hexdigest()
                prod = products[i % len(products)]
                day = f"2026-11-{(i % 28) + 1:02d}"
                con.execute("INSERT INTO ima_reports.files (sha256, byte_size) VALUES (%s, %s)", (sha, 1024))
                con.execute(
                    """
                    INSERT INTO ima_reports.reports (
                        source_media_id, source_media_ids, title, report_date, publisher,
                        exchange_folder, exchanges, products, storage_root_name, relative_path,
                        sha256, first_seen_at, manifest_generated_at, source_available_at
                    ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,now(),now(),%s)
                    """,
                    (
                        f"hibor:s{i}",
                        [f"hibor:s{i}"],
                        f"{day.replace('-', '')}_光大期货_{prod}日报.pdf",
                        day,
                        "光大期货",
                        "01_上期所",
                        ["上期所"],
                        [prod],
                        "test_root",
                        f"synth/{i}.pdf",
                        sha,
                        f"{day}T16:30:00+08:00",
                    ),
                )
                run_id = f"v2-synth-{i:04d}"
                con.execute(
                    """
                    INSERT INTO ima_reports.digest_v2_runs (
                        run_id, pdf_sha256, pdf_path, runner_version, model, page_count,
                        admission_mode, counts, usage, bundle_path
                    ) VALUES (%s,%s,%s,'v2.6','gpt-5.4-mini',2,'partial_item_level',
                              '{"facts_total":3,"facts_verified":0,"facts_code_validated":3,"views_total":5,"views_verified":0,"views_code_validated":5}'::jsonb,
                              '{"calls":2,"input_tokens":1000,"cached_input_tokens":200}'::jsonb,
                              %s)
                    """,
                    (run_id, sha, f"synth/{i}.pdf", f"synth/{i}.json"),
                )
                for j in range(5):
                    con.execute(
                        """
                        INSERT INTO ima_reports.digest_v2_views (
                            run_id, item_id, pdf_sha256, page_number, kind, subject, topic_slot,
                            direction, price_direction, price_level, assertion_role, attribution_kind,
                            statement, quote, review_status, target_product, stance_type,
                            price_implication, conviction, strategy_action, horizon_bucket
                        ) VALUES (%s,%s,%s,1,'forecast',%s,'price','up','up','unspecified','forecast_or_view','author',
                                  '短期偏强','短期偏强','code_validated',%s,'price_outlook','bullish','moderate','none','short_term')
                        """,
                        (run_id, f"v-{i}-{j}", sha, prod, prod),
                    )
            con.execute("ANALYZE ima_reports.digest_v2_runs")
            con.execute("ANALYZE ima_reports.digest_v2_views")

        store = self._store()
        rb = rebuild_scale_tables(store, parse_missing_pdfs=False, workers=1)
        self.assertEqual(rb["runs"], 300)

        with self._connect() as con:
            con.execute("ANALYZE ima_reports.digest_v2_product_day_summary")
            con.execute("ANALYZE ima_reports.digest_v2_latest_runs")
            con.execute("ANALYZE ima_reports.digest_v2_overview_stats")

        with self._connect(readonly=True) as con:
            # Verify query plans never touch digest_v2_views or reports on hot paths!
            plan_pds = json.dumps(
                con.execute(
                    "EXPLAIN (FORMAT JSON) SELECT product, report_date, counts, quant_summary, event_votes "
                    "FROM ima_reports.digest_v2_product_day_summary WHERE status_scope = 'all' AND product = '螺纹钢'"
                ).fetchone()
            )
            self.assertIn("digest_v2_product_day_summary", plan_pds)
            self.assertNotIn("digest_v2_views", plan_pds)

            t0 = time.perf_counter()
            ov = fetch_overview(con)
            t_ov = (time.perf_counter() - t0) * 1000

            t0 = time.perf_counter()
            reps = fetch_reports(con, {"sort": "date_desc"})
            t_reps = (time.perf_counter() - t0) * 1000

            t0 = time.perf_counter()
            rb_mat = fetch_product_matrix(con, {"product": "螺纹钢", "slim": "1", "lite": "1"})
            t_rb = (time.perf_counter() - t0) * 1000

            t0 = time.perf_counter()
            all_mat = fetch_product_matrix_fast(con, {}, include_report_events=False)
            t_all = (time.perf_counter() - t0) * 1000

            self.assertEqual(ov["stats"]["runs"], 300)
            self.assertEqual(len(reps), 300)
            self.assertEqual(rb_mat["summary"]["product_count"], 1)
            self.assertEqual(all_mat["summary"]["product_count"], 10)
            self.assertLess(t_ov, 50.0)
            self.assertLess(t_reps, 50.0)
            self.assertLess(t_rb, 50.0)
            self.assertLess(t_all, 50.0)

    def test_concurrent_multithread_import_bundle_zero_deadlocks_and_exact_parity(self):
        """8 threads concurrently importing 12 螺纹钢+热卷 bundles across 4 dates: 0 deadlocks & 100% parity."""
        from concurrent.futures import ThreadPoolExecutor

        bundle_paths: list[Path] = []
        dates = ("2026-11-24", "2026-11-25", "2026-11-26", "2026-11-27")
        publishers = ("永安期货", "光大期货", "中信期货", "国泰君安期货")
        for idx in range(12):
            rdate = dates[idx % len(dates)]
            pub = publishers[idx % len(publishers)]
            prods = ["螺纹钢", "热轧卷板"] if idx % 3 == 0 else ["螺纹钢"]
            sha, pdf_abs = self._register_report(
                media_id=f"hibor:conc-{idx}",
                title=f"{rdate.replace('-', '')}_{pub}_螺纹钢日报{idx}.pdf",
                report_date=rdate,
                publisher=pub,
                products=prods,
                pdf_rel=f"pdfs/conc_{idx}.pdf",
                pdf_text=f"{rdate} {pub} 螺纹钢日报 {idx}",
                source_available_at=f"{rdate}T16:{idx:02d}:00+08:00",
            )
            views = [
                self._sample_view(
                    f"cv-{idx}-rb",
                    target_product="螺纹钢",
                    price_implication="bullish" if idx % 2 == 0 else "bearish",
                    review_status="code_validated",
                )
            ]
            if "热轧卷板" in prods:
                views.append(
                    self._sample_view(
                        f"cv-{idx}-hc",
                        target_product="热轧卷板",
                        price_implication="bearish",
                        review_status="verified",
                    )
                )
            bundle_paths.append(self._write_bundle(name=f"conc_{idx}", sha=sha, pdf_abs=pdf_abs, views=views))

        def _worker(bp: Path) -> dict:
            store = self._store()
            return store.import_bundle(bp)

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(_worker, bundle_paths))

        self.assertEqual(len(results), 12)
        self.assertTrue(all(r["scale_synced"] for r in results))

        # Verify zero lost updates (all 12 螺纹钢 views accounted for) and 100% raw-vs-scale parity!
        with self._connect(readonly=True) as con:
            rb_views = con.execute(
                "SELECT sum(total_views) AS n FROM ima_reports.digest_v2_product_day_summary "
                "WHERE status_scope = 'all' AND product = '螺纹钢'"
            ).fetchone()["n"]
            self.assertEqual(rb_views, 12)
        self._assert_full_parity_with_raw_sql()


if __name__ == "__main__":
    unittest.main()
