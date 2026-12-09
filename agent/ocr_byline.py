"""Read a personal signature from an existing SHA-bound OCR artifact."""

import json
import re

from .paths import ROOT
from .prepare import PARSER_VERSION, _parse_key
from .report_byline import CERT, parse_explicit_dual_credentials, resolve_byline

OCR_VERSION = "byline-ocr-v2/" + PARSER_VERSION
_ENGINE = "rapidocr_onnxruntime-1.4.4"
_ROLE = re.compile(r"分析师|研究员|作者|撰写人")
_OTHER = re.compile(r"联系人|联络人|助理|审核|审校|复核|编辑|初审|复审")


def _nearby(a, b):
    # Credentials may appear on the same row or directly below the name.
    ax, ay, ar, ab = a
    bx, by, br, bb = b
    same_row = min(ab, bb) > max(ay, by) and max(bx - ar, ax - br) < 0.12
    same_column = abs(ax - bx) < 0.09 and 0 <= by - ay < 0.13
    return same_row or same_column


def _page_proof(page, name, codes):
    lines = page["ocr"]["lines"]
    for idx, line in enumerate(lines):
        text = line["text"].replace(" ", "")
        if name not in text or _OTHER.search(text) or line.get("confidence", 0) < 0.985:
            continue
        if not (
            _ROLE.search(text)
            or text == name
            or re.match(re.escape(name) + r"[（(]", text)
        ):
            continue
        name_box = line.get("bbox")
        if not name_box or len(name_box) != 4:
            continue
        proof = {}
        for candidate in lines[idx : idx + 5]:
            if _OTHER.search(candidate["text"]):
                break
            bbox = candidate.get("bbox")
            if (
                len(bbox or []) != 4
                or not _nearby(name_box, bbox)
                or candidate.get("confidence", 0) < 0.985
            ):
                continue
            for code in CERT.findall(candidate["text"]):
                if code in codes:
                    proof[code] = {
                        "line": candidate["id"],
                        "bbox": bbox,
                        "confidence": candidate["confidence"],
                    }
        if set(proof) == codes:
            explicit = parse_explicit_dual_credentials(line["text"])
            strict_line = bool(explicit and explicit[0] == name and set(explicit[1]) == codes)
            labeled = bool(
                _ROLE.search(text)
                or idx > 0
                and _ROLE.fullmatch(lines[idx - 1]["text"].strip(" ：:"))
                and lines[idx - 1].get("confidence", 0) >= 0.985
                and _nearby(lines[idx - 1]["bbox"], name_box)
            )
            result = {
                "page": page["page_number"],
                "image_sha256": page["image_sha256"],
                "line": line["id"],
                "bbox": name_box,
                "confidence": line["confidence"],
                "codes": proof,
                "labeled": labeled,
            }
            if strict_line:
                result["signature_text"] = line["text"]
                result["rule"] = "explicit_dual_credentials"
            return result
    return None


def resolve_cached_ocr(sha, n_pages, clean_name):
    if not sha or not re.fullmatch(r"[a-f0-9]{64}", sha) or not n_pages:
        return None
    base = ROOT / "artifacts" / sha / "parse"
    for path in sorted(base.glob("*/prepared.json")):
        try:
            doc = json.loads(path.read_bytes())
            config = doc.get("parse_config", {})
            if (
                doc.get("status") != "prepared"
                or doc.get("sha256") != sha
                or doc.get("page_count") != n_pages
                or doc.get("parser_version") != PARSER_VERSION
                or config.get("ocr") != _ENGINE
                or doc.get("parse_key") != path.parent.name
                or _parse_key(config) != path.parent.name
            ):
                continue
            pages = [
                doc["pages"][i]
                for i in dict.fromkeys([0, min(1, n_pages - 1), n_pages - 1])
            ]
            if any(
                p.get("ocr_status") != "complete"
                or p["ocr"].get("engine") != _ENGINE
                or not p.get("image_sha256")
                or p["image_sha256"] != p["ocr"].get("render_sha256")
                for p in pages
            ):
                continue
            texts = ["\n".join(x["text"] for x in p["ocr"]["lines"]) for p in pages]
            name, cert, _ = resolve_byline(texts, [], clean_name, native=False)
            if (
                not name
                or not cert
                or any(
                    re.search(
                        r"(?:联系人|研究助理|审核人)\s*[:：]?\s*" + re.escape(name), t
                    )
                    for t in texts
                )
            ):
                continue
            codes = set(cert.split("/"))
            if set(CERT.findall("\n".join(texts))) != codes:
                continue
            proofs = [hit for p in pages if (hit := _page_proof(p, name, codes))]
            if proofs and (any(p["labeled"] for p in proofs) or len(proofs) >= 2):
                return (
                    name,
                    cert,
                    {"parse_key": path.parent.name, "engine": _ENGINE, "pages": proofs},
                )
        except (OSError, ValueError, KeyError, IndexError, TypeError):
            continue
    return None
