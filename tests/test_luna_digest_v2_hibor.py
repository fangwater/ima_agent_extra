import tempfile
import threading
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import MagicMock, patch

from agent import luna_digest_v2_batch as batch
from agent import luna_digest_v2_daily_service as daily
from agent import luna_digest_v2_hibor as hib
from agent.digest_sha_lock import try_sha_lock

SHA = [f"{i:064x}" for i in range(1, 10)]


def row(i, *, available, scope=True, near=False, title="20261127_光大期货_铜日报.pdf", products=("铜",)):
    return {"pdf_sha256": SHA[i], "title": title, "report_date": "2026-11-27", "products": list(products),
            "exchange_folder": "01_上期所", "available_at": available, "pdf_path": f"x/{i}.pdf",
            "in_scope": scope, "near_duplicate": near, "ima_overlap": False}


class HiborQueueTest(unittest.TestCase):
    def test_newest_upload_first_near_duplicates_last_and_zero_call_reuse(self):
        candidates = [
            row(0, available="2026-11-26T10:00:00+08:00"),
            row(1, available="2026-11-27T10:00:00+08:00", near=True),
            row(2, available="2026-11-27T09:00:00+08:00"),
            row(3, available="2026-11-27T11:00:00+08:00"),  # already digested via IMA exact SHA
            row(4, available="2026-11-27T12:00:00+08:00", scope=False),
            row(5, available="2026-11-27T12:00:00+08:00"),  # >200 pages
            row(6, available="2026-11-27T12:00:00+08:00"),  # unreadable
        ]
        pages = {SHA[0]: 3, SHA[1]: 2, SHA[2]: 20, SHA[3]: 2, SHA[4]: 2, SHA[5]: 201, SHA[6]: None}
        queue, stats = hib.build_hibor_queue(candidates, done={SHA[3]}, page_counts=pages)
        self.assertEqual([r["pdf_sha256"] for r in queue], [SHA[2], SHA[0], SHA[1]])
        self.assertEqual(stats["already_digested_zero_call_reuse"], 1)
        self.assertEqual(stats["excluded_out_of_futures_scope"], 1)
        self.assertEqual(stats["excluded_by_page_count"], 2)
        self.assertEqual(stats["near_duplicate_queued_last"], 1)
        self.assertEqual(queue[0]["runner_version"], batch.TEXT_VIEWS_VERSION)

    def test_report_years_filter_uses_report_date(self):
        rows = [{**row(0, available="2026-11-27T01:00:00+00:00"), "report_date": "2024-12-31"},
                {**row(1, available="2024-11-27T01:00:00+00:00"), "report_date": "2025-01-01"},
                {**row(2, available=None), "report_date": None}]
        queue, stats = hib.build_hibor_queue(rows, done=set(), page_counts={s: 3 for s in SHA}, report_years=(2024,))
        self.assertEqual([r["pdf_sha256"] for r in queue], [SHA[0]])
        self.assertEqual((stats["pending"], stats["outside_report_years"]), (1, 2))
        self.assertEqual(len(hib.build_hibor_queue(rows, done=set(), page_counts={s: 3 for s in SHA})[0]), 3)
        with self.assertRaises(ValueError):
            hib.run(backend="codex", merge_reports=2, dry_run=True)

    def test_two_models_drain_one_queue_from_opposite_ends(self):
        rows = [row(i, available=f"2024-0{i + 1}-01T01:00:00+00:00") for i in range(5)]
        for item in rows:
            item["report_date"] = item["available_at"][:10]
        build = lambda done, **kw: [r["pdf_sha256"] for r in hib.build_hibor_queue(
            rows, done=done, page_counts={s: 3 for s in SHA}, report_years=(2024,), **kw)[0]]
        newest, oldest = build(set()), build(set(), oldest_first=True)
        self.assertEqual(newest, SHA[:5][::-1])
        self.assertEqual(oldest, newest[::-1])
        # Whatever one model finished is gone from the other model's queue; nothing else is.
        self.assertEqual(build(set(newest[:2]), oldest_first=True), oldest[:3])

    def test_equity_titles_still_excluded_by_shared_rule(self):
        candidates = [row(0, available="2026-11-27T10:00:00+08:00", title="20261127_某证券_贵州茅台(600519)首次覆盖.pdf",
                          products=())]
        candidates[0]["exchange_folder"] = "00_未识别商品期货品种"
        queue, stats = hib.build_hibor_queue(candidates, done=set(), page_counts={SHA[0]: 5})
        self.assertEqual(queue, [])
        self.assertEqual(stats["excluded_by_title_rule"], 1)

    def test_error_classification(self):
        self.assertEqual(hib._classify_error("HTTP 429 Too Many Requests"), "rate_limit")
        self.assertEqual(hib._classify_error("TransportError: [timeout; 600s]"), "timeout")
        self.assertEqual(hib._classify_error("ConnectionResetError"), "transport")
        self.assertEqual(hib._classify_error("ValueError: schema"), "other")


