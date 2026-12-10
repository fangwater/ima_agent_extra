"""Reconcile a closed printed assertion with its metric or market, pending review."""

from collections import defaultdict
from hashlib import sha256 as hash_bytes
import re

import pymupdf

from . import native_coverage_byline, native_driver_projection as original
from . import (
    native_additional_market_v2, native_balance_prose_v2, native_market_prose_v2,
    native_metric_clause_v2, native_physical_prose_v2, native_driver_verdict_v2, native_market_limits_v2,
)
from .native_driver_coverage_review import scope_lines
from .historical_view_fields import _text
from .luna_digest_v2_labels import PRODUCT_SYNONYMS
from .luna_digest_v2_router import detect_page_products
from .luna_digest_v2_contract import VIEW_GUARD_V10, project_page_extraction
from .native_driver_eligibility import eligible_state
from .paths import local_path, sha256
from .prepare import PYMUPDF_LOCK

VERSION = "native-driver-coverage-v2"
RULES = (
    native_market_prose_v2, native_physical_prose_v2, native_additional_market_v2, native_metric_clause_v2,
    native_balance_prose_v2, native_driver_verdict_v2, native_market_limits_v2,
)


def screen_rules(row, products):
    if not eligible_state(row) or original.has_receipt(row):
        return [], {"eligibility": "outside_unresolved_driver_scope"}
    matches, misses = [], {}
    for rule in RULES:
        reason, reading = rule.surface(row, products)
        if reading:
            matches.append(rule)
        else:
            misses[rule.VERSION] = reason
    return matches, misses


def applicable(row, products):
    return screen_rules(row, products)[0]


_ORDER = re.compile(r"做[多空]|[买卖]入?套保|卖出|买入|逢[低高][买卖]|套利|对冲|多(?:单|头头寸)|空(?:单|头头寸)|(?:做)?多[A-Za-z0-9\u4e00-\u9fff]{1,12}空[A-Z]{1,5}")
_CURVE = re.compile(r"近[强弱]远[弱强]|正套|反套|近远月价差|月间价差")
_OVERSEAS_MARKET = re.compile(r"(?:美|欧|韩|日|泰|印)国市场|欧洲|西欧|北美|东南亚地区|海外市场|外盘|美盘|伦敦市场|美豆油|马棕|CBOT|LME|ICE期", re.I)
_DOMESTIC_MARKET = re.compile(r"国内|境内|内盘|国内外|内外盘|沪[铜铝锡锌镍银金]|郑[糖棉麦]")


def scope_issue(row, fields, proof):
    quote = _text(fields["quote"])
    semantics = proof.get("semantics") or {}
    product = PRODUCT_SYNONYMS.get(row["target_product"], row["target_product"])
    if row.get("attribution_kind") == "author" and re.search(
        r"(?:(?:分析|知情|业内|相关|行业)人士|专家|消息人士)(?:普遍|亦)?(?:指出|分析|认为|预计|称)|消息未经证实|有消息(?:称|指出)", quote
    ):
        return "quoted_third_party_judgment"
    if fields["strategy_action"] in (None, "none") and _ORDER.search(quote):
        return "unrepresented_position_or_strategy_in_prose"
    if fields["topic_slot"] != "basis_spread" and _CURVE.search(quote):
        return "unrepresented_relative_market_in_prose"
    if fields["price_implication"] not in (None, "unknown"):
        if _OVERSEAS_MARKET.search(quote) and not _DOMESTIC_MARKET.search(quote):
            return "distinct_foreign_pricing_scope"
        if semantics.get("needs_scope"):
            summary = _text(row.get("statement"))
            aggregate = re.findall(r"油脂|油料|贵金属|有色金属|黑色系|煤化工|农产品", summary)
            if (set(detect_page_products({"text": summary})) - {product}
                    or any(name != product and re.search(name + r"(?:板块|市场|盘面|价格|期价|行情)", summary)
                           for name in aggregate)):
                return "implicit_price_has_competing_summary_subject"
        if (semantics.get("kind") == "direction" and not semantics.get("modal")
                and re.search(r"主要(?:是)?因[为于]|主要原因|回顾|究其原因", semantics.get("sentence", ""))):
            return "observed_move_with_retrospective_explanation"
    elif re.search(r"跟[涨跌]|(?:市场|盘面|现货|期货|行情)(?:表现)?(?:最[强弱]|弱稳|偏[强弱])|"
                   r"表现(?:最[强弱]|弱于|强于)|(?:短期|长期|中期)(?:预期)?向[好坏]|涨势|跌势|磨底|筑底|见顶|"
                   r"高低硫结构.{0,6}承压|(?:现货|市场)(?:仍|将|或|处于|有所|持续|整体){0,4}承压|"
                   r"对.{1,12}市场(?:带来|构成|形成).{0,5}(?:支撑|压力)|下跌趋势|下降趋势末端", quote):
        return "unrepresented_market_move_in_metric_prose"
    return None


