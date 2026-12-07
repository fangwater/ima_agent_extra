#!/usr/bin/env python3
"""Classify cached commodity-futures report titles by exchange; no network or credentials."""
import argparse
from collections import Counter
import csv
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import shutil


CFFEX = "中国金融期货交易所"
STOCK_INDEX_SYMBOLS = {
    "IF": "沪深300股指", "IH": "上证50股指", "IC": "中证500股指", "IM": "中证1000股指",
}
STOCK_INDEX_CONTRACT = re.compile(r"(?<![A-Za-z0-9])(IF|IH|IC|IM)\d{3,4}(?![A-Za-z0-9])", re.I)
_STOCK_INDEX_CODE = re.compile(r"(?<![A-Za-z0-9])(IF|IH|IC|IM)(?:\d{3,4})?(?![A-Za-z0-9])")
_STOCK_INDEX_ALIASES = {
    "沪深300股指": ["沪深300股指", "沪深300期货", "沪深300期指", "沪深300"],
    "上证50股指": ["上证50股指", "上证50期货", "上证50期指", "上证50"],
    "中证500股指": ["中证500股指", "中证500期货", "中证500期指", "中证500"],
    "中证1000股指": ["中证1000股指", "中证1000期货", "中证1000期指", "中证1000"],
    "股指期货": ["股指期货", "股指衍生品", "股指期权", "股指", "期指"],
}
STOCK_INDEX_SIGNAL = re.compile(r"(?:股指|期指)(?!数)|沪深300|上证50|中证(?:500|1000)")
TREASURY_CONTRACT = re.compile(r"(?<![A-Za-z0-9])(?:(?:TS|TF|TL)(?:\d{3,4})?|T\d{3,4})(?![A-Za-z0-9])")
_TREASURY_NON_FUTURES = re.compile(r"信用债|城投债|可转债|基金|FOF|理财|ETF", re.I)
_TREASURY_SIGNAL = re.compile(r"国债期货|利率期货|国债(?:日报|早报|早评|晚评|周报|月报|年报|策略|期货|期权|早盘|日度|周度)?|(?<![A-Za-z0-9])(?:TS|TF|TL)\d{3,4}(?![A-Za-z0-9])")
_FIN_FUTURES_SIGNAL = re.compile(r"金融期货|金融衍生品|金融期权")
_FIN_FUTURES_BROAD = re.compile(r"《金融》|金融(?:日报|早报|早评|周报|月报|早班车|策略|期权)")
_PUBLISHER_PREFIX_RE = re.compile(r"(?:期货|证券|研究|银行|资本|咨询|中金|国金|银河)")
_FUTURES_COMPREHENSIVE_RE = re.compile(
    r"早报|晨报|早评|晨评|晨讯|晨会|晚报|收评|午评|早盘|早间(?:评论|点评)|日刊|交易指引|"
    r"品种点评|品种聚焦|品种分析|期市|内外套|策略参考|极速点评|前一交易日回顾|"
    r"期权(?:策略|早报|日报|周报|周度|日度|行情|组合)"
)
_FUTURES_COMPREHENSIVE_EXCLUDE_RE = re.compile(
    r"宏观(?:专题|政策|策略|数据|观察|月报|季报|年报)|非农|美联储|央行|货币政策|汇率|外汇|"
    r"固定收益|绿色金融|碳中和|信用债|城投债|可转债|基金|ETF|FOF|理财|私募",
    re.I,
)
_FINANCIAL_FUTURES_ALIASES = {
    **_STOCK_INDEX_ALIASES,
    "国债期货": ["国债期货", "利率期货", "国债"],
    "金融期货": ["金融期货", "金融衍生品"],
}

