"""Deterministic Gao-aligned quantitative research labels & product/date aggregation for luna_digest_v2."""
from __future__ import annotations

import csv
from datetime import date, datetime, time, timedelta, timezone
import io
import json
import math
from pathlib import Path
import re
import threading
from typing import Any, Sequence
from zoneinfo import ZoneInfo

import pymupdf

from classify_reports import STOCK_INDEX_CONTRACT, STOCK_INDEX_SYMBOLS

from .paths import ROOT, local_path, write_json
from .price_read_protection import (
    MARKET_SIDE_POLICY_KEY, MARKET_SIDE_PRICE_VERSION, VERSION as PRICE_READ_VERSION, market_side_price_hold,
    price_evidence_hold,
)
from .paths import sha256 as file_sha256
from .byline_credentials import checked_certificate, current_index, identity_cache_versions
from .ocr_byline import resolve_cached_ocr
from .ocr_single_credential_byline import CACHE_EVIDENCE_KEY, cache_evidence, cache_is_current, resolve_cover_ocr
from .prepare import PYMUPDF_LOCK
from .view_usage import BASKETS, explicit_wording, product_scope
from .report_byline import CERT as _CERT_RE, has_middle_signature, is_person_candidate, resolve_byline
from .legacy_byline_roles import legacy_role_clearable, non_author_source_role

LOCAL_TZ = ZoneInfo("Asia/Shanghai")
NIGHT_SESSION_CUTOFF = time(20, 55)
AUTHOR_CACHE_PATH = ROOT / "tmp/digest-v2-author-cache.json"
_AUTHOR_CACHE_SEED = ROOT / "data/digest_v2/author-cache.json"

_KNOWN_INSTITUTIONS = tuple(sorted(
    {
        # Licensed futures companies (core + expanded P1-4)
        "申银万国期货", "申万宏源期货", "申万期货", "宝城期货", "冠通期货", "建信期货", "永安期货",
        "东证期货", "国贸期货", "江海汇鑫期货", "中信期货", "国泰君安期货", "华龙期货",
        "格林大华期货", "银河期货", "大越期货", "光大期货", "信达期货", "长江期货",
        "铜冠金源期货", "弘业期货", "南华期货", "中泰期货", "鲁证期货", "东亚期货", "上海东亚期货",
        "方正中期期货", "宏源期货", "广发期货", "兴证期货", "新湖期货", "紫金天风期货", "天风期货",
        "一德期货", "山金期货", "国信期货", "华创期货", "五矿期货", "华鑫期货",
        "国投期货", "国投安信期货", "金石期货", "中航期货", "创元期货", "国联期货", "国联民生期货",
        "国新国证期货", "迈科期货", "长城期货", "华泰长城期货", "华泰期货",
        "中信建投期货", "浙商期货", "海通期货", "瑞达期货", "混沌天成期货", "东吴期货",
        "物产中大期货", "中大期货", "徽商期货", "华安期货", "首创期货", "中辉期货", "国元期货",
        "国海良时期货", "财达期货", "美尔雅期货",
        "招商期货", "华宝期货", "海证期货", "华联期货", "中粮期货", "东海期货",
        "金瑞期货", "恒力期货", "正信期货", "中金财富期货", "中金期货", "国都期货",
        "华闻期货", "大地期货", "大有期货", "中财期货", "中原期货", "渤海期货",
        "长安期货", "华融融达期货", "国富期货", "中衍期货", "兴业期货", "东兴期货",
        "东航期货", "西部期货", "西南期货", "先融期货", "平安期货", "广州期货",
        "广金期货", "华金期货", "金元期货", "金信期货", "盛达期货", "倍特期货",
        "民生期货", "福能期货", "恒泰期货", "锦泰期货", "红塔期货", "云晨期货",
        "鑫鼎盛期货", "神华期货", "通惠期货", "英大期货", "中银国际期货", "中银期货",
        "工银期货", "宁证期货", "上海中期期货", "新世纪期货", "国盛期货", "华西期货",
        "华福期货", "财信期货", "财通期货", "山西期货", "德盛期货", "道通期货",
        "先锋期货", "和合期货", "和融期货", "乾坤期货", "摩根大通期货", "瑞银期货",
        "高盛期货", "东方汇金期货", "中融汇信期货", "国金期货", "招金期货", "天鸿期货",
        # Major brokerage research institutes (P1-4)
        "中金公司", "中信证券", "国泰君安证券", "国泰海通", "海通证券", "广发证券",
        "华泰证券", "招商证券", "中信建投证券", "中国银河证券", "银河证券", "平安证券",
        "国信证券", "开源证券", "华福证券", "山西证券", "光大证券", "申万宏源证券",
        "申万宏源", "华创证券", "中邮证券", "万联证券", "兴业证券", "长江证券",
        "国联民生证券", "民生证券", "东吴证券", "浙商证券", "国海证券", "方正证券",
        "财通证券", "西南证券", "西部证券", "东北证券", "华安证券", "国元证券",
        "首创证券", "华鑫证券", "信达证券", "德邦证券", "东方证券", "东兴证券",
        "国联证券", "华源证券", "中泰证券", "中银证券", "太平洋证券", "华龙证券",
        "中原证券", "财达证券", "财信证券", "东莞证券", "五矿证券", "华金证券",
        "渤海证券", "长城证券", "国新证券", "江海证券", "红塔证券", "天风证券",
        "华西证券", "国金证券", "国盛证券",
    },
    key=lambda name: (-len(name), name),
))
_INST_ALIAS = {
    "申万期货": "申银万国期货",
    "申万宏源期货": "申银万国期货",
    "国投安信期货": "国投期货",
    "鲁证期货": "中泰期货",
    "上海东亚期货": "东亚期货",
    "华泰长城期货": "华泰期货",
    "中银国际期货": "中银期货",
    "中大期货": "物产中大期货",
    "中国银河证券": "银河证券",
    "申万宏源": "申万宏源证券",
}
_INVALID_NAMES = {
    "作者声明", "投资咨询", "从业资格", "研究团队", "研究发展", "研究中心", "期货研究",
    "版权所有", "期货交易", "无关", "相关", "任何", "独立", "客观", "公正", "承诺",
    "保证", "本人", "及其", "所有", "具有", "依据", "免责", "联系", "摘要", "目录", "观点",
    "建议", "提示", "说明", "分析", "数据", "来源", "客户", "市场", "周期", "报告",
}


# Canonical futures product catalog aligned with Gao's PRIORITY_PRODUCTS + core non-ferrous/energy/ags.
PRODUCT_CATALOG: dict[str, dict[str, str]] = {
    "股指期货": {"sector": "股指", "exchange": "CFFEX", "symbol": "IF/IH/IC/IM"},
    **{product: {"sector": "股指", "exchange": "CFFEX", "symbol": symbol}
       for symbol, product in STOCK_INDEX_SYMBOLS.items()},
    "国债期货": {"sector": "金融", "exchange": "CFFEX", "symbol": "TS/TF/T/TL"},
    "金融期货": {"sector": "金融", "exchange": "CFFEX", "symbol": "CFFEX"},
    "螺纹钢": {"sector": "黑色", "exchange": "SHFE", "symbol": "RB"},
    "热轧卷板": {"sector": "黑色", "exchange": "SHFE", "symbol": "HC"},
    "钢材": {"sector": "黑色", "exchange": "SHFE", "symbol": "RB/HC"},
    "铁矿石": {"sector": "黑色", "exchange": "DCE", "symbol": "I"},
    "焦煤": {"sector": "黑色", "exchange": "DCE", "symbol": "JM"},
    "焦炭": {"sector": "黑色", "exchange": "DCE", "symbol": "J"},
    "硅铁": {"sector": "黑色", "exchange": "CZCE", "symbol": "SF"},
    "锰硅": {"sector": "黑色", "exchange": "CZCE", "symbol": "SM"},
    "不锈钢": {"sector": "黑色", "exchange": "SHFE", "symbol": "SS"},
    "废钢": {"sector": "黑色", "exchange": "SPOT", "symbol": "SCRAP"},
    "纯碱": {"sector": "化工", "exchange": "CZCE", "symbol": "SA"},
    "玻璃": {"sector": "化工", "exchange": "CZCE", "symbol": "FG"},
    "甲醇": {"sector": "化工", "exchange": "CZCE", "symbol": "MA"},
    "PTA": {"sector": "化工", "exchange": "CZCE", "symbol": "TA"},
    "乙二醇": {"sector": "化工", "exchange": "DCE", "symbol": "EG"},
    "聚氯乙烯": {"sector": "化工", "exchange": "DCE", "symbol": "V"},
    "尿素": {"sector": "化工", "exchange": "CZCE", "symbol": "UR"},
    "烧碱": {"sector": "化工", "exchange": "CZCE", "symbol": "SH"},
    "铜": {"sector": "有色", "exchange": "SHFE", "symbol": "CU"},
    "铝": {"sector": "有色", "exchange": "SHFE", "symbol": "AL"},
    "氧化铝": {"sector": "有色", "exchange": "SHFE", "symbol": "AO"},
    "锌": {"sector": "有色", "exchange": "SHFE", "symbol": "ZN"},
    "镍": {"sector": "有色", "exchange": "SHFE", "symbol": "NI"},
    "锡": {"sector": "有色", "exchange": "SHFE", "symbol": "SN"},
    "铅": {"sector": "有色", "exchange": "SHFE", "symbol": "PB"},
    "工业硅": {"sector": "新能源", "exchange": "GFEX", "symbol": "SI"},
    "多晶硅": {"sector": "新能源", "exchange": "GFEX", "symbol": "PS"},
    "碳酸锂": {"sector": "新能源", "exchange": "GFEX", "symbol": "LC"},
    "氢氧化锂": {"sector": "新能源", "exchange": "GFEX", "symbol": "LOH"},
    "黄金": {"sector": "贵金属", "exchange": "SHFE", "symbol": "AU"},
    "白银": {"sector": "贵金属", "exchange": "SHFE", "symbol": "AG"},
    "铂钯": {"sector": "贵金属", "exchange": "GFEX", "symbol": "PT/PD"},
    "铂": {"sector": "贵金属", "exchange": "GFEX", "symbol": "PT"},
    "钯": {"sector": "贵金属", "exchange": "GFEX", "symbol": "PD"},
    "原油": {"sector": "能化", "exchange": "INE", "symbol": "SC"},
    "燃料油": {"sector": "能化", "exchange": "SHFE", "symbol": "FU"},
    "沥青": {"sector": "能化", "exchange": "SHFE", "symbol": "BU"},
    "天然橡胶": {"sector": "能化", "exchange": "SHFE", "symbol": "RU"},
    "豆粕": {"sector": "农产品", "exchange": "DCE", "symbol": "M"},
    "豆油": {"sector": "农产品", "exchange": "DCE", "symbol": "Y"},
    "棕榈油": {"sector": "农产品", "exchange": "DCE", "symbol": "P"},
    "菜粕": {"sector": "农产品", "exchange": "CZCE", "symbol": "RM"},
    "菜油": {"sector": "农产品", "exchange": "CZCE", "symbol": "OI"},
    "棉花": {"sector": "农产品", "exchange": "CZCE", "symbol": "CF"},
    "白糖": {"sector": "农产品", "exchange": "CZCE", "symbol": "SR"},
    "玉米": {"sector": "农产品", "exchange": "DCE", "symbol": "C"},
    "生猪": {"sector": "农产品", "exchange": "DCE", "symbol": "LH"},
    "动力煤": {"sector": "黑色", "exchange": "CZCE", "symbol": "ZC"},
    "铸造铝合金": {"sector": "有色", "exchange": "SHFE", "symbol": "AD"},
    "20号胶": {"sector": "能化", "exchange": "INE", "symbol": "NR"},
    "低硫燃料油": {"sector": "能化", "exchange": "INE", "symbol": "LU"},
    "合成橡胶": {"sector": "能化", "exchange": "SHFE", "symbol": "BR"},
    "液化石油气": {"sector": "能化", "exchange": "DCE", "symbol": "PG"},
    "聚丙烯": {"sector": "化工", "exchange": "DCE", "symbol": "PP"},
    "聚乙烯": {"sector": "化工", "exchange": "DCE", "symbol": "L"},
    "苯乙烯": {"sector": "化工", "exchange": "DCE", "symbol": "EB"},
    "纯苯": {"sector": "化工", "exchange": "DCE", "symbol": "BZ"},
    "丙烯": {"sector": "化工", "exchange": "CZCE", "symbol": "PL"},
    "短纤": {"sector": "化工", "exchange": "CZCE", "symbol": "PF"},
    "瓶片": {"sector": "化工", "exchange": "CZCE", "symbol": "PR"},
    "大豆": {"sector": "农产品", "exchange": "DCE", "symbol": "A/B"},
    "豆一": {"sector": "农产品", "exchange": "DCE", "symbol": "A"},
    "豆二": {"sector": "农产品", "exchange": "DCE", "symbol": "B"},
    "小麦": {"sector": "农产品", "exchange": "CZCE", "symbol": "WH/PM"},
    "玉米淀粉": {"sector": "农产品", "exchange": "DCE", "symbol": "CS"},
    "鸡蛋": {"sector": "农产品", "exchange": "DCE", "symbol": "JD"},
    "苹果": {"sector": "农产品", "exchange": "CZCE", "symbol": "AP"},
    "红枣": {"sector": "农产品", "exchange": "CZCE", "symbol": "CJ"},
    "花生": {"sector": "农产品", "exchange": "CZCE", "symbol": "PK"},
    "棉纱": {"sector": "农产品", "exchange": "CZCE", "symbol": "CY"},
    "原木": {"sector": "农产品", "exchange": "DCE", "symbol": "LG"},
    "纸浆": {"sector": "农产品", "exchange": "SHFE", "symbol": "SP"},
    "双胶纸": {"sector": "农产品", "exchange": "SHFE", "symbol": "OP"},
    "集运指数（欧线）": {"sector": "航运", "exchange": "INE", "symbol": "EC"},
}