def proposal(row, page, physical, products, digest, *, active):
    rules = applicable(row, products)
    if not rules:
        return "no_supported_source_reading", None
    reason = "no_bound_source_reading"
    proven = []
    for rule in rules:
        reason, decision = rule.analyze(row, page, physical, products)
        if decision:
            proven.append((rule, decision))
    if not proven:
        return reason, None
    if len(proven) > 1:
        # Multiple implementations may prove the same interpretation. Never
        # choose between distinct outcomes by registry order or regex length.
        axis = ("topic_slot", "stance_type", "price_direction", "metric_direction", "price_level", "price_implication",
                "horizon_text", "condition_text")
        axes = {tuple(proof["fields"].get(key, row.get(key)) for key in axis) for _, proof in proven}
        if len(axes) != 1:
            return "competing_source_interpretations", None
    rule, proof = proven[0]
    if (proof.get("admission") is not False or proof["rule_version"] != rule.VERSION
            or proof["fields"].keys() - set(original._FIELDS)):
        raise ValueError("Unexpected native coverage decision")
    fields = {**{k: row.get(k) for k in original._FIELDS}, **proof["fields"]}
    axes = ("topic_slot", "stance_type", "price_direction", "price_implication", "price_level", "metric_direction", "direction")
    if row.get("review_status") == "ready_for_review" and all(row.get(k) == fields[k] for k in axes):
        return "existing_price_and_metric_fields_agree", None
    issue = scope_issue(row, fields, proof)
    if issue:
        return issue, None
    if fields == {k: row.get(k) for k in original._FIELDS}:
        return "no_extraction_fields_changed", None
    projected, = project_page_extraction(
        {"views": [fields]}, page, digest, report_products=products,
        view_guard_version=VIEW_GUARD_V10, apply_evidence_repairs=False,
    )["views"]
    if projected["diagnostics"] or projected["review_status"] != "ready_for_review":
        return "projection:" + ",".join(projected["diagnostics"]), None
    if any(projected.get(k) != value for k, value in fields.items()):
        return "reprojected_fields_differ", None
    bound = projected["evidence"]
    archived = row["evidence"]
    if bound != proof.get("source_evidence", archived):
        return "reprojected_evidence_differs", None
    if bound != archived and (proof.get("archived_evidence") != archived or
                              not set(bound["block_ids"]).intersection(archived["block_ids"]) or
                              _text(row["quote"]).rstrip("。！？!?") not in _text(fields["quote"])):
        return "unprovable_quote_extension", None
    lines = original.painted_binding(physical, bound, fields["quote"])
    if not lines:
        return "original_painted_quote_unproved", None
    byline = None
    if row.get("attribution_name"):
        byline = native_coverage_byline.prove(row, physical, active)
        if not byline:
            return "specific_author_not_bound_to_original", None
    numbers = sorted({row["page_number"], *((byline or {}).get("support_pages", ()))})
    # These fields are the original independent-review protocol. Pin the new
    # decision separately so prior requests and their hashes stay reproducible.
    source = {"version": original.VERSION, "projection_version": VERSION, "pdf_sha256": digest,
              "page_number": row["page_number"], "rule": rule.VERSION, "byline": byline,
              "page_images": {str(n): hash_bytes(original._render(physical.parent[n-1])).hexdigest() for n in numbers},
              "visible_lines": lines, "decision": proof, "fields": fields, "evidence": bound, "admission": False}
    scope_numbers = {line["page_number"] for line in scope_lines(proof)}
    if not scope_numbers <= set(active):
        return "product_scope_outside_active_edition", None
    source["scope_page_images"] = {str(n): source["page_images"].get(str(n)) or
                                    hash_bytes(original._render(physical.parent[n-1])).hexdigest()
                                    for n in sorted(scope_numbers)}
    step = {"rule_version": original.VERSION, "source": source, "original_diagnostics": row["diagnostics"],
            "previous_fields": {k: row.get(k) for k in proof["fields"]}}
    return "source_bound", {**row, **projected, "item_id": row["item_id"], "review_status": "review_required",
                            "review_reason": original.REASON, "diagnostics": [original.pending_diagnostic(fields)],
                            "code_repairs": [*row.get("code_repairs", ()), step]}


