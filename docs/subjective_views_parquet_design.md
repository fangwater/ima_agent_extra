# `cn-futures-views-extra` 商品期货研报主观观点 Parquet 导出规范（`subjective_views`）

> **适用范围**：数据集 `cn-futures-views-extra`（上游源库为本地 PostgreSQL 16 `ima_reports` 持续抽取链路）面向下游量化研究、因子回测与大宗商品分析环境的标准化 **品种 + 日期二级分区 Parquet 数据湖**，目标交付节点为内网机器 `ssh agent_dev`（`172.16.30.34`），远端根目录 `/mnt/Data/fanghaizhou/cn-futures-views-extra/`。
>
> **状态**：设计规范与实采验证样板已就绪（实时 Web 可视化预览见 `http://172.16.30.38:8790/parquet`，样板文件由 `scripts/build_parquet_spec_preview.py` 从实库只读构建并通过 PyArrow 校验）。

---

## 1. 设计目标与核心边界

1. **严格限定已准入的主观观点轨道**：只导出 `ima_reports.digest_v2_views`（`kind IN ('forecast', 'viewpoint')`），与客观数值事实（`digest_v2_facts`）保持物理分离；导出阶段在上游强制执行双门控：仅关联 `digest_v2_latest_runs` 指向的**当前唯一活跃抽取运行**（杜绝 16.3 万余条历史重跑记录），且仅导出**已准入有效池**（`review_status IN ('verified', 'code_validated')`，剔除未通过校验的待修复/驳回行）。
2. **品种 + 日期高效裁剪**：采用 Hive 风格二级分区 `product={product_code}/dt={YYYY-MM-DD}/part-000.parquet`，通过规范化 ASCII 品种码将原始 3,620 种噪声品种写法收敛至 **< 90 个目录**，兼顾零数据丢弃、跨平台编码安全与 DuckDB/PyArrow/Polars 毫秒级分区裁剪。
3. **语义边界零丢失、零篡改**：
   - 严格区分**机构/分析师自研观点**（`attribution_kind='author'`，权重 `1.0`）与**第三方转述/引用**（`cited_source`，权重 `0.3`）：所有 `author` 观点在现有分区内直接关联跨时间稳定的个人分析师标识（`analyst_id` / `analyst_ids`，优先由中期协 Z/F 或中证协 S 证书锚定，跳槽不变）；`cited_source` 与 `unknown` 行的全部 6 个分析师归属列强制为 `NULL`，第三方来源名称单独输出至 `cited_source_name`，杜绝将转述观点计入写稿分析师个人历史命中率。
   - 严格区分**基本面物理方向**（`metric_direction`，如去库/累库）与**价格多空含义**（`price_implication`）：上游导出阶段统一应用确定性价格含义纠偏与价格证据风控暂挂，产出最终生效的 `price_implication` 与 `view_score`，消费表不再冗余暴露原始/中间覆盖列；同时刻意剔除历史混杂列 `direction` 以防误用。
   - 完整保留 `is_option_order`（单腿期权指令隔离）与 `subject_chain_node`（上游中间品与境外/加工材上下文节点识别），上游已将 PDF 首页日期锚定周期覆盖层内化至 `horizon_group` / `time_reference_role` / `time_granularity`；系统内部审核状态、版面坐标与运行血缘列不再暴露至消费表，全部由上游在导出阶段执行准入与风控暂挂。
   - 上游综合多维 Point-in-Time（PIT）时间戳并按 `20:55 Asia/Shanghai` 夜盘截断确定性推导业务发布日期 `dt` 与无前视偏差生效交易日 `effective_trading_day`，下游无需重复处理中间原始时间戳。
4. **持续抽取零本地缓存直推与原子可见性**：直接以远端 `agent_dev:/mnt/Data/fanghaizhou/cn-futures-views-extra/_manifest.json` 为唯一水位真相源，结合数据库 `digest_v2_product_day_summary` / `digest_v2_latest_runs` / 覆盖层水位定位受影响的脏 `dt` 分区；仅在本地 NVMe 临时目录（`TMPDIR`）短生命周期构建并经 `rsync --delay-updates --partial` 直推至 `agent_dev`，最后单步切换远端 `_manifest.json` 实现全局原子发布，运行结束由 RAII `Drop` 自动清空临时目录，**零持久本地 Parquet 缓存**。

---

## 2. 分区策略与目录布局

### 2.1 远端推荐目录树（`ssh agent_dev`）

经实测，`agent_dev`（`172.16.30.34`，hostname `elf4-powerleader-30-34`）免密 SSH 与 `/usr/bin/rsync` 均已就绪，28T RAID 挂载点 `/mnt/Data` 剩余 **3.6 TB** 且已有可写目录 `/mnt/Data/fanghaizhou`。**远端目标根目录**（已确认）：`/mnt/Data/fanghaizhou/cn-futures-views-extra/`。

```text
/mnt/Data/fanghaizhou/cn-futures-views-extra/
├── _manifest.json                              # 原子发布清单（schema、水位、全量分区索引、deleted_partitions）
├── _catalog/
│   ├── products.parquet                        # 规范品种主数据表（product_code/product_name/sector/exchange/aliases）
│   └── analysts.parquet                        # 规范分析师维表（analyst_id/canonical_name/id_tier/cert_z/cert_f/cert_s/institutions/report_count）
├── subjective_views/
│   ├── product=rb/
│   │   ├── dt=2026-12-07/part-000.parquet      # 单品种单日 ZSTD Parquet（按固定顺序排序，文件内含 product_code 与 dt）
│   │   └── dt=2026-12-08/part-000.parquet
│   ├── product=cu/
│   │   └── dt=2026-12-08/part-000.parquet
│   ├── product=sc/
│   │   └── dt=2026-12-08/part-000.parquet
│   ├── ... (80 个规范品种 + _macro_or_sector + _other)
│   ├── product=_macro_or_sector/
│   │   └── dt=2026-12-08/part-000.parquet
│   └── product=_other/
│       └── dt=_unknown/part-000.parquet        # 仅在存在无日期报告观点时生成
└── product_daily_summary/                      # 可选伴生汇总表（按品种+年份分区的日度量化共识因子）
    ├── product=rb/
    │   ├── year=2025/part-000.parquet
    │   └── year=2026/part-000.parquet
    └── ...
```