class ShaLockTest(unittest.TestCase):
    def test_lock_is_exclusive_across_open_handles(self):
        with tempfile.TemporaryDirectory() as tmp:
            with try_sha_lock(SHA[0], Path(tmp)) as first:
                self.assertTrue(first)
                with try_sha_lock(SHA[0], Path(tmp)) as second:
                    self.assertFalse(second)
                with try_sha_lock(SHA[1], Path(tmp)) as other:
                    self.assertTrue(other)
            with try_sha_lock(SHA[0], Path(tmp)) as again:
                self.assertTrue(again)

    def test_invalid_sha_rejected(self):
        with self.assertRaises(ValueError):
            with try_sha_lock("../etc"):
                pass


class ImaQueueScopeTest(unittest.TestCase):
    def test_ima_candidates_default_to_ima_storage_root(self):
        store, conn = MagicMock(), MagicMock()
        store.session.return_value.__enter__.return_value = conn
        conn.execute.return_value.fetchall.return_value = []
        batch.fetch_catalog_candidates(store, products=["铜"])
        sql, params = conn.execute.call_args[0]
        self.assertIn("r.storage_root_name = %s", sql)
        self.assertEqual(params[0], batch.IMA_STORAGE_ROOT)
        batch.fetch_catalog_candidates(store, storage_root=None)
        sql, params = conn.execute.call_args[0]
        self.assertNotIn("r.storage_root_name = %s", sql)

    def test_daily_skips_pdf_locked_by_hibor_backfill(self):
        selected = {"pdf_sha256": SHA[0], "title": "t", "report_date": "2026-11-27", "products": ["铜"],
                    "page_count": 2, "pdf_path": "x.pdf", "downloaded_at": "2026-11-27T00:00:00+00:00"}

        @contextmanager
        def busy(_sha):
            yield False

        store = MagicMock()
        store.existing_shas.return_value = set()
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(daily, "fetch_catalog_candidates", return_value=[selected]), \
                patch.object(daily, "inspect_page_counts", return_value={SHA[0]: 2}), \
                patch.object(daily, "try_sha_lock", busy), \
                patch.object(daily, "run_document_v2") as runner, \
                patch.object(daily, "TEMP_DIR", Path(tmp)):
            result = daily._run_tick({"run_review": False}, dry_run=False, max_docs=5, max_calls=None,
                                     work_dir=Path(tmp), store=store)
        runner.assert_not_called()
        self.assertEqual(result["locked_elsewhere"], [SHA[0]])


def _bundle(contract="luna-digest-v2-contract-v7"):
    return {"counts": {"facts_total": 4, "facts_code_validated": 3, "views_total": 2, "views_code_validated": 2,
                       "stage_failures": 0},
            "usage": {"calls": 2, "reused_stages": 0, "new_input_tokens": 100, "new_output_tokens": 10},
            "fact_contract_version": contract, "stage_failures": []}


