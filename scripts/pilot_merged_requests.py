"""Pilot: put chunks of K different reports into one request, split the reply by page, reuse the normal validators.

Replays the first-pass chunk prompts of an earlier isolated pilot. Never writes the database.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from agent import agy_transport, claude_transport  # noqa: E402
from agent.agy_request_merger import merge_prompts  # noqa: E402
from agent.luna_digest_v2_batch import TIERED_MAX_PAGES, apply_model_spec_to_route  # noqa: E402
from agent.luna_digest_v2_hibor import _hibor_route  # noqa: E402
from agent.luna_digest_v2_runner import multi_page_views_schema, resolve_runner_models, run_document_v2  # noqa: E402

def make_groups(chunks, size):
    """Greedy fill; one group never holds two chunks of the same report."""
    groups = []
    for chunk in sorted(chunks, key=lambda c: hashlib.md5(c["prompt"].encode()).hexdigest()):
        for group in groups:
            if len(group) < size and chunk["sha"] not in {c["sha"] for c in group}:
                group.append(chunk)
                break
        else:
            groups.append([chunk])
    return groups


def merge(group):
    if len(group) == 1:
        return group[0]["prompt"], None
    return merge_prompts([chunk["prompt"] for chunk in group])


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("source", help="earlier pilot directory holding selection.json and <effort>/")
    ap.add_argument("out")
    ap.add_argument("--size", type=int, required=True)
    ap.add_argument("--effort", default="high")
    ap.add_argument("--source-effort", default="high")
    ap.add_argument("--backend", default="agy", choices=["agy", "claude"])
    ap.add_argument("--model", default="gemini-helium-high")
    ap.add_argument("--workers", type=int, default=32)
    ap.add_argument("--docs", type=int, default=0, help="only this many of the selected reports, spread over page bands")
    args = ap.parse_args()
    source, out = ROOT / args.source, ROOT / args.out
    rows = json.loads((source / "selection.json").read_text())
    if args.docs:
        rows = sorted(rows, key=lambda r: (r["n"], r["band"]))[:args.docs]
    wanted = {r["pdf_sha256"] for r in rows}
    out.mkdir(parents=True, exist_ok=True)
    (out / "selection.json").write_text(json.dumps(rows, ensure_ascii=False))
    label = f"k{args.size}" if args.backend == "agy" else f"{args.model}-{args.effort}-k{args.size}"
    chunks = []
    for path in sorted((source / args.source_effort).glob("*/stages/text-views-chunk-*/request.json")):
        if path.parts[-4] not in wanted:
            continue
        chunks.append({"sha": path.parts[-4], "prompt": json.loads(path.read_text())["prompt"]})
    schema = multi_page_views_schema(enforce_view_topic=True)
    module, name = ((agy_transport, "structured_agy_cli") if args.backend == "agy"
                    else (claude_transport, "structured_claude"))
    real, answers = getattr(module, name), {}

    def ask(group):
        prompt, back = merge(group)
        started, result = time.monotonic(), {"kind": "request", "reports": len(group), "chars": len(prompt)}
        try:
            for left in (2, 1, 0):  # dropped gateway connections say nothing about the model
                try:
                    payload, meta = real(prompt, schema, args.model, root=ROOT, timeout=1200, forbid_tools=True,
                                         reasoning_effort=args.effort,
                                         diagnostic_dir=str((out / "transport").relative_to(ROOT)))
                    break
                except Exception as exc:  # noqa: BLE001
                    if not left or "connection_error" not in str(exc):
                        raise
                    result["reconnects"] = result.get("reconnects", 0) + 1
                    time.sleep(20)
        except Exception as exc:  # noqa: BLE001
            for chunk in group:
                answers[chunk["prompt"]] = exc
            result["error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
        else:
            parts = [[] for _ in group]
            for page in payload["pages"]:
                if back is None:
                    parts[0].append(page)
                elif page["page_number"] in back:
                    idx, number = back[page["page_number"]]
                    parts[idx].append({**page, "page_number": number})
                else:
                    result["unknown_pages"] = result.get("unknown_pages", 0) + 1
            for chunk, pages in zip(group, parts):
                answers[chunk["prompt"]] = ({"pages": pages}, {**meta, "usage": None})
            result.update(usage=meta["usage"], views=[sum(len(p["views"]) for p in x) for x in parts])
        result["request_seconds"] = round(time.monotonic() - started, 1)
        print(json.dumps(result, ensure_ascii=False), flush=True)

    started = time.monotonic()
    with ThreadPoolExecutor(args.workers) as pool:
        list(pool.map(ask, make_groups(chunks, args.size)))
    print(json.dumps({"kind": "first_pass_done", "wall_seconds": round(time.monotonic() - started, 1)}), flush=True)

    def replay(prompt, *a, **k):
        answer = answers.get(prompt)
        if answer is None:
            return real(prompt, *a, **k)
        if isinstance(answer, Exception):
            raise answer
        return answer

    setattr(module, name, replay)
    spec = resolve_runner_models(backend=args.backend, model=args.model, extract_effort=args.effort, review_effort=args.effort)

    def digest(row):
        begun = time.monotonic()
        try:
            _, route = _hibor_route(row["page_count"], views_only=True)
            bundle = run_document_v2(
                row["pdf_path"], out / label / row["pdf_sha256"],
                **apply_model_spec_to_route(route, spec, extract_effort=args.effort), backend=spec["backend"],
                model=spec["model"], review_backend=spec["review_backend"], review_model=spec["review_model"],
                run_review=False, replay_failed_stages=False, max_pages=TIERED_MAX_PAGES, max_transport_retries=1,
                report_products=row["products"], expected_sha256=row["pdf_sha256"])
            result = {"counts": bundle["counts"], "failures": [f.get("error", "")[:200] for f in bundle["stage_failures"]]}
        except Exception as exc:  # noqa: BLE001
            result = {"error": f"{type(exc).__name__}: {str(exc)[:200]}"}
        result.update(kind="report", sha=row["pdf_sha256"], seconds=round(time.monotonic() - begun, 1))
        print(json.dumps(result, ensure_ascii=False), flush=True)

    with ThreadPoolExecutor(12) as pool:
        list(pool.map(digest, rows))


if __name__ == "__main__":
    main()