PRODUCTS = {
    "上海期货交易所": {
        "铜": ["沪铜", "电解铜", "铜"], "铝": ["沪铝", "电解铝", "铝"],
        "铸造铝合金": ["铸造铝合金"], "氧化铝": ["氧化铝"],
        "锌": ["沪锌", "锌"], "铅": ["沪铅", "铅"], "镍": ["沪镍", "镍"], "锡": ["沪锡", "锡"],
        "黄金": ["黄金", "沪金", "金价"], "白银": ["白银", "沪银", "银价"],
        "螺纹钢": ["螺纹钢", "螺纹"], "热轧卷板": ["热轧卷板", "热卷"],
        "钢材": ["钢材", "成材", "钢价", "钢铁"], "金银": ["金银"],
        "不锈钢": ["不锈钢"], "线材": ["线材"],
        "天然橡胶": ["天然橡胶", "沪胶", "天胶", "橡胶"], "合成橡胶": ["合成橡胶", "丁二烯橡胶"],
        "燃料油": ["高硫燃料油", "高硫", "燃料油"], "沥青": ["沥青"], "纸浆": ["纸浆"],
    },
    "上海国际能源交易中心": {
        "原油": ["原油", "SC原油"], "低硫燃料油": ["低硫燃料油", "低硫燃油", "低硫"],
        "20号胶": ["20号胶", "20号橡胶"], "国际铜": ["国际铜"],
        "集运指数（欧线）": ["集运指数", "欧线集运", "集运欧线", "集运"],
    },
    "大连商品交易所": {
        "大豆": ["黄大豆", "豆一", "豆二", "大豆"], "豆粕": ["豆粕", "连粕"],
        "豆类": ["豆类", "豆系"],
        "豆油": ["豆油"], "棕榈油": ["棕榈油", "棕榈"], "玉米": ["玉米"],
        "玉米淀粉": ["玉米淀粉", "淀粉"], "鸡蛋": ["鸡蛋"], "生猪": ["生猪"], "粳米": ["粳米"],
        "铁矿石": ["铁矿石", "铁矿"], "焦煤": ["焦煤"], "焦炭": ["焦炭"],
        "聚乙烯": ["聚乙烯", "LLDPE", "塑料"], "聚氯乙烯": ["聚氯乙烯", "PVC"],
        "聚丙烯": ["聚丙烯", "PP期货", "PP日报"], "聚烯烃": ["聚烯烃"],
        "乙二醇": ["乙二醇", "MEG"],
        "苯乙烯": ["苯乙烯"], "液化石油气": ["液化石油气", "LPG"],
        "纯苯": ["纯苯"], "丙烯": ["丙烯"], "原木": ["原木"],
        "胶合板": ["胶合板"], "纤维板": ["纤维板"],
    },
    "郑州商品交易所": {
        "白糖": ["白糖", "郑糖"], "棉花": ["棉花", "郑棉"], "棉纱": ["棉纱"],
        "菜籽": ["油菜籽", "菜籽"], "菜油": ["菜籽油", "菜油"], "菜粕": ["菜籽粕", "菜粕"],
        "小麦": ["小麦", "强麦", "普麦"], "稻谷": ["早籼稻", "晚籼稻", "粳稻", "稻谷"],
        "苹果": ["苹果"], "红枣": ["红枣"], "花生": ["花生"],
        "PTA": ["PTA", "精对苯二甲酸"], "甲醇": ["甲醇"], "玻璃": ["玻璃"],
        "纯碱": ["纯碱"], "烧碱": ["烧碱"], "尿素": ["尿素"],
        "动力煤": ["动力煤"], "硅铁": ["硅铁"], "锰硅": ["锰硅", "硅锰"], "铁合金": ["铁合金"],
        "短纤": ["短纤", "涤纶短纤"], "对二甲苯": ["对二甲苯", "PX期货", "PX日报"],
        "瓶片": ["瓶片", "瓶级聚酯切片"],
    },
    "广州期货交易所": {
        "工业硅": ["工业硅"], "多晶硅": ["多晶硅"], "碳酸锂": ["碳酸锂", "锂盐"],
        "氢氧化锂": ["氢氧化锂"],
        "铂": ["铂金", "铂期货"], "钯": ["钯金", "钯期货"], "铂钯": ["铂钯"],
    },
    CFFEX: _FINANCIAL_FUTURES_ALIASES,
}
GENERAL = [
    "商品", "能化", "能源", "化工", "黑色", "煤焦", "钢矿", "有色", "贵金属", "农产品", "农业",
    "油脂", "油料", "油粕", "双粕", "蛋白", "聚酯", "葵花籽油", "棉系", "双焦", "双硅",
    "废钢", "液化天然气", "LNG", "软商品", "油品", "建材", "芳烃", "烯烃", "氯碱", "盐化工",
    "农副", "饲料", "畜牧", "养殖", "航运", "玻碱",
]
FINANCIAL = re.compile(r"权益|信用债|城投债|可转债|基金|ETF", re.I)
EQUITY = re.compile(r"公司点评|公司研究|首次覆盖|业绩|季报|年报|营收|净利润|盈利预测|目标价|实际控制人|收购|回购|销量|股份|集团|制造|ETF|指数基金")
FUNDAMENTALS = re.compile(r"价格|供需|供给|库存|基差|月差|期货|期权|价差|现货|产量|周报|日报|早报|策略")
FOLDER_NAMES = {"上海期货交易所": "01_上期所", "上海国际能源交易中心": "02_能源中心", "大连商品交易所": "03_大商所", "郑州商品交易所": "04_郑商所", "广州期货交易所": "05_广期所"}
FOLDER_NAMES[CFFEX] = "07_跨交易所及综合"