### 2.2 业务日期分区键 `dt` 与 PIT 生效交易日规则

- **业务发布日期 `dt` 判定优先级**：`dt = COALESCE(valid_iso(identities.publish_date), latest_runs.report_date::text, '_unknown')`。
  - 其中 `identities.publish_date` 在上游按 `doc_report_date`（封面印刷日）→ `pdf_created_date`（PDF 创建日）→ `filename_date`（归档文件名日）确定性生成。
  - **为什么不直接用 `latest_runs.report_date`？** 实库统计两者在 **33,138 篇研报（12.4%）** 上存在差异，`publish_date` 更贴近研报真实发布日。
  - **PIT 生效交易日 `effective_trading_day`**：上游导出器综合 `source_available_at`（慧博等上游可得时间，最高优先级）、`pdf_created_at`、`first_seen_at` 与 `doc_report_date`，按国内商品期货夜盘 `20:55 Asia/Shanghai` 截断确定性计算最早无前视偏差可用交易日。上述 7 个原始/中间时间字段仅在上游计算阶段使用，不再冗余导出至 Parquet，以保持消费表精简。
  - **`'未知日期'` 兜底**：`digest_v2_report_identities.publish_date` 为 `TEXT` 且实库含 1 篇 `'未知日期'` 报告（当前 0 观点）。若未来出现无合法日期的观点，统一落入 `dt=_unknown`，同时 `effective_trading_day` 置为 `NULL`——绝不使用 `1970-01-01` 等伪造日期污染时间序列范围查询。
- **单文件自包含**：每个 `part-000.parquet` 内部亦物化存储 `product_code`（`string`）与 `dt`（`string`），使单文件直读（`pd.read_parquet("part-000.parquet")`）无需额外解析目录路径；DuckDB/PyArrow/Polars 启用 `hive_partitioning=true` 时，可通过目录键 `product` / `dt` 完成零扫描分区裁剪。

### 2.3 ASCII 品种分区码（`product_code`）与多品种路由拆腿规则

1. **目录名严禁出现中文或斜杠 `/`**：
   - **单一期货品种**：采用国内主力期货小写代码（如 `螺纹钢→rb`、`热轧卷板→hc`、`铁矿石→i`、`焦煤→jm`、`焦炭→j`、`铜→cu`、`铝→al`、`氧化铝→ao`、`碳酸锂→lc`、`工业硅→si`、`黄金→au`、`原油→sc`、`甲醇→ma`、`PTA→ta`、`豆粕→m`、`生猪→lh`、`集运指数（欧线）→ec`、`沪深300股指→if` 等）。完整 80 个规范品种映射由 `_catalog/products.parquet` 与 `scripts/build_parquet_spec_preview.py` 维护。
   - **多合约聚合/现货规范品种**：采用显式 ASCII 下划线标识（`钢材→steel_agg`、`废钢→scrap`、`大豆→soybean_agg`、`小麦→wheat_agg`、`铂钯→pt_pd_agg`、`股指期货→index_agg`、`国债期货→bond_agg`、`金融期货→fin_agg`）。
   - **非单品种兜底桶**：宏观/板块级观点（`macro_or_sector`、`油脂`、`贵金属`、`有色金属`、`聚酯` 等）落入 `product=_macro_or_sector`；未入库小众/境外/相邻品种（如 `天然气`、`碳配额`、`电力`、`美元指数`）落入 `product=_other`。两类桶均标记 `product_routing_kind='context_bucket'`，量化回测按 `product_code` 过滤即可排除。
2. **多品种综合研报按“观点级”而非“研报级”路由**：
   - 实库 47.6% 的观点来自研报级品种数组为空（`products = {}`）的跨品种晨报/日报，11.9% 的观点讨论标的未出现在研报标题分类中。因此每条观点严格按其自身 `COALESCE(usage_v1.product, target_product)` 路由至对应品种分区，绝不按研报级分类笛卡尔积复制；粗粒度的研报标题分类列 `report_products` 亦不导出至 Parquet。
3. **行粒度与拆腿规则（One-Row-Per-Product-View）**：
   - 导出前已在数据库层过滤至最新活跃抽取版本并完成品种腿展开；内部流水线主键与文件定位列（原 `identity` 组 5 列：`view_uid`、`run_id`、`item_id`、`pdf_sha256`、`page_number`）刻意省略，确保消费表简洁无内部实现耦合。
   - `direct`：单一规范品种直接落入对应 `product={code}`。
   - `compound_split`：复合品种（如 `焦煤/焦炭`、`双焦`、`玻璃/纯碱`、`双粕`）拆分为各规范品种 leg 行（如分别落入 `product=jm` 与 `product=j`）。
   - `spread_long` / `spread_short`：跨品种套利（`strategy_action='spread'` 且 `long_leg` 与 `short_leg` 解析为两个不同规范品种，如“多不锈钢、空镍”）拆为 2 行分别落入 `product=ss`（生效 `price_implication='bullish'`）与 `product=ni`（生效 `price_implication='bearish'`），并保留 `long_leg`、`short_leg`。同品种跨期套利（如 `玉米1-5正套`）不拆行，标记 `calendar_spread`。
   - `chain_parent`：产业链中间品（如 `PX→ta`、`铝土矿→ao`、`锂辉石→lc`、`钢坯→rb`、`丁二烯→br`）归入母期货品种分区，记录 `subject_chain_node`，且 `view_role` 强制为 `fundamental_driver`（不冒充期货单边价格结论）。
   - **上下文节点与单腿期权隔离**：铜产业链/境外节点（如 `伦铜`、`铜精矿`、`再生铜杆`）保留在母品种分区（如 `product=cu`）并通过 `subject_chain_node` 显式标识，方便研究员按品种检索并与国内期货合约区分；单腿期权指令（`is_option_order=true`）保留在母品种下，同时上游 `price-read-evidence-hold-v2` 强制将其 `price_implication` 置为 `unknown`、`view_score` 置为 `NULL`，防止污染期货单边投票。

