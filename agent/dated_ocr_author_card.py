"""Verify a dated report author card against all pages of an existing OCR parse."""
from datetime import date
from functools import lru_cache
import hashlib
import json
import re

import pymupdf

from .paths import ROOT, local_path, sha256
from .prepare import PARSER_VERSION, PYMUPDF_LOCK, _bounded_dpi, _encode_png_with_sha, _parse_key, _pixels

VERSION = "dated-ocr-author-card-v1"
PUBLISHER = "天富期货"
_ENGINE = "rapidocr_onnxruntime-1.4.4"
_CODE = re.compile(r"(?<![A-Za-z0-9])[FZ]\d{6,9}(?![A-Za-z0-9])")
_DATE = re.compile(r"本报告完成时间为(20\d{2})年(\d{1,2})月(\d{1,2})日")
_ROLES = re.compile(r"(?:作者|撰写人|研究员|分析师|联系人|审核人)[：:]([\u4e00-\u9fff]{2,4})")
_COMMITMENT = "独立、客观地出具本报告"


def _text(line):
    return "".join(line["text"].split())


def _card(prepared, sha, title, name, cert):
    config = prepared.get("parse_config", {})
    pages = prepared.get("pages", [])
    if (prepared.get("sha256") != sha or prepared.get("status") != "prepared" or not pages
            or len(pages) != prepared.get("page_count") or prepared.get("parser_version") != PARSER_VERSION
            or config.get("ocr") != _ENGINE or prepared.get("parse_key") != _parse_key(config)):
        return None
    if any(p.get("page_number") != idx or p.get("status") != "ocr_required" or p.get("ocr_status") != "complete"
           or not p.get("image_sha256") or p["image_sha256"] != p["ocr"].get("render_sha256")
           or p["ocr"].get("engine") != _ENGINE for idx, p in enumerate(pages, 1)):
        return None
    dated_title = re.fullmatch(r"(20\d{2})(\d{2})(\d{2})_天富期货_(.+)\.pdf", title or "")
    if not dated_title or not re.fullmatch(r"F\d{6,9}/Z\d{6,9}", cert or ""):
        return None
    f, z = cert.split("/")
    lines = [p["ocr"]["lines"] for p in pages]
    flattened = [_text(l) for page in lines for l in page]
    authors = [line for line in flattened if _ROLES.search(line)]
    if (len(authors) != 1 or set(_CODE.findall("\n".join(flattened))) != {f,z}
            or not re.fullmatch(r"作者[：:]"+re.escape(name)+r"从业资格号[：:]"+f, authors[0])):
        return None
    dates = [tuple(map(int, match.groups())) for line in flattened if (match := _DATE.search(line))]
    if dates != [tuple(map(int, dated_title.groups()[:3]))]:
        return None
    normalized_title = "".join(dated_title[4].split())
    if not any(normalized_title in "".join(_text(l) for l in page[:20]) for page in lines):
        return None
    if not any(_COMMITMENT in line for line in flattened):
        return None
    for p, page in zip(pages, lines):
        words = [_text(l) for l in page]
        if authors[0] not in words:
            continue
        if p["page_number"] not in {1,len(pages)} or PUBLISHER+"有限公司" not in words or not any(_DATE.search(t) for t in words):
            return None
        i = words.index(authors[0])
        if i+1 >= len(words) or not re.fullmatch(r"(?:交易|投资)咨询(?:从业)?资格(?:证)?号[：:]"+z, words[i+1]):
            return None
        pair = page[i:i+2]
        if min(l["confidence"] for l in pair) < .985:
            return None
        a,b = (l["bbox"] for l in pair)
        if not (0 < b[1]-a[1] < .045 and abs(a[2]-b[2]) < .03):
            return None
        return dict(rule_version=VERSION, pdf_sha256=sha, issue=date(*dates[0]).isoformat(),
                    publisher=PUBLISHER, title=dated_title[4], name=name, cert=cert, page=p["page_number"],
                    signature=[{k:l[k] for k in ("id","text","bbox","confidence")} for l in pair],
                    images=[page["image_sha256"] for page in pages])


@lru_cache(maxsize=128)
def _prove(path, digest, title, name, cert, parse, parse_mtime, pdf_mtime, pdf_size):
    payload = parse.read_bytes()
    prepared = json.loads(payload)
    if prepared.get("parse_key") != parse.parent.name or not (proof := _card(prepared,digest,title,name,cert)):
        return None
    if sha256(path) != digest:
        return None
    dpi = max(200,prepared["parse_config"]["dpi"])
    with PYMUPDF_LOCK, pymupdf.open(path) as doc:
        if len(doc) != len(proof["images"]):
            return None
        for page, expected in zip(doc, proof["images"]):
            effective = _bounded_dpi(page,dpi)
            if _encode_png_with_sha(_pixels(page,effective),effective)[1] != expected:
                return None
    return {**proof, "prepared_sha256":hashlib.sha256(payload).hexdigest()}


def prove(pdf_path, digest, title, name, cert, parse_key):
    if (not pdf_path or not re.fullmatch(r"[a-f0-9]{64}", digest or "")
            or not re.fullmatch(r"[a-f0-9]{12}", parse_key or "")):
        return None
    path = local_path(pdf_path)
    parse = ROOT / "artifacts" / digest / "parse" / parse_key / "prepared.json"
    if not parse.is_file() or not path.is_file():
        return None
    from .byline_credentials import assess, current_index
    if assess(name, cert, current_index())["shown_cert"] != cert:
        return None
    stat = path.stat()
    return _prove(path,digest,title,name,cert,parse,parse.stat().st_mtime_ns,stat.st_mtime_ns,stat.st_size)


def _candidate(prepared):
    found = set()
    for page in prepared.get("pages", ()):
        words = [_text(l) for l in (page.get("ocr") or {}).get("lines", ())]
        for first, second in zip(words, words[1:]):
            person = re.fullmatch(r"作者[：:]([\u4e00-\u9fff]{2,4})从业资格号[：:](F\d{6,9})", first)
            advisory = re.fullmatch(r"(?:交易|投资)咨询(?:从业)?资格(?:证)?号[：:](Z\d{6,9})", second)
            if person and advisory:
                found.add((person[1], person[2] + "/" + advisory[1]))
    return found.pop() if len(found) == 1 else None


@lru_cache(maxsize=512)
def _artifact_candidate(parse, byte_count, mtime):
    # Keep just the candidate, never the full OCR document, in the process cache.
    return _candidate(json.loads(parse.read_bytes()))


def resolve(pdf_path, digest, title):
    """Recover a signed scan that layout-limited legacy name detection left empty."""
    if not pdf_path or not re.fullmatch(r"[a-f0-9]{64}", digest or "") or not title:
        return None
    from .luna_digest_v2_labels import _clean_person_name
    resolved = {}
    for parse in sorted((ROOT / "artifacts" / digest / "parse").glob("*/prepared.json")):
        try:
            stat = parse.stat()
            candidate = _artifact_candidate(parse, stat.st_size, stat.st_mtime_ns)
            if not candidate:
                continue
            name, cert = candidate
            if _clean_person_name(name) != name:
                continue
            card = prove(pdf_path, digest, title, name, cert, parse.parent.name)
            if card:
                resolved[candidate] = {"engine": _ENGINE, "parse_key": parse.parent.name,
                                       "report_card": card, "status": "resolved"}
        except (KeyError, TypeError, ValueError, OSError, IndexError, RuntimeError):
            continue
    if len(resolved) == 1:
        (name, cert), proof = next(iter(resolved.items()))
        return name, cert, proof
