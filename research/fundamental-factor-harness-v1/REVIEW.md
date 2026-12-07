# 商品期货基本面因子逐项验收台账（v1）

仿照 `cross_arb_symbol_select_research/research/l1-literature-compute-v1/REVIEW.md` 规范，本台账明确区分「目录登记 / 历史覆盖 / 预测增量 / 候选取舍」，保留所有失败与冗余证据，不按事后收益悄悄删改定义。

机器清单见 [candidate-review.json](candidate-review.json)，完整数值见 [RESULTS.md](RESULTS.md)。

| 因子 Key | 中文名 | 类别 | 裁定状态 | 核查理由 |
| --- | --- | --- | --- | --- |
| `B01_conclusion_score` | 价格结论得分(5日衰减) | `baseline` | `baseline_control` | 基线参照组，不计入新因子候选 |
| `B02_conclusion_ema20` | 价格结论20日因果EMA | `baseline` | `baseline_control` | 基线参照组，不计入新因子候选 |
| `B03_market_mom_5d` | 5日展期调整动量 | `baseline` | `baseline_control` | 基线参照组，不计入新因子候选 |
| `B04_market_mom_20d` | 20日展期调整动量 | `baseline` | `baseline_control` | 基线参照组，不计入新因子候选 |
| `B05_obj_roll_yield` | 客观年化展期收益(近远月斜率) | `baseline` | `baseline_control` | 基线参照组，不计入新因子候选 |
| `F01_supply_tightness` | 供给端松紧度 | `supply_demand_inventory` | `sector_specific` | 全市场截面偏弱(-0.0113)，但在局部板块显著：新能源(-0.36,n=3), 贵金属(-0.15,n=4) |
| `F02_demand_strength` | 需求端强弱度 | `supply_demand_inventory` | `promising_candidate` | 5日截面IC=-0.1054(NW-t=-4.60)，残差IC=-0.0754(t=-3.34)，前后半段同向且lag=1稳健（注意：经验方向与先验假设相反，需经济学复核！） |
| `F03_inventory_draw_pressure` | 库存去库压力 | `supply_demand_inventory` | `sector_specific` | 全市场截面偏弱(+0.0227)，但在局部板块显著：新能源(-0.30,n=3) |
| `F04_cost_profit_support` | 成本支撑与利润估值 | `cost_valuation_basis` | `defensive_or_regime` | 线性IC偏弱(-0.0120)，但极端回撤区分度 Q1-Q5=-3.5%，更适合作为风控/状态过滤器而非单因子多空 |
| `F05_basis_structure_view` | 主观基差与月差结构判断 | `cost_valuation_basis` | `rejected_no_signal` | 全期5日截面IC=+0.0112(NW-t=0.27)，残差IC=-0.0000，扣10bp夏普=0.04，当前样本未见有效信号 |
| `F06_policy_macro_impulse` | 政策与宏观驱动脉冲 | `policy_risk_behavior` | `sector_specific` | 全市场截面偏弱(-0.0026)，但在局部板块显著：能化(+0.17,n=3), 黑色(-0.19,n=4) |
| `F07_sdi_fundamental_balance` | 供需库存三支柱平衡分(SDI) | `supply_demand_inventory` | `sector_specific` | 全市场截面偏弱(-0.0293)，但在局部板块显著：新能源(-0.42,n=3), 贵金属(-0.18,n=4) |
| `F08_pillar_resonance_breadth` | 四支柱基本面共振广度 | `supply_demand_inventory` | `sector_specific` | 全市场截面偏弱(-0.0057)，但在局部板块显著：新能源(-0.23,n=3), 贵金属(-0.18,n=4) |
| `F09_logic_conclusion_gap` | 基本面逻辑与价格结论背离 | `expectation_structure` | `sector_specific` | 全市场截面偏弱(+0.0234)，但在局部板块显著：化工(+0.17,n=15), 有色(+0.15,n=8), 黑色(+0.30,n=8) |
| `F10_horizon_term_slope` | 预期期限结构斜率(短周期-中长周期) | `expectation_structure` | `sector_specific` | 全市场截面偏弱(+0.0420)，但在局部板块显著：新能源(-0.24,n=3), 有色(-0.14,n=8), 贵金属(-0.34,n=4) |
| `F11_long_horizon_anchor` | 中长期基本面锚 | `expectation_structure` | `sector_specific` | 全市场截面偏弱(-0.0450)，但在局部板块显著：新能源(-0.27,n=3), 能化(+0.14,n=8), 黑色(-0.17,n=8) |
| `F12_actionable_strategy_tilt` | 可执行交易策略净倾向 | `policy_risk_behavior` | `orthogonal_alpha_candidate` | 原始IC温和(+0.0015)，但剔除基线后正交残差IC=+0.0486(NW-t=+1.76)，具备组合分散增量 |
| `F13a_hedged_caution_ratio` | 犹疑与对冲措辞占比 | `expectation_structure` | `promising_candidate` | 5日截面IC=-0.1038(NW-t=-2.11)，残差IC=-0.0718(t=-1.79)，前后半段同向且lag=1稳健（与先验假设同向） |
| `F13b_conviction_weighted_sdi` | 确信度加权供需库存分 | `expectation_structure` | `sector_specific` | 全市场截面偏弱(-0.0331)，但在局部板块显著：新能源(-0.43,n=3), 黑色(-0.14,n=8) |
| `F14a_risk_watch_asymmetry` | 风险警戒多空不对称度 | `policy_risk_behavior` | `sector_specific` | 全市场截面偏弱(+0.0222)，但在局部板块显著：有色(-0.13,n=8), 黑色(+0.12,n=8) |
| `F14b_risk_crowding_share` | 风险提示占比(拥挤/警戒度) | `policy_risk_behavior` | `promising_candidate` | 5日截面IC=-0.0660(NW-t=-3.32)，残差IC=-0.0565(t=-2.87)，前后半段同向且lag=1稳健（与先验假设同向） |
| `F15_sdi_revision_impulse` | 供需库存边际改善脉冲 | `expectation_structure` | `defensive_or_regime` | 线性IC偏弱(-0.0087)，但极端回撤区分度 Q1-Q5=-5.9%，更适合作为风控/状态过滤器而非单因子多空 |
| `F16_institution_disagreement_sdi` | 机构间基本面逻辑分歧度 | `expectation_structure` | `orthogonal_alpha_candidate` | 原始IC温和(+0.0110)，但剔除基线后正交残差IC=+0.0261(NW-t=+1.82)，具备组合分散增量 |
| `F17_reality_expectation_resonance` | 现实(月差)×预期(SDI)共振 | `supply_demand_inventory` | `defensive_or_regime` | 线性IC偏弱(+0.0144)，但极端回撤区分度 Q1-Q5=+5.6%，更适合作为风控/状态过滤器而非单因子多空 |
| `F18_expectation_curve_gap` | 基本面预期与期限结构背离 | `supply_demand_inventory` | `promising_candidate` | 5日截面IC=-0.0600(NW-t=-1.86)，残差IC=+0.0081(t=0.37)，前后半段同向且lag=1稳健（注意：经验方向与先验假设相反，需经济学复核！） |
| `F19_narrative_price_divergence` | 基本面叙事与价格走势背离 | `cost_valuation_basis` | `sector_specific` | 全市场截面偏弱(-0.0230)，但在局部板块显著：贵金属(+0.12,n=4), 黑色(+0.13,n=8) |
| `F20_cost_floor_margin` | 成本支撑×超跌安全边际 | `cost_valuation_basis` | `rejected_no_signal` | 全期5日截面IC=-0.0398(NW-t=-1.12)，残差IC=+0.0047，扣10bp夏普=-2.16，当前样本未见有效信号 |
| `F21_oi_fundamental_confirm` | 资金增仓×基本面验证 | `policy_risk_behavior` | `sector_specific` | 全市场截面偏弱(-0.0072)，但在局部板块显著：黑色(-0.21,n=8) |
| `F22_obj_facts_inventory_draw` | 研报客观事实去库方向 | `supply_demand_inventory` | `exploratory_watch` | 全期5日IC=-0.0639(NW-t=-1.72)，但前后半段或lag=1衰减明显，列为观察候选待长历史复验（注意：经验方向与先验假设相反，需经济学复核！） |
| `F23_obj_facts_basis_strength` | 研报客观事实基差强弱 | `cost_valuation_basis` | `defensive_or_regime` | 线性IC偏弱(-0.0240)，但极端回撤区分度 Q1-Q5=+12.0%，更适合作为风控/状态过滤器而非单因子多空 |
| `F24_chain_upstream_cost_push` | 产业链上游紧缩/成本推升传导 | `supply_demand_inventory` | `defensive_or_regime` | 线性IC偏弱(+0.0233)，但极端回撤区分度 Q1-Q5=-3.8%，更适合作为风控/状态过滤器而非单因子多空 |
| `F25_chain_downstream_demand_pull` | 产业链下游需求与利润拉动 | `supply_demand_inventory` | `defensive_or_regime` | 线性IC偏弱(-0.0510)，但极端回撤区分度 Q1-Q5=-3.7%，更适合作为风控/状态过滤器而非单因子多空 |
| `F26_product_attention_weighted_sdi` | 按品种因果注意力加权基本面合成 | `supply_demand_inventory` | `sector_specific` | 全市场截面偏弱(-0.0181)，但在局部板块显著：新能源(-0.40,n=3), 贵金属(-0.28,n=4), 黑色(-0.15,n=8) |
