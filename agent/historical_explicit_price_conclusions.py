"""Find explicit price conclusions inside archived fundamental-driver views."""

from functools import lru_cache
import re

from .bound_interval_claim import _literal_span
from .historical_driver_fields import retained_driver_fields
from .historical_single_fundamental_view import _author_anchor, _owner_pattern
from .historical_view_fields import _proof, _text
from .luna_digest_v2_contract import VIEW_GUARD_V10, page_extraction_schema, project_page_extraction
from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS
from .luna_digest_v2_router import detect_page_products
from .non_price_backlog_triage import DIAGNOSTIC

VERSION = "historical-explicit-price-conclusions-v1"
KIND_SEPARATED = "physical_driver_with_explicit_price_conclusion"
KIND_PRICE_ONLY = "explicit_price_conclusion_wrong_topic"
_FIELDS = tuple(page_extraction_schema()["properties"]["views"]["items"]["required"])
_NATIVE = {"native_block", "native_adjacent_blocks", "native_multi_blocks"}
_CUT = re.compile(r"[。！？!?；;]")
_SUBCLAUSE = re.compile(r"[。！？!?；;，,]")
_MARKET = r"期货(?:盘面|价格|价)?|现货(?:价格|价)|远月价格|近月价格|市场价格|盘面价格|期价|盘面|价格|价"
_TIME = r"短期内|短期|中期|长期|中长期|本周|下周|后市|后续|近期|未来|[0-9]{1,2}月(?:份)?"
_FORECAST = r"预计将|预计|料将|预计仍|或将|仍将|将会|仍将会|趋势上|有望|仍有望|可能|大概率|或|仍会|将|会"
_FLOW = r"维持|延续|保持|持续|继续|仍然|仍|再度|再次|进一步|小幅|大幅|震荡后|阶段性|延续性|高位|低位"
_LINK = r"从而|因此|因而|使得|导致|推动|将推动|带动|助推|拉动|支撑|令"
_PREDICATES = {
    "up": r"震荡(?:偏强|上行|走强|上涨)|偏强(?:运行|震荡)?|强势(?:运行|震荡)?|走强|上行|上涨|抬升|上扬|走高|攀升|回升|反弹|企稳回升|震荡反弹|偏强震荡运行",
    "down": r"震荡(?:偏弱|下行|走弱|下跌)|偏弱(?:运行|震荡)?|弱势(?:运行|震荡)?|承压(?:下行|走弱|运行)?|下行|下跌|回落|走弱|下探|下挫|走低|回调|重心下移|逐步回落|偏弱震荡运行",
    "range": r"(?:区间|高位|低位|宽幅|窄幅|横盘)?震荡(?:运行|整理)?|区间波动|横盘整理|震荡为主",
    "flat": r"持稳|持平|维持稳定|保持稳定|暂稳|平稳运行",
}
_IMPLICATION = {"up": "bullish", "down": "bearish", "range": "range", "flat": "neutral"}
_PHYSICAL = re.compile(r"供给|供应|产量|产能|减产|增产|检修|投产|开工|需求|消费|订单|采购|库存|累库|去库|仓单|利润|成本|加工费")
_BLOCKED = re.compile(
    r"若|如果|一旦|除非|前提|否则|未必|不排除|不会|不再|并非|尚未|"
    r"据|援引|报道称|表示|认为|预测显示|市场预期|市场预计|[“”「」]|"
    r"取决于|关注|风险提示|策略|建议|做多|做空|买入|卖出|套保|"
    r"昨日|昨夜|上周|上月|历史上|此前|曾|截至|已经"
)
_COUNTER = re.compile(r"^(?:但|不过|然而|相反|反之|除非|若|如果|仍有|也不排除)")
_AMOUNT = re.compile(r"(?:d[.、．]?d*|[一二三四五六七八九十]+)(?:元|美元|点|手|吨|%|％)|(?:区间|目标位)[：:]?[0-9]")
_MORE_PRICES = re.compile(r"价|盘面|看多|看空|多空|偏多|偏空|走强|走弱|震荡|涨|跌|上方|下方|回调|反弹|承压")
_CONTRACT = re.compile(r"(?:[A-Za-z]{1,2}[0-9]{3,4}|主力合约|[0-9]{1,2}月合约|近(?:月|端)合约|远(?:月|端)合约)")
_DRIVER_TOPIC = {"supply", "demand", "inventory", "cost_profit", "basis_spread", "other", "policy"}