def unique_claims(rows, edits):
    edits = original.no_collisions(rows, edits)
    siblings = defaultdict(list)
    for old in rows:
        row = edits.get(old["item_id"], old)
        siblings[row["page_number"], row["target_product"]].append(row)
    excluded = set()
    for iid, row in edits.items():
        if row.get("price_direction") in (None, "unknown") and row.get("price_implication") in (None, "unknown"):
            continue
        for other in siblings[row["page_number"], row["target_product"]]:
            if other["item_id"] == iid or other.get("review_status") in {"rejected", "excluded"}:
                continue
            if any(other.get(k) != row.get(k) for k in (
                "topic_slot", "stance_type", "subject", "price_direction", "price_implication",
                "horizon_bucket", "condition_text", "attribution_name", "contract",
            )):
                continue
            a, b = _text(row["quote"]), _text(other["quote"])
            if a and b and (a in b or b in a) and set(row["evidence"]["block_ids"]).intersection(
                (other.get("evidence") or {}).get("block_ids", ())
            ):
                excluded.add(iid)
    return {iid: row for iid, row in edits.items() if iid not in excluded}


def reconcile(rows, pages, pdf, digest, products):
    selected = [row for row in rows if row["page_number"] in pages and applicable(row, products)]
    if not selected:
        return rows
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Native coverage original PDF checksum differs")
    edits = {}
    with PYMUPDF_LOCK, pymupdf.open(path) as document:
        for row in selected:
            page = row["page_number"]
            if 1 <= page <= len(document):
                _, result = proposal(row, pages[page], document[page-1], products, digest, active=pages.keys())
                if result:
                    edits[row["item_id"]] = result
    unique = unique_claims(rows, edits)
    return [unique.get(row["item_id"], row) for row in rows]


def review_dependencies(rows):
    rows = list(rows)
    names = set(original.review_dependencies(rows))
    if any(row["code_repairs"][-1]["source"].get("projection_version") == VERSION for row in rows):
        names.update(("native_driver_coverage", "historical_native_driver_coverage", "native_market_prose_v2",
                      "native_physical_prose_v2", "native_additional_market_v2", "native_metric_clause_v2",
                      "native_driver_coverage_review", "native_coverage_byline",
                      "native_balance_prose_v2", "native_scope_binding", "native_single_report_scope_v2", "native_inline_chapter_scope",
                      "native_driver_verdict_v2", "native_market_limits_v2", "native_direction_claims",
                      "native_price_effect_claims", "native_metric_claims", "native_physical_forecasts"))
    return sorted(names)