def stock_index_products(title):
    """Match stock-index futures labels without treating an index fund as futures."""
    contracts = {STOCK_INDEX_SYMBOLS[m[1].upper()] for m in STOCK_INDEX_CONTRACT.finditer(title)}
    if re.search(r"基金|FOF|理财|ETF", title, re.I) and not (
        contracts or re.search(r"股指(?:期货|期权|衍生品)|期指|(?:沪深300|上证50|中证(?:500|1000))期货", title)
    ):
        return []
    products = contracts | {STOCK_INDEX_SYMBOLS[m[1]] for m in _STOCK_INDEX_CODE.finditer(title)}
    for product, aliases in _STOCK_INDEX_ALIASES.items():
        if any(re.search(re.escape(alias) + r"(?!数)", title) for alias in aliases):
            products.add(product)
    # A generic mention alongside named contracts does not add a second product.
    if len(products) > 1:
        products.discard("股指期货")
    return sorted(products)


def financial_futures_products(title, *, future_source=False):
    """Match CFFEX financial futures (stock index, treasury, and broad financial futures)."""
    products = set(stock_index_products(title))
    explicit_treasury = bool(
        re.search(r"国债期货|利率期货", title) or TREASURY_CONTRACT.search(title)
    )
    if explicit_treasury:
        products.add("国债期货")
    if not _TREASURY_NON_FUTURES.search(title):
        contextual_treasury = bool(
            "国债" in title and (future_source or re.search(r"期货|期权|早报|日报|周报|月报|策略|早盘|日度|周度", title))
        )
        if contextual_treasury:
            products.add("国债期货")
        if _FIN_FUTURES_SIGNAL.search(title) or (future_source and _FIN_FUTURES_BROAD.search(title)):
            if not products:
                products.add("金融期货")
    return sorted(products)


def classify(title):
    # Remove date and source prefixes before matching single-character metal names.
    stem = re.sub(r"\.pdf$", "", title, flags=re.I)
    stem = re.sub(r"^\d{8}[-_]?", "", stem)
    if "_" in stem:
        source, body = stem.split("_", 1)
    elif "-" in stem:
        cand_src, cand_body = stem.split("-", 1)
        if _PUBLISHER_PREFIX_RE.search(cand_src):
            source, body = cand_src, cand_body
        else:
            source, body = "", stem
    else:
        source, body = "", stem
    body = re.sub(r"^(?:中金公司|中金|国金证券|国金|银河证券|中国银河)[-_]?", "", body)
    future_source = "期货" in source or (not source and "期货" in body)
    upper = body.upper()
    aliases = sorted([(alias.upper(), exchange, product) for exchange, products in PRODUCTS.items() if exchange != CFFEX for product, names in products.items() for alias in names], key=lambda row: -len(row[0]))
    occupied = set()
    matches = []
    for alias, exchange, product in aliases:
        for match in re.finditer(re.escape(alias), upper):
            span = set(range(match.start(), match.end()))
            if span & occupied:
                continue
            occupied |= span
            matches.append((exchange, product))
    general = [word for word in GENERAL if word in body]
    # Futures-company comprehensive briefs (morning/evening/options/multi-product) align with Hibor Type3=期货研究
    comprehensive_futures = bool(
        future_source
        and _FUTURES_COMPREHENSIVE_RE.search(body)
        and not _FUTURES_COMPREHENSIVE_EXCLUDE_RE.search(body)
    )
    if comprehensive_futures and not general:
        general = ["综合期货"]
    relevant = bool(matches or general)
    if not future_source:
        relevant = relevant and bool(FUNDAMENTALS.search(body)) and not bool(EQUITY.search(body))
    if FINANCIAL.search(body) and not matches:
        relevant = False
    fin_products = financial_futures_products(body, future_source=future_source)
    matches.extend((CFFEX, product) for product in fin_products)
    relevant = relevant or bool(fin_products)
    if not relevant:
        return None
    exchanges = sorted({exchange for exchange, _ in matches})
    products = sorted({product for _, product in matches})
    foreign = []
    for name, pattern in [("境外_CBOT", r"CBOT|美豆|美玉米|美麦"), ("境外_COMEX", r"COMEX"), ("境外_LME", r"LME|伦铜|伦铝|伦锌|伦镍"), ("境外_ICE", r"\bICE\b|布伦特|美棉"), ("境外_NYMEX", r"NYMEX|WTI"), ("境外_SGX", r"SGX|新加坡铁矿")]:
        if re.search(pattern, upper):foreign.append(name)
    if re.search(r"^(?:【)?(?:CBOT|COMEX|LME|NYMEX|ICE|SGX)", upper) and not re.search(r"国内|内外|沪|连粕|郑|内盘", body):
        exchanges = []
    exchanges += foreign
    broad = any(word in body for word in ["能化商品", "能源日度", "商品日报", "煤化工商品", "有色早报", "有色日报", "贵金属", "油脂油料", "蛋白", "聚酯", "黑色", "葵花籽油", "双焦", "棉系", "农业", "农产品", "油粕", "双粕"])
    focal_product = any(f"（{alias}）" in body or f"({alias})" in body for aliases in PRODUCTS.values() for names in aliases.values() for alias in names)
    if focal_product: broad = False
    if len(exchanges) == 1 and not broad:
        folder = FOLDER_NAMES.get(exchanges[0], "06_境外交易所/" + exchanges[0])
    elif len(exchanges) == 1 and exchanges[0] == "上海期货交易所" and general == ["贵金属"]:
        folder = FOLDER_NAMES[exchanges[0]]
    else:
        folder = "07_跨交易所及综合"
    return {"exchange_folder": folder, "exchanges": exchanges, "products": products,
            "classification_basis": "报告标题及品种关键词", "confidence": "高" if matches and future_source and not broad else "需结合正文复核",
            "general_topics": general}


