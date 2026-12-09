"""Recover fully stated fact fields with independently reproducible page proof."""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import re

from .fact_claim_recovery import _METADATA_FULL_DATE, _issue_date, _supported_date, _supported_source
from .luna_digest_v2_labels import PRODUCT_CATALOG
from .luna_digest_v2_router import _native_column_flows, bind_quote_to_page, normalize_binding_text

VERSION = "verbatim-fact-fields-v1"
_NUMBER = r"\d+(?:\.\d+)?"
_MONTH = r"(?:1[0-2]|[1-9])月"
_DAY = r"(?:截至)?(?:1[0-2]|[1-9])月(?:3[01]|[12]\d|[1-9])日"
_CONTRACT_RETURN = re.compile(
    rf"(?:{_DAY}[，,])?(?P<label>[\u3400-\u9fffA-Za-z]{{2,16}}(?:\d{{3,4}})?合约)"
    rf"(?P<verb>上涨|下跌)(?P<number>{_NUMBER})%"
)
_DURATION = re.compile(r"(?P<actor>(?:我国|中国)央行)连续(?P<number>[1-9]\d*)个月(?P<action>购金)")
_MONTH_COMPARISON = re.compile(
    rf"(?P<region>印度|马来西亚)(?P<month>{_MONTH})(?P<metric>毛?棕榈油(?:进口量|产量))"
    rf"(?P<estimate>预计)?较前月(?P<verb>增长|下降)(?P<number>{_NUMBER})%"
)
_RATE_ENDPOINT = re.compile(
    rf"(?P<metric>C3PDH装置开工率|平均时薪同比增速)(?:降|升|降低|提高|放缓|回调)至(?P<number>{_NUMBER})%"
)
_ZERO_WARRANTS = re.compile(r"截至上周末[，,](?P<metric>郑州白砂糖仓单)为(?P<number>0)张")
_REUTERS_SCOPE = re.compile(
    rf"(?P<proof>据(?P<source>[^。；，]{{2,12}}?)对[^。；]{{3,55}}的调查预估中值显示[，,]"
    rf"(?P<region>印度|马来西亚)(?P<month>{_MONTH})(?:毛?棕榈油库存)预计[^。；]{{4,100}}。"
    rf"调查中值显示[，,])$"
)
_US_LABOR_SCOPE = re.compile(
    rf"(?P<proof>美国(?P<month>{_MONTH})非农就业人数[^。；]{{3,100}}[；;]"
    rf"(?:与此同时[，,])?失业率[^。；]{{2,80}}[；;])$"
)
_DATA_SCOPE = re.compile(
    rf"(?P<proof>(?:根据|据)(?P<source>[\u3400-\u9fff]{{2,12}}?)数据[，,]"
    rf"(?P<cutoff>{_DAY})[，,]需求端[^。；，]{{2,15}}[，,])$"
)
_AMBIGUOUS = re.compile(r"如果|假设|若|一旦|不及|并未|尚未|不再|逾|不足|以上|以下|超过")
_NATIVE = {"native_block", "native_adjacent_blocks", "native_multi_blocks"}


@dataclass(frozen=True)
class Source:
    quote: str
    matched: str
    prefix: str


def _text(value):
    return normalize_binding_text(value or "").replace("％", "%")


def _source(row, evidence, page):
    quote = _text(row.get("quote")).rstrip("。！？")
    statement = _text(row.get("statement")).rstrip("。！？")
    if (
        not quote or quote != statement or not evidence or not evidence.get("bboxes")
        or evidence.get("page_number") != page.get("page_number")
        or evidence.get("source_kind") not in _NATIVE
    ):
        return None
    matched = _text(evidence.get("matched_text"))
    if matched.count(quote) != 1:
        return None
    current = bind_quote_to_page(row.get("quote"), page)
    if not current or any(current.get(key) != evidence.get(key) for key in ("block_ids", "bboxes")):
        return None
    blocks = [block for block in page.get("blocks", ()) if block.get("bbox") and block.get("text")]
    if _text("".join(block["text"] for block in blocks)).count(quote) != 1:
        return None
    ids = list(evidence.get("block_ids", ()))
    windows = []
    for chain in _native_column_flows(blocks):
        keys = [block.get("id") for block in chain]
        if ids and ids[0] in keys:
            index = keys.index(ids[0])
            if keys[index:index + len(ids)] == ids:
                windows.append(_text("".join(block["text"] for block in chain[max(0, index - 3):index + len(ids)])))
    context = {window.split(quote, 1)[0][-270:] for window in windows if window.count(quote) == 1}
    prefix = next(iter(context)) if len(context) == 1 else matched.split(quote, 1)[0][-270:]
    local_prefix = re.split(r"[。！？；;]", prefix)[-1]
    if _AMBIGUOUS.search(quote) or re.search(r"若|假设|如果|一旦|并未", local_prefix):
        return None
    return Source(quote, matched, prefix)


