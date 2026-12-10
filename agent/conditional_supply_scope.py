"""Bind a conditional physical forecast to the analysis column of a ruled morning notice."""
from datetime import date, timedelta
from functools import lru_cache
import re

import pymupdf

from . import morning_outlook_rows as morning
from .historical_driver_fields import retained_driver_fields
from .historical_view_fields import _proof, _text
from .luna_digest_v2_contract import build_template_statement
from .luna_digest_v2_labels import PRODUCT_CATALOG
from .paths import local_path, sha256
from .prepare import PYMUPDF_LOCK
from .price_read_protection import PHYSICAL_ONLY, UNPROVEN

VERSION = "conditional-supply-section-v1"
WEEKEND_VERSION = "conditional-supply-section-v2-weekend-observation"
REASON = "conditional_supply_pending_independent_review"
EXTRA_RATINGS = {"区间", "观望", "高空", "低多"}
_HORIZON = {"短期": "short_term", "中期": "medium_term", "长期": "long_term"}
_STATE = r"(?:能繁母猪存栏|在产蛋鸡存栏|开工率|产能利用率)(?:仍|持续)?(?:高于|低于)正常水平"
_EFFICIENCY = r"(?:生产效率|养殖效率)(?:同比|环比)(?:持续)?(?:提升|下降)"
_CONDITION = r"(?:若|如果)排除(?:疫病|天气|检修|政策)(?:扰动|影响)"
_METRIC = r"产能|产量|供应量|供给量"
_MOVEMENT = {"兑现": "unknown", "增加": "up", "回升": "up", "减少": "down", "回落": "down"}


@lru_cache(maxsize=256)
def _sentence(target):
    return re.compile(
        rf"(?P<horizon>短期|中期|长期)来看[，,](?P<premise>{_STATE}(?:且{_EFFICIENCY})?)[，,]"
        rf"(?P<condition>{_CONDITION})[，,]则(?P<period>今年全年|今年|明年全年|明年)"
        rf"{re.escape(target)}(?P<metric>{_METRIC})(?:仍将|将)(?:持续|逐步)?(?P<movement>{'|'.join(_MOVEMENT)})。"
    )


def _same_claim(row, parsed):
    """An abridged summary may omit a comparison qualifier, but cannot reverse a premise or introduce a price effect."""
    target = row["target_product"]
    subject = _text(row.get("subject"))
    if subject not in {target, target + parsed["metric"], target + parsed["horizon"] + parsed["metric"]}:
        return False
    state, _, efficiency = parsed["premise"].partition("且")
    noun, sign = re.fullmatch(r"(.+?)(?:仍|持续)?(高于|低于)正常水平", state).groups()
    high = sign == "高于"
    level = r"(?:高于正常水平|偏高|较高|高位)" if high else r"(?:低于正常水平|偏低|较低|低位)"
    premise = re.escape(noun) + rf"(?:仍|持续)?{level}"
    if efficiency:
        name, comparison, movement = re.fullmatch(r"(生产效率|养殖效率)(同比|环比)(?:持续)?(提升|下降)", efficiency).groups()
        premise += rf"(?:且|、|，|,){name}(?:{comparison})?(?:持续)?{movement}"
    cause = re.sub(r"^(?:如果|若)排除", "", parsed["condition"])
    condition = rf"(?:(?:若|如果)(?:排除|无){cause}|排除{cause}时)"
    periods = {"今年全年": "今年全年|今年|全年", "今年": "今年|全年",
               "明年全年": "明年全年|明年", "明年": "明年"}
    pattern = (rf"(?:{parsed['horizon']}(?:来看[，,])?)?{premise}[；;，,]{condition}[，,](?:则)?"
               rf"(?:{periods[parsed['period']]})(?:{re.escape(target)})?{parsed['metric']}"
               rf"(?:仍将|将)(?:持续|逐步)?{parsed['movement']}。?")
    return bool(re.fullmatch(pattern, _text(row.get("statement"))))