@lru_cache(maxsize=512)
def _price_pattern(target):
    owner = _owner_pattern(target)
    results = "|".join(rf"(?P<{name}>{terms})" for name, terms in _PREDICATES.items())
    period = rf"(?P<period>{_TIME})"
    modal = rf"(?P<modal>{_FORECAST})"
    front = rf"(?:{period}?{modal}?|(?P<front_modal>{_FORECAST})(?P<front_period>{_TIME}))"
    return re.compile(
        rf"(?P<link>{_LINK})?{front}(?P<owner>{owner})?(?P<market>{_MARKET})"
        rf"(?P<tail_period>{_TIME})?(?P<tail_modal>{_FORECAST})?(?:(?:{_FLOW})){{0,3}}(?:{results})"
        r"(?:为主|格局|态势|趋势|概率较大)?",
        re.IGNORECASE,
    )


def _market_class(marker):
    if marker.startswith("现货"):
        return "spot"
    if marker.startswith(("盘面", "期")):
        return "futures"
    if marker.startswith("远月"):
        return "far_month"
    if marker.startswith("近月"):
        return "near_month"
    return "unspecified"


def _owner(row):
    return PRODUCT_SYNONYMS.get(row.get("target_product"), row.get("target_product"))


def _row_guard(row):
    return (
        row.get("review_status") == "needs_code_repair" and row.get("diagnostics") == [DIAGNOSTIC]
        and row.get("topic_slot") in _DRIVER_TOPIC and row.get("stance_type") in {"fundamental_driver", "price_outlook"}
        and row.get("assertion_role") == "forecast_or_view" and row.get("attribution_kind") == "author"
        and not row.get("condition_text") and row.get("strategy_action") in {None, "none"}
        and not any(row.get(key) for key in (
            "contract", "entry_zone", "stop_loss", "target_zone", "long_leg", "short_leg", "horizon_start", "horizon_end",
        ))
        and row.get("price_level") in {None, "unknown"}
        and row.get("price_direction") in _IMPLICATION
    )


def _claims_in_quote(text, target, sole_report):
    pattern = _price_pattern(target)
    hits = []
    for sentence in _CUT.split(text):
        if _BLOCKED.search(sentence):
            continue
        clauses = [clause for clause in re.split(r"[，,]", sentence) if clause]
        current = []
        for clause in clauses:
            match = pattern.fullmatch(clause)
            lead = ""
            if not match:
                for link in re.finditer(_LINK, clause):
                    left = clause[:link.start()]
                    if _PHYSICAL.search(left) and (possible := pattern.fullmatch(clause[link.start():])):
                        match, lead = possible, left
                        break
            if not match or ((match["period"] or match["front_period"]) and match["tail_period"]) or ((match["modal"] or match["front_modal"]) and match["tail_modal"]):
                continue
            period = match["period"] or match["front_period"] or match["tail_period"] or ""
            outlook = match["modal"] or match["front_modal"] or match["tail_modal"] or ""
            if not (period or outlook or match["link"]):
                inherited = re.fullmatch(rf"(?P<period>{_TIME})(?:来看|看|展望)", clauses[0])
                if not inherited or clause == clauses[0]:
                    continue
                period = inherited["period"]
            products = set(detect_page_products({"text": sentence}))
            if not match["owner"] and not (products == {target} and match["link"] or sole_report and not products - {target}):
                continue
            if not match["owner"] and match["market"] == "价":
                continue
            direction = next(name for name in _PREDICATES if match[name])
            current.append({
                "literal": match[0], "sentence": sentence, "direction": direction,
                "market": _market_class(match["market"]), "period": period,
                "market_literal": match["market"], "explicit_owner": match["owner"],
                "modal": outlook, "predicate": match[direction], "causal_marker": match["link"],
                "physical_context": [other for other in clauses if other != clause] + ([lead] if lead else []),
            })
        hits.extend(current)
    return hits


