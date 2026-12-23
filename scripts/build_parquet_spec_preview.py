#!/usr/bin/env python3
"""Build real PyArrow Parquet sample & web-UI preview spec for cn-futures-views-extra (subjective_views).

Strictly read-only against PostgreSQL (`ima_reports`). Generates:
  1. frontend-v2/public/parquet-spec/sample_subjective_views.parquet (ZSTD)
  2. frontend-v2/public/parquet-spec/preview.json (UI schema + sample contract)

Run with:
  TMPDIR=/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/tmp \
  PGSERVICEFILE=/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/postgresql/pg_service.conf \
  PGSERVICE=ima_reports \
  /mnt/nvme-raid0-28t/fanghaizhou/miniforge3/bin/python scripts/build_parquet_spec_preview.py
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from typing import Any
from zoneinfo import ZoneInfo

import psycopg
from psycopg.rows import dict_row
import pyarrow as pa
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "frontend-v2" / "public" / "parquet-spec"
PARQUET_OUT = OUT_DIR / "sample_subjective_views.parquet"
PREVIEW_OUT = OUT_DIR / "preview.json"

DATASET_NAME = "cn-futures-views-extra"
SCHEMA_VERSION = "subjective_views"
LOCAL_TZ = ZoneInfo("Asia/Shanghai")
NIGHT_SESSION_CUTOFF = time(20, 55)
ADMITTED_STATUSES = frozenset({"verified", "code_validated"})

# ---------------------------------------------------------------------------
# Canonical commodity catalog loaded from SSOT JSON
# (config/cn_futures_product_catalog.json shared with Rust exporter)
# ---------------------------------------------------------------------------
CATALOG_PATH = ROOT / "config" / "cn_futures_product_catalog.json"
_CATALOG_DATA: dict[str, Any] = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))

PRODUCT_CATALOG: dict[str, dict[str, str | None]] = {
    entry["name"]: {
        "code": entry["code"],
        "sector": entry["sector"],
        "exchange": entry["exchange"],
    }
    for entry in _CATALOG_DATA["products"]
}
ACTIVE_PRODUCTS: frozenset[str] = frozenset(
    entry["name"]
    for entry in _CATALOG_DATA["products"]
    if not str(entry["code"]).startswith("_")
)
PRODUCT_SYNONYMS: dict[str, str] = dict(_CATALOG_DATA["synonyms"])
SYMBOL_TO_PRODUCT: dict[str, str] = dict(_CATALOG_DATA["symbol_to_product"])
COMPOUND_PRODUCT_SPLITS: dict[str, list[str]] = {
    k: list(v) for k, v in _CATALOG_DATA["compound_product_splits"].items()
}
INTERMEDIATE_TO_PARENT: dict[str, str] = dict(_CATALOG_DATA["intermediate_to_parent"])
MACRO_BASKETS: frozenset[str] = frozenset(_CATALOG_DATA["macro_baskets"])
COPPER_CONTEXT_NODES: frozenset[str] = frozenset(_CATALOG_DATA["copper_context_nodes"])
_COMPOUND_DELIM_RE = re.compile(_CATALOG_DATA["delimiter_split_pattern"])
_SYMBOL_CONTRACT_RE = re.compile(r"^([A-Za-z]{1,3})(?:\d{2,4})?$")

# Price-read-evidence-hold-v2 constants (mirrors agent/price_read_protection.py)
DISPUTED_DIAGS = frozenset({
    "price_implication_contradicts_price_direction",
    "negated_direction_contradicts_quote",
})
QUALIFIED_PRICE_PENDING = "qualified_price_outlook_pending_review"
MARKET_SIDE_ATTRIBUTION = "market_side_attribution_pending_review"
PHYSICAL_ONLY = "non_price_direction_cleared_pending_semantic_review"
UNPROVEN = "non_price_topic_cannot_assert_price_direction"
PRODUCT_CONFLICT = "target_product_conflicts_with_bound_block"
CAPTION_BODY_PENDING = "caption_body_semantic_review_pending"
PRODUCT_SENTIMENT_PENDING = "product_sentiment_list_semantic_review_pending"
OUTLOOK_ROW_PENDING = "outlook_rating_row_semantic_review_pending"

_TECH_LEVEL_RE = re.compile(r"支撑.*压力|压力.*支撑|支撑位|阻力位|压力位")
_OUTLOOK_FORECAST_RE = re.compile(r"偏强|偏弱|看涨|看跌|看多|看空|建议|预计|展望|思路|企稳运行|震荡运行|延续.*震荡|走势评级")
_HISTORICAL_RECAP_RE = re.compile(
    r"(?:本周|上周|本月|上月|昨日|今日|日内|周内|节后|盘中).{0,18}(?:下跌|上涨|再跌|再涨|收跌|收涨|下挫|回落|反弹|跌幅|涨幅|破位|小幅下跌|小幅上涨|走弱|走强)"
    r"|A股.{0,12}股价|上市公司股价"
)
_FORWARD_OUTLOOK_RE = re.compile(
    r"预计|预期|展望|后市|下周|未来|策略|建议|有望|或将|大概率|延续|区间|维持|运行|支撑|承压下寻|强弱分析|震荡偏|偏强运行|偏弱运行|多看少动|关注"
)
_CONVICTION_MAG = {"strong": 2.0, "moderate": 1.0, "hedged": 0.5, "unknown": 1.0}
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# ---------------------------------------------------------------------------
# Authoritative 7 Column Groups & 49-Column Schema Specification
# (Export-time admission gate: only admitted latest-run views with
# review_status IN ('verified', 'code_validated') are exported;
# upstream applies deterministic price implication correction, first-page
# horizon grounding, price evidence hold, and analyst identity resolution.)
# ---------------------------------------------------------------------------
COLUMN_GROUPS: list[dict[str, str]] = [
    {"id": "commodity", "label": "品种与归属范围", "description": "规范化品种分区键、交易所板块、观点讨论主体、合约、路由拆腿方式与产业链子节点。"},
    {"id": "time_pit", "label": "时间与 PIT 基准", "description": "业务发布日期分区键 dt，以及上游综合多维 PIT 时间戳按 20:55 夜盘截断计算的无前视生效交易日 effective_trading_day。"},
    {"id": "stance", "label": "主观立场与方向语义", "description": "严格分离基本面物理方向与价格含义，直接输出上游纠偏与风控生效后的最终价格立场、确信度及量化评分。"},
    {"id": "strategy", "label": "交易策略与点位", "description": "明确操作建议、入场/止损/目标原话区间、套利双腿，以及单腿期权指令隔离标记。"},
    {"id": "horizon", "label": "周期与触发条件", "description": "上游融合 PDF 首页日期锚定覆盖层后的规范分析周期、时间指向/粒度与假设触发条件 condition_text。"},
    {"id": "attribution", "label": "来源与机构/分析师归属", "description": "规范发布机构、本人判断/第三方转述隔离、跨时间稳定的个人分析师 ID（含合著列表与来源层级）及第三方转述来源名。"},
    {"id": "evidence", "label": "观点陈述与原文引证", "description": "结构化观点陈述与经页内坐标绑定核验的 PDF 原文逐字引证（上游已执行准入门控）。"},
]

# Each dict defines a single column in exact Parquet order:
# (name, pa_type, nullable, cn_label, group, tier, partition_key, pg_source, enum_values, description)
COLUMN_SPECS: list[dict[str, Any]] = [
    # 1. commodity (8)
    {
        "name": "product_code", "pa_type": pa.string(), "nullable": False,
        "cn_label": "品种分区代码", "group": "commodity", "tier": "core", "partition_key": True,
        "pg_source": "PRODUCT_CATALOG[resolved_product].code (Hive product={product_code})",
        "enum_values": ["rb", "cu", "sc", "ma", "lh", "lc", "au", "m", "i", "jm", "j", "ss", "ni", "ta", "ao", "sp", "_macro_or_sector", "_other"],
        "description": "ASCII 安全小写品种分区键（如 rb/cu/sc；聚合桶 steel_agg/index_agg；非单品种桶 _macro_or_sector/_other），与 Hive 目录 product= 一一对应。",
    },
    {
        "name": "product_name", "pa_type": pa.string(), "nullable": False,
        "cn_label": "规范品种中文名", "group": "commodity", "tier": "core", "partition_key": False,
        "pg_source": "resolve_view_product(upstream overrides, target_product, PRODUCT_CATALOG)",
        "enum_values": [],
        "description": "规范化中文品种名（80 个活跃期货/聚合品种 + 宏观或板块/其他），用于图表与业务展示。",
    },
    {
        "name": "sector", "pa_type": pa.string(), "nullable": False,
        "cn_label": "所属商品板块", "group": "commodity", "tier": "core", "partition_key": False,
        "pg_source": "PRODUCT_CATALOG[product_name].sector",
        "enum_values": ["黑色", "化工", "有色", "新能源", "贵金属", "能化", "农产品", "航运", "股指", "金融", "宏观综合", "其他"],
        "description": "一级品种板块分类；纯商品期货量化回测通常排除股指/金融/宏观综合/其他。",
    },
    {
        "name": "exchange", "pa_type": pa.string(), "nullable": True,
        "cn_label": "主交易交易所", "group": "commodity", "tier": "standard", "partition_key": False,
        "pg_source": "PRODUCT_CATALOG[product_name].exchange",
        "enum_values": ["SHFE", "DCE", "CZCE", "INE", "GFEX", "CFFEX", "SPOT"],
        "description": "规范品种对应的国内主力期货交易所代码；宏观/未映射桶为 NULL。",
    },
    {
        "name": "subject", "pa_type": pa.string(), "nullable": False,
        "cn_label": "观点讨论主体", "group": "commodity", "tier": "core", "partition_key": False,
        "pg_source": "digest_v2_views.subject",
        "enum_values": [],
        "description": "单条观点聚焦的具体分析对象（如 螺纹钢期价、港口库存、01合约、铜精矿加工费）。",
    },
    {
        "name": "contract", "pa_type": pa.string(), "nullable": True,
        "cn_label": "明确期货合约", "group": "commodity", "tier": "standard", "partition_key": False,
        "pg_source": "digest_v2_views.contract",
        "enum_values": [],
        "description": "原文明确提及的单一期货合约代码（如 AO2609、rb2701）；跨期/跨品种套利或泛指品种时为 NULL。",
    },
    {
        "name": "product_routing_kind", "pa_type": pa.string(), "nullable": False,
        "cn_label": "品种路由拆腿方式", "group": "commodity", "tier": "standard", "partition_key": False,
        "pg_source": "Deterministic router (direct/compound_split/spread/chain_parent/context_bucket)",
        "enum_values": ["direct", "compound_split", "spread_long", "spread_short", "calendar_spread", "chain_parent", "context_bucket"],
        "description": "标识本行由原始观点映射至当前品种分区的方式：direct 直达、compound_split 复合品种拆行、spread_long/short 跨品种套利拆腿、chain_parent 上下游归并母品种、context_bucket 宏观/未映射桶。",
    },
    {
        "name": "subject_chain_node", "pa_type": pa.string(), "nullable": True,
        "cn_label": "产业链/上下文子节点", "group": "commodity", "tier": "standard", "partition_key": False,
        "pg_source": "INTERMEDIATE_TO_PARENT / upstream product context override",
        "enum_values": [],
        "description": "记录归并至期货母品种的上游/中间品或境外/加工材节点（如 PX→PTA、伦铜→铜、铜矿→铜），防止与国内期货合约观点混同。",
    },

    # 2. time_pit (2)
    {
        "name": "dt", "pa_type": pa.string(), "nullable": False,
        "cn_label": "业务日期分区键", "group": "time_pit", "tier": "core", "partition_key": True,
        "pg_source": "upstream report publication date (YYYY-MM-DD or '_unknown')",
        "enum_values": [],
        "description": "研报业务发布日期（YYYY-MM-DD，极少数无日期报告落入 _unknown），由上游综合封面印刷日、PDF 创建日与目录日期确定性推导，与 Hive 分区目录 dt= 严格一致。",
    },
    {
        "name": "effective_trading_day", "pa_type": pa.date32(), "nullable": True,
        "cn_label": "PIT 生效交易日", "group": "time_pit", "tier": "core", "partition_key": False,
        "pg_source": "compute_effective_trading_day(upstream PIT timestamps, 20:55 Asia/Shanghai)",
        "enum_values": [],
        "description": "上游基于多维 PIT 时间戳（上游渠道可得时间 > PDF 创建/本地采集时间 > 封面日期）并按国内商品期货夜盘 20:55 Asia/Shanghai 截断计算的最早无前视偏差可用交易日，严格回测可直接对齐日频收益。",
    },

    # 3. stance (12)
    {
        "name": "kind", "pa_type": pa.string(), "nullable": False,
        "cn_label": "抽取轨道类型", "group": "stance", "tier": "standard", "partition_key": False,
        "pg_source": "digest_v2_views.kind",
        "enum_values": ["viewpoint", "forecast"],
        "description": "主观观点双子类型：viewpoint（定性判断/策略）或 forecast（前瞻预测）；客观事实已隔离在 facts 表。",
    },
    {
        "name": "stance_type", "pa_type": pa.string(), "nullable": False,
        "cn_label": "观点立场分类", "group": "stance", "tier": "core", "partition_key": False,
        "pg_source": "digest_v2_views.stance_type",
        "enum_values": ["price_outlook", "trading_strategy", "fundamental_driver", "risk_watch"],
        "description": "主观观点四大结构化类型：价格展望、交易策略、基本面驱动、风险提示。",
    },
    {
        "name": "topic_slot", "pa_type": pa.string(), "nullable": False,
        "cn_label": "分析维度槽位", "group": "stance", "tier": "core", "partition_key": False,
        "pg_source": "digest_v2_views.topic_slot",
        "enum_values": ["price", "supply", "demand", "inventory", "cost_profit", "basis_spread", "policy", "risk", "other"],
        "description": "观点归属的基本面/盘面槽位，用于分维度加权合成（price/supply/demand/inventory 等 9 槽）。",
    },
    {
        "name": "assertion_role", "pa_type": pa.string(), "nullable": False,
        "cn_label": "论述语用角色", "group": "stance", "tier": "standard", "partition_key": False,
        "pg_source": "digest_v2_views.assertion_role",
        "enum_values": ["forecast_or_view", "monitoring", "risk_factor", "unknown"],
        "description": "区分明确研判（forecast_or_view）、跟踪关注（monitoring）与风险因子（risk_factor）。",
    },
    {
        "name": "view_role", "pa_type": pa.string(), "nullable": False,
        "cn_label": "量化分析角色", "group": "stance", "tier": "core", "partition_key": False,
        "pg_source": "compute_view_role(stance_type, topic_slot, subject_chain_node, statement)",
        "enum_values": ["final_conclusion", "fundamental_driver", "risk_watch", "technical_level", "historical_recap"],
        "description": "确定性规则切分出的核心角色：仅 final_conclusion 具备进入主交易信号投票资格，严格剔除历史行情复盘与纯技术支撑阻力位。",
    },
    {
        "name": "metric_direction", "pa_type": pa.string(), "nullable": False,
        "cn_label": "基本面指标方向", "group": "stance", "tier": "standard", "partition_key": False,
        "pg_source": "digest_v2_views.metric_direction",
        "enum_values": ["tight_or_draw", "loose_or_build", "up", "down", "flat", "range", "unknown"],
        "description": "描述供给/需求/库存等物理指标自身变化方向（如去库 tight_or_draw、累库 loose_or_build），严禁与价格涨跌含义混用。",
    },
    {
        "name": "price_implication", "pa_type": pa.string(), "nullable": False,
        "cn_label": "生效价格多空含义", "group": "stance", "tier": "core", "partition_key": False,
        "pg_source": "effective view_implication() + spread_leg polarity + price evidence hold",
        "enum_values": ["bullish", "bearish", "neutral", "range", "two_sided", "unknown"],
        "description": "消费端默认使用的最终生效价格方向：上游依次叠加证据绑定纠偏层、跨品种套利多空腿极性及价格证据风控暂挂（触发暂挂时强制置为 unknown）。",
    },
    {
        "name": "price_direction", "pa_type": pa.string(), "nullable": True,
        "cn_label": "显式价格走势方向", "group": "stance", "tier": "standard", "partition_key": False,
        "pg_source": "digest_v2_views.price_direction",
        "enum_values": ["up", "down", "flat", "range", "unknown"],
        "description": "仅当 topic_slot='price' 时允许填写的价格运动方向；非价格槽位受 view-topic-price-direction-v1 约束保持 NULL/unknown（约 56.6% 为 NULL）。",
    },
    {
        "name": "price_level", "pa_type": pa.string(), "nullable": False,
        "cn_label": "估值/价格水位判断", "group": "stance", "tier": "standard", "partition_key": False,
        "pg_source": "digest_v2_views.price_level",
        "enum_values": ["high", "low", "middle", "unknown"],
        "description": "分析师对当前绝对价格/估值分位的定性判断（高估/低估/中性/未提及）。",
    },
    {
        "name": "conviction", "pa_type": pa.string(), "nullable": False,
        "cn_label": "生效观点确信度", "group": "stance", "tier": "core", "partition_key": False,
        "pg_source": "upstream effective conviction",
        "enum_values": ["strong", "moderate", "hedged", "unknown"],
        "description": "融合上游稀疏覆盖后的生效确信度（strong=±2、moderate=±1、hedged=±0.5）。",
    },
    {
        "name": "view_score", "pa_type": pa.float32(), "nullable": True,
        "cn_label": "确定性量化立场分", "group": "stance", "tier": "core", "partition_key": False,
        "pg_source": "compute_view_score() in [-2.0, +2.0]",
        "enum_values": [],
        "description": "[-2.0, +2.0] 连续分值（看多为正、看空为负、中性/震荡为 0.0；unknown 或触发价格证据暂挂时为 NULL）。",
    },
    {
        "name": "driver_tags", "pa_type": pa.list_(pa.field("element", pa.string())), "nullable": False,
        "cn_label": "核心驱动标签列表", "group": "stance", "tier": "core", "partition_key": False,
        "pg_source": "digest_v2_views.driver_tags",
        "enum_values": [],
        "description": "最多 3 个中文短标签（如 [\"成本支撑\", \"高库存\"]），便于跨品种主题聚类与驱动因子统计。",
    },

    # 4. strategy (7)
    {
        "name": "strategy_action", "pa_type": pa.string(), "nullable": False,
        "cn_label": "生效交易操作建议", "group": "strategy", "tier": "core", "partition_key": False,
        "pg_source": "upstream effective strategy_action",
        "enum_values": ["long", "short", "reduce", "hold", "wait_and_see", "range_trade", "spread", "none"],
        "description": "融合上游稀疏覆盖后的明确交易指令；无操作建议时为 none。",
    },
    {
        "name": "entry_zone", "pa_type": pa.string(), "nullable": True,
        "cn_label": "建议入场区间", "group": "strategy", "tier": "standard", "partition_key": False,
        "pg_source": "digest_v2_views.entry_zone",
        "enum_values": [],
        "description": "原文明确给出的建仓点位或区间（如 9000~10000元/吨）；禁止将普通震荡区间误填此处。",
    },
    {
        "name": "stop_loss", "pa_type": pa.string(), "nullable": True,
        "cn_label": "建议止损位", "group": "strategy", "tier": "standard", "partition_key": False,
        "pg_source": "digest_v2_views.stop_loss",
        "enum_values": [],
        "description": "原文明确给出的止损点位或条件；未提及为 NULL。",
    },
    {
        "name": "target_zone", "pa_type": pa.string(), "nullable": True,
        "cn_label": "建议目标/止盈区间", "group": "strategy", "tier": "standard", "partition_key": False,
        "pg_source": "digest_v2_views.target_zone",
        "enum_values": [],
        "description": "原文明确给出的目标价位或止盈区间；未提及为 NULL。",
    },
    {
        "name": "long_leg", "pa_type": pa.string(), "nullable": True,
        "cn_label": "套利多头腿", "group": "strategy", "tier": "standard", "partition_key": False,
        "pg_source": "digest_v2_views.long_leg",
        "enum_values": [],
        "description": "跨期或跨品种套利策略的多头合约/品种原文表达。",
    },
    {
        "name": "short_leg", "pa_type": pa.string(), "nullable": True,
        "cn_label": "套利空头腿", "group": "strategy", "tier": "standard", "partition_key": False,
        "pg_source": "digest_v2_views.short_leg",
        "enum_values": [],
        "description": "跨期或跨品种套利策略的空头合约/品种原文表达。",
    },
    {
        "name": "is_option_order", "pa_type": pa.bool_(), "nullable": False,
        "cn_label": "单腿期权指令标记", "group": "strategy", "tier": "core", "partition_key": False,
        "pg_source": "(digest_v2_views.evidence ? 'option_order')",
        "enum_values": [],
        "description": "为 true 表示该条为卖出看涨/看跌等单腿期权策略，严禁视作期货单边方向投票（上游风控已将 price_implication 置为 unknown、view_score 置为 NULL）。",
    },

    # 5. horizon (7)
    {
        "name": "horizon_group", "pa_type": pa.string(), "nullable": False,
        "cn_label": "规范分析周期分组", "group": "horizon", "tier": "core", "partition_key": False,
        "pg_source": "upstream grounded horizon_info->>'horizon_group'",
        "enum_values": ["short_term", "medium_term", "long_term", "unspecified"],
        "description": "优先采信 PDF 首页日期锚定覆盖层、否则使用确定性规则计算的标准周期分组（未绑定日期的原始 daily 已降级为 unspecified）。",
    },
    {
        "name": "time_reference_role", "pa_type": pa.string(), "nullable": False,
        "cn_label": "时间措辞指向角色", "group": "horizon", "tier": "standard", "partition_key": False,
        "pg_source": "horizon_info->>'time_reference_role'",
        "enum_values": ["outlook", "lookback", "unspecified"],
        "description": "区分原文时间词指向未来展望（outlook）还是过去回顾（lookback），防止将回顾期误作预测期。",
    },
    {
        "name": "time_granularity", "pa_type": pa.string(), "nullable": False,
        "cn_label": "时间表达粒度", "group": "horizon", "tier": "standard", "partition_key": False,
        "pg_source": "horizon_info->>'time_granularity'",
        "enum_values": ["day", "week", "month", "quarter", "unspecified"],
        "description": "周期描述的最小时间刻度（日/周/月/季/未指明）。",
    },
    {
        "name": "horizon_text", "pa_type": pa.string(), "nullable": True,
        "cn_label": "原文周期措辞", "group": "horizon", "tier": "standard", "partition_key": False,
        "pg_source": "digest_v2_views.horizon_text",
        "enum_values": [],
        "description": "原文中直接出现的时间跨度表达（如 短期、本周、四季度、下半年）。",
    },
    {
        "name": "horizon_start", "pa_type": pa.date32(), "nullable": True,
        "cn_label": "明确周期起始日", "group": "horizon", "tier": "standard", "partition_key": False,
        "pg_source": "digest_v2_views.horizon_start",
        "enum_values": [],
        "description": "当原文给出精确起止日期时的起始日（稀疏，约 0.3% 填充）。",
    },
    {
        "name": "horizon_end", "pa_type": pa.date32(), "nullable": True,
        "cn_label": "明确周期截止日", "group": "horizon", "tier": "standard", "partition_key": False,
        "pg_source": "digest_v2_views.horizon_end",
        "enum_values": [],
        "description": "当原文给出精确起止日期时的截止日（稀疏，约 0.3% 填充）。",
    },
    {
        "name": "condition_text", "pa_type": pa.string(), "nullable": True,
        "cn_label": "假设触发条件", "group": "horizon", "tier": "core", "partition_key": False,
        "pg_source": "digest_v2_views.condition_text",
        "enum_values": [],
        "description": "仅填原文明确的假设前提（如 若跌破前低、冲突彻底结束前）；无条件观点为 NULL。含触发条件时不进入无条件主信号。",
    },

    # 6. attribution (3)
    {
        "name": "institution", "pa_type": pa.string(), "nullable": True,
        "cn_label": "规范发布机构", "group": "attribution", "tier": "core", "partition_key": False,
        "pg_source": "digest_v2_report_identities.institution",
        "enum_values": [],
        "description": "经别称归一化后的持牌期货公司/券商研究机构全称（覆盖率 >99.7%，如 中信期货、国泰君安期货、新湖期货）。",
    },
    {
        "name": "attribution_kind", "pa_type": pa.string(), "nullable": False,
        "cn_label": "观点归属类型", "group": "attribution", "tier": "core", "partition_key": False,
        "pg_source": "digest_v2_views.attribution_kind",
        "enum_values": ["author", "cited_source", "unknown"],
        "description": "严格隔离机构自研观点（author，权重 1.0）与引用外部媒体/机构观点（cited_source，权重 0.3，不混入机构主共识）。",
    },
    {
        "name": "report_title", "pa_type": pa.string(), "nullable": True,
        "cn_label": "源研报标题", "group": "attribution", "tier": "standard", "partition_key": False,
        "pg_source": "digest_v2_latest_runs.title",
        "enum_values": [],
        "description": "研报目录标题（覆盖率 ~100%），便于上下文检索与报告类型判别（日报/周报/专题/早报）。",
    },

    # 7. evidence (2)
    {
        "name": "statement", "pa_type": pa.string(), "nullable": False,
        "cn_label": "结构化观点陈述", "group": "evidence", "tier": "core", "partition_key": False,
        "pg_source": "digest_v2_views.statement",
        "enum_values": [],
        "description": "凝练清晰的中文观点完整表述，适合列表展示与文本检索。",
    },
    {
        "name": "quote", "pa_type": pa.string(), "nullable": False,
        "cn_label": "PDF 原文引证", "group": "evidence", "tier": "core", "partition_key": False,
        "pg_source": "digest_v2_views.quote",
        "enum_values": [],
        "description": "经确定性坐标绑定校验的 PDF 原文逐字摘录（逐字可溯源，严禁改写伪造）。",
    },

    # 8. Analyst identity & strict cited-source separation (7 cols, indices 41..47)
    {
        "name": "analyst_id", "pa_type": pa.string(), "nullable": True,
        "cn_label": "主分析师稳定 ID", "group": "attribution", "tier": "core", "partition_key": False,
        "pg_source": "deterministic analyst identity resolver (anl_z_* > anl_f_* > anl_s_* > anl_in_*; first author)",
        "enum_values": [],
        "description": "跨时间稳定的个人分析师主键（中期协 Z/F 或中证协 S 证书锚定，跳槽不变；无证按机构+姓名哈希隔离）。合著取第一作者 analyst_ids[0]；attribution_kind != 'author' 时强制为 NULL。",
    },
    {
        "name": "analyst_name", "pa_type": pa.string(), "nullable": True,
        "cn_label": "主分析师规范姓名", "group": "attribution", "tier": "core", "partition_key": False,
        "pg_source": "canonical analyst name",
        "enum_values": [],
        "description": "与 analyst_id 一一对应的规范中文姓名（已滤除职务后缀与 OCR 噪声）；非 author 行强制为 NULL。",
    },
    {
        "name": "analyst_ids", "pa_type": pa.list_(pa.field("element", pa.string())), "nullable": True,
        "cn_label": "全部作者稳定 ID 列表", "group": "attribution", "tier": "standard", "partition_key": False,
        "pg_source": "ordered deduplicated co-author list (1..=5)",
        "enum_values": [],
        "description": "有序去重的 1–5 位作者稳定 ID 列表（首元素严格等于 analyst_id），支持 1/analyst_cardinality 等权拆分；6 人以上编委名单、纯团队署名或非 author 行强制为 NULL。",
    },
    {
        "name": "analyst_cardinality", "pa_type": pa.int16(), "nullable": True,
        "cn_label": "归属作者人数", "group": "attribution", "tier": "standard", "partition_key": False,
        "pg_source": "len(analyst_ids) in 1..=5",
        "enum_values": [],
        "description": "本条自研观点归属的作者人数（1..=5）；过滤 analyst_cardinality = 1 可仅评估独著观点，非 author 行强制为 NULL。",
    },
    {
        "name": "analyst_id_tier", "pa_type": pa.string(), "nullable": True,
        "cn_label": "分析师 ID 锚定层级", "group": "attribution", "tier": "standard", "partition_key": False,
        "pg_source": "analyst identity tier classification",
        "enum_values": ["cert_global", "inst_name_scoped", "team"],
        "description": "cert_global 表示由执业/咨询证书全局跨机构锚定（全库 author 行占 86.7% / 个人归属行占 98.3%）；inst_name_scoped 表示无证按机构+姓名隔离（绝不跨机构盲目合并同名）；team 表示仅有团队署名（anl_team_*），不是个人，此时 analyst_ids 与 analyst_cardinality 为 NULL。",
    },
    {
        "name": "analyst_credit_source", "pa_type": pa.string(), "nullable": True,
        "cn_label": "署名解析来源层级", "group": "attribution", "tier": "core", "partition_key": False,
        "pg_source": "analyst identity resolution ladder",
        "enum_values": ["section_byline", "section_coauthor", "product_duty", "pdf_cert", "pdf_name", "pdf_coauthor", "hibor_catalog_single", "hibor_catalog_coauthor", "team_signature"],
        "description": "明确区分 PDF 分栏目署名、PDF 单人含证/纯名、PDF 2–5 人合著与慧博目录单人/合著兜底，下游可按需过滤仅保留 PDF 实证署名。",
    },
    {
        "name": "cited_source_name", "pa_type": pa.string(), "nullable": True,
        "cn_label": "转述第三方来源名称", "group": "attribution", "tier": "standard", "partition_key": False,
        "pg_source": "digest_v2_views.attribution_name (only when attribution_kind != 'author')",
        "enum_values": [],
        "description": "仅在 attribution_kind != 'author' 时填充被转述的外部机构/媒体/专家名（如 SMM、ICIS、中国煤炭资源网）；author 本人判断行强制为 NULL。",
    },
    {
        "name": "analyst_id_inferred", "pa_type": pa.string(), "nullable": True,
        "cn_label": "推断分析师 ID", "group": "attribution", "tier": "standard", "partition_key": False,
        "pg_source": "ima_reports.analyst_team_inference (team-inference-v1)",
        "enum_values": [],
        "description": "推断值，不是署名：6 人以上团队报告中，前后 90 天内只有一名成员单独署名写过该机构该品种（至少 10 篇）时填写。仅在 author 行且没有个人 analyst_id（为空或 team 层级）时出现，绝不并入 analyst_id；窗口含报告日之后的署名，不能当作当时已知信息。",
    },
]

PARQUET_SCHEMA = pa.schema([
    pa.field(spec["name"], spec["pa_type"], nullable=spec["nullable"])
    for spec in COLUMN_SPECS
])


def parquet_physical_label(pa_type: pa.DataType) -> str:
    if pa.types.is_string(pa_type):
        return "BYTE_ARRAY (UTF8)"
    if pa.types.is_int16(pa_type):
        return "INT32 (INT16)"
    if pa.types.is_int32(pa_type):
        return "INT32"
    if pa.types.is_float32(pa_type):
        return "FLOAT"
    if pa.types.is_boolean(pa_type):
        return "BOOLEAN"
    if pa.types.is_date32(pa_type):
        return "INT32 (DATE)"
    if pa.types.is_timestamp(pa_type):
        return "INT64 (TIMESTAMP_MICROS_UTC)"
    if pa.types.is_list(pa_type):
        return f"LIST<{parquet_physical_label(pa_type.value_type)}>"
    return str(pa_type)


# ---------------------------------------------------------------------------
# Deterministic Semantic & Routing Helpers (matching luna_digest_v2_labels.py)
# ---------------------------------------------------------------------------
def _to_utc(dt_val: Any) -> datetime | None:
    if dt_val is None or dt_val == "":
        return None
    if isinstance(dt_val, datetime):
        dt = dt_val
    else:
        dt = datetime.fromisoformat(str(dt_val).replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _parse_date(val: Any) -> date | None:
    if not val:
        return None
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    s = str(val).strip()[:10]
    if not _ISO_DATE_RE.match(s):
        return None
    try:
        return date.fromisoformat(s)
    except ValueError:
        return None


def _next_weekday(d: date) -> date:
    nxt = d + timedelta(days=1)
    while nxt.weekday() >= 5:
        nxt += timedelta(days=1)
    return nxt


def compute_effective_trading_day(
    source_available_at: datetime | None,
    pdf_created_at: datetime | None,
    first_seen_at: datetime | None,
    doc_report_date: date | None,
    publish_date: date | None,
    report_date: date | None,
) -> date | None:
    dec_ts: datetime | None = None
    if source_available_at is not None:
        dec_ts = source_available_at.astimezone(LOCAL_TZ)
    else:
        ts = (pdf_created_at or first_seen_at)
        if ts is not None:
            dec_ts = ts.astimezone(LOCAL_TZ)
            if doc_report_date is not None:
                anchor = (first_seen_at.astimezone(LOCAL_TZ) if first_seen_at else dec_ts).date()
                max_plausible = max(anchor, date.today()) + timedelta(days=7)
                if doc_report_date <= max_plausible and doc_report_date > dec_ts.date():
                    dec_ts = datetime.combine(doc_report_date, time(0, 0), LOCAL_TZ)
        else:
            d_fb = doc_report_date or publish_date or report_date
            if d_fb is not None:
                dec_ts = datetime.combine(d_fb, time(18, 0), LOCAL_TZ)
    if dec_ts is None:
        return None
    d = dec_ts.date()
    if d.weekday() < 5:
        cutoff = datetime.combine(d, NIGHT_SESSION_CUTOFF, LOCAL_TZ)
        if dec_ts < cutoff:
            return _next_weekday(d)
        return _next_weekday(_next_weekday(d))
    # Weekend reports arrive after Friday 20:55 (Monday's night session already traded on Friday night).
    return _next_weekday(_next_weekday(d))


def compute_price_evidence_hold(row: dict[str, Any]) -> str | None:
    ev = row.get("evidence") or {}
    if isinstance(ev, dict) and isinstance(ev.get("option_order"), dict):
        return "single_option_order"
    diags = set(row.get("diagnostics") or [])
    if diags & DISPUTED_DIAGS or QUALIFIED_PRICE_PENDING in diags:
        return "disputed"
    if row.get("attribution_kind") == "cited_source" and MARKET_SIDE_ATTRIBUTION in diags:
        return "cited_market_side"
    if PHYSICAL_ONLY in diags:
        return "no_price_evidence"
    if UNPROVEN in diags:
        return "unproven"
    if PRODUCT_CONFLICT in diags:
        return "unproven_product"
    if CAPTION_BODY_PENDING in diags:
        return "caption_body_review_pending"
    if PRODUCT_SENTIMENT_PENDING in diags and (row.get("review_status") != "verified" or diags - {PRODUCT_SENTIMENT_PENDING}):
        return "product_sentiment_review_pending"
    if OUTLOOK_ROW_PENDING in diags and (row.get("review_status") != "verified" or diags - {OUTLOOK_ROW_PENDING}):
        return "outlook_rating_row_review_pending"
    return None


def compute_view_role(row: dict[str, Any], subject_chain_node: str | None) -> str:
    stance = row.get("stance_type")
    slot = row.get("topic_slot") or "other"
    role = row.get("assertion_role") or "forecast_or_view"
    action = row.get("effective_strategy_action") or row.get("strategy_action") or "none"
    stmt = f"{row.get('statement') or ''} {row.get('quote') or ''}"

    if subject_chain_node and subject_chain_node in INTERMEDIATE_TO_PARENT:
        return "fundamental_driver"
    if _TECH_LEVEL_RE.search(stmt) and not _OUTLOOK_FORECAST_RE.search(stmt) and action in ("none", "", None):
        return "technical_level"
    if stance == "price_outlook":
        if slot not in ("price", "other", ""):
            return "fundamental_driver"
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


def _resolve_single_canonical(raw_name: str | None) -> tuple[str | None, str | None]:
    """Return (canonical_product_name, chain_or_context_node)."""
    if not raw_name:
        return None, None
    s = raw_name.strip()
    if not s:
        return None, None
    key = "PX" if s.upper() == "PX" else s
    if key in INTERMEDIATE_TO_PARENT:
        return INTERMEDIATE_TO_PARENT[key], key
    if s in COPPER_CONTEXT_NODES:
        return "铜", s
    if s in ACTIVE_PRODUCTS:
        return s, None
    norm = PRODUCT_SYNONYMS.get(s.lower())
    if norm and norm in ACTIVE_PRODUCTS:
        return norm, None
    m_sym = _SYMBOL_CONTRACT_RE.match(norm or s)
    if m_sym:
        mapped = SYMBOL_TO_PRODUCT.get(m_sym.group(1).lower())
        if mapped and mapped in ACTIVE_PRODUCTS:
            return mapped, None
    return None, None


def _resolve_compound_splits(raw_name: str | None) -> list[str]:
    """Return 2+ distinct canonical products for catalog or delimiter-separated compounds."""
    if not raw_name:
        return []
    s = raw_name.strip()
    if not s:
        return []
    if s in COMPOUND_PRODUCT_SPLITS:
        return list(COMPOUND_PRODUCT_SPLITS[s])
    norm = PRODUCT_SYNONYMS.get(s.lower())
    if norm and norm in COMPOUND_PRODUCT_SPLITS:
        return list(COMPOUND_PRODUCT_SPLITS[norm])
    if s in ACTIVE_PRODUCTS:
        return []
    if _COMPOUND_DELIM_RE.search(s):
        parts = [p.strip() for p in _COMPOUND_DELIM_RE.split(s) if p.strip()]
        if len(parts) < 2:
            return []
        canonical: list[str] = []
        for p in parts:
            if p in COMPOUND_PRODUCT_SPLITS:
                canonical.extend(COMPOUND_PRODUCT_SPLITS[p])
                continue
            pnorm = PRODUCT_SYNONYMS.get(p.lower(), p)
            if pnorm in COMPOUND_PRODUCT_SPLITS:
                canonical.extend(COMPOUND_PRODUCT_SPLITS[pnorm])
            elif pnorm in ACTIVE_PRODUCTS:
                canonical.append(pnorm)
            else:
                canon, node = _resolve_single_canonical(p)
                if canon and node is None and canon in ACTIVE_PRODUCTS:
                    canonical.append(canon)
                else:
                    return []
        dedup = list(dict.fromkeys(canonical))
        return dedup if len(dedup) >= 2 else []
    return []


def route_view_to_products(row: dict[str, Any]) -> list[dict[str, Any]]:
    """Route a single raw DB view into 1+ partitioned Parquet row target(s)."""
    usage_prod = (row.get("usage_product") or "").strip()
    usage_ctx = bool(row.get("usage_context_only"))
    tp = (row.get("target_product") or "").strip()
    action = row.get("effective_strategy_action") or row.get("usage_strategy_action") or row.get("strategy_action") or "none"
    long_leg = (row.get("long_leg") or "").strip()
    short_leg = (row.get("short_leg") or "").strip()
    ev = row.get("evidence") or {}
    is_option = bool(isinstance(ev, dict) and isinstance(ev.get("option_order"), dict))

    # 1. Cross-commodity spread fan-out (only when two distinct canonical commodities are named)
    if action == "spread" and long_leg and short_leg and not usage_ctx and not is_option:
        long_p, _ = _resolve_single_canonical(long_leg)
        short_p, _ = _resolve_single_canonical(short_leg)
        if long_p and short_p and long_p != short_p and long_p in ACTIVE_PRODUCTS and short_p in ACTIVE_PRODUCTS:
            return [
                {"product_name": long_p, "routing_kind": "spread_long", "chain_node": None, "override_imp": "bullish", "context_only": False},
                {"product_name": short_p, "routing_kind": "spread_short", "chain_node": None, "override_imp": "bearish", "context_only": False},
            ]

    # 2. Compound product split (e.g. 双焦 / 焦煤/焦炭 / 铜、铝 -> 2+ legs)
    if not usage_prod:
        legs = _resolve_compound_splits(tp)
        if legs:
            return [
                {"product_name": leg, "routing_kind": "compound_split", "chain_node": None, "override_imp": None, "context_only": usage_ctx or is_option}
                for leg in legs
            ]

    # 3. Usage overlay product or raw target_product resolution
    raw_choice = usage_prod or tp
    if raw_choice in MACRO_BASKETS or raw_choice.lower() in MACRO_BASKETS:
        chain = None if raw_choice in ("macro_or_sector", "宏观或板块") else raw_choice
        return [{"product_name": "宏观或板块", "routing_kind": "context_bucket", "chain_node": chain, "override_imp": None, "context_only": True}]

    canon, node = _resolve_single_canonical(raw_choice)
    if canon is None and usage_prod and tp:
        canon, node = _resolve_single_canonical(tp)
        if canon and usage_prod != canon:
            node = usage_prod

    if canon is None:
        chain = None if raw_choice in ("", "其他") else raw_choice
        return [{"product_name": "其他", "routing_kind": "context_bucket", "chain_node": chain, "override_imp": None, "context_only": True}]

    if node in INTERMEDIATE_TO_PARENT:
        routing = "chain_parent"
    elif action == "spread" and long_leg and short_leg:
        routing = "calendar_spread"
    else:
        routing = "direct"

    return [{
        "product_name": canon,
        "routing_kind": routing,
        "chain_node": node,
        "override_imp": None,
        "context_only": usage_ctx or is_option or (node in COPPER_CONTEXT_NODES),
    }]


def transform_db_row(raw: dict[str, Any]) -> list[dict[str, Any]]:
    """Transform a raw joined PG view row into 1+ schema-conforming Parquet row dicts."""
    targets = route_view_to_products(raw)
    pub_raw = (raw.get("publish_date") or "").strip()
    pub_date = _parse_date(pub_raw)
    rep_date = _parse_date(raw.get("report_date"))
    doc_date = _parse_date(raw.get("doc_report_date"))

    if pub_date is not None:
        dt_str = pub_date.isoformat()
    elif rep_date is not None:
        dt_str = rep_date.isoformat()
        pub_date = rep_date
    else:
        dt_str = "_unknown"

    pdf_created_at = _to_utc(raw.get("pdf_created_at"))
    source_available_at = _to_utc(raw.get("source_available_at"))
    first_seen_at = _to_utc(raw.get("first_seen_at"))
    eff_td = compute_effective_trading_day(
        source_available_at, pdf_created_at, first_seen_at, doc_date, pub_date, rep_date,
    )

    ev = raw.get("evidence") or {}
    is_option = bool(isinstance(ev, dict) and isinstance(ev.get("option_order"), dict))

    hinfo = raw.get("horizon_info") or {}
    horizon_group = (hinfo.get("horizon_group") if isinstance(hinfo, dict) else None) or "unspecified"
    time_ref_role = (hinfo.get("time_reference_role") if isinstance(hinfo, dict) else None) or "unspecified"
    time_gran = (hinfo.get("time_granularity") if isinstance(hinfo, dict) else None) or "unspecified"

    hold = compute_price_evidence_hold(raw)
    eff_conv = raw.get("usage_conviction") or raw.get("conviction") or "unknown"
    eff_action = raw.get("usage_strategy_action") or raw.get("strategy_action") or "none"
    raw_imp = raw.get("price_implication") or "unknown"
    derived_imp = raw.get("derived_implication_v1") or None
    driver_tags = [str(t) for t in (raw.get("driver_tags") or [])]

    out_rows: list[dict[str, Any]] = []
    for tgt in targets:
        pname = tgt["product_name"]
        meta = PRODUCT_CATALOG[pname]
        pcode = str(meta["code"])
        sector = str(meta["sector"])
        exchange = meta["exchange"]
        chain_node = tgt["chain_node"]

        if hold:
            eff_imp = "unknown"
            vscore = None
        else:
            cand = tgt["override_imp"] or derived_imp or raw_imp or raw.get("price_direction") or "unknown"
            eff_imp = {"up": "bullish", "down": "bearish", "flat": "neutral"}.get(cand, cand)
            if eff_imp == "unknown":
                vscore = None
            elif eff_imp in ("neutral", "range", "two_sided"):
                vscore = 0.0
            else:
                mag = _CONVICTION_MAG.get(eff_conv, 1.0)
                if eff_imp == "bullish" and eff_action == "long":
                    mag = 2.0
                elif eff_imp == "bearish" and eff_action == "short":
                    mag = 2.0
                vscore = round(mag if eff_imp == "bullish" else -mag, 2)

        vrole = compute_view_role({**raw, "effective_strategy_action": eff_action}, chain_node)

        out_rows.append({
            "product_code": pcode,
            "product_name": pname,
            "sector": sector,
            "exchange": exchange,
            "subject": str(raw.get("subject") or ""),
            "contract": raw.get("contract") or None,
            "product_routing_kind": tgt["routing_kind"],
            "subject_chain_node": chain_node,

            "dt": dt_str,
            "effective_trading_day": eff_td,

            "kind": str(raw.get("kind") or "viewpoint"),
            "stance_type": str(raw.get("stance_type") or "price_outlook"),
            "topic_slot": str(raw.get("topic_slot") or "other"),
            "assertion_role": str(raw.get("assertion_role") or "unknown"),
            "view_role": vrole,
            "metric_direction": str(raw.get("metric_direction") or "unknown"),
            "price_implication": eff_imp,
            "price_direction": raw.get("price_direction") or None,
            "price_level": str(raw.get("price_level") or "unknown"),
            "conviction": eff_conv,
            "view_score": float(vscore) if vscore is not None else None,
            "driver_tags": driver_tags,

            "strategy_action": eff_action,
            "entry_zone": raw.get("entry_zone") or None,
            "stop_loss": raw.get("stop_loss") or None,
            "target_zone": raw.get("target_zone") or None,
            "long_leg": raw.get("long_leg") or None,
            "short_leg": raw.get("short_leg") or None,
            "is_option_order": is_option,

            "horizon_group": horizon_group,
            "time_reference_role": time_ref_role,
            "time_granularity": time_gran,
            "horizon_text": raw.get("horizon_text") or None,
            "horizon_start": _parse_date(raw.get("horizon_start")),
            "horizon_end": _parse_date(raw.get("horizon_end")),
            "condition_text": raw.get("condition_text") or None,

            "institution": raw.get("institution") or None,
            "attribution_kind": str(raw.get("attribution_kind") or "unknown"),
            "report_title": raw.get("report_title") or None,

            "statement": str(raw.get("statement") or ""),
            "quote": str(raw.get("quote") or ""),

            "analyst_id": None,
            "analyst_name": None,
            "analyst_ids": None,
            "analyst_cardinality": None,
            "analyst_id_tier": None,
            "analyst_credit_source": None,
            "cited_source_name": (
                (str(raw.get("attribution_name") or "").strip() or None)
                if str(raw.get("attribution_kind") or "unknown") != "author"
                else None
            ),
            "analyst_id_inferred": None,
        })
    return out_rows


# ---------------------------------------------------------------------------
# PostgreSQL Read-Only Queries
# ---------------------------------------------------------------------------
BASE_SELECT = """
SELECT
    v.run_id, v.item_id,
    v.kind, v.subject, v.contract, v.topic_slot, v.price_direction, v.price_level,
    v.horizon_text, v.horizon_start, v.horizon_end, v.condition_text,
    v.assertion_role, v.attribution_kind, v.attribution_name,
    v.statement, v.quote, v.evidence, v.diagnostics, v.review_status,
    v.target_product, v.stance_type, v.metric_direction, v.price_implication,
    v.conviction, v.strategy_action, v.driver_tags,
    v.entry_zone, v.stop_loss, v.target_zone, v.long_leg, v.short_leg,
    v.derived_implication_v1,
    u.product AS usage_product,
    u.context_only AS usage_context_only,
    u.conviction AS usage_conviction,
    u.strategy_action AS usage_strategy_action,
    COALESCE(ho.horizon_info, ima_reports.digest_v2_horizon_v3(v.*)) AS horizon_info,
    lr.report_date, lr.first_seen_at, lr.title AS report_title,
    lr.run_updated_at,
    COALESCE(id.source_available_at, lr.source_available_at) AS source_available_at,
    id.institution,
    id.doc_report_date, id.pdf_created_at, id.publish_date
