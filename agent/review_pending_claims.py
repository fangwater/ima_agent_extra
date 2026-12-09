"""Review a pinned worklist against source PDFs, with repeatable per-run checkpoints."""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
import csv
import hashlib
import io
import json
from pathlib import Path

from .claim_review import VERSION, review_document
from .luna_digest_v2_contract import VIEW_GUARD_V10
from .luna_digest_v2_router import REPORT_EDITION_VERSION
from .luna_digest_v2_store import DigestV2Store, compute_run_id
from .page_field_evidence import CLAIM_REVIEW_VERSIONS, CURRENT_VERSION, V2_VERSION, V5_VERSION, V6_VERSION, V7_VERSION, V8_VERSION, V9_VERSION, V10_VERSION, VERSION as V1_VERSION
from .paths import local_path, read_json, relative, sha256, write_bytes_atomic, write_json
from .recover_pending_views import _route_for


def project_parent(path, parent_run, products, *, audit=False, version=VERSION):
    path = local_path(path)
    parent = read_json(path)
    if (compute_run_id(parent) != parent_run or not parent["admission_mode"].endswith("_no_review")
            or parent.get("report_edition_version") != REPORT_EDITION_VERSION
            or parent.get("view_guard_version") != VIEW_GUARD_V10):
        raise ValueError("Unsupported parent identity, admission mode or edition")
    if version not in CLAIM_REVIEW_VERSIONS:
        raise ValueError("Unknown claim review version")
    at_version = parent.get("page_field_version") == version
    if at_version and not audit:
        return None, []
    allowed = (None, V1_VERSION, V2_VERSION, *CLAIM_REVIEW_VERSIONS[:CLAIM_REVIEW_VERSIONS.index(version)])
    if not at_version and parent.get("page_field_version") not in allowed:
        raise ValueError("Unsupported parent field version")
    sha = parent["pdf_sha256"]
    pdf = local_path(parent["pdf_path"])
    if sha256(pdf) != sha:
        raise ValueError("Source PDF checksum differs")
    route_path = _route_for(path, parent)
    route_hash = sha256(route_path)
    prior = parent.get("page_field_projection")
    if prior and route_hash != prior["route_sha256"]:
        raise ValueError("Route checksum differs from published parent")
    route = read_json(route_path)
    if route["page_count"] != parent["page_count"]:
        raise ValueError("Route page count differs")
    options = dict(report_products=products, view_guard_version=parent["view_guard_version"],
                   view_repair_version=parent["view_repair_version"])
    facts, views = parent["facts"], parent["views"]
    earlier_exclusions, earlier_duplicates, earlier_audits = [], [], {}
    if version in (V5_VERSION, V6_VERSION, V7_VERSION, V8_VERSION, V9_VERSION, V10_VERSION):
        parent_version = parent.get("page_field_version")
        start = CLAIM_REVIEW_VERSIONS.index(parent_version) + 1 if parent_version in CLAIM_REVIEW_VERSIONS else 0
        prior_rules = CLAIM_REVIEW_VERSIONS[start:CLAIM_REVIEW_VERSIONS.index(version)]
        for prior_rule in prior_rules:
            kwargs = dict(pdf=pdf, admitted=True, cross=prior_rule == VERSION, version=prior_rule)
            prior_review = review_document(facts, views, route, sha, options, **kwargs)
            if prior_review["facts"] == facts and prior_review["views"] == views:
                continue
            if audit:
                prior_review = review_document(facts, views, route, sha, options, audit=True, **kwargs)
                earlier_audits.update({n["item_id"]: n for n in prior_review["audit"] if n["outcome"] != "unresolved"})
            facts, views = prior_review["facts"], prior_review["views"]
            earlier_exclusions.extend(prior_review["exclusions"])
            earlier_duplicates.extend(prior_review.get("duplicates", []))
    reviewed = review_document(facts, views, route, sha, options,
                               pdf=pdf, admitted=True, audit=audit, cross=version == VERSION, version=version)
    if earlier_duplicates:
        reviewed["duplicates"] = earlier_duplicates + reviewed.get("duplicates", [])
    reviewed["exclusions"] = earlier_exclusions + reviewed["exclusions"]
    audits = [*earlier_audits.values(), *reviewed["audit"]]
    for note in audits:
        note.update(parent_run=parent_run, pdf_sha256=sha, route_path=relative(route_path),
                    route_sha256=route_hash)
    if all(reviewed[k] == parent[k] for k in ("facts", "views")):
        return None, audits
    if at_version:
        raise ValueError("Rechecking the same version changed an archived claim")
    parent_hash = sha256(path)
    meta = {"parent_run": parent_run, "parent_bundle": relative(path), "parent_sha256": parent_hash,
            "route_sha256": route_hash, "products": products}
    result = {**parent, "page_field_version": version, "page_field_projection": meta,
              "version": parent["version"] + "+page-field-projection-" + version.rsplit("-", 1)[1] + "." + parent_hash[:16],
              "counts": dict(parent["counts"]),
              "source_exclusions": [*parent.get("source_exclusions", []), *reviewed["exclusions"]]}
    resolved = {e["item"]["item_id"] for e in reviewed["exclusions"]}
    if reviewed.get("duplicates"):
        result["duplicate_facts"] = [*parent.get("duplicate_facts", []), *reviewed["duplicates"]]
        resolved.update(d["item"]["item_id"] for d in reviewed["duplicates"])
    for kind, field in (("facts", "fact_ids"), ("views", "item_ids")):
        before = {i["item_id"]: i for i in parent[kind]}
        result[kind] = reviewed[kind]
        meta[field] = sorted(i["item_id"] for i in reviewed[kind] if before[i["item_id"]] != i)
        resolved.update(meta[field])
        result["counts"][kind + "_total"] = len(reviewed[kind])
        result["counts"][kind + "_code_validated"] = sum(
            i["review_status"] == "code_validated" for i in reviewed[kind]
        )
    result["repair_needed"] = [i for i in parent["repair_needed"] if i["item_id"] not in resolved]
    result["counts"]["repair_needed"] = len(result["repair_needed"])
    result["usage"] = {k: 0 for k, v in parent["usage"].items() if type(v) is int}
    result["usage"]["source_extraction_usage"] = parent["usage"]
    return result, audits


