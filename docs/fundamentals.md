# 基本面维护最小闭环

当前真实样例是华宝期货铝锭晨报转述 SMM 的 **2026-11-02 国内电解铝锭社会库存 54.70 万吨**。原句未重复统计年，年份依据同页正文成文时间 `2026-11-04`，规则、原句和成文日期证据均保留。该序列是 `source_scoped`，`comparability=unverified`；牌号、频率、方法为 `null`。它不与原始 SMM 连接所得序列默认合并。尚未接入 SMM 自动源，也没有完整历史曲线。

真实维护文件：[fundamentals_pilot_maintenance.json](../data/agent/fundamentals_pilot_maintenance.json)。已执行的晋级、重复幂等和回读结果：[fundamentals_pilot_result.json](../data/agent/fundamentals_pilot_result.json)。待复核候选与未晋级原因：[fundamentals_pilot_candidates.json](../data/agent/fundamentals_pilot_candidates.json)。这些文件不含虚构行情点。

所有命令从项目根运行，环境变量保持在 NVMe：

```bash
export TMPDIR=/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/tmp
export PIP_CACHE_DIR=/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/.cache/pip
```

JSON 维护默认在完整数据库事务中验证后回滚；`--apply` 才提交。真实维护文件重复提交仍复用已有观测和 receipt 事件：

```bash
.venv-agent/bin/python -m agent.fundamentals maintain data/agent/fundamentals_pilot_maintenance.json
.venv-agent/bin/python -m agent.fundamentals maintain data/agent/fundamentals_pilot_maintenance.json --apply
```

批量 JSON 接受 `metrics`、`series`、`observations`、`charts` 列表。序列可声明 `alias`，供本批观测及图表绑定引用。指标定义、序列身份、图表配置版本不可静默改写；口径变化新建序列，图表配置变化递增 `version`。原始数据发布方与转载机构分开记录。

当前系列 ID 为 `d79607a1-35d8-568e-9587-f01f3eb822fc`，图表编码为 `smm_aluminium_social_inventory_reported`：

```bash
.venv-agent/bin/python -m agent.fundamentals export d79607a1-35d8-568e-9587-f01f3eb822fc exports/fundamentals/smm_aluminium_inventory.series.json
.venv-agent/bin/python -m agent.fundamentals export d79607a1-35d8-568e-9587-f01f3eb822fc exports/fundamentals/smm_aluminium_inventory.csv --format csv
.venv-agent/bin/python -m agent.fundamentals render smm_aluminium_social_inventory_reported exports/fundamentals/smm_aluminium_inventory.svg
```

JSON 导出保留版本、原值、统计期、系统获知时间、可证明的来源发布时间、证据、修订 receipt 和当前选择；CSV 同样注明来源限定级别、可比性、来源、口径及证据 UUID。数值使用十进制字符串，不接受二进制浮点数。

SVG 支持可追溯数据点、常规时间序列、双轴多面板及按年份对齐的季节图，使用线性坐标，缺测不插值；SMM 铝库存仍只有单点，不足以表示历史趋势。季节图明确月末位置及闰日策略；对数轴、渲染器内派生变换和其他未支持配置会报错。每次取数保存模板版本、输入观测版本快照及请求时间，旁边的 `.data.json` 提供重绘数据与证据。

## Python API

```python
from agent.storage import AnalysisStore
from agent.fundamentals import FundamentalsStore

AnalysisStore().migrate()  # 仅新增/维护 analysis_ 对象。
store = FundamentalsStore()
# 由独立审核人确认完整的商品/指标/范围/来源映射，再晋级。
# 参数值必须来自该run真实claim和候选，不能只写candidate.status='verified'。
store.approve_claim_series_mapping(
    run_id, candidate_id, actor=reviewer, reason=review_reason,
    subject=verified_subject, claim_metric=verified_claim_metric,
    scope=verified_scope, source=verified_original_source,
)
result = store.promote_candidate(run_id, candidate_id)
data = store.export_series(result['series_id'])
snapshot = store.chart_data('smm_aluminium_social_inventory_reported')
```