PRODUCT_SYNONYMS: dict[str, str] = {
    "股指": "股指期货", "期指": "股指期货", "四大期指": "股指期货",
    "股指衍生品": "股指期货", "股指期权": "股指期货",
    "国债": "国债期货", "利率期货": "国债期货", "金融衍生品": "金融期货",
    "沪深300": "沪深300股指", "上证50": "上证50股指",
    "中证500": "中证500股指", "中证1000": "中证1000股指",
    **{symbol.lower(): product for symbol, product in STOCK_INDEX_SYMBOLS.items()},
    "热卷": "热轧卷板",
    "热轧": "热轧卷板",
    "螺纹": "螺纹钢",
    "油价": "原油",
    "石油": "原油",
    "布伦特": "原油",
    "布油": "原油",
    "美油": "原油",
    "brent": "原油",
    "sc原油": "原油",
    "wti": "原油",
    "沪铜": "铜",
    "伦铜": "铜",
    "电解铜": "铜",
    "铜价": "铜",
    "沪铝": "铝",
    "伦铝": "铝",
    "铝价": "铝",
    "沪镍": "镍",
    "伦镍": "镍",
    "镍价": "镍",
    "沪锡": "锡",
    "伦锡": "锡",
    "锡价": "锡",
    "精锡": "锡",
    "锡锭": "锡",
    "沪锌": "锌",
    "伦锌": "锌",
    "锌价": "锌",
    "沪铅": "铅",
    "伦铅": "铅",
    "铅价": "铅",
    "沪金": "黄金",
    "金价": "黄金",
    "伦敦金": "黄金",
    "comex黄金": "黄金",
    "沪银": "白银",
    "银价": "白银",
    "伦敦银": "白银",
    "comex白银": "白银",
    "硅价": "工业硅",
    "锂": "碳酸锂",
    "锂盐": "碳酸锂",
    "电池级碳酸锂": "碳酸锂",
    "工业级碳酸锂": "碳酸锂",
    "橡胶": "天然橡胶",
    "天胶": "天然橡胶",
    "沪胶": "天然橡胶",
    "全乳胶": "天然橡胶",
    "标胶": "20号胶",
    "20号橡胶": "20号胶",
    "tsr20": "20号胶",
    "合成胶": "合成橡胶",
    "顺丁胶": "合成橡胶",
    "丁二烯胶": "合成橡胶",
    "pvc": "聚氯乙烯",
    "双焦": "焦煤/焦炭",
    "焦煤焦炭": "焦煤/焦炭",
    "双粕": "豆粕/菜粕",
    "硅锰": "锰硅",
    "铁矿": "铁矿石",
    "铂金": "铂",
    "钯金": "钯",
    "铸造铝": "铸造铝合金",
    "铝合金": "铸造铝合金",
    "电解铝": "铝",
    "铝锭": "铝",
    "浮法玻璃": "玻璃",
    "重碱": "纯碱",
    "轻碱": "纯碱",
    "燃油": "燃料油",
    "高硫燃料油": "燃料油",
    "高硫燃油": "燃料油",
    "低硫燃油": "低硫燃料油",
    "顺丁橡胶": "合成橡胶",
    "丁二烯橡胶": "合成橡胶",
    "lpg": "液化石油气",
    "塑料": "聚乙烯",
    "lldpe": "聚乙烯",
    "meg": "乙二醇",
    "涤纶短纤": "短纤",
    "聚酯瓶片": "瓶片",
    "豆类": "大豆",
    "美豆": "大豆",
    "黄大豆1号": "豆一",
    "黄大豆2号": "豆二",
    "连粕": "豆粕",
    "棕油": "棕榈油",
    "马棕": "棕榈油",
    "菜籽油": "菜油",
    "郑油": "菜油",
    "菜籽粕": "菜粕",
    "郑粕": "菜粕",
    "郑棉": "棉花",
    "郑糖": "白糖",
    "针叶浆": "纸浆",
    "阔叶浆": "纸浆",
    "漂针浆": "纸浆",
    "胶版印刷纸": "双胶纸",
    "集运欧线": "集运指数（欧线）",
    "欧线集运": "集运指数（欧线）",
    "欧线": "集运指数（欧线）",
    "集运指数": "集运指数（欧线）",
    "集运": "集运指数（欧线）",
    "集运指数(欧线)": "集运指数（欧线）",
    "精对苯二甲酸": "PTA",
    "pta": "PTA",
}

COMPOUND_PRODUCT_SPLITS = {
    "焦煤/焦炭": ["焦煤", "焦炭"],
    "双焦": ["焦煤", "焦炭"],
    "玻璃/纯碱": ["玻璃", "纯碱"],
    "铂钯": ["铂", "钯"],
    "铜/铝": ["铜", "铝"],
    "锌/镍": ["锌", "镍"],
    "豆粕/豆油": ["豆粕", "豆油"],
    "豆粕/菜粕": ["豆粕", "菜粕"],
    "双粕": ["豆粕", "菜粕"],
    "菜粕/菜油": ["菜粕", "菜油"],
    "黄金/白银": ["黄金", "白银"],
    "金银": ["黄金", "白银"],
}

_INTERMEDIATE_TO_PARENT = {
    "铝土矿": "氧化铝", "预焙阳极": "铝",
    "有机硅": "工业硅", "硅片": "多晶硅", "电池片": "多晶硅",
    "锂辉石": "碳酸锂", "锂云母": "碳酸锂",
    "生铁": "铁矿石", "钢坯": "螺纹钢", "带钢": "热轧卷板", "冷轧": "热轧卷板",
    "兰炭": "硅铁", "石脑油": "原油", "PX": "PTA", "对二甲苯": "PTA",
    "丁二烯": "合成橡胶", "涤纶长丝": "PTA", "聚酯切片": "PTA",
}
_PRODUCT_BY_SYMBOL = {meta["symbol"]: product for product, meta in PRODUCT_CATALOG.items() if "/" not in meta["symbol"]}

_PRODUCT_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("沪深300股指", ("沪深300股指", "沪深300期货", "沪深300期指", "沪深300")),
    ("上证50股指", ("上证50股指", "上证50期货", "上证50期指", "上证50")),
    ("中证500股指", ("中证500股指", "中证500期货", "中证500期指", "中证500")),
    ("中证1000股指", ("中证1000股指", "中证1000期货", "中证1000期指", "中证1000")),
    ("股指期货", ("股指期货", "股指期权", "股指衍生品", "股指", "期指")),
    ("热轧卷板", ("热轧卷板", "热卷")),
    ("螺纹钢", ("螺纹钢", "螺纹")),
    ("铸造铝合金", ("铸造铝合金", "铸造铝", "铝合金")),
    ("工业硅", ("工业硅", "硅价")),
    ("多晶硅", ("多晶硅",)),
    ("碳酸锂", ("碳酸锂", "锂盐")),
    ("氧化铝", ("氧化铝",)),
    ("玻璃", ("玻璃", "浮法")),
    ("纯碱", ("纯碱", "重碱", "轻碱")),
    ("烧碱", ("烧碱",)),
    ("铜", ("沪铜", "伦铜", "电解铜", "铜价", "铜矿", "铜")),
    ("铝", ("沪铝", "伦铝", "铝价", "电解铝", "铝")),
    ("锌", ("沪锌", "伦锌", "锌价", "锌")),
    ("镍", ("沪镍", "伦镍", "镍价", "镍")),
    ("锡", ("沪锡", "伦锡", "锡价", "锡")),
    ("铅", ("沪铅", "铅价", "铅")),
    ("黄金", ("黄金", "沪金", "金价")),
    ("白银", ("白银", "沪银", "银价")),
    ("铂钯", ("铂钯",)),
    ("铂", ("铂金", "铂")),
    ("钯", ("钯金", "钯")),
    ("原油", ("原油", "布伦特", "wti", "油价", "石油")),
    ("低硫燃料油", ("低硫燃料油", "低硫燃油")),
    ("燃料油", ("燃料油", "高硫燃油", "燃油")),
    ("沥青", ("沥青",)),
    ("20号胶", ("20号胶", "20号橡胶", "标胶")),
    ("合成橡胶", ("合成橡胶", "合成胶", "丁二烯橡胶", "顺丁橡胶")),
    ("天然橡胶", ("天然橡胶", "沪胶", "天胶", "橡胶")),
    ("液化石油气", ("液化石油气", "LPG", "lpg")),
    ("焦煤", ("焦煤",)),
    ("焦炭", ("焦炭",)),
    ("铁矿石", ("铁矿石", "铁矿")),
    ("硅铁", ("硅铁",)),
    ("锰硅", ("锰硅", "硅锰")),
    ("不锈钢", ("不锈钢",)),
    ("动力煤", ("动力煤",)),
    ("甲醇", ("甲醇",)),
    ("PTA", ("PTA", "pta", "精对苯二甲酸")),
    ("乙二醇", ("乙二醇", "MEG")),
    ("聚氯乙烯", ("聚氯乙烯", "PVC", "pvc")),
    ("聚丙烯", ("聚丙烯",)),
    ("聚乙烯", ("聚乙烯", "LLDPE", "塑料")),
    ("苯乙烯", ("苯乙烯",)),
    ("纯苯", ("纯苯",)),
    ("丙烯", ("丙烯",)),
    ("短纤", ("短纤", "涤纶短纤")),
    ("瓶片", ("瓶片", "聚酯瓶片")),
    ("尿素", ("尿素",)),
    ("豆粕", ("豆粕", "连粕")),
    ("豆油", ("豆油",)),
    ("棕榈油", ("棕榈油", "棕油")),
    ("菜粕", ("菜粕", "菜籽粕")),
    ("菜油", ("菜油", "菜籽油")),
    ("豆一", ("豆一", "黄大豆1号")),
    ("豆二", ("豆二", "黄大豆2号")),
    ("大豆", ("大豆", "美豆")),
    ("玉米淀粉", ("玉米淀粉",)),
    ("玉米", ("玉米",)),
    ("小麦", ("小麦",)),
    ("生猪", ("生猪",)),
    ("鸡蛋", ("鸡蛋",)),
    ("苹果", ("苹果",)),
    ("红枣", ("红枣",)),
    ("花生", ("花生",)),
    ("棉纱", ("棉纱",)),
    ("棉花", ("棉花", "郑棉")),
    ("白糖", ("白糖", "郑糖")),
    ("原木", ("原木",)),
    ("双胶纸", ("双胶纸", "胶版印刷纸")),
    ("纸浆", ("纸浆", "针叶浆", "阔叶浆")),
    ("集运指数（欧线）", ("集运指数（欧线）", "集运指数(欧线)", "欧线集运", "集运欧线", "集运指数")),
)

# Slot weights aligned directly with Gao's 02_text_to_score.py SLOT_WEIGHTS.
QUANT_SLOT_WEIGHTS: dict[str, float] = {
    "rating": 1.0,
    "price": 0.8,
    "demand": 0.6,
    "supply": 0.5,
    "inventory": 0.5,
    "cost_profit": 0.4,
    "basis_spread": 0.4,
    "policy": 0.4,
    "risk": 0.3,
    "other": 0.2,
}

HORIZON_DAYS_EST: dict[str, int | None] = {
    "daily": 1,
    "short_term": 5,
    "medium_term": 20,
    "long_term": 60,
    "unspecified": None,
}

_CONVICTION_MAG: dict[str, float] = {
    "strong": 2.0,
    "moderate": 1.0,
    "hedged": 0.5,
    "unknown": 1.0,
}

ADMITTED_REVIEW_STATUSES: frozenset[str] = frozenset({"verified", "code_validated"})


def is_admitted_status(status: str | None) -> bool:
    """Return True for items admitted into signals/scoring (LLM-verified or single-pass code-validated)."""
    return status in ADMITTED_REVIEW_STATUSES


