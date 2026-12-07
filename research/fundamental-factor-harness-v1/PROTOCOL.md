# 中国商品期货基本面因子研究协议 v1（Fundamental Factor Harness v1）

本协议在任何因子评价与回测结果产生之前冻结，风格与证据标准仿照 `cross_arb_symbol_select_research` 的因子 Harness 规范（独立身份、严格因果时钟、禁止缺失填零、共同样本增量对照、逐品种/逐日稳定性审查、候选验收台账）。

## 1. 研究范围、标的池与时间边界

- **市场与标的池**：中国六大期货交易所中属于商品期货（排除股指与国债）、且在 `PRODUCT_CATALOG` 中具有唯一主力品种代码、并在本地连续合约仓库（`/mnt/nvme-raid0-28t/fanghaizhou/cn_futures_data/roll/result/`）存在完整 EOD 合约曲线与展期调整后连续价格序列的单品种商品期货。
- **数据来源（只读消费，不修改原库）**：
  1. 主观分析师框架视图：`ima_reports.digest_v2_views`（经 `digest_v2_latest_runs` 去重至每份 PDF 最新 run，关联 `digest_v2_report_identities` 与 `digest_v2_report_meta`）。
  2. 研报客观事实序列：`ima_reports.digest_v2_facts`（同上关联 PIT 时间戳与标准化字段）。
  3. 交易所客观日频行情与期限结构：`*_continuous_price.csv`、`*_eod.csv`、`*_dominant.csv`（SHFE/DCE/CZCE/INE/GFEX）。
- **评估区间与切分**：
  - 预热期：`2026-08-25` — `2026-08-31`（用于行情波动率/动量与初期窗口预热；行情 EOD 序列本身从 2019 年起可做 20 日以上预热）。
  - 正式研究期：`2026-09-01` — `2026-11-30`（共约 59 个交易日，受当前 `digest_v2` 密集覆盖区间约束；随着 Hibor 历史回填推进，同一冻结协议可直接向 2025/2026 上半年无修改外推）。
  - 样本内/样本外时间稳健性切分（仅作子期一致性诊断，不据此回挑因子）：
    - 前半段（Period A）：`2026-09-01` — `2026-10-16`
    - 后半段（Period B）：`2026-10-19` — `2026-11-30`
  - **诚实样本边界声明**：当前 59 个交易日（约 3 个月）在截面维（~45–55 品种/日，约 2,500–3,200 品种日样本）具备中短期统计检验力，但在时序维（单品种约 50–59 日，5 日不重叠窗口约 11 期）属于**探索性验证（Exploratory Discovery）**；任何单品种或长周期结论必须标记样本量，不得宣称已通过跨周期实盘验证。

## 2. 严格因果时钟与 Point-in-Time (PIT) 契约

- **信号决策截点（Cutoff）**：针对目标交易日 $t$，决策截点为上一交易日 $t-1$ 的北京时间 `20:55:00+08:00`（夜盘开盘前 5 分钟）。
- **研报可用时间 `available_at` 解析优先级（不可逆向借用未来信息）**：
  1. 优先使用上游抓取源记录的 `source_available_at`；
  2. 其次使用 PDF 元数据 `pdf_created_at`（前提为合法时区时间且不晚于本地入库时间超过 24 小时）；
  3. 若两者皆缺失，则保守赋值为 `publish_date 23:59:59+08:00`（确保仅有日历日期的研报绝不会在当天或当晚夜盘被使用，最早于下一交易日夜盘截点之后才可见）。
  4. 明确记录各时间戳来源占比；任何违反 `available_at < cutoff_ts` 的观测在 `FactorState.append()` 阶段抛出 `CausalityViolationError` 拒绝接入。
- **行情输入截点**：所有客观行情特征（动量、波动率、期限结构月差、持仓量变化）严格只读取 $t-1$ 及更早交易日的交易所日终（EOD）收盘数据。
- **执行滞后双口径对照**：
  - **主口径 `lag=0`**：基于 $t-1$ `20:55` 截点生成信号，检验持有 $t$ 日至 $t+h-1$ 日的展期调整连续收益（从 $t-1$ 收盘至 $t+h-1$ 收盘）。注：该口径隐含在 $t-1$ `21:00` 夜盘开盘近似按 $t-1$ 收盘价成交；对无夜盘品种存在隔夜跳空敏感性。
  - **保守执行对照 `lag=1`**：同一信号延迟至 $t$ 日收盘建仓，检验 $t+1$ 至 $t+h$ 收益（从 $t$ 收盘至 $t+h$ 收盘），彻底消除夜盘/日盘差异与研报发布时点微小误差。任何只在 `lag=0` 有效、在 `lag=1` 崩溃的因子必须显式标注“执行时效敏感”。
- **精确无换月失真收益公式**：沿用 `nhci_backtest.py` 经核验的展期调整公式：
  $$r_{i,t} = \frac{\text{adj\_close}_{i,t} - \text{adj\_close}_{i,t-1}}{\text{adj\_close}_{i,t-1} - \text{price\_adjustment}_{i,t}}$$
  多日持有收益为对应交易日简单收益复利 $\prod_{k=0}^{h-1}(1+r_{i,t+k}) - 1$。

