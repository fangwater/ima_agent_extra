"""Build and replay supplemental fact evidence without changing admission or review."""

from collections import defaultdict
from copy import deepcopy
from decimal import Decimal, InvalidOperation
import argparse
import hashlib
import json
import os
import tempfile

from .cached_view_evidence import load_cached_view_pages
from .historical_admitted_fact_geometry import VERSION as RULE_VERSION, audit
from .luna_digest_v2_contract import page_extraction_schema
from .luna_digest_v2_store import compute_run_id
from .paths import ROOT, local_path, read_json, relative, sha256
from .recover_pending_views import _route_for

VERSION = "admitted-fact-geometry-sidecar-v1"
_ADMITTED = {"code_validated", "verified"}
_FIELDS = tuple(page_extraction_schema()["properties"]["facts"]["items"]["required"])
_ORIGINAL = ("page_number", "review_status", "review_reason", "diagnostics", "evidence", *_FIELDS)
_RULE_FILES = (
    "admitted_fact_geometry_sidecar.py", "historical_admitted_fact_geometry.py",
    "cached_view_evidence.py", "luna_digest_v2_router.py", "luna_digest_v2_reproject.py",
    "luna_digest_v2_contract.py", "luna_digest_v2_store.py", "recover_pending_views.py",
)


def _bytes(value):
    return (json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, indent=2) + "\n").encode()


def _hash(value):
    return hashlib.sha256(_bytes(value)).hexdigest()


def _dependencies():
    import pymupdf

    return {
        "geometry_rule_version": RULE_VERSION,
        "pymupdf_version": pymupdf.VersionBind,
        "code_sha256": {name: sha256(ROOT / "agent" / name) for name in _RULE_FILES},
    }


def _identity(row):
    return row["run_id"], row["pdf_sha256"], row["item_id"]


def _same_claim(current, original):
    if any(key not in current or key not in original for key in _ORIGINAL):
        return False
    for key in _ORIGINAL:
        left, right = current[key], original[key]
        if key == "asof":
            left = left.isoformat() if hasattr(left, "isoformat") else left
        if key == "value" and left is not None and right is not None:
            try:
                if Decimal(str(left)) == Decimal(str(right)):
                    continue
            except InvalidOperation:
                pass
        if left != right:
            return False
    return True


def _correction(parent_fact, decision, page):
    if parent_fact["review_status"] not in _ADMITTED or parent_fact["diagnostics"] or parent_fact["evidence"].get("bboxes"):
        raise ValueError("Supplement requires an admitted claim with original geometry missing")
    if decision["outcome"] != "geometry_reproducible":
        raise ValueError("Supplement requires a fully reproducible audit decision")
    return {
        "item_id": parent_fact["item_id"],
        "original_claim_sha256": _hash(parent_fact),
        "original_review": {
            **{key: deepcopy(value) for key, value in parent_fact.items() if key.startswith("review_")},
            "evidence_sha256": _hash(parent_fact["evidence"]),
            "scope": "original_claim_and_original_evidence",
        },
        "supplement": {
            "status": "deterministic_geometry_reproduced",
            "review_status": "not_independently_reviewed",
            "inherits_original_review": False,
            "rule_version": RULE_VERSION,
            "source_page": deepcopy(page["cached_source"]),
            "proof": deepcopy(decision),
        },
    }


def _load_parent(source):
    parent_path = local_path(source["bundle_path"])
    if sha256(parent_path) != source["bundle_sha256"]:
        raise ValueError("Supplement parent bundle checksum differs")
    parent = read_json(parent_path)
    if parent["pdf_sha256"] != source["pdf_sha256"] or compute_run_id(parent) != source["run_id"]:
        raise ValueError("Supplement parent PDF or run identity differs")
    pdf_path = local_path(parent["pdf_path"])
    if sha256(pdf_path) != source["pdf_sha256"]:
        raise ValueError("Supplement original PDF checksum differs")
    route_path = _route_for(parent_path, parent)
    if relative(route_path) != source["route_path"] or sha256(route_path) != source["route_sha256"]:
        raise ValueError("Supplement route differs from its archive")
    return parent, pdf_path, route_path


