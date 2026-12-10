"""Resolve a single, credentialed cover analyst from existing coordinate-bound OCR."""

import hashlib
import json
import re
import unicodedata

import pymupdf

from .ocr_byline import _ENGINE, _OTHER
from .paths import ROOT, local_path, read_json, relative, sha256
from .prepare import PARSER_VERSION, _bounded_dpi, _encode_png_with_sha, _parse_key, _pixels
from .report_byline import CERT

VERSION = "byline-ocr-single-s-v1/" + PARSER_VERSION
RULE = "cover_team_analyst_with_single_s_credential"
_HEADERS = {"团队成员", "研究团队"}
_LABEL = re.compile(r"分析师:")
_SIGNATURE = re.compile(r"([\u3400-\u9fff]{2,4})\((S[0-9]{13})\)")
_PERSON_ROLE = re.compile(r"(?:分析师|研究员|作者|撰写人)")
_MIN_CONFIDENCE = .98
CACHE_EVIDENCE_KEY = "cover_ocr_freshness"


def _cached_artifacts(sha):
    if re.fullmatch(r"[a-f0-9]{64}", sha or ""):
        return sorted((ROOT / "artifacts" / sha / "parse").glob("*/prepared.json"))
    return ()


def cache_evidence(sha):
    """Fingerprint cache generations without opening the source PDF or parsed pages."""
    revisions = []
    for artifact in _cached_artifacts(sha):
        try:
            info = artifact.stat()
        except FileNotFoundError:
            continue
        revisions.append((artifact.parent.name, info.st_ino, info.st_size, info.st_mtime_ns))
    payload = json.dumps(revisions, separators=(",", ":")).encode()
    return {"version": VERSION, "artifacts": len(revisions), "state_sha256": hashlib.sha256(payload).hexdigest()}


def cache_is_current(identity, versions, pdf_path, sha):
    """Reuse accepted identities and rescan unresolved identities only for new evidence."""
    if not identity:
        return False
    if not pdf_path:
        return True
    # An interior declaration is pinned to the base native parser and credential index.
    if (versions and identity.get("identity_version") == "printed-interior-author-v1/" + versions[0]
            and (identity.get("byline_evidence") or {}).get("pdf_sha256") == sha
            and identity.get("analyst_name") and identity.get("analyst_cert")):
        return True
    if identity.get("identity_version") not in versions:
        return False
    if identity.get("analyst_name") or identity.get("analyst_cert"):
        return True
    proof = identity.get("byline_evidence") or {}
    if proof.get("status") not in (None, "unresolved") or proof.get("signatures"):
        return True
    display = identity.get("author_display")
    if display and display not in {identity.get("institution"), "未知机构"}:
        return True
    evidence = cache_evidence(sha)
    previous = proof.get(CACHE_EVIDENCE_KEY)
    return previous == evidence or (previous is None and evidence["artifacts"] == 0)



def _text(text):
    return "".join(unicodedata.normalize("NFKC", text).split())


def _box(line):
    box = line.get("bbox")
    if (isinstance(box, list) and len(box) == 4 and all(isinstance(x, (int, float)) for x in box)
            and 0 <= box[0] < box[2] <= 1 and 0 <= box[1] < box[3] <= 1):
        return box
    return None


def _same_row(label, signature):
    a, b = label["bbox"], signature["bbox"]
    overlap = min(a[3], b[3]) - max(a[1], b[1])
    return (overlap >= .6 * min(a[3]-a[1], b[3]-b[1]) and 0 <= b[0]-a[2] <= .09)


def _below_header(header, label):
    a, b = header["bbox"], label["bbox"]
    return abs(b[0]-a[0]) <= .028 and 0 <= b[1]-a[3] <= .032


def cover_candidate(page, clean_name):
    if page.get("page_number") != 1 or page.get("rotation") or page.get("ocr_status") != "complete":
        return None
    lines = page.get("ocr", {}).get("lines", ())
    text = {_line["id"]: _text(_line["text"]) for _line in lines}
    if len(text) != len(lines):
        return None
    qualified = [line for line in lines if _box(line) and line.get("confidence", 0) >= _MIN_CONFIDENCE]
    matches = []
    for label in qualified:
        if not _LABEL.fullmatch(text[label["id"]]):
            continue
        headers = [h for h in qualified if text[h["id"]] in _HEADERS and _below_header(h, label)]
        if len(headers) != 1:
            continue
        for signature in qualified:
            match = _SIGNATURE.fullmatch(text[signature["id"]])
            if not match or not _same_row(label, signature) or not label.get("roi_id"):
                continue
            header = headers[0]
            if any(line.get("roi_id") != label["roi_id"] for line in (header, signature)):
                continue
            name, code = match.groups()
            if clean_name(name) == name:
                matches.append((name, code, header, label, signature))
    if len(matches) != 1:
        return None
    name, code, header, label, signature = matches[0]
    panel_top = header["bbox"][1]
    related = {"相关报告", "研究报告", "相关研究"}
    panel_bottom = min(
        (line["bbox"][1] for line in lines if _box(line) and line.get("roi_id") == label["roi_id"]
         and text[line["id"]] in related and line["bbox"][1] > signature["bbox"][3]),
        default=signature["bbox"][3]+.095,
    )
    if any(line.get("roi_id") == label["roi_id"] and _box(line)
           and panel_top <= line["bbox"][1] < panel_bottom and line["id"] != label["id"]
           and (_PERSON_ROLE.search(text[line["id"]]) or _OTHER.search(text[line["id"]]))
           for line in lines):
        return None
    return name, code, header, label, signature