### 2.4 可选伴生表：`product_daily_summary/v1`

- 面向日频量化因子快速加载，建议同步导出 `product_daily_summary/v1/product={product_code}/year={YYYY}/part-000.parquet`（对应 PG `digest_v2_product_day_summary`，约 51,104 个 `(product, dt)` 桶，按年合并避免产生 5 万个极小文件）。
- 包含 `status_scope`（`all`/`verified`）、`conclusion_score`、`conclusion_score_shrunk`、`rating_mean`、`breadth`、`agreement`、`driver_balance_score`、`n_institutions_effective`、`n_actionable`、`n_upgrades`、`n_downgrades`、`turning_signal`、`source_available_at_max`、`effective_trading_day_max` 等 36+ 日度聚合指标。

---

## 3. `subjective_views` 完整列格式规范（49 列 / 7 大语义分组）

> 下表列名、PyArrow 类型（`str(field.type)`）与可空性同 `rust/cn-futures-views-exporter/src/schema.rs`、`scripts/build_parquet_spec_preview.py` 及 `frontend-v2/public/parquet-spec/preview.json` 保持 **1:1 严格一致**。
>
> **向后兼容原则**：核心 41 列顺序（索引 `0..40`）保持不变，末尾追加 7 个可空分析师/转述归属列（索引 `41..47`：`analyst_id`、`analyst_name`、`analyst_ids`、`analyst_cardinality`、`analyst_id_tier`、`analyst_credit_source`、`cited_source_name`），再追加 1 个推断列（索引 `48`：`analyst_id_inferred`），并同步发布伴生维表 `_catalog/analysts.parquet`。
>
> **层级定义（`tier`）**：纯消费双层结构——`core`（量化/研究高频核心列，24 列）、`standard`（研究扩展与细粒度业务列，25 列）；所有系统内部治理/血缘/覆盖标志列均已移至上游内化，**零 `governance` 列**。
>
> **上游导出准入门控**：导出器在 PostgreSQL 侧强制仅导出**最新活跃运行且已准入有效池**（`review_status IN ('verified', 'code_validated')`）的主观观点，并在上游统一应用确定性价格含义纠偏、首页日期锚定周期覆盖、价格证据风控暂挂（触发暂挂时生效 `price_implication='unknown'`、`view_score=NULL`）与确定性分析师实名归并，使下游直接消费干净、生效的结构化字段。
>
> **刻意省略说明（相比原始 74 列精简后仅保留消费必需列）**：
> - **内部流水线主键与定位列（5 列）**：`view_uid`、`run_id`、`item_id`、`pdf_sha256`、`page_number` 属上游流水线内部定位信息，导出前已完成最新版本筛选与拆腿展开。
> - **研报粗标签与未归一化原始标的（2 列）**：`report_products`（研报标题级数组，近半数为综合晨报空数组）与 `target_product_raw`（未归一化原始字符串，已归一化为 `product_code`/`product_name` 并通过 `subject_chain_node` 保留中间品/上下文节点）。
> - **上游原始/中间时间列（7 列）**：`publish_date`、`publish_date_source`、`report_date`、`doc_report_date`、`pdf_created_at`、`source_available_at`、`first_seen_at` 均在上游用于确定性推导 `dt` 与 `20:55 Asia/Shanghai` 截断的 `effective_trading_day`，消费表仅保留最终收敛的 2 列。
> - **立场与周期原始对照/内部覆盖标志列（4 列）**：`price_implication_raw`、`derived_implication_v1`、`horizon_bucket_raw`、`is_horizon_v4_override` 已在上游内化为最终生效的 `price_implication`、`view_score` 与 `horizon_group`，避免消费端误用未纠偏原始值。
> - **原始未归一化证书串**：原始 `analyst_cert` 存在 8/9 位 F 码混用、Z 码 OCR 单字错别与多人串联串等问题，改为在上游经 `analyst-identity-v1` 确定性归并后输出稳定 `analyst_id` / `analyst_ids`，原始证书号明细统一沉淀至伴生维表 `_catalog/analysts.parquet`。
> - **系统内部治理、坐标与运行血缘列（11 列）**：`evidence_source_kind`、`evidence_bboxes_json`、`review_status`、`is_admitted`、`is_context_only`、`price_evidence_status`、`is_actionable_signal`、`diagnostics`、`runner_version`、`model`、`run_updated_at`；由上游导出门控与风控逻辑内化吸收，`evidence` 分组仅保留 `statement` 与 `quote` 2 列。
> - **历史混杂与冗余列**：原始表中的 `direction`、`template_statement` 与 `review_reason` 均不进入 `v1` 导出列。

### 3.1 品种与归属范围（`commodity`，8 列）

