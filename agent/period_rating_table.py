"""Corroborate a dated price outlook against its original product row and period column."""

import re

from .historical_view_fields import _text
from .luna_digest_v2_contract import _resolve_single_symbol
from .luna_digest_v2_labels import PRODUCT_CATALOG
from .luna_digest_v2_router import bind_quote_to_page

VERSION = "period-rating-table-v1"
_HEADER = ("品种", "短期", "中期", "日内", "观点参考")
_PERIOD = {"短期":"short_term", "中期":"medium_term", "日内":"daily"}
_RATINGS = {
    "上涨":("up","bullish"), "强势":("up","bullish"), "偏强":("up","bullish"),
    "下跌":("down","bearish"), "弱势":("down","bearish"), "偏弱":("down","bearish"), "震荡":("range","range"),
}
_LABEL = re.compile(r"(?P<name>[\u4e00-\u9fff]{1,10})(?P<month>\d{4})")
_CONTRACT_MONTH = re.compile(r"\d{2}(?:0[1-9]|1[012])$")
_HEADING = re.compile(r"品种[:：](?P<name>[\u4e00-\u9fff]{1,12})[（(](?P<symbol>[A-Za-z]{1,3})[）)]")
_NULL = ("condition_text","long_leg","short_leg","entry_zone","target_zone","stop_loss","horizon_start","horizon_end")
_DIAGNOSTICS = {"historical_price_recap_not_view","invalid_contract_format"}


def plausible(row):
    return (bool(row.get("diagnostics")) and set(row["diagnostics"]) <= _DIAGNOSTICS
            and row.get("target_product") in PRODUCT_CATALOG and row.get("topic_slot") == "price"
            and row.get("stance_type") == "price_outlook" and row.get("assertion_role") == "forecast_or_view"
            and row.get("attribution_kind") == "author" and row.get("strategy_action") in {None,"none"}
            and not any(row.get(key) for key in _NULL) and row.get("horizon_text") in _PERIOD
            and row.get("horizon_bucket") == _PERIOD[row["horizon_text"]])


def _unique(values):
    seq = list(values)
    return seq[0] if len(seq)==1 else None


def _geometry(rect, page):
    return [round(value / (page.rect.width if i%2==0 else page.rect.height), 6) for i,value in enumerate(rect)]


def _owner(row, pages, raw_name):
    target = row["target_product"]
    if raw_name != target and (raw_name, target) not in {("棕榈","棕榈油"), ("螺纹","螺纹钢")}:
        return None
    symbol = (_resolve_single_symbol(target) or "").upper()
    for page in pages.values():
        for block in page.get("blocks", []):
            match = _HEADING.fullmatch(_text(block.get("text")))
            if match and block.get("bbox") and match["name"] in {target,raw_name} and match["symbol"].upper()==symbol:
                return {"page":page["page_number"], "id":block["id"], "bbox":block["bbox"], "text":block["text"], "symbol":symbol}
    return None


def decision(row, evidence, page, pages, source_page):
    if not plausible(row) or not evidence or source_page.number+1 != row["page_number"] or not page.get("tables"):
        return None
    period = row["horizon_text"]
    quote = _text(row["quote"]).rstrip("。")
    target = row["target_product"]
    body = re.fullmatch(r"日内观点[:：](上涨|下跌|震荡)", quote)
    if (not body and "invalid_contract_format" not in row["diagnostics"]) or (body and period!="日内"):
        return None
    original = bind_quote_to_page(row["quote"], page)
    if not original or original.get("source_kind") != "native_block" or any(
        original.get(k) != evidence.get(k) for k in ("page_number","block_ids","bboxes","matched_text")
    ):
        return None
    cover = [b for b in page["blocks"] if b["bbox"][1]<.2]
    title = _unique(b for b in cover if re.fullmatch(r"[\u4e00-\u9fff]{2,12}期货[\u4e00-\u9fff]{0,12}早报[（(]20\d{2}年\d{1,2}月\d{1,2}日[)）]",_text(b["text"])))
    if not title or row.get("attribution_name") and not title["text"].startswith(row["attribution_name"]):
        return None
    native_tables = []
    for table in source_page.find_tables().tables:
        grid = table.extract()
        if grid and tuple(_text(c) for c in grid[0][:len(_HEADER)]) == _HEADER:
            native_tables.append((table,grid))
    selected = _unique(native_tables)
    if not selected:
        return None
    table, grid = selected
    col = _HEADER.index(period)
    candidates = []
    for index, cells in enumerate(grid[1:],1):
        label = _text(cells[0])
        parsed = _LABEL.fullmatch(label)
        if not parsed or not _CONTRACT_MONTH.fullmatch(parsed["month"]):
            continue
        owner = _owner(row, pages, parsed["name"])
        if owner:
            candidates.append((index,label,parsed,owner))
    hit = _unique(candidates)
    if not hit:
        return None
    ix,label,parsed,owner = hit
    rating = _text(grid[ix][col])
    display = parsed["name"]
    if rating not in _RATINGS:
        return None
    if body:
        if body[1]!=rating or row.get("contract") or not re.fullmatch(r"日内观点[:：]"+rating+r"中期观点[:：][\u4e00-\u9fff]{1,6}",_text(original["matched_text"])):
            return None
        block = _unique(b for b in page["blocks"] if [b["id"]]==original["block_ids"])
        if not block:
            return None
        previous = [b for b in page["blocks"] if b["bbox"][3]<=block["bbox"][1] and abs(b["bbox"][0]-block["bbox"][0])<.02]
        heading = max(previous,key=lambda b:b["bbox"][3],default=None)
        if not heading or heading["id"]!=owner["id"] or owner["page"]!=row["page_number"] or block["bbox"][1]-heading["bbox"][3]>.07:
            return None
    elif (row.get("contract") != label or _text(original["matched_text"]).rstrip("。")!=quote
          or quote != "".join(_text(c) for c in grid[ix][:5])):
        return None
    direction,implication = _RATINGS[rating]
    aliases = {"up":{rating,"看涨"},"down":{rating,"看跌"},"range":{"震荡"}}
    if _text(row["statement"]).rstrip("。") not in {
        name+period+word for name in {target,display} for word in aliases[direction]
    } or row["price_direction"]!=direction or row["price_implication"]!=implication:
        return None
    if row.get("subject") not in {target,display,*(n+s for n in (target,display) for s in ("价格",period+"走势"))}:
        return None
    boxes = [table.rows[0].cells[col],table.rows[ix].cells[0],table.rows[ix].cells[col]]
    if not all(boxes):
        return None
    fields = {"price_level":"unknown","conviction":"unknown","driver_tags":[],
              "metric_direction":direction,"direction":direction}
    if not body:
        fields["contract"]=owner["symbol"]+parsed["month"]
    return {"rule":"period_rating_from_priced_contract","rule_version":VERSION,
            "fields":{k:v for k,v in fields.items() if row.get(k)!=v}, "evidence":original,
            "table_cells":[{"text":text,"bbox":_geometry(box,source_page)} for text,box in zip((period,label,rating),boxes)],
            "source_title":{"text":title["text"],"bbox":title["bbox"]},"contract_heading":owner}