def focal_surface(row, products):
    if not _row_guard(row):
        return "unsupported_row", None
    evidence = row.get("evidence") or {}
    if evidence.get("source_kind") not in _NATIVE or not evidence.get("bboxes"):
        return "not_native", None
    target = _owner(row)
    if target not in PRODUCT_CATALOG:
        return "unresolved_product", None
    quote = _text(row.get("quote"))
    if not 6 <= len(quote) <= 500 or not re.search(_MARKET, quote):
        return "no_explicit_market", None
    sole_report = set(PRODUCT_SYNONYMS.get(p, p) for p in (products or ())) == {target}
    parts = _claims_in_quote(quote, target, sole_report)
    if len(parts) != 1:
        return "no_unique_price_conclusion", None
    price, = parts
    if price["direction"] != row["price_direction"] or row.get("price_implication") not in {
        "unknown", _IMPLICATION[price["direction"]],
    }:
        return "archived_direction_conflicts", None
    statement = _text(row.get("statement"))
    other_prices = _claims_in_quote(statement, target, sole_report)
    if any(any(price[k] != other[k] for k in ("direction", "market", "period")) for other in other_prices):
        return "statement_price_conflicts", None
    if not _PHYSICAL.search(quote.replace(price["literal"], "", 1)) and not _PHYSICAL.search(statement):
        if not other_prices:
            return "statement_market_scope_unresolved", None
        return "price_only_scope", {"price": price, "stated": other_prices, "sole_report": sole_report}
    # The original fields and statement remain on the driver row. A separately
    # sourced price view need not inherit wording the original model supplied.
    return "hybrid_scope", {"price": price, "stated": other_prices, "sole_report": sole_report}


_FUTURE_PHYSICAL = re.compile(r"(?:未来|后续|后期|短期|中期|长期|下周|即将|预计|有望|仍将|终将)")
_PROSE_LEAD = re.compile(r"^(?:[◆●■]?(?:本周展望|后市研判|价格展望|观点展望)|展望后市)[:：]")


def _forward_price_scope(price, full_sentence):
    if price["period"] or price["modal"]:
        return True
    return bool(price["causal_marker"] and (
        any(_FUTURE_PHYSICAL.search(clause) and _PHYSICAL.search(clause) for clause in price["physical_context"])
        or _PROSE_LEAD.match(full_sentence)
    ))


def _starts_complete_prose(text):
    first = _SUBCLAUSE.split(text, maxsplit=1)[0]
    return len(first.lstrip("◆●■")) >= 3 or first in {"因此", "综上", "因而", "为此", "目前", "近期", "短期"}

_PERIOD_BUCKETS = {"短期": "short_term", "短期内": "short_term", "本周": "short_term", "下周": "short_term",
                   "中期": "medium_term", "长期": "long_term", "中长期": "long_term"}


def _proven_quote(row, page, physical):
    if physical.rotation:
        return None
    archive = row.get("evidence") or {}
    proof = _proof(row, page, archive)
    if not proof or proof["source_kind"] != archive.get("source_kind"):
        return None
    if _text(proof["matched_text"]) != _text(archive.get("matched_text")):
        return None
    whole = _text(proof["matched_text"])
    quote = _text(row["quote"])
    width, height = physical.rect.width, physical.rect.height
    source_boxes = [
        physical.get_textbox((x0 * width - .35, y0 * height - .35, x1 * width + .35, y1 * height + .35))
        for x0, y0, x1, y1 in proof["bboxes"]
    ]
    if whole.count(quote) != 1 or _text(physical.get_text()).count(quote) != 1 or _text("".join(source_boxes)) != whole:
        return None
    return proof


def _focal_boundary(whole, literal, focal):
    quote = literal.rstrip("。！？!?；;")
    if whole.count(quote) != 1 or quote.count(focal) != 1:
        return None
    before, _, after = whole.partition(quote)
    if before and not _CUT.fullmatch(before[-1]) or after and not _CUT.fullmatch(after[0]):
        return None
    previous = _CUT.split(before.rstrip("。！？!?；;"))[-1]
    following = _CUT.split(after.lstrip("。！？!?；;"))[0]
    if _BLOCKED.search(previous) or _COUNTER.match(following):
        return None
    if _BLOCKED.search(quote) or not _starts_complete_prose(quote):
        return None
    return previous, following