`ingest_document(document, dry_run=True)` 重读原 PDF 校验 SHA、物理页数、尺寸、原生引文及资产 checksum，并验证所有引用、覆盖和已执行审核记录。正式入库为整文事务；同 SHA 的目录别名和发现时间不改变内容处理身份。新增证据、审核结果或处理配置会形成新的可追查版本。

`promote_candidate` 要求候选及支持 claim 均为 `verified`，还必须已有独立审核的 claim→series 身份映射。审核记录保存商品、原文指标到标准指标编码的映射、原始来源、统计范围、全部系列维度及审核人/理由。所有引用 claim 的写入口均核对该不可变映射，不能把铝数据写入同单位的铜系列，也不能更换来源或统计范围。人工独立补录不引用 claim 时仍走自己的操作者/理由/来源凭据路径。

缺口径的候选继续保留；只有显式 `source_scoped` 能在已知来源、主题、统计范围、单位和日期齐全时保存来源限定点，未知维度保留 `null`，不可宣称口径已核对。

## 冲突、修订和人工补录

同来源序列、同统计期、同值复用值版本并补充证据；每个独立发布/收到事件分别记录。`A → B → A` 因而保留两个值版本、三次 receipt。异值产生冲突，未有人明确选择时当前视图显示缺口。不同来源、口径、单位或标准化级别构成不同序列。

人工补录经 `add_observation` 或维护 JSON 的 `observations` 提交，必须提供 `origin='manual'`、`actor`、`reason`，以及真实证据或 `source_reference`。人工判断数值用 `quality_kind='manual_judgment'`，避免冒充来源精确观测。`select_current=true` 会记录审核并锁定当前值，后续自动刷新只增加候选版本和冲突，不覆盖人工选择。`supersedes_id` 仅能引用同序列、同统计期、同类型版本。没有可证明的具体发布时间就保留空值，不把报告日期捏造成历史可用时刻。

历史查询 `export_series(series_id, as_of='<含时区时间>')` 只返回当时系统已获知的版本与 receipt，并隐藏当前选择及人工锁定状态；历史视图不会使用后来审核决定。默认当前视图展示显式已选版本。

每条观测与证据的关联另存 `established_at`，历史取数按关联自身建立时间过滤，不能因为来源报告早已入库就提前展示后来补充的引用。此前未记录建立时间的旧关联采用迁移时刻作为保守获知时间。

本轮真实 PDF 未提供可核实的修订链；修订、冲突、人工保护和回滚通过合成夹具在独立 PostgreSQL 事务中验证，夹具不留库。

```bash
IMA_ANALYSIS_TEST_DB=1 .venv-agent/bin/python -m unittest agent.test_storage agent.test_fundamentals -v
```

## 版本主数据、外部月序列和日常维护

`config/taxonomy/v1.json` 分开保存商品、交易所、交易标的和上下文别名；覆盖原油、常用金属和广期所相关品种，上市状态需要逐所核对，不能当作当前可交易名单。词典是版本不可变的受控种子，不会因词面相似合并统计序列。`TaxonomyStore.install()` 安装，`resolve(literal, kind, context=...)` 对未知或多义结果保存待核候选。`search(query)` 以 PG FTS 加中文子串查询已入库原文页，返回 run/page，可继续回查证据。

已真实接通世界银行官网 Pink Sheet 历史月度工作簿，官网发现页为 <https://www.worldbank.org/en/research/commodity-markets>。当前三个配置是 `fundamentals/wb_crude_oil_monthly.json`、`wb_copper_monthly.json`、`wb_aluminium_monthly.json`。原油为 Brent/Dubai/WTI 等权现货均价，铜为 LME A 级结算价，铝为 LME 原铝锭结算价；均是名义美元月价，与研报社会库存口径无关。