def surface(row):
    target = row.get("target_product")
    if (row.get("review_status") not in {"needs_code_repair", "ready_for_review"}
            or row.get("diagnostics") != [UNPROVEN] or target not in PRODUCT_CATALOG
            or row.get("topic_slot") != "supply" or row.get("stance_type") != "fundamental_driver"
            or row.get("attribution_kind") != "author" or row.get("assertion_role") not in {"risk_factor", "forecast_or_view"}
            or row.get("kind") not in {"viewpoint", "forecast"} or row.get("strategy_action") not in {None, "none"}
            or row.get("price_direction") not in {"up", "down", "range", "flat"}
            or (row.get("evidence") or {}).get("source_kind") != "native_block"
            or any(row.get(k) for k in ("entry_zone", "target_zone", "stop_loss", "long_leg", "short_leg",
                                        "contract", "horizon_start", "horizon_end"))):
        return None
    matched = _sentence(target).fullmatch(_text(row.get("quote")))
    if (matched and _text(row.get("condition_text")) in {"", matched["condition"]}
            and _same_claim(row, matched.groupdict())):
        return matched.groupdict()
    return None


def _date_anchors(cell, target, issue):
    """Bind the market session on the continuation page to the dated cover."""
    if issue.weekday() >= 5:
        return None
    days = 3 if issue.weekday() == 0 else 1
    session = issue - timedelta(days=days)
    lead = "上周五" if days == 3 else "昨日"
    symbol = PRODUCT_CATALOG[target].get("symbol")
    if not symbol or not cell.startswith(("【行情复盘】" + lead + target, "【行情回顾】" + lead + target)):
        return None
    recap, separator, news = cell.partition("【重要资讯】")
    news = news.partition("【市场逻辑】")[0]
    contracts = re.findall(rf"(?<![A-Za-z0-9]){re.escape(symbol)}(\d{{2}})(0[1-9]|1[012])合约", recap)
    if not separator or not contracts or not any(
        0 <= 12 * (int(year) - session.year % 100) + int(month) - session.month <= 12
        for year, month in contracts
    ):
        return None
    # Two date-bearing items perform different jobs. A daily observed level
    # names the last session. A separate dated metric establishes its month.
    start = re.match(rf"1[、.](?:昨日[^，。；]{{0,16}}[，,])?(?P<day>(?:\d{{1,2}}月)?\d{{1,2}}日|昨日)"
                     rf"全国{re.escape(target)}均价\d+(?:\.\d+)?元/(?:公斤|斤|吨)", news)
    if not start or start["day"] not in {"昨日", f"{session.day}日", f"{session.month}月{session.day}日"}:
        return None
    dated = list(re.finditer(rf"(?:^|[。；;])\d+[、.](?P<day>\d{{1,2}}月\d{{1,2}}日)"
                             rf"{re.escape(target)}(?P<metric>肥标价差|期货仓单|期货增仓单|期货减仓单)", news))
    if not dated or {x["day"] for x in dated} != {f"{session.month}月{session.day}日"}:
        return None
    return {"date": session.isoformat(), "first_observation": start.group(),
            "dated_metric_anchors": [x.group() for x in dated], "recap_contracts": [symbol + y + m for y, m in contracts]}


