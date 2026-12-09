"""Evidence-bound repair for supply or balance judgments with no price call."""
from __future__ import annotations

import re

from .cached_view_evidence import bind_unique_cached_view_quote
from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS
from .luna_digest_v2_router import bind_quote_to_page, compact_text, detect_page_products

REPAIR_CODE = "bound_supply_balance_only"
_NATIVE = {"native_block", "native_adjacent_blocks", "native_multi_blocks"}
_TIME = r"(?:短期|中期|中长期|长期)"
_PRICE = re.compile(r"价格|期价|[油矿钢铜铝糖]价|行情|盘面|合约|反弹|涨|跌|偏空|偏多|利空|利多|看空|看多|承压|压制|支撑|托底|打压|做空|做多|空单|多单|上行空间|下行空间")
_UNSAFE = re.compile(r"若|如果|一旦|除非|假如|前提|但|不过|然而|虽然|尽管|并非|不是|不代表|不意味着|据|援引|称[：:]|表示|认为|调查|[“”()（）]|目录|免责声明")


def _canonical(value):
    return PRODUCT_SYNONYMS.get(value, value)


def _box(value):
    return (isinstance(value, (list, tuple)) and len(value) == 4
            and all(isinstance(x, (int, float)) for x in value)
            and 0 <= value[0] < value[2] <= 1 and 0 <= value[1] < value[3] <= 1)


def _claim_slots(text: str, names: set[str], *, persistent_surplus=False) -> dict | None:
    """Parse source and summary into comparable time, modality and strength slots."""
    aliases = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))
    if persistent_surplus:
        match = re.fullmatch(
            rf"(?:从)?(?P<time>{_TIME})(?:来看)?[,，]?(?:{aliases})"
            r"仍(?:是|为|处于)供需过剩(?:格局)?", text)
        if match:
            return {"kind": "persistent_surplus", "time": match["time"]}
    for match in re.finditer(aliases, text):
        before, after = text[:match.start()], text[match.end():]
        if before.endswith("我国") or not after.startswith(("短期", "中期", "中长期", "长期",
                                                         "供应", "供给", "供需", "平衡表")):
            return None
        if after.startswith("平衡表") and not before.endswith("全球"):
            return None
        if not (not before or before.endswith(("，", ",", "短期", "中期", "中长期",
                                                "长期", "长期看", "长期来看", "全球"))):
            return None
    for name in sorted(names, key=len, reverse=True):
        text = text.replace(name, "")
    high = re.fullmatch(
        rf"(?P<time>{_TIME})?(?:供应|供给)(?:维持)?高位(?P<expect>预期)?(?P<unchanged>不变)?"
        r"[，,](?P<wait>(?:需)?等待)?产业矛盾(?P<progress>进一步|继续)?(?:积累|累积)", text)
    if high:
        return {"kind": "supply_high_level", "time": high["time"],
                "expect": bool(high["expect"]), "unchanged": bool(high["unchanged"]),
                "wait": bool(high["wait"]), "progress": bool(high["progress"])}
    pressure = re.fullmatch(
        rf"(?P<time>{_TIME})?供应压力(?P<persist>依旧|仍)?(?P<strength>较大|大|偏高)"
        r"[，,](?:供需偏宽松格局(?P<or>或)?(?P<continue>继续)?(?P<verb>维持|延续)"
        r"|供需格局(?P<or_alt>或)?(?P<continue_alt>继续)?偏宽松)", text)
    if pressure:
        return {"kind": "loose_balance", "time": pressure["time"],
                "persist": bool(pressure["persist"]),
                "strength": "high" if pressure["strength"] in {"较大", "大"} else "elevated",
                "or": bool(pressure["or"] or pressure["or_alt"]),
                "continuation": bool(pressure["continue"] or pressure["verb"] in {"维持", "延续"}
                                     or pressure["continue_alt"])}
    comparative = re.fullmatch(
        r"(?P<time>长期来看|长期看|长期)[，,]?全球平衡表(?P<persist>依然|仍)?"
        r"(?:相对我国平衡表来看|相对我国平衡表|相对我国|相较我国平衡表|相较我国)略显过剩", text)
    if comparative:
        return {"kind": "relative_global_balance", "time": "长期",
                "comparison": "全球相较我国", "strength": "略显过剩",
                "persist": bool(comparative["persist"])}
    return None