真实回读见 `data/agent/public_source_readback.json`：各 58 点，2022-01 至 2026-10。工作簿标记更新于 2026-11-03；没有具体发布时间，因此 `source_available_at` 保持 null。2026-11 月尚无点，不用十月值填充。按内容 SHA 缓存原始工作簿至 `data/agent/source_cache/`，刷新 receipt 保留抓取时间、覆盖窗口、配置 hash、原内容 hash 和执行状态。每源完整事务，失败不会留下半批点。重复刷新相同内容和值复用 observation 和 receipt；同统计期新值走原有冲突/修订机制，人工锁定继续生效。

```bash
# 先验证，后明确提交；源不会调用模型或重新解析 PDF。
.venv-agent/bin/python -m agent.sources fundamentals/wb_crude_oil_monthly.json
.venv-agent/bin/python -m agent.sources fundamentals/wb_crude_oil_monthly.json --apply
.venv-agent/bin/python -m agent.fundamentals maintain fundamentals/charts.json --apply
.venv-agent/bin/python -m agent.fundamentals render worldbank_commodity_monthly exports/fundamentals/worldbank_commodity_monthly.svg
.venv-agent/bin/python -m agent.fundamentals render worldbank_oil_seasonal exports/fundamentals/worldbank_oil_seasonal.svg
```

本地 CSV/JSON 同样走 `SourceEngine.refresh`，配置将 `url` 改为项目内 `path`，`format` 为 `csv` 或 `json`，并保留完整 `metric` 和 `series`。CSV 必填列 `period_start,period_end,value`，日期必须 ISO，值十进制字符串；可选 `source_available_at` 必须含时区。JSON 是同字段对象列表。`start/end` 控制实际回查窗口；每次覆盖窗口内所有行校验以发现修订，不以最后一行覆盖历史。只有内置允许列表 HTTPS 能下载，拒绝带查询串/凭证 URL。世界银行 XLSX 额外核对官方列名和单位行，不能将美元/吨错接美元/桶。

绘图新增 `type=time_series/seasonal`。bindings 的 `panel` 决定多面板，`axis=left/right` 使用各自单位和量程，同轴不同单位会拒绝。月序列默认超过45天断线，`max_gap_days` 可明确修改；没有填充或插值。季节图用闰年2000月日坐标，`leap_policy=preserve/drop` 明确保留或丢弃2月29日，所有年份3月1日对齐。同底层序列按年分组，不创建虚构年度指标。SVG 附 `.data.json` 保留原输入 observation 版本、来源、冲突和取数快照；不支持的变换直接拒绝。

`agent.derivations.derive` 仅提供明确的月环比、月同比和同日价差，输出独立 `derived_inference` 和输入观测ID，不写回原始值；零分母或缺输入留缺口。价差调用者需先核对单位/可比口径。`select_sources` 要求相同已验证指标/维度和显式优先级，优先保留已锁人工选择，各源原始序列始终独立。

`ChartRegistry.approve` 必须提供发布方、数据集、商品、指标、单位、样本、频率、方法和有序图例，核对全部源序列后保存审核人/理由。`reuse` 只在原图实例已保存完全一致的 `mapping_identity` 时自动复用；仅图题相同、缺来源/统计期或图例歧义继续待核。复用只追加图引用，不授予数值/统计期晋级资格。`paragraph_candidates(document)` 从数字+业务关键词段落自动提出候选并关联已有claim，仍需独立审核；绝不拿报告日期补统计日期。

本地真实例子 `fundamentals/official_oil_last6.csv` 是官方工作簿最后六期的物化副本；`fundamentals/local_csv.json` 已实际刷新，回执 `data/agent/local_csv_readback.json`。其序列身份与官方源一致，文件导入只补来源receipt，不制造第七个历史版本。刷新回执包含按统计期末和可配置 `stale_after_days`（默认62天）计算的陈旧状态，接口报错保留错误类型/HTTP状态，不以旧值冒充成功更新。

