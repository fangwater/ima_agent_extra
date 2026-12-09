"""Throwaway PG16 cluster integration tests for M18 P0+P1 scale schema, parity, PIT & exports."""
from __future__ import annotations

from contextlib import contextmanager, redirect_stdout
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
from unittest.mock import MagicMock, patch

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

    def test_page_fields_preserve_old_fact_and_recheck_its_source(self):
        from agent import repair_page_fields as repair
        from agent.luna_digest_v2_contract import NON_PRICE_DIRECTION_REPAIR_V2, VIEW_GUARD_V10, project_page_extraction
        from agent.luna_digest_v2_reproject import build_pages_from_route
        from agent.luna_digest_v2_router import REPORT_EDITION_VERSION
        from agent.luna_digest_v2_store import compute_run_id
        from agent.paths import read_json, write_json
        from agent.triage_page_quotes import inspect_parent

        quote = "铁矿石主力2705合约下跌1.29%"
        text = quote + "。铁矿石期货主力。上方短期压力690附近，下方短期支撑660附近。"
        sha, pdf = self._register_report(media_id="field-proof", title="铁矿石日报", report_date="2026-12-04",
                                         publisher="测试期货", products=["铁矿石"], pdf_rel="field/iron.pdf", pdf_text=text)
        raw = dict(subject="铁矿石", metric="铁矿石短期支撑位", kind="observed", metric_category="price",
                   raw_value_text="660", value=None, unit=None, measure_type="range", comparison_kind="unknown",
                   comparison_basis_text=None, source_name=None, source_role="unknown", asof=None, period_text="短期",
                   quote="下方短期支撑660附近", statement="铁矿石下方短期支撑位在660附近。")
        move = {**raw, "metric":"铁矿石主力2705合约涨跌幅", "measure_type":"rate_change",
                "raw_value_text":"1.29%", "value":"-1.29", "unit":"%", "period_text":None,
                "quote":quote, "statement":quote+"。"}
        route = {"pdf_sha256": sha, "page_count": 1, "report_edition_version": REPORT_EDITION_VERSION,
                 "page_tasks": [{"page_number": 1, "blocks": [{"id": "p1-b0", "text": text,
                                 "bbox": [0.05, 0.1, 0.8, 0.2]}]}]}
        page = build_pages_from_route(route)[0][1]
        old, old_move = project_page_extraction({"facts": [raw, move]}, page, sha, report_products=["铁矿石"])["facts"]
        self.assertEqual(old["diagnostics"], ["range_requires_bound_endpoints"])
        path = self._write_bundle(name="fields-parent", sha=sha, pdf_abs=pdf, facts=[old, old_move], views=[])
        parent = read_json(path)
        parent.update(page_count=1, admission_mode="partial_item_level_text_only_no_review", repair_needed=[old, old_move],
                      view_guard_version=VIEW_GUARD_V10, view_repair_version=NON_PRICE_DIRECTION_REPAIR_V2,
                      report_edition_version=REPORT_EDITION_VERSION)
        write_json(path, parent)
        write_json(path.with_name("route.json"), route)
        write_json(path.parent / "stages/text-chunk-0/receipt.json",
                   {"status": "returned", "response": {"pages": [{"page_number": 1, "facts": [raw, move]}]}})
        store = self._store()
        store.import_bundle(path, defer_scale_sync=True)
        child = repair.project_parent(path, compute_run_id(parent), ["铁矿石"])
        dest = path.parent / "page-field-projection/bundle.json"
        write_json(dest, child)
        case = [{"page_number": 1, "quote": raw["quote"]}]
        self.assertEqual(inspect_parent(dest, case), inspect_parent(path, case))
        self.assertTrue(store.import_bundle(dest, dry_run=True)["dry_run"])
        store.import_bundle(dest, defer_scale_sync=True)
        self.assertEqual(store.import_bundle(dest)["projection_status"], "already_published")
        self.assertEqual(store.import_bundle(path)["projection_status"], "archived_repair_parent")
        with self._connect() as conn:
            rows = conn.execute("SELECT run_id,kind,review_status FROM ima_reports.digest_v2_facts "
                                "WHERE pdf_sha256=%s AND item_id=%s", (sha, old["item_id"])).fetchall()
        self.assertEqual({r["run_id"]: (r["kind"], r["review_status"]) for r in rows}, {
            compute_run_id(parent): ("observed", "needs_code_repair"), compute_run_id(child): ("estimate", "code_validated")})
        grandchild = repair.project_parent(dest, compute_run_id(child), ["铁矿石"], version="page-field-evidence-v2")
        grandpath = path.parent / "next-page-field-projection/bundle.json"
        write_json(grandpath, grandchild)
        self.assertEqual(grandchild["page_field_projection"]["fact_ids"], [old_move["item_id"]])
        self.assertEqual(grandchild["facts"][0], child["facts"][0])
        store.import_bundle(grandpath, defer_scale_sync=True)
        self.assertEqual(store.import_bundle(grandpath)["projection_status"], "already_published")
        self.assertEqual(store.import_bundle(dest)["projection_status"], "parent_superseded")
        self.assertEqual(store.import_bundle(path)["projection_status"], "archived_repair_parent")
        child["facts"][0]["value"] = "661"
        write_json(dest, child)
        with self.assertRaisesRegex(ValueError, "reproduces"):
            store.import_bundle(dest)
        write_json(path.with_name("route.json"), {**route, "page_tasks": []})
        with self.assertRaisesRegex(ValueError, "route checksum"):
            inspect_parent(dest, case)

    def test_report_edition_projection_cas_and_review_preservation(self):
        from agent.luna_digest_v2_store import compute_run_id
        from agent.paths import read_json, sha256, write_json

        sha, pdf = self._register_report(media_id="edition-cas", title="铜日报", report_date="2025-12-10",
            publisher="测试期货", products=["铜"], pdf_rel="edition/copper.pdf", pdf_text="铜价震荡。")
        retained = self._sample_view("current-view", target_product="铜", statement="铜价震荡。")
        no_usage = self._sample_view("current-no-usage", target_product="铜", statement="铜供需平衡。")
        removed = self._sample_view("old-view", target_product="铜", statement="昨日铜价上涨。",
                                    review_status="needs_code_repair")
        removed["page_number"] = 2
        removed["diagnostics"] = ["source_issue_mismatch"]
        parent_path = self._write_bundle(name="edition-parent", sha=sha, pdf_abs=pdf,
                                         views=[retained, no_usage, removed])
        parent = read_json(parent_path)
        parent["repair_needed"] = [removed]
        write_json(parent_path, parent)
        store = self._store()
        store.import_bundle(parent_path, defer_scale_sync=True)
        with self._connect() as conn:
            conn.execute("UPDATE ima_reports.digest_v2_views SET derived_implication_v1=NULL, "
                         "section_byline_v1=%s::jsonb WHERE run_id=%s AND item_id='current-view'",
                         (json.dumps({"source": "manual_review"}), compute_run_id(parent)))
            conn.execute("INSERT INTO ima_reports.digest_v2_usage_v1 "
                         "(run_id,item_id,product,context_only,conviction,strategy_action) "
                         "VALUES (%s,'current-view','人工核对铜',true,'high','watch') "
                         "ON CONFLICT (run_id,item_id) DO UPDATE SET product=EXCLUDED.product, "
                         "context_only=EXCLUDED.context_only, conviction=EXCLUDED.conviction, "
                         "strategy_action=EXCLUDED.strategy_action", (compute_run_id(parent),))
            conn.execute("DELETE FROM ima_reports.digest_v2_usage_v1 WHERE run_id=%s "
                         "AND item_id='current-no-usage'", (compute_run_id(parent),))
        child = {**parent, "version": parent["version"] + "+report-edition-projection-v1.test",
                 "views": [retained, no_usage], "repair_needed": [],
                 "report_edition_projection": {"parent_run": compute_run_id(parent),
                     "parent_bundle": str(parent_path.relative_to(ROOT)),
                     "parent_sha256": sha256(parent_path)}}
        child_path = parent_path.with_name("edition-child.json")
        write_json(child_path, child)
        with patch("agent.report_edition_projection.replay_projection", return_value=child):
            self.assertFalse(store.import_bundle(child_path, dry_run=True)["would_update"])
            with self._connect() as conn:
                conn.execute("UPDATE ima_reports.digest_v2_views SET review_status='verified' "
                             "WHERE run_id=%s AND item_id='current-view'", (compute_run_id(parent),))
            with self.assertRaisesRegex(ValueError, "review_status"):
                store.import_bundle(child_path, dry_run=True)
            with self._connect() as conn:
                conn.execute("UPDATE ima_reports.digest_v2_views SET review_status='code_validated' "
                             "WHERE run_id=%s AND item_id='current-view'", (compute_run_id(parent),))
            published = store.import_bundle(child_path, defer_scale_sync=True)
            self.assertFalse(published["dry_run"])
            self.assertEqual(store.import_bundle(child_path)["projection_status"], "already_published")
        with self._connect() as conn:
            latest_before = conn.execute("SELECT run_id FROM ima_reports.digest_v2_latest_runs "
                                         "WHERE pdf_sha256=%s", (sha,)).fetchone()
            queue_before = conn.execute("SELECT report_date,generation FROM ima_reports.digest_v2_pending_days "
                                        "WHERE pdf_sha256=%s ORDER BY report_date", (sha,)).fetchall()
            parent_before = conn.execute("SELECT item_id,review_status FROM ima_reports.digest_v2_views "
                                         "WHERE run_id=%s ORDER BY item_id", (compute_run_id(parent),)).fetchall()
        self.assertEqual(store.import_bundle(parent_path, dry_run=True)["projection_status"],
                         "archived_edition_parent")
        self.assertEqual(store.import_bundle(parent_path)["projection_status"], "archived_edition_parent")
        with self._connect() as conn:
            self.assertEqual(conn.execute("SELECT run_id FROM ima_reports.digest_v2_latest_runs "
                                          "WHERE pdf_sha256=%s", (sha,)).fetchone(), latest_before)
            self.assertEqual(conn.execute("SELECT report_date,generation FROM ima_reports.digest_v2_pending_days "
                                          "WHERE pdf_sha256=%s ORDER BY report_date", (sha,)).fetchall(), queue_before)
            self.assertEqual(conn.execute("SELECT item_id,review_status FROM ima_reports.digest_v2_views "
                                          "WHERE run_id=%s ORDER BY item_id", (compute_run_id(parent),)).fetchall(),
                             parent_before)
        with self._connect() as conn:
            rows = conn.execute("SELECT item_id,review_status,derived_implication_v1,section_byline_v1 "
                                "FROM ima_reports.digest_v2_views WHERE run_id=%s ORDER BY item_id",
                                (published["run_id"],)).fetchall()
            self.assertEqual([(row["item_id"], row["review_status"]) for row in rows],
                             [("current-no-usage", "code_validated"), ("current-view", "code_validated")])
            self.assertIsNone(rows[1]["derived_implication_v1"])
            self.assertEqual(rows[1]["section_byline_v1"], {"source": "manual_review"})
            usage = conn.execute("SELECT product,context_only,conviction,strategy_action "
                                 "FROM ima_reports.digest_v2_usage_v1 WHERE run_id=%s",
                                 (published["run_id"],)).fetchall()
            self.assertEqual(usage, [{"product": "人工核对铜", "context_only": True,
                                      "conviction": "high", "strategy_action": "watch"}])
        stale = {**child, "version": child["version"] + "+changed"}
        stale_path = parent_path.with_name("edition-stale.json")
        write_json(stale_path, stale)
        with patch("agent.report_edition_projection.replay_projection", return_value=stale):
            self.assertEqual(store.import_bundle(stale_path, dry_run=True)["projection_status"],
                             "parent_superseded")

    def test_v10_projection_preserves_untouched_annotations_and_blocks_old_parent(self):
        from agent.luna_digest_v2_store import compute_run_id
        from agent.paths import read_json, sha256, write_json

        sha, pdf = self._register_report(media_id="v10-carry", title="铜日报", report_date="2025-12-10",
            publisher="测试期货", products=["铜"], pdf_rel="v10/copper.pdf", pdf_text="铜库存下降。")
        untouched = self._sample_view("untouched", target_product="铜", statement="铜库存下降。")
        no_usage = self._sample_view("no-usage", target_product="铜", statement="铜供应稳定。")
        target = self._sample_view("withdrawn", target_product="铜", statement="铜库存下降，支撑价格。")
        action_target = self._sample_view("action-change", target_product="铜", statement="铜价偏强。")
        action_target["strategy_action"] = "long"
        parent_path = self._write_bundle(name="v10-parent", sha=sha, pdf_abs=pdf,
                                         views=[untouched, no_usage, target, action_target])
        parent = read_json(parent_path)
        parent.update(admission_mode="partial_item_level_text_views_only_no_review", repair_needed=[])
        write_json(parent_path, parent)
        store = self._store()
        store.import_bundle(parent_path, defer_scale_sync=True)
        parent_run = compute_run_id(parent)
        with self._connect() as conn:
            conn.execute("UPDATE ima_reports.digest_v2_views SET derived_implication_v1='two_sided', "
                         "section_byline_v1=%s::jsonb WHERE run_id=%s AND item_id='untouched'",
                         (json.dumps({"audited": "untouched"}), parent_run))
            conn.execute("UPDATE ima_reports.digest_v2_views SET derived_implication_v1='bullish', "
                         "section_byline_v1=%s::jsonb WHERE run_id=%s AND item_id='withdrawn'",
                         (json.dumps({"audited": "target"}), parent_run))
            conn.execute("INSERT INTO ima_reports.digest_v2_usage_v1 "
                         "(run_id,item_id,product,context_only,conviction,strategy_action) VALUES "
                         "(%s,'untouched','人工铜',true,'high','watch'),"
                         "(%s,'withdrawn','铜现货',true,'strong','long'),"
                         "(%s,'action-change',NULL,false,NULL,'long') "
                         "ON CONFLICT (run_id,item_id) DO UPDATE SET product=EXCLUDED.product, "
                         "context_only=EXCLUDED.context_only, conviction=EXCLUDED.conviction, "
                         "strategy_action=EXCLUDED.strategy_action", (parent_run, parent_run, parent_run))
            conn.execute("DELETE FROM ima_reports.digest_v2_usage_v1 WHERE run_id=%s AND item_id='no-usage'",
                         (parent_run,))
            conn.execute("UPDATE ima_reports.digest_v2_report_identities SET "
                         "identity_version='legacy-byline-v0', institution='人工期货', "
                         "analyst_name='手工', author_display='手工', publish_date='2025-12-09', "
                         "publish_date_source='manual_review' WHERE pdf_sha256=%s", (sha,))
            identity_before = conn.execute("SELECT * FROM ima_reports.digest_v2_report_identities "
                                           "WHERE pdf_sha256=%s", (sha,)).fetchone()
        withdrawn = {**target, "review_status": "needs_code_repair",
                     "diagnostics": ["inventory_contents_entry_requires_body"],
                     "review_reason": "cached-view-recovery-v10"}
        changed_action = {**action_target, "strategy_action": "none"}
        child = {**parent, "version": parent["version"] + "+cached-view-recovery-v10.test",
                 "view_guard_version": "bound-view-guards-v10",
                 "views": [untouched, no_usage, withdrawn, changed_action], "repair_needed": [withdrawn],
                 "view_recovery_projection": {"parent_run": parent_run,
                     "parent_bundle": str(parent_path.relative_to(ROOT)),
                     "parent_sha256": sha256(parent_path), "products": ["铜"],
                     "item_ids": ["withdrawn", "action-change"], "source_guards_only": True,
                     "source_guard_ids": ["withdrawn", "action-change"]}}
        child_path = parent_path.with_name("v10-child.json")
        write_json(child_path, child)
        with patch("agent.recover_pending_views.replay_projection", return_value=child), \
             patch("agent.luna_digest_v2_store.extract_report_identity",
                   side_effect=AssertionError("v10 projection re-extracted report identity")):
            published = store.import_bundle(child_path, defer_scale_sync=True)
        with self._connect() as conn:
            self.assertEqual(conn.execute("SELECT * FROM ima_reports.digest_v2_report_identities "
                                          "WHERE pdf_sha256=%s", (sha,)).fetchone(), identity_before)
            rows = {r["item_id"]: r for r in conn.execute(
                "SELECT item_id,derived_implication_v1,section_byline_v1,review_status "
                "FROM ima_reports.digest_v2_views WHERE run_id=%s", (published["run_id"],)).fetchall()}
            usage = {r["item_id"]: r for r in conn.execute(
                "SELECT item_id,product,context_only,conviction,strategy_action "
                "FROM ima_reports.digest_v2_usage_v1 WHERE run_id=%s", (published["run_id"],)).fetchall()}
            latest = conn.execute("SELECT run_id FROM ima_reports.digest_v2_latest_runs WHERE pdf_sha256=%s",
                                  (sha,)).fetchone()
        self.assertEqual(rows["untouched"]["derived_implication_v1"], "two_sided")
        self.assertEqual(rows["untouched"]["section_byline_v1"], {"audited": "untouched"})
        self.assertEqual(usage["untouched"], {"item_id": "untouched", "product": "人工铜",
                                               "context_only": True, "conviction": "high",
                                               "strategy_action": "watch"})
        self.assertNotIn("no-usage", usage)
        self.assertIsNone(rows["withdrawn"]["derived_implication_v1"])
        self.assertEqual(rows["withdrawn"]["section_byline_v1"], {"audited": "target"})
        self.assertEqual(rows["withdrawn"]["review_status"], "needs_code_repair")
        self.assertEqual(usage["withdrawn"]["product"], "铜现货")
        self.assertIsNone(usage["withdrawn"]["conviction"])
        self.assertIsNone(usage["withdrawn"]["strategy_action"])
        self.assertNotIn("action-change", usage)
        self.assertEqual(store.import_bundle(parent_path, dry_run=True)["projection_status"],
                         "archived_v10_parent")
        self.assertEqual(store.import_bundle(parent_path)["projection_status"], "archived_v10_parent")
        with self._connect() as conn:
            self.assertEqual(conn.execute("SELECT run_id FROM ima_reports.digest_v2_latest_runs "
                                          "WHERE pdf_sha256=%s", (sha,)).fetchone(), latest)

    def test_historical_direction_projection_preserves_parent_and_usage(self):
        from agent.luna_digest_v2_contract import project_page_extraction
        from agent.luna_digest_v2_reproject import build_pages_from_route, reproject_bundle_dir
        from agent.luna_digest_v2_store import compute_run_id
        from agent.paths import read_json, write_json
        from agent import repair_non_price_directions as repair

        quote = "铜需求上升，预计铜价上涨。"
        sha, pdf = self._register_report(media_id="repair-direction", title="铜日报", report_date="2025-12-10",
            publisher="测试期货", products=["铜"], pdf_rel="direction/copper.pdf", pdf_text=quote)
        route = {"pdf_sha256": sha, "page_tasks": [{"page_number": 1, "blocks": [
            {"id": "b1", "text": quote, "bbox": [0.1, 0.1, 0.5, 0.2]}
        ]}]}
        pages, _ = build_pages_from_route(route)
        raw = self._sample_view("", target_product="铜", stance_type="fundamental_driver",
                                topic_slot="demand", statement=quote)
        inputs = {key: raw.get(key) for key in repair.VIEW_FIELDS}
        old, = project_page_extraction({"views": [inputs]}, pages[1], sha, report_products=["铜"],
                                       view_repair_version=None)["views"]
        self.assertEqual(old["diagnostics"], [repair.DIAGNOSTIC])
        path = self._write_bundle(name="parent", sha=sha, pdf_abs=pdf, views=[old])
        parent = read_json(path)
        parent.update(admission_mode="partial_item_level_text_views_only_no_review", repair_needed=[old])
        write_json(path, parent)
        write_json(path.with_name("route.json"), route)
        store = self._store()
        store.import_bundle(path, defer_scale_sync=True)
        manifest = self.work / "manifest.jsonl"
        with patch.object(repair, "OUTPUT", self.work / "projections"):
            self.assertEqual(repair.preview(store, 2025, manifest)["proposed"], 1)
        archived = ROOT / json.loads(manifest.read_text())["bundle"]
        self.assertEqual(reproject_bundle_dir(archived.parent), read_json(archived))
        self.assertFalse(store.import_bundle(archived, dry_run=True)["would_update"])
        self.assertEqual(repair.apply(store, manifest)["repaired"], 1)
        self.assertEqual(repair.apply(store, manifest), {"already_published": 1})
        self.assertEqual(read_json(path), parent)
        self.assertEqual(store.import_bundle(path, dry_run=True)["projection_status"], "archived_repair_parent")
        self.assertEqual(store.import_bundle(path)["projection_status"], "archived_repair_parent")
        with self._connect() as conn:
            current = conn.execute("SELECT * FROM ima_reports.digest_v2_latest_runs WHERE pdf_sha256=%s",
                                   (sha,)).fetchone()
            self.assertEqual(current["calls_count"], parent["usage"]["calls"])
            self.assertEqual(current["usage"]["calls"], 0)
            self.assertEqual(current["views_code_validated"], 1)
            rows = conn.execute("SELECT run_id,price_direction,review_status,item_id FROM ima_reports.digest_v2_views "
                                "WHERE pdf_sha256=%s", (sha,)).fetchall()
            self.assertEqual({(r["run_id"],r["price_direction"],r["review_status"]) for r in rows},
                             {(compute_run_id(parent),"up","needs_code_repair"),
                              (current["run_id"],None,"code_validated")})
            self.assertEqual({r["item_id"] for r in rows}, {old["item_id"]})

        # A fresh extraction with the constrained output schema has its own run
        # even when it uses the same runner family, PDF and model as an old job.
        from agent.luna_digest_v2_contract import VIEW_OUTPUT_SCHEMA_VERSION
        fresh = dict(parent, view_output_schema_version=VIEW_OUTPUT_SCHEMA_VERSION)
        fresh_path = path.with_name("fresh.json")
        write_json(fresh_path, fresh)
        store.import_bundle(fresh_path, defer_scale_sync=True)
        self.assertNotEqual(compute_run_id(fresh), compute_run_id(parent))
        self.assertIn(sha, store.existing_shas(runner_version=parent["version"], model=fresh["model"]))
        self.assertEqual(repair.apply(store, manifest), {"parent_superseded": 1})

    def test_cached_view_recovery_requires_same_page_and_current_parent(self):
        from agent import recover_pending_views as repair
        from agent.luna_digest_v2_contract import project_page_extraction
        from agent.luna_digest_v2_reproject import build_pages_from_route, reproject_bundle_dir
        from agent.luna_digest_v2_store import compute_run_id
        from agent.paths import read_json, write_json

        quote = "预估本周PTA行情下跌。"
        sha, pdf = self._register_report(media_id="source-view", title="PTA周报", report_date="2025-01-03",
                                        publisher="测试期货", products=["PTA"], pdf_rel="test/pta.pdf", pdf_text=quote)
        route = {"pdf_sha256": sha, "page_count": 1, "page_tasks": [{"page_number": 1, "blocks": [
            {"id": "p1-b1", "text": quote, "bbox": [0.1, 0.1, 0.5, 0.2]},
        ]}]}
        pages, _ = build_pages_from_route(route)
        raw = self._sample_view("", target_product="PTA", price_implication="bearish", statement=quote)
        old, = project_page_extraction({"views": [{key: raw.get(key) for key in repair.VIEW_FIELDS}]},
                                       pages[1], sha, report_products=["PTA"])["views"]
        self.assertEqual(old["diagnostics"], ["historical_price_recap_not_view"])
        path = self._write_bundle(name="source", sha=sha, pdf_abs=pdf, views=[old])
        parent = read_json(path)
        parent.update(page_count=1, admission_mode="partial_item_level_text_views_only_no_review", repair_needed=[old])
        write_json(path, parent)
        write_json(path.with_name("route.json"), route)
        store = self._store()
        store.import_bundle(path)
        directory = self.work / "repair"
        self.assertEqual(repair.snapshot(store, 2025, directory)["pending"], 1)
        source = json.loads((directory / "sources.jsonl").read_text())
        proposed = repair._preview(source, directory)
        self.assertEqual(proposed["proposed"], 1, proposed)
        dest = ROOT / proposed["bundle"]
        successor = read_json(dest)
        self.assertEqual(reproject_bundle_dir(dest.parent), successor)
        self.assertEqual(successor["usage"]["calls"], 0)
        self.assertEqual(successor["usage"]["source_extraction_usage"], parent["usage"])
        self.assertEqual(successor["views"][0]["item_id"], old["item_id"])
        self.assertTrue(store.import_bundle(dest, dry_run=True)["dry_run"])
        store.import_bundle(dest)
        self.assertEqual(store.import_bundle(dest)["projection_status"], "already_published")
        self.assertEqual(read_json(path), parent)
        self.assertEqual(store.import_bundle(path, dry_run=True)["projection_status"], "archived_v10_parent")
        self.assertEqual(store.import_bundle(path)["projection_status"], "archived_v10_parent")
        with self._connect() as conn:
            states = conn.execute("SELECT run_id, review_status FROM ima_reports.digest_v2_views WHERE pdf_sha256=%s",
                                  (sha,)).fetchall()
            self.assertEqual({r["run_id"]: r["review_status"] for r in states},
                             {compute_run_id(parent): "needs_code_repair", compute_run_id(successor): "code_validated"})
        # Later cache additions cannot redefine the archived route; changing the pinned bytes fails closed.
        write_json(path.with_name("route.json"), {**route, "source_note": "changed"})
        with self.assertRaises(ValueError):
            store.import_bundle(dest, dry_run=True)

    def test_wrong_product_position_retires_admission_without_losing_parent(self):
        from agent import recover_pending_views as recovery
        from agent.luna_digest_v2_store import compute_run_id
        from agent.paths import read_json, write_json

        buy, sell = "主力多增空减，利多", "多头主力减仓，利空"
        source_text = f"黄金：{buy}。白银：{sell}。"
        sha, pdf = self._register_report(media_id="wrong-row", title="主力动向", report_date="2025-09-30",
                                        publisher="测试期货", products=["黄金", "白银"],
                                        pdf_rel="test/table.pdf", pdf_text=source_text)
        old = self._sample_view("wrong-row", target_product="白银", statement=buy)
        old["evidence"] = {"page_number": 1, "block_ids": ["p1-b1"], "bboxes": [[.1,.1,.5,.15]],
                           "matched_text": "黄金：" + buy, "source_kind": "native_block"}
        blocks = [{"id": "p1-b1", "text": "黄金：" + buy, "bbox": [.1,.1,.5,.15]},
                  {"id": "p1-b2", "text": "白银：" + sell, "bbox": [.1,.2,.5,.25]}]
        unrelated = self._sample_view("other-view", target_product="白银", review_status="needs_code_repair",
                                      statement="白银走势有待观察。")
        unrelated["diagnostics"] = ["quote_not_found_on_page"]
        path = self._write_bundle(name="wrong-row", sha=sha, pdf_abs=pdf, views=[old, unrelated])
        parent = read_json(path)
        parent.update(page_count=1, admission_mode="partial_item_level_text_views_only_no_review", repair_needed=[unrelated])
        write_json(path, parent)
        write_json(path.with_name("route.json"), {"pdf_sha256": sha, "page_count": 1,
                   "page_tasks": [{"page_number": 1, "blocks": blocks}]})
        store = self._store()
        store.import_bundle(path)
        directory = self.work / "position-recovery"
        snapshot = recovery.snapshot(store, 2025, directory, position_rows_only=True)
        self.assertEqual((snapshot["pending"], snapshot["admitted_position_items"]), (0, 1))
        proposed = recovery._preview(json.loads((directory / "sources.jsonl").read_text()), directory, position_rows_only=True)
        self.assertEqual(proposed["proposed"], 1)
        dest = ROOT / proposed["bundle"]
        successor = read_json(dest)
        self.assertTrue(successor["view_recovery_projection"]["position_rows_only"])
        record, = (r for r in successor["repair_needed"] if r["item_id"] == "wrong-row")
        self.assertIn(unrelated, successor["repair_needed"])
        self.assertEqual(record["review_status"], "needs_code_repair")
        self.assertEqual(record["evidence"]["block_ids"], [])
        self.assertEqual(record["evidence"]["conflicting_product_row"]["block_ids"], ["p1-b2"])
        self.assertTrue(store.import_bundle(dest, dry_run=True)["dry_run"])
        store.import_bundle(dest)
        self.assertEqual(store.import_bundle(dest)["projection_status"], "already_published")
        self.assertEqual(recovery.replay_projection(successor), successor)
        with self._connect() as conn:
            states = conn.execute("SELECT run_id,review_status FROM ima_reports.digest_v2_views WHERE pdf_sha256=%s AND item_id='wrong-row'",
                                  (sha,)).fetchall()
        self.assertEqual({r["run_id"]: r["review_status"] for r in states},
                         {compute_run_id(parent): "code_validated", compute_run_id(successor): "needs_code_repair"})

    def test_evidence_bound_analytical_horizon(self):
        def check(quote, expected_group, expected_role, *, statement=None, raw="unspecified",
                  time_word=None, reference="", matched=None, granularity="unspecified", **fields):
            item = {
                "quote": quote, "statement": statement or quote, "horizon_bucket": raw,
                "horizon_text": time_word, "review_status": "verified", "page_number": 1,
                "evidence": {"matched_text": quote if matched is None else matched, "page_number": 1},
                "target_product": "铜", "subject": "铜价", "stance_type": "price_outlook",
                "assertion_role": "forecast_or_view", "attribution_kind": "author", **fields,
            }
            with self.subTest(quote=quote, raw=raw, fields=fields):
                result = con.execute(
                    "SELECT v.horizon_bucket, ima_reports.digest_v2_horizon_v1(v) AS h "
                    "FROM jsonb_populate_record(NULL::ima_reports.digest_v2_views, %s) v",
                    (json.dumps(item, ensure_ascii=False),),
                ).fetchone()
                self.assertEqual(result["horizon_bucket"], raw)
                self.assertEqual(result["h"], {"horizon_group": expected_group,
                                 "time_reference_role": expected_role, "time_reference_text": reference,
                                 "time_granularity": granularity})

        with self._connect() as con:
            check("上周铜价探底回升，主因我国国常会要求加力发挥“国家队”稳定市场作用。",
                  "unspecified", "lookback", statement="上周铜价探底回升，政策托市提振市场。",
                  time_word="上周", reference="上周", granularity="week",
                  stance_type="fundamental_driver", assertion_role="monitoring")
            check("社会库存反弹幅度有限，预计铜价短期将确认底部支撑。", "short_term", "outlook",
                  raw="short_term", statement="铜价是否已经触底仍需观察，预计短期确认底部支撑。",
                  time_word="短期", reference="短期")
            check("短期国内棉价或以区间震荡为主", "short_term", "outlook", target_product="棉花",
                  subject="国内棉价", time_word="短期", reference="短期")
            check("中期铜价有望回升。", "medium_term", "outlook", reference="中期")
            check("长期铜价或将走强。", "long_term", "outlook", reference="长期")
            check("预计UR01今日走势震荡", "short_term", "outlook", target_product="尿素",
                  contract="UR01", raw="daily", reference="今日", granularity="day")
            check("预计本周铜价震荡。", "short_term", "outlook", raw="daily", reference="本周", granularity="week")
            check("未来一周铜价有望回升。", "short_term", "outlook", reference="未来一周", granularity="week")
            check("昨日铜价收涨。", "unspecified", "lookback", raw="daily", reference="昨日", granularity="day")
            check("日内价格震荡为主。", "unspecified", "unspecified", raw="daily", time_word="日内",
                  reference="日内", granularity="day")
            check("上周五铜价收涨。", "unspecified", "unspecified")
            check("预计铜价震荡。", "unspecified", "unspecified", raw="daily", time_word="昨日")
            check("预计后市铜价震荡。", "unspecified", "outlook", reference="后市")
            check("短期修复，中期承压。", "unspecified", "unspecified")
            check("短期原油或将下跌，聚丙烯预计震荡。", "unspecified", "unspecified",
                  target_product="聚丙烯", subject="聚丙烯价格", statement="聚丙烯预计震荡。")
            check("长期国债有望走强。", "unspecified", "unspecified", target_product="国债")
            check("上周预计铜价会上涨。", "unspecified", "unspecified")
            check("库存下降有望支撑铜价。", "unspecified", "unspecified")
            check("短期铜价有望回升。", "unspecified", "unspecified", matched="第1页 报告简介")
            check("短期铜价有望回升。", "unspecified", "unspecified", page_number=2)
            check("短期铜价有望回升。", "unspecified", "unspecified", review_status="needs_revision")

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

    def test_horizon_v4_real_store_import_reimport_and_no_candidate(self):
        from agent.paths import read_json, write_json

        quote = "预期，6月11日，锡期货主力合约SN2607大概率将宽幅震荡。"
        sha, pdf = self._register_report(
            media_id="horizon-v4-new", title="20260611_锡期货行情前瞻.pdf",
            report_date="2026-06-11", publisher="测试期货", products=["锡"],
            pdf_rel="horizon-v4/tin.pdf", pdf_text=f"报告日期：2026年6月11日\n{quote}",
        )
        view = self._sample_view("day-outlook", target_product="锡",
                                 price_implication="neutral",
                                 statement="6月11日锡期货SN2607合约大概率宽幅震荡。")
        view.update(quote=quote, horizon_bucket="daily", horizon_text="6月11日",
                    contract="SN2607", condition_text=None)
        view["evidence"].update(page_number=1, matched_text=quote)
        bundle = self._write_bundle(name="horizon-v4-new", sha=sha, pdf_abs=pdf, views=[view])
        store = self._store()
        imported = store.import_bundle(bundle, defer_scale_sync=True)
        self.assertEqual(imported["horizon_v4"]["count"], 1)
        with self._connect(readonly=True) as con:
            row = con.execute("SELECT source_date,horizon_info FROM ima_reports.digest_v2_horizon_v4_overrides "
                              "WHERE pdf_sha256=%s", (sha,)).fetchone()
            self.assertEqual(str(row["source_date"]), "2026-06-11")
            self.assertEqual(row["horizon_info"]["time_granularity"], "day")

        changed = read_json(bundle)
        changed["views"][0]["quote"] = "预期，6月10日，锡期货主力合约SN2607大概率将宽幅震荡。"
        changed["views"][0]["evidence"]["matched_text"] = changed["views"][0]["quote"]
        write_json(bundle, changed)
        reimported = store.import_bundle(bundle, defer_scale_sync=True)
        self.assertEqual(reimported["horizon_v4"]["count"], 0)
        with self._connect(readonly=True) as con:
            self.assertEqual(con.execute("SELECT count(*) AS n FROM ima_reports.digest_v2_horizon_v4_overrides "
                                         "WHERE pdf_sha256=%s", (sha,)).fetchone()["n"], 0)

        quiet_sha, quiet_pdf = self._register_report(
            media_id="horizon-v4-quiet", title="20260611_锡期货行情简报.pdf",
            report_date="2026-06-11", publisher="测试期货", products=["锡"],
            pdf_rel="horizon-v4/quiet.pdf", pdf_text="锡价维持震荡。",
        )
        quiet = self._sample_view("quiet", target_product="锡", statement="锡价维持震荡。")
        quiet["evidence"].update(page_number=1, matched_text=quiet["quote"])
        quiet_bundle = self._write_bundle(name="horizon-v4-quiet", sha=quiet_sha,
                                          pdf_abs=quiet_pdf, views=[quiet])
        self.assertEqual(store.import_bundle(quiet_bundle, defer_scale_sync=True)
                         ["horizon_v4"]["status"], "no_candidates")

    def test_dated_conviction_requires_unique_quote_on_cited_page(self):
        from agent.horizon_source_date import matching_page_quote_ids

        views = []
        texts = []
        for product in ("白银", "黄金", "锡"):
            quote = f"预期，2026年6月，{product}期货主力 连续合约大 概率将震荡偏强。"
            view = self._sample_view(product, target_product=product,
                statement=f"{product}期货2026年6月大概率震荡偏强。")
            view["quote"] = quote
            view["evidence"].update(source_kind="native_block", page_number=1, matched_text=quote)
            views.append(view)
            if product == "白银":
                texts.append(quote)
            if product == "黄金":
                texts.extend((quote, quote))
        sha, pdf = self._register_report(media_id="monthly-page-proof", title="6月行情前瞻",
            report_date="2026-06-11", publisher="测试期货", products=["白银", "黄金", "锡"],
            pdf_rel="monthly/page-proof.pdf",
            pdf_text="报告日期：2026年6月11日\n\n\n" + "\n".join(texts))
        self.assertEqual(matching_page_quote_ids(pdf, views), ["白银"])
        self.assertEqual(matching_page_quote_ids(pdf, views, require_unique=False), ["白银", "黄金"])
        bundle = self._write_bundle(name="monthly-page-proof", sha=sha, pdf_abs=pdf, views=views)
        run = self._store().import_bundle(bundle, defer_scale_sync=True)["run_id"]
        with self._connect(readonly=True) as conn:
            rows = conn.execute("SELECT item_id,effective_conviction "
                                "FROM ima_reports.digest_v2_view_items WHERE run_id=%s",
                                (run,)).fetchall()
        self.assertEqual({r["item_id"]: r["effective_conviction"] for r in rows},
                         {"白银": "strong", "黄金": "moderate", "锡": "moderate"})

    def test_view_usage_is_repeatable_through_import(self):
        from agent.repair_view_usage import run as replay_usage

        sha, pdf = self._register_report(
            media_id="usage-fixture", title="20261125_期货早报.pdf", report_date="2026-11-25",
            publisher="测试机构", products=["铜", "鸡蛋"], pdf_rel="pdfs/usage.pdf",
            pdf_text="2026年11月25日 鸡蛋期价预计震荡，建议观望。铜矿供应维持紧张。",
        )
        advice = self._sample_view("advice", target_product="鸡蛋", statement="鸡蛋期价预计震荡，建\n议观望。")
        advice["evidence"].update(page_number=1, matched_text=advice["quote"])
        mine = self._sample_view("mine", target_product="铜", statement="铜矿供应维持紧张。")
        mine["subject"] = "铜矿供应"
        repair = dict(advice, item_id="repair", review_status="needs_code_repair")
        bundle = self._write_bundle(name="usage", sha=sha, pdf_abs=pdf, views=[advice, mine, repair])
        store = self._store()
        self.assertTrue(store.import_bundle(bundle, dry_run=True)["dry_run"])
        for _ in range(2):
            store.import_bundle(bundle)
            with self._connect() as con:
                items = {r["item_id"]: r for r in con.execute(
                    "SELECT * FROM ima_reports.digest_v2_views_catalog WHERE pdf_sha256=%s", (sha,)
                )}
                self.assertEqual((items["mine"]["target_product"], items["mine"]["item_product"]), ("铜", "铜矿"))
                self.assertEqual((items["advice"]["strategy_action"], items["advice"]["effective_strategy_action"]),
                                 ("none", "wait_and_see"))
                self.assertEqual((items["repair"]["review_status"], items["repair"]["effective_strategy_action"]),
                                 ("needs_code_repair", "none"))
                cells = con.execute("SELECT product,status_scope,total_views FROM ima_reports.digest_v2_product_day_summary").fetchall()
                self.assertEqual({(r["product"],r["status_scope"],r["total_views"]) for r in cells},
                                 {("鸡蛋","all",2),("鸡蛋","verified",1)})
        # Reconstruct the derived labels from the stored extraction, including a PDF line break.
        with self._connect() as con, redirect_stdout(io.StringIO()) as log:
            con.execute("DELETE FROM ima_reports.digest_v2_usage_v1")
            replay_usage(con, apply=True)
            self.assertIn("changed=2 ", log.getvalue())
            label = con.execute("SELECT effective_strategy_action FROM ima_reports.digest_v2_views_catalog WHERE item_id='advice'").fetchone()
            self.assertEqual(label["effective_strategy_action"], "wait_and_see")
            replay_usage(con, apply=False)
            self.assertIn("changed=0 ", log.getvalue())

    def test_component_scope_and_persisted_decisions_on_reimport_and_daily_publish(self):
        from agent.publish_digest_days import publish_day

        day = "2026-11-14"
        quote = "再生铜杆受票据及合规原料约束，开工改善空间有限。"
        sha, pdf = self._register_report(media_id="component-scope", title="铜产业周报", report_date=day,
                                         publisher="测试机构", products=["铜"], pdf_rel="pdfs/components.pdf",
                                         pdf_text=quote + "沪铜短期承压。")
        component = self._sample_view("rod", target_product="铜", statement=quote, topic_slot="supply")
        component.update(subject="再生铜杆开工改善空间", stance_type="fundamental_driver")
        component["evidence"].update(page_number=1, source_kind="native_block", matched_text=quote)
        future = self._sample_view("future", target_product="铜", statement="沪铜短期承压。")
        retained = self._sample_view("retained", target_product="铜", statement="铜消费增长。")
        bundle = self._write_bundle(name="components", sha=sha, pdf_abs=pdf, views=[component,future,retained])
        store = self._store()
        run = store.import_bundle(bundle)["run_id"]
        with self._connect() as con:
            con.execute("INSERT INTO ima_reports.digest_v2_usage_v1 VALUES (%s,'retained','铜产业链',true,NULL,NULL),"
                        "(%s,'future',NULL,false,'strong','hold')", (run, run))
        store.import_bundle(bundle, defer_scale_sync=True)
        with psycopg.connect(self.dsn, autocommit=True, row_factory=dict_row) as con:
            self.assertTrue(publish_day(con, day))
            shown = {r["item_id"]:(r["item_product"],r["effective_strategy_action"]) for r in con.execute(
                "SELECT * FROM ima_reports.digest_v2_view_items WHERE run_id=%s", (run,))}
            self.assertEqual(shown, {"rod":("再生铜杆","none"),"future":("铜","hold"),"retained":("铜产业链","none")})
            for r in con.execute("SELECT report_events FROM ima_reports.digest_v2_product_day_events"):
                self.assertEqual(r["report_events"][0]["source_items_v1"], [[run,"future"]])
            cells = list(con.execute("SELECT product,status_scope,actions FROM ima_reports.digest_v2_product_day_summary"))
            self.assertEqual({(r["product"],r["status_scope"],tuple(r["actions"])) for r in cells},
                             {("铜","verified",("hold",)), ("铜","all",("hold",))})

    def test_publisher_finishes_refused_work_on_its_open_connection(self):
        from agent import publish_digest_days as publisher

        with self._connect() as con:
            with patch.object(publisher, "_publish", return_value=True) as publish:
                self.assertEqual(list(publisher._publish_queue(con, "date", ["a","b"], 1)), [True,True])
                self.assertEqual(publish.call_args.args, (con,"date","b"))
            pool = MagicMock()
            pool.__enter__.return_value.map.return_value = iter([True,None])
            with patch.object(publisher, "ProcessPoolExecutor", return_value=pool), patch.object(
                publisher, "_publish", return_value=True
            ) as publish:
                self.assertEqual(list(publisher._publish_queue(con, "date", ["a","b"], 2)), [True,True])
                publish.assert_called_once_with(con,"date","b")
            with patch.object(publisher.psycopg, "connect", side_effect=psycopg.OperationalError("too many clients already")):
                self.assertIsNone(publisher._do_work(("date","b")))
            with patch.object(publisher.psycopg, "connect", side_effect=psycopg.OperationalError("socket missing")):
                with self.assertRaises(psycopg.OperationalError):
                    publisher._do_work(("date","b"))

    def test_publish_deferred_day_and_retry(self):
        from agent import publish_digest_days
        from agent.publish_digest_days import publish_day, publish_product, seed_year
        day = "2025-03-17"
        sha, pdf = self._register_report(
            media_id="deferred-25", title="矿石早报", report_date=day, publisher="测试期货",
            products=["铁矿石"], pdf_rel="deferred/iron.pdf", pdf_text="2025年3月17日 铁矿石盘面大概率延续低位震荡格局。",
        )
        view = self._sample_view("iron", target_product="铁矿石", statement="铁矿石盘面大概率延续低位震荡格局。")
        view["evidence"].update(page_number=1, matched_text=view["quote"])
        store = self._store()
        bundle = self._write_bundle(name="deferred-25", sha=sha, pdf_abs=pdf, views=[
            view, dict(view, item_id="pending", review_status="needs_code_repair")])
        store.import_bundle(bundle, defer_scale_sync=True)
        with psycopg.connect(self.dsn, row_factory=dict_row, autocommit=True) as con:
            self.assertIsNone(con.execute("SELECT 1 FROM ima_reports.digest_v2_product_day_summary").fetchone())
            seed_year(con, 2025)
            self.assertTrue(publish_day(con, day))
            publish_product(con, "铁矿石")
            self.assertFalse(publish_day(con, day))
            rows = con.execute("SELECT status_scope,total_views,code_validated_views FROM ima_reports.digest_v2_product_day_summary").fetchall()
            self.assertEqual({(r["status_scope"],r["total_views"],r["code_validated_views"]) for r in rows},
                             {("all",2,1),("verified",1,1)})
            self.assertEqual(con.execute("SELECT effective_conviction FROM ima_reports.digest_v2_view_items WHERE item_id='iron'").fetchone()["effective_conviction"], "strong")
            store.import_bundle(bundle, defer_scale_sync=True)
            empty = self._write_bundle(name="deferred-empty", sha=sha, pdf_abs=pdf, views=[])
            original = publish_digest_days._daily_buckets
            def replace_during_scoring(coverage, views, scoring_day):
                if views:
                    store.import_bundle(empty, defer_scale_sync=True)
                return original(coverage, views, scoring_day)
            with patch.object(publish_digest_days, "_daily_buckets", side_effect=replace_during_scoring):
                self.assertTrue(publish_day(con, day))
            self.assertIsNone(con.execute("SELECT 1 FROM ima_reports.digest_v2_product_day_summary").fetchone())
            self.assertIsNone(con.execute("SELECT 1 FROM ima_reports.digest_v2_product_day_events").fetchone())
            self.assertEqual(con.execute("SELECT processed_count FROM ima_reports.digest_v2_catalog_coverage WHERE product='铁矿石'").fetchone()["processed_count"], 1)

    def test_price_read_refresh_unknown_date_is_idempotent_without_pdf_access(self):
        from agent.price_read_protection import UNPROVEN, VERSION
        from agent.publish_digest_days import publish_day, publish_product
        from agent.refresh_price_read_history import affected_buckets, enqueue, residual_scores

        day = "未知日期"
        quote = "豆油库存持续回升。"
        sha, pdf = self._register_report(
            media_id="price-read-no-date", title="豆油基本面", report_date=None, publisher="测试期货",
            products=["豆油"], pdf_rel="price-read/report.pdf", pdf_text=quote,
        )
        view = self._sample_view(
            "pending-driver", target_product="豆油", topic_slot="inventory", stance_type="fundamental_driver",
            statement=quote, review_status="needs_code_repair",
        )
        view["diagnostics"] = [UNPROVEN]
        view["evidence"].update(page_number=1, matched_text=quote)
        source = self._write_bundle(name="price-read", sha=sha, pdf_abs=pdf, views=[view])
        store = self._store()
        store.import_bundle(source, defer_scale_sync=True)
        with psycopg.connect(self.dsn, autocommit=True, row_factory=dict_row) as conn:
            with patch("agent.luna_digest_v2_labels.price_evidence_hold", return_value=None):
                self.assertTrue(publish_day(conn, day))
            conn.execute("UPDATE ima_reports.digest_v2_product_day_summary "
                         "SET quant_summary=quant_summary-'price_read_policy_version'")
            self.assertEqual(residual_scores(conn), 1)
            self.assertEqual(affected_buckets(conn), [
                {"product": "豆油", "report_date": day, "refreshed": False},
            ])
            with conn.transaction():
                self.assertEqual(enqueue(conn, [day]), 1)
                self.assertEqual(enqueue(conn, [day]), 0)
            with patch("agent.luna_digest_v2_web.extract_report_identity",
                       side_effect=AssertionError("Historical scoring must not reopen the source PDF")):
                self.assertTrue(publish_day(conn, day))
                self.assertFalse(publish_day(conn, day))
            publish_product(conn, "豆油")
            self.assertEqual(residual_scores(conn), 0)
            self.assertTrue(affected_buckets(conn)[0]["refreshed"])
            summary = conn.execute("SELECT quant_summary,counts FROM ima_reports.digest_v2_product_day_summary").fetchone()
            self.assertEqual(summary["quant_summary"]["price_read_policy_version"], VERSION)
            self.assertIsNone(summary["quant_summary"]["driver_balance_score"])
            self.assertEqual(summary["counts"]["unknown"], 1)
            self.assertEqual(summary["counts"]["neutral"], 0)
            raw = conn.execute("SELECT price_direction,price_implication,review_status,diagnostics "
                               "FROM ima_reports.digest_v2_views").fetchone()
            self.assertEqual(raw, {"price_direction": "up", "price_implication": "bullish",
                                   "review_status": "needs_code_repair", "diagnostics": [UNPROVEN]})

    def test_day_detail_returns_published_spread_members(self):
        import sys

        from agent.publish_digest_days import publish_day

        day = "2025-07-14"
        sha, pdf = self._register_report(
            media_id="spread-members", title="有色金属周度套利报告", report_date=day,
            publisher="测试期货", products=["铜", "锌", "铝"], pdf_rel="spread/metal.pdf",
            pdf_text="2025年7月14日 做多铜、做空锌，套利头寸建议放远月。",
        )
        outright = self._sample_view("outright", target_product="铜")
        spread = self._sample_view(
            "spread", target_product="铜锌价差", stance_type="trading_strategy",
            statement="做多铜、做空锌，套利头寸建议放远月；铜基本面相对更有支撑，且可对冲宏观波动。",
        )
        spread.update(strategy_action="spread", long_leg="沪铜", short_leg="锌")
        bundle = self._write_bundle(name="spread", sha=sha, pdf_abs=pdf, views=[
            outright, spread,
            dict(spread, item_id="pending", target_product="锌", review_status="needs_code_repair"),
            dict(spread, item_id="not-spread", target_product="锌", strategy_action="none"),
            dict(spread, item_id="same-contract", target_product="锌", short_leg="CU2508"),
            dict(spread, item_id="other-legs", target_product="锌", long_leg="铝"),
            dict(spread, item_id="other-legs-copper-target", target_product="铜", long_leg="铝"),
            dict(spread, item_id="other-legs-copper-target-pending", target_product="铜", long_leg="铝",
                 review_status="needs_code_repair"),
        ])
        self._store().import_bundle(bundle, defer_scale_sync=True)
        expected = {"all": {"outright", "spread", "pending"}, "verified": {"outright", "spread"}}
        with psycopg.connect(self.dsn, row_factory=dict_row, autocommit=True) as con:
            self.assertTrue(publish_day(con, day))
            rows = con.execute("""
                SELECT status_scope, report_events FROM ima_reports.digest_v2_product_day_events
                WHERE product='铜' AND report_date=%s
            """, (day,)).fetchall()
            self.assertEqual({r["status_scope"]: {i[1] for i in r["report_events"][0]["source_items_v1"]}
                              for r in rows}, expected)
            self.assertNotIn("spread", [i["item_id"] for i in rows[0]["report_events"][0]["canonical_conclusions"]])
            old_candidates = con.execute("""
                SELECT item_id, review_status FROM ima_reports.digest_v2_view_items
                WHERE pdf_sha256=%s AND item_product='铜'
            """, (sha,)).fetchall()
            for scope in expected:
                old_ids = {r["item_id"] for r in old_candidates
                           if scope == "all" or r["review_status"] == "code_validated"}
                self.assertEqual(len(old_ids), len(expected[scope]))
                self.assertNotEqual(old_ids, expected[scope])

        binary = os.environ.get("ANALYST_DB_TEST_SERVER_BINARY")
        if not binary:
            return
        import grpc
        from sdk.python.ima_analyst_db import AnalystDbClient

        grpc_target = f"127.0.0.1:{_free_port()}"
        with subprocess.Popen([
            binary, "--grpc-addr", grpc_target, "--web-addr", "127.0.0.1:0",
            "--pg-socket-dir", str(self.cluster), "--pg-port", str(self.port),
            "--pg-user", "tester", "--python-bin", sys.executable,
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as server:
            try:
                with grpc.insecure_channel(grpc_target) as channel:
                    grpc.channel_ready_future(channel).result(timeout=10)
                with AnalystDbClient(grpc_target, timeout=10) as client:
                    for use_legacy_events in (False, True):
                        if use_legacy_events:
                            with self._connect() as con:
                                con.execute("""
                                    UPDATE ima_reports.digest_v2_product_day_events
                                    SET report_events=(SELECT jsonb_agg(e - 'source_items_v1')
                                                       FROM jsonb_array_elements(report_events) e)
                                    WHERE product='铜' AND report_date=%s
                                """, (day,))
                        for scope, item_ids in expected.items():
                            response = client.get_product_day_detail(
                                "铜", day, status_scope=scope, include_raw_views=True)
                            self.assertEqual(response.cell.counts.total, len(item_ids))
                            self.assertEqual({v.item_id for v in response.views}, item_ids)
                            self.assertEqual({v.pdf_sha256 for v in response.views}, {sha})
                    from psycopg.types.json import Jsonb

                    with self._connect() as con:
                        for row in rows:
                            con.execute("""
                                UPDATE ima_reports.digest_v2_product_day_events
                                SET report_events=%s WHERE product='铜' AND report_date=%s AND status_scope=%s
                            """, (Jsonb(row["report_events"]), day, row["status_scope"]))
                    replacement = self._write_bundle(
                        name="replacement", sha=sha, pdf_abs=pdf, views=[],
                        runner_version="luna-digest-v2.7-text-runner",
                    )
                    self._store().import_bundle(replacement, defer_scale_sync=True)
                    published_id = rows[0]["report_events"][0]["source_items_v1"][0][0]
                    with self._connect() as con:
                        latest = con.execute("SELECT run_id FROM ima_reports.digest_v2_latest_runs").fetchone()
                    self.assertNotEqual(latest["run_id"], published_id)
                    response = client.get_product_day_detail("铜", day, status_scope="all", include_raw_views=True)
                    self.assertEqual({v.run_id for v in response.views}, {published_id})
                    self.assertEqual({v.item_id for v in response.views}, expected["all"])
            finally:
                server.terminate()
                server.wait(timeout=10)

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