def _compatible_slots(source: dict, summary: dict) -> bool:
    if source == summary:
        return True
    if source.get("kind") in {"loose_balance", "relative_global_balance"}:
        # Omitting an already stated persistence marker is a concise summary;
        # adding one to a source that lacked it invents a temporal assertion.
        return bool(source.get("persist") and not summary.get("persist")
                    and {k: v for k, v in source.items() if k != "persist"}
                    == {k: v for k, v in summary.items() if k != "persist"})
    return False


def _local_product_heading(page: dict, block_ids: list[str], target: str) -> dict | None:
    blocks = page.get("blocks", [])
    positions = [i for i, b in enumerate(blocks) if b.get("id") in block_ids]
    if not positions:
        return None
    first = min(positions)
    quote_box = blocks[first].get("bbox")
    if not _box(quote_box):
        return None
    headings = []
    for i in range(max(0, first - 4), first):
        block = blocks[i]
        bbox = block.get("bbox")
        if (not _box(bbox) or bbox[3] > quote_box[1] or quote_box[1] - bbox[3] > 0.16
                or not quote_box[0] <= (bbox[0] + bbox[2]) / 2 <= quote_box[2]):
            continue
        text = compact_text(block.get("text") or "")
        opening = re.search(r"【[^】]{0,16}(?:观点|展望|分析)[^】]{0,8}】([^，,。；;]{1,14})", text)
        section = text.rstrip("：:") if len(text) <= 10 else ""
        colon_heading = re.match(r"^[◆▶•]?([^：:]{1,10})[：:]", text)
        label = opening.group(1) if opening else colon_heading.group(1) if colon_heading else section
        products = {_canonical(label)} if _canonical(label) in PRODUCT_CATALOG else set(
            detect_page_products({"text": label})) if opening else set()
        if products:
            headings.append((i, block if products == {target} else None))
    if not headings or headings[-1][1] is None:
        return None
    _, block = headings[-1]
    return {"block_id": block.get("id"), "bbox": block.get("bbox"), "text": block.get("text")}


def _author_binding(page: dict, name: str, quote_y: float) -> dict | None:
    escaped = re.escape(compact_text(name))
    pattern = re.compile(r"(?:作者|研究员|分析师|撰稿人)[:：]?" + escaped + r"(?![\u4e00-\u9fff])")
    matches = []
    for block in page.get("blocks", []):
        bbox = block.get("bbox")
        if _box(bbox) and bbox[3] < min(quote_y, 0.25) and pattern.search(compact_text(block.get("text") or "")):
            matches.append(block)
    if len(matches) != 1:
        return None
    return {"block_id": matches[0].get("id"), "bbox": matches[0]["bbox"], "text": matches[0]["text"]}


def is_supply_balance_only_claim(record: dict, *, persistent_surplus=False) -> bool:
    """Classify the original quote alone for guarding older broad fallbacks."""
    if record.get("topic_slot") != "supply" or record.get("stance_type") != "fundamental_driver":
        return False
    target = _canonical(record.get("target_product"))
    if target not in PRODUCT_CATALOG:
        return False
    names = {target, *(n for n, canonical in PRODUCT_SYNONYMS.items() if canonical == target)}
    quote = compact_text(record.get("quote") or "").rstrip("。.!！")
    if not 12 <= len(quote) <= 100 or _PRICE.search(quote) or _UNSAFE.search(quote):
        return False
    slots = _claim_slots(quote, names, persistent_surplus=persistent_surplus)
    return bool(slots and (slots["kind"] != "supply_high_level"
                           or slots["expect"] and slots["unchanged"]))


