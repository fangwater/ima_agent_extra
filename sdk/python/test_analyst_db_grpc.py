"""Full-stack integration test & latency benchmark for rust/analyst-db-server
(native gRPC :50055 + gRPC-Web/Media/SPA :8791).
"""
from __future__ import annotations

import json
import os
import struct
import sys
import time
import unittest
import urllib.request
from pathlib import Path

ROOT = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra").resolve()
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sdk.python.ima_analyst_db import AnalystDbClient, pb

GRPC_TARGET = os.environ.get("ANALYST_DB_TEST_GRPC", "127.0.0.1:50055")
WEB_BASE = os.environ.get("ANALYST_DB_TEST_WEB", "http://127.0.0.1:8791")


def _http_get(url: str) -> tuple[int, dict[str, str], bytes]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=30) as resp:
        return resp.status, dict(resp.headers.items()), resp.read()


def _grpc_web_unary(service_method: str, req_bytes: bytes) -> tuple[int, dict[str, str], bytes]:
    # Standard gRPC-Web binary frame: 1 byte flags (0x00) + 4 bytes big-endian length + payload
    frame = struct.pack(">BI", 0, len(req_bytes)) + req_bytes
    req = urllib.request.Request(
        f"{WEB_BASE}/{service_method}",
        data=frame,
        method="POST",
        headers={
            "Content-Type": "application/grpc-web+proto",
            "X-Grpc-Web": "1",
            "Accept": "application/grpc-web+proto",
        },
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=30) as resp:
        return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()


