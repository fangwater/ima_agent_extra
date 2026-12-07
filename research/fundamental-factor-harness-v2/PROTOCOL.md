# 中国商品期货基本面因子研究协议 v2（主观框架 × 客观事实 × 期权隐含信息 × 期货1分钟资金流）

本协议为 `fundamental-factor-harness-v1` 的独立升级版本（保留 `research/fundamental-factor-harness-v1/` 全部冻结产物不改动）。本轮在严格 PIT 与禁止缺失填零契约下，新增四大维度的日频实证：

1. **商品期权 1 分钟底表日频化（70 品种）**：消费 `/mnt/hdd-raid5-72t/liang_torch/cn_futures_option_data/baseline_data_1min/`，以严格 $t-1$ 日终快照及当日总成交/持仓，匹配精确同月标的期货 EOD 收盘价，通过 Black-76 求解平值隐含波动率（ATM IV）、波动率风险溢价（VRP = IV − 20d RV）、25-Delta 风险逆转偏度（RR25 = OTM Call IV − OTM Put IV）、蝶式尾部凸度（Butterfly）、持仓/成交看跌看涨比（PCR OI / PCR Vol）及 5 日期权增仓偏度。
2. **期货 1 分钟资金流底表日频化（73 品种）**：消费 `/mnt/hdd-raid5-72t/liang_torch/cn_futures_data/baseline_data_1min/`，聚合主力合约 5 日大单净买入占比（`net_buy_large / large_order`）、大单 vs 小单资金背离（机构与散户分化）及日内已实现波动率。
3. **v1 发现的三大针对性强化**：
   - **单品种因果滚动 Z-score 截面释放**：针对 v1 中时序胜率高达 71.2% 的 `F09_logic_conclusion_gap` 以及 `F07_sdi_fundamental_balance`，构造严格因果过去 20 交易日单品种滚动 Z-score 版本（`F09z`、`F07z`），验证是否消除品种截距偏移并释放截面选品力。
   - **客观事实扩展**：在 `F22`（库存变动）、`F23`（基差强弱）基础上扩展 `F22b`（开工率变动）与 `F23b`（利润率方向），并独立核算覆盖率。
   - **主观 × 期权 × 资金流耦合新因子**：`C01`（期权偏度×供需共振）、`C02`（分析师犹疑风险×期权 VRP 双重风控状态）、`C03`（供需×大单资金确认）、`C04`（期权偏度领先分析师共识预期差）。
4. **独立非对称风控门控回测（NHCI 20 成分 + 全池 67 品种多头基准）与分板块定制框架验证**：
   - 在严格相同日期与权重下，对比 `Benchmark`、`现有 B02 门控`、`新主观犹疑+风险拥挤门控(F13a+F14b)`、`主观+期权联合风控门控(F13a+F14b+VRP/Skew)` 以及 `正交Alpha+风控门控组合` 在全期、Period A 与 Period B 的超额收益、IR、最大回撤、Calmar 与 Q95 尾部跌幅削减。
   - 对 7 大商品板块分别检验理论预声明的“板块专属基本面因子组合”相对通用等权与 `B02` 的样本内/子期表现。

## 严格因果与执行边界

- **截点不变**：交易日 $t$ 的所有主观观点、客观事实、期货 EOD、期权 EOD、1 分钟资金流严格取自 `available_at < prev_trading_day(t) 20:55:00+08:00`（所有日终行情/期权/1分钟聚合时间戳记为 `prev_trading_day(t) 15:30:00+08:00`，严格早于夜盘截点）。
- **期权期限与价格配对（v2.1 结算价口径纠正）**：
  - 核查证实 `cn_futures_data/roll/result/*_eod.csv` 与 `*_continuous_price.csv` 的 `close / raw_close` 实际为**交易所日结算价（全天 VWAP）**而非 15:00 收盘价。若拿结算价与 14:59 期权收盘价求解 Black-76 IV，或以结算价到结算价收益作为 `lag=0` 标签，会把 `t-1` 当日已经发生的 `(close_1459 - settlement)` 尾盘涨跌错误泄漏进下一日收益与期权偏度。
  - 因此 v2.1 严格采用：① **同步 14:59 标的价格**：所有期权合约按 `cn_futures_data/baseline_data_1min` 同日 14:59 标的期货收盘价求解 Black-76 IV/RR25/Butterfly，且要求期权当日成交量 `> 0` 排除陈旧报价；② **真实可执行 14:59-to-14:59 同合约收益**：以 $t-1$ 日主力合约计算 `close_1459(t, dom_{t-1}) / close_1459(t-1, dom_{t-1}) - 1`，彻底消除换月跳空与结算价 VWAP 重叠泄漏。
- **样本边界诚实声明**：正式评估区间为 `2026-09-01` — `2026-11-30`（59 个交易日，Period A `< 2026-10-19` vs Period B `>= 2026-10-19`）。所有 t 统计量均做 Newey-West 修正与分块 Bootstrap，所有组合收益同时报告 `0 / 5 / 10 / 20 bps` 双边扣费结果与 `lag=0` / `lag=1` 对照。