| 列名 | 中文名 | 层级 | PyArrow 类型 | 可空 | PG / 规则来源 | 枚举/域与消费说明 |
|---|---|---|---|---|---|---|
| `product_code` | 品种分区代码 | `core` | `string` | `NOT NULL` | `PRODUCT_CATALOG[resolved].code` | **分区键**（`product=`）；ASCII 小写码如 `rb`/`cu`/`sc`/`_macro_or_sector`/`_other` |
| `product_name` | 规范品种中文名 | `core` | `string` | `NOT NULL` | `resolve_view_product()` | 80 个活跃规范品种 + `宏观或板块`/`其他` |
| `sector` | 所属商品板块 | `core` | `string` | `NOT NULL` | `PRODUCT_CATALOG.sector` | `黑色`/`化工`/`有色`/`新能源`/`贵金属`/`能化`/`农产品`/`航运`/`股指`/`金融`/`宏观综合`/`其他` |
| `exchange` | 主交易交易所 | `standard` | `string` | `NULL` | `PRODUCT_CATALOG.exchange` | `SHFE`/`DCE`/`CZCE`/`INE`/`GFEX`/`CFFEX`/`SPOT`；兜底桶为 `NULL` |
| `subject` | 观点讨论主体 | `core` | `string` | `NOT NULL` | `digest_v2_views.subject` | 具体分析对象（如 `螺纹钢期价`、`01合约`、`铜精矿加工费`） |
| `contract` | 明确期货合约 | `standard` | `string` | `NULL` | `digest_v2_views.contract` | 单一合约代码（如 `AO2609`、`rb2701`）；套利/泛指为 `NULL` |
| `product_routing_kind` | 品种路由拆腿方式 | `standard` | `string` | `NOT NULL` | 确定性路由引擎 | `direct` \| `compound_split` \| `spread_long` \| `spread_short` \| `calendar_spread` \| `chain_parent` \| `context_bucket` |
| `subject_chain_node` | 产业链/上下文子节点 | `standard` | `string` | `NULL` | `INTERMEDIATE_TO_PARENT` / `usage_v1.product` | 归并入母品种的中间品或上下文节点（如 `PX`、`伦铜`、`铜矿`） |

### 3.2 时间与 PIT 基准（`time_pit`，2 列）

| 列名 | 中文名 | 层级 | PyArrow 类型 | 可空 | PG / 规则来源 | 枚举/域与消费说明 |
|---|---|---|---|---|---|---|
| `dt` | 业务日期分区键 | `core` | `string` | `NOT NULL` | 上游研报发布日期推导（`YYYY-MM-DD` / `_unknown`） | **分区键**（`dt=`）；上游按封面印刷日 → PDF 创建日 → 目录日期确定性生成 |
| `effective_trading_day` | PIT 生效交易日 | `core` | `date32[day]` | `NULL` | `compute_effective_trading_day()`（上游多维 PIT 时间戳 + `20:55 Asia/Shanghai` 截断） | 按国内期货夜盘 `20:55 Asia/Shanghai` 截断的最早无前视偏差可用交易日 |

### 3.3 主观立场与方向语义（`stance`，12 列）

| 列名 | 中文名 | 层级 | PyArrow 类型 | 可空 | PG / 规则来源 | 枚举/域与消费说明 |
|---|---|---|---|---|---|---|
| `kind` | 抽取轨道类型 | `standard` | `string` | `NOT NULL` | `digest_v2_views.kind` | `viewpoint` \| `forecast` |
| `stance_type` | 观点立场分类 | `core` | `string` | `NOT NULL` | `digest_v2_views.stance_type` | `price_outlook` \| `trading_strategy` \| `fundamental_driver` \| `risk_watch` |
| `topic_slot` | 分析维度槽位 | `core` | `string` | `NOT NULL` | `digest_v2_views.topic_slot` | `price` \| `supply` \| `demand` \| `inventory` \| `cost_profit` \| `basis_spread` \| `policy` \| `risk` \| `other` |
| `assertion_role` | 论述语用角色 | `standard` | `string` | `NOT NULL` | `digest_v2_views.assertion_role` | `forecast_or_view` \| `monitoring` \| `risk_factor` \| `unknown` |
| `view_role` | 量化分析角色 | `core` | `string` | `NOT NULL` | `compute_view_role()` | `final_conclusion` \| `fundamental_driver` \| `risk_watch` \| `technical_level` \| `historical_recap` |
| `metric_direction` | 基本面指标方向 | `standard` | `string` | `NOT NULL` | `digest_v2_views.metric_direction` | `tight_or_draw` \| `loose_or_build` \| `up` \| `down` \| `flat` \| `range` \| `unknown`（严格分离物理指标与价格方向） |
| `price_implication` | 生效价格多空含义 | `core` | `string` | `NOT NULL` | `effective view_implication()` + 拆腿 + 风控暂挂 | `bullish` \| `bearish` \| `neutral` \| `range` \| `two_sided` \| `unknown`（上游已叠加纠偏与暂挂） |
| `price_direction` | 显式价格走势方向 | `standard` | `string` | `NULL` | `digest_v2_views.price_direction` | `up` \| `down` \| `flat` \| `range` \| `unknown`；非 `price` 槽受护栏约束常为 `NULL` |
| `price_level` | 估值/价格水位判断 | `standard` | `string` | `NOT NULL` | `digest_v2_views.price_level` | `high` \| `low` \| `middle` \| `unknown` |
| `conviction` | 生效观点确信度 | `core` | `string` | `NOT NULL` | `COALESCE(usage_v1.conviction, views.conviction)` | `strong` \| `moderate` \| `hedged` \| `unknown` |
| `view_score` | 确定性量化立场分 | `core` | `float` | `NULL` | `compute_view_score()` | `[-2.0, +2.0]`（`strong`/明确多空 `±2`、`moderate` `±1`、`hedged` `±0.5`、中性震荡 `0.0`、暂挂/未知 `NULL`） |
| `driver_tags` | 核心驱动标签列表 | `core` | `list<element: string>` | `NOT NULL` | `digest_v2_views.driver_tags` | ≤3 个中文短标签（如 `["成本支撑", "高库存"]`） |

> **刻意省略说明**：原始表中的 `direction` 列因早期混杂物理方向与价格方向，已由 `metric_direction` + `price_direction` + `price_implication` 完整替代；`template_statement` 与 `statement` 高度重复、`review_reason` 属内部校验长文本，连同第 3 节开头列出的 33 个已裁剪列均不进入 `v1` 导出列以保持下游消费清晰简洁。

### 3.4 交易策略与点位（`strategy`，7 列）