_GENERIC_OR_PARENT_TP = {
    "股指期货": set(STOCK_INDEX_SYMBOLS.values()),
    "macro_or_sector": {"*"},
    "macro": {"*"},
    "宏观": {"*"},
    "宏观或板块": {"*"},
    "期货市场": {"*"},
    "市场": {"*"},
    "商品": {"*"},
    "板块": {"*"},
    "unknown": {"*"},
    "综合": {"*"},
    "钢材": {"螺纹钢", "热轧卷板"},
    "钢铁": {"螺纹钢", "热轧卷板"},
    "黑色": {"螺纹钢", "热轧卷板", "铁矿石", "焦煤", "焦炭"},
    "黑色板块": {"螺纹钢", "热轧卷板", "铁矿石", "焦煤", "焦炭"},
    "黑色金属": {"螺纹钢", "热轧卷板", "铁矿石", "焦煤", "焦炭"},
    "黑色系": {"螺纹钢", "热轧卷板", "铁矿石", "焦煤", "焦炭"},
    "双硅": {"工业硅", "多晶硅"},
    "新能源": {"工业硅", "多晶硅", "碳酸锂"},
    "有色": {"铜", "铝", "氧化铝", "锌", "镍", "锡", "铅", "铸造铝合金"},
    "有色金属": {"铜", "铝", "氧化铝", "锌", "镍", "锡", "铅", "铸造铝合金"},
    "有色板块": {"铜", "铝", "氧化铝", "锌", "镍", "锡", "铅", "铸造铝合金"},
    "基本金属": {"铜", "铝", "氧化铝", "锌", "镍", "锡", "铅", "铸造铝合金"},
    "贵金属": {"黄金", "白银", "铂", "钯"},
    "贵金属板块": {"黄金", "白银", "铂", "钯"},
    "油脂": {"豆油", "棕榈油", "菜油"},
    "油脂油料": {"大豆", "豆一", "豆二", "豆粕", "豆油", "棕榈油", "菜粕", "菜油"},
    "油粕": {"豆粕", "菜粕", "豆油", "棕榈油", "菜油"},
    "聚烯烃": {"聚乙烯", "聚丙烯"},
    "聚酯": {"PTA", "乙二醇", "短纤", "瓶片"},
    "能源": {"原油", "燃料油", "低硫燃料油", "沥青", "液化石油气"},
    "能化": {
        "原油", "燃料油", "低硫燃料油", "沥青", "液化石油气",
        "天然橡胶", "20号胶", "合成橡胶", "甲醇", "聚乙烯", "聚丙烯",
        "聚氯乙烯", "苯乙烯", "纯苯", "丙烯", "PTA", "乙二醇", "短纤", "瓶片",
        "尿素", "纯碱", "玻璃", "烧碱",
    },
    "化工": {
        "纯碱", "玻璃", "甲醇", "PTA", "乙二醇", "聚氯乙烯", "尿素", "烧碱",
        "聚乙烯", "聚丙烯", "苯乙烯", "纯苯", "丙烯", "短纤", "瓶片",
    },
    "铁合金": {"硅铁", "锰硅"},
    "双合金": {"硅铁", "锰硅"},
    "橡胶板块": {"天然橡胶", "20号胶", "合成橡胶"},
    "农产品": {
        "大豆", "豆一", "豆二", "豆粕", "豆油", "棕榈油", "菜粕", "菜油",
        "棉花", "棉纱", "白糖", "玉米", "玉米淀粉", "鸡蛋", "生猪", "苹果",
        "红枣", "花生", "小麦", "原木", "纸浆", "双胶纸",
    },
}
_STEEL_DUAL_GENERIC = {"钢材", "钢铁", "黑色", "黑色板块", "黑色金属", "黑色系", "macro_or_sector", "宏观或板块", "期货市场", "unknown"}
_TECH_LEVEL_RE = re.compile(r"支撑.*压力|压力.*支撑|支撑位|阻力位|压力位")
_OUTLOOK_FORECAST_RE = re.compile(r"偏强|偏弱|看涨|看跌|看多|看空|建议|预计|展望|思路|企稳运行|震荡运行|延续.*震荡|走势评级")
_HISTORICAL_RECAP_RE = re.compile(
    r"(?:本周|上周|本月|上月|昨日|今日|日内|周内|节后|盘中).{0,18}(?:下跌|上涨|再跌|再涨|收跌|收涨|下挫|回落|反弹|跌幅|涨幅|破位|小幅下跌|小幅上涨|走弱|走强)"
    r"|A股.{0,12}股价|上市公司股价"
)
_FORWARD_OUTLOOK_RE = re.compile(
    r"预计|预期|展望|后市|下周|未来|策略|建议|有望|或将|大概率|延续|区间|维持|运行|支撑|承压下寻|强弱分析|震荡偏|偏强运行|偏弱运行|多看少动|关注"
)


_TREASURY_FUTURES_RE = re.compile(
    r"国债期货|利率债|(?<![A-Za-z0-9])(?:TS|TF|TL)(?:\d{2,4})?(?![A-Za-z0-9])|(?<![A-Za-z0-9])T\d{3,4}(?![A-Za-z0-9])",
    re.ASCII,
)
_STOCK_INDEX_MENTION_RE = re.compile(
    r"股指|期指|沪深300|上证50|中证(?:500|1000)|(?<![A-Za-z0-9])(?:IF|IH|IC|IM)(?:\d{2,4})?(?![A-Za-z0-9])",
    re.ASCII,
)


def _is_treasury_futures_only(tp: str, subject: str) -> bool:
    """Return True when target_product/subject refers to treasury futures (TF/T/TS/TL/国债期货) rather than stock index."""
    if tp and _TREASURY_FUTURES_RE.search(tp) and not _STOCK_INDEX_MENTION_RE.search(tp):
        return True
    if subject and _TREASURY_FUTURES_RE.search(subject) and not _STOCK_INDEX_MENTION_RE.search(subject):
        if not tp or tp in _GENERIC_OR_PARENT_TP or tp in {"股指期货", "国债期货", "国债"}:
            return True
    return False


def resolve_view_product(row: dict[str, Any]) -> str:
    """Resolve a canonical commodity product for a subjective view row."""
    if "usage_product" in row:
        if row["usage_product"]:
            return row["usage_product"]
        if row.get("usage_context_only") or row.get("target_product") in BASKETS:
            return row.get("target_product") or "其他"
        return _catalog_view_product(row)
    product, context_only = product_scope(row)
    if context_only or product == "铜":
        return product
    return _catalog_view_product(row)


def _catalog_view_product(row: dict[str, Any]) -> str:
    meta_products = [p for p in (row.get("products") or []) if p]
    tp = (row.get("target_product") or "").strip()
    subject = (row.get("subject") or "").strip()
    if _is_treasury_futures_only(tp, subject):
        return "国债期货"
    chain_node = _chain_node(tp) or _chain_node(subject)
    if chain_node:
        return _INTERMEDIATE_TO_PARENT[chain_node]
    if tp:
        if tp in COMPOUND_PRODUCT_SPLITS:
            return tp
        norm_tp = PRODUCT_SYNONYMS.get(tp.lower(), PRODUCT_SYNONYMS.get(tp, tp))
        if len(meta_products) == 1:
            mp = _controlled_product(meta_products[0])
            parents = _GENERIC_OR_PARENT_TP.get(norm_tp) or _GENERIC_OR_PARENT_TP.get(tp.lower())
            if parents and ("*" in parents or mp in parents):
                return _controlled_product(mp)
        elif len(meta_products) >= 2 and set(meta_products).issubset({"螺纹钢", "热轧卷板", "钢材"}):
            if norm_tp in _STEEL_DUAL_GENERIC or tp.lower() in _STEEL_DUAL_GENERIC:
                return "钢材"
        return _controlled_product(norm_tp)
    if len(meta_products) == 1:
        p0 = meta_products[0]
        return _controlled_product(p0)

    text_blob = f"{row.get('subject') or ''} {row.get('statement') or ''}"
    index_contracts = {STOCK_INDEX_SYMBOLS[m[1].upper()] for m in STOCK_INDEX_CONTRACT.finditer(text_blob)}
    if len(index_contracts) == 1:
        return next(iter(index_contracts))
    matched: list[str] = []
    if meta_products:
        for mp in meta_products:
            kws = next((k for name, k in _PRODUCT_KEYWORDS if name == mp), (mp,))
            if any(kw in text_blob for kw in kws):
                matched.append(mp)
        if len(matched) == 1:
            return _controlled_product(matched[0])
        if matched:
            return _controlled_product("/".join(matched))
        return _controlled_product("/".join(meta_products))


    for cname, kws in _PRODUCT_KEYWORDS:
        if any(kw in text_blob for kw in kws):
            return cname
    return "其他"


def _chain_node(raw: str) -> str | None:
    key = "PX" if raw.lower() == "px" else raw
    return key if key in _INTERMEDIATE_TO_PARENT else None


_COMPOUND_DELIM_RE = re.compile(
    r"[/／&＆、,，]|(?<=[\u4e00-\u9fff0-9A-Za-z])(?:及|与|和)(?=[\u4e00-\u9fff0-9A-Za-z])"
)


def _compound_products(product: str) -> list[str]:
    if product in COMPOUND_PRODUCT_SPLITS:
        return COMPOUND_PRODUCT_SPLITS[product]
    if product in PRODUCT_CATALOG:
        return []
    if _COMPOUND_DELIM_RE.search(product):
        parts = [p.strip() for p in _COMPOUND_DELIM_RE.split(product) if p.strip()]
        if len(parts) < 2:
            return []
        canonical: list[str] = []
        for p in parts:
            norm = PRODUCT_SYNONYMS.get(p.lower(), PRODUCT_SYNONYMS.get(p, p))
            if norm in COMPOUND_PRODUCT_SPLITS:
                canonical.extend(COMPOUND_PRODUCT_SPLITS[norm])
            elif norm in PRODUCT_CATALOG:
                canonical.append(norm)
            else:
                m_sym = re.fullmatch(r"([A-Za-z]{1,3})(?:\d{2,4})?", norm)
                mapped = _PRODUCT_BY_SYMBOL.get(m_sym[1].upper()) if m_sym else None
                if mapped:
                    canonical.append(mapped)
                else:
                    return []
        return list(dict.fromkeys(canonical))
    return []


def _controlled_product(raw: str) -> str:
    node = _chain_node(raw)
    if node:
        return _INTERMEDIATE_TO_PARENT[node]
    product = PRODUCT_SYNONYMS.get(raw.lower(), PRODUCT_SYNONYMS.get(raw, raw))
    if product in PRODUCT_CATALOG or _compound_products(product):
        return product
    contract = re.fullmatch(r"([A-Za-z]{1,3})(?:\d{2,4})?", product)
    if contract:
        return _PRODUCT_BY_SYMBOL.get(contract[1].upper(), "其他")
    return "macro_or_sector" if product in _GENERIC_OR_PARENT_TP else "其他"


def view_implication(row: dict[str, Any]) -> str:
    if price_evidence_hold(row):
        return "unknown"
    raw = (row.get("derived_implication_v1") or row.get("price_implication") or row.get("price_direction") or row.get("direction") or "unknown").strip()
    return {"up": "bullish", "down": "bearish", "flat": "neutral"}.get(raw, raw)


