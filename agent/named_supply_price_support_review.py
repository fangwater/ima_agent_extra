"""Reconstruct named support evidence and exact original review images."""

from hashlib import sha256 as hash_bytes

import pymupdf

from .historical_named_supply_price_support import extraction_receipt
from .historical_view_fields import _text
from .named_supply_price_support import REASON, VERSION as RULE_VERSION, correct, prove
from .paths import local_path, relative, sha256
from .price_read_protection import PRODUCT_SENTIMENT_PENDING

VERSION = "independent-review-v10-named-supply-price-support"
NOTE = ("核对作者在明确品种段落中的供需判断、具名期货价格受到的支撑及紧邻估值限制。"
        "支撑是基本面影响，方向不等于上涨。邻段的技术描述和交易策略不属于供需驱动。"
        "‘有所下降’与‘仍是黑色系最高’必须同时理解。")


def original(row):
    repairs = row.get("code_repairs") or []
    step = repairs[-1] if repairs else {}
    if step.get("rule_version") != RULE_VERSION or row.get("review_reason") != REASON:
        return None
    previous = {k:v for k,v in row.items() if k!="code_repairs"}
    if repairs[:-1]:
        previous["code_repairs"]=repairs[:-1]
    return {
        **previous, **step["original_fields"],
        "review_status":step["original_review_status"],"review_reason":step["original_review_reason"],
        "diagnostics":step["original_diagnostics"],
    }


def verify_original(row, parent, route_path, routed, document, active, issue):
    old=original(row)
    digest=parent["pdf_sha256"]
    if (not old or sha256(local_path(document.name))!=digest
            or row.get("review_status")!="review_required"
            or row.get("diagnostics")!=[PRODUCT_SENTIMENT_PENDING]):
        raise ValueError("Named price support review requires a pinned pending source")
    proof=prove(old,routed,document,active,day=issue)
    if not proof or correct(old,proof)!=row:
        raise ValueError("Named price support or printed qualification differs")
    first=extraction_receipt(old,route_path,digest,proof,active)
    if not first:
        raise ValueError("Named price support first extraction differs")
    section=proof["source_section"]
    corporate=proof["publisher_cover"]["publisher"]["page_number"]
    numbers={1,row["page_number"],section["scope_heading"]["page_number"],corporate}
    pages={n:document[n-1].get_pixmap(matrix=pymupdf.Matrix(1.5,1.5),alpha=False).tobytes("png")
           for n in sorted(numbers)}
    return {
        "rule_version":VERSION,"admission":False,"source_proof":proof,"first_extraction":first,
        "pdf_sha256":digest,"route_path":relative(route_path),"route_sha256":sha256(route_path),
        "page_hashes":{str(n):hash_bytes(raw).hexdigest() for n,raw in pages.items()},
    },pages


def check_scope(row, scope, contexts, digest):
    proof=scope.get("source_proof") or {}
    old=original(row)
    if (not old or not proof or scope.get("rule_version")!=VERSION or scope.get("admission") is not False
            or scope.get("pdf_sha256")!=digest or correct(old,proof)!=row
            or not scope.get("first_extraction") or sha256(local_path(scope["route_path"]))!=scope["route_sha256"]):
        raise ValueError("Named price support review source differs")
    section=proof["source_section"]
    corporate=proof["publisher_cover"]["publisher"]
    expected={1,row["page_number"],section["scope_heading"]["page_number"],corporate["page_number"]}
    if set(scope["page_hashes"])!={str(n) for n in expected}:
        raise ValueError("Named support requires all original source pages")
    for token,checksum in scope["page_hashes"].items():
        if contexts.get(int(token),{}).get("image_sha256")!=checksum:
            raise ValueError("Named support review images differ from the originals")
    month_page=_text(contexts[row["page_number"]]["text"])
    if (_text(old["quote"]) not in month_page or _text(section["valuation_limit"]) not in month_page
            or _text(corporate["text"]) not in _text(contexts[corporate["page_number"]]["text"])):
        raise ValueError("Named support review must contain the effect and its valuation constraint")
    return scope


def requires(row):
    return row.get("review_reason")==REASON and row.get("review_status")=="review_required"


def review_inputs(rows, routed, pdf, digest, route_path, active, folder):
    from .paths import write_bytes_atomic
    from .prepare import PYMUPDF_LOCK

    path=local_path(pdf)
    sources,contexts,images={},{},{}
    with PYMUPDF_LOCK,pymupdf.open(path) as document:
        for row in rows:
            n=row["page_number"]
            issue=row["code_repairs"][-1]["source_proof"]["publisher_cover"]["issue"]
            scope, pages=verify_original(row,{"pdf_sha256":digest},route_path,routed[n],document,active,issue)
            sources[row["item_id"]]=scope
            for number, raw in pages.items():
                checksum=scope["page_hashes"][str(number)]
                output=folder/f"{number}-{checksum}.png"
                if not output.exists():
                    write_bytes_atomic(output,raw)
                if sha256(output)!=checksum:
                    raise ValueError("Named supply review render changed")
                images[number]=str(output)
                contexts[number]={"page_number":number,"text":document[number-1].get_text("text"),
                                  "image_sha256":checksum}
    return sources,contexts,images