def weekend_date_anchors(cell, target, issue):
    """Read the dated Friday session and the separately printed Sunday spot comparison."""
    if issue.weekday() != 0:
        return None
    friday = issue - timedelta(days=3)
    sunday = issue - timedelta(days=1)
    recap, separator, remainder = cell.partition("【重要资讯】")
    news, boundary, _ = remainder.partition("【市场逻辑】")
    if not separator or not boundary or not recap.startswith(
        (f"【行情复盘】上周五{target}期货", f"【行情回顾】上周五{target}期货")
    ):
        return None
    symbol = PRODUCT_CATALOG[target].get("symbol")
    contracts = re.findall(r"(?<![A-Za-z0-9])([A-Za-z]+)(\d{2})(\d{2})合约", recap)
    if not contracts or len(contracts) != recap.count("合约") or any(
        code != symbol or not 1 <= int(month) <= 12
        or not 0 <= 12 * (int(year) - friday.year % 100) + int(month) - friday.month <= 12
        for code, year, month in contracts
    ):
        return None
    item = re.match(r"1[、.](.+?)(?<=。|；)(?=2[、.])", news)
    if not item:
        return None
    day = r"(?:\d{1,2}月)?\d{1,2}日"
    amount = r"\d+(?:\.\d+)?"
    unit = r"元/(?:公斤|斤|吨)"
    observations = list(re.finditer(
        rf"(?:^|[，。；])(?P<quote>(?P<obs>{day})全国{re.escape(target)}均价{amount}{unit}"
        rf"[，,]较(?P<base>{day})(?:涨|跌){amount}{unit})(?=[。；])", item[1]
    ))
    if len(observations) != 1 or item[1].count(f"全国{target}均价") != 1:
        return None
    obs, = observations
    def labels(value):
        return {f"{value.day}日", f"{value.month}月{value.day}日"}
    if obs["obs"] not in labels(sunday) or obs["base"] not in labels(friday):
        return None
    metrics = list(re.finditer(
        rf"(?:^|[。；])\d+[、.](?P<quote>(?P<day>\d{{1,2}}月\d{{1,2}}日){re.escape(target)}"
        r"(?P<metric>肥标价差|期货仓单|期货增仓单|期货减仓单))", news
    ))
    printed_friday = f"{friday.month}月{friday.day}日"
    anchors = [m for m in metrics if m["day"] == printed_friday]
    friday_metrics = {match["metric"] for match in anchors}
    if not anchors or any(m["day"] != printed_friday and m["metric"] in friday_metrics for m in metrics):
        return None
    return {"date": friday.isoformat(), "recap_contracts": ["".join(c) for c in contracts],
            "observation_date": sunday.isoformat(), "comparison_date": friday.isoformat(),
            "first_observation": obs["quote"], "dated_metric_anchors": [m["quote"] for m in anchors]}


def _section(physical, evidence, entry, quote):
    if len(evidence.get("bboxes", ())) != 1:
        return None
    box, = evidence["bboxes"]
    width, height = physical.rect.width, physical.rect.height
    selected = tuple(v * scale for v, scale in zip(box, (width, height, width, height)))
    top, bottom = (ruling[1] for ruling in entry["row_separators"])
    if not (top <= box[1] < box[3] <= bottom and box[0] >= entry["rating"]["bbox"][2]):
        return None
    page_lines = morning._lines(physical)
    all_body = [line for line in page_lines if top * height < morning._center(line["box"], axis=1) < bottom * height
                and line["box"][0] >= entry["rationale_start"]["bbox"][0] * width - .5]
    lines = sorted((line for line in page_lines if morning._contains(selected, line["box"])),
                   key=lambda line: (line["box"][1], line["box"][0]))
    if (not lines or {line["id"] for line in lines} != {line["id"] for line in all_body}
            or lines[0]["id"] != entry["rationale_start"]["line_ids"][0]
            or any(a["box"][3] > b["box"][1] + .1 for a, b in zip(lines, lines[1:]))):
        return None
    body = "".join(line["text"] for line in lines)
    if body != _text(evidence.get("matched_text")) or body.count(quote) != 1:
        return None
    anchors = [i for i, line in enumerate(lines) if "【" in line["text"] or "】" in line["text"]]
    if [lines[i]["text"] for i in anchors] not in (
        [start, "【重要资讯】", "【市场逻辑】", "【交易策略】"] for start in morning._BODY_STARTS
    ):
        return None
    analysis, strategy = anchors[-2:]
    source = "".join(line["text"] for line in lines[analysis + 1:strategy])
    before, found, after = source.partition(quote)
    if (not found or after or (before and not before.endswith(("。", "；", ";"))) or strategy + 1 == len(lines)
            or re.search(r"[“”「」]|援引|据.{0,12}(?:表示|认为|预计)|(?:机构|分析师|市场人士)(?:表示|认为|预计)", before)):
        return None
    selected_lines = []
    length = 0
    for line in reversed(lines[analysis + 1:strategy]):
        selected_lines.append(line)
        length += len(line["text"])
        if length >= len(quote):
            break
    return {"logic_heading": morning._cell(physical, [lines[analysis]]),
            "quote_lines": morning._cell(physical, selected_lines[::-1]), "quote": quote,
            "strategy_heading": morning._cell(physical, [lines[strategy]]),
            "strategy_start": morning._cell(physical, [lines[strategy + 1]])}


