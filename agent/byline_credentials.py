"""Independent, read-only corroboration of printed analyst F/Z credentials."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

from .paths import ROOT, local_path, write_json
from .report_byline import BYLINE_VERSION, native_cache_version, parse_explicit_dual_credentials
from .ocr_byline import OCR_VERSION
from .ocr_single_credential_byline import VERSION as SCANNED_SINGLE_S_VERSION

INDEX_VERSION = "byline-credentials-v1"
GATE_POLICY_VERSION = "credential-gate-v2"
DEFAULT_INDEX = ROOT / "config/byline_credentials_v1.json"
_SHA = re.compile(r"[a-f0-9]{64}\Z")
_F = re.compile(r"F[0-9]{6,9}\Z")
_Z = re.compile(r"Z[0-9]{6,9}\Z")


def _pair(name, codes):
    if not isinstance(name, str) or not re.fullmatch(r"[\u4e00-\u9fff]{2,4}", name):
        return None
    if not isinstance(codes, (list, tuple)) or len(codes) != 2:
        return None
    f, z = codes
    if not isinstance(f, str) or not isinstance(z, str) or not _F.fullmatch(f) or not _Z.fullmatch(z):
        return None
    return name, f, z


def _seed_codes(name, codes):
    if not isinstance(name, str) or not re.fullmatch(r"[\u4e00-\u9fff]{2,4}", name):
        return None
    if not isinstance(codes, list) or not 1 <= len(codes) <= 2 or len(set(codes)) != len(codes):
        return None
    if any(not isinstance(c, str) or not (_F.fullmatch(c) or _Z.fullmatch(c)) for c in codes):
        return None
    if len({c[0] for c in codes}) != len(codes):
        return None
    return sorted(codes)


def _box(value):
    return (
        isinstance(value, list) and len(value) == 4
        and all(isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) and 0 <= x <= 1 for x in value)
        and value[0] < value[2] and value[1] < value[3]
    )


def _ocr_pair(page):
    """A single confident OCR line must carry the role, name, F and Z."""
    if not isinstance(page, dict) or page.get("rule") != "explicit_dual_credentials" or page.get("labeled") is not True:
        return None
    text = page.get("signature_text")
    parsed = parse_explicit_dual_credentials(text) if isinstance(text, str) else None
    if not parsed or not re.match(r"^(?:研究分析师|分析师|研究员)\s*[:：]", text):
        return None
    pair = _pair(parsed[0], parsed[1])
    codes = page.get("codes")
    line = page.get("line")
    bbox = page.get("bbox")
    confidence = page.get("confidence")
    if (
        not pair or not isinstance(codes, dict) or set(codes) != {pair[1], pair[2]}
        or not isinstance(line, str) or not line or not _box(bbox)
        or not isinstance(confidence, (int, float)) or isinstance(confidence, bool) or not math.isfinite(confidence) or confidence < 0.985
        or not isinstance(page.get("page"), int) or page["page"] < 1
        or not isinstance(page.get("image_sha256"), str) or not _SHA.fullmatch(page["image_sha256"])
    ):
        return None
    for code in (pair[1], pair[2]):
        proof = codes[code]
        if (
            not isinstance(proof, dict) or proof.get("line") != line
            or proof.get("bbox") != bbox or proof.get("confidence") != confidence
        ):
            return None
    return pair


def _canonical_bytes(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _digest(value):
    return hashlib.sha256(_canonical_bytes(value)).hexdigest()


def _read_jsonl(path):
    raw = path.read_bytes()
    rows = []
    for number, line in enumerate(raw.splitlines(), 1):
        if line.strip():
            try:
                row = json.loads(line)
            except (ValueError, UnicodeDecodeError) as exc:
                raise ValueError(f"{path}:{number}: invalid JSON") from exc
            if not isinstance(row, dict):
                raise ValueError(f"{path}:{number}: expected object")
            rows.append(row)
    return rows, hashlib.sha256(raw).hexdigest()


def build_index(previews, seeds=()):
    """Build from complete preview files and optional separately evidenced seed files."""
    if not previews:
        raise ValueError("at least one complete preview JSONL is required")
    evidence = defaultdict(set)
    owner_sources = defaultdict(set)
    inputs = []
    counts = {"reviewed_rows": 0, "explicit_signatures": 0, "seed_rows": 0, "accepted_sources": 0}
    for kind, paths in (("preview", previews), ("seed", seeds)):
        for source in paths:
            path = local_path(source)
            rows, file_hash = _read_jsonl(path)
            inputs.append({"kind": kind, "path": str(path.relative_to(ROOT)), "sha256": file_hash, "rows": len(rows)})
            for row in rows:
                if kind == "preview":
                    counts["reviewed_rows"] += 1
                else:
                    counts["seed_rows"] += 1
                sha = row.get("sha")
                if not isinstance(sha, str) or not _SHA.fullmatch(sha):
                    continue
                if kind == "seed":
                    name = row.get("name")
                    codes = _seed_codes(name, row.get("codes"))
                    if codes:
                        for code in codes:
                            owner_sources[(code, name)].add(sha)
                        pair = _pair(name, codes)
                        if pair:
                            evidence[pair].add(sha)
                    continue
                if row.get("version") != BYLINE_VERSION or row.get("status") == "sha_mismatch":
                    continue
                for signature in row.get("signatures") or []:
                    if not isinstance(signature, dict) or signature.get("rule") != "explicit_dual_credentials":
                        continue
                    counts["explicit_signatures"] += 1
                    pair = _pair(signature.get("name"), signature.get("codes"))
                    text = signature.get("signature_text")
                    parsed = parse_explicit_dual_credentials(text) if isinstance(text, str) else None
                    if pair and parsed == (pair[0], [pair[1], pair[2]]):
                        evidence[pair].add(sha)
                        owner_sources[(pair[1], pair[0])].add(sha)
                        owner_sources[(pair[2], pair[0])].add(sha)
                ocr = row.get("ocr_evidence")
                if (row.get("source_version", "").split("+", 1)[0] == OCR_VERSION and isinstance(ocr, dict)):
                    for page in ocr.get("pages") or []:
                        pair = _ocr_pair(page)
                        if pair:
                            evidence[pair].add(sha)
                            owner_sources[(pair[1], pair[0])].add(sha)
                            owner_sources[(pair[2], pair[0])].add(sha)
    code_names = defaultdict(lambda: defaultdict(set))
    combos = {}
    for (name, f, z), shas in sorted(evidence.items()):
        ordered = sorted(shas)
        combos[f + "/" + z + "|" + name] = {"name": name, "f": f, "z": z, "shas": ordered[:2], "source_count": len(ordered)}
    for (code, name), shas in owner_sources.items():
        code_names[code][name].update(shas)
    codes = {
        code: {name: {"shas": sorted(shas)[:2], "source_count": len(shas)} for name, shas in sorted(names.items())}
        for code, names in sorted(code_names.items())
    }
    counts["accepted_sources"] = len({sha for shas in owner_sources.values() for sha in shas})
    body = {"version": INDEX_VERSION, "inputs": inputs, "counts": counts, "codes": codes, "combinations": combos}
    body["content_sha256"] = _digest(body)
    return body


def _empty_index(reason):
    body = {"version": INDEX_VERSION, "inputs": [], "counts": {}, "codes": {}, "combinations": {}, "load_status": reason}
    body["content_sha256"] = _digest(body)
    return body


def load_index(path=DEFAULT_INDEX):
    """Load a versioned index; missing or invalid files safely deny corroboration."""
    try:
        source = local_path(path)
        index = json.loads(source.read_text(encoding="utf-8"))
        if not isinstance(index, dict) or index.get("version") != INDEX_VERSION:
            return _empty_index("incompatible_version")
        expected = index.get("content_sha256")
        body = {k: v for k, v in index.items() if k != "content_sha256"}
        if expected != _digest(body):
            return _empty_index("hash_mismatch")
        return index
    except (OSError, ValueError, TypeError):
        return _empty_index("missing_or_invalid")


def assess(name, cert, index):
    """Keep only individually stable printed codes, with traceable conflicts."""
    parts = cert.split("/") if isinstance(cert, str) else None
    pair = _pair(name, parts)
    if not pair:
        return {"status": "invalid", "reason": "invalid_or_incomplete_credentials", "shown_cert": None, "conflicts": []}
    name, f, z = pair
    if not isinstance(index, dict) or index.get("version") != INDEX_VERSION or index.get("load_status"):
        return {"status": "index_unavailable", "reason": (index or {}).get("load_status", "index_unavailable") if isinstance(index, dict) else "index_unavailable", "shown_cert": None, "conflicts": []}
    conflicts = []
    blocked = set()
    for code in (f, z):
        for other_name, proof in sorted((index.get("codes") or {}).get(code, {}).items()):
            if other_name != name:
                blocked.add(code)
                conflicts.append({"kind": "cross_name", "code": code, "name": other_name, "shas": proof["shas"][:2]})
    for other in (index.get("combinations") or {}).values():
        if other.get("name") != name:
            continue
        if other.get("z") == z and other.get("f") != f:
            blocked.add(f)
            conflicts.append({"kind": "same_name_alternate", "code": f, "alternate_code": other["f"], "shared_code": z, "shas": other.get("shas", [])[:2]})
        if other.get("f") == f and other.get("z") != z:
            blocked.add(z)
            conflicts.append({"kind": "same_name_alternate", "code": z, "alternate_code": other["z"], "shared_code": f, "shas": other.get("shas", [])[:2]})
    conflicts.sort(key=lambda item: (item["code"], item["kind"], item.get("name", ""), item.get("alternate_code", "")))
    shown = "/".join(code for code in (f, z) if code not in blocked) or None
    if not shown:
        return {"status": "veto", "reason": "both_credentials_conflicted", "shown_cert": None, "conflicts": conflicts}
    if blocked:
        return {"status": "partial", "reason": "one_credential_conflicted", "shown_cert": shown, "conflicts": conflicts}
    combo = (index.get("combinations") or {}).get(f + "/" + z + "|" + name)
    if combo and len(combo.get("shas") or []) >= 2:
        return {"status": "corroborated", "reason": "same_name_pair_on_distinct_pdfs", "shown_cert": cert, "shas": combo["shas"][:2], "conflicts": []}
    if combo:
        return {"status": "single_source", "reason": "pair_printed_on_one_pdf", "shown_cert": cert, "shas": combo["shas"][:1], "conflicts": []}
    return {"status": "unseen", "reason": "pair_absent_from_reference_index", "shown_cert": cert, "conflicts": []}


@lru_cache(maxsize=1)
def _index_at(file_identity):
    return load_index()


def current_index():
    try:
        stamp = DEFAULT_INDEX.stat()
    except FileNotFoundError:
        return _index_at(None)
    return _index_at((stamp.st_ino, stamp.st_mtime_ns, stamp.st_size))


def cache_suffix(index):
    return "+" + index["version"] + "." + index["content_sha256"] + "+" + GATE_POLICY_VERSION


def identity_cache_versions(products, index=None, *, native_version=BYLINE_VERSION):
    suffix = cache_suffix(current_index() if index is None else index)
    return (native_cache_version(products, version=native_version) + suffix,
            OCR_VERSION + suffix, SCANNED_SINGLE_S_VERSION + suffix)


def checked_certificate(name, cert, proof, index):
    """Publish only the printed credential parts without known conflicts."""
    if not name or not cert or not proof:
        return cert
    signatures = proof.get("signatures") or proof.get("pages") or ()
    quant = any(isinstance(s, dict) and s.get("rule") == "quant_research_cover"
                and s.get("name") == name and s.get("codes") == [cert] for s in signatures)
    if quant and _Z.fullmatch(cert):
        unavailable = not isinstance(index, dict) or index.get("version") != INDEX_VERSION or index.get("load_status")
        owners = {} if unavailable else (index.get("codes") or {}).get(cert, {})
        conflicts = [{"kind": "cross_name", "name": owner, "code": cert, "shas": entry["shas"][:2]}
                     for owner, entry in sorted(owners.items()) if owner != name]
        shown = None if unavailable or conflicts else cert
        proof["credential_check"] = {
            "status": "index_unavailable" if unavailable else "veto" if conflicts else "single_source",
            "printed_cert": cert, "shown_cert": shown, "conflicts": conflicts,
            "index_sha256": index.get("content_sha256") if isinstance(index, dict) else None,
        }
        return shown
    explicit = any(isinstance(s, dict) and s.get("rule") in {
        "explicit_dual_credentials", "phone_dual_credentials", "joined_labeled_credential",
        "center_dual_credentials", "joined_name_dual_credentials",
        "author_joined_dual", "department_dual_credentials", "commitment_dual_credentials",
        "bilingual_research_cover", "quant_research_cover"}
                   for s in signatures)
    if not explicit:
        return cert
    check = assess(name, cert, index)
    proof["credential_check"] = {**check, "printed_cert": cert, "index_sha256": index["content_sha256"]}
    return check["shown_cert"]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preview", action="append", type=Path, required=True, help="Complete byline-v2.3 preview JSONL; repeat for each year")
    parser.add_argument("--seed", action="append", type=Path, default=[], help="Additional source-evidenced {sha,name,codes} JSONL")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    output = local_path(args.output, must_exist=False)
    if output.exists():
        parser.error("output exists; generate into a new versioned path")
    index = build_index(args.preview, args.seed)
    write_json(output, index, temp_dir=ROOT / "tmp")
    print(json.dumps({"output": str(output), "content_sha256": index["content_sha256"], "counts": index["counts"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