## 3. 因子状态接口与缺失值规则（禁止零填充）

- 每个因子通过统一 `Definition(key, version, family, category, scope, unit, ...)` 登记，每次输出为 `Observation(value, available_at, missing_reason, n_sources)`。
- **禁止缺失填零**：若某品种某日无符合 PIT 的相关视图/事实、分母为零、活跃支柱不足最低门槛、或历史预热不足，必须输出 `value=None` 并填写明确 `missing_reason`（如 `no_eligible_views`、`insufficient_pillars`、`insufficient_history`、`no_chain_links`、`zero_denominator`）。
- 不同定义、不同窗口、不同归一化方式不共用别名。`FactorState` 维护有序 schema SHA-256，阻止静默列错位。

## 4. 因子分类总纲（二维矩阵）

- **横轴（刻画对象）**：
  - `single_product`：单品种内生基本面与主观框架状态；
  - `cross_and_coupled`：跨品种产业链传导，以及主观框架与客观行情/事实的耦合关系。
- **纵轴（分析师研究框架四大维度）**：
  1. `supply_demand_inventory`（供需与库存平衡）
  2. `cost_valuation_basis`（成本、利润与基差估值）
  3. `expectation_structure`（预期结构、期限斜率、分歧与拐点）
  4. `policy_risk_behavior`（政策、风险警戒与交易行为确认）
- **基线对照组（独立标注，不计入“新因子”）**：
  - `B01_conclusion_score`（机构投票日度/5日衰减结论得分）
  - `B02_conclusion_ema20`（现有 20 日因果 EMA 结论基线，对应 NHCI 现有信号）
  - `B03_market_mom_5d`（5 日价格动量）
  - `B04_market_mom_20d`（20 日价格动量）
  - `B05_obj_roll_yield`（客观近远月年化展期收益 / 期限结构）

## 5. 多维科学回测与评价体系（7 维诊断）

1. **截面预测力与板块中性（Lens 1）**：在多持有期 $h \in \{1, 2, 3, 5, 10\}$ 交易日上，同时报告全市场截面 Spearman Rank IC、板块内中性化（Sector-Neutral）Rank IC、Newey-West 自相关修正 t 统计量（滞后 $h-1$）、分块自助法（Block Bootstrap，块长 $\max(3, h)$ 日、1000 次）95% 置信区间，以及日度 IC 胜率（$IC_t > 0$ 天数占比）。
2. **时序与逐品种/逐板块稳定性（Lens 2）**：逐品种计算时序 Rank IC 与方向胜率，报告有效品种数、正 IC 品种占比、中位品种 IC，以及按七大板块（黑色、有色、新能源、能化、化工、农产品、贵金属）的分板块 IC 矩阵，杜绝单一热点品种掩盖全池失效。
3. **单调分组、波动率平价组合与换手成本（Lens 3）**：按每日截面五分位（Q1–Q5）检验收益单调性（Q5−Q1 价差与组均值秩相关），构建波动率目标化（$1/\sigma_{20d}$ 逆波加权、板块/多空资金中性）组合，报告双边 0 / 5 / 10 / 20 bps 手续费+滑点后的净年化收益、年化夏普、日均单边换手率、最大回撤、最差单日及最差滚动 5 日表现。
4. **尾部风险隔离能力（Lens 4）**：仿照 `cross_arb` 尾部损失视角，检验因子底部分位（Q1）相对全池与顶部分位（Q5）在未来 $h$ 日极端负收益（左尾 Q90 / Q95 尾部跌幅）的规避比例，识别“虽不擅长追涨、但擅长避坑”的防守型基本面因子。
5. **共同样本增量消融与正交残差（Lens 5）**：在严格共同掩码（Common Support）下，每日截面将新因子对基线组 `[B02_conclusion_ema20, B03_market_mom_5d, B05_obj_roll_yield]` 做最小二乘正交化，检验残差因子 `Residual Rank IC` 及相对 `B02` 的共同样本 $\Delta\text{IC}$，区分“真增量”与“换壳复述”。
6. **执行时钟稳健性与前后半段外推一致性（Lens 6）**：对比 `lag=0` 与 `lag=1`、Period A 与 Period B 的符号一致性与衰减比例，拒绝仅靠单段行情或隔夜时差支撑的伪因子。
7. **按品种基本面框架画像与样本外合成验证（Lens 7）**：输出各品种的分析师框架注意力分布与分支柱 IC 地图；并用严格因果展开窗（Expanding Walk-Forward，标签成熟于 $t$ 之前）检验 `Baseline Only` vs `Baseline + New Fundamental Factors` 的样本外组合增量。

## 6. 证据分层与候选验收规则

- 明确区分：**目录登记**、**代码实现**、**历史覆盖率**、**因果/算术核验**、**统计预测增量**、**扣费后组合收益**。
- 所有候选项在 `REVIEW.md` 与 `candidate-review.json` 中逐一归档裁定：`promising_candidate`（进入下一轮长历史回测与合成）、`defensive_or_regime`（尾部/状态过滤器）、`sector_specific`（仅特定板块/品种有效）、`redundant_with_baseline`（与既有基线高度共线、残差无增量）、`insufficient_coverage`（覆盖不足待补数）、`rejected_no_signal`（无有效预测力，保留失败证据）。
