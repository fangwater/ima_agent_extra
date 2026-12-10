"""Project a physically dated, conditional input-demand forecast within its own strategy section."""

from datetime import date
import re

import pymupdf

from . import conditional_input_demand as source
from .luna_digest_v2_contract import build_template_statement
from .luna_digest_v2_labels import _clean_person_name
from .luna_digest_v2_router import normalize_binding_text as compact
from .numbered_risk_product_scope import _paper_lines
from .paths import local_path, sha256
from .prepare import PYMUPDF_LOCK
from .price_read_protection import PHYSICAL_ONLY, UNPROVEN
from .printed_outlook_logic import _PaintedPage

VERSION = "printed-conditional-input-demand-v2"
PRICE_LABEL_VERSION = "printed-conditional-demand-price-scope-v1"
REASON = "conditional_input_demand_awaiting_independent_review"
CODE = "bound_conditional_use_in_product_section"
_CRED = re.compile(r"([\u4e00-\u9fff]{2,4})[，,](交易咨询号|从业资格号)[:：]([FZ][0-9]{6,9})")


def signatories(line):
    m = re.fullmatch(r"[（(]分析师[:：](.+)[）)]", line)
    if not m:
        return None
    result = []
    for fragment in re.split("[；;]", m[1]):
        match = _CRED.fullmatch(fragment)
        if not match or not _clean_person_name(match[1]) or not match[3].startswith(
            "Z" if match[2] == "交易咨询号" else "F"
        ):
            return None
        result.append({"name": match[1], "credential_label": match[2], "credential": match[3]})
    if len({s["name"] for s in result}) != len(result) or len({s["credential"] for s in result}) != len(result):
        return None
    return result


def _same_claim(row, parsed):
    target = row["target_product"]
    users = re.sub(r"^(大量|部分)", "", parsed["users"])
    summary = compact(row.get("statement") or "").rstrip("。")
    if summary == compact(row["quote"]).rstrip("。"):
        return True
    # Match a whole conditional about this input and these users. A second
    # independent forecast, different product, or different time needs its own proof.
    name = re.escape(target)
    condition = rf"(?:若|当)?{name}替代性?估值(?:若|如)?(?:达到|达|触及)极致(?:时|后)?"
    process = rf"(?:大量|部分)?{re.escape(users)}(?:或将|可能|或|将)?(?:调(?:整)?配方[、，,]?)?"
    movement = re.escape(parsed["change"])
    amount = rf"(?:{movement}(?:{name})?(?:的)?用量|{movement}{name}(?:的)?使用量|{movement[0]}用{name})"
    period = re.escape(parsed["period"])
    polarity = ("利多", "改善", "支撑") if parsed["change"] == "增加" else ("利空", "转弱", "压制")
    endpoints = "|".join(map(re.escape, (*polarity, target, "需求", parsed["period"], "价格", "边际",
                                          "为", "而", "对", "或", "可能", "可", "有望", "获得", "获", "将",
                                          "形成", "产生", "带来", "提供", "并", "和", "及", "给予", "从而")))
    end = rf"(?=[^。；;]*{period})(?=[^。；;]*需求)(?=[^。；;]*(?:{polarity[0]}|{polarity[2]}))(?:{endpoints})+"
    return bool(re.fullmatch(rf"{condition}[，,、]{process}{amount}[，,]{end}", summary))


def candidate(row, *, price_labels=False):
    if (row.get("review_status") != "needs_code_repair" or row.get("diagnostics") != [UNPROVEN]
            or row.get("kind") not in {"forecast", "viewpoint"} or row.get("topic_slot") != "demand"
            or row.get("stance_type") != "fundamental_driver" or row.get("attribution_kind") != "author"
            or row.get("assertion_role") not in {"forecast_or_view", "risk_factor"}
            or row.get("strategy_action") not in {"none", None}
            or any(row.get(k) for k in ("contract", "entry_zone", "stop_loss", "target_zone", "long_leg",
                                         "short_leg", "horizon_start", "horizon_end"))
            or (row.get("price_level") not in {"unknown", None} and not (price_labels and row.get("price_level") == "low"))
            or (row.get("evidence") or {}).get("source_kind") not in {"native_block", "native_adjacent_blocks"}):
        return False
    parsed = source.conditional_use(row.get("quote") or "", row.get("target_product"))
    if not parsed or row.get("condition_text") not in {None, "", parsed["condition"]}:
        return False
    product, period = row["target_product"], parsed["period"]
    subjects = {product, product+"需求", product+period+"需求", "需求支撑",
                period+"需求支撑", product+"需求支撑", product+period+"需求支撑"}
    if price_labels:
        subjects.update({"替代需求支撑", product+"替代需求支撑"})
        subjects.update(product + horizon + "需求" + conjunction + "价格" + support
                        for horizon in ("", period) for conjunction in ("与", "及") for support in ("", "支撑"))
    return (row.get("subject") in subjects
            and row.get("horizon_text") == period and row.get("horizon_bucket") == {"短期":"short_term", "中期":"medium_term"}[period]
            and _same_claim(row, parsed))


def _edition(doc, n, cache):
    if n in cache:
        return cache[n]
    first = doc[0]
    if first.rotation:
        return None
    lines = _paper_lines(first)
    if not lines:
        return None
    if n == 1 and (day := source.printed_day(lines[0]["text"], prefix="能源化工日报")):
        anchors = lines[:1]
    elif (n > 1 and len(lines) >= 3 and lines[0]["text"] == "文字早评"
          and (day := source.printed_day(lines[1]["text"]))
          and lines[2]["text"] == "星期" + "一二三四五六日"[date.fromisoformat(day).weekday()]):
        anchors = lines[:3]
    else:
        return None
    if "cover_ink" not in cache:
        cache["cover_ink"] = _PaintedPage(first)
    rendered = cache["cover_ink"].lines(anchors)
    if not rendered:
        return None
    cache[n] = day, rendered
    return cache[n]