def supply_balance_source_binding(record: dict, page: dict, products, *, persistent_surplus=False) -> dict | None:
    """Bind the complete original quote to one author-owned product and page.

    This gate deliberately ignores the model summary, tags and directional
    fields so callers can mark an otherwise admitted record pending when its
    source is sound but its interpretation is not.
    """
    if (not is_supply_balance_only_claim(record, persistent_surplus=persistent_surplus)
            or record.get("assertion_role") != "forecast_or_view"
            or record.get("attribution_kind") != "author"
            or record.get("page_number") not in {None, page.get("page_number")}
            or record.get("kind") not in {None, "viewpoint", "forecast"}):
        return None
    target = _canonical(record.get("target_product"))
    report_products = {_canonical(p) for p in (products or [])}
    if report_products and target not in report_products:
        return None
    names = {target, *(n for n, canonical in PRODUCT_SYNONYMS.items() if canonical == target)}
    quote = compact_text(record.get("quote") or "").rstrip("。.!！")
    quote_products = set(detect_page_products({"text": quote}))
    if quote_products - {target}:
        return None
    proof = bind_quote_to_page(record.get("quote") or "", page)
    if not proof or proof.get("source_kind") not in _NATIVE or not proof.get("bboxes"):
        return None
    if not all(_box(b) for b in proof["bboxes"]):
        return None
    block_ids = proof.get("block_ids") or []
    matched_blocks = [b for b in page.get("blocks", []) if b.get("id") in block_ids]
    if (not block_ids or len(matched_blocks) != len(block_ids)
            or len({b.get("id") for b in matched_blocks}) != len(block_ids)
            or not all(_box(b.get("bbox")) for b in matched_blocks)):
        return None
    source = compact_text(proof.get("matched_text") or "")
    # Reconstructed page text also contains the table transcription of these
    # same physical blocks. Count distinct source spans by ID and geometry.
    unique = bind_unique_cached_view_quote(record["quote"], page)
    if (source.count(quote) != 1
            or not unique or unique["block_ids"] != block_ids or unique["bboxes"] != proof["bboxes"]
            or re.search(r"目录|免责声明|风险提示", source)):
        return None
    before, _, after = source.partition(quote)
    if (before and before[-1] not in "。！？!" or after and after[0] not in "。！？!"):
        return None
    # A preceding condition or cited speaker can govern a following sentence
    # even when the quoted sentence itself is grammatically complete.
    if re.search(r"若|如果|一旦|除非|假如|前提|据.{0,20}(?:称|表示|预计|认为)|援引|报道称|"
                 r"(?:机构|公司|协会|贸易商|分析师|受访者|市场人士).{0,16}(?:预计|认为|表示|称)",
                 before[-80:]):
        return None
    first_id = block_ids[0]
    first_index = next(i for i, b in enumerate(page["blocks"]) if b.get("id") == first_id)
    if first_index:
        previous = page["blocks"][first_index - 1]
        current_box, previous_box = matched_blocks[0]["bbox"], previous.get("bbox")
        if (_box(previous_box) and 0 <= current_box[1] - previous_box[3] <= 0.025
                and current_box[0] < previous_box[2] and current_box[2] > previous_box[0]
                and re.search(r"(?:若|如果|一旦|除非|假如|据.{0,20}(?:称|表示|预计|认为))[^。！？]{0,30}[，,：:]$",
                              compact_text(previous.get("text") or ""))):
            return None
    heading = None
    if target not in quote_products:
        heading = _local_product_heading(page, block_ids, target)
        if not heading or not _box(heading.get("bbox")):
            return None
    evidence = record.get("evidence")
    if evidence is not None and (evidence.get("page_number") != page.get("page_number")
            or evidence.get("source_kind") not in _NATIVE
            or evidence.get("block_ids") != block_ids
            or quote not in compact_text(evidence.get("matched_text") or "")):
        return None
    return {"page_number": page["page_number"], "source_kind": proof["source_kind"],
            "block_ids": block_ids, "bboxes": proof["bboxes"],
            "quote": record["quote"], "claim_kind": _claim_slots(quote, names, persistent_surplus=persistent_surplus)["kind"],
            "target_product": target, **({"product_heading": heading} if heading else {})}


