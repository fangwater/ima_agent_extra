"""Digest the Hibor history on a remote machine; this machine only owns the queue and the database.

    python scripts/luna_remote.py --years 2024 --lanes 4 --batch 200 --workers 24 [--max-docs N]

Each lane repeats: choose reports nobody has finished, copy their PDFs to the remote working folder, run
``scripts/luna_remote_batch.py`` there, fetch the results, import them, delete the remote copies of that
batch. Oldest reports first, so it meets the Gemini run coming from December. No model is called here.
Stops when the queue is empty, on SIGTERM, when the remote quota is used up, or when a batch saves nothing.
"""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent import luna_digest_v2_hibor as hibor  # noqa: E402
from agent.digest_sha_lock import try_sha_lock  # noqa: E402
from agent.luna_digest_v2_batch import document_job_dir  # noqa: E402
from agent.luna_digest_v2_runner import TEXT_VIEWS_VERSION, resolve_runner_models  # noqa: E402
from agent.luna_digest_v2_store import DigestV2Store  # noqa: E402
from agent.paths import write_json  # noqa: E402

BASE = "data/digest_v2"
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ServerAliveInterval=30", "-o", "ServerAliveCountMax=10"]
STATUS = ROOT / BASE / "luna-remote-status.json"


def batches(queue, size):
    return [queue[i:i + size] for i in range(0, len(queue), size)]


def usable(bundle):
    """The rule of the local runner: a failed stage is only acceptable beside admitted views."""
    counts = bundle["counts"]
    return not bundle["stage_failures"] or bool(counts.get("facts_code_validated", 0) + counts.get("views_code_validated", 0))