真实跨报告图示回执 `data/agent/real_chart_pair_receipt.json` 对照建信工业硅日报2026-10-30和11-04，SHA不同，均实看第3页行业库存图。两期均已正常入库，行业库存图各有一条 `approved_family_only` 主题引用。统计样本、方法和末点统计期仍未披露，底层序列保持 `source_scoped / comparability=unverified` 候选，新增曲线数值为0；主题复用不批准数值统计口径，不能将候选称为已核准可比序列。精确身份自动复用、错误源拒绝另由隔离回滚测试 `agent.test_domain_pg` 验证，不把合成夹具留在真实库。

图主题引用与底层数值映射现在分开维护：`ChartFamilyRegistry` 对已目视确认的机构/标题/来源/图例保存审核人、理由及 `approved_family_only` 图实例引用，允许上述工业硅重复主题直接复用。它不授予 series 可比性或数值晋级资格。

额外真实增量演示 `data/agent/official_incremental_receipt.json` 使用同一份官方工作簿 Brent 列：先回填2026年1—9月9点，再将选期窗口扩至10月得到10点，新增 `2026-10-31` 一期；内容hash相同、配置hash不同，证明缓存不会跳过窗口扩展，重跑观测事件仍幂等。这是同一官方快照的历史回填范围扩大，未声称观察到一次新发布。`fundamentals/wb_brent_local.json` 可以继续本地真实刷新；`.venv-agent/bin/python -m fundamentals.demonstrate_incremental` 回读保存的原始演示回执。

词典 `v1` 已安装后保持不变；新增 `config/taxonomy/v2.json` 显式加入行业层级实体、商品多行业关联和别名有效期字段（当前种子未声明起止日期，保留 null）。使用 `resolve(...,version='2')`，CLI 加 `--version 2`；日期有限制的别名必须提供 `context.as_of_date`，不在有效期或未给日期则不自动命中。受控 `unit/frequency/metric/scope` 也可通过同一 resolve 接口验证；未知项进入候选。精确吨/万吨转换由 `convert_unit` 返回版本化十进制因子，汇率/桶吨/蒲式耳换算因无完整参数直接拒绝。

## 正常入库后的领域后处理

`agent.domain_postprocess.postprocess_run(run_id, connection=connection)` 在正常分析入库后执行；也可传 `store=AnalysisStore(connection)`，两者只能选一。它复用调用者PG事务、不执行DDL或模型调用，不改run原payload；独立运行命令为 `.venv-agent/bin/python -m agent.domain_postprocess <run_id>`。部署迁移仍由 `AnalysisStore.migrate()` 完成，词典由前述 install 明确安装。词典缺失或身份不足会保存 `review_required`，不拿模板身份补全原图。

候选持久保存在 `analysis_domain_candidates`，可按 `run_id/entity_type/status` 查词典实体、原文指标、图例指标、段落、报告图主题和标准序列映射；payload保留原claim/图实例及evidence引用。自动候选重复运行幂等，可随着已批准规则变为精确匹配；人工 `rejected/accepted` 状态受保护。

主题family自动引用必须同时具备机构、原图标题、来源、单一图例及同页证据，且四要素逐字命中已批准family。建信/百川源行只在两者均明示时做已审核的机构与原始来源拆分。异来源、不同图例、缺字段或缺证据均待核。完整标准序列映射还要求实例明确保存完整 `mapping_identity`，其所有维度与原实例独立提取字段一致，然后进入严格 `ChartRegistry.reuse`，核对实际模板绑定。family成功永远不等于数值/统计日期晋级。

已真实对现有2026-11-04建信工业硅run执行：图2行业库存得到 `approved_family_only`，其余三图没有预先批准规则，保持待核；回执 `data/agent/domain_postprocess_existing_run.json`。2026-10-30正常run也已入库，图2行业库存已有独立目视审核的 `approved_family_only` 引用；两期合计2个family实例、0个新增曲线数值。正常入库后处理接口已提供，不再以手工脚本作为唯一链路；新run缺少来源、图例或审核证据时继续保存待核候选。


硅专题本轮采用[硅专题数据归档](silicon_archive.md)，交付原报告数据与结构化作者观点，不生成助手市场结论；通用摘要工程保留供其他任务。
