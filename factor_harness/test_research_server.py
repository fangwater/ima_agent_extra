"""Unit tests for standalone factor_harness.research_server."""
from __future__ import annotations

from datetime import datetime
from http.server import ThreadingHTTPServer
import json
import threading
import unittest
import urllib.request
from zoneinfo import ZoneInfo

from factor_harness.research_server import (
    RESEARCH_ROOT,
    ShadowScheduler,
    build_handler,
    next_weekday_slot_cst,
)

SH_TZ = ZoneInfo("Asia/Shanghai")


class TestFactorResearchServer(unittest.TestCase):
    def test_next_weekday_slot_skips_weekend(self) -> None:
        # Friday 09:00 CST -> Monday 08:30 CST
        fri = datetime(2026, 12, 4, 9, 0, tzinfo=SH_TZ)
        nxt = next_weekday_slot_cst(fri, 8, 30)
        self.assertEqual(nxt.date().isoformat(), "2026-12-07")
        self.assertEqual((nxt.hour, nxt.minute), (8, 30))

        # Sunday 15:00 CST -> Monday 08:30 CST
        sun = datetime(2026, 12, 6, 15, 0, tzinfo=SH_TZ)
        nxt2 = next_weekday_slot_cst(sun, 8, 30)
        self.assertEqual(nxt2.date().isoformat(), "2026-12-07")

        # Monday 08:00 CST -> Same Monday 08:30 CST
        mon = datetime(2026, 12, 7, 8, 0, tzinfo=SH_TZ)
        nxt3 = next_weekday_slot_cst(mon, 8, 30)
        self.assertEqual(nxt3.date().isoformat(), "2026-12-07")

    def test_http_endpoints_read_only_and_traversal_blocked(self) -> None:
        sched = ShadowScheduler(enabled=False)
        handler = build_handler(sched, RESEARCH_ROOT)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            for ep in ("/api/health", "/api/shadow/status", "/api/shadow/history", "/api/shadow/latest", "/api/audit/reconciled", "/api/audit/astra"):
                with opener.open(f"http://127.0.0.1:{port}{ep}", timeout=5) as resp:
                    self.assertEqual(resp.status, 200, ep)
                    data = json.loads(resp.read().decode("utf-8"))
                    self.assertIsInstance(data, dict)
            # Verify path traversal is rejected
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                opener.open(f"http://127.0.0.1:{port}/../../etc/passwd", timeout=5)
            self.assertIn(ctx.exception.code, (403, 404))
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