def _report_has_one_credential(pages, code, name):
    observed = set()
    for page in pages:
        if page.get("status") == "ocr_required" and page.get("ocr_status") != "complete":
            return False
        texts = [page.get("text") or ""]
        if page.get("ocr_status") == "complete":
            ocr = page.get("ocr", {})
            if ocr.get("engine") != _ENGINE or ocr.get("render_sha256") != page.get("image_sha256"):
                return False
            texts.extend(line["text"] for line in ocr["lines"])
        for text in texts:
            normalized = unicodedata.normalize("NFKC", text)
            codes = CERT.findall(normalized)
            observed.update(codes)
            if codes and (_text(name + "(" + code + ")") not in _text(normalized)
                          or any(owner != name for owner, _ in _SIGNATURE.findall(_text(normalized)))):
                return False
            if re.search(r"(?:联系人|研究助理|审核人|编辑)\s*[:：]?\s*" + re.escape(name), normalized):
                return False
    return observed == {code}


def inspect_artifact(artifact, clean_name, *, pdf_path=None, expected_sha=None, doc=None):
    """Validate cached artifact and source pixels, returning a reproducible proof."""
    try:
        artifact = local_path(artifact)
        cached = read_json(artifact)
        digest = cached.get("sha256")
        if not re.fullmatch(r"[0-9a-f]{64}", digest or "") or (expected_sha and digest != expected_sha):
            return None
        config = cached.get("parse_config", {})
        if (
            cached.get("status") != "prepared" or cached.get("parser_version") != PARSER_VERSION
            or config.get("ocr") != _ENGINE or config.get("pymupdf_version") != pymupdf.VersionBind
            or cached.get("parse_key") != artifact.parent.name or _parse_key(config) != artifact.parent.name
            or artifact.parent.parent != ROOT / "artifacts" / digest / "parse"
        ):
            return None
        pages = cached["pages"]
        if [p.get("page_number") for p in pages] != list(range(1, cached["page_count"]+1)):
            return None
        cover = pages[0]
        candidate = cover_candidate(cover, clean_name)
        if not candidate:
            return None
        name, code, _, _, _ = candidate
        if not _report_has_one_credential(pages, code, name):
            return None
        original = local_path(pdf_path or cached["pdf_path"])
        if sha256(original) != digest:
            return None
        image_path = local_path(cover["image_path"])
        if not image_path.is_relative_to(artifact.parent) or sha256(image_path) != cover["image_sha256"]:
            return None
        if doc is None:
            with pymupdf.open(original) as opened:
                return _verify_source(artifact, original, cached, opened, candidate)
        return _verify_source(artifact, original, cached, doc, candidate)
    except (OSError, KeyError, IndexError, TypeError, ValueError, RuntimeError):
        return None


def _verify_source(artifact, original, cached, doc, candidate):
    name, code, header, role, signature = candidate
    if len(doc) != cached["page_count"]:
        return None
    page = doc[0]
    cover = cached["pages"][0]
    config = cached["parse_config"]
    scanned = len(page.get_text("text", sort=True).strip()) < 50
    dpi = _bounded_dpi(page, max(config["dpi"], 200) if scanned else config["dpi"])
    _, image_hash, _ = _encode_png_with_sha(_pixels(page, dpi), dpi)
    if page.rotation or image_hash != cover["image_sha256"]:
        return None
    selected = header, role, signature
    bounds = [
        max(0, min(line["bbox"][0] for line in selected)-.01),
        max(0, min(line["bbox"][1] for line in selected)-.007),
        min(1, max(line["bbox"][2] for line in selected)+.01),
        min(1, max(line["bbox"][3] for line in selected)+.002),
    ]
    crop, crop_hash, _ = _encode_png_with_sha(_pixels(page, 260, bounds), 260)
    proof = {
        "rule": RULE, "version": VERSION, "status": "resolved",
        "source_sha256": cached["sha256"], "source_pdf": relative(original),
        "prepared_path": relative(artifact), "prepared_sha256": sha256(artifact),
        "page": 1, "image_sha256": image_hash, "image_dpi": dpi,
        "engine": _ENGINE, "parse_key": cached["parse_key"], "crop_bbox": bounds, "crop_sha256": crop_hash,
        "lines": [{key: line[key] for key in ("id", "text", "bbox", "confidence", "roi_id")} for line in selected],
        "analyst_name": name, "analyst_cert": code,
    }
    return name, code, proof, crop


def resolve_cover_ocr(pdf_path, sha, doc, clean_name):
    if not re.fullmatch(r"[0-9a-f]{64}", sha or ""):
        return None
    approved = []
    for artifact in _cached_artifacts(sha):
        if candidate := inspect_artifact(artifact, clean_name, pdf_path=pdf_path, expected_sha=sha, doc=doc):
            approved.append(candidate)
    if approved and len({(name, cert) for name, cert, _, _ in approved}) == 1:
        return approved[0][:3]
    return None