| 列名 | 中文名 | 层级 | PyArrow 类型 | 可空 | PG / 规则来源 | 枚举/域与消费说明 |
|---|---|---|---|---|---|---|
| `strategy_action` | 生效交易操作建议 | `core` | `string` | `NOT NULL` | `COALESCE(usage_v1.strategy_action, views.strategy_action)` | `long` \| `short` \| `reduce` \| `hold` \| `wait_and_see` \| `range_trade` \| `spread` \| `none` |
| `entry_zone` | 建议入场区间 | `standard` | `string` | `NULL` | `digest_v2_views.entry_zone` | 明确入场原话区间（禁填普通震荡带） |
| `stop_loss` | 建议止损位 | `standard` | `string` | `NULL` | `digest_v2_views.stop_loss` | 明确止损点位原话 |
| `target_zone` | 建议目标/止盈区间 | `standard` | `string` | `NULL` | `digest_v2_views.target_zone` | 明确止盈/目标原话区间 |
| `long_leg` | 套利多头腿 | `standard` | `string` | `NULL` | `digest_v2_views.long_leg` | 套利多头合约/品种原话 |
| `short_leg` | 套利空头腿 | `standard` | `string` | `NULL` | `digest_v2_views.short_leg` | 套利空头合约/品种原话 |
| `is_option_order` | 单腿期权指令标记 | `core` | `bool` | `NOT NULL` | `(digest_v2_views.evidence ? 'option_order')` | `true` 表示单腿期权策略，上游风控已置 `price_implication='unknown'`、`view_score=NULL` |

### 3.5 周期与触发条件（`horizon`，7 列）

| 列名 | 中文名 | 层级 | PyArrow 类型 | 可空 | PG / 规则来源 | 枚举/域与消费说明 |
|---|---|---|---|---|---|---|
| `horizon_group` | 规范分析周期分组 | `core` | `string` | `NOT NULL` | `COALESCE(horizon_v4_overrides, horizon_v3)->>'horizon_group'` | `short_term` \| `medium_term` \| `long_term` \| `unspecified`（无日期锚定 `daily` 已降级） |
| `time_reference_role` | 时间措辞指向角色 | `standard` | `string` | `NOT NULL` | `horizon_info->>'time_reference_role'` | `outlook` \| `lookback` \| `unspecified` |
| `time_granularity` | 时间表达粒度 | `standard` | `string` | `NOT NULL` | `horizon_info->>'time_granularity'` | `day` \| `week` \| `month` \| `quarter` \| `unspecified` |
| `horizon_text` | 原文周期措辞 | `standard` | `string` | `NULL` | `digest_v2_views.horizon_text` | 原文时间词（如 `短期`、`本周`、`四季度`） |
| `horizon_start` | 明确周期起始日 | `standard` | `date32[day]` | `NULL` | `digest_v2_views.horizon_start` | 明确起止日期起始日（稀疏） |
| `horizon_end` | 明确周期截止日 | `standard` | `date32[day]` | `NULL` | `digest_v2_views.horizon_end` | 明确起止日期截止日（稀疏） |
| `condition_text` | 假设触发条件 | `core` | `string` | `NULL` | `digest_v2_views.condition_text` | 仅填假设前提（如 `若跌破前低`）；非空时不入无条件主信号 |

### 3.6 来源与机构/分析师归属（`attribution`，11 列：前 3 列位于原索引 `36..38`，后 8 列向后兼容追加于索引 `41..48`）

| 列名 | 中文名 | 层级 | PyArrow 类型 | 可空 | PG / 规则来源 | 枚举/域与消费说明 |
|---|---|---|---|---|---|---|
| `institution` | 规范发布机构 | `core` | `string` | `NULL` | `identities.institution` | 经别称归一化的持牌期货/券商机构名（覆盖率 >99.7%） |
| `attribution_kind` | 观点归属类型 | `core` | `string` | `NOT NULL` | `digest_v2_views.attribution_kind` | `author`（本人/本机构自研，权重 1.0） \| `cited_source`（第三方转述，权重 0.3） \| `unknown` |
| `report_title` | 源研报标题 | `standard` | `string` | `NULL` | `digest_v2_latest_runs.title` | 源研报目录标题（覆盖率 ~100%） |
| `analyst_id` | 主分析师稳定 ID | `core` | `string` | `NULL` | `analyst-identity-v1`（物理位于末尾索引 41） | 跨时间稳定个人 ID：`anl_z_<7位>`（中期协投资咨询证，跳槽不变）> `anl_f_<8位>`（从业证）> `anl_s_<13位>`（中证协）> `anl_in_<12hex>`（无证按机构+姓名隔离）；仅有团队署名时为 `anl_team_<12hex>`（机构+板块团队，不是个人）。合著取第一作者（`analyst_ids[0]`）；**`attribution_kind != 'author'` 时强制 `NULL`** |
| `analyst_name` | 主分析师规范姓名 | `core` | `string` | `NULL` | `analyst-identity-v1`（索引 42） | 与 `analyst_id` 一一对应的清洗后规范中文姓名；非 `author` 行强制 `NULL` |
| `analyst_ids` | 全部作者稳定 ID 列表 | `standard` | `list<element: string>` | `NULL` | `analyst-identity-v1`（索引 43） | 有序去重的 1–5 位作者稳定 ID 列表（首元素严格等于 `analyst_id`），支持等权拆分（`1 / analyst_cardinality`）；6 人以上编委名单或团队署名留 `NULL` |
| `analyst_cardinality` | 归属作者人数 | `standard` | `int16` | `NULL` | `len(analyst_ids)`（索引 44） | `1..=5`；单独分析独著表现可过滤 `analyst_cardinality = 1`；非 `author` 行强制 `NULL` |
| `analyst_id_tier` | 分析师 ID 锚定层级 | `standard` | `string` | `NULL` | `analyst-identity-v1`（索引 45） | `cert_global`（证书跨机构锚定，占全部 `author` 行 86.7% / 个人归属行 98.3%） \| `inst_name_scoped`（无证同机构姓名隔离，1.5%） \| `team`（**团队，不是个人**；此时 `analyst_ids` 与 `analyst_cardinality` 为 `NULL`，统计个人时须排除） |
| `analyst_credit_source` | 署名解析来源层级 | `core` | `string` | `NULL` | `analyst-identity-v1`（索引 46） | `section_byline`（分品种栏目单人署名） \| `section_coauthor`（栏目 2–5 人共同署名） \| `product_duty`（PDF 印明的品种分工） \| `pdf_cert`（PDF 单人含证） \| `pdf_name`（PDF 单人纯名） \| `pdf_coauthor`（PDF 2–5 人合著） \| `hibor_catalog_single`（慧博单人兜底） \| `hibor_catalog_coauthor`（慧博名单兜底；慧博最多只列 3 人，三人名单未必完整，严谨使用时建议排除） \| `team_signature`（仅团队署名） |
| `cited_source_name` | 转述第三方来源名称 | `standard` | `string` | `NULL` | `digest_v2_views.attribution_name`（索引 47） | 仅在 `attribution_kind != 'author'` 时填充（如 `SMM`、`ICIS`、`中国煤炭资源网`），`author` 行强制 `NULL` |
| `analyst_id_inferred` | 推断分析师 ID | `standard` | `string` | `NULL` | `team-inference-v1`（索引 48） | **推断值，不是署名**：6 人以上团队报告中，前后 90 天内只有一名成员单独署名写过该机构该品种（至少 10 篇）时填写。仅在 `author` 行且没有个人 `analyst_id`（为空或 `team` 层级）时出现，绝不并入 `analyst_id`；窗口含报告日之后的署名，不能当作当时已知信息 |