def _scalar(row, number, unit, direction=1):
    try:
        value = Decimal(number)
        raw = _text(row.get("raw_value_text"))
        if not raw or raw not in {number, number + unit}:
            return False
        return (
            Decimal(str(row.get("value"))) == value * direction
            and row.get("unit") == unit
        )
    except InvalidOperation:
        return False


def _plain_observation(row):
    return (
        row.get("kind") == "observed" and not row.get("asof")
        and not row.get("source_name") and row.get("source_role") in {None, "unknown"}
    )


def _has_no_comparison(row):
    return row.get("comparison_kind") in {None, "unknown"} and not row.get("comparison_basis_text")


def _contract_return(row, source, page, pages):
    match = _CONTRACT_RETURN.fullmatch(source.quote)
    if (
        not match or row.get("measure_type") != "qualitative_state" or not _has_no_comparison(row)
        or row.get("metric_category") != "price" or row.get("kind") != "observed"
    ):
        return None
    label = match["label"]
    subject = _text(row.get("subject"))
    # Only the immediate main-contract qualifier can separate the same printed product and contract code.
    simplified = re.sub(r"主力(?=\d{3,4}合约$)", "", label)
    base = label.removesuffix("主力合约")
    metric = _text(row.get("metric"))
    if subject not in {label, simplified} and not (subject == base and base in PRODUCT_CATALOG):
        return None
    if metric not in {owner + tail for owner in {subject, label} for tail in ("价格变化", "涨跌幅", "跌幅", "涨幅")}:
        return None
    direction = -1 if match["verb"] == "下跌" else 1
    if (direction < 0 and metric.endswith("涨幅") or direction > 0 and metric.endswith("跌幅")
            or not _scalar(row, match["number"], "%", direction)):
        return None
    prefix = re.split(r"[。！？；;]", source.prefix)[-1]
    lead = prefix + source.quote[:match.start("number")]
    period = _text(row.get("period_text"))
    if period and period not in lead:
        return None
    if not _supported_date(row, page, pages, lead, lead) or not _supported_source(row, page, pages, lead):
        return None
    return {"measure_type": "relative_change"}, prefix + source.quote


def _duration(row, source):
    match = _DURATION.fullmatch(source.quote)
    if (
        not match or row.get("measure_type") != "qualitative_state" or not _plain_observation(row)
        or not _has_no_comparison(row) or row.get("period_text")
        or row.get("subject") not in {match["actor"], match["actor"] + match["action"]}
        or _text(row.get("metric")) not in {"央行购金连续月份", match["actor"] + "连续购金时长"}
        or not _scalar(row, match["number"], "个月")
    ):
        return None
    return {"measure_type": "level"}, source.quote


def _month_comparison(row, source):
    match = _MONTH_COMPARISON.fullmatch(source.quote)
    if (
        not match or row.get("measure_type") != "relative_change" or row.get("asof")
        or row.get("comparison_kind") != "mom" or row.get("comparison_basis_text") != "较前月"
        or row.get("subject") != "棕榈油" or row.get("metric") != match["region"] + match["metric"]
        or _text(row.get("period_text")) != match["month"] or row.get("kind") != "estimate"
    ):
        return None
    direction = -1 if match["verb"] == "下降" else 1
    if not _scalar(row, match["number"], "%", direction):
        return None
    source_name = _text(row.get("source_name"))
    if row.get("source_role") not in {"cited_source", "unknown"} or not source_name:
        return None
    direct = re.search(re.escape(source_name) + r"数据显示[，,]$", source.prefix)
    inherited = _REUTERS_SCOPE.search(source.prefix)
    if direct:
        proof = direct[0]
    elif inherited and inherited["source"] == source_name and (
        inherited["region"] == match["region"] and inherited["month"] == match["month"] and match["estimate"]
    ):
        proof = inherited["proof"]
    else:
        return None
    return {}, proof + source.quote


