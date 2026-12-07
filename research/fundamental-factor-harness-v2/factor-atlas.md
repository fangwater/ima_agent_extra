# 商品期货基本面因子总纲 v2：主观框架 × 客观事实 × 期权1分钟 × 期货1分钟资金流

冻结版本：`fundamental-factor-harness-v2`（2026-12-01，含 v2.1 结算价 VWAP 与同步 14:59 标的价格口径纠正）。交互网页入口：[web/index.html](web/index.html)，机器目录：[factor-atlas.json](factor-atlas.json)，实验协议：[PROTOCOL.md](PROTOCOL.md)。

当前共登记 **50 个正式定义键**（**5 个独立基线对照** + **45 个新候选因子**），在 v1 的 28 个研报/月差/产业链因子基础上，新增 **17 个 v2 因子**：
- **2 个单品种时序 Z-score 释放因子**：`F09z_logic_gap_ts_z`、`F07z_sdi_ts_z`
- **2 个研报客观事实扩展因子**：`F22b_facts_operating_rate_chg`、`F23b_facts_profit_margin_dir`
- **7 个商品期权 1 分钟 Black-76 隐含信息因子**：`O01_opt_atm_iv`、`O02_opt_iv_rv_spread`、`O03_opt_rr25_skew`、`O04_opt_pcr_oi`、`O05_opt_pcr_vol`、`O06_opt_oi_chg_skew_5d`、`O07_opt_butterfly_tail`
- **2 个期货 1 分钟主力资金流因子**：`M01_fut_large_imbal_5d`、`M02_fut_smart_vs_retail_5d`
- **4 个主观 × 期权 × 资金流耦合因子**：`C01_skew_sdi_resonance`、`C02_caution_iv_risk_regime`、`C03_sdi_large_flow_confirm`、`C04_skew_minus_consensus_gap`

## 口径纠正说明（v2.1 关键核查）

在 v2 首轮试算后，我们通过 `lag=0` vs `lag=1` 衰减诊断发现：`cn_futures_data/roll/result/*_eod.csv` 与 `*_continuous_price.csv` 的 `close / raw_close` 实际为**日结算价（全天成交 VWAP）**而非 15:00 收盘价。若未修正：
1. 以日结算价作为标的期货价 $F$ 与 14:59 期权收盘价求解 Black-76 IV，会把 $(F_{14:59} - \text{Settle})$ 的尾盘涨跌错误映射进 `O03_opt_rr25_skew`；
2. 以结算价到结算价收益作 `lag=0` 标签，会把 $t-1$ 尾盘已发生涨跌泄漏进 $t$ 日收益。

因此 v2.1 全部结果统一采用：**同步 14:59 期货收盘价求期权 IV/Skew**（且要求期权当日有成交量），并采用**真实可执行 14:59-to-14:59 同合约收益**计算所有回测标签与动量/波动率基线。详见 [PROTOCOL.md](PROTOCOL.md) 与 [RESULTS.md](RESULTS.md)。