### 3.8 伴生维表：`_catalog/analysts.parquet`（10 列，按 `analyst_id ASC` 排序）

| 列名 | PyArrow 类型 | 可空 | 说明 |
|---|---|---|---|
| `analyst_id` | `string` | `NOT NULL` | 全局唯一主键，与视图表 `analyst_id` 及 `analyst_ids[]` 100% 满足外键引用完整性 |
| `canonical_name` | `string` | `NOT NULL` | 经噪声过滤与多数投票确定的规范中文姓名 |
| `id_tier` | `string` | `NOT NULL` | `cert_global` \| `inst_name_scoped` \| `team` |
| `cert_z` | `string` | `NULL` | 规范中期协投资咨询证号（`Z00\d{5}`，已合并 OCR 单字错别/邻位互换/截断变体） |
| `cert_f` | `string` | `NULL` | 规范中期协从业资格证号（`F0\d{7}` 或 `F02\d{5}`，8/9 位自动对齐） |
| `cert_s` | `string` | `NULL` | 规范中证协证券投资咨询证号（`S\d{10,14}`） |
| `institutions` | `list<element: string>` | `NOT NULL` | 该分析师历史出现过的全部规范机构列表（支持追踪跨机构跳槽履历） |
| `first_seen_dt` | `string` | `NULL` | 最早出现研报业务日期（`YYYY-MM-DD`） |
| `last_seen_dt` | `string` | `NULL` | 最近出现研报业务日期（`YYYY-MM-DD`） |
| `report_count` | `int64` | `NOT NULL` | 该分析师关联的历史最新活跃研报篇数 |

### 3.7 观点陈述与原文引证（`evidence`，2 列）

| 列名 | 中文名 | 层级 | PyArrow 类型 | 可空 | PG / 规则来源 | 枚举/域与消费说明 |
|---|---|---|---|---|---|---|
| `statement` | 结构化观点陈述 | `core` | `string` | `NOT NULL` | `digest_v2_views.statement` | 凝练完整的中文主观观点陈述 |
| `quote` | PDF 原文引证 | `core` | `string` | `NOT NULL` | `digest_v2_views.quote` | 经页内坐标绑定核验的 PDF 逐字原文 |

---

## 4. Parquet 物理编码与 Schema 演进标准

| 项目 | 标准配置 | 说明 |
|---|---|---|
| **压缩算法** | `ZSTD`（`compression_level=3`） | 相比 Snappy 节省 ~35–45% 磁盘与 LAN 带宽，解压吞吐仍满足 DuckDB/Polars 向量化扫描 |
| **字典编码** | 所有低基数枚举/代码/机构字符串列强制开启 `use_dictionary` | 对 `statement`、`quote`、`report_title` 等高基数长文本关闭字典编码以避免字典溢出回退开销 |
| **文件内排序** | `(product_code ASC, dt ASC, institution ASC, report_title ASC, subject ASC, statement ASC)` | 提升机构/研报局部性、Min/Max 统计剪枝效率，且保证重复导出字节级语义确定性 |
| **Row Group 大小** | `131,072` 行（约 128K 行） | 单 `(product, dt)` 分区通常为数十至数百行，单分区天然 1 个紧凑 Row Group；合并/年度伴生表按 128K 行切分 |
| **统计信息** | `write_statistics=True`（含所有列 Min/Max/NullCount） | 加速 `effective_trading_day`、`attribution_kind`、`view_role`、`view_score` 的行组过滤 |
| **时间与精度** | 全部时间戳统一 `timestamp[us, tz=UTC]`；日期统一 `date32[day]` | 消除跨引擎（Spark/DuckDB/PyArrow/Polars）纳秒精度与本地时区歧义 |
| **Schema 演进** | `subjective_views/` 目录内只允许**向后兼容的新增可空列**（append-only nullable），禁止破坏性改名/改类型/改语义 | 确保已上线量化脚本在持续抽取期间零中断 |

---

## 5. 持续抽取与 `ssh agent_dev` 增量原子交付架构

### 5.1 为什么必须支持历史分区更新

