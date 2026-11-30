# 研报驱动的五品种价格模型

每个品种单独拟合未来五个交易日的同一合约收益。供给、需求、库存、贸易、成本、基差、宏观和机构预期按产业环节登记。实际观测、排产预测和机构观点分别绑定来源和发布日期。模型输出每期各因子的收益贡献及其原始观测引用。

## 计算与数据

1. 同期限的产量、净进口和实际消费计算供需缺口。成本与现货价格计算利润，库存与同口径流量计算库存天数。已有 14 个派生公式，缺口可由底层序列补齐。跨链输入使用工业硅产量和开炉率解释多晶硅供给条件，用电解铝产量和产能衡量氧化铝需求，用氧化铝产量和现货价衡量电解铝的上游条件。
2. 每个信号计算日只读取北京时间收盘前可用的来源版本。周度和月度数据在规定天数内沿用。过期值保留空缺，缺失数值不写成零。月、周、日序列分别要求至少 12、12、60 个可用的独立观察时期，训练标签需要在信号日以前能够确认。
3. 逐日估计各因子的收益贡献。单独计算仓单加行情基准、产业模型和结合行情的产业模型，三者在相同合约与持仓日期比较。排产修订来自同一目标期的先后两个版本，保留形成时间和方向。
4. 目前已有七条可拟合序列。工业硅 SMM 主要地区社会库存 47 个绝对值、60 个周变动。上期所周报铜和铝各 175 周，氧化铝仓库 163 周。美债日收益率和联邦基金目标上限来自 FRED 原文件，使用美国观察日后第二个北京时间日作为保守可用时间。上期所的交割品质库存包含仓内已注册为仓单的部分，单列两个输入，避免把两个量相加。

[产业指标定义](../fundamentals/industry_series.tsv) · [派生公式](../fundamentals/industry_formulas.json) · [上期所库存周报](https://www.shfe.com.cn/reports/tradedata/dailyandweeklydata/) · [美债收益率](https://fred.stlouisfed.org/series/DGS10) · [联邦基金目标上限](https://fred.stlouisfed.org/series/DFEDTARU)

## 补数安排

本次按标题定位了 382 份不同 PDF，使用原生文本登记指标原文位置，另读取 1,452 条已有结构化归档。原生词命中用于发现序列和定位原文。提供商、品种规格、样本覆盖、统计定义及历史可用时间按序列核对。清单的 `model_status` 反映当前可拟合情况，`report_mentions` 是页面文本命中的不同 PDF 数，`literal_archive_groups` 是原有归档按字面口径分组的参考数量。

| 品种 | 优先补齐的数据 |
|---|---|
| 工业硅 | 全国实际产量和消费、进口出口、开炉率、工厂库存、DMC 产量、分牌号现货及生产成本。补足 SMM 同口径社会库存的历史断点。 |
| 多晶硅 | 厂家库存、全链库存、实际产量、开工率、N 型现货、硅片实际产量，随后补排产的历次原始发布。 |
| 铜 | 铜精矿现货 TC、国内社库和保税库存、LME 与 COMEX 库存、精铜产量和净进口、线缆开工、精废价差和现货升贴水。 |
| 铝 | SMM 电解铝锭社会库存、铝水比例、铝锭出库、下游分行业开工、原铝产量和运行产能、生产成本及现货升贴水。 |
| 氧化铝 | 国内全口径库存、实际周度和月度产量、开工率和运行产能、铝土矿采购价、冶金级现货与完全成本。 |

可以提供供应商原始导出文件。标准接入行包含序列代码、统计期起止、当时可用的带时区发布时间、数值、单位、观测或预测角色、来源数据集及原始链接或可追溯出处。同一代码绑定同一数据口径。若供应商口径变更，先登记数据集版本和生效日期。历史时间缺少独立发布凭据的记录继续作为研究证据。

[补数清单](../data/fundamental_research/industry_20261119/数据补充清单.csv) · [历史提交模板](../data/fundamental_research/industry_20261119/历史数据提交模板.csv) · [研报页码与原文命中](../data/fundamental_research/industry_20261119/report-input-evidence.json)

## 运行和查数

```bash
export TMPDIR="$PWD/tmp" PIP_CACHE_DIR="$PWD/.cache/pip"
folder=data/fundamental_research/industry_20261119
market=data/fundamental_research/pilot_20261119_v3/official-inputs.json
.venv-agent/bin/python -m agent.industry_prediction "$folder" "$market" \
    --weekly "$folder/shfe-weekly/weekly-inputs.json" --macro "$folder/fred/observations.json"
.venv-agent/bin/python -m agent.industry_publish "$folder"
.venv-agent/bin/python -m agent.industry_publish "$folder" --apply
```

补数文件使用可重复的 `--data 路径` 参数。查询 `sh_dev/fundamentals` 的 `industry_model_series`、`industry_model_observation`、`industry_model_signal` 及 `industry_model_signal_input` 可定位序列、历史版本、预测和实际贡献引用。已纳入的历史结果依赖当前归档的公开快照，发布延迟规则随输入保存。