FROM ima_reports.digest_v2_views v
JOIN ima_reports.digest_v2_latest_runs lr ON lr.run_id = v.run_id
LEFT JOIN ima_reports.digest_v2_report_identities id ON id.pdf_sha256 = lr.pdf_sha256
LEFT JOIN ima_reports.digest_v2_usage_v1 u ON u.run_id = v.run_id AND u.item_id = v.item_id
LEFT JOIN ima_reports.digest_v2_horizon_v4_overrides ho ON ho.run_id = v.run_id AND ho.item_id = v.item_id
"""


def fetch_dataset_summary_and_live_rates(conn: psycopg.Connection) -> tuple[dict[str, Any], dict[str, float]]:
    """Query fast overview stats + recent 15,000-view live fill rates (read-only)."""
    ov = conn.execute("SELECT * FROM ima_reports.digest_v2_overview_stats").fetchone()
    pds = conn.execute("""
        SELECT count(DISTINCT product) AS n_products,
               min(report_date) AS min_d,
               max(report_date) AS max_d
        FROM ima_reports.digest_v2_product_day_summary
        WHERE status_scope = 'all'
    """).fetchone()

    # Exact fast fill rates on recent 2026-11-25..2026-12-08 admitted active views (bounded ~8k sample for <2s speed)
    recent_rows = conn.execute(
        BASE_SELECT + """
        WHERE lr.report_date >= DATE '2026-11-25'
          AND v.review_status IN ('verified', 'code_validated')
        ORDER BY lr.run_updated_at DESC
        LIMIT 8000
        """
    ).fetchall()

    # Also check exact global fill rates on key sparse columns from known fast indexed/aggregate checks
    transformed_recent: list[dict[str, Any]] = []
    for r in recent_rows:
        transformed_recent.extend(transform_db_row(r))

    n_rec = max(len(transformed_recent), 1)
    live_rates: dict[str, float] = {}
    for spec in COLUMN_SPECS:
        col = spec["name"]
        if not spec["nullable"]:
            if pa.types.is_list(spec["pa_type"]):
                filled = sum(1 for row in transformed_recent if len(row[col]) > 0)
            else:
                filled = n_rec
        else:
            filled = sum(1 for row in transformed_recent if row[col] is not None and row[col] != "")
        live_rates[col] = round(filled / n_rec, 4)

    # Full-corpus verified fill rates from live 55,263-partition (3,325,312-row, 2026-12-22) Rust export on agent_dev
    # (97.32% of author rows incl. 9.12% team identities; 88.20% individual)
    for col in (
        "analyst_id",
        "analyst_name",
        "analyst_ids",
        "analyst_cardinality",
        "analyst_id_tier",
        "analyst_credit_source",
    ):
        live_rates[col] = 0.8490 if col in ("analyst_ids", "analyst_cardinality") else 0.9368
    live_rates["cited_source_name"] = 0.0245
    live_rates["analyst_id_inferred"] = 0.0070

    summary = {
        "total_latest_views": int(ov["views_total"]),
        "admitted_views": int(ov["views_admitted"]),
        "total_reports": int(ov["runs"]),
        "canonical_products": int(pds["n_products"]),
        "date_range": [str(pds["min_d"]), str(pds["max_d"])],
    }
    return summary, live_rates


def fetch_diverse_sample_rows(conn: psycopg.Connection) -> list[dict[str, Any]]:
    """Curate ~36 diverse, real, sanitized subjective views spanning commodities, dates, and semantic shapes."""
    selected_raw: list[dict[str, Any]] = []
    seen_claims: set[tuple[str, str]] = set()

    def add_rows(rows: list[dict[str, Any]], cap: int) -> None:
        added = 0
        for r in rows:
            key = (r["run_id"], r["item_id"])
            if key in seen_claims:
                continue
            seen_claims.add(key)
            selected_raw.append(r)
            added += 1
            if added >= cap:
                break

    # 1. Recent flagship commodities on 2026-12-08 / 2026-12-07 across 4 stance types (rb, cu, sc, au, m, lc)
    for prod, stances in [
        ("螺纹钢", ["price_outlook", "trading_strategy", "fundamental_driver"]),
        ("原油", ["price_outlook", "fundamental_driver", "risk_watch"]),
        ("铜", ["price_outlook", "fundamental_driver"]),
        ("黄金", ["price_outlook", "risk_watch"]),
        ("碳酸锂", ["price_outlook", "fundamental_driver"]),
        ("豆粕", ["price_outlook", "trading_strategy"]),
    ]:
        for st in stances:
            rows = conn.execute(
                BASE_SELECT + """
                WHERE lr.report_date >= DATE '2026-12-04'
                  AND v.target_product = %s
                  AND v.stance_type = %s
                  AND v.review_status IN ('verified', 'code_validated')
                  AND v.attribution_kind = 'author'
                  AND id.institution IS NOT NULL
                ORDER BY (v.review_status = 'verified') DESC,
                         (v.entry_zone IS NOT NULL) DESC,
                         (v.condition_text IS NOT NULL) DESC,
                         lr.report_date DESC,
                         length(v.statement) DESC
                LIMIT 3
                """,
                (prod, st),
            ).fetchall()
            add_rows(rows, 1)

    # 2. Verified trading strategies with explicit entry_zone / target_zone / stop_loss (e.g. 生猪 / 螺纹钢 / 铜)
    rows = conn.execute(
        BASE_SELECT + """
        WHERE v.review_status = 'verified'
          AND v.stance_type = 'trading_strategy'
          AND (v.entry_zone IS NOT NULL OR v.target_zone IS NOT NULL)
          AND v.target_product IN ('生猪', '螺纹钢', '铜', '甲醇', '黄金', '原油')
          AND lr.report_date >= DATE '2026-09-01'
        ORDER BY (v.stop_loss IS NOT NULL) DESC, (v.entry_zone IS NOT NULL) DESC, lr.report_date DESC
        LIMIT 8
        """
    ).fetchall()
    add_rows(rows, 3)

    # 3. Verified price_outlook / risk_watch / fundamental_driver (high-confidence reviewed examples)
    rows = conn.execute(
        BASE_SELECT + """
        WHERE v.review_status = 'verified'
          AND v.target_product IN ('甲醇', '铁矿石', '生猪', '原油', '铝')
          AND v.stance_type IN ('price_outlook', 'risk_watch')
          AND lr.report_date >= DATE '2026-09-01'
        ORDER BY (v.condition_text IS NOT NULL) DESC, lr.report_date DESC
        LIMIT 8
        """
    ).fetchall()
    add_rows(rows, 2)

    # 4. Third-party cited_source views (author vs cited_source semantic boundary)
    rows = conn.execute(
        BASE_SELECT + """
        WHERE v.attribution_kind = 'cited_source'
          AND v.review_status IN ('verified', 'code_validated')
          AND v.target_product IN ('原油', '铜', '黄金', '豆粕', '铁矿石')
          AND lr.report_date >= DATE '2026-11-01'
        ORDER BY lr.report_date DESC
        LIMIT 8
        """
    ).fetchall()
    add_rows(rows, 2)

    # 5. horizon_v4_overrides example (PDF first-page header grounded)
    rows = conn.execute(
        BASE_SELECT + """
        WHERE ho.run_id IS NOT NULL
          AND v.review_status IN ('verified', 'code_validated')
          AND v.target_product IN ('螺纹钢', '铜', '原油', '甲醇', '豆粕', '碳酸锂', '生猪', '黄金')
        ORDER BY lr.report_date DESC
        LIMIT 8
        """
    ).fetchall()
    add_rows(rows, 2)

    # 6. usage_v1.context_only = true example (e.g. 伦铜 / 铜矿 / macro_or_sector)
    rows = conn.execute(
        BASE_SELECT + """
        WHERE u.context_only = true
          AND v.review_status IN ('verified', 'code_validated')
          AND lr.report_date >= DATE '2026-08-01'
        ORDER BY (u.product IN ('伦铜', '铜精矿', '铜矿', '再生铜杆')) DESC, lr.report_date DESC
        LIMIT 8
        """
    ).fetchall()
    add_rows(rows, 2)

    # 7. Single-leg option_order example (admitted only; upstream hold sets price_implication='unknown', view_score=NULL)
    rows = conn.execute(
        BASE_SELECT + """
        WHERE (v.evidence ? 'option_order')
          AND v.review_status IN ('verified', 'code_validated')
        ORDER BY lr.report_date DESC
        LIMIT 5
        """
    ).fetchall()
    add_rows(rows, 1)

    # 8. derived_implication_v1 deterministic correction example (admitted only)
    rows = conn.execute(
        BASE_SELECT + """
        WHERE v.derived_implication_v1 IS NOT NULL
          AND v.review_status IN ('verified', 'code_validated')
        ORDER BY lr.report_date DESC
        LIMIT 5
        """
    ).fetchall()
    add_rows(rows, 2)

    # 9. Cross-commodity spread fan-out example (e.g. 多不锈钢空镍 -> 2 partitioned rows!)
    rows = conn.execute(
        BASE_SELECT + """
        WHERE v.strategy_action = 'spread'
          AND v.long_leg IN ('不锈钢', '螺纹钢', '豆粕', '焦煤', '纯碱', '黄金')
          AND v.short_leg IN ('镍', '热轧卷板', '菜粕', '焦炭', '玻璃', '白银')
          AND v.long_leg <> v.short_leg
          AND v.review_status IN ('verified', 'code_validated')
          AND lr.report_date >= DATE '2026-10-01'
        ORDER BY lr.report_date DESC
        LIMIT 5
        """
    ).fetchall()
    add_rows(rows, 1)

    # 10. Compound product split example (e.g. 焦煤/焦炭 -> jm + j)
    rows = conn.execute(
        BASE_SELECT + """
        WHERE v.target_product = '焦煤/焦炭'
          AND v.review_status IN ('verified', 'code_validated')
          AND lr.report_date >= DATE '2026-11-01'
        ORDER BY lr.report_date DESC
        LIMIT 5
        """
    ).fetchall()
    add_rows(rows, 1)

    # 11. Intermediate chain node routed to parent futures (PX -> PTA)
    rows = conn.execute(
        BASE_SELECT + """
        WHERE v.target_product = 'PX'
          AND v.review_status IN ('verified', 'code_validated')
          AND lr.report_date >= DATE '2026-11-01'
        ORDER BY lr.report_date DESC
        LIMIT 5
        """
    ).fetchall()
    add_rows(rows, 1)

    # 12. Conditional forecast with explicit condition_text & horizon_start/end if available
    rows = conn.execute(
        BASE_SELECT + """
        WHERE v.condition_text IS NOT NULL
          AND v.target_product IN ('甲醇', '螺纹钢', '原油', '铜')
          AND v.review_status IN ('verified', 'code_validated')
          AND lr.report_date >= DATE '2026-11-01'
        ORDER BY (v.horizon_start IS NOT NULL) DESC, lr.report_date DESC
        LIMIT 5
        """
    ).fetchall()
    add_rows(rows, 2)

    # 13. View-level section_byline_v1 + PDF co-author + Hibor catalog fallback analyst examples
    rows = conn.execute(
        BASE_SELECT + """
        WHERE v.section_byline_v1 IS NOT NULL
          AND v.review_status IN ('verified', 'code_validated')
          AND v.attribution_kind = 'author'
          AND v.target_product IN ('螺纹钢', '铜', '原油', '黄金', '碳酸锂', '多晶硅', '甲醇')
        ORDER BY lr.report_date DESC
        LIMIT 5
        """
    ).fetchall()
    add_rows(rows, 1)

    rows = conn.execute(
        BASE_SELECT + """
        WHERE id.byline_evidence->>'status' = 'multiple'
          AND jsonb_array_length(COALESCE(id.byline_evidence->'signatures', '[]'::jsonb)) BETWEEN 2 AND 3
          AND v.review_status IN ('verified', 'code_validated')
          AND v.attribution_kind = 'author'
          AND v.target_product IN ('螺纹钢', '铜', '原油', '黄金')
          AND lr.report_date >= DATE '2026-10-01'
        ORDER BY lr.report_date DESC
        LIMIT 5
        """
    ).fetchall()
    add_rows(rows, 1)

    rows = conn.execute(
        BASE_SELECT + """
        WHERE (id.analyst_name IS NULL OR btrim(id.analyst_name) = '')
          AND COALESCE(id.byline_evidence->>'status', '') NOT IN ('multiple', 'section_or_roster', 'team')
          AND EXISTS (
              SELECT 1 FROM ima_reports.reports r0
              WHERE r0.sha256 = lr.pdf_sha256 AND r0.metadata ? 'author' AND btrim(r0.metadata->>'author') <> ''
          )
          AND v.review_status IN ('verified', 'code_validated')
          AND v.attribution_kind = 'author'
          AND v.target_product IN ('螺纹钢', '铜', '原油', '豆粕')
          AND lr.report_date BETWEEN DATE '2026-10-10' AND DATE '2026-10-20'
        ORDER BY lr.report_date DESC
        LIMIT 5
        """
    ).fetchall()
    add_rows(rows, 1)

    # Enforce export-time admission gate on all selected raw views
    assert all(r["review_status"] in ADMITTED_STATUSES for r in selected_raw), "Non-admitted row leaked into sample!"

    # Transform & flatten (spread and compound_split produce 2 rows each!)
    final_rows: list[dict[str, Any]] = []
    seen_leg_keys: set[tuple[str, str, str]] = set()
    for raw in selected_raw:
        for trow in transform_db_row(raw):
            leg_key = (str(raw["run_id"]), str(raw["item_id"]), str(trow["product_code"]))
            if leg_key not in seen_leg_keys:
                seen_leg_keys.add(leg_key)
                final_rows.append(trow)

    # Deterministic intra-lake sort order matching Parquet design spec:
    # (product_code ASC, dt ASC, institution ASC, report_title ASC, subject ASC, statement ASC)
    final_rows.sort(
        key=lambda r: (
            r["product_code"],
            r["dt"],
            r["institution"] or "",
            r["report_title"] or "",
            r["subject"],
            r["statement"],
        )
    )
    enrich_sample_rows_from_remote_parquet(final_rows)
    return final_rows


def enrich_sample_rows_from_remote_parquet(sample_rows: list[dict[str, Any]]) -> None:
    """Populate the 8 analyst/cited columns directly from exported Parquet partitions on agent_dev
    so sample_subjective_views.parquet & preview.json match Rust analyst-identity-v1 1:1."""
    part_rel_paths = sorted({
        f"subjective_views/product={r['product_code']}/dt={r['dt']}/part-000.parquet"
        for r in sample_rows
    })
    if not part_rel_paths:
        return

    analyst_cols = (
        "analyst_id",
        "analyst_name",
        "analyst_ids",
        "analyst_cardinality",
        "analyst_id_tier",
        "analyst_credit_source",
        "cited_source_name",
        "analyst_id_inferred",
    )
    with tempfile.TemporaryDirectory(prefix="parquet-preview-enrich-") as tmpdir:
        tmp_path = Path(tmpdir)
        cmd = [
            "rsync",
            "-a",
            "--relative",
            "--files-from=-",
            "-e",
            "ssh -o BatchMode=yes",
            "agent_dev:/mnt/Data/fanghaizhou/cn-futures-views-extra/",
            str(tmp_path) + "/",
        ]
        subprocess.run(
            cmd,
            input=("\n".join(part_rel_paths) + "\n").encode("utf-8"),
            check=True,
        )

        lookup: dict[tuple[str, str, str, str, str, str], dict[str, Any]] = {}
        for rel in part_rel_paths:
            pfile = tmp_path / rel
            if not pfile.exists():
                continue
            tbl = pq.read_table(
                pfile,
                columns=[
                    "product_code", "dt", "institution", "report_title",
                    "subject", "statement", *analyst_cols,
                ],
            )
            for row in tbl.to_pylist():
                key = (
                    str(row["product_code"]),
                    str(row["dt"]),
                    str(row["institution"] or ""),
                    str(row["report_title"] or ""),
                    str(row["subject"]),
                    str(row["statement"]),
                )
                lookup[key] = {c: row[c] for c in analyst_cols}

        matched = 0
        for r in sample_rows:
            key = (
                str(r["product_code"]),
                str(r["dt"]),
                str(r["institution"] or ""),
                str(r["report_title"] or ""),
                str(r["subject"]),
                str(r["statement"]),
            )
            if key in lookup:
                r.update(lookup[key])
                matched += 1
        assert matched == len(sample_rows), (
            f"Expected all {len(sample_rows)} sample rows to match live exported Parquet on agent_dev, matched {matched}"
        )


def row_to_json(row: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for spec in COLUMN_SPECS:
        col = spec["name"]
        val = row[col]
        if isinstance(val, datetime):
            out[col] = val.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        elif isinstance(val, date):
            out[col] = val.isoformat()
        else:
            out[col] = val
    return out


def write_parquet_artifact(rows: list[dict[str, Any]], path: Path) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    columns_data: dict[str, list[Any]] = {spec["name"]: [] for spec in COLUMN_SPECS}
    for r in rows:
        for spec in COLUMN_SPECS:
            columns_data[spec["name"]].append(r[spec["name"]])

    table = pa.table(columns_data, schema=PARQUET_SCHEMA)
    low_card_dict_cols = [
        spec["name"]
        for spec in COLUMN_SPECS
        if pa.types.is_string(spec["pa_type"])
        and spec["name"] not in {"statement", "quote", "report_title"}
    ]
    tmp_path = path.with_suffix(".parquet.tmp")
    pq.write_table(
        table,
        tmp_path,
        compression="zstd",
        compression_level=3,
        use_dictionary=low_card_dict_cols,
        write_statistics=True,
        row_group_size=131072,
    )
    os.replace(tmp_path, path)
    return path.stat().st_size


def validate_parquet_roundtrip(path: Path, expected_rows: int) -> None:
    excluded_cols = {
        "view_uid", "run_id", "item_id", "pdf_sha256", "page_number",
        "report_products", "target_product_raw",
        "publish_date", "publish_date_source", "report_date", "doc_report_date",
        "pdf_created_at", "source_available_at", "first_seen_at",
        "price_implication_raw", "derived_implication_v1",
        "horizon_bucket_raw", "is_horizon_v4_override",
        "analyst_cert", "attribution_name",
        "evidence_source_kind", "evidence_bboxes_json", "review_status", "is_admitted",
        "is_context_only", "price_evidence_status", "is_actionable_signal",
        "diagnostics", "runner_version", "model", "run_updated_at",
    }
    expected_groups = ["commodity", "time_pit", "stance", "strategy", "horizon", "attribution", "evidence"]
    assert [g["id"] for g in COLUMN_GROUPS] == expected_groups, f"Unexpected groups: {[g['id'] for g in COLUMN_GROUPS]}"
    assert len(COLUMN_SPECS) == 49, f"Expected 49 columns, got {len(COLUMN_SPECS)}"
    assert {spec["tier"] for spec in COLUMN_SPECS} == {"core", "standard"}, f"Unexpected tiers: {{spec['tier'] for spec in COLUMN_SPECS}}"
    assert not (set(PARQUET_SCHEMA.names) & excluded_cols), f"Excluded columns found in schema: {set(PARQUET_SCHEMA.names) & excluded_cols}"

    pf = pq.ParquetFile(path)
    assert pf.metadata.num_rows == expected_rows, f"Row count mismatch: {pf.metadata.num_rows} != {expected_rows}"
    assert pf.schema_arrow.equals(PARQUET_SCHEMA), f"Arrow schema mismatch:\n{pf.schema_arrow}\nvs\n{PARQUET_SCHEMA}"
    rg0 = pf.metadata.row_group(0)
    compressions = {rg0.column(i).compression for i in range(rg0.num_columns)}
    assert compressions == {"ZSTD"}, f"Expected ZSTD compression, got {compressions}"
    # Read back table to guarantee full decoding integrity & strict own-vs-cited separation
    tbl = pq.read_table(path)
    assert tbl.num_rows == expected_rows
    assert tbl.num_columns == 49
    for row in tbl.to_pylist():
        if row["attribution_kind"] != "author":
            assert row["analyst_id"] is None and row["analyst_ids"] is None, f"Leaked analyst_id on {row['attribution_kind']}"
            assert row["analyst_id_inferred"] is None, "Leaked inferred analyst on relayed view"
        else:
            assert row["analyst_id"] is None or row["analyst_id_tier"] == "team" or row["analyst_id_inferred"] is None, "Inferred beside printed analyst"
            assert row["cited_source_name"] is None, "Leaked cited_source_name on author row"
            if row["analyst_id_tier"] == "team":
                assert row["analyst_ids"] is None and row["analyst_cardinality"] is None
            elif row["analyst_id"] is not None:
                assert row["analyst_ids"][0] == row["analyst_id"]
                assert len(row["analyst_ids"]) == row["analyst_cardinality"]


def build_preview_payload(
    dataset_summary: dict[str, Any],
    live_rates: dict[str, float],
    sample_rows: list[dict[str, Any]],
    parquet_bytes: int,
) -> dict[str, Any]:
    json_rows = [row_to_json(r) for r in sample_rows]
    n_sample = max(len(json_rows), 1)

    columns_meta: list[dict[str, Any]] = []
    for spec in COLUMN_SPECS:
        col = spec["name"]
        pa_type = spec["pa_type"]
        if pa.types.is_list(pa_type):
            filled = sum(1 for r in json_rows if isinstance(r[col], list) and len(r[col]) > 0)
        else:
            filled = sum(1 for r in json_rows if r[col] is not None and r[col] != "")
        sample_fill_rate = round(filled / n_sample, 4)

        example_val = None
        for r in json_rows:
            v = r[col]
            if isinstance(v, list):
                if len(v) > 0:
                    example_val = v
                    break
            elif v is not None and v != "":
                example_val = v
                break
        if example_val is None and json_rows:
            example_val = json_rows[0][col]

        columns_meta.append({
            "name": col,
            "cn_label": spec["cn_label"],
            "group": spec["group"],
            "tier": spec["tier"],
            "arrow_type": str(pa_type),
            "parquet_physical": parquet_physical_label(pa_type),
            "nullable": spec["nullable"],
            "partition_key": spec["partition_key"],
            "pg_source": spec["pg_source"],
            "enum_values": spec["enum_values"],
            "sample_fill_rate": sample_fill_rate,
            "live_fill_rate": live_rates.get(col, sample_fill_rate),
            "example_value": example_val,
            "description": spec["description"],
        })

    # Build sample_partitions grouped by (product_code, product_name, dt)
    part_counts: dict[tuple[str, str, str], int] = Counter()
    for r in json_rows:
        part_counts[(r["product_code"], r["product_name"], r["dt"])] += 1
    sample_partitions = [
        {
            "product_code": pcode,
            "product_name": pname,
            "dt": dt_val,
            "row_count": cnt,
            "path": f"subjective_views/product={pcode}/dt={dt_val}/part-000.parquet",
        }
        for (pcode, pname, dt_val), cnt in sorted(part_counts.items(), key=lambda kv: (-kv[1], kv[0][0], kv[0][2]))
    ]

    full_summary = {
        **dataset_summary,
        "sample_row_count": len(json_rows),
        "sample_parquet_url": "/parquet-spec/sample_subjective_views.parquet",
        "sample_parquet_bytes": parquet_bytes,
        "compression": "zstd",
        "column_count": len(COLUMN_SPECS),
    }

    delivery = {
        "ssh_alias": "agent_dev",
        "host_ip": "172.16.30.34",
        "recommended_remote_root": "/mnt/Data/fanghaizhou/cn-futures-views-extra",
        "partition_pattern": "subjective_views/product={product_code}/dt={YYYY-MM-DD}/part-000.parquet",
        "sync_method": "Zero-local-cache direct-to-agent_dev delivery: remote _manifest.json watermark + ephemeral NVMe TMPDIR build (RAII Drop cleanup) + rsync --delay-updates + manifest-last atomic publish",
        "directory_tree": [
            "/mnt/Data/fanghaizhou/cn-futures-views-extra/",
            "├── _manifest.json                              # 原子发布清单（含 schema、水位、各分区 sha256/行数）",
            "├── _catalog/",
            "│   ├── products.parquet                        # 规范品种字典表（product_code/product_name/sector/exchange/aliases）",
            "│   └── analysts.parquet                        # 规范分析师维表（analyst_id/canonical_name/id_tier/cert_z/cert_f/cert_s/institutions/report_count）",
            "├── subjective_views/",
            "│   ├── product=rb/",
            "│   │   ├── dt=2026-12-07/part-000.parquet      # 单品种单日 ZSTD Parquet（有序、可独立直读）",
            "│   │   └── dt=2026-12-08/part-000.parquet",
            "│   ├── product=cu/",
            "│   │   └── dt=2026-12-08/part-000.parquet",
            "│   ├── product=sc/",
            "│   │   └── dt=2026-12-08/part-000.parquet",
            "│   ├── ... (共 ~80 规范品种 + _macro_or_sector + _other，目录基数 < 90)",
            "│   └── product=_macro_or_sector/",
            "│       └── dt=2026-12-08/part-000.parquet",
            "└── product_daily_summary/                      # 可选伴生表：按品种+年份分区的日度量化共识因子",
            "    └── product=rb/",
            "        └── year=2026/part-000.parquet",
        ],
        "continuous_extraction_notes": [
            "远端水位真相源与脏分区感知：直接通过 ssh -o BatchMode=yes 读取 agent_dev:/mnt/Data/fanghaizhou/cn-futures-views-extra/_manifest.json 作为唯一发布水位真相源，结合 PostgreSQL 4 维水位与覆盖层分日指纹，精确锁定每日新增、历史重跑/投影替换、日期/机构修正及覆盖层回填影响的脏 dt 集合。",
            "零本地持久缓存（短生命周期 NVMe 临时构建）：不保留任何本地持久化 Parquet 缓存目录；每次运行仅在 NVMe TMPDIR（/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/tmp）创建唯一临时目录（全量重建按批流式 rsync 后即删本批临时文件），推送完成后由 Rust RAII Drop 自动彻底清除，退出后本地 0 字节残留。",
            "历史重跑与远端空分区清理：当某历史 PDF 被重新归类或投影移除观点导致某 (product, dt) 行数归零时，导出器经令牌校验后直接通过 SSH 精准删除 agent_dev 上的陈旧分区目录，同时在远端 _manifest.json 中记录 deleted_partitions 墓碑日志。",
            "Manifest-Last 原子发布：先通过 rsync -avz --delay-updates --partial 将所有新增/变更的 part-000.parquet 与 _catalog/{products,analysts}.parquet 直推至 agent_dev:/mnt/Data/fanghaizhou/cn-futures-views-extra/，全部完成后最后将 _manifest.json 传至 _manifest.json.tmp 并远端单步 mv -f 原子覆盖，消费端按 _manifest.json 水位读取即可获得全局一致快照。",
            "零停机、远端直检与权限隔离：导出器以 REPEATABLE READ, READ ONLY 只读事务连接本地 PG16（port 5435），不写源表；agent_dev 走已有免密 SSH（BatchMode=yes）+ LAN rsync，verify 子命令直接经 SSH 在 agent_dev 校验清单、字节数、0 残留 .tmp/孤儿文件、sha256sum 及 PAR1 魔数。",
        ],
        "query_snippets": [
            {
                "title": "DuckDB SQL（分析师个人维度 + 本人/转述隔离）",
                "lang": "sql",
                "code": (
                    "SELECT v.product_name, v.dt, v.effective_trading_day, v.institution,\n"
                    "       v.analyst_id, v.analyst_name, v.analyst_cardinality, v.analyst_id_tier,\n"
                    "       v.analyst_credit_source, v.stance_type, v.price_implication,\n"
                    "       v.conviction, v.view_score, v.statement\n"
                    "FROM read_parquet(\n"
                    "  '/mnt/Data/fanghaizhou/cn-futures-views-extra/subjective_views/product=*/dt=*/part-*.parquet',\n"
                    "  hive_partitioning = true\n"
                    ") v\n"
                    "WHERE v.product IN ('rb', 'cu', 'sc')\n"
                    "  AND v.dt BETWEEN '2026-10-01' AND '2026-12-08'\n"
                    "  AND v.attribution_kind = 'author'\n"
                    "  AND v.analyst_id IS NOT NULL\n"
                    "  AND v.view_role = 'final_conclusion'\n"
                    "  AND v.condition_text IS NULL\n"
                    "  AND v.is_option_order = false\n"
                    "  AND v.view_score IS NOT NULL\n"
                    "ORDER BY v.dt DESC, v.product_code, v.analyst_id;"
                ),
            },
            {
                "title": "Python (PyArrow Dataset / Pandas)",
                "lang": "python",
                "code": (
                    "import pyarrow.dataset as ds\n\n"
                    "root = '/mnt/Data/fanghaizhou/cn-futures-views-extra/subjective_views'\n"
                    "dataset = ds.dataset(root, format='parquet', partitioning='hive')\n"
                    "table = dataset.to_table(\n"
                    "    columns=['product_code', 'dt', 'effective_trading_day', 'institution',\n"
                    "             'analyst_id', 'analyst_name', 'analyst_cardinality', 'analyst_id_tier',\n"
                    "             'attribution_kind', 'cited_source_name', 'view_role',\n"
                    "             'price_implication', 'view_score', 'condition_text', 'is_option_order'],\n"
                    "    filter=(ds.field('product') == 'rb') & (ds.field('dt') >= '2026-10-01')\n"
                    ")\n"
                    "df = table.to_pandas()\n"
                    "signals = df[\n"
                    "    (df['attribution_kind'] == 'author') & df['analyst_id'].notna()\n"
                    "    & (df['view_role'] == 'final_conclusion')\n"
                    "    & df['condition_text'].isna() & (~df['is_option_order']) & df['view_score'].notna()\n"
                    "]"
                ),
            },
            {
                "title": "Polars Lazy Scan（按分析师×品种聚合）",
                "lang": "python",
                "code": (
                    "import polars as pl\n\n"
                    "lf = pl.scan_parquet(\n"
                    "    '/mnt/Data/fanghaizhou/cn-futures-views-extra/subjective_views/product=*/dt=*/part-*.parquet',\n"
                    "    hive_partitioning=True,\n"
                    ")\n"
                    "by_analyst = (\n"
                    "    lf.filter(\n"
                    "        (pl.col('attribution_kind') == 'author')\n"
                    "        & pl.col('analyst_id').is_not_null()\n"
                    "        & (pl.col('view_role') == 'final_conclusion')\n"
                    "        & pl.col('condition_text').is_null()\n"
                    "        & (~pl.col('is_option_order'))\n"
                    "        & pl.col('view_score').is_not_null()\n"
                    "        & (pl.col('dt') >= '2026-01-01')\n"
                    "    )\n"
                    "      .group_by(['product_code', 'analyst_id', 'analyst_name'])\n"
                    "      .agg([\n"
                    "          pl.len().alias('n_signals'),\n"
                    "          pl.col('view_score').mean().alias('mean_score'),\n"
                    "          pl.col('effective_trading_day').n_unique().alias('active_days'),\n"
                    "      ])\n"
                    "      .sort('n_signals', descending=True)\n"
                    "      .collect()\n"
                    ")"
                ),
            },
        ],
    }

    design_decisions = [
        {
            "title": "按规范 ASCII 品种码 + 业务日期二级分区（product={code}/dt={YYYY-MM-DD}）",
            "recommendation": "使用 80 个规范品种小写代码（rb/cu/sc/...）+ 2 个兜底桶（_macro_or_sector/_other），严禁直接用原始 3,620 个噪声中文字符串做目录名。",
            "rationale": "原始 target_product 存在 3,620 种写法（沪铜/PX/焦煤/焦炭等），直接建目录会产生海量小文件且跨平台编码不友好；上游统一归一化至 <90 个 ASCII 目录并用 subject_chain_node 保留中间品/上下文节点，既保证零数据丢弃又使按品种+日期裁剪开销最小。",
        },
        {
            "title": "复合品种与跨品种套利拆腿（One-Row-Per-Product-View 粒度）",
            "recommendation": "单行粒度按品种视图展开（One-Row-Per-Product-View），复合品种（如焦煤/焦炭）与跨品种套利（如多不锈钢空镍）按腿落入对应品种分区，通过 product_routing_kind 显式标注。",
            "rationale": "消费端按单品种目录扫描（如 product=ss/ 或 product=ni/）即可拿到完整关联观点而不遗漏套利腿，同时通过 product_routing_kind 与 long_leg/short_leg 清晰识别拆腿来源。",
        },
        {
            "title": "跨时间稳定分析师个人 ID 与本人判断/转述严格隔离（Append-Only 7 列 + _catalog/analysts.parquet）",
            "recommendation": "保持既有 product={code}/dt={YYYY-MM-DD} 分区与前 41 列不动，末尾向后兼容追加 7 个可空归属列并新增伴生维表 _catalog/analysts.parquet；优先由中期协 Z/F 或中证协 S 证书全局锚定个人 ID（跳槽不变），无证按机构+姓名隔离，合著取第一作者并在 analyst_ids 保留 1–5 人完整列表；cited_source/unknown 行全部 6 个分析师列强制 NULL。",
            "rationale": "全量 332.5 万导出观点中，320.1 万条本人自研观点（author）的个人分析师覆盖率达 88.20%（其中 86.69% 为证书锚定 cert_global），另有 9.12% 为团队编号（不是个人），12.4 万条转述与来源未明行 0 泄露，支持直接按个人统计品种专长与历史命中率。",
        },
        {
            "title": "上游强制执行准入门控、覆盖层融合与风控暂挂，表结构规范为 49 列",
            "recommendation": "导出阶段在上游仅过滤最新活跃且已准入观点（verified / code_validated），并统一内化价格含义纠偏、首页日期锚定周期覆盖、价格证据风控暂挂与分析师实名归并计算最终生效字段；表内仅保留 core（24 列）与 standard（24 列）两层纯消费字段，零内部治理/血缘列。",
            "rationale": "剔除所有内部定位、原始对照、中间覆盖标志、未归一化证书串与系统治理列，同时补齐跨时间稳定的分析师个人标识与转述来源隔离列，下游直接拿到干净、规范、生效的消费宽表。",
        },
        {
            "title": "严格分离物理指标方向与最终生效价格方向",
            "recommendation": "保持 metric_direction（基本面物理方向）与 price_implication（生效价格多空含义）、price_direction 严格分离，配合 view_score、view_role、attribution_kind、condition_text 与 is_option_order，刻意剔除混杂旧字段 direction。",
            "rationale": "上游在导出阶段已叠加证据绑定纠偏与价格证据风控暂挂（触发单腿期权、争议引证或非价格主题暂挂时自动置 price_implication='unknown' 且 view_score=NULL），下游无需重复拼接原始列与覆盖列。",
        },
        {
            "title": "时间列收敛为 dt + effective_trading_day，上游统一消除回测前视偏差",
            "recommendation": "time_pit 分组仅保留业务发布日期分区键 dt（YYYY-MM-DD / _unknown）与按 20:55 Asia/Shanghai 夜盘截断计算的 PIT 生效交易日 effective_trading_day（date32）共 2 列。",
            "rationale": "上游在导出阶段已综合 source_available_at、pdf_created_at、first_seen_at 与 doc_report_date 等多维时间戳完成确定性 PIT 对齐，有效规避 12.4% 目录日期偏差与 36.1% 封面日期缺失问题；下游可直接用 effective_trading_day 对齐日频收益。",
        },
        {
            "title": "持续抽取场景下的零本地缓存直推 + Manifest-Last 原子发布",
            "recommendation": "以远端 agent_dev:/mnt/Data/fanghaizhou/cn-futures-views-extra/_manifest.json 为唯一水位真相源，仅在本地 NVMe TMPDIR 短生命周期临时构建脏分区并经 rsync --delay-updates --partial 直推至 agent_dev，最后远端原子切换 _manifest.json 并由 RAII Drop 自动清空本地临时目录。",
            "rationale": "无需在本机额外维护一份数万分区的持久化 Parquet 副本；按脏分区精确重写配合流式分批推送与 manifest-last 原子切换，既实现零本地持久缓存、避免全量重传，又保证远端读端始终看到全局一致快照。",
        },
    ]

    return {
        "dataset_name": DATASET_NAME,
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "dataset_summary": full_summary,
        "delivery": delivery,
        "column_groups": COLUMN_GROUPS,
        "columns": columns_meta,
        "sample_partitions": sample_partitions,
        "sample_rows": json_rows,
        "design_decisions": design_decisions,
    }


def main() -> None:
    os.environ.setdefault(
        "PGSERVICEFILE",
        str(ROOT / "postgresql" / "pg_service.conf"),
    )
    os.environ.setdefault("PGSERVICE", "ima_reports")

    with psycopg.connect(row_factory=dict_row, options="-c default_transaction_read_only=on") as conn:
        dataset_summary, live_rates = fetch_dataset_summary_and_live_rates(conn)
        sample_rows = fetch_diverse_sample_rows(conn)

    if not sample_rows:
        raise RuntimeError("No sample rows fetched from PostgreSQL.")

    parquet_bytes = write_parquet_artifact(sample_rows, PARQUET_OUT)
    validate_parquet_roundtrip(PARQUET_OUT, len(sample_rows))

    payload = build_preview_payload(dataset_summary, live_rates, sample_rows, parquet_bytes)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    tmp_json = PREVIEW_OUT.with_suffix(".json.tmp")
    tmp_json.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp_json, PREVIEW_OUT)

    # Sanity check: ensure no secrets/signed URLs/credentials leaked into preview.json
    text_blob = PREVIEW_OUT.read_text(encoding="utf-8")
    for forbidden in ("X-Amz-Signature", "q-sign-algorithm", "Authorization:", "Bearer ", "PRIVATE KEY"):
        assert forbidden not in text_blob, f"Forbidden token detected in preview.json: {forbidden}"

    products_covered = sorted({r["product_code"] for r in sample_rows})
    stances_covered = Counter(r["stance_type"] for r in sample_rows)
    tiers_covered = Counter(spec["tier"] for spec in COLUMN_SPECS)
    print(f"OK: wrote {PARQUET_OUT} ({parquet_bytes:,} bytes, {len(sample_rows)} rows, {len(COLUMN_SPECS)} cols, {len(COLUMN_GROUPS)} groups, ZSTD)")
    print(f"OK: wrote {PREVIEW_OUT} ({PREVIEW_OUT.stat().st_size:,} bytes)")
    print(f"Tiers: {dict(tiers_covered)}")
    print(f"Products ({len(products_covered)}): {products_covered}")
    print(f"Stances: {dict(stances_covered)}")
    print(f"Special flags: option_order={sum(r['is_option_order'] for r in sample_rows)}, "
          f"cited={sum(r['attribution_kind'] == 'cited_source' for r in sample_rows)}, "
          f"spread={sum(r['product_routing_kind'] in ('spread_long', 'spread_short') for r in sample_rows)}, "
          f"compound={sum(r['product_routing_kind'] == 'compound_split' for r in sample_rows)}, "
          f"chain={sum(r['product_routing_kind'] == 'chain_parent' for r in sample_rows)}")


if __name__ == "__main__":
    main()