class TestAnalystDbFullStack(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.client = AnalystDbClient(GRPC_TARGET, timeout=30.0)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.client.close()

    def test_01_overview_and_scale(self) -> None:
        t0 = time.perf_counter()
        ov = self.client.get_overview()
        ms = (time.perf_counter() - t0) * 1000
        self.assertGreater(ov.stats.live_runs, 100_000)
        self.assertGreater(ov.stats.institutions_count, 100)
        self.assertGreater(ov.stats.analysts_count, 1000)
        self.assertGreater(len(ov.products), 50)
        print(
            f"[BENCH] GetOverview: {ms:.1f}ms | live_runs={ov.stats.live_runs:,} "
            f"inst={ov.stats.institutions_count} analysts={ov.stats.analysts_count} prods={len(ov.products)}"
        )

    def test_02_product_grid_series_and_lazy_day_detail(self) -> None:
        t0 = time.perf_counter()
        grid = self.client.get_product_grid(date_from="2026-09-01", date_to="2026-11-30")
        ms_grid = (time.perf_counter() - t0) * 1000
        self.assertGreater(len(grid.products), 40)
        self.assertGreater(len(grid.cells), 1000)
        grid_kb = len(grid.SerializeToString()) / 1024
        print(f"[BENCH] GetProductGrid(90d): {ms_grid:.1f}ms | {grid_kb:.1f} KB | cells={len(grid.cells)}")

        t0 = time.perf_counter()
        series = self.client.get_product_series("铜", date_from="2026-01-01", date_to="2026-11-30")
        ms_ser = (time.perf_counter() - t0) * 1000
        ser_kb = len(series.SerializeToString()) / 1024
        self.assertGreater(len(series.points), 150)
        self.assertLess(ser_kb, 512, "Single-product full-year series must stay compact (<512 KB)")
        last_pt = series.points[-1]
        self.assertTrue(last_pt.HasField("rating_ewm_20"))
        self.assertGreater(last_pt.valid_obs, 3)
        self.assertGreater(series.cells[-1].report_count, 0, "Calendar cell report_count must be > 0")
        print(
            f"[BENCH] GetProductSeries(铜,2026全年): {ms_ser:.1f}ms | {ser_kb:.1f} KB "
            f"(vs old 44MB!) | pts={len(series.points)} latest={last_pt.report_date} "
            f"ema20={last_pt.rating_ewm_20} gate_long={last_pt.gate_long}"
        )

        # Lazy single-day detail PK lookup
        t0 = time.perf_counter()
        detail = self.client.get_product_day_detail("铜", last_pt.report_date, include_raw_views=False)
        ms_day = (time.perf_counter() - t0) * 1000
        day_kb = len(detail.SerializeToString()) / 1024
        self.assertGreater(len(detail.report_events), 0)
        print(
            f"[BENCH] GetProductDayDetail(铜,{last_pt.report_date}): {ms_day:.1f}ms | "
            f"{day_kb:.1f} KB | events={len(detail.report_events)}"
        )

    def test_03_stream_factor_series(self) -> None:
        t0 = time.perf_counter()
        pts = list(self.client.iter_factor_series(products=["铜", "黄金", "螺纹钢"], date_from="2026-01-01"))
        ms = (time.perf_counter() - t0) * 1000
        self.assertGreater(len(pts), 400)
        prods = {p.product for p in pts}
        self.assertEqual(prods, {"铜", "黄金", "螺纹钢"})
        print(f"[BENCH] StreamFactorSeries(3 prods, 2026): {ms:.1f}ms | streamed {len(pts)} points")

    def test_04_institutions_analysts_and_profile(self) -> None:
        t0 = time.perf_counter()
        insts = self.client.list_institutions(limit=20)
        ms_i = (time.perf_counter() - t0) * 1000
        self.assertGreater(insts.total_count, 100)
        self.assertEqual(len(insts.institutions), 20)

        t0 = time.perf_counter()
        ans = self.client.list_analysts(limit=20)
        ms_a = (time.perf_counter() - t0) * 1000
        self.assertGreater(ans.total_count, 1000)
        top = ans.analysts[0]

        t0 = time.perf_counter()
        prof = self.client.get_analyst_profile(
            institution=top.institution, analyst_name=top.analyst_name, recent_reports_limit=10, recent_views_limit=20
        )
        ms_p = (time.perf_counter() - t0) * 1000
        self.assertGreater(prof.summary.report_count, 100)
        self.assertGreater(len(prof.product_breakdown), 0)
        self.assertGreater(len(prof.recent_reports), 0)
        print(
            f"[BENCH] Analysts DB: ListInstitutions={ms_i:.1f}ms ({insts.total_count}) | "
            f"ListAnalysts={ms_a:.1f}ms ({ans.total_count}) | "
            f"GetAnalystProfile({top.institution}·{top.analyst_name})={ms_p:.1f}ms"
        )

    def test_05_reports_views_facts_and_strict_pit(self) -> None:
        t0 = time.perf_counter()
        reps = self.client.list_reports(
            product="铜",
            date_from="2026-11-01",
            date_to="2026-11-30",
            as_of_available_at="2026-11-15T09:00:00Z",
            limit=20,
        )
        ms_r = (time.perf_counter() - t0) * 1000
        self.assertGreater(len(reps.reports), 0)
        for r in reps.reports:
            if r.source_available_at:
                self.assertLessEqual(r.source_available_at, "2026-11-15T09:00:00+00:00")

        sha = reps.reports[0].pdf_sha256
        t0 = time.perf_counter()
        det = self.client.get_report_detail(pdf_sha256=sha)
        ms_d = (time.perf_counter() - t0) * 1000
        self.assertEqual(det.report.pdf_sha256, sha)

        t0 = time.perf_counter()
        vq = self.client.query_views(product="铜", price_implication="bullish", date_from="2026-11-01", limit=30)
        ms_v = (time.perf_counter() - t0) * 1000
        self.assertGreater(len(vq.views), 0)

        streamed_views = list(self.client.iter_views(product="铜", date_from="2026-11-25", limit=150))
        self.assertGreater(len(streamed_views), 20)

        t0 = time.perf_counter()
        fq = self.client.query_facts(date_from="2026-11-01", limit=20)
        ms_f = (time.perf_counter() - t0) * 1000
        self.assertGreater(len(fq.facts), 0)
        print(
            f"[BENCH] PIT Queries: ListReports={ms_r:.1f}ms | GetReportDetail={ms_d:.1f}ms | "
            f"QueryViews={ms_v:.1f}ms | QueryFacts={ms_f:.1f}ms"
        )

    def test_06_nhci_and_ima_bridge(self) -> None:
        t0 = time.perf_counter()
        nhci = self.client.get_nhci_backtest(window_days=20)
        ms_n = (time.perf_counter() - t0) * 1000
        payload = json.loads(nhci.payload_json)
        self.assertIn("summary_raw", payload)
        self.assertIn("index_meta", payload)
        self.assertIn("constituents", payload)
        self.assertEqual(len(payload["constituents"]), 20)

        t0 = time.perf_counter()
        ima = self.client.get_ima_session_status()
        ms_ima = (time.perf_counter() - t0) * 1000
        self.assertTrue(ima.ok or ima.state != "")
        print(f"[BENCH] Bridges: NHCI(20d)={ms_n:.1f}ms | IMA status={ms_ima:.1f}ms (logged_in={ima.logged_in})")

    def test_07_grpc_web_spa_and_media_routes(self) -> None:
        # 1. Health & Static SPA
        code, _, body = _http_get(f"{WEB_BASE}/healthz")
        self.assertEqual(code, 200)
        code, _, html = _http_get(f"{WEB_BASE}/")
        self.assertEqual(code, 200)
        self.assertIn("分析师观点数据库".encode("utf-8"), html)

        # 2. SPA fallback route (/analysts)
        code, _, html2 = _http_get(f"{WEB_BASE}/analysts")
        self.assertEqual(code, 200)
        self.assertIn("分析师观点数据库".encode("utf-8"), html2)

        # 3. .proto contract download
        code, _, proto_txt = _http_get(f"{WEB_BASE}/schema/analyst_db.proto")
        self.assertEqual(code, 200)
        self.assertIn(b"service AnalystDbService", proto_txt)

        # 4. Real gRPC-Web binary call to GetOverview!
        code, hdrs, raw = _grpc_web_unary(
            "ima.analyst_db.v1.AnalystDbService/GetOverview",
            pb.GetOverviewRequest().SerializeToString(),
        )
        self.assertEqual(code, 200)
        self.assertGreater(len(raw), 10)
        flag, msg_len = struct.unpack(">BI", raw[:5])
        self.assertEqual(flag, 0)
        ov = pb.GetOverviewResponse()
        ov.ParseFromString(raw[5 : 5 + msg_len])
        self.assertGreater(ov.stats.live_runs, 100_000)

        # 5. Media PDF page image render
        reps = self.client.list_reports(limit=1)
        sha = reps.reports[0].pdf_sha256
        code, hdrs_img, png = _http_get(f"{WEB_BASE}/media/page-image?sha={sha}&page=1&dpi=96")
        self.assertEqual(code, 200)
        self.assertTrue(png.startswith(b"\x89PNG"))
        print(f"[BENCH] gRPC-Web + SPA + PDF Page PNG ({len(png)//1024} KB): ALL 200 OK")


if __name__ == "__main__":
    unittest.main(verbosity=2)