def _source_sentence(whole, focal):
    if whole.count(focal) != 1:
        return None
    before, _, after = whole.partition(focal)
    prefix = _CUT.split(before)[-1]
    continuation = re.match(r"(?P<phrase>[^。！？!?；;]*)(?P<stop>[。！？!?；;])", after)
    if not continuation:
        return None
    return prefix + focal + continuation[0]



def _table_contaminated(evidence, page):
    if page.get("inline_view_tables") and not page.get("tables"):
        return True
    for bbox in evidence["bboxes"]:
        for table in page.get("tables", ()):
            box = table.get("bbox")
            if box and min(box[3], bbox[3]) > max(box[1], bbox[1]) and (
                min(box[2], bbox[2]) > max(box[0], bbox[0]) or 0 <= bbox[0] - box[2] <= .05
            ):
                return True
    return False


def _price_candidate(row, quote, price, scope):
    direction = price["direction"]
    period = price["period"]
    prior_period = _text(row.get("horizon_text"))
    if period:
        if prior_period != period or row.get("horizon_bucket") not in {_PERIOD_BUCKETS.get(period), "unspecified"}:
            return None
    elif prior_period or row.get("horizon_bucket") != "unspecified":
        return None
    source = _text(quote)
    if price["market"] in {"far_month", "near_month"}:
        return None
    if _CONTRACT.search(price["sentence"]) or _AMOUNT.search(price["literal"]):
        return None
    if scope == "price_only_scope" and (len(_claims_in_quote(source, _owner(row), True)) != 1
            or _SUBCLAUSE.split(source.rstrip("。！？!?；;")) != [price["literal"]]):
        return None
    # The full original literal keeps the premise and limitations with the
    # priced outcome. Archived driver fields stay on their original row.
    raw = {key: row.get(key) for key in _FIELDS}
    return {
        **raw, "stance_type": "price_outlook", "topic_slot": "price", "direction": direction,
        "metric_direction": direction, "price_direction": direction, "price_implication": _IMPLICATION[direction],
        "subject": (price["explicit_owner"] or "") + price["market_literal"],
        "statement": row["statement"] if scope == "price_only_scope" else quote.strip().replace("\n", ""),
        "quote": quote,
        **retained_driver_fields(row, source, assessment=price["literal"]),
    }


def analyze(row, page, report_products, physical, pages, digest, *,
            surface=focal_surface, claims=_claims_in_quote, rule_version=VERSION):
    scope, parsed = surface(row, report_products)
    if not parsed:
        return scope, None
    proof = _proven_quote(row, page, physical)
    if not proof:
        return "physical_source_binding_unproved", None
    if _table_contaminated(proof, page):
        return "table_rating_scope", None
    details = parsed["price"]
    full = _text(proof["matched_text"])
    quote = _text(row["quote"])
    boundary = _focal_boundary(full, quote, details["sentence"])
    literal_quote = row["quote"]
    checked_proof = proof
    if boundary is None and scope == "hybrid_scope":
        sentence = _source_sentence(full, details["literal"])
        if not sentence or _focal_boundary(full, sentence, sentence.rstrip("。！？!?；;")) is None:
            return "focal_boundary_or_attribution_unresolved", None
        conclusions = claims(sentence, _owner(row), parsed["sole_report"])
        if len(conclusions) != 1 or any(
            conclusions[0][key] != details[key] for key in ("literal", "direction", "market", "period")
        ):
            return "expanded_scope_changes_price_conclusion", None
        exact_sentence = _literal_span(sentence, page)
        checked = _proof({**row, "quote": exact_sentence}, page) if exact_sentence else None
        if not checked or not set(checked["block_ids"]) <= set(proof["block_ids"]):
            return "expanded_source_not_uniquely_bound", None
        details, literal_quote, checked_proof = conclusions[0], exact_sentence, checked
    elif boundary is None:
        return "focal_boundary_or_attribution_unresolved", None
    if details["causal_marker"] and not _PHYSICAL.search("".join(details["physical_context"])):
        return "causal_antecedent_unproved", None
    if not _forward_price_scope(details, _text(literal_quote)):
        return "observed_price_move_or_horizon_unproved", None
    if _author_anchor(row.get("attribution_name"), pages) is None:
        return "author_unproved", None
    exact_price = _literal_span(details["literal"], page)
    focal = _proof({**row, "quote": exact_price}, page) if exact_price else None
    if not focal or not set(focal["block_ids"]) <= set(proof["block_ids"]):
        return "exact_price_geometry_unproved", None
    if scope == "hybrid_scope" and not _PHYSICAL.search(quote.replace(details["literal"], "", 1)):
        return "physical_context_not_in_original_quote", None
    raw = _price_candidate(row, literal_quote, details, scope)
    if not raw:
        return "forecast_horizon_or_supplemental_scope_unproved", None
    candidate, = project_page_extraction(
        {"views": [raw]}, page, digest,
        report_products=report_products, view_guard_version=VIEW_GUARD_V10, apply_evidence_repairs=False,
    )["views"]
    if candidate["diagnostics"] or any(candidate.get(key) != value for key, value in raw.items()):
        return "ordinary_projection_retains_issues", {"diagnostics": candidate["diagnostics"],
                                                        "mutable_fields": [key for key in raw if candidate.get(key) != raw[key]]}
    if any(candidate["evidence"].get(key) != checked_proof.get(key) for key in ("page_number", "source_kind", "block_ids", "bboxes")):
        return "ordinary_projection_changes_source", None
    return "price_candidate_pending_review", {
        "rule_version": rule_version, "classification": KIND_PRICE_ONLY if scope == "price_only_scope" else KIND_SEPARATED,
        "source_evidence": proof, "focal_evidence": focal, "source_scope": parsed, "price_literal": exact_price,
        "final_price_scope": details,
        "candidate": {**candidate, "review_status": "review_required",
                      "review_reason": "explicit_market_conclusion_awaiting_independent_review"},
    }


