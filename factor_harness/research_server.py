"""Standalone Factor Research & Forward Shadow Server (decoupled from Rust `market-replay-server`).

Responsibilities:
  1. Serves the Factor Atlas research web dashboard (`research/factor-atlas-v4/web/`) and research JSONs.
  2. Exposes read-only JSON APIs for the Reconciled Single-Ledger Audit, Astra independent peer review,
     and Frozen E1 Zero-Capital Forward Shadow Ledger (`/api/health`, `/api/shadow/*`, `/api/audit/*`).
  3. Runs a lightweight built-in weekday scheduler (`08:30 Asia/Shanghai`) that idempotently records
     each new forward trading day into `data/shadow_ledger_e1/daily_signals.jsonl` without ever
     touching `market-replay-server` or writing to PostgreSQL.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path
import threading
import time
from typing import Any
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import pandas as pd

from .e1_shadow_ledger import (
    LATEST_CSV,
    MANIFEST_PATH,
    SHADOW_DIR,
    SIGNALS_JSONL,
    ensure_manifest,
    record_shadow_day,
)

SH_TZ = ZoneInfo("Asia/Shanghai")
PROJECT_ROOT = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra")
RESEARCH_ROOT = PROJECT_ROOT / "research"
RECONCILED_JSON = RESEARCH_ROOT / "reconciled-audit-v1" / "reconciled_audit.json"
ASTRA_MD = RESEARCH_ROOT / "unified-21m-multi-engine" / "ASTRA_REVIEW.md"
SCHED_STATE_PATH = SHADOW_DIR / "scheduler_state.json"

SCHED_HOUR_CST = 8
SCHED_MIN_CST = 30


def next_weekday_slot_cst(now_cst: datetime, hour: int = SCHED_HOUR_CST, minute: int = SCHED_MIN_CST) -> datetime:
    """Compute the next Mon-Fri `hour:minute Asia/Shanghai` slot strictly after `now_cst`."""
    cand = now_cst.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if cand <= now_cst:
        cand += timedelta(days=1)
    while cand.weekday() >= 5:
        cand += timedelta(days=1)
    return cand


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            out.append(json.loads(line))
    return out


class ShadowScheduler:
    """Single-process daemon thread that runs `record_shadow_day(today)` every weekday at 08:30 CST."""

    def __init__(self, *, enabled: bool = True, hour: int = SCHED_HOUR_CST, minute: int = SCHED_MIN_CST) -> None:
        self.enabled = enabled
        self.hour = hour
        self.minute = minute
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.started_utc = datetime.now(ZoneInfo("UTC")).isoformat()
        self.last_run: dict[str, Any] | None = self._load_state()

    def _load_state(self) -> dict[str, Any] | None:
        if SCHED_STATE_PATH.is_file():
            try:
                return json.loads(SCHED_STATE_PATH.read_text(encoding="utf-8"))
            except Exception:
                return None
        return None

    def _save_state(self, state: dict[str, Any]) -> None:
        SHADOW_DIR.mkdir(parents=True, exist_ok=True)
        tmp = SCHED_STATE_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(SCHED_STATE_PATH)

    def trigger_day(self, asof_day: str, *, source: str = "manual") -> dict[str, Any]:
        with self._lock:
            started = datetime.now(ZoneInfo("UTC")).isoformat()
            try:
                entry = record_shadow_day(asof_day, dry_run=False)
                summary = {
                    "ok": True,
                    "source": source,
                    "asof": asof_day,
                    "started_utc": started,
                    "finished_utc": datetime.now(ZoneInfo("UTC")).isoformat(),
                    "ledger_write_status": entry.get("ledger_write_status"),
                    "provenance": entry.get("provenance"),
                    "checks": entry.get("checks"),
                    "error": None,
                }
            except Exception as exc:
                summary = {
                    "ok": False,
                    "source": source,
                    "asof": asof_day,
                    "started_utc": started,
                    "finished_utc": datetime.now(ZoneInfo("UTC")).isoformat(),
                    "ledger_write_status": "error",
                    "error": f"{type(exc).__name__}: {exc}",
                }
            self.last_run = summary
            self._save_state(summary)
            return summary

    def status(self) -> dict[str, Any]:
        now_cst = datetime.now(SH_TZ)
        nxt = next_weekday_slot_cst(now_cst, self.hour, self.minute) if self.enabled else None
        return {
            "enabled": self.enabled,
            "schedule": f"Mon-Fri {self.hour:02d}:{self.minute:02d} Asia/Shanghai",
            "next_run_cst": nxt.isoformat() if nxt else None,
            "last_run": self.last_run,
        }

    def start(self) -> None:
        if not self.enabled or self._thread is not None:
            return
        self._thread = threading.Thread(target=self._loop, name="e1-shadow-scheduler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            now_cst = datetime.now(SH_TZ)
            # If weekday and past 08:30 CST and today not yet recorded, catch up once!
            if now_cst.weekday() < 5 and (now_cst.hour, now_cst.minute) >= (self.hour, self.minute):
                today_str = now_cst.date().isoformat()
                recorded_days = {e.get("trading_day") for e in _read_jsonl(SIGNALS_JSONL)}
                if today_str not in recorded_days:
                    last_err_day = (self.last_run or {}).get("asof") if not (self.last_run or {}).get("ok", True) else None
                    # Avoid tight retry loop if today already failed within last 30 min
                    should_run = True
                    if last_err_day == today_str:
                        try:
                            prev_t = datetime.fromisoformat(self.last_run["finished_utc"])
                            if (datetime.now(ZoneInfo("UTC")) - prev_t).total_seconds() < 1800:
                                should_run = False
                        except Exception:
                            pass
                    if should_run:
                        self.trigger_day(today_str, source="scheduled")
            self._stop.wait(60.0)


def build_handler(scheduler: ShadowScheduler, research_root: Path) -> type[BaseHTTPRequestHandler]:
    root_resolved = research_root.resolve()
    start_monotonic = time.monotonic()

    class FactorResearchHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            # Concise structured log to stdout for PM2 log files
            ts = datetime.now(SH_TZ).strftime("%Y-%m-%d %H:%M:%S")
            print(f"[{ts}] {self.address_string()} {fmt % args}", flush=True)

        def _send_json(self, payload: Any, status: int = 200) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_static(self, rel_path: str) -> None:
            clean = rel_path.lstrip("/")
            if not clean or clean.endswith("/"):
                clean = clean + "index.html"
            target = (root_resolved / clean).resolve()
            if not str(target).startswith(str(root_resolved)):
                self.send_error(HTTPStatus.FORBIDDEN, "Path outside research root")
                return
            if target.is_dir():
                target = (target / "index.html").resolve()
            if not target.is_file():
                self.send_error(HTTPStatus.NOT_FOUND, f"Not found: {rel_path}")
                return
            ctype, _ = mimetypes.guess_type(str(target))
            if not ctype:
                ctype = "application/octet-stream"
            if ctype.startswith("text/") or ctype in ("application/json", "application/javascript"):
                ctype = f"{ctype}; charset=utf-8"
            data = target.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path

            if path == "/" or path == "":
                self.send_response(HTTPStatus.FOUND)
                self.send_header("Location", "/factor-atlas-v4/web/")
                self.end_headers()
                return

            if path == "/api/health":
                self._send_json(
                    {
                        "ok": True,
                        "service": "factor-research-server",
                        "uptime_s": round(time.monotonic() - start_monotonic, 1),
                        "scheduler": scheduler.status(),
                    }
                )
                return

            if path == "/api/shadow/status":
                manifest = ensure_manifest()
                entries = _read_jsonl(SIGNALS_JSONL)
                latest = entries[-1] if entries else None
                self._send_json(
                    {
                        "manifest": manifest,
                        "n_forward_days": len(entries),
                        "target_forward_days": manifest["spec"]["live_promotion_criteria"]["min_new_forward_trading_days"],
                        "first_day": entries[0]["trading_day"] if entries else None,
                        "latest_day": latest["trading_day"] if latest else None,
                        "latest_provenance": latest.get("provenance") if latest else None,
                        "latest_checks": latest.get("checks") if latest else None,
                        "scheduler": scheduler.status(),
                    }
                )
                return

            if path == "/api/shadow/history":
                entries = _read_jsonl(SIGNALS_JSONL)
                slim = [
                    {
                        "trading_day": e["trading_day"],
                        "recorded_utc": e.get("recorded_utc"),
                        "spec_sha256": e.get("spec_sha256"),
                        "provenance": e.get("provenance"),
                        "checks": e.get("checks"),
                    }
                    for e in reversed(entries)
                ]
                self._send_json({"count": len(slim), "days": slim})
                return

            if path == "/api/shadow/latest":
                if not LATEST_CSV.is_file():
                    self._send_json({"trading_day": None, "rows": []})
                    return
                df = pd.read_csv(LATEST_CSV)
                day = str(df["trading_day"].iloc[0]) if len(df) > 0 else None
                self._send_json({"trading_day": day, "rows": df.to_dict(orient="records")})
                return

            if path == "/api/audit/reconciled":
                if not RECONCILED_JSON.is_file():
                    self._send_json({"error": "reconciled_audit.json not found"}, status=404)
                    return
                self._send_json(json.loads(RECONCILED_JSON.read_text(encoding="utf-8")))
                return

            if path == "/api/audit/astra":
                if not ASTRA_MD.is_file():
                    self._send_json({"error": "ASTRA_REVIEW.md not found"}, status=404)
                    return
                self._send_json({"path": str(ASTRA_MD), "markdown": ASTRA_MD.read_text(encoding="utf-8")})
                return

            self._send_static(path)

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path != "/api/shadow/run":
                self._send_json({"error": f"unknown POST endpoint: {parsed.path}"}, status=404)
                return
            length = int(self.headers.get("Content-Length", "0") or "0")
            body = self.rfile.read(length) if length > 0 else b"{}"
            try:
                req = json.loads(body.decode("utf-8")) if body.strip() else {}
            except Exception as exc:
                self._send_json({"error": f"invalid JSON body: {exc}"}, status=400)
                return
            asof = req.get("asof") or datetime.now(SH_TZ).date().isoformat()
            # Validate YYYY-MM-DD strictly
            try:
                datetime.strptime(asof, "%Y-%m-%d")
            except ValueError:
                self._send_json({"error": f"invalid asof date: {asof!r}"}, status=400)
                return
            result = scheduler.trigger_day(asof, source="api_manual")
            self._send_json(result, status=200 if result.get("ok") else 500)

    return FactorResearchHandler


def serve(host: str, port: int, *, enable_scheduler: bool = True) -> None:
    os.environ.setdefault("TMPDIR", str(PROJECT_ROOT / "tmp"))
    ensure_manifest()
    scheduler = ShadowScheduler(enabled=enable_scheduler)
    scheduler.start()
    handler = build_handler(scheduler, RESEARCH_ROOT)
    httpd = ThreadingHTTPServer((host, port), handler)
    print(
        f"[factor-research-server] listening on http://{host}:{port} "
        f"(scheduler={'ON 08:30 CST' if enable_scheduler else 'OFF'})",
        flush=True,
    )
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        scheduler.stop()
        httpd.server_close()


def main() -> None:
    p = argparse.ArgumentParser(description="Standalone Factor Research & Forward Shadow Server")
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--port", type=int, default=int(os.environ.get("FACTOR_RESEARCH_PORT", "18788")))
    p.add_argument("--no-scheduler", action="store_true", help="Disable built-in 08:30 CST Shadow scheduler")
    args = p.parse_args()
    serve(args.host, args.port, enable_scheduler=not args.no_scheduler)


if __name__ == "__main__":
    main()