class DrainTest(unittest.TestCase):
    def setUp(self):
        (hib.ROOT / "tmp").mkdir(exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=hib.ROOT / "tmp", prefix="hibor-drain-")
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.spec = hib.resolve_runner_models(backend="codex")
        self.queue = [{**row(i, available=f"2026-11-27T1{i}:00:00+08:00"), "page_count": 2,
                       "runner_version": batch.TEXT_ONLY_VERSION} for i in range(4)]

    def drain(self, **kw):
        return hib.drain(self.queue, summary={"pending": len(self.queue)}, base=self.base, workers=2,
                         model_spec=self.spec, store=None, import_db=False, refresh_exports=False, **kw)

    def test_rounds_counters_persist_across_runs(self):
        with patch.object(hib, "run_document_v2", return_value=_bundle()):
            status = self.drain()
        self.assertEqual(status["bundle_only"], 4)
        rnd = status["rounds"]["luna-digest-v2-contract-v7"]
        self.assertEqual((rnd["docs"], rnd["calls"], rnd["facts_total"]), (4, 8, 16))
        self.assertEqual(rnd["facts_pass_rate"], 0.75)
        with patch.object(hib, "run_document_v2", return_value=_bundle("luna-digest-v2-contract-v8")):
            status = self.drain()
        self.assertEqual(status["rounds"]["luna-digest-v2-contract-v7"]["docs"], 4)
        self.assertEqual(status["rounds"]["luna-digest-v2-contract-v8"]["docs"], 4)
        self.assertEqual(len((self.base / hib.EVENTS_FILE).read_text().splitlines()), 8)

    def test_sigterm_stops_intake_and_lets_in_flight_finish_within_grace(self):
        import threading
        stop = threading.Event()
        started = threading.Event()

        def fake_run(*_a, **_k):
            started.set()
            stop.set()  # stop requested while two docs are in flight
            return _bundle()

        with patch.object(hib, "run_document_v2", side_effect=fake_run):
            status = self.drain(stop_event=stop, stop_grace_s=30)
        self.assertEqual(status["state"], "stopped")
        self.assertEqual(status["abandoned_in_flight"], 0)
        self.assertLessEqual(status["bundle_only"], 2)  # nothing new submitted after the stop

    def test_grace_expiry_abandons_blocked_docs(self):
        import threading
        stop, release = threading.Event(), threading.Event()

        def blocked(*_a, **_k):
            stop.set()
            release.wait(5)
            return _bundle()

        with patch.object(hib, "run_document_v2", side_effect=blocked):
            status = self.drain(stop_event=stop, stop_grace_s=0.2)
        release.set()
        self.assertEqual(status["state"], "stopped")
        self.assertEqual(status["abandoned_in_flight"], 2)
        self.assertEqual(status["bundle_only"], 0)

    def test_min_call_interval_paces_concurrent_call_starts(self):
        slept = []

        def fake_run(*_a, before_model_call=None, **_k):
            before_model_call()
            return _bundle()

        with patch.object(hib, "run_document_v2", side_effect=fake_run):
            status = self.drain(min_call_interval=0.5, sleep=slept.append)
        self.assertEqual(status["bundle_only"], 4)
        self.assertGreaterEqual(sum(slept), 1.2)