class Remote:
    def __init__(self, host, root):
        self.host, self.root = host, root.rstrip("/")

    def run(self, command, check=True):
        return subprocess.run([*SSH, self.host, f"cd {shlex.quote(self.root)} && . ./env.sh && {command}"],
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, check=check)

    def copy(self, paths, *, fetch=False):
        here, there = f"{ROOT}/", f"{self.host}:{self.root}/"
        for attempt in range(3):
            done = subprocess.run(["rsync", "-a", "-r", "--files-from=-", "-e", " ".join(SSH),
                                   *((there, here) if fetch else (here, there))],
                                  input="\n".join(paths) + "\n", text=True, capture_output=True)
            if done.returncode == 0:
                return
            time.sleep(20 * (attempt + 1))
        raise RuntimeError(f"rsync failed: {done.stderr[-300:]}")

    def remove(self, paths):
        """Delete exactly the copies this program sent or fetched."""
        assert all(p and not p.startswith("/") and ".." not in p.split("/") and p.count("/") >= 1 for p in paths)
        subprocess.run([*SSH, self.host, f"cd {shlex.quote(self.root)} && xargs -0 rm -rf --"],
                       input="\0".join(paths), text=True, check=True, capture_output=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="agent_dev")
    parser.add_argument("--remote-root", default="/mnt/Data/fanghaizhou/ima_luna")
    parser.add_argument("--years", type=int, nargs="+", default=[2024])
    parser.add_argument("--lanes", type=int, default=4)
    parser.add_argument("--batch", type=int, default=200)
    parser.add_argument("--workers", type=int, default=24, help="reports at a time per lane")
    parser.add_argument("--effort", default="xhigh", choices=["high", "xhigh"])
    parser.add_argument("--max-docs", type=int, default=0)
    parser.add_argument("--start-offset", type=int, default=0, help="leave the oldest N reports to another run")
    opt = parser.parse_args()
    remote, stop, lock = Remote(opt.host, opt.remote_root), threading.Event(), threading.Lock()
    hibor.install_stop_handlers(stop)
    with (ROOT / "tmp/luna-remote.lock").open("a") as only:
        fcntl.flock(only, fcntl.LOCK_EX | fcntl.LOCK_NB)
        spec = resolve_runner_models(backend="rust_http", model="gpt-6-luna", extract_effort=opt.effort)
        store = DigestV2Store()
        done = store.existing_shas(model=None, exclude_stage_failures=True)
        candidates = hibor.fetch_hibor_candidates(store)
        pages = hibor.inspect_page_counts_parallel(
            [r for r in candidates if r["in_scope"] and r["pdf_sha256"] not in done
             and str(r["report_date"] or "")[:4] in map(str, opt.years)], ROOT / BASE / hibor.PAGE_CACHE,
            workers=8, persist=False)
        queue, _ = hibor.build_hibor_queue(candidates, done=done, page_counts=pages, views_only=True,
                                           skip_near_duplicates=True, report_years=tuple(opt.years), oldest_first=True)
        queue = queue[opt.start_offset:][:opt.max_docs or None]
        work = list(enumerate(batches(queue, opt.batch)))
        totals, started, problems = Counter(), time.monotonic(), []
        print("queue", len(queue), "batches", len(work), flush=True)

        def report(state):
            hours = (time.monotonic() - started) / 3600
            write_json(STATUS, {"state": state, "queue": len(queue), "model": spec["bundle_model"], "effort": opt.effort,
                                **totals, "remaining": len(queue) - totals["seen"],
                                "imported_per_hour": round(totals["imported"] / max(hours, 1e-9)),
                                "problems": problems[-20:], "updated_at": datetime.now(timezone.utc).isoformat()},
                       temp_dir=ROOT / "tmp")

        def handle(job):
            number, rows = job
            if stop.is_set():
                return
            rows = [r for r in rows if not hibor._done_now(store, r["pdf_sha256"], None)]
            count, name, began = Counter(), f"batch-{os.getpid()}-{number}", time.monotonic()
            jobs = {r["pdf_sha256"]: str(document_job_dir(ROOT / BASE, TEXT_VIEWS_VERSION, spec, r["pdf_sha256"], resume_previous=False)
                                         .relative_to(ROOT)) for r in rows}
            if rows:
                listing = ROOT / "tmp" / f"{name}.json"
                listing.write_text(json.dumps([{k: r.get(k) for k in ("pdf_sha256", "pdf_path", "page_count", "products",
                                                                     "available_at", "near_duplicate")} for r in rows],
                                              ensure_ascii=False, default=str))
                remote.copy([f"tmp/{name}.json", *(r["pdf_path"] for r in rows)])
                # After a lost connection the lock waits for the first run; finished stages are then reused.
                command = (f"flock run/{name}.lock .venv-agent/bin/python scripts/luna_remote_batch.py tmp/{name}.json "
                           f"--workers {opt.workers} --effort {opt.effort} --work-dir {BASE} --name {name} "
                           f">logs/{name}.log 2>&1")
                for _ in range(3):
                    code = remote.run(command, check=False).returncode
                    if code != 255:
                        break
                    time.sleep(30)
                state = json.loads(remote.run(f"cat {BASE}/{name}-status.json").stdout)
                if state["state"].startswith("stopped"):
                    problems.append({"batch": number, "state": state["state"], "errors": state["error_kinds"]})
                    stop.set()
                present = set(remote.run("ls -d " + " ".join(f"{d}/bundle.json" for d in jobs.values()) + " 2>/dev/null",
                                         check=False).stdout.split())
                ready = [s for s, d in jobs.items() if f"{d}/bundle.json" in present]
                kept = remote.run("ls -d " + " ".join(f"artifacts/{s}" for s in ready) + " 2>/dev/null",
                                  check=False).stdout.split() if ready else []
                if ready:
                    remote.copy([*(jobs[s] for s in ready), *kept], fetch=True)
                for sha in ready:
                    path = ROOT / jobs[sha] / "bundle.json"
                    try:
                        with try_sha_lock(sha) as held:
                            if not held or hibor._done_now(store, sha, None):
                                count["done_elsewhere"] += 1
                            elif usable(bundle := json.loads(path.read_text())):
                                store.import_bundle(path, defer_scale_sync=True)
                                count["imported"] += 1
                                count["with_failed_stage"] += bool(bundle["stage_failures"])
                                count["views"] += bundle["counts"].get("views_code_validated", 0)
                                for key in ("input_tokens", "cached_input_tokens", "output_tokens"):
                                    count[key] += bundle["usage"].get(key, 0)
                            else:
                                count["failed"] += 1
                    except Exception as exc:  # noqa: BLE001 - the report stays open for a later run
                        count["failed"] += 1
                        problems.append({"batch": number, "pdf_sha256": sha, "error": f"{type(exc).__name__}: {str(exc)[:160]}"})
                count["failed"] += len(rows) - len(ready)
                if not count["imported"] and not count["done_elsewhere"]:
                    problems.append({"batch": number, "state": "batch saved nothing"})
                    stop.set()
                if not state["state"].startswith("stopped"):
                    remote.remove([f"tmp/{name}.json", *(r["pdf_path"] for r in rows), *jobs.values(),
                                   *(f"artifacts/{s}" for s in jobs)])
                listing.unlink()
            with lock:
                totals.update(count)
                totals["seen"] += len(job[1])
                report("stopping" if stop.is_set() else "running")
            print("batch", number, dict(count), round(time.monotonic() - began), "s", flush=True)

        def guarded(job):
            try:
                handle(job)
            except Exception as exc:  # noqa: BLE001 - a broken link or full disk must not eat the queue
                problems.append({"batch": job[0], "error": f"{type(exc).__name__}: {str(exc)[:200]}"})
                stop.set()

        report("running")
        with ThreadPoolExecutor(opt.lanes) as pool:
            list(pool.map(guarded, work))
        report("stopped" if stop.is_set() else "finished")
        print(STATUS.read_text())


if __name__ == "__main__":
    main()
