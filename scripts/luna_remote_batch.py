"""Extract views from a list of PDFs on a machine without the database (bundles only).

    python scripts/luna_remote_batch.py rows.json --workers 32 [--backend rust_http] [--work-dir data/digest_v2]

rows.json: [{"pdf_sha256", "pdf_path", "page_count", "products", ...}] as chosen by the machine that owns
the queue. Finished stages are reused, so running it again only continues. The database owner fetches
the job directories and imports them (``scripts/luna_remote.py``).
"""

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent.luna_digest_v2_hibor import STOP, TEXT_VIEWS_VERSION, drain, install_stop_handlers  # noqa: E402
from agent.luna_digest_v2_runner import resolve_runner_models  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("rows", type=Path)
    parser.add_argument("--workers", type=int, default=32)
    parser.add_argument("--backend", default="rust_http", choices=["rust_http", "codex"])
    parser.add_argument("--model", default="gpt-6-luna")
    parser.add_argument("--effort", default="high")
    parser.add_argument("--work-dir", default="data/digest_v2")
    parser.add_argument("--name", default="luna-remote")
    opt = parser.parse_args()
    install_stop_handlers()
    rows = [{"runner_version": TEXT_VIEWS_VERSION, **row} for row in json.loads(opt.rows.read_text())]
    spec = resolve_runner_models(backend=opt.backend, model=opt.model, extract_effort=opt.effort)
    result = drain(rows, summary={"selected_count": len(rows), "pending": len(rows), "workers": opt.workers, "model": spec["bundle_model"]},
                   base=ROOT / opt.work_dir, workers=opt.workers, model_spec=spec, store=None, import_db=False,
                   refresh_exports=False, status_name=f"{opt.name}-status.json",
                   events_name=f"{opt.name}-events.jsonl", rounds_name=f"{opt.name}-rounds.json",
                   stop_event=STOP, views_only=True, extract_effort=opt.effort, stop_on_quota_exhausted=True)
    print(json.dumps({k: v for k, v in result.items() if k not in ("recent", "errors")}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
