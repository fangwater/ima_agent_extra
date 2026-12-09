from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from agent import luna_digest_v2_batch as batch
from agent import luna_digest_v2_daily_service as daily
from agent.paths import ROOT


class DailyScopeTests(unittest.TestCase):
    def test_busy_database_retries_only_the_database_operation(self):
        op = MagicMock(side_effect=[daily.psycopg.OperationalError("sorry, too many clients already"), "ok"])
        with patch.object(daily.time, "sleep") as sleep:
            self.assertEqual(daily._database_call(op, "report"), "ok")
            sleep.assert_called_once_with(1)
            sleep.reset_mock()
            op.side_effect = daily.psycopg.OperationalError("database does not exist")
            with self.assertRaises(daily.psycopg.OperationalError):
                daily._database_call(op)
            sleep.assert_not_called()

    def test_export_waits_for_publication_and_resumes_without_reextracting(self):
        cfg = {"exports_dir": "data/digest_v2", "defer_scale_sync": True}
        with tempfile.TemporaryDirectory(dir=ROOT / "tmp") as td:
            root = Path(td)
            state_path = root / "state.json"
            state_path.write_text(json.dumps(dict(downloaded_since="2026-12-01T00:00:00+08:00",
                                                  call_days={}, exports_pending=True)))
            with patch.object(daily, "TEMP_DIR", root), patch.object(daily, "WORK_DIR", root), \
                    patch.object(daily, "DigestV2Store"), patch.object(daily, "fetch_catalog_candidates", return_value=[]), \
                    patch.object(daily.subprocess, "run") as publish, patch.object(daily, "_refresh_exports") as export:
                publish.side_effect = subprocess.CalledProcessError(1, "publish")
                with self.assertRaises(subprocess.CalledProcessError):
                    daily.run_daily(cfg)
                self.assertTrue(json.loads(state_path.read_text())["exports_pending"])
                export.assert_not_called()
                publish.side_effect = None
                result = daily.run_daily(cfg)
                self.assertIn("--wait", publish.call_args.args[0])
                self.assertTrue(publish.call_args.kwargs["check"])
                self.assertEqual(result["calls_used"], 0)
                self.assertTrue(result["exports_refreshed"])
                self.assertFalse(json.loads(state_path.read_text())["exports_pending"])
                export.assert_called_once()

    def test_full_queue_and_long_report_run_after_4096_calls(self):
        store = MagicMock()
        store.existing_shas.return_value = set()
        store.import_bundle.return_value = {"inserted": True}
        rows = [dict(pdf_sha256=f"{i:064x}", title="期货周报", products=[], pdf_path="report.pdf")
                for i in range(1501)]
        with tempfile.TemporaryDirectory(dir=ROOT / "tmp") as td:
            root = Path(td)
            day = datetime.now(daily.LOCAL_TZ).date().isoformat()
            state = dict(downloaded_since="2026-12-01T00:00:00+08:00", call_days={day: 4096}, exports_pending=False)
            (root / "state.json").write_text(json.dumps(state))
            with patch.object(daily, "TEMP_DIR", root), patch.object(daily, "WORK_DIR", root), \
                    patch.object(daily, "DigestV2Store", return_value=store), \
                    patch.object(daily, "fetch_catalog_candidates", return_value=rows) as fetch, \
                    patch.object(daily, "inspect_page_counts", return_value={r["pdf_sha256"]: 419 for r in rows}), \
                    patch.object(daily, "run_document_v2") as runner, patch.object(daily, "try_sha_lock"):
                preview = daily.run_daily({}, dry_run=True)
                self.assertEqual(len(preview["selected"]), 1501)
                self.assertNotIn("calls_remaining", preview)
                self.assertNotIn("deferred_by_document_limit", preview)
                fetch.return_value = rows[:1]
                def extract(*args, max_pages, before_model_call, **kwargs):
                    self.assertEqual(max_pages, 419)
                    before_model_call()
                    return {"counts": {}, "usage": {}, "stage_failures": []}
                runner.side_effect = extract
                result = daily.run_daily({})
            self.assertEqual(result["imported"], [{"inserted": True, "counts": {}}])
            self.assertEqual(json.loads((root / "state.json").read_text())["call_days"][day], 4097)

    def test_production_selection_checks_aliases_and_preserves_catalog_products(self):
        morning = "20261208_国泰君安期货_商品研究晨报-能源化工观点与策略.pdf"
        reits = "20261207_开源证券_REITs行业点评报告REITs供给端提速，双周能源板块涨幅较大.pdf"
        pharma = "20261204_国金证券_医药产业研究周报GPT6.2独立设计蛋白质骨架.pdf"
        auto = "20261207_华龙证券_汽车行业周报新能源渗透率首超70%.pdf"
        inputs = [
            ("brief", reits, []), ("brief", morning, []), ("brief", morning, []),
            ("group", "20261207_永安期货_铁合金早报.pdf", ["铁合金"]),
            ("poly", "20261206_中辉期货_聚烯烃周报.pdf", ["聚烯烃"]),
            ("beans", "20261207_宝城期货_豆类油脂早报.pdf", ["豆类"]),
            ("mixed", "20261208_华龙证券_新能源行业周报：碳酸锂供需与现货价格.pdf", []),
            ("reits", reits, []), ("pharma", pharma, []), ("auto", auto, []),
            ("imported", morning, []), ("long_report", morning, []), ("unreadable", morning, []),
        ]
        with tempfile.TemporaryDirectory(dir=ROOT / "tmp") as td:
            root = Path(td)
            pdf = root / "report.pdf"
            pdf.touch()
            download = datetime(2026, 12, 8, tzinfo=timezone.utc)
            rows = [dict(pdf_sha256=sha, title=title, products=products, exchange_folder="07_跨交易所及综合",
                         report_date="2026-12-08", downloaded_at=download, abs_path=str(pdf))
                    for sha, title, products in inputs]
            rows.insert(1, {**rows[1], "abs_path": str(root / "missing.pdf")})
            store = MagicMock()
            conn = store.session.return_value.__enter__.return_value
            conn.execute.return_value.fetchall.return_value = rows
            store.existing_shas.return_value = {"imported"}
            with patch.object(batch, "ROOT", root), patch.object(daily, "inspect_page_counts") as inspect, \
                    patch.object(daily, "run_document_v2") as runner:
                inspect.return_value = dict.fromkeys((sha for sha, _, _ in inputs), 1)
                inspect.return_value.update(long_report=419, unreadable=None)
                result = daily._run_tick({}, dry_run=True, max_docs=20, max_calls=None,
                                         work_dir=root, store=store)
            sql, params = conn.execute.call_args.args
            self.assertNotIn("DISTINCT ON", sql)
            self.assertNotIn("r.products &&", sql)
            self.assertIn("f.created_at >= %s", sql)
            self.assertEqual(params[0], batch.IMA_STORAGE_ROOT)
            self.assertEqual(result["selection_rule"], "ima-futures-report-scope-v2")
            self.assertEqual(result["eligible"], 6)
            self.assertEqual((result["in_scope"], result["already_processed"],
                              result["excluded_by_page_count"], result["deferred_by_document_limit"]), (8, 1, 1, 0))
            self.assertEqual({row["pdf_sha256"]: row["products"] for row in result["selected"]},
                             {"brief": [], "group": ["铁合金"], "poly": ["聚烯烃"], "beans": ["豆类"],
                              "mixed": [], "long_report": []})
            self.assertEqual(next(r["title"] for r in result["selected"] if r["pdf_sha256"] == "brief"), morning)
            runner.assert_not_called()

    def test_explicit_product_filter_keeps_legacy_query_and_compound_tags(self):
        store = MagicMock()
        conn = store.session.return_value.__enter__.return_value
        conn.execute.return_value.fetchall.return_value = []
        with tempfile.TemporaryDirectory(dir=ROOT / "tmp") as td:
            result = daily._run_tick({"priority_products": ["铜"]}, dry_run=True, max_docs=20,
                                     max_calls=None, work_dir=Path(td), store=store)
            with self.assertRaises(ValueError):
                daily._run_tick({"priority_products": []}, dry_run=True, max_docs=20,
                                max_calls=None, work_dir=Path(td), store=store)
        sql, params = conn.execute.call_args.args
        self.assertIn("DISTINCT ON (r.sha256)", sql)
        self.assertIn("r.products &&", sql)
        self.assertEqual(set(params[1]), {"铜", "铜/铝"})
        self.assertEqual(result["selection_rule"], "catalog-product-filter-v1")