def _review_run(job):
    row, wanted, directory, input_hash, rule_hash, dry_run, version = job
    path = local_path(row["bundle_path"])
    parent_run = row["run_id"]
    checkpoint = directory / "checks" / (parent_run + ".json")
    source_hash = sha256(path)
    if checkpoint.is_file():
        receipt = read_json(checkpoint)
        if (receipt.get("worklist_hash") != input_hash or receipt.get("rule_hash") != rule_hash
                or receipt["source_hash"] != source_hash or receipt["products"] != row["products"]):
            raise ValueError("Checkpoint inputs changed. Choose a new directory.")
        claimed = receipt["audits"]
        if len(claimed) != len(wanted) or {i["item_id"] for i in claimed} != set(wanted):
            raise ValueError("Checkpoint claim set differs from the worklist")
        parent = read_json(path)
        route = _route_for(path, parent)
        route_hash = sha256(route)
        if sha256(local_path(parent["pdf_path"])) != parent["pdf_sha256"] or any(
            n["route_sha256"] != route_hash for n in claimed
        ):
            raise ValueError("Archived source changed since checkpoint")
        entry = receipt["entry"]
        if entry:
            target = local_path(entry["path"])
            if sha256(target) != entry["sha256"] or compute_run_id(read_json(target)) != entry["run_id"]:
                raise ValueError("Checkpoint successor differs")
            if dry_run:
                state = DigestV2Store().import_bundle(target, dry_run=True)
                if state.get("projection_status") not in (None, "already_published"):
                    raise ValueError(f"Checkpoint no longer publishable: {state}")
        return entry, Counter(n["outcome"] for n in claimed)
    bundle, audits = project_parent(path, parent_run, row["products"] or [], audit=True, version=version)
    if {n["item_id"] for n in audits} != set(wanted) or len(audits) != len(wanted):
        raise ValueError(f"Worklist differs from archived pending items for {parent_run}")
    entry = None
    if bundle:
        run = compute_run_id(bundle)
        target = directory / run / "bundle.json"
        if target.exists() and read_json(target) != bundle:
            raise ValueError("Different proposal already exists in output directory")
        if not target.exists():
            write_json(target, bundle)
        if dry_run:
            state = DigestV2Store().import_bundle(target, dry_run=True)
            if state.get("projection_status") not in (None, "already_published"):
                raise ValueError(f"Parent changed during preview: {state}")
        entry = {"path": relative(target), "sha256": sha256(target), "run_id": run}
    for note in audits:
        note["result_run"] = entry["run_id"] if entry else parent_run
    receipt = {"run_id": parent_run, "source_hash": source_hash, "worklist_hash": input_hash,
               "audits": audits, "entry": entry, "products": row["products"], "rule_hash": rule_hash}
    if checkpoint.exists() and read_json(checkpoint) != receipt:
        raise ValueError("Existing checkpoint differs. Choose a new output directory for changed rules.")
    write_json(checkpoint, receipt)
    return entry, Counter(n["outcome"] for n in audits)