在持续运行环境中（每日 21:00 定时增量抽取 + 历史投影/修复作业），不仅当天 `dt=T` 会新增观点，**历史 `(product, dt)` 分区也会因以下 4 类事件发生变更**：
1. 历史 PDF 重跑或投影（`+revision-projection-v*`、`+non-price-direction-repair-v*` 等）产生新抽取运行版本替换 `digest_v2_latest_runs`；
2. `digest_v2_report_identities` 修正 `publish_date`、`institution` 或 `analyst_name`（可能触发旧 `dt` 减行、新 `dt` 增行）；
3. 稀疏覆盖层 `digest_v2_usage_v1` 或 `digest_v2_horizon_v4_overrides` 回填；
4. 价格证据风控规则版本（`price-read-evidence-hold-v2`）升级触发历史桶重算。

### 5.2 增量脏分区检测与推送流程

```mermaid
flowchart LR
    REMOTE_M["远端水位真相源\nagent_dev:/mnt/Data/fanghaizhou/\ncn-futures-views-extra/_manifest.json"] --> DIRTY
    PG["PostgreSQL 16 (ima_reports)\n只读事务 :5435"] --> DIRTY["1. 脏分区检测\n远端 _manifest.json 水位对比\nPG 4 维水位 + usage_v1 指纹"]
    DIRTY --> TMP["2. 短生命周期 NVMe 临时构建\nTMPDIR/cn-futures-views-run-*/\nRAII Drop 退出即清空（零本地持久缓存）"]
    TMP --> SYNC["3. 增量直推与空分区清理\nrsync -avz --delay-updates --partial\n+ 远端 rm -rf 清理空分区"]
    SYNC --> REMOTE["agent_dev (172.16.30.34)\n/mnt/Data/fanghaizhou/\ncn-futures-views-extra/"]
    REMOTE --> MANIFEST["4. Manifest-Last 原子发布\nrsync _manifest.json.tmp ->\n远端 mv -f 覆盖 _manifest.json"]
```

1. **远端 `_manifest.json` 水位真相源与脏 `dt` 计算**：
   - 常规增量（默认直推模式）：通过 `ssh -o BatchMode=yes agent_dev` 直接读取远端 `/mnt/Data/fanghaizhou/cn-futures-views-extra/_manifest.json` 作为上次发布水位真相源（冷启动无远端清单时自动视为全量初始化）；在 PG16 `REPEATABLE READ, READ ONLY` 只读事务中比对 4 维水位（`wm_pds` / `wm_runs` / `wm_ident` / `wm_hv4`）与 `digest_v2_usage_v1` 分日指纹，精确锁定受影响的脏 `dt` 集合。
   - 规则升级：当导出器版本或 `price_read_policy_version` 递增时，支持 `rebuild --full` 按 16 天批次流式重算、每批 `rsync` 直推后立即删除本批临时 `.parquet` 文件，保持极低瞬时临时盘占用并在全部批次完成后原子切换远端 `_manifest.json`。
2. **零本地持久缓存（短生命周期 NVMe `tmp/` 构建）**：
   - 严格设置 `TMPDIR=/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/tmp`，仅在单次运行期间创建唯一临时目录 `cn-futures-views-run-<pid>-<ts>/` 并由 Rust RAII `TempRunDir::drop` 守护——无论正常完成或异常退出均自动删除整个临时目录，本地 **0 字节持久 Parquet 缓存**（亦不占用系统盘）。
   - 仅当显式传入 `--staging-dir <path>`（如本地回归测试或 `--no-push` 离线校验）时才保留本地 staging 目录；默认直推模式禁止与 `--no-push` 混用。
3. **远端增量推送与空分区清理**：
   - 使用免密 `ssh -o BatchMode=yes agent_dev` 通道，执行 `rsync -avz --delay-updates --partial` 仅传输本次重算的脏分区文件与 `_catalog/{products,analysts}.parquet`。
   - 若某历史 `(product_code, dt)` 因重新归类导致有效行数归零：在校验路径 token 后通过精确远端路径 `ssh rm -rf` 删除 `agent_dev` 上的陈旧分区目录，并在 `_manifest.json` 的 `deleted_partitions` 中追加记录（含时间戳与原因），避免幽灵旧数据残留。
4. **Manifest-Last 原子切换**：
   - 所有 `.parquet` 分区传输完毕并校验字节数/SHA-256 后，将新的 `_manifest.json` 传至远端 `_manifest.json.tmp`，通过远端单条 `mv -f _manifest.json.tmp _manifest.json` 原子替换。
   - `_manifest.json` 记录 `schema_version`、`export_run_id`、`generated_at`、`watermark_run_updated_at`、`watermarks`（`wm_pds` / `wm_runs` / `wm_ident` / `wm_hv4` 与 `digest_v2_usage_v1` 指纹）、`total_rows`、`partition_count`、`partitions[]`（路径、行数、字节数、sha256）及 `deleted_partitions[]`。消费端监控远端 `_manifest.json` 更新即可实现无锁一致读取。

### 5.3 Rust 导出器 CLI 与定时调度（`cn-futures-views-exporter`）

导出器已实现为独立 Rust workspace crate（`rust/cn-futures-views-exporter`，共享品种目录 SSOT `config/cn_futures_product_catalog.json`，全流程在 PG16 `REPEATABLE READ, READ ONLY` 只读事务与 NVMe 排他 `flock` 下执行，默认采用**零本地缓存直推 `agent_dev`** 模式）：

```bash
# 默认直推模式：读取远端 _manifest.json 水位 + 仅在 TMPDIR 临时构建脏 dt 分区 + rsync --delay-updates 直推 + 远端 manifest-last 原子发布 + 退出自动清空临时目录
TMPDIR=/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/tmp \
  rust/target/release/cn-futures-views-exporter sync [--dry-run] \
  [--remote-host agent_dev] [--remote-root /mnt/Data/fanghaizhou/cn-futures-views-extra]

# 按日期区间或全量流式重建并直推至 agent_dev（每批 rsync 后立即清理本批临时 .parquet）
# 如需本地离线测试，可显式指定 --staging-dir <path> --no-push
TMPDIR=/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/tmp \
  rust/target/release/cn-futures-views-exporter rebuild \
  [--dt-from YYYY-MM-DD --dt-to YYYY-MM-DD | --full] [--dry-run] [--workers N] \
  [--staging-dir <local_path> --no-push]

# 默认经 SSH 直接在 agent_dev 上核验远端 _manifest.json、全部文件存在性与精确字节数、0 残留 .tmp/孤儿 .parquet、sha256sum 及 PAR1 魔数
# 显式传入 --staging-dir <local_path> 时则本地逐文件读回校验 49 列 Arrow Schema、分析师归属不变式、外键完整性、ZSTD、排序与 SHA-256
rust/target/release/cn-futures-views-exporter verify [--sample-limit N] \
  [--remote-host agent_dev] [--remote-root /mnt/Data/fanghaizhou/cn-futures-views-extra]
```