class OcrConcurrencyAndThreadCapTest(unittest.TestCase):
    def test_null_available_at_sorts_after_dated_primary_and_before_near_duplicates(self):
        candidates = [
            row(0, available=None),
            row(1, available="2026-11-27T10:00:00+08:00"),
            row(2, available="2026-11-27T11:00:00+08:00", near=True),
        ]
        pages = {SHA[0]: 2, SHA[1]: 2, SHA[2]: 2}
        queue, _ = hib.build_hibor_queue(candidates, done=set(), page_counts=pages)
        self.assertEqual([r["pdf_sha256"] for r in queue], [SHA[1], SHA[0], SHA[2]])

    def test_single_multi_page_document_parallelizes_across_ocr_pool_deterministically(self):
        import json
        import threading
        import pymupdf
        from PIL import Image
        from agent.ocr import OCR, OCRPool
        from agent.prepare import prepare_document

        (hib.ROOT / "tmp").mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=hib.ROOT / "tmp", prefix="hibor-ocr-par-") as tmp:
            root = Path(tmp)
            pdf = root / "four_pages.pdf"
            with pymupdf.open() as doc:
                for pno in range(4):
                    page = doc.new_page(width=600, height=720)
                    page.draw_circle((100 + pno * 20, 120), 15)
                doc.save(pdf)

            def fake_ocr(image_hash, number):
                return {
                    "status": "complete",
                    "engine": "rapidocr_onnxruntime-1.4.4",
                    "render_sha256": image_hash,
                    "region": [0, 0, 1, 1],
                    "lines": [
                        {"id": "x0", "text": f"p{number}-right", "confidence": 0.9, "bbox": [0.60, 0.18, 0.90, 0.22]},
                        {"id": "x1", "text": f"p{number}-left", "confidence": 0.9, "bbox": [0.08, 0.15, 0.38, 0.19]},
                    ],
                    "grids": [],
                    "h_tables": [],
                }

            seq_root = root / "seq"
            seq_root.mkdir()
            (seq_root / "four_pages.pdf").write_bytes(pdf.read_bytes())
            with OCRPool(seq_root, size=1) as seq_pool, patch.object(
                OCR, "recognize", new=lambda _w, _p, h, n: fake_ocr(h, n)
            ):
                seq_prepared, _, _ = prepare_document(
                    seq_root / "four_pages.pdf", root=seq_root, ocr_pool=seq_pool,
                )

            par_root = root / "par"
            par_root.mkdir()
            (par_root / "four_pages.pdf").write_bytes(pdf.read_bytes())
            barrier = threading.Barrier(4, timeout=8)
            seen_workers = set()
            seen_lock = threading.Lock()

            def parallel_recognize(worker, _p, image_hash, number):
                with seen_lock:
                    seen_workers.add(worker)
                barrier.wait()  # proves all 4 pages of 1 PDF enter OCRPool concurrently
                return fake_ocr(image_hash, number)

            with OCRPool(par_root, size=4) as par_pool, patch.object(OCR, "recognize", new=parallel_recognize):
                par_prepared, _, _ = prepare_document(
                    par_root / "four_pages.pdf", root=par_root, ocr_pool=par_pool,
                )

            def strip_pdf_trailer_sha(pages_list):
                cleaned = []
                for pg in pages_list:
                    cp = dict(pg)
                    cp["assets"] = [
                        {**a, "sha256": "<page_pdf>" if a["kind"] == "page_pdf" else a["sha256"]}
                        for a in pg["assets"]
                    ]
                    cleaned.append(cp)
                return cleaned

            self.assertEqual(len(seen_workers), 4)
            self.assertEqual(
                json.dumps(strip_pdf_trailer_sha(seq_prepared["pages"]), sort_keys=True),
                json.dumps(strip_pdf_trailer_sha(par_prepared["pages"]), sort_keys=True),
            )
            self.assertEqual(seq_prepared["parser_warnings"], par_prepared["parser_warnings"])

    def test_live_ocr_worker_bounds_openmp_and_blas_threads(self):
        from PIL import Image
        from agent.ocr import OCR

        if not (hib.ROOT / ".venv-ocr/bin/python").exists():
            self.skipTest(".venv-ocr not installed")
        with tempfile.TemporaryDirectory(dir=hib.ROOT / "tmp", prefix="hibor-ocr-thr-") as tmp:
            image = Path(tmp) / "blank.png"
            Image.new("RGB", (200, 120), "white").save(image)
            with OCR(hib.ROOT, timeout_seconds=30) as worker:
                res = worker.recognize(image, "0" * 64, 1)
                self.assertEqual(res["status"], "complete")
                status_text = Path(f"/proc/{worker.process.pid}/status").read_text()
                threads = next(
                    int(line.split()[1]) for line in status_text.splitlines() if line.startswith("Threads:")
                )
                self.assertLessEqual(threads, 12, f"OCR worker spawned too many OS threads: {threads}")

    def test_views_only_route_and_stop_on_quota_exhausted(self):
        import threading
        self.assertEqual(hib._classify_error("Synthesis rust_http failed [rate_or_quota_rejected; exit=1; codes=insufficient_quota; http=403]"), "quota_exhausted")
        self.assertEqual(hib._classify_error("HTTP 403 insufficient balance billing_error"), "quota_exhausted")
        self.assertEqual(hib._classify_error("HTTP 429 rate_limit_exceeded"), "rate_limit")

        ver, route = hib._hibor_route(4, views_only=True)
        self.assertEqual(ver, hib.TEXT_VIEWS_VERSION)
        self.assertTrue(route["views_only"])
        self.assertEqual(route["extract_effort"], "high")

        with tempfile.TemporaryDirectory(dir=hib.ROOT / "tmp", prefix="hibor-quota-stop-") as tmp:
            base = Path(tmp)
            queue = [
                {
                    "pdf_sha256": f"{i:064x}",
                    "pdf_path": "fake.pdf",
                    "page_count": 4,
                    "runner_version": hib.TEXT_VIEWS_VERSION,
                    "products": ["螺纹钢"],
                    "available_at": "2026-11-20T01:00:00+00:00",
                    "near_duplicate": False,
                }
                for i in range(1, 5)
            ]
            seen_calls = []

            def fake_run_doc(pdf_path, out, **kwargs):
                seen_calls.append((kwargs["views_only"], kwargs["extract_effort"]))
                return {
                    "counts": {
                        "facts_total": 0, "facts_verified": 0, "facts_code_validated": 0,
                        "views_total": 0, "views_verified": 0, "views_code_validated": 0,
                        "stage_failures": 1,
                    },
                    "usage": {"calls": 1},
                    "stage_failures": [{"error": "Synthesis rust_http failed [rate_or_quota_rejected; exit=1; codes=insufficient_quota; http=403]"}],
                }

            model_spec = hib.resolve_runner_models(backend="rust_http", model="gpt-6.2-sol", extract_effort="medium")
            stop_ev = threading.Event()
            with patch.object(hib, "run_document_v2", side_effect=fake_run_doc):
                res = hib.drain(
                    queue,
                    summary={"pending": len(queue)},
                    base=base,
                    workers=1,
                    model_spec=model_spec,
                    store=None,
                    import_db=False,
                    stop_event=stop_ev,
                    views_only=True,
                    extract_effort="medium",
                    stop_on_quota_exhausted=True,
                )
            self.assertEqual(res["state"], "stopped_quota_exhausted")
            self.assertTrue(res["quota_exhausted_stop"])
            self.assertTrue(stop_ev.is_set())
            self.assertEqual(seen_calls, [(True, "medium")])

    def test_persistent_failure_stops_after_one_unhelpful_pause(self) -> None:
        def drain(stop_on_quota):
            with tempfile.TemporaryDirectory(dir=hib.ROOT / "tmp") as td:
                queue = [{"pdf_sha256": f"{i:064x}", "pdf_path": "x.pdf", "page_count": 4, "products": [],
                          "runner_version": hib.TEXT_VIEWS_VERSION, "available_at": None} for i in range(300)]
                failed = {"counts": {}, "usage": {}, "stage_failures": [
                    {"error": "Invalid synthesis JSON [invalid_json_output; exit=1]"}]}
                with patch.object(hib, "run_document_v2", return_value=failed), \
                        patch.object(hib, "BACKOFF_SECONDS", (0,)):
                    return hib.drain(
                        queue, summary={"pending": 300}, base=Path(td), workers=1, store=None, import_db=False,
                        model_spec=hib.resolve_runner_models(backend="agy"), stop_event=threading.Event(),
                        views_only=True, stop_on_quota_exhausted=stop_on_quota)

        stopped = drain(True)
        self.assertEqual((stopped["state"], stopped["completed"]), ("stopped_no_progress", 2 * hib.BREAKER_WINDOW))
        self.assertEqual(drain(False)["completed"], 300)

    def test_defer_scale_sync_forwarded_to_import_and_skips_inline_exports(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            sha = "b" * 64
            queue = [{
                "pdf_sha256": sha, "pdf_path": "hibor/a.pdf", "title": "铜日报",
                "products": ["铜"], "available_at": "2026-10-13T08:00:00+00:00",
                "near_duplicate": False, "page_count": 3,
                "runner_version": hib.TEXT_VIEWS_VERSION,
            }]
            import_calls = []

            class FakeStore:
                def import_bundle(self, path, **kwargs):
                    import_calls.append((str(path), dict(kwargs)))
                    return {"scale_aggregates_deferred": kwargs.get("defer_scale_sync", False)}

            def fake_run_doc(*args, **kwargs):
                return {
                    "counts": {
                        "facts_total": 0, "facts_verified": 0, "facts_code_validated": 0,
                        "views_total": 2, "views_verified": 0, "views_code_validated": 2,
                        "stage_failures": 0,
                    },
                    "usage": {"calls": 1},
                    "stage_failures": [],
                }

            model_spec = hib.resolve_runner_models(backend="rust_http", model="gpt-6-luna", extract_effort="high")
            with patch.object(hib, "run_document_v2", side_effect=fake_run_doc), \
                 patch.object(hib, "_done_now", return_value=False), \
                 patch("agent.luna_digest_v2_daily_service._refresh_exports") as mock_refresh:
                res = hib.drain(
                    queue,
                    summary={"pending": len(queue)},
                    base=base,
                    workers=1,
                    model_spec=model_spec,
                    store=FakeStore(),
                    import_db=True,
                    views_only=True,
                    extract_effort="high",
                    defer_scale_sync=True,
                )
            self.assertEqual(res["imported"], 1)
            self.assertEqual(len(import_calls), 1)
            self.assertEqual(import_calls[0][1], {"defer_scale_sync": True})
            mock_refresh.assert_not_called()

    def test_lone_utf16_surrogate_sanitized_without_altering_valid_utf8(self) -> None:
        from agent.paths import read_json, sanitize_utf8_text, write_json

        # Valid Chinese + 4-byte emoji must remain untouched
        clean = "黄金白银周报 📈 78,500元/吨"
        self.assertEqual(sanitize_utf8_text(clean), clean)
        # Corrupted PDF font lone surrogate (\ud83d) must be sanitized instead of raising UnicodeEncodeError
        broken = "新湖期货\ud83d宏观贵金属"
        fixed = sanitize_utf8_text(broken)
        self.assertEqual(fixed, "新湖期货?宏观贵金属")
        fixed.encode("utf-8")
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "out.json"
            write_json(p, {"text": broken, "clean": clean})
            loaded = read_json(p)
            self.assertEqual(loaded["text"], "新湖期货?宏观贵金属")
            self.assertEqual(loaded["clean"], clean)


if __name__ == "__main__":
    unittest.main()
