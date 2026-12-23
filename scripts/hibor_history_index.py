"""Month-by-month index of the Hibor history run: finished by which model, partly finished, still open. Read-only."""
import argparse
from collections import Counter, defaultdict
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("PGSERVICEFILE", str(ROOT / "postgresql/pg_service.conf"))
os.environ.setdefault("PGSERVICE", "ima_reports")

from agent.luna_digest_v2_hibor import PAGE_CACHE, build_hibor_queue, fetch_hibor_candidates  # noqa: E402
from agent.luna_digest_v2_store import DigestV2Store  # noqa: E402
from agent.paths import read_json, write_json  # noqa: E402


def build_index(queue, runs):
    """`runs` maps PDF hash to {model: finished without stage failures}."""
    months = defaultdict(lambda: {"total": 0, "open": 0, "partial": 0, "done": Counter()})
    for row in queue:
        month = months[row["report_date"][:7]]
        month["total"] += 1
        models = runs.get(row["pdf_sha256"], {})
        finished = sorted(m for m, clean in models.items() if clean)
        if finished:
            month["done"][" + ".join(finished)] += 1
        else:
            month["open"] += 1
            month["partial"] += bool(models)
    return {m: {**v, "done": dict(v["done"])} for m, v in sorted(months.items())}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--year", type=int, default=2024)
    args = ap.parse_args()
    store, base = DigestV2Store(), ROOT / "data/digest_v2"
    queue, _ = build_hibor_queue(fetch_hibor_candidates(store), done=set(), page_counts=read_json(base / PAGE_CACHE),
                                 views_only=True, skip_near_duplicates=True, report_years=(args.year,))
    runs = defaultdict(dict)
    with store.session() as conn:
        for r in conn.execute("SELECT pdf_sha256, model, bool_or(coalesce((counts->>'stage_failures')::int,0)=0) AS clean "
                              "FROM ima_reports.digest_v2_runs WHERE pdf_sha256 = ANY(%s) GROUP BY 1, 2",
                              ([r["pdf_sha256"] for r in queue],)):
            runs[r["pdf_sha256"]][r["model"]] = r["clean"]
    index = build_index(queue, runs)
    write_json(base / f"hibor-history-{args.year}-index.json", index, temp_dir=ROOT / "tmp")
    for month, row in index.items():
        print(month, json.dumps(row, ensure_ascii=False))
    print("total", sum(r["total"] for r in index.values()), "open", sum(r["open"] for r in index.values()))


if __name__ == "__main__":
    main()