用户级 systemd 模板位于 `deploy/cn-futures-views-export.service` 与 `deploy/cn-futures-views-export.timer`（默认无 `--staging-dir` 参数，直接运行零本地缓存直推模式；每 30 分钟增量检测，独立于抽取/发布主链路，等待运维验证后按需启用）。

---

## 6. 下游消费端读取示例

### 6.1 DuckDB SQL（按品种+日期裁剪，支持分析师个人维度与转述严格隔离）

```sql
SELECT v.product_name, v.dt, v.effective_trading_day, v.institution,
       v.analyst_id, v.analyst_name, v.analyst_cardinality, v.analyst_id_tier,
       v.analyst_credit_source, v.stance_type, v.price_implication,
       v.conviction, v.view_score, v.statement
FROM read_parquet(
  '/mnt/Data/fanghaizhou/cn-futures-views-extra/subjective_views/product=*/dt=*/part-*.parquet',
  hive_partitioning = true
) v
WHERE v.product IN ('rb', 'cu', 'sc')
  AND v.dt BETWEEN '2026-10-01' AND '2026-12-08'
  AND v.attribution_kind = 'author'        -- 严格隔离本人判断，排除 cited_source / unknown
  AND v.analyst_id IS NOT NULL             -- 可进一步加 AND v.analyst_id_tier = 'cert_global' 或 analyst_cardinality = 1
  AND v.view_role = 'final_conclusion'
  AND v.condition_text IS NULL
  AND v.is_option_order = false
  AND v.view_score IS NOT NULL
ORDER BY v.dt DESC, v.product_code, v.analyst_id;

-- 联合 _catalog/analysts.parquet 查看跨机构跳槽分析师与品种专长分布
SELECT a.analyst_id, a.canonical_name, a.cert_z, a.institutions,
       v.product_code, COUNT(*) AS n_views, AVG(v.view_score) AS avg_score
FROM read_parquet(
  '/mnt/Data/fanghaizhou/cn-futures-views-extra/subjective_views/product=*/dt=*/part-*.parquet',
  hive_partitioning = true
) v
JOIN read_parquet('/mnt/Data/fanghaizhou/cn-futures-views-extra/_catalog/analysts.parquet') a
  ON a.analyst_id = v.analyst_id
WHERE v.attribution_kind = 'author'
  AND v.view_role = 'final_conclusion'
  AND v.view_score IS NOT NULL
GROUP BY 1, 2, 3, 4, 5
HAVING COUNT(*) >= 30
ORDER BY n_views DESC;
```

### 6.2 Python（PyArrow Dataset + Pandas）

```python
import pyarrow.dataset as ds

root = "/mnt/Data/fanghaizhou/cn-futures-views-extra/subjective_views"
dataset = ds.dataset(root, format="parquet", partitioning="hive")
table = dataset.to_table(
    columns=[
        "product_code", "dt", "effective_trading_day", "institution",
        "attribution_kind", "view_role", "price_implication",
        "view_score", "condition_text", "is_option_order",
    ],
    filter=(ds.field("product") == "rb") & (ds.field("dt") >= "2026-11-01"),
)
df = table.to_pandas()
signals = df[
    (df["attribution_kind"] == "author")
    & (df["view_role"] == "final_conclusion")
    & df["condition_text"].isna()
    & (~df["is_option_order"])
    & df["view_score"].notna()
]
```

### 6.3 Polars Lazy Scan（向量化日度共识计算）

```python
import polars as pl

lf = pl.scan_parquet(
    "/mnt/Data/fanghaizhou/cn-futures-views-extra/subjective_views/product=*/dt=*/part-*.parquet",
    hive_partitioning=True,
)
daily = (
    lf.filter(
        (pl.col("attribution_kind") == "author")
        & (pl.col("view_role") == "final_conclusion")
        & pl.col("condition_text").is_null()
        & (~pl.col("is_option_order"))
        & pl.col("view_score").is_not_null()
        & (pl.col("dt") >= "2026-01-01")
    )
      .group_by(["product_code", "effective_trading_day"])
      .agg([
          pl.len().alias("n_signals"),
          pl.col("view_score").mean().alias("mean_score"),
          pl.col("institution").n_unique().alias("n_institutions"),
      ])
      .sort(["product_code", "effective_trading_day"])
      .collect()
)
```

---

## 7. 待用户确认事项

1. **`agent_dev` 目标路径与数据集命名（已确认）**：采用 `/mnt/Data/fanghaizhou/cn-futures-views-extra/`（数据集名 `cn-futures-views-extra`，位于 28T RAID 卷，剩余 3.6 TB，已有可写目录）。
2. **是否同步生成伴生汇总表**：除逐条主观观点 `subjective_views/v1/` 外，是否需要一并持续同步日度聚合表 `product_daily_summary/v1/`？
3. **上游准入过滤策略（已采纳）**：导出阶段在上游自动过滤仅保留已准入有效池（`verified` / `code_validated`）并应用 `price-read-evidence-hold-v2` 风控暂挂，不再导出系统内部审核与风控状态列。
4. **Rust 导出器与定时任务启用**：`rust/cn-futures-views-exporter` 与 `deploy/cn-futures-views-export.{service,timer}` 模板已就绪，待首次全量 `rebuild --full` 校验后由运维启用 timer。