def _adjacent_price_clause(row, proof):
    paragraph = "".join(line["text"] for line in proof["strategy_paragraph"])
    sentences = paragraph.rstrip("。").split("。")
    if (len(sentences) != 2 or sentences[1] != compact(row["quote"]).rstrip("。")
            or not sentences[0].startswith("我们认为") or not sentences[0].endswith("，因而逢高空配")
            or sentences[0].count("考虑到本身价格较高以及") != 1
            or re.search(r"并非|不认为|假设|如果|未必|可能较高", sentences[0])):
        return None
    parsed = proof["conditional_demand"]
    if (parsed["change"], parsed["effect"]) not in {
        ("增加", "利多给予的支撑"), ("减少", "利空形成的压制"),
    }:
        return None
    return {"price_and_strategy_sentence": sentences[0] + "。", "conditional_demand_sentence": row["quote"]}


def prove(row, doc, expected_day=None, *, cache=None, price_labels=False):
    if not candidate(row, price_labels=price_labels):
        return None
    n = row["page_number"]
    if not 1 <= n <= len(doc):
        return None
    cache = {} if cache is None else cache
    edition = _edition(doc, n, cache)
    if not edition or expected_day and edition[0] != str(expected_day):
        return None
    page = doc[n-1]
    proof = source.prove(row, page, edition[0])
    if not proof:
        return None
    lines = _paper_lines(page)
    index = lines.index(proof["quote_lines"][-1])
    next_line = lines[index+1] if index+1 < len(lines) else None
    byline, records = None, []
    if next_line and re.match(r"^[（(]分析师", next_line["text"]):
        records = signatories(next_line["text"])
        if not records or not 0 < next_line["bbox"][1] - lines[index]["bbox"][1] < .045:
            return None
        byline = next_line
    declared = [s for s in re.split("[；;、]", row.get("attribution_name") or "") if s]
    if any(name not in {record["name"] for record in records} for name in declared):
        return None
    key = ("page_ink", n)
    if key not in cache:
        cache[key] = cache["cover_ink"] if n == 1 else _PaintedPage(page)
    anchors = [proof["issue"], proof["product"], proof["context_header"], proof["analysis_header"],
               *proof["strategy_paragraph"], *([byline] if byline else [])]
    rendered = cache[key].lines(anchors)
    if not rendered:
        return None
    version = VERSION
    if price_labels and not candidate(row):
        clause = _adjacent_price_clause(row, proof)
        if not clause:
            return None
        proof = {**proof, "adjacent_price_scope": clause}
        version = PRICE_LABEL_VERSION
    return {**proof, "rule_version": version, "cover": edition[1], "visible_section": rendered,
            "signature": byline, "signatories": records}


def correct(row, proof):
    p = proof["conditional_demand"]
    target = proof["product"]["text"]
    fields = {"subject": target+"需求", "statement": row["quote"], "condition_text": p["condition"],
              "direction": "unknown", "metric_direction": {"增加":"up", "减少":"down"}[p["change"]],
              "price_direction": None, "price_implication": "unknown", "conviction": "hedged",
              "assertion_role": "forecast_or_view",
              "attribution_name": "；".join(s["name"] for s in proof["signatories"]) or None,
              "driver_tags": [p["condition"], p["modal"]+p["users"]+p["process"]+p["change"]+target+"用量"]}
    if proof["rule_version"] == PRICE_LABEL_VERSION:
        fields["price_level"] = "unknown"
    if row.get("derived_implication_v1") is not None:
        fields["derived_implication_v1"] = None
    result = {**row, **fields, "diagnostics": [PHYSICAL_ONLY], "review_status": "review_required", "review_reason": REASON}
    result["template_statement"] = build_template_statement(result)
    previous = {k: row.get(k) for k in (*fields, "diagnostics", "review_status", "review_reason", "template_statement")}
    result["code_repairs"] = [*(row.get("code_repairs") or ()),
                              {"rule_version": proof["rule_version"], "code": CODE, "source_proof": proof, "previous": previous}]
    return result


def receipt(row):
    hits = [step for step in row.get("code_repairs") or () if step.get("rule_version") in {VERSION, PRICE_LABEL_VERSION} and step.get("code") == CODE]
    return hits[0] if len(hits) == 1 else None


def original(row, step):
    return {**row, **step["previous"], "code_repairs": [s for s in row["code_repairs"] if s is not step]}


def reconcile(rows, pages, pdf, digest, route, *, price_labels=False):
    active = set(pages) - {skip["page_number"] for skip in route.get("skipped_pages", ())}
    if 1 not in active or not any(r["page_number"] in active and candidate(r, price_labels=price_labels) for r in rows):
        return rows
    path = local_path(pdf)
    if route["pdf_sha256"] != digest or sha256(path) != digest:
        raise ValueError("Conditional demand source differs from the pinned PDF")
    with PYMUPDF_LOCK, pymupdf.open(path) as doc:
        if len(doc) != route["page_count"]:
            raise ValueError("Conditional demand page count differs")
        cache, result = {}, []
        for row in rows:
            proof = prove(row, doc, route.get("report_date"), cache=cache, price_labels=price_labels) if row["page_number"] in active else None
            result.append(correct(row, proof) if proof else row)
        return result