def _rate_endpoint(row, source):
    match = _RATE_ENDPOINT.fullmatch(source.quote)
    if (
        not match or row.get("measure_type") != "level" or row.get("asof")
        or row.get("kind") != "observed" or not _scalar(row, match["number"], "%")
    ):
        return None
    if match["metric"] == "C3PDH装置开工率":
        scope = _DATA_SCOPE.search(source.prefix)
        if (
            not scope or _text(row.get("metric")) != match["metric"] or row.get("subject") not in {"液化气", "C3 PDH装置"}
            or _text(row.get("period_text")) != scope["cutoff"] or row.get("source_name") != scope["source"]
            or row.get("source_role") != "data_producer"
            or (row.get("comparison_kind"), row.get("comparison_basis_text")) != ("wow", "环比上周")
            or not re.search(r"^，环比上周-\d+(?:\.\d+)?pct", source.matched.split(source.quote, 1)[1])
        ):
            return None
        patch = {"subject": "C3 PDH装置", "comparison_kind": "unknown", "comparison_basis_text": None}
        return patch, scope["proof"] + source.quote

    scope = _US_LABOR_SCOPE.search(source.prefix)
    if (
        not scope or not _plain_observation(row) or row.get("subject") != "美国平均时薪"
        or _text(row.get("metric")) != "平均时薪增速" or _text(row.get("period_text")) != scope["month"]
        or (row.get("comparison_kind"), row.get("comparison_basis_text")) != ("yoy", "同比")
    ):
        return None
    # YoY describes which rate hit the stated level. It does not compare the
    # latest rate with the previous rate.
    patch = {"metric": "美国平均时薪同比增速", "comparison_kind": "unknown", "comparison_basis_text": None}
    return patch, scope["proof"] + source.quote


def _zero_warrants(row, source):
    match = _ZERO_WARRANTS.fullmatch(source.quote)
    if (
        not match or not _plain_observation(row) or row.get("measure_type") != "qualitative_state"
        or not _has_no_comparison(row) or row.get("metric") != match["metric"]
        or row.get("subject") not in {"白糖仓单", "郑州白砂糖仓单"}
        or row.get("period_text") != "截至上周末" or not _scalar(row, "0", "张")
    ):
        return None
    return {"measure_type": "level"}, source.quote


def _metadata_anchors(row, page, pages, span):
    """Capture the separately bound masthead used for a partial observation date or publisher."""
    anchors = []
    cover = pages.get(1, page)
    issue = _issue_date(page, pages) if row.get("asof") and not _METADATA_FULL_DATE.search(span) else None
    if issue:
        for source in (cover,) if cover is page else (cover, page):
            for block in source.get("blocks", ()):
                if not block.get("bbox") or block["bbox"][1] > 0.28:
                    continue
                for line in (block.get("text") or "").splitlines():
                    hit = _METADATA_FULL_DATE.search(_text(line))
                    if not hit:
                        continue
                    parts = tuple(int(number) for number in hit.groups() if number)
                    if parts != (issue.year, issue.month, issue.day):
                        continue
                    bound = bind_quote_to_page(line, source)
                    if bound and block["id"] in bound.get("block_ids", []):
                        anchors.append({"kind": "edition_date", "value": issue.isoformat(), "quote": line, "evidence": bound})
                        break
                if anchors:
                    break
            if anchors:
                break
        if not anchors:
            return None
    if row.get("source_role") == "report_publisher":
        publisher = _text(row.get("source_name"))
        body = next((line for block in cover.get("blocks", ()) if block.get("bbox") and block["bbox"][1] <= 0.21
                     for line in (block.get("text") or "").splitlines() if publisher and publisher in _text(line)), None)
        bound = bind_quote_to_page(body, cover) if body else None
        if not bound or not bound.get("bboxes"):
            return None
        anchors.append({"kind": "publisher", "value": row["source_name"], "quote": body, "evidence": bound})
    return anchors


def decision(row, evidence, page, pages):
    """Return edits plus the separately bound source span proving the whole claim."""
    source = _source(row, evidence, page)
    if source is None:
        return None
    rules = {
        "contract_return": lambda: _contract_return(row, source, page, pages),
        "duration": lambda: _duration(row, source),
        "explicit_prior_month": lambda: _month_comparison(row, source),
        "resulting_rate_level": lambda: _rate_endpoint(row, source),
        "zero_warrants_level": lambda: _zero_warrants(row, source),
    }
    for rule, apply in rules.items():
        candidate = apply()
        if candidate is None:
            continue
        fields, span = candidate
        bound = bind_quote_to_page(span, page)
        if not bound or not bound.get("bboxes") or bound.get("source_kind") not in _NATIVE:
            continue
        if _text(bound.get("matched_text")).count(span.rstrip("。！？")) != 1:
            continue
        anchors = _metadata_anchors(row, page, pages, span)
        if anchors is None:
            continue
        return {
            "fields": fields, "rule": rule, "rule_version": VERSION,
            "source_span": span, "evidence": bound, "metadata_anchors": anchors,
        }
    return None


def recover(row, evidence, page, pages):
    """Return a narrow field patch or an empty mapping for unresolved evidence."""
    result = decision(row, evidence, page, pages)
    return result["fields"] if result else {}