def supply_balance_only_patch(record: dict, page: dict, products, *, persistent_surplus=False) -> tuple[dict, dict] | None:
    """Clear an invented price call while keeping the author's supply judgment."""
    if (record.get("topic_slot") != "supply"
            or record.get("stance_type") != "fundamental_driver"
            or record.get("assertion_role") != "forecast_or_view"
            or record.get("attribution_kind") != "author"
            or record.get("price_implication") not in {"bearish", "bullish", "unknown"}
            or record.get("price_direction") not in {None, "unknown", "up", "down"}
            or record.get("strategy_action") not in {None, "none"}
            or record.get("contract") is not None
            or any(record.get(k) is not None for k in
                   ("condition_text", "long_leg", "short_leg", "entry_zone", "stop_loss", "target_zone",
                    "horizon_start", "horizon_end"))):
        return None
    target = _canonical(record.get("target_product"))
    if target not in PRODUCT_CATALOG or record.get("page_number") not in {None, page.get("page_number")}:
        return None
    names = {target, *(n for n, canonical in PRODUCT_SYNONYMS.items() if canonical == target)}
    quote = compact_text(record.get("quote") or "").rstrip("。.!！")
    statement = compact_text(record.get("statement") or "").rstrip("。.!！")
    if (not is_supply_balance_only_claim(record, persistent_surplus=persistent_surplus) or not 12 <= len(statement) <= 115
            or _PRICE.search(quote + statement) or _UNSAFE.search(quote + statement)):
        return None
    quote_slots = _claim_slots(quote, names, persistent_surplus=persistent_surplus)
    statement_slots = _claim_slots(statement, names, persistent_surplus=persistent_surplus)
    if not quote_slots or not statement_slots or not _compatible_slots(quote_slots, statement_slots):
        return None
    kind = quote_slots["kind"]
    if kind == "persistent_surplus" and (record.get("kind") != "viewpoint"
            or record.get("conviction") not in {None, "moderate"}):
        return None
    if kind == "supply_high_level" and not (quote_slots["expect"] and quote_slots["unchanged"]):
        return None
    explicit = set(detect_page_products({"text": quote + "。" + statement}))
    if explicit - {target}:
        return None
    report_products = {_canonical(p) for p in (products or [])}
    if report_products and target not in report_products:
        return None
    subject_products = set(detect_page_products({"text": record.get("subject") or ""}))
    if subject_products - {target}:
        return None
    tags = record.get("driver_tags") or []
    supported_tags = {"相对过剩"} if kind == "relative_global_balance" else set()
    unsupported_tags = [tag for tag in tags if compact_text(tag) not in quote
                        and compact_text(tag) not in supported_tags]
    corrected_tags = None
    if unsupported_tags:
        if (kind != "relative_global_balance" or len(unsupported_tags) != 1
                or unsupported_tags[0] not in {"供需过剩", "供应过剩"}):
            return None
        corrected_tags = []
        for tag in tags:
            corrected = "相对过剩" if tag == unsupported_tags[0] else tag
            if corrected not in corrected_tags:
                corrected_tags.append(corrected)
    if record.get("horizon_text") and compact_text(record["horizon_text"]) not in quote:
        return None
    bucket = record.get("horizon_bucket")
    explicit_bucket = {"短期": "short_term", "中期": "medium_term", "中长期": "long_term",
                       "长期": "long_term"}.get(quote_slots.get("time"))
    if bucket not in {None, "unspecified", explicit_bucket}:
        return None
    expected_metric = "unknown" if kind == "supply_high_level" else "loose_or_build"
    if record.get("metric_direction") not in ({"unknown", "flat", "loose_or_build"}
                                                if kind == "supply_high_level" else {"loose_or_build"}):
        return None
    binding = supply_balance_source_binding(record, page, products, persistent_surplus=persistent_surplus)
    if not binding:
        return None
    if record.get("attribution_name"):
        author = _author_binding(page, record["attribution_name"], min(b[1] for b in binding["bboxes"]))
        if not author:
            return None
        binding = {**binding, "author_byline": author}
    changes = {"price_direction": None, "price_implication": "unknown"}
    if record.get("metric_direction") != expected_metric:
        changes["metric_direction"] = expected_metric
    # A legacy directional label or price level cannot be supported by these
    # complete, price-free sentences, even when the physical balance is loose.
    if record.get("direction") not in {None, "unknown"}:
        changes["direction"] = "unknown"
    if record.get("price_level") not in {None, "unknown"}:
        changes["price_level"] = "unknown"
    if corrected_tags is not None and corrected_tags != tags:
        changes["driver_tags"] = corrected_tags
        binding = {**binding, "tag_repair": {"from": unsupported_tags[0], "to": "相对过剩"}}
    changes = {key: value for key, value in changes.items() if record.get(key) != value}
    return changes, binding