def export_item_audits(work, directory):
    rows = {(r["最新运行"], r["条目ID"]): r for r in work}
    labels = {"repaired": "程序通过", "excluded": "排除非观点", "duplicate": "合并重复事实", "unresolved": "仍待核"}
    output = io.StringIO(newline="")
    table = csv.writer(output)
    header = ["报告", "PDF SHA-256", "父运行", "结果运行", "类型", "条目ID", "原页", "处理结果", "首要处理项",
              "待核问题", "原诊断", "程序尝试及阻塞", "原陈述", "原引文", "物理原文匹配页与次数", "新证据页", "证据类型",
              "新证据或原绑定上下文", "原字段", "逐项审计文件", "分段定位用途", "物理页引文及坐标",
              "字段依据", "区间边界"]
    table.writerow(header)
    pending = io.StringIO(newline="")
    remaining = csv.writer(pending)
    remaining.writerow(header)
    for source in sorted((directory / "checks").glob("*.json")):
        for note in read_json(source)["audits"]:
            item = rows[note["parent_run"], note["item_id"]]
            fields = note["original_fields"]
            located = note.get("cross_page_location")
            evidence = note.get("new_evidence") or located or note.get("original_evidence") or {}
            spans = evidence.get("page_spans")
            proofs = [step["source_proof"] for step in note["steps"] if step.get("source_proof")]
            intervals = [proof["interval"] for proof in proofs if proof.get("interval")]
            steps = [s.get("blocked") or s.get("rule") or s.get("code") for s in note["steps"]]
            data = [item["报告"], note["pdf_sha256"], note["parent_run"], note["result_run"], item["类型"],
                    note["item_id"], note["page"], labels[note["outcome"]], item["首要处理项"],
                    item["处理方法"] if note["outcome"] == "unresolved" else "", " / ".join(note["diagnostics"]),
                    " / ".join(s for s in steps if s), fields["statement"], fields["quote"],
                    " / ".join(f"p{h['page']} × {h['count']}" for h in note.get("physical_pdf_exact_hits", [])),
                    evidence.get("page_number"), evidence.get("source_kind"), evidence.get("matched_text"),
                    json.dumps(fields, ensure_ascii=False), relative(source),
                    "仅定位，字段仍待核" if located else "准入证据" if spans and note["outcome"] == "repaired" else "",
                    json.dumps(spans, ensure_ascii=False) if spans else "",
                    json.dumps(proofs, ensure_ascii=False) if proofs else "",
                    json.dumps(intervals, ensure_ascii=False) if intervals else ""]
            table.writerow(data)
            if note["outcome"] == "unresolved":
                remaining.writerow(data)
    write_bytes_atomic(directory / "all-items.csv", output.getvalue().encode("utf-8-sig"))
    write_bytes_atomic(directory / "pending.csv", pending.getvalue().encode("utf-8-sig"))


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("parents", type=Path)
    cli.add_argument("worklist", type=Path)
    cli.add_argument("directory", type=Path)
    cli.add_argument("--rule-version", choices=CLAIM_REVIEW_VERSIONS, default=CURRENT_VERSION)
    cli.add_argument("--workers", type=int, default=4)
    cli.add_argument("--dry-run-import", action="store_true", help="Replay proposals through the production importer")
    args = cli.parse_args()
    directory = local_path(args.directory, must_exist=False)
    worklist = local_path(args.worklist)
    with worklist.open(encoding="utf-8-sig") as file:
        work = list(csv.DictReader(file))
    selected = defaultdict(list)
    for row in work:
        selected[row["最新运行"]].append(row["条目ID"])
    parents = read_json(local_path(args.parents))
    if set(selected) != {p["run_id"] for p in parents} or len(selected) != len(parents):
        raise ValueError("Parent manifest differs from worklist")
    input_hash = sha256(worklist)
    package = Path(__file__).parent
    digest = hashlib.sha256()
    digest.update(args.rule_version.encode())
    for source in sorted(package.glob("*.py")):
        if not source.name.startswith("test_"):
            digest.update(source.name.encode())
            digest.update(bytes.fromhex(sha256(source)))
    jobs = [(p, selected[p["run_id"]], directory, input_hash, digest.hexdigest(), args.dry_run_import, args.rule_version) for p in parents]
    manifest, outcomes = [], Counter()
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        for entry, counts in pool.map(_review_run, jobs):
            if entry:
                manifest.append(entry)
            outcomes.update(counts)
    write_json(directory / ("preview.json" if args.dry_run_import else "candidates.json"), manifest)
    summary = dict(parents=len(parents), items=len(work), changed_reports=len(manifest),
                   outcomes=dict(outcomes), worklist_hash=input_hash, importer_checked=args.dry_run_import)
    write_json(directory / "summary.json", summary)
    export_item_audits(work, directory)
    print(summary)


if __name__ == "__main__":
    main()