def load_records(source):
    if source.name.endswith(".pages.jsonl"):
        records = {}
        for line in source.read_text().splitlines():
            for record in json.loads(line)["items"]:records[record["media_id"]] = record
        return list(records.values()), False
    document = json.loads(source.read_text())
    return document["knowledge_list"], bool(document.get("complete"))


def run(source, output, existing):
    records, complete = load_records(source)
    output.mkdir(parents=True, exist_ok=True)
    selected = {}
    for record in records:
        if record.get("media_type") != 1:continue
        classification = classify(record["title"])
        if classification is None:continue
        key = re.sub(r"\s+", "", record["title"])
        if key in selected:
            selected[key]["source_media_ids"].append(record["media_id"])
            continue
        selected[key] = {"title": record["title"], "source_media_ids": [record["media_id"]], **classification, "download_status": "待加入个人库"}
    for record in selected.values():
        folder = output / record["exchange_folder"]
        folder.mkdir(parents=True, exist_ok=True)
        original = existing / record["title"]
        if original.is_file() and original.read_bytes()[:5] == b"%PDF-":
            target = folder / record["title"]
            if not target.exists():shutil.copy2(original, target)
            record.update(download_status="已下载", local_path=str(target.resolve()), bytes=target.stat().st_size)
    entries = sorted(selected.values(), key=lambda entry: (entry["exchange_folder"], entry["title"]), reverse=False)
    active_folders = {entry["exchange_folder"] for entry in entries}
    for old_csv in output.rglob("目录.csv"):
        if old_csv.parent.relative_to(output).as_posix() not in active_folders:
            old_csv.unlink()
            if not any(old_csv.parent.iterdir()):old_csv.parent.rmdir()
    summary = {"catalog_complete": complete, "catalog_entries_scanned": len(records), "selected_unique_reports": len(entries),
               "by_folder": dict(Counter(item["exchange_folder"] for item in entries)),
               "downloaded": sum(item["download_status"] == "已下载" for item in entries),
               "classification_method": "标题及品种规则；综合报告单列，置信度保留在清单中", "generated_at": datetime.now(timezone.utc).isoformat()}
    (output / "manifest.json").write_text(json.dumps({"summary": summary, "reports": entries}, ensure_ascii=False, indent=2) + "\n")
    columns = ["title", "exchange_folder", "exchanges", "products", "confidence", "download_status", "local_path"]
    def write_csv(destination, rows):
        with destination.open("w", encoding="utf-8-sig", newline="") as file:
            writer = csv.DictWriter(file, fieldnames=columns, extrasaction="ignore");writer.writeheader()
            for row in rows:writer.writerow({key: "、".join(value) if isinstance(value, list) else value for key,value in row.items() if key in columns})
    write_csv(output / "商品期货研报清单.csv", entries)
    for folder in sorted({entry["exchange_folder"] for entry in entries}):
        rows = [entry for entry in entries if entry["exchange_folder"] == folder]
        write_csv(output / folder / "目录.csv", rows)
    (output / "待转存标题.txt").write_text("\n".join(entry["title"] for entry in entries if entry["download_status"] != "已下载") + "\n")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=Path("商品期货研报"))
    parser.add_argument("--existing-pdfs", type=Path, default=Path("data"))
    args = parser.parse_args()
    run(args.catalog, args.output, args.existing_pdfs)
