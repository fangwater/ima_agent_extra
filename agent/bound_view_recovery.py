"""Field-local repairs shared by the extraction agent and archived page replay."""
from __future__ import annotations

import re

from .cached_view_evidence import bind_unique_cached_view_quote
from .historical_view_recovery import propose_metric_recovery, propose_quote_recovery
from .luna_digest_v2_router import bind_quote_to_page, compact_text, detect_page_products
from .luna_digest_v2_labels import PRODUCT_SYNONYMS
from .luna_digest_v2_contract import INVENTORY_GUARD_VERSIONS, NON_PRICE_DIRECTION_REPAIR_VERSION, VIEW_GUARD_V7, VIEW_GUARD_V10, SUPPLY_GUARD_VERSIONS
from .view_usage import bound_author_wording


def with_publisher_page(pages, pdf_sha):
    """Attach the host's same-document cover to local field checks only."""
    first = pages.get(1)
    if first is None:
        return pages
    cover = {key: first[key] for key in ("page_number", "blocks", "ocr") if key in first}
    cover["pdf_sha256"] = pdf_sha
    return {number: {**page, "pdf_sha256": pdf_sha, **({"publisher_page": cover} if number != 1 else {})}
            for number, page in pages.items()}


def balanced_price_assessment(view, evidence, products):
    """Both the quote and summary must express unresolved opposing market forces."""
    if (not evidence or not evidence.get("bboxes") or view.get("attribution_kind") != "author"
            or view.get("assertion_role") != "forecast_or_view" or view.get("condition_text")
            or view.get("stance_type") not in {"price_outlook", "fundamental_driver"}
            or view.get("price_implication") not in {"unknown", "range"}
            or view.get("price_direction") not in {None, "unknown", "range"}
            or view.get("direction") in {"up", "down"}):
        return False
    quote, statement = (compact_text(view.get(k) or "").rstrip("。；;") for k in ("quote", "statement"))
    balance = r"(?:多空分歧(?:明显|较大|加剧)?|多空交织|涨跌两难)(?:的?(?:态势|局面|格局))?$"
    if not all(re.search(balance, t) for t in (quote, statement)):
        return False
    source = compact_text(evidence.get("matched_text") or "")
    if source.count(quote) != 1:
        return False
    before, _, after = source.partition(quote)
    sentence = re.split(r"[。！？]", before)[-1] + quote + re.split(r"[。！？]", after)[0]
    if re.search(r"若|如果|不|未|没有|缓解|消退|收敛|此前|上周|昨日|曾|震荡|振荡|区间|盘整|整理|窄幅|宽幅|横盘|波动|箱体|拉锯|偏[强弱多空]|"
                 r"看[涨跌多空]|上涨|下跌|做[多空]|交易员|机构认为|市场人士|据.{1,12}称", sentence + statement):
        return False
    target = view.get("target_product")
    target = PRODUCT_SYNONYMS.get(target, target)
    names = set(detect_page_products({"text": quote}))
    return (bool(target) and not (set(detect_page_products({"text": statement})) - {target})
            and (names == {target} or (not names and set(products or ()) == {target}
                                      and set(detect_page_products({"text": source})) == {target})))


def _compatible_quote(row, proof):
    """A newly located quote cannot substantiate extra numbers or a changed speaker."""
    text = compact_text(proof["verbatim_quote"])
    statement = compact_text(row.get("statement") or "")
    numbers = r"[+-]?\d+(?:\.\d+)?(?:%|％)?"
    if set(re.findall(numbers, statement)) - set(re.findall(numbers, text)):
        return False
    if row.get("attribution_kind") == "author" and re.search(
        r"据.{1,18}(?:称|表示|认为|预计)|(?:贸易商|市场人士|受访者|交易员)(?:表示|认为|预计)", text
    ):
        return False
    source = compact_text(proof["matched_text"])
    if text in source:
        prefix = re.split(r"[。！？]", source.partition(text)[0])[-1]
        if re.search(r"如果|除非|一旦|此前|昨日|据.{0,18}(?:称|预计|认为)|(?:贸易商|交易员)(?:称|表示)|否认|并非", prefix):
            return False
    # A quote location alone cannot validate a previously ungrounded paraphrase.
    normalize = str.maketrans("，；：！？（）", ",;:!?()")
    summary = statement.translate(normalize).rstrip("。.")
    if summary and (summary == text.translate(normalize).rstrip("。.")
                    or (len(summary) >= 12 and summary in re.split(r"[。！？!?]", text.translate(normalize)))):
        return True
    if (row.get("attribution_kind") != "author" or row.get("condition_text")
            or row.get("price_implication") != "two_sided" or row.get("price_direction") not in {None, "unknown"}
            or row.get("stance_type") != "fundamental_driver" or "多空交织" not in summary):
        return False
    def balance_text(value):
        return (value.translate(normalize).translate(str.maketrans("", "", "“”「」")).removeprefix("当前")
                .replace("的核心矛盾在于", "").replace("的博弈", "博弈")
                .replace("呈现多空交织的格局", "多空交织").rstrip("。."))
    return (balance_text(text) == balance_text(statement)
            and set(detect_page_products({"text": text})) == {row.get("target_product")})


def strict_view_evidence(row, page):
    proof = bind_unique_cached_view_quote(row.get("quote") or "", page)
    if not proof or not _compatible_quote(row, proof):
        return None
    evidence = {key: value for key, value in proof.items() if key not in {"cached_source", "verbatim_quote"}}
    if compact_text(proof["verbatim_quote"]) != compact_text(row["quote"]):
        evidence.update(bound_quote=proof["verbatim_quote"], quote_normalization="source_glyphs")
    return evidence