def admitted_reference(row, other, page, physical, report_products):
    """Link two claims through the same uniquely printed price predicate."""
    if (
        other.get("page_number") != row.get("page_number") or other.get("item_id") == row.get("item_id")
        or other.get("review_status") not in {"verified", "code_validated"} or other.get("diagnostics")
        or other.get("topic_slot") != "price" or other.get("stance_type") != "price_outlook"
        or _owner(other) != _owner(row)
        or any(row.get(key) != other.get(key) for key in (
            "price_direction", "price_implication", "assertion_role", "attribution_kind", "attribution_name",
            "horizon_text", "horizon_start", "horizon_end", "horizon_bucket", "condition_text", "contract",
        ))
    ):
        return None
    scope, parsed = focal_surface(row, report_products)
    if not parsed:
        return None
    focal = parsed["price"]
    if not _forward_price_scope(focal, _text(row["quote"])):
        return None
    if not any(
        f["literal"] == focal["literal"]
        and f["sentence"] == focal["sentence"]
        for f in _claims_in_quote(_text(other["quote"]), _owner(row), parsed["sole_report"])
    ):
        return None
    a = _proven_quote(row, page, physical)
    b = _proven_quote(other, page, physical)
    if not a or not b or _table_contaminated(a, page) or _table_contaminated(b, page):
        return None
    whole = _text(a["matched_text"])
    if whole != _text(b["matched_text"]) or _focal_boundary(whole, _text(row["quote"]), focal["sentence"]) is None:
        return None
    if _focal_boundary(whole, _text(other["quote"]), focal["sentence"]) is None:
        return None
    literal = _literal_span(focal["literal"], page)
    evidence = _proof({"quote": literal}, page) if literal else None
    if not evidence or not set(evidence["block_ids"]) <= set(a["block_ids"]) & set(b["block_ids"]):
        return None
    exact = all(
        row.get(key) == other.get(key)
        for key in _FIELDS if key not in {"topic_slot", "stance_type", "subject"}
    )
    return {
        "rule_version": VERSION, "relationship": "same_price_only_claim" if exact and scope == "price_only_scope"
        else "same_bound_price_conclusion",
        "pending_item_id": row["item_id"], "admitted_item_id": other["item_id"],
        "admitted_review_status": other["review_status"], "price_literal": literal, "price_evidence": evidence,
        "pending_binding": a, "admitted_binding": b,
    }