def prove(row, page, physical, digest, *, expected_issue=None, weekend_observation=False):
    parsed = surface(row)
    n = row.get("page_number")
    if (not parsed or physical.rotation or physical.number + 1 != n or n != page.get("page_number")
            or n not in {1, 2} or not 1 <= len(physical.parent) <= 3):
        return None
    cover = physical.parent[0]
    masthead = morning._cover(cover)
    if (not masthead or physical.rect != cover.rect or len(masthead["signatures"]) != 1
            or (expected_issue and masthead["issue"]["day"] != expected_issue)):
        return None
    name, signatures = next(iter(masthead["signatures"].items()))
    if len(signatures) != 1 or row.get("attribution_name") not in {name, None, masthead["owner"]["text"]}:
        return None
    evidence = _proof(row, page, row["evidence"])
    if not evidence or evidence != row["evidence"]:
        return None
    target = row["target_product"]
    entries = [entry for entry in morning._body_rows(physical, masthead["headings"], ratings=morning._RATINGS | EXTRA_RATINGS)
               if entry["products"] == [target]]
    if len(entries) != 1:
        return None
    entry, = entries
    quote = _text(row["quote"])
    section = _section(physical, evidence, entry, quote)
    if not section:
        return None
    read_dates = weekend_date_anchors if weekend_observation else _date_anchors
    session = read_dates(_text(evidence["matched_text"]), target, date.fromisoformat(masthead["issue"]["day"]))
    if not session:
        return None
    return {"rule_version": WEEKEND_VERSION if weekend_observation else VERSION,
            "pdf_sha256": digest, "page_number": n, "product": target,
            "issue": masthead["issue"], "masthead": masthead["masthead"], "source_credit": masthead["owner"],
            "table_headings": [morning._cell(cover, [h]) for h in masthead["headings"]],
            "name": name, "signature": signatures[0], "session": session, "row": entry, "section": section,
            "physical_forecast": parsed, "admission": False}


def correct(row, proof):
    source = proof["section"]["quote"]
    parsed = proof["physical_forecast"]
    fields = {**retained_driver_fields(row, source), "subject": proof["product"] + parsed["metric"],
              "statement": source, "condition_text": parsed["condition"], "assertion_role": "forecast_or_view",
              "attribution_name": proof["name"], "horizon_bucket": _HORIZON[parsed["horizon"]],
              "horizon_text": parsed["horizon"] + "；" + parsed["period"],
              "metric_direction": _MOVEMENT[parsed["movement"]], "price_level": "unknown",
              "direction": "unknown", "price_direction": None, "price_implication": "unknown"}
    if row.get("derived_implication_v1") is not None:
        fields["derived_implication_v1"] = None
    previous = {k: row.get(k) for k in fields if row.get(k) != fields[k]}
    receipt = {"rule_version": proof["rule_version"], "source_proof": proof, "previous_fields": previous,
               "previous_review": {k: row.get(k) for k in ("review_status", "review_reason", "diagnostics")}}
    result = {**row, **fields, "review_reason": REASON, "review_status": "review_required", "diagnostics": [PHYSICAL_ONLY],
              "code_repairs": [*(row.get("code_repairs") or ()), receipt]}
    result["template_statement"] = build_template_statement(result)
    return result


def reconcile(rows, pages, pdf, digest, *, allow_weekend=False):
    eligible = [row for row in rows if row.get("page_number") in pages and surface(row)]
    if not eligible:
        return rows
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Conditional supply PDF checksum differs")
    changes = {}
    with PYMUPDF_LOCK, pymupdf.open(path) as document:
        for row in eligible:
            n = row["page_number"]
            if not 1 <= n <= len(document):
                continue
            proof = prove(row, pages[n], document[n - 1], digest)
            if not proof and allow_weekend and 1 in pages:
                proof = prove(row, pages[n], document[n - 1], digest, weekend_observation=True)
            if proof:
                changes[row["item_id"]] = correct(row, proof)
    return [changes.get(row["item_id"], row) for row in rows]