def inventory_pressure_patch(row, page, products, version=VIEW_GUARD_V7):
    """Return the field changes and source audit used by fresh extraction and replay."""
    if row.get("topic_slot") != "inventory" or row.get("stance_type") != "fundamental_driver":
        return {}, []
    from .historical_view_recovery import INVENTORY_PRICE_PRESSURE_CODE, propose_inventory_price_pressure
    from .inventory_level_cell import inventory_level_pressure_fields

    proposal = inventory_level_pressure_fields(row, page)
    if proposal:
        fields, binding = proposal
        code = "bound_inventory_level_cell"
    else:
        fields = propose_inventory_price_pressure(row, page, products) or {}
        code, binding = INVENTORY_PRICE_PRESSURE_CODE, None
    changes = {key: value for key, value in fields.items() if row.get(key) != value}
    audit = [{"code": code, "rule_version": version, "field": key, "from": row.get(key),
              "to": value, **({"product_binding": binding} if binding else {})}
             for key, value in changes.items()]
    return changes, audit


def fundamental_driver_patch(row, page, products, version):
    """Return changed fields, their evidence, and any unresolved supply validation."""
    if version in SUPPLY_GUARD_VERSIONS and row.get("topic_slot") == "supply" and row.get("stance_type") == "fundamental_driver":
        from .supply_balance_effect import REPAIR_CODE as effect_code, is_supply_price_pressure_claim, supply_balance_patch
        from .supply_balance_only import REPAIR_CODE as balance_code, is_supply_balance_only_claim, supply_balance_only_patch
        for code, rule in ((effect_code, supply_balance_patch), (balance_code, supply_balance_only_patch)):
            options = {"persistent_surplus": True} if version == VIEW_GUARD_V10 and code == balance_code else {}
            proposal = rule(row, page, products, **options)
            if proposal:
                fields, binding = proposal
                changes = {k: v for k, v in fields.items() if row.get(k) != v}
                return changes, [{"code": code, "field": k, "from": row.get(k), "to": v,
                                  "rule_version": version, "source_binding": binding}
                                 for k, v in changes.items()], None
        if (row.get("assertion_role") == "forecast_or_view" and row.get("attribution_kind") == "author"
                and (is_supply_balance_only_claim(row, persistent_surplus=version == VIEW_GUARD_V10) or is_supply_price_pressure_claim(row))):
            return {}, [], "supply_balance_fields_not_bound"
        return {}, [], None
    fields, audit = inventory_pressure_patch(row, page, products, version)
    return fields, audit, None


def recover_view(record, page, pdf_sha256, report_products, *, view_guard_version,
                 view_repair_version=NON_PRICE_DIRECTION_REPAIR_VERSION):
    from .luna_digest_v2_contract import page_extraction_schema, project_page_extraction

    diagnostics = set(record.get("diagnostics") or ())
    if (not diagnostics or record["page_number"] != page["page_number"]
            or "supply_balance_fields_not_bound" in diagnostics):
        return None
    fields = page_extraction_schema()["properties"]["views"]["items"]["properties"]
    inputs = {key: record.get(key) for key in fields}
    changes = {}
    proof = None
    if "quote_not_found_on_page" in diagnostics:
        alternate = propose_quote_recovery(record, page)
        quote = (alternate or {}).get("quote", record["quote"])
        proof = bind_unique_cached_view_quote(quote, page)
        if not proof or not _compatible_quote(record, proof):
            return None
        original = bind_quote_to_page(record["quote"], page)
        changes["quote"] = (record["quote"] if original and
                            original.get("block_ids") == proof["block_ids"] and
                            original.get("bboxes") == proof["bboxes"] else proof["verbatim_quote"])
    item = {**record, **changes}
    if proof:
        item["evidence"] = proof
    driver_audit = []
    if "non_price_topic_cannot_assert_price_direction" in diagnostics:
        if view_guard_version in INVENTORY_GUARD_VERSIONS:
            driver_fields, driver_audit, diagnostic = fundamental_driver_patch(item, page, report_products, view_guard_version)
            if diagnostic:
                return None
            changes.update(driver_fields)
        if "price_direction" not in changes:
            changes.update(propose_metric_recovery(item, page, report_products) or {})
    if "trading_strategy_missing_action" in diagnostics:
        _, action = bound_author_wording(item)
        if action:
            changes["strategy_action"] = action
    if not changes:
        return None
    checked, = project_page_extraction(
        {"views": [{**inputs, **changes}]}, page, pdf_sha256, report_products=report_products,
        view_guard_version=view_guard_version, apply_evidence_repairs=False, view_repair_version=view_repair_version,
    )["views"]
    evidence = checked.get("evidence")
    if checked["diagnostics"] or not evidence or not evidence.get("bboxes"):
        return None
    if proof and (evidence.get("block_ids") != proof["block_ids"] or evidence.get("bboxes") != proof["bboxes"]):
        return None
    repairs = [*(record.get("code_repairs") or []), *driver_audit]
    for field, value in changes.items():
        if value != inputs[field] and not any(r["field"] == field for r in driver_audit):
            repairs.append({"code": "bound_view_recovery", "rule_version": view_guard_version,
                            "field": field, "from": inputs[field], "to": value})
    if proof:
        repairs.append({"code": "unique_quote_on_source_page", "rule_version": view_guard_version,
                        "block_ids": proof["block_ids"],
                        **({"cached_source": proof["cached_source"]} if "cached_source" in proof else {})})
    for entry in checked.get("code_repairs", []):
        if entry not in repairs:
            repairs.append(entry)
    return {**checked, "item_id": record["item_id"], "code_repairs": repairs,
            "evidence": {**evidence, "code_repairs": repairs}}