def _replay(source, proposed, *, verify):
    import pymupdf

    parent, pdf_path, route_path = _load_parent(source)
    archives = {fact["item_id"]: fact for fact in parent["facts"]}
    if len(archives) != len(parent["facts"]):
        raise ValueError("Supplement parent repeats a fact")
    item_ids = [entry["item_id"] for entry in proposed]
    if not item_ids or len(item_ids) != len(set(item_ids)) or not set(item_ids) <= archives.keys():
        raise ValueError("Supplement item identities are missing, foreign, or duplicate")
    pins = {}
    for entry in proposed:
        fact = archives[entry["item_id"]]
        pin = entry["supplement"]["source_page"] if verify else entry["source_page"]
        key = str(fact["page_number"])
        if key in pins and pins[key] != pin:
            raise ValueError("Supplement pins conflict for a physical page")
        pins[key] = pin
    pages = load_cached_view_pages(
        route_path, source["pdf_sha256"], page_numbers={int(key) for key in pins}, pinned_sources=pins,
        include_table_geometry=True, include_ocr_confidence=True,
    )
    reproduced = []
    with pymupdf.open(pdf_path) as pdf:
        if len(pdf) != parent["page_count"]:
            raise ValueError("Supplement page count differs from its archive")
        for entry in sorted(proposed, key=lambda item: item["item_id"]):
            fact = archives[entry["item_id"]]
            number = fact["page_number"]
            if number not in pages or not 1 <= number <= len(pdf):
                raise ValueError("Supplement page is absent from the pinned source")
            result = _correction(fact, audit(fact, pages[number], pdf[number - 1]), pages[number])
            if verify:
                differs = result != entry
            else:
                differs = result["supplement"]["proof"] != entry["audit_proof"]
            if differs:
                raise ValueError("Supplement differs from the reproducible original-page proof")
            reproduced.append((result, fact))
    return reproduced


def _child(source, proposed):
    replayed = _replay(source, proposed, verify=False)
    return {
        "sidecar_version": VERSION,
        "scope": "supplemental_geometry_only",
        "production_admission": False,
        "parent": source,
        "corrections": [result for result, _ in replayed],
    }


def _publish_once(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent) as temporary:
        temporary.write(content)
        temporary.flush()
        os.fsync(temporary.fileno())
        try:
            os.link(temporary.name, path)
        except FileExistsError:
            if path.read_bytes() != content:
                raise ValueError(f"An existing supplement differs: {path.name}")


def _audit_members(rows):
    members = {}
    for row in rows:
        if row.get("rule_version") != RULE_VERSION:
            raise ValueError("Audit contains an unsupported rule version")
        if row["decision"]["outcome"] == "geometry_reproducible":
            key = _identity(row["original"])
            if key in members:
                raise ValueError("Audit repeats a reproducible claim")
            members[key] = row
    if not members:
        raise ValueError("Audit contains no reproducible geometry")
    return members


def build_collection(audit_path, directory):
    """Build immutable per-run children and a checksum-addressed local index."""
    audit_path = local_path(audit_path)
    directory = local_path(directory, must_exist=False)
    audit_bytes = audit_path.read_bytes()
    groups = defaultdict(list)
    for identity, row in _audit_members(json.loads(audit_bytes)).items():
        groups[identity[0]].append(row)
    children = []
    for run_id, group in sorted(groups.items()):
        first = group[0]["source"]
        source = {key: first[key] for key in ("pdf_sha256", "bundle_path", "bundle_sha256", "route_path", "route_sha256")}
        source["run_id"] = run_id
        parent, _, _ = _load_parent(source)
        facts = {fact["item_id"]: fact for fact in parent["facts"]}
        proposed = []
        for row in group:
            original = row["original"]
            if any(source[key] != row["source"].get(key) for key in source.keys() - {"run_id"}):
                raise ValueError("Audit parent sources conflict within one child")
            if _identity(original)[:2] != (run_id, source["pdf_sha256"]) or not _same_claim(original, facts[original["item_id"]]):
                raise ValueError("Audit fact differs from original admitted claim")
            proposed.append({
                "item_id": original["item_id"], "source_page": row["source"]["source_page"], "audit_proof": row["decision"],
            })
        content = _bytes(_child(source, proposed))
        digest = hashlib.sha256(content).hexdigest()
        path = directory / f"{run_id}.{digest[:16]}.geometry.json"
        _publish_once(path, content)
        children.append({"run_id": run_id, "pdf_sha256": source["pdf_sha256"],
                         "path": path.name, "sha256": digest,
                         "item_ids": sorted(row["item_id"] for row in proposed)})
    index = {
        "sidecar_version": VERSION,
        "scope": "supplemental_geometry_only",
        "production_admission": False,
        "dependencies": _dependencies(),
        "source_audit": {"path": relative(audit_path), "sha256": hashlib.sha256(audit_bytes).hexdigest()},
        "children": children,
    }
    path = directory / "index.json"
    content = _bytes(index)
    _publish_once(path, content)
    return path, hashlib.sha256(content).hexdigest()