def _to_local_dt(val: Any) -> datetime | None:
    if val is None or val == "":
        return None
    if isinstance(val, datetime):
        dt = val
    else:
        dt = datetime.fromisoformat(str(val).replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(LOCAL_TZ)


def _clean_person_name(cand: str | None) -> str | None:
    if not cand:
        return None
    name = cand.strip(" ：:，,。.;；/()（）")
    if not re.fullmatch(r"[\u4e00-\u9fff]{2,4}", name):
        return None
    if not is_person_candidate(name) or name in _INVALID_NAMES or name in PRODUCT_CATALOG or any(w in name for w in ("期货", "研究", "团队", "声明", "咨询", "资格", "报告", "公司", "作者")):
        return None
    return name


def _parse_author_from_text(p1: str, plast: str, p_all_texts: list[str], products: list[str] | None = None) -> tuple[str | None, str | None, str | None]:
    """Deterministically parse (institution, analyst_name, analyst_cert) from PDF first/last/inner pages."""
    blob = f"{p1}\n{plast}\n" + "\n".join(p_all_texts)
    inst = None
    for known in _KNOWN_INSTITUTIONS:
        if known in blob:
            inst = _INST_ALIAS.get(known, known)
            break

    name, cert, _ = resolve_byline([p1, plast, *p_all_texts], products or [], _clean_person_name)
    return inst, name, cert


_PDF_DATE_RE = re.compile(
    r"D:(\d{4})(\d{2})(\d{2})(\d{2})?(\d{2})?(\d{2})?(Z|[+-]\d{2}'?\d{2}'?)?"
)
_COVER_DATE_RE = re.compile(
    r"(202\d)\s*[年/\-\.]\s*(\d{1,2})\s*[月/\-\.]\s*(\d{1,2})\s*日?"
)
_COVER_RANGE_LINK = r"\s*(?:至|到|[~～—–－−-])\s*"
_COVER_ENDPOINT = (
    r"(?:202\d\s*[年/\-\.]\s*\d{1,2}\s*[月/\-\.]\s*\d{1,2}\s*日?"
    r"|\d{1,2}\s*[月/\-\.]\s*\d{1,2}\s*日?"
    r"|\d{1,2}\s*日)"
)
_COVER_RANGE_AFTER = re.compile(_COVER_RANGE_LINK + _COVER_ENDPOINT)
_COVER_RANGE_BEFORE = re.compile(_COVER_ENDPOINT + _COVER_RANGE_LINK + r"$")


def _parse_pdf_date_str(raw: str | None) -> str | None:
    """Parse PDF metadata date like D:20261117224408+08'00' into ISO-8601 Asia/Shanghai."""
    if not raw:
        return None
    m = _PDF_DATE_RE.search(str(raw).strip())
    if not m:
        return None
    try:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        hh = int(m.group(4) or 0)
        mm = int(m.group(5) or 0)
        ss = int(m.group(6) or 0)
        tz_raw = m.group(7) or ""
        if tz_raw == "Z":
            tz = timezone.utc
        elif tz_raw:
            tclean = tz_raw.replace("'", "")
            sign = 1 if tclean[0] == "+" else -1
            th = int(tclean[1:3])
            tm = int(tclean[3:5]) if len(tclean) >= 5 else 0
            tz = timezone(timedelta(minutes=sign * (th * 60 + tm)))
        else:
            tz = LOCAL_TZ
        dt = datetime(y, mo, d, hh, mm, ss, tzinfo=tz).astimezone(LOCAL_TZ)
        return dt.isoformat(timespec="seconds")
    except (ValueError, TypeError):
        return None


def _parse_cover_report_date(p1_text: str, ref_filename_date: str | None = None) -> str | None:
    """Extract printed report date from the top header/cover lines of page 1 (ignoring license years & coverage ranges)."""
    if not p1_text:
        return None
    ref_obj: date | None = None
    if ref_filename_date:
        try:
            ref_obj = date.fromisoformat(str(ref_filename_date)[:10])
        except ValueError:
            ref_obj = None
    lines = [ln.strip() for ln in p1_text.splitlines() if ln.strip()][:30]
    best: str | None = None
    best_dist = 999999
    for ln in lines:
        if any(skip in ln for skip in ("证监许可", "许可证", "营业执照", "数据截至")):
            continue
        for m in _COVER_DATE_RE.finditer(ln):
            # Skip weekly/period coverage ranges (e.g. 2026年11月16日-2026年11月22日, 2026/11/16-11/22)
            # so coverage end-dates are never mistaken for report publication dates.
            if _COVER_RANGE_AFTER.match(ln, m.end()) or _COVER_RANGE_BEFORE.search(ln[:m.start()]):
                continue
            try:
                cand = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            except ValueError:
                continue
            if ref_obj is not None:
                dist = abs((cand - ref_obj).days)
                if dist <= 45 and dist < best_dist:
                    best_dist = dist
                    best = cand.isoformat()
            elif best is None:
                best = cand.isoformat()
    return best


_AUTHOR_CACHE_LOCK = threading.RLock()
_MEM_AUTHOR_CACHE: dict[str, dict[str, Any]] | None = None
_MEM_CERT_TO_INST: dict[str, str] | None = None
_MEM_CERT_INSTS: dict[str, set[str]] = {}


def _build_cert_to_institution_map(cache: dict[str, dict[str, Any]]) -> dict[str, str]:
    """Build strictly unambiguous 1-to-1 analyst certificate (Z00/F0) -> canonical institution lookup."""
    by_cert: dict[str, set[str]] = {}
    for entry in cache.values():
        if not isinstance(entry, dict):
            continue
        inst = entry.get("institution")
        cert = entry.get("analyst_cert")
        if not inst or inst == "未知机构" or not cert:
            continue
        canon_inst = _INST_ALIAS.get(inst, inst)
        for token in _CERT_RE.findall(str(cert)):
            by_cert.setdefault(token, set()).add(canon_inst)
    return {cert: next(iter(insts)) for cert, insts in by_cert.items() if len(insts) == 1}


def _index_cert_entry(institution: str | None, analyst_cert: str | None) -> None:
    """Incrementally register a (institution, analyst_cert) pair in O(1) without rescanning all SHAs."""
    global _MEM_CERT_TO_INST
    if not institution or institution == "未知机构" or not analyst_cert:
        return
    canon_inst = _INST_ALIAS.get(institution, institution)
    if _MEM_CERT_TO_INST is None:
        _MEM_CERT_TO_INST = {}
    for token in _CERT_RE.findall(str(analyst_cert)):
        insts = _MEM_CERT_INSTS.setdefault(token, set())
        insts.add(canon_inst)
        if len(insts) == 1:
            _MEM_CERT_TO_INST[token] = canon_inst
        else:
            _MEM_CERT_TO_INST.pop(token, None)


def _format_db_identity_row(row: dict[str, Any]) -> dict[str, str | None]:
    doc_d = row.get("doc_report_date")
    if isinstance(doc_d, date):
        doc_d_str = doc_d.isoformat()
    else:
        doc_d_str = str(doc_d)[:10] if doc_d else None
    pdf_dt = _to_local_dt(row.get("pdf_created_at"))
    return {
        "identity_version": row.get("identity_version"),
        "byline_evidence": row.get("byline_evidence"),
        "institution": row.get("institution"),
        "analyst_name": row.get("analyst_name"),
        "analyst_cert": row.get("analyst_cert"),
        "author_display": row.get("author_display") or row.get("institution") or row.get("analyst_name") or "未知机构",
        "doc_report_date": doc_d_str,
        "pdf_created_at": pdf_dt.isoformat(timespec="seconds") if pdf_dt else None,
    }


def _has_identities_table(conn) -> bool:
    if conn is None:
        return False
    try:
        row = conn.execute("SELECT to_regclass('ima_reports.digest_v2_report_identities') AS reg").fetchone()
        return isinstance(row, dict) and isinstance(row.get("reg"), str) and bool(row["reg"])
    except Exception:
        return False


def _conn_is_writable(conn) -> bool:
    if conn is None:
        return False
    try:
        if getattr(conn, "read_only", False):
            return False
        row = conn.execute("SHOW transaction_read_only").fetchone()
        if isinstance(row, dict):
            val = next(iter(row.values()), "on")
        elif row:
            val = row[0]
        else:
            val = "on"
        return str(val).lower() != "on"
    except Exception:
        return False


def load_report_identities_from_db(conn, shas: Sequence[str] | None = None) -> dict[str, dict[str, str | None]]:
    """Batch-load cached report identities from ima_reports.digest_v2_report_identities."""
    if conn is None or not _has_identities_table(conn):
        return {}
    if shas is not None:
        sha_list = list(dict.fromkeys(s for s in shas if s))
        if not sha_list:
            return {}
        rows = conn.execute(
            """
            SELECT pdf_sha256, identity_version, byline_evidence, institution, analyst_name, analyst_cert,
                   author_display, doc_report_date, pdf_created_at
            FROM ima_reports.digest_v2_report_identities
            WHERE pdf_sha256 = ANY(%s::text[])
            """,
            (sha_list,),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT pdf_sha256, identity_version, byline_evidence, institution, analyst_name, analyst_cert,
                   author_display, doc_report_date, pdf_created_at
            FROM ima_reports.digest_v2_report_identities
            """
        ).fetchall()
    out: dict[str, dict[str, str | None]] = {}
    with _AUTHOR_CACHE_LOCK:
        cache = _ensure_author_cache_locked()
        for r in rows:
            sha = r["pdf_sha256"]
            ident = _format_db_identity_row(r)
            out[sha] = ident
            cache[sha] = ident
            _index_cert_entry(ident.get("institution"), ident.get("analyst_cert"))
    return out


def upsert_report_identity_db(
    conn,
    sha: str,
    ident: dict[str, Any],
    *,
    publish_date: str | None = None,
    publish_date_source: str | None = None,
    source_available_at: Any = None,
) -> bool:
    """Upsert a single report identity row into PG without rewriting any JSON file."""
    if not sha or conn is None or not _has_identities_table(conn) or not _conn_is_writable(conn):
        return False
    from psycopg.types.json import Jsonb

    doc_d = _parse_iso_date(ident.get("doc_report_date"))
    pdf_dt = _to_local_dt(ident.get("pdf_created_at"))
    sa_dt = _to_local_dt(source_available_at)
    conn.execute(
        """
        INSERT INTO ima_reports.digest_v2_report_identities (
            pdf_sha256, institution, analyst_name, analyst_cert, author_display,
            doc_report_date, pdf_created_at, publish_date, publish_date_source,
            identity_version, byline_evidence, source_available_at, updated_at
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now())
        ON CONFLICT (pdf_sha256) DO UPDATE SET
            identity_version = EXCLUDED.identity_version,
            byline_evidence = EXCLUDED.byline_evidence,
            institution = EXCLUDED.institution,
            analyst_name = EXCLUDED.analyst_name,
            analyst_cert = EXCLUDED.analyst_cert,
            author_display = EXCLUDED.author_display,
            doc_report_date = EXCLUDED.doc_report_date,
            pdf_created_at = EXCLUDED.pdf_created_at,
            publish_date = COALESCE(EXCLUDED.publish_date, ima_reports.digest_v2_report_identities.publish_date),
            publish_date_source = COALESCE(EXCLUDED.publish_date_source, ima_reports.digest_v2_report_identities.publish_date_source),
            source_available_at = COALESCE(EXCLUDED.source_available_at, ima_reports.digest_v2_report_identities.source_available_at),
            updated_at = now()
        WHERE EXCLUDED.identity_version IS NOT NULL OR digest_v2_report_identities.identity_version IS NULL
        """,
        (
            sha,
            ident.get("institution"),
            ident.get("analyst_name"),
            ident.get("analyst_cert"),
            ident.get("author_display") or ident.get("institution") or ident.get("analyst_name") or "未知机构",
            doc_d,
            pdf_dt,
            publish_date,
            publish_date_source,
            ident.get("identity_version"),
            Jsonb(ident["byline_evidence"]) if ident.get("byline_evidence") else None,
            sa_dt,
        ),
    )
    return True


def _ensure_author_cache_locked(cache_path: Path = AUTHOR_CACHE_PATH) -> dict[str, dict[str, Any]]:
    global _MEM_AUTHOR_CACHE, _MEM_CERT_TO_INST, _MEM_CERT_INSTS
    if _MEM_AUTHOR_CACHE is None:
        seed_path = _AUTHOR_CACHE_SEED if cache_path == AUTHOR_CACHE_PATH and not cache_path.is_file() else cache_path
        if seed_path.is_file():
            try:
                _MEM_AUTHOR_CACHE = json.loads(seed_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                _MEM_AUTHOR_CACHE = {}
        else:
            _MEM_AUTHOR_CACHE = {}
        _MEM_CERT_INSTS = {}
        _MEM_CERT_TO_INST = {}
        for entry in _MEM_AUTHOR_CACHE.values():
            if isinstance(entry, dict):
                _index_cert_entry(entry.get("institution"), entry.get("analyst_cert"))
    return _MEM_AUTHOR_CACHE


def _ensure_author_cache(cache_path: Path = AUTHOR_CACHE_PATH) -> dict[str, dict[str, Any]]:
    with _AUTHOR_CACHE_LOCK:
        return _ensure_author_cache_locked(cache_path)


def reset_author_cache_memory() -> None:
    """Reset in-process author identity cache (for isolated tests)."""
    global _MEM_AUTHOR_CACHE, _MEM_CERT_TO_INST, _MEM_CERT_INSTS
    with _AUTHOR_CACHE_LOCK:
        _MEM_AUTHOR_CACHE = None
        _MEM_CERT_TO_INST = None
        _MEM_CERT_INSTS = {}


def resolve_institution_from_cert(
    analyst_cert: str | None,
    cert_map: dict[str, str] | None = None,
) -> str | None:
    """Resolve canonical institution deterministically from an analyst Z00/F0 certificate number."""
    if not analyst_cert:
        return None
    if cert_map is None:
        with _AUTHOR_CACHE_LOCK:
            _ensure_author_cache_locked()
            cert_map = dict(_MEM_CERT_TO_INST or {})
    hits = {cert_map[tok] for tok in _CERT_RE.findall(str(analyst_cert)) if tok in cert_map}
    return next(iter(hits)) if len(hits) == 1 else None


def _match_institution_in_text(text: str | None) -> str | None:
    if not text:
        return None
    for known in _KNOWN_INSTITUTIONS:
        if known in text:
            return _INST_ALIAS.get(known, known)
    return None


def _recover_missing_institution(
    cached: dict[str, str | None],
    *,
    title: str | None = None,
    db_publishers: list[str] | None = None,
) -> dict[str, str | None]:
    if not cached.get("institution"):
        recovered = (
            next((_INST_ALIAS.get(p, p) for p in (db_publishers or []) if p), None)
            or _match_institution_in_text(title)
            or resolve_institution_from_cert(cached.get("analyst_cert"))
        )
        if recovered:
            cached["institution"] = recovered
            aname = cached.get("analyst_name")
            cached["author_display"] = f"{recovered} · {aname}" if aname else recovered
    return cached


def preserve_unresolved_byline(previous, current):
    return bool(previous and (
        not current.get("identity_version") or (
            current.get("byline_status") in {"unresolved", "unreadable_signature"}
            and _clean_person_name(previous.get("analyst_name"))
        )
    ))


def extract_report_identity(
    pdf_path: str | None,
    sha: str | None,
    *,
    title: str | None = None,
    db_publishers: list[str] | None = None,
    products: list[str] | None = None,
    filename_date: str | None = None,
    cache_path: Path = AUTHOR_CACHE_PATH,
    conn=None,
    persist_file_cache: bool | None = None,
    source_available_at: Any = None,
    source_sha: str | None = None,
) -> dict[str, str | None]:
    """Resolve (institution, analyst_name, analyst_cert, author_display, doc_report_date, pdf_created_at).

    Uses PG ima_reports.digest_v2_report_identities + thread-safe in-memory cache; never performs
    O(N^2) full-file rewrites of AUTHOR_CACHE_PATH on cache misses unless explicitly requested.
    """
    use_custom_file = (cache_path != AUTHOR_CACHE_PATH)
    should_write_file = bool(persist_file_cache) if persist_file_cache is not None else use_custom_file

    credential_index = current_index()
    cache_versions = identity_cache_versions(products, credential_index)
    previous = None
    if use_custom_file:
        if cache_path.is_file():
            try:
                file_cache = json.loads(cache_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                file_cache = {}
        else:
            file_cache = {}
        if sha and sha in file_cache:
            cached = previous = dict(file_cache[sha])
            if cache_is_current(cached, cache_versions, pdf_path, source_sha or sha):
                return _recover_missing_institution(cached, title=title, db_publishers=db_publishers)
    else:
        with _AUTHOR_CACHE_LOCK:
            cache = _ensure_author_cache_locked(cache_path)
            if sha and sha in cache:
                previous = dict(cache[sha])
        if cache_is_current(previous, cache_versions, pdf_path, source_sha or sha):
            return _recover_missing_institution(previous, title=title, db_publishers=db_publishers)

        if sha and conn is not None:
            db_hit = load_report_identities_from_db(conn, [sha]).get(sha)
            previous = db_hit or previous
            if cache_is_current(db_hit, cache_versions, pdf_path, source_sha or sha):
                return _recover_missing_institution(dict(db_hit), title=title, db_publishers=db_publishers)

    db_inst = next((_INST_ALIAS.get(p, p) for p in (db_publishers or []) if p), None)
    if not db_inst:
        db_inst = _match_institution_in_text(title)

    if not filename_date and title:
        m_fn = re.match(r"^(\d{4})(\d{2})(\d{2})(?!\d)", str(title))
        if m_fn:
            filename_date = f"{m_fn.group(1)}-{m_fn.group(2)}-{m_fn.group(3)}"

    version = None
    byline_evidence = None
    legacy_role_proof = None
    team = None
    decision = {}
    text_inst = None
    analyst_name = None
    analyst_cert = None
    doc_report_date = None
    pdf_created_at = None
    if pdf_path:
        try:
            p = local_path(pdf_path)
            with PYMUPDF_LOCK, pymupdf.open(p) as doc:
                n_pages = len(doc)
                meta = doc.metadata or {}
                pdf_created_at = _parse_pdf_date_str(meta.get("creationDate")) or _parse_pdf_date_str(meta.get("modDate"))
                # Raw text preserves the local byline block on multi-column covers.
                selected_pages = list(dict.fromkeys([0, min(1, n_pages-1), n_pages-1])) if n_pages else []
                if n_pages >= 4 and has_middle_signature(doc[n_pages-2].get_text("text")):
                    selected_pages = list(dict.fromkeys([0, 1, n_pages-2, n_pages-1]))
                pages = [doc[i].get_text("text") for i in selected_pages]
                if pages:
                    signatures = []
                    analyst_name, analyst_cert, team = resolve_byline(pages, products or [], _clean_person_name, evidence=signatures, decision=decision)
                    byline_evidence = {
                        "pages": [i + 1 for i in selected_pages], "status": decision.get("status"),
                        "signatures": [
                            {"page": selected_pages[e["source_index"]] + 1,
                             **{key: value for key, value in e.items() if key != "source_index"}}
                            for e in signatures
                        ],
                    }
                    if (previous and previous.get("byline_evidence") is None and
                            previous.get("analyst_name") and not analyst_name):
                        candidate = non_author_source_role(
                            previous["analyst_name"], title, pages, [i + 1 for i in selected_pages])
                        if candidate and legacy_role_clearable(
                                previous["analyst_name"], candidate,
                                [doc[i].get_text("text") for i in range(n_pages)]):
                            legacy_role_proof = candidate
                            byline_evidence["legacy_source_role"] = candidate
                            if previous.get("analyst_cert"):
                                byline_evidence["unlinked_legacy_credential"] = previous["analyst_cert"]
                    text_inst = _match_institution_in_text("\n".join(pages))
                    doc_report_date = _parse_cover_report_date(pages[0], filename_date)
                    bound_cover = None
                    if decision.get("status") == "unresolved" and not signatures and not team:
                        byline_evidence[CACHE_EVIDENCE_KEY] = cache_evidence(source_sha or sha)
                        bound_cover = resolve_cover_ocr(p, source_sha or sha, doc, _clean_person_name)
                    if bound_cover:
                        analyst_name, analyst_cert, byline_evidence = bound_cover
                        version = cache_versions[2]
                        decision = {"status": "resolved"}
                    elif any(page.strip() for page in pages):
                        version = cache_versions[0]
                    elif (source_sha or sha) and file_sha256(p) == (source_sha or sha):
                        ocr_result = resolve_cached_ocr(source_sha or sha, n_pages, _clean_person_name)
                        if ocr_result:
                            analyst_name, analyst_cert, proof = ocr_result
                            version = cache_versions[1]
                            decision = {"status": "resolved"}
                            byline_evidence = proof
                    if version is None and CACHE_EVIDENCE_KEY in byline_evidence:
                        version = cache_versions[0]
        except (OSError, ValueError, RuntimeError):
            pass

    analyst_cert = checked_certificate(analyst_name, analyst_cert, byline_evidence, credential_index)
    institution = db_inst or text_inst or resolve_institution_from_cert(analyst_cert)
    signature = analyst_name or team
    author_display = f"{institution} · {signature}" if institution and signature else institution or signature or "未知机构"

    res = {
        "identity_version": version,
        "byline_status": decision.get("status"),
        "byline_evidence": byline_evidence if version else None,
        "institution": institution,
        "analyst_name": analyst_name,
        "analyst_cert": analyst_cert,
        "author_display": author_display,
        "doc_report_date": doc_report_date,
        "pdf_created_at": pdf_created_at,
    }
    if preserve_unresolved_byline(previous, res) and not legacy_role_proof:
        return dict(previous)
    if sha:
        if use_custom_file:
            file_cache[sha] = res
            if should_write_file:
                try:
                    write_json(cache_path, file_cache, temp_dir=ROOT / "tmp")
                except OSError:
                    pass
        else:
            with _AUTHOR_CACHE_LOCK:
                cache = _ensure_author_cache_locked(cache_path)
                cache[sha] = res
                _index_cert_entry(institution, analyst_cert)
            if conn is not None:
                pub_date, pub_src = resolve_publish_date(doc_report_date, pdf_created_at, filename_date)
                try:
                    upsert_report_identity_db(
                        conn,
                        sha,
                        res,
                        publish_date=pub_date,
                        publish_date_source=pub_src,
                        source_available_at=source_available_at,
                    )
                except Exception:
                    pass
            elif should_write_file:
                with _AUTHOR_CACHE_LOCK:
                    snapshot = dict(_ensure_author_cache_locked(cache_path))
                try:
                    write_json(cache_path, snapshot, temp_dir=ROOT / "tmp")
                except OSError:
                    pass
    return res


def compute_view_role(row: dict[str, Any]) -> str:
    """Strictly separate Analyst Final Conclusion vs Descriptive Fundamental Driver vs Risk Watch vs Technical Level vs Historical Recap."""
    stance = row.get("stance_type")
    slot = row.get("topic_slot") or "other"
    role = row.get("assertion_role") or "forecast_or_view"
    action = row.get("strategy_action") or "none"
    stmt = f"{row.get('statement') or ''} {row.get('quote') or ''}"

    if row.get("subject_chain_node"):
        return "fundamental_driver"
    if _TECH_LEVEL_RE.search(stmt) and not _OUTLOOK_FORECAST_RE.search(stmt) and action in ("none", "", None):
        return "technical_level"

    if stance == "price_outlook":
        # Non-price slots (e.g. basis_spread / supply import outlook) are fundamental/spread drivers, not outright price conclusions.
        if slot not in ("price", "other", ""):
            return "fundamental_driver"
        # Pure historical price recap or A-share equity recap without forward outlook is NOT a forward price conclusion.
        if _HISTORICAL_RECAP_RE.search(stmt) and not _FORWARD_OUTLOOK_RE.search(stmt) and action in ("none", "", None):
            return "historical_recap"
        return "final_conclusion"

    if stance == "trading_strategy":
        return "final_conclusion"
    if stance == "risk_watch" or role in ("monitoring", "risk_factor") or slot == "risk":
        return "risk_watch"
    if stance == "fundamental_driver" or slot in ("supply", "demand", "inventory", "cost_profit", "basis_spread", "policy"):
        return "fundamental_driver"
    if slot == "price" or action in ("long", "short", "reduce", "hold", "wait_and_see", "range_trade", "spread"):
        if _HISTORICAL_RECAP_RE.search(stmt) and not _FORWARD_OUTLOOK_RE.search(stmt) and action in ("none", "", None):
            return "historical_recap"
        return "final_conclusion"
    return "fundamental_driver"


def compute_quant_slot(row: dict[str, Any]) -> tuple[str, float]:
    stance = row.get("stance_type")
    slot = row.get("topic_slot") or "other"
    action = row.get("strategy_action") or "none"
    if row.get("subject_chain_node"):
        qslot = slot if slot in QUANT_SLOT_WEIGHTS else "other"
    elif stance == "trading_strategy" or action in ("long", "short", "reduce", "hold", "range_trade", "spread"):
        qslot = "rating"
    elif stance == "risk_watch" or slot == "risk":
        qslot = "risk"
    elif stance == "price_outlook" or slot == "price":
        qslot = "price"
    elif slot in QUANT_SLOT_WEIGHTS:
        qslot = slot
    else:
        qslot = "other"
    return qslot, QUANT_SLOT_WEIGHTS[qslot]


def compute_view_score(row: dict[str, Any]) -> tuple[float | None, str]:
    """Deterministic [-2, +2] score matching Gao's rating_score scale."""
    if hold := price_evidence_hold(row):
        return None, f"price_evidence_{hold}"
    imp = view_implication(row)
    if imp == "unknown":
        return None, "unknown_in_source"
    if imp in ("neutral", "range", "two_sided"):
        return 0.0, f"explicit_{imp}"

    conv = row.get("conviction") or "unknown"
    mag = _CONVICTION_MAG.get(conv, 1.0)
    action = row.get("strategy_action") or "none"
    if imp == "bullish" and action == "long":
        mag = 2.0
    elif imp == "bearish" and action == "short":
        mag = 2.0

    if imp == "bullish":
        return round(mag, 2), f"bullish_{conv}"
    if imp == "bearish":
        return round(-mag, 2), f"bearish_{conv}"
    return None, "unmapped_implication"


def compute_signal_eligibility(row: dict[str, Any], view_score: float | None, view_role: str | None = None) -> tuple[str, bool, list[str]]:
    """Backtest/gate eligibility checks: only unconditional, author-attributed Final Conclusions enter trading signals."""
    vrole = view_role or compute_view_role(row)
    reasons: list[str] = []
    if not is_admitted_status(row.get("review_status")):
        reasons.append(f"review_status:{row.get('review_status')}")
    if row.get("attribution_kind") != "author":
        reasons.append(f"attribution:{row.get('attribution_kind')}")
    if vrole == "technical_level":
        reasons.append("technical_range_not_conclusion")
    if vrole == "historical_recap":
        reasons.append("historical_recap_not_conclusion")
    if vrole == "fundamental_driver":
        reasons.append("descriptive_driver_for_framework")
    if row.get("condition_text"):
        reasons.append("conditional_statement")
    if vrole == "risk_watch" or row.get("assertion_role") in ("monitoring", "risk_factor"):
        reasons.append("risk_or_monitoring_only")
    if view_score is None:
        reasons.append("no_directional_score")

    if not reasons:
        return "actionable", True, []
    if "technical_range_not_conclusion" in reasons:
        return "technical_range_not_conclusion", False, reasons
    if "historical_recap_not_conclusion" in reasons:
        return "historical_recap_not_conclusion", False, reasons
    if "descriptive_driver_for_framework" in reasons:
        return "descriptive_driver", False, reasons
    if any(r.startswith("review_status:") for r in reasons):
        return "pending_review", False, reasons
    if any(r.startswith("attribution:") for r in reasons):
        return "third_party_cited", False, reasons
    if "conditional_statement" in reasons or "risk_or_monitoring_only" in reasons:
        return "conditional_or_risk", False, reasons
    return "no_directional_stance", False, reasons


def _parse_iso_date(val: Any) -> date | None:
    if not val:
        return None
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    try:
        return date.fromisoformat(str(val)[:10])
    except ValueError:
        return None


def _next_weekday(d: date) -> date:
    nxt = d + timedelta(days=1)
    while nxt.weekday() >= 5:
        nxt += timedelta(days=1)
    return nxt


def _prev_weekday(d: date) -> date:
    prv = d - timedelta(days=1)
    while prv.weekday() >= 5:
        prv -= timedelta(days=1)
    return prv


def _resolve_decision_ts(row: dict[str, Any]) -> datetime | None:
    """Resolve Asia/Shanghai decision timestamp for strict Point-in-Time futures session alignment.

    When `source_available_at` (e.g. Hibor UploadTime) is present, it is the authoritative
    Point-in-Time availability timestamp converted to Asia/Shanghai (never overridden by an
    earlier title/cover/PDF creation date). When `source_available_at` is absent (IMA rows),
    uses `pdf_created_at or first_seen_at`, never earlier than a valid non-future printed cover
    date (`doc_report_date`), falling back to `18:00` local on `doc_report_date`/`publish_date`/`report_date`.
    """
    source_dt = _to_local_dt(row.get("source_available_at"))
    if source_dt is not None:
        return source_dt

    pdf_dt = _to_local_dt(row.get("pdf_created_at"))
    seen_dt = _to_local_dt(row.get("first_seen_at"))
    ts = pdf_dt or seen_dt
    d_cover = _parse_iso_date(row.get("doc_report_date"))

    if ts is not None:
        if d_cover is not None:
            # Non-future check: ignore clearly erroneous future cover dates while allowing
            # stale template timestamps to be floored up to the actual printed cover date.
            anchor_date = (seen_dt or ts).date()
            max_plausible = max(anchor_date, date.today()) + timedelta(days=7)
            if d_cover <= max_plausible and d_cover > ts.date():
                ts = datetime.combine(d_cover, time(0, 0), LOCAL_TZ)
        return ts

    d_fallback = d_cover or _parse_iso_date(row.get("publish_date")) or _parse_iso_date(row.get("report_date"))
    if d_fallback is not None:
        return datetime.combine(d_fallback, time(18, 0), LOCAL_TZ)
    return None


def compute_effective_trading_day(
    row: dict[str, Any],
    *,
    trading_days: Sequence[str] | None = None,
    night_cutoff: time = NIGHT_SESSION_CUTOFF,
) -> str | None:
    """Compute the earliest China futures close-to-close trading day eligible without look-ahead bias.

    In China commodity futures, close-to-close trading day `T` begins at `prev_trading_day(T) 21:00`
    Asia/Shanghai. Using a 5-minute safety buffer (`20:55`), a report is eligible for trading day `T`
    iff `decision_ts < prev_trading_day(T) 20:55 Asia/Shanghai`.
    """
    dec_ts = _resolve_decision_ts(row)
    if dec_ts is None:
        return None

    if trading_days:
        parsed = sorted(d for d in (_parse_iso_date(x) for x in trading_days) if d is not None)
        if parsed:
            for idx, td in enumerate(parsed):
                prev_td = parsed[idx - 1] if idx > 0 else _prev_weekday(td)
                cutoff_dt = datetime.combine(prev_td, night_cutoff, LOCAL_TZ)
                if dec_ts < cutoff_dt:
                    return td.isoformat()
            # Past end of provided calendar: advance by weekday trading sessions.
            last_td = parsed[-1]
            cur_prev = last_td
            cur_td = _next_weekday(last_td)
            while dec_ts >= datetime.combine(cur_prev, night_cutoff, LOCAL_TZ):
                cur_prev = cur_td
                cur_td = _next_weekday(cur_td)
            return cur_td.isoformat()

    d = dec_ts.date()
    if d.weekday() < 5:
        cutoff_today = datetime.combine(d, night_cutoff, LOCAL_TZ)
        if dec_ts < cutoff_today:
            return _next_weekday(d).isoformat()
        return _next_weekday(_next_weekday(d)).isoformat()
    # Weekend reports arrive after Friday 20:55 (Monday's night session already traded on Friday night).
    next_mon = _next_weekday(d)
    return _next_weekday(next_mon).isoformat()


def enrich_view_labels(row: dict[str, Any]) -> dict[str, Any]:
    """Attach canonical product, author/institution identity, final-conclusion vs driver role, Gao score, and point-in-time labels."""
    item = dict(row)
    item.setdefault("extracted_price_implication", row.get("price_implication"))
    if "usage_conviction" in item:
        conviction, action = item["usage_conviction"], item["usage_strategy_action"]
    else:
        conviction, action = explicit_wording(item)
    if conviction:
        item["conviction"] = conviction
    if action:
        item["strategy_action"] = action
    if item.get("derived_implication_v1") and not price_evidence_hold(item):
        item["price_implication"] = item["derived_implication_v1"]
    tp = (item.get("target_product") or "").strip()
    subject = (item.get("subject") or "").strip()
    if _chain_node(tp):
        item["subject_chain_node"] = tp
    elif _chain_node(subject):
        item["subject_chain_node"] = subject
    prod = item.get("resolved_product") or resolve_view_product(item)
    imp = view_implication(item)
    meta = PRODUCT_CATALOG.get(prod, {})
    vrole = compute_view_role(item)
    qslot, slot_w = compute_quant_slot(item)
    score, score_basis = compute_view_score(item)
    elig, is_actionable, elig_reasons = compute_signal_eligibility(item, score, view_role=vrole)

    source_dt = _to_local_dt(item.get("source_available_at"))
    pdf_dt = _to_local_dt(item.get("pdf_created_at"))
    pub_dt = source_dt or pdf_dt or _to_local_dt(item.get("first_seen_at"))
    ing_dt = _to_local_dt(item.get("run_updated_at"))
    if source_dt is not None:
        avail_dt = source_dt
        time_prec = "source_available_utc8"
    elif pub_dt and ing_dt:
        avail_dt = max(pub_dt, ing_dt)
        time_prec = "pdf_sec_utc8" if pdf_dt else "minute_utc8"
    elif pub_dt or ing_dt:
        avail_dt = pub_dt or ing_dt
        time_prec = "pdf_sec_utc8" if pdf_dt else "minute_utc8"
    else:
        rdate = item.get("doc_report_date") or item.get("report_date")
        if rdate:
            d_obj = _parse_iso_date(rdate)
            if d_obj is not None:
                avail_dt = datetime.combine(d_obj, time(18, 0), LOCAL_TZ)
                time_prec = "date_only"
            else:
                avail_dt = None
                time_prec = "unknown"
        else:
            avail_dt = None
            time_prec = "unknown"

    dec_dt = _resolve_decision_ts(item)
    eff_td = compute_effective_trading_day(item)
    cutoff_ref = source_dt or pdf_dt or avail_dt
    night_ref = dec_dt or cutoff_ref

    attrib_w = 1.0 if item.get("attribution_kind") == "author" else 0.3
    item["view_role"] = vrole
    item["resolved_product"] = prod
    item["product_sector"] = meta.get("sector", "其他")
    item["product_symbol"] = meta.get("symbol", "")
    item["implication"] = imp
    hold = price_evidence_hold(row)
    item["effective_price_implication"] = imp
    item["price_evidence_status"] = hold or ("usable" if imp != "unknown" else "unknown")
    if market_side_price_hold(item):
        attribution = item.get("attribution_name") or "市场参与者"
        item["template_statement"] = f"【引述{attribution}】{item.get('statement') or item.get('quote') or ''}"
        item["price_evidence_version"] = MARKET_SIDE_PRICE_VERSION
    item["quant_slot"] = qslot
    item["slot_weight"] = slot_w
    item["attribution_weight"] = attrib_w
    item["view_score"] = score
    item["score_basis"] = score_basis
    item["signal_eligibility"] = elig
    item["is_actionable_signal"] = is_actionable
    item["eligibility_reasons"] = elig_reasons
    item["horizon_days_est"] = HORIZON_DAYS_EST.get(item.get("horizon_bucket") or "unspecified")
    item["source_available_at"] = source_dt.isoformat(timespec="seconds") if source_dt else None
    item["publish_time_est"] = pub_dt.isoformat(timespec="seconds") if pub_dt else None
    item["ingest_time"] = ing_dt.isoformat(timespec="seconds") if ing_dt else None
    item["available_at"] = avail_dt.isoformat(timespec="seconds") if avail_dt else None
    item["decision_ts"] = dec_dt.isoformat(timespec="seconds") if dec_dt else None
    item["effective_trading_day"] = eff_td
    item["time_precision"] = time_prec
    item["after_0900_cutoff"] = bool(cutoff_ref and cutoff_ref.hour >= 9)
    item["before_2100_night_cutoff"] = bool(
        night_ref and (night_ref.hour, night_ref.minute) < (NIGHT_SESSION_CUTOFF.hour, NIGHT_SESSION_CUTOFF.minute)
    )
    return item


def expand_compound_view_rows(item: dict[str, Any]) -> list[dict[str, Any]]:
    """Expand one sourced view per tradable product while retaining the source item ID."""
    if (item.get("evidence") or {}).get("option_order"):
        return []
    product = item.get("resolved_product") or resolve_view_product(item)
    if item.get("is_spread_leg"):
        return [item]
    context_only = item.get("usage_context_only") if "usage_context_only" in item else product_scope(item)[1]
    if item.get("subject_chain_node") and not context_only:
        return [item]
    if item.get("strategy_action") == "spread":
        long = _controlled_product((item.get("long_leg") or "").strip())
        short = _controlled_product((item.get("short_leg") or "").strip())
        if long != short and long in PRODUCT_CATALOG and short in PRODUCT_CATALOG:
            return [
                enrich_view_labels({
                    **item, "resolved_product": leg, "price_implication": side,
                    "stance_type": "trading_strategy", "is_spread_leg": True,
                })
                for leg, side in ((long, "bullish"), (short, "bearish"))
            ]
    if context_only or product in BASKETS:
        return []
    return [
        enrich_view_labels({**item, "resolved_product": leg})
        for leg in _compound_products(product)
    ] or [item]


_HORIZON_RANK = {"short_term": 0, "daily": 1, "unspecified": 2, "medium_term": 3, "long_term": 4}
_SIX_SLOTS = ("rating", "price", "demand", "supply", "inventory", "risk")


def _canon_rank(v: dict[str, Any]) -> tuple[int, int, int, int, int, int, int]:
    """Deterministic rank to pick the single canonical conclusion inside one (pdf, product, horizon)."""
    is_unver = 0 if is_admitted_status(v.get("review_status")) else 1
    has_score = 0 if v.get("view_score") is not None else 1
    is_cond = 1 if v.get("condition_text") else 0
    is_spread = 1 if (v.get("strategy_action") == "spread" or v.get("topic_slot") == "basis_spread") else 0
    stype = 0 if v.get("stance_type") == "price_outlook" else (1 if v.get("stance_type") == "trading_strategy" else 2)
    pno = int(v.get("page_number") or 1)
    pc = int(v.get("page_count") or 1)
    front = (0 if pno <= 4 else 1) if pc >= 4 else 0
    page_tie = pno if pc >= 4 else -pno
    return (is_unver, has_score, 2 if v.get("is_spread_leg") else is_cond, is_spread, front, stype, page_tie)


def dedup_report_horizon_views(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Collapse duplicate final_conclusion views within each (pdf_sha256, resolved_product, horizon_bucket).

    Ensures at most ONE canonical final conclusion per (report, product, horizon), and folds redundant
    `unspecified` clones into an explicit `short_term`/`daily`/`medium_term` conclusion from the same report
    when they express the same directional implication (or same report summary).
    """
    for it in items:
        it["is_horizon_canonical"] = not market_side_price_hold(it)
        it["merged_count"] = 1
        it["merged_pages"] = [int(it.get("page_number") or 1)]
        it["canonical_item_id"] = it.get("item_id")

    by_doc_prod_h: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for it in items:
        if it.get("view_role") != "final_conclusion" or market_side_price_hold(it):
            continue
        sha = str(it.get("pdf_sha256") or it.get("item_id") or "")
        prod = str(it.get("resolved_product") or "")
        hb = str(it.get("horizon_bucket") or "unspecified")
        by_doc_prod_h.setdefault((sha, prod, hb), []).append(it)

    winners_by_doc_prod: dict[tuple[str, str], dict[str, dict[str, Any]]] = {}
    for (sha, prod, hb), group in by_doc_prod_h.items():
        ranked = sorted(group, key=_canon_rank)
        winner = ranked[0]
        pages = sorted({int(x.get("page_number") or 1) for x in group})
        winner["is_horizon_canonical"] = True
        winner["merged_count"] = len(group)
        winner["merged_pages"] = pages
        winner["canonical_item_id"] = winner.get("item_id")
        for dup in ranked[1:]:
            dup["is_horizon_canonical"] = False
            dup["merged_count"] = 0
            dup["merged_pages"] = []
            dup["canonical_item_id"] = winner.get("item_id")
        winners_by_doc_prod.setdefault((sha, prod), {})[hb] = winner

    # Secondary fold: if a single report already has an explicit horizon (short_term/daily/medium_term) AND an
    # `unspecified` final_conclusion that merely restates the same direction (or has no score), fold `unspecified` into it.
    for (sha, prod), hmap in winners_by_doc_prod.items():
        if "unspecified" not in hmap:
            continue
        explicit_keys = [k for k in ("short_term", "daily", "medium_term", "long_term") if k in hmap]
        if not explicit_keys:
            continue
        unspec = hmap["unspecified"]
        target = None
        for ek in explicit_keys:
            cand = hmap[ek]
            if (
                unspec.get("view_score") is None
                or cand.get("implication") == unspec.get("implication")
                or (is_admitted_status(cand.get("review_status")) and unspec.get("stance_type") == "trading_strategy" and unspec.get("implication") == "unknown")
            ):
                target = cand
                break
        if target is not None:
            target["merged_count"] = int(target.get("merged_count") or 1) + int(unspec.get("merged_count") or 1)
            target["merged_pages"] = sorted(set(target.get("merged_pages") or []) | set(unspec.get("merged_pages") or []))
            unspec["is_horizon_canonical"] = False
            unspec["canonical_item_id"] = target.get("item_id")
            for it in items:
                if it.get("canonical_item_id") == unspec.get("item_id"):
                    it["canonical_item_id"] = target.get("item_id")

    return items


def aggregate_bucket_quant_metrics(items: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute report-deduplicated (1 report = 1 vote) daily factor metrics and per-report 6-slot breakdown."""
    dedup_report_horizon_views(items)

    raw_conclusions = [x for x in items if x.get("view_role") == "final_conclusion" and x.get("view_score") is not None]
    conclusions = [x for x in raw_conclusions if x.get("is_horizon_canonical")]
    conclusions_verified = [x for x in conclusions if is_admitted_status(x.get("review_status"))]
    conclusions_actionable = [x for x in conclusions if x.get("is_actionable_signal")]

    drivers = [x for x in items if x.get("view_role") == "fundamental_driver" and x.get("view_score") is not None]
    drivers_verified = [x for x in drivers if is_admitted_status(x.get("review_status"))]
    drivers_pool = drivers_verified or drivers

    # Group by distinct report (pdf_sha256) so 1 report = strictly 1 vote in daily factor aggregation.
    by_report: dict[str, list[dict[str, Any]]] = {}
    for x in items:
        sha = str(x.get("pdf_sha256") or x.get("item_id") or "")
        by_report.setdefault(sha, []).append(x)

    report_events: list[dict[str, Any]] = []
    for sha, ritems in by_report.items():
        r0 = ritems[0]
        r_raw_conc = [x for x in ritems if x.get("view_role") == "final_conclusion" and not market_side_price_hold(x)]
        r_dedup_conc = [x for x in r_raw_conc if x.get("is_horizon_canonical")]
        r_scored_conc_ver = [x for x in r_dedup_conc if is_admitted_status(x.get("review_status")) and x.get("view_score") is not None]
        r_scored_conc_all = [x for x in r_dedup_conc if x.get("view_score") is not None]
        r_conc_pool = r_scored_conc_ver or r_scored_conc_all
        outright = [x for x in r_conc_pool if x.get("strategy_action") != "spread" and x.get("topic_slot") != "basis_spread"]
        if outright:
            r_conc_pool = [x for x in r_conc_pool if not x.get("is_spread_leg")]

        # Prefer short_term/daily > unspecified > medium_term/long_term when computing single-report headline conclusion score.
        if r_conc_pool:
            best_h_rank = min(_HORIZON_RANK.get(str(x.get("horizon_bucket") or "unspecified"), 9) for x in r_conc_pool)
            primary_pool = [x for x in r_conc_pool if _HORIZON_RANK.get(str(x.get("horizon_bucket") or "unspecified"), 9) == best_h_rank]
            admitted_primary = [x for x in primary_pool if is_admitted_status(x.get("review_status"))]
            ev_conc_ver = (
                round(sum(float(x["view_score"]) for x in admitted_primary) / len(admitted_primary), 4)
                if admitted_primary
                else None
            )
            ev_conc_all = round(sum(float(x["view_score"]) for x in primary_pool) / len(primary_pool), 4)
            primary_view = sorted(primary_pool, key=_canon_rank)[0]
        else:
            ev_conc_ver = None
            ev_conc_all = None
            primary_view = sorted(r_dedup_conc, key=_canon_rank)[0] if r_dedup_conc else None

        # 6-slot per-report folding: average within each slot first, then weight by QUANT_SLOT_WEIGHTS.
        slot_vals: dict[str, list[float]] = {s: [] for s in _SIX_SLOTS}
        for x in ritems:
            if x.get("view_score") is None:
                continue
            if x.get("view_role") in ("technical_level", "historical_recap"):
                continue
            if x.get("view_role") == "final_conclusion" and not x.get("is_horizon_canonical"):
                continue
            qs = x.get("quant_slot") or "other"
            if qs in slot_vals:
                slot_vals[qs].append(float(x["view_score"]))
        slot_means: dict[str, float | None] = {
            s: (round(sum(vs) / len(vs), 4) if vs else None) for s, vs in slot_vals.items()
        }
        w_num = sum(slot_means[s] * QUANT_SLOT_WEIGHTS[s] for s in _SIX_SLOTS if slot_means[s] is not None)
        w_den = sum(QUANT_SLOT_WEIGHTS[s] for s in _SIX_SLOTS if slot_means[s] is not None)
        ev_composite = round(w_num / w_den, 4) if w_den > 0 else None

        r_drv = [x for x in ritems if x.get("view_role") == "fundamental_driver" and x.get("view_score") is not None]
        r_drv_pool = [x for x in r_drv if is_admitted_status(x.get("review_status"))] or r_drv
        ev_drv = round(sum(float(x["view_score"]) for x in r_drv_pool) / len(r_drv_pool), 4) if r_drv_pool else None

        r_drv_all = [x for x in ritems if x.get("view_role") == "fundamental_driver"]
        r_risk_all = [x for x in ritems if x.get("view_role") == "risk_watch"]
        drv_bull = sum(1 for x in r_drv_pool if x.get("implication") == "bullish")
        drv_bear = sum(1 for x in r_drv_pool if x.get("implication") == "bearish")
        drv_neu = sum(1 for x in r_drv_pool if x.get("implication") in ("neutral", "range", "two_sided"))

        def _compact_view(v: dict[str, Any]) -> dict[str, Any]:
            ev_obj = v.get("evidence") or {}
            return {
                "item_id": v.get("item_id"),
                "horizon_bucket": v.get("horizon_bucket"),
                "stance_type": v.get("stance_type"),
                "topic_slot": v.get("topic_slot"),
                "view_role": v.get("view_role"),
                "implication": v.get("implication"),
                "conviction": v.get("conviction"),
                "view_score": v.get("view_score"),
                "score_basis": v.get("score_basis"),
                "review_status": v.get("review_status"),
                "page_number": int(v.get("page_number") or 1),
                "merged_count": int(v.get("merged_count") or 1),
                "merged_pages": v.get("merged_pages") or [int(v.get("page_number") or 1)],
                "statement": v.get("template_statement") or v.get("statement") or "",
                "quote": v.get("quote") or "",
                "bboxes": ev_obj.get("bboxes") or [],
            }

        canonical_conclusions = [_compact_view(x) for x in sorted(r_dedup_conc, key=_canon_rank)]
        driver_highlights = [_compact_view(x) for x in r_drv_all[:4]]

        horizons = sorted(
            {str(x.get("horizon_bucket") or "unspecified") for x in r_dedup_conc},
            key=lambda h: _HORIZON_RANK.get(h, 9),
        )
        ev_imp = primary_view.get("implication") if primary_view else "none"
        primary_ev = (primary_view.get("evidence") or {}) if primary_view else {}
        r_prods = [p for p in (r0.get("products") or []) if p]
        is_specialist = len(r_prods) == 1
        r_inst = r0.get("institution") or ((r0.get("publishers") or [""])[0] or "未知机构")
        r_inst = _INST_ALIAS.get(r_inst, r_inst)
        report_events.append({
            "pdf_sha256": sha,
            "title": r0.get("report_title") or sha[:12],
            "institution": r_inst,
            "analyst_name": r0.get("analyst_name"),
            "author_display": r0.get("author_display") or r_inst or "未知机构",
            "filename_date": str(r0.get("report_date") or ""),
            "doc_report_date": r0.get("doc_report_date"),
            "pdf_created_at": r0.get("pdf_created_at"),
            "source_available_at": r0.get("source_available_at"),
            "decision_ts": r0.get("decision_ts"),
            "effective_trading_day": r0.get("effective_trading_day") or compute_effective_trading_day(r0),
            "after_0900_cutoff": bool(r0.get("after_0900_cutoff")),
            "before_2100_night_cutoff": bool(r0.get("before_2100_night_cutoff")),
            "is_specialist_report": is_specialist,
            "horizons": horizons,
            "raw_view_count": len(ritems),
            "raw_conclusion_count": len(r_raw_conc),
            "dedup_conclusion_count": len(r_dedup_conc),
            "dedup_dropped": max(0, len(r_raw_conc) - len(r_dedup_conc)),
            "implication": ev_imp,
            "conclusion_score": ev_conc_ver,
            "conclusion_score_incl_pending": ev_conc_all,
            "composite_score": ev_composite,
            "driver_score": ev_drv,
            "driver_count": len(r_drv_all),
            "driver_bull_count": drv_bull,
            "driver_bear_count": drv_bear,
            "driver_neutral_count": drv_neu,
            "risk_count": len(r_risk_all),
            "slot_scores": slot_means,
            "primary_item_id": primary_view.get("item_id") if primary_view else None,
            "primary_horizon": primary_view.get("horizon_bucket") if primary_view else None,
            "primary_conviction": primary_view.get("conviction") if primary_view else None,
            "primary_stance_type": primary_view.get("stance_type") if primary_view else None,
            "primary_score_basis": primary_view.get("score_basis") if primary_view else None,
            "primary_quote": (primary_view.get("quote") or "") if primary_view else "",
            "primary_bboxes": primary_ev.get("bboxes") or [],
            "headline": (primary_view.get("template_statement") or primary_view.get("statement") or "") if primary_view else "",
            "headline_page": int(primary_view.get("page_number") or 1) if primary_view else None,
            "headline_merged_count": int(primary_view.get("merged_count") or 1) if primary_view else 0,
            "headline_merged_pages": primary_view.get("merged_pages") or [] if primary_view else [],
            "canonical_conclusions": canonical_conclusions,
            "driver_highlights": driver_highlights,
        })

    report_events.sort(key=lambda e: (e["conclusion_score"] is None, e["institution"], e["title"]))

    # Two-level consensus aggregation (1 institution = 1 vote):
    # - For known institutions: prefer single-product specialist reports over multi-product general briefs,
    #   then collapse into a single vote (weight 1.0).
    # - For 未知机构: keep each report distinct (unrelated anonymous PDFs) but downweight by 0.5.
    def _institution_votes(events: list[dict[str, Any]], key: str) -> tuple[float | None, list[tuple[str, float, float]]]:
        by_inst: dict[str, list[dict[str, Any]]] = {}
        unknown_evs: list[dict[str, Any]] = []
        for ev in events:
            if ev.get(key) is None:
                continue
            inst = ev.get("institution") or "未知机构"
            if inst == "未知机构":
                unknown_evs.append(ev)
            else:
                by_inst.setdefault(inst, []).append(ev)
        votes: list[tuple[str, float, float]] = []
        for inst, evs in sorted(by_inst.items()):
            specialists = [e for e in evs if e.get("is_specialist_report")]
            chosen = specialists or evs
            inst_score = sum(float(e[key]) for e in chosen) / len(chosen)
            votes.append((inst, inst_score, 1.0))
        for ev in unknown_evs:
            votes.append((f"未知机构:{ev['pdf_sha256']}", float(ev[key]), 0.5))
        if not votes:
            return None, []
        w_sum = sum(w for _, _, w in votes)
        mean_val = round(sum(s * w for _, s, w in votes) / w_sum, 4) if w_sum > 0 else None
        return mean_val, votes

    ver_rep_scores = [e["conclusion_score"] for e in report_events if e["conclusion_score"] is not None]
    report_mean_raw = round(sum(ver_rep_scores) / len(ver_rep_scores), 4) if ver_rep_scores else None

    conclusion_score, ver_inst_votes = _institution_votes(report_events, "conclusion_score")
    conclusion_score_incl_pending, all_inst_votes = _institution_votes(report_events, "conclusion_score_incl_pending")
    composite_mean, _ = _institution_votes(report_events, "composite_score")
    driver_balance_score, _ = _institution_votes(report_events, "driver_score")

    if conclusions_actionable:
        act_by_rep: dict[str, tuple[str, bool, list[float]]] = {}
        for x in conclusions_actionable:
            sha_k = str(x.get("pdf_sha256") or x.get("item_id"))
            inst_k = x.get("institution") or ((x.get("publishers") or [""])[0] or "未知机构")
            inst_k = _INST_ALIAS.get(inst_k, inst_k)
            r_prods_k = [p for p in (x.get("products") or []) if p]
            if sha_k not in act_by_rep:
                act_by_rep[sha_k] = (inst_k, len(r_prods_k) == 1, [])
            act_by_rep[sha_k][2].append(float(x["view_score"]))
        act_pseudo = [
            {"pdf_sha256": sha_k, "institution": inst_k, "is_specialist_report": is_sp, "act_score": sum(vs) / len(vs)}
            for sha_k, (inst_k, is_sp, vs) in act_by_rep.items()
        ]
        rating_actionable_mean, _ = _institution_votes(act_pseudo, "act_score")
    else:
        rating_actionable_mean = None

    rating_mean = conclusion_score

    eval_votes = ver_inst_votes or all_inst_votes
    n_inst_eff = round(sum(w for _, _, w in eval_votes), 4)
    shrink_factor = round(n_inst_eff / (n_inst_eff + 2.0), 4) if n_inst_eff > 0 else 0.0
    conclusion_score_shrunk = (
        round(conclusion_score * (n_inst_eff / (n_inst_eff + 2.0)), 4)
        if (conclusion_score is not None and n_inst_eff > 0)
        else None
    )
    rating_mean_shrunk = conclusion_score_shrunk

    eval_scores = [s for _, s, _ in eval_votes]
    if len(eval_scores) >= 2:
        w_tot = sum(w for _, _, w in eval_votes)
        mu = sum(s * w for _, s, w in eval_votes) / w_tot
        rating_std = round(math.sqrt(sum(w * (s - mu) ** 2 for _, s, w in eval_votes) / w_tot), 4)
    else:
        rating_std = 0.0 if eval_scores else None

    eval_reps = [e for e in report_events if (e["conclusion_score"] is not None if ver_rep_scores else e["conclusion_score_incl_pending"] is not None)]
    c_bull_w = sum(w for _, s, w in eval_votes if s > 0.05)
    c_bear_w = sum(w for _, s, w in eval_votes if s < -0.05)
    c_den_w = sum(w for _, _, w in eval_votes)
    breadth = round((c_bull_w - c_bear_w) / c_den_w, 4) if c_den_w > 0 else None
    agreement = round(abs(c_bull_w - c_bear_w) / c_den_w, 4) if c_den_w > 0 else None

    bull_drivers = sum(1 for x in drivers_pool if x.get("implication") == "bullish")
    bear_drivers = sum(1 for x in drivers_pool if x.get("implication") == "bearish")
    neutral_drivers = sum(1 for x in drivers_pool if x.get("implication") in ("neutral", "range", "two_sided"))

    brokers = sorted({x.get("institution") or pub for x in items for pub in (x.get("publishers") or [None]) if (x.get("institution") or pub)})
    authors = sorted({x["author_display"] for x in items if x.get("author_display")})
    avail_vals = [x["available_at"] for x in items if x.get("available_at")]
    sa_vals = [e["source_available_at"] for e in report_events if e.get("source_available_at")]
    dec_vals = [e["decision_ts"] for e in report_events if e.get("decision_ts")]
    eff_days = [e["effective_trading_day"] for e in report_events if e.get("effective_trading_day")]
    return {
        "price_read_policy_version": PRICE_READ_VERSION,
        **({MARKET_SIDE_POLICY_KEY: MARKET_SIDE_PRICE_VERSION} if any(market_side_price_hold(x) for x in items) else {}),
        "conclusion_score": conclusion_score,
        "conclusion_score_shrunk": conclusion_score_shrunk,
        "conclusion_score_incl_pending": conclusion_score_incl_pending,
        "composite_mean": composite_mean,
        "rating_mean": rating_mean,
        "rating_mean_shrunk": rating_mean_shrunk,
        "report_mean_raw": report_mean_raw,
        "shrink_factor": shrink_factor,
        "n_institutions_voting": len(eval_votes),
        "n_institutions_effective": n_inst_eff,
        "rating_actionable_mean": rating_actionable_mean,
        "driver_balance_score": driver_balance_score,
        "rating_std": rating_std,
        "n_events": len(items),
        "n_reports_total": len(report_events),
        "n_reports_with_conclusion": len(eval_reps),
        "n_raw_conclusions": len(raw_conclusions),
        "n_conclusions": len(conclusions),
        "n_conclusions_verified": len(conclusions_verified),
        "n_dup_collapsed": max(0, len(raw_conclusions) - len(conclusions)),
        "n_actionable": len(conclusions_actionable),
        "n_drivers": len(drivers),
        "bull_drivers": bull_drivers,
        "bear_drivers": bear_drivers,
        "neutral_drivers": neutral_drivers,
        "has_two_sided_drivers": bull_drivers > 0 and bear_drivers > 0,
        "n_brokers": len(brokers),
        "authors": authors,
        "breadth": breadth,
        "agreement": agreement,
        "available_at_max": max(avail_vals) if avail_vals else None,
        "source_available_at_max": max(sa_vals) if sa_vals else None,
        "decision_ts_max": max(dec_vals) if dec_vals else None,
        "effective_trading_day_max": max(eff_days) if eff_days else None,
        "report_events": report_events,
    }


def resolve_publish_date(
    doc_report_date: str | None,
    pdf_created_at: str | None,
    filename_date: str | None,
) -> tuple[str, str]:
    """Resolve canonical report publish date: printed cover date -> PDF creation date -> archive filename date."""
    from datetime import date as _date

    def _valid(s: str | None) -> _date | None:
        if not s:
            return None
        try:
            return _date.fromisoformat(str(s)[:10])
        except ValueError:
            return None

    d_doc = _valid(doc_report_date)
    d_pdf = _valid((pdf_created_at or "")[:10] if pdf_created_at else None)
    d_fn = _valid(filename_date)

    if d_doc:
        if d_fn is None or abs((d_doc - d_fn).days) <= 14 or (d_pdf is not None and abs((d_doc - d_pdf).days) <= 3):
            return d_doc.isoformat(), "doc_report_date"
    if d_pdf:
        if d_fn is None or abs((d_pdf - d_fn).days) <= 14:
            return d_pdf.isoformat(), "pdf_created_date"
    if d_fn:
        return d_fn.isoformat(), "filename_date"
    return "未知日期", "unknown"


def _institution_stance_delta(events, previous, latest_today) -> dict[str, Any]:
    deltas = []
    for event in events:
        institution = event.get("institution")
        score = event.get("conclusion_score")
        event.update(prev_institution_score=None, score_delta=None, stance_change=None)
        if not institution or institution == "未知机构" or score is None or not math.isfinite(score):
            continue
        score = float(score)
        prev = previous.get(institution)
        delta = round(score - prev, 4) if prev is not None else None
        change = "init"
        if delta is not None:
            deltas.append(delta)
            change = "upgrade" if delta >= 0.5 else "downgrade" if delta <= -0.5 else "unchanged"
        event.update(prev_institution_score=prev, score_delta=delta, stance_change=change)
        # Prefer authoritative source_available_at or PDF publication timestamps for same-day reports, then break ties by source SHA.
        order = (event.get("source_available_at") or event.get("pdf_created_at") or "", event.get("pdf_sha256") or "")
        if institution not in latest_today or order > latest_today[institution][0]:
            latest_today[institution] = (order, score)

    mean = round(sum(deltas) / len(deltas), 4) if deltas else None
    return {
        "n_upgrades": sum(d >= 0.5 for d in deltas),
        "n_downgrades": sum(d <= -0.5 for d in deltas),
        "mean_score_delta": mean,
        "turning_signal": round(max(-1.0, min(1.0, mean / 2)), 4) if mean is not None else None,
    }


def compute_product_factor_series(buckets: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Compute time-ordered daily factor series by report publish date (EMA20 + next-session position gate)."""
    by_prod: dict[str, list[dict[str, Any]]] = {}
    for b in buckets:
        dstr = b.get("report_date") or ""
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", dstr):
            by_prod.setdefault(b["product"], []).append(b)
        else:
            q = b.get("quant") or {}
            b["quant"] = q
            q.update(_institution_stance_delta([], {}, {}))

    out: dict[str, list[dict[str, Any]]] = {}
    alpha20 = 2.0 / (20.0 + 1.0)
    for prod, blist in by_prod.items():
        blist.sort(key=lambda b: b["report_date"])
        ema20: float | None = None
        valid_obs = 0
        previous: dict[str, float] = {}
        today = {}
        last_date = None
        series: list[dict[str, Any]] = []
        for b in blist:
            if b["report_date"] != last_date:
                previous.update({inst: score for inst, (_, score) in today.items()})
                today = {}
                last_date = b["report_date"]
            q = b.get("quant") or {}
            b["quant"] = q
            cov = b.get("coverage") or {}
            rep_evs = q.get("report_events") or q.get("_event_votes") or []
            if rep_evs or "_voting_scores" not in q:
                delta_metrics = _institution_stance_delta(rep_evs, previous, today)
                q.update(delta_metrics)
                ver_scores = [e["conclusion_score"] for e in rep_evs if e.get("conclusion_score") is not None]
                all_scores = [e["conclusion_score_incl_pending"] for e in rep_evs if e.get("conclusion_score_incl_pending") is not None]
                voting_scores = ver_scores or all_scores
            else:
                delta_metrics = {
                    "n_upgrades": int(q.get("n_upgrades") or 0),
                    "n_downgrades": int(q.get("n_downgrades") or 0),
                    "mean_score_delta": q.get("mean_score_delta"),
                    "turning_signal": q.get("turning_signal"),
                }
                voting_scores = list(q.get("_voting_scores") or [])
            val = q.get("rating_mean")
            if val is None:
                val = q.get("conclusion_score_incl_pending")
            prev_ema20 = ema20
            if val is not None:
                fv = float(val)
                valid_obs += 1
                ema20 = fv if ema20 is None else (alpha20 * fv + (1.0 - alpha20) * ema20)
            ema20_ready = round(ema20, 4) if (ema20 is not None and valid_obs >= 3) else None
            # Gate uses standard EMA20 (min_periods=3); neutral (1.0) until 3 observations accumulate.
            sig = max(-1.0, min(1.0, ema20_ready / 2.0)) if ema20_ready is not None else None
            if sig is None or abs(sig) < 1e-6:
                gate_long, gate_short = 1.0, 1.0
            elif sig > 0:
                gate_long = round(1.0 + 0.5 * abs(sig), 3)
                gate_short = round(1.0 - 0.7 * abs(sig), 3)
            else:
                gate_long = round(1.0 - 0.7 * abs(sig), 3)
                gate_short = round(1.0 + 0.5 * abs(sig), 3)

            n_tot = int(q.get("n_reports_total", 0) or 0)
            n_conc = int(q.get("n_reports_with_conclusion", 0) or 0)
            series.append({
                "report_date": b["report_date"],
                "effective_trading_day": q.get("effective_trading_day_max") or compute_effective_trading_day({"report_date": b["report_date"]}),
                "source_available_at_max": q.get("source_available_at_max"),
                "decision_ts_max": q.get("decision_ts_max"),
                "available_at_max": q.get("available_at_max"),
                "effective_session": f"{b['report_date']} 夜盘 / 次日日盘",
                "net_stance": b.get("net_stance"),
                "n_reports_total": n_tot,
                "n_reports_with_conclusion": n_conc,
                "n_reports_context_only": max(0, n_tot - n_conc),
                "n_raw_conclusions": q.get("n_raw_conclusions", 0),
                "n_dedup_conclusions": q.get("n_conclusions", 0),
                "n_dup_collapsed": q.get("n_dup_collapsed", 0),
                "institution_count": cov.get("institution_count", q.get("n_brokers", 0)),
                "n_institutions_voting": q.get("n_institutions_voting", 0),
                "n_institutions_effective": q.get("n_institutions_effective", 0.0),
                "catalog_total": cov.get("catalog_total", n_tot),
                "processed_count": cov.get("processed_count", n_tot),
                "voting_scores": voting_scores,
                "rating_mean": q.get("rating_mean"),
                "rating_mean_shrunk": q.get("rating_mean_shrunk"),
                "shrink_factor": q.get("shrink_factor"),
                "rating_mean_effective": round(float(val), 4) if val is not None else None,
                "composite_mean": q.get("composite_mean"),
                "driver_balance_score": q.get("driver_balance_score"),
                "ema20_prev": round(prev_ema20, 4) if prev_ema20 is not None else None,
                "ema20_raw": round(ema20, 4) if ema20 is not None else None,
                "rating_ewm_20": ema20_ready,
                "valid_obs": valid_obs,
                "alpha_20": round(alpha20, 4),
                "one_minus_alpha_20": round(1.0 - alpha20, 4),
                "rating_std": q.get("rating_std"),
                "breadth": q.get("breadth"),
                "agreement": q.get("agreement"),
                "norm_signal": round(sig, 4) if sig is not None else None,
                "gate_long": gate_long,
                "gate_short": gate_short,
                **delta_metrics,
            })
        out[prod] = series
    return out


def views_to_event_csv(views: list[dict[str, Any]]) -> str:
    """Export flat event-level CSV compatible with Gao's 01_probe_and_etl.py & 02_text_to_score.py."""
    buf = io.StringIO()
    cols = [
        "event_id", "pdf_sha256", "report_date", "publish_time_est", "ingest_time",
        "available_at", "time_precision", "after_0900_cutoff",
        "product", "product_sector", "product_symbol", "contract",
        "institution", "analyst_name", "analyst_cert", "attribution_kind", "attribution_name",
        "view_role", "stance_type", "quant_slot", "slot_weight", "metric_direction",
        "price_implication", "conviction", "strategy_action",
        "view_score", "score_basis", "signal_eligibility", "is_actionable_signal",
        "horizon_bucket", "horizon_days_est", "condition_text", "review_status",
        "driver_tags", "template_statement", "quote",
        "entry_zone", "stop_loss", "target_zone", "long_leg", "short_leg", "subject_chain_node", "is_spread_leg",
        "source_available_at", "decision_ts", "effective_trading_day",
        "extracted_price_implication", "extracted_price_direction", "price_evidence_status", "price_evidence_version",
    ]
    writer = csv.DictWriter(buf, fieldnames=cols)
    writer.writeheader()
    for v in views:
        writer.writerow({
            "event_id": v.get("item_id"),
            "pdf_sha256": v.get("pdf_sha256"),
            "report_date": v.get("report_date"),
            "publish_time_est": v.get("publish_time_est"),
            "ingest_time": v.get("ingest_time"),
            "available_at": v.get("available_at"),
            "time_precision": v.get("time_precision"),
            "after_0900_cutoff": v.get("after_0900_cutoff"),
            "product": v.get("resolved_product"),
            "product_sector": v.get("product_sector"),
            "product_symbol": v.get("product_symbol"),
            "contract": v.get("contract") or "",
            "institution": v.get("institution") or (v.get("publishers") or [""])[0],
            "analyst_name": v.get("analyst_name") or "",
            "analyst_cert": v.get("analyst_cert") or "",
            "attribution_kind": v.get("attribution_kind"),
            "attribution_name": v.get("attribution_name") or "",
            "view_role": v.get("view_role") or "",
            "stance_type": v.get("stance_type") or "",
            "quant_slot": v.get("quant_slot"),
            "slot_weight": v.get("slot_weight"),
            "metric_direction": v.get("metric_direction") or v.get("direction") or "",
            "price_implication": v.get("implication"),
            "conviction": v.get("conviction") or "",
            "strategy_action": v.get("strategy_action") or "",
            "view_score": v.get("view_score") if v.get("view_score") is not None else "",
            "score_basis": v.get("score_basis"),
            "signal_eligibility": v.get("signal_eligibility"),
            "is_actionable_signal": v.get("is_actionable_signal"),
            "horizon_bucket": v.get("horizon_bucket") or "",
            "horizon_days_est": v.get("horizon_days_est") if v.get("horizon_days_est") is not None else "",
            "condition_text": v.get("condition_text") or "",
            "review_status": v.get("review_status"),
            "driver_tags": "|".join(v.get("driver_tags") or []),
            "template_statement": v.get("template_statement") or v.get("statement") or "",
            "quote": v.get("quote") or "",
            "entry_zone": v.get("entry_zone"),
            "stop_loss": v.get("stop_loss"),
            "target_zone": v.get("target_zone"),
            "long_leg": v.get("long_leg"),
            "short_leg": v.get("short_leg"),
            "subject_chain_node": v.get("subject_chain_node"),
            "is_spread_leg": v.get("is_spread_leg"),
            "source_available_at": v.get("source_available_at") or "",
            "decision_ts": v.get("decision_ts") or "",
            "effective_trading_day": v.get("effective_trading_day") or "",
            "extracted_price_implication": v.get("extracted_price_implication") or "",
            "extracted_price_direction": v.get("price_direction") or "",
            "price_evidence_status": v.get("price_evidence_status") or "",
            "price_evidence_version": v.get("price_evidence_version") or "",
        })
    return buf.getvalue()


def buckets_to_daily_factor_csv(buckets: list[dict[str, Any]]) -> str:
    """Export (product, report_date) daily factor table compatible with Gao's 03_merge_gate_carry.py."""
    buf = io.StringIO()
    cols = [
        "product", "product_sector", "product_symbol", "trade_date", "available_at_max",
        "net_stance", "conclusion_score", "conclusion_score_incl_pending", "rating_actionable_mean",
        "driver_balance_score", "rating_std",
        "n_events", "n_conclusions", "n_conclusions_verified", "n_actionable",
        "n_drivers", "bull_drivers", "bear_drivers", "has_two_sided_drivers",
        "n_brokers", "breadth", "agreement", "authors", "publishers", "actions", "drivers", "headline",
        "n_upgrades", "n_downgrades", "mean_score_delta", "turning_signal",
        "source_available_at_max", "decision_ts_max", "effective_trading_day_max",
    ]
    writer = csv.DictWriter(buf, fieldnames=cols)
    writer.writeheader()
    for b in buckets:
        meta = PRODUCT_CATALOG.get(b["product"], {})
        q = b.get("quant") or {}
        c = b.get("counts") or {}
        writer.writerow({
            "product": b["product"],
            "product_sector": meta.get("sector", "其他"),
            "product_symbol": meta.get("symbol", ""),
            "trade_date": b["report_date"],
            "available_at_max": q.get("available_at_max") or "",
            "net_stance": b["net_stance"],
            "conclusion_score": q.get("conclusion_score") if q.get("conclusion_score") is not None else "",
            "conclusion_score_incl_pending": q.get("conclusion_score_incl_pending") if q.get("conclusion_score_incl_pending") is not None else "",
            "rating_actionable_mean": q.get("rating_actionable_mean") if q.get("rating_actionable_mean") is not None else "",
            "driver_balance_score": q.get("driver_balance_score") if q.get("driver_balance_score") is not None else "",
            "rating_std": q.get("rating_std") if q.get("rating_std") is not None else "",
            "n_events": q.get("n_events", c.get("total", 0)),
            "n_conclusions": q.get("n_conclusions", 0),
            "n_conclusions_verified": q.get("n_conclusions_verified", 0),
            "n_actionable": q.get("n_actionable", 0),
            "n_drivers": q.get("n_drivers", 0),
            "bull_drivers": q.get("bull_drivers", 0),
            "bear_drivers": q.get("bear_drivers", 0),
            "has_two_sided_drivers": q.get("has_two_sided_drivers", False),
            "n_brokers": q.get("n_brokers", 0),
            "breadth": q.get("breadth") if q.get("breadth") is not None else "",
            "agreement": q.get("agreement") if q.get("agreement") is not None else "",
            "authors": "|".join(q.get("authors") or []),
            "publishers": "|".join(b.get("publishers") or []),
            "actions": "|".join(b.get("actions") or []),
            "drivers": "|".join(b.get("drivers") or []),
            "headline": b.get("headline") or "",
            "n_upgrades": q.get("n_upgrades"),
            "n_downgrades": q.get("n_downgrades"),
            "mean_score_delta": q.get("mean_score_delta"),
            "turning_signal": q.get("turning_signal"),
            "source_available_at_max": q.get("source_available_at_max") or "",
            "decision_ts_max": q.get("decision_ts_max") or "",
            "effective_trading_day_max": q.get("effective_trading_day_max") or "",
        })
    return buf.getvalue()


def export_subjective_views(
    store_or_conn,
    directory: str | Path,
    *,
    json_days: int = 180,
    monthly_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Export compact daily factor CSV, bounded recent JSON, and monthly-partitioned full history."""
    from .luna_digest_v2_scale_sync import export_subjective_views as _export_impl

    return _export_impl(store_or_conn, directory, json_days=json_days, monthly_dir=monthly_dir)
