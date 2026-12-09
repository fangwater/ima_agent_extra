"""Resolve price-return units and identify a redundant wrong-page copy of a fact."""

import re
from collections import defaultdict
from decimal import Decimal, InvalidOperation

from .luna_digest_v2_router import bind_quote_to_page, compact_text

VERSION = "page-field-evidence-v2"
_DIRECTION = {"上涨": 1, "收涨": 1, "涨": 1, "下跌": -1, "收跌": -1, "收低": -1, "跌": -1}
_MOVE = re.compile(r"(?P<move>上涨|收涨|下跌|收跌|收低|涨|跌)(?P<number>\d+(?:\.\d+)?)%$")
_NON_OBSERVATION = re.compile(r"若|如果|假设|预计|预期|预测|有望|可能|或将|目标|假如|未能|并未|并非")


def price_return(row, evidence):
    if (
        row.get("measure_type") != "rate_change"
        or row.get("metric_category") != "price"
        or row.get("kind") != "observed"
        or row.get("unit") not in ("%", "％")
        or row.get("comparison_kind") != "unknown"
        or row.get("comparison_basis_text")
        or not evidence
        or evidence.get("source_kind") != "native_block"
        or not evidence.get("bboxes")
    ):
        return None
    subject = compact_text(row.get("subject") or "")
    # A report-wide product tag cannot identify the subject of a percentage.
    base = subject.removesuffix("主力合约")
    from .luna_digest_v2_labels import PRODUCT_CATALOG

    if not base or (base not in PRODUCT_CATALOG and base.removeprefix("沪") not in PRODUCT_CATALOG):
        return None
    q, statement, proof = (
        compact_text(t or "").replace("％", "%")
        for t in (row.get("quote"), row.get("statement"), evidence.get("matched_text"))
    )
    q = q.rstrip("。")
    statement = statement.rstrip("。")
    if proof.count(q) != 1 or not q:
        return None
    before, _, after = proof.partition(q)
    sentence = re.split("[。！？；]", before)[-1] + q + re.split("[。！？；]", after)[0]
    if _NON_OBSERVATION.search(sentence):
        return None
    metric = compact_text(row.get("metric") or "")

    def parse(clause):
        head, sep, body = clause.partition("：")
        if sep and head not in {base, base.removeprefix("沪")}:
            return None
        body = body if sep else head
        m = _MOVE.search(body)
        if not m:
            return None
        label = body[: m.start()]
        session = "夜盘" if "夜盘" in label else ""
        if session:
            if label.count(session) != 1 or not (label.startswith(session) or label.endswith(session)):
                return None
            label = label.removeprefix(session).removesuffix(session)
        if not re.fullmatch(r"(?:沪)?" + re.escape(base) + r"(?:主力(?:\d{4})?合约)?", label):
            return None
        if subject not in label or label not in metric:
            return None
        return label, session, _DIRECTION[m["move"]], m["number"]

    observed = parse(q)
    if not observed or parse(statement) != observed:
        return None
    label, session, sign, number = observed
    suffixes = {"涨跌幅", "涨幅" if sign > 0 else "跌幅"}
    if metric not in {label + session + suffix for suffix in suffixes}:
        return None
    if compact_text(row.get("raw_value_text") or "").replace("％", "%") != number + "%":
        return None
    try:
        if Decimal(str(row.get("value"))) != sign * Decimal(number):
            return None
    except InvalidOperation:
        return None
    return {"measure_type": "relative_change"}


def reconcile_facts(facts, pages, version, *, native_hits, pdf=None, expected_sha=None):
    """Keep the admitted occurrence and an audit link for a uniquely bound adjacent-page duplicate."""
    from .page_field_evidence import VERSIONS
    if version not in VERSIONS[1:]:
        return facts, []
    missing = [
        f
        for f in facts
        if f.get("review_status") == "needs_code_repair"
        and f.get("diagnostics") == ["quote_not_found_on_page"]
        and not f.get("evidence")
        and f["page_number"] in pages
    ]
    if not missing:
        return facts, []
    from .luna_digest_v2_contract import page_extraction_schema

    fields = page_extraction_schema()["properties"]["facts"]["items"]["properties"]

    def key(fact):
        return tuple(fact.get(k) for k in fields)

    admitted = defaultdict(list)
    for fact in facts:
        if (
            fact["review_status"] in {"code_validated", "verified"}
            and not fact.get("diagnostics")
            and (fact.get("evidence") or {}).get("source_kind") == "native_block"
            and fact["page_number"] in pages
        ):
            admitted[key(fact)].append(fact)
    pairs = [
        (f, matches[0])
        for f in missing
        if len(matches := admitted.get(key(f), ())) == 1
        and abs(f["page_number"] - matches[0]["page_number"]) == 1
    ]
    if not pairs:
        return facts, []
    texts = {
        n: compact_text("".join(b.get("text") or "" for b in page.get("blocks", [])))
        for n, page in pages.items()
    }
    if pdf is not None:
        import pymupdf

        from .paths import sha256
        from .prepare import PYMUPDF_LOCK

        if sha256(pdf) != expected_sha:
            raise ValueError("Duplicate evidence PDF does not match the routed source")

        quotes = {compact_text(pending["quote"]) for pending, _ in pairs} - {""}
        native_hits.update({quote: [] for quote in sorted(quotes)})
        with PYMUPDF_LOCK, pymupdf.open(pdf) as doc:
            for page in doc:
                native = compact_text(page.get_text())
                for quote in quotes:
                    if count := native.count(quote):
                        native_hits[quote].append([page.number + 1, count])
    duplicates = []
    for pending, canonical in pairs:
        quote = compact_text(pending["quote"])
        target = canonical["page_number"]
        if (
            not texts[pending["page_number"]]
            or native_hits.get(quote) != [[target, 1]]
            or not quote
            or texts[target].count(quote) != 1
            or any(quote in t for n, t in texts.items() if n != target)
        ):
            continue
        bound = bind_quote_to_page(canonical["quote"], pages[target])
        proof = canonical["evidence"]
        if (
            not bound
            or not bound.get("bboxes")
            or any(
                bound.get(k) != proof.get(k) for k in ("source_kind", "matched_text", "block_ids", "bboxes")
            )
            or bind_quote_to_page(pending["quote"], pages[pending["page_number"]]) is not None
        ):
            continue
        duplicates.append(
            {
                "item": pending,
                "canonical_item_id": canonical["item_id"],
                "canonical_page": target,
                "rule_version": VERSION,
            }
        )
    ids = {d["item"]["item_id"] for d in duplicates}
    return [f for f in facts if f["item_id"] not in ids], duplicates