class GeometrySupplements:
    """Lookup a verified sidecar against the exact original or current fact row."""

    def __init__(self, path, *, expected_sha256):
        path = local_path(path)
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != expected_sha256:
            raise ValueError("Supplement index checksum differs")
        index = json.loads(raw)
        if index["sidecar_version"] != VERSION or index["scope"] != "supplemental_geometry_only" or (
            index["production_admission"] is not False or index["dependencies"] != _dependencies()
        ):
            raise ValueError("Supplement index version, scope, or replay dependencies differ")
        source = index["source_audit"]
        audit_bytes = local_path(source["path"]).read_bytes()
        if hashlib.sha256(audit_bytes).hexdigest() != source["sha256"]:
            raise ValueError("Supplement audit checksum differs")
        members = _audit_members(json.loads(audit_bytes))
        self._lookup = {}
        seen = set()
        for ref in index["children"]:
            if ref["run_id"] in seen:
                raise ValueError("Supplement index repeats a run")
            seen.add(ref["run_id"])
            child_path = local_path(ref["path"], root=path.parent)
            contents = child_path.read_bytes()
            if hashlib.sha256(contents).hexdigest() != ref["sha256"]:
                raise ValueError("Supplement child checksum differs")
            child = json.loads(contents)
            parent = child["parent"]
            if (
                child["sidecar_version"] != VERSION or child["scope"] != "supplemental_geometry_only"
                or child["production_admission"] is not False or parent["run_id"] != ref["run_id"]
                or parent["pdf_sha256"] != ref["pdf_sha256"]
                or sorted(item["item_id"] for item in child["corrections"]) != ref["item_ids"]
            ):
                raise ValueError("Supplement child identity or item set differs")
            for result, fact in _replay(parent, child["corrections"], verify=True):
                identity = (parent["run_id"], parent["pdf_sha256"], result["item_id"])
                entry = members.get(identity)
                if not entry or not _same_claim(entry["original"], fact) or (
                    entry["decision"] != result["supplement"]["proof"]
                    or entry["source"]["source_page"] != result["supplement"]["source_page"]
                ):
                    raise ValueError("Supplement differs from its pinned audited claim")
                self._lookup[identity] = result, fact
        if self._lookup.keys() != members.keys():
            raise ValueError("Supplement index omits audited reproducible claims")

    def __len__(self):
        return len(self._lookup)

    def items(self):
        """Iterate copies of historical supplements keyed by run, PDF and item."""
        return [(identity, deepcopy(result)) for identity, (result, _) in sorted(self._lookup.items())]

    def for_fact(self, fact):
        """Return only a supplement bound to this exact admitted row and review layer."""
        found = self._lookup.get(_identity(fact))
        if not found:
            return None
        result, archived = found
        if not _same_claim(fact, archived):
            raise ValueError("Queried fact differs from the supplement's original admitted claim")
        return deepcopy(result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="operation", required=True)
    build = commands.add_parser("build", help="build from a local audited replay")
    build.add_argument("audit")
    build.add_argument("directory")
    verify = commands.add_parser("verify", help="verify every persisted item against its original source")
    verify.add_argument("index")
    verify.add_argument("sha256")
    args = parser.parse_args()
    if args.operation == "build":
        path, digest = build_collection(args.audit, args.directory)
        print(json.dumps({"index": relative(path), "sha256": digest}))
    else:
        supplements = GeometrySupplements(args.index, expected_sha256=args.sha256)
        print(json.dumps({"verified_supplements": len(supplements), "production_admission": False}))


if __name__ == "__main__":
    main()
