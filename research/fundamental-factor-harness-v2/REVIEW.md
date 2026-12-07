# 商品期货基本面因子逐项验收台账（v2）

仿照 `cross_arb_symbol_select_research/research/l1-literature-compute-v1/REVIEW.md` 规范，本台账明确区分「目录登记 / 历史覆盖 / 预测增量 / 候选取舍」，保留所有失败与冗余证据，不按事后收益悄悄删改定义。

机器清单见 [candidate-review.json](candidate-review.json)，完整数值见 [RESULTS.md](RESULTS.md)。

| 因子 Key | 中文名 | 类别 | 裁定状态 | 核查理由 |
| --- | --- | --- | --- | --- |
| `B01_conclusion_score` | 价格结论得分(5日衰减) | `baseline` | `baseline_control` | 基线参照组，不计入新因子候选 |
| `B02_conclusion_ema20` | 价格结论20日因果EMA | `baseline` | `baseline_control` | 基线参照组，不计入新因子候选 |
| `B03_market_mom_5d` | 5日展期调整动量 | `baseline` | `baseline_control` | 基线参照组，不计入新因子候选 |
| `B04_market_mom_20d` | 20日展期调整动量 | `baseline` | `baseline_control` | 基线参照组，不计入新因子候选 |
| `B05_obj_roll_yield` | 客观年化展期收益(近远月斜率) | `baseline` | `baseline_control` | 基线参照组，不计入新因子候选 |
| `F01_supply_tightness` | 供给端松紧度 | `supply_demand_inventory` | `defensive_or_regime` | 线性IC偏弱(+0.0111)，但极端回撤区分度 Q1-Q5=-4.2%，更适合作为风控/状态过滤器而非单因子多空 |
| `F02_demand_strength` | 需求端强弱度 | `supply_demand_inventory` | `promising_candidate` | 5日截面IC=-0.0955(NW-t=-4.17)，残差IC=-0.0656(t=-2.76)，前后半段同向且lag=1稳健（注意：经验方向与先验假设相反，需经济学复核！） |
| `F03_inventory_draw_pressure` | 库存去库压力 | `supply_demand_inventory` | `sector_specific` | 全市场截面偏弱(+0.0321)，但在局部板块显著：新能源(-0.24,n=3) |
| `F04_cost_profit_support` | 成本支撑与利润估值 | `cost_valuation_basis` | `sector_specific` | 全市场截面偏弱(-0.0108)，但在局部板块显著：贵金属(-0.14,n=4), 黑色(-0.23,n=8) |
| `F05_basis_structure_view` | 主观基差与月差结构判断 | `cost_valuation_basis` | `rejected_no_signal` | 全期5日截面IC=+0.0157(NW-t=0.37)，残差IC=-0.0023，扣10bp夏普=-0.19，当前样本未见有效信号 |
| `F06_policy_macro_impulse` | 政策与宏观驱动脉冲 | `policy_risk_behavior` | `sector_specific` | 全市场截面偏弱(+0.0155)，但在局部板块显著：能化(+0.13,n=3), 黑色(-0.14,n=4) |
| `F07_sdi_fundamental_balance` | 供需库存三支柱平衡分(SDI) | `supply_demand_inventory` | `defensive_or_regime` | 线性IC偏弱(-0.0088)，但极端回撤区分度 Q1-Q5=-4.6%，更适合作为风控/状态过滤器而非单因子多空 |
| `F08_pillar_resonance_breadth` | 四支柱基本面共振广度 | `supply_demand_inventory` | `defensive_or_regime` | 线性IC偏弱(+0.0095)，但极端回撤区分度 Q1-Q5=-3.7%，更适合作为风控/状态过滤器而非单因子多空 |
| `F09_logic_conclusion_gap` | 基本面逻辑与价格结论背离 | `expectation_structure` | `sector_specific` | 全市场截面偏弱(+0.0335)，但在局部板块显著：化工(+0.17,n=15), 有色(+0.13,n=8), 黑色(+0.29,n=8) |
| `F10_horizon_term_slope` | 预期期限结构斜率(短周期-中长周期) | `expectation_structure` | `sector_specific` | 全市场截面偏弱(+0.0501)，但在局部板块显著：新能源(-0.25,n=3), 有色(-0.13,n=8), 贵金属(-0.34,n=4) |
| `F11_long_horizon_anchor` | 中长期基本面锚 | `expectation_structure` | `sector_specific` | 全市场截面偏弱(-0.0443)，但在局部板块显著：新能源(-0.21,n=3), 能化(+0.16,n=8), 黑色(-0.17,n=8) |
| `F12_actionable_strategy_tilt` | 可执行交易策略净倾向 | `policy_risk_behavior` | `orthogonal_alpha_candidate` | 原始IC温和(+0.0087)，但剔除基线后正交残差IC=+0.0555(NW-t=+1.92)，具备组合分散增量 |
| `F13a_hedged_caution_ratio` | 犹疑与对冲措辞占比 | `expectation_structure` | `promising_candidate` | 5日截面IC=-0.0982(NW-t=-2.11)，残差IC=-0.0605(t=-1.58)，前后半段同向且lag=1稳健（与先验假设同向） |
| `F13b_conviction_weighted_sdi` | 确信度加权供需库存分 | `expectation_structure` | `sector_specific` | 全市场截面偏弱(-0.0139)，但在局部板块显著：新能源(-0.39,n=3), 黑色(-0.13,n=8) |
| `F14a_risk_watch_asymmetry` | 风险警戒多空不对称度 | `policy_risk_behavior` | `sector_specific` | 全市场截面偏弱(+0.0324)，但在局部板块显著：黑色(+0.13,n=8) |
| `F14b_risk_crowding_share` | 风险提示占比(拥挤/警戒度) | `policy_risk_behavior` | `promising_candidate` | 5日截面IC=-0.0684(NW-t=-3.65)，残差IC=-0.0616(t=-3.49)，前后半段同向且lag=1稳健（与先验假设同向） |
| `F15_sdi_revision_impulse` | 供需库存边际改善脉冲 | `expectation_structure` | `defensive_or_regime` | 线性IC偏弱(-0.0069)，但极端回撤区分度 Q1-Q5=-4.7%，更适合作为风控/状态过滤器而非单因子多空 |
| `F16_institution_disagreement_sdi` | 机构间基本面逻辑分歧度 | `expectation_structure` | `orthogonal_alpha_candidate` | 原始IC温和(+0.0049)，但剔除基线后正交残差IC=+0.0269(NW-t=+1.60)，具备组合分散增量 |
| `F17_reality_expectation_resonance` | 现实(月差)×预期(SDI)共振 | `supply_demand_inventory` | `sector_specific` | 全市场截面偏弱(+0.0326)，但在局部板块显著：化工(-0.15,n=15), 新能源(-0.26,n=3), 贵金属(-0.20,n=4) |
| `F18_expectation_curve_gap` | 基本面预期与期限结构背离 | `supply_demand_inventory` | `promising_candidate` | 5日截面IC=-0.0508(NW-t=-1.74)，残差IC=+0.0205(t=0.89)，前后半段同向且lag=1稳健（注意：经验方向与先验假设相反，需经济学复核！） |
| `F19_narrative_price_divergence` | 基本面叙事与价格走势背离 | `cost_valuation_basis` | `sector_specific` | 全市场截面偏弱(-0.0060)，但在局部板块显著：黑色(+0.14,n=8) |
| `F20_cost_floor_margin` | 成本支撑×超跌安全边际 | `cost_valuation_basis` | `rejected_no_signal` | 全期5日截面IC=-0.0408(NW-t=-1.28)，残差IC=+0.0114，扣10bp夏普=-1.35，当前样本未见有效信号 |
| `F21_oi_fundamental_confirm` | 资金增仓×基本面验证 | `policy_risk_behavior` | `sector_specific` | 全市场截面偏弱(-0.0013)，但在局部板块显著：黑色(-0.20,n=8) |
| `F22_obj_facts_inventory_draw` | 研报客观事实去库方向 | `supply_demand_inventory` | `exploratory_watch` | 全期5日IC=-0.0627(NW-t=-1.98)，但前后半段或lag=1衰减明显，列为观察候选待长历史复验（注意：经验方向与先验假设相反，需经济学复核！） |
| `F23_obj_facts_basis_strength` | 研报客观事实基差强弱 | `cost_valuation_basis` | `defensive_or_regime` | 线性IC偏弱(-0.0213)，但极端回撤区分度 Q1-Q5=+11.0%，更适合作为风控/状态过滤器而非单因子多空 |
| `F24_chain_upstream_cost_push` | 产业链上游紧缩/成本推升传导 | `supply_demand_inventory` | `sector_specific` | 全市场截面偏弱(+0.0186)，但在局部板块显著：能化(+0.42,n=5), 黑色(-0.16,n=4) |
| `F25_chain_downstream_demand_pull` | 产业链下游需求与利润拉动 | `supply_demand_inventory` | `sector_specific` | 全市场截面偏弱(-0.0315)，但在局部板块显著：黑色(-0.22,n=5) |
| `F26_product_attention_weighted_sdi` | 按品种因果注意力加权基本面合成 | `supply_demand_inventory` | `sector_specific` | 全市场截面偏弱(+0.0043)，但在局部板块显著：农产品(-0.12,n=19), 新能源(-0.35,n=3), 贵金属(-0.29,n=4) |
| `F09z_logic_gap_ts_z` | 基本面逻辑-结论背离(单品种时序Z) | `expectation_structure` | `sector_specific` | 全市场截面偏弱(+0.0355)，但在局部板块显著：有色(+0.19,n=8), 黑色(+0.19,n=8) |
| `F07z_sdi_ts_z` | 供需库存平衡SDI(单品种时序Z) | `supply_demand_inventory` | `orthogonal_alpha_candidate` | 原始IC温和(+0.0270)，但剔除基线后正交残差IC=+0.0344(NW-t=+1.58)，具备组合分散增量 |
| `F22b_facts_operating_rate_chg` | 研报客观事实开工率变动 | `supply_demand_inventory` | `orthogonal_alpha_candidate` | 原始IC温和(-0.0960)，但剔除基线后正交残差IC=-0.0885(NW-t=-1.50)，具备组合分散增量 |
| `F23b_facts_profit_margin_dir` | 研报客观事实产业利润方向 | `cost_valuation_basis` | `exploratory_watch` | 全期5日IC=-0.1009(NW-t=-2.64)，但前后半段或lag=1衰减明显，列为观察候选待长历史复验（注意：经验方向与先验假设相反，需经济学复核！） |
| `O01_opt_atm_iv` | 期权平值隐含波动率(ATM IV) | `policy_risk_behavior` | `orthogonal_alpha_candidate` | 原始IC温和(-0.0029)，但剔除基线后正交残差IC=-0.0653(NW-t=-1.64)，具备组合分散增量 |
| `O02_opt_iv_rv_spread` | 期权波动率风险溢价(VRP = IV - RV20) | `policy_risk_behavior` | `defensive_or_regime` | 线性IC偏弱(+0.0068)，但极端回撤区分度 Q1-Q5=-13.1%，更适合作为风控/状态过滤器而非单因子多空 |
| `O03_opt_rr25_skew` | 期权25D风险逆转偏度(Call IV - Put IV) | `supply_demand_inventory` | `promising_candidate` | 5日截面IC=-0.0790(NW-t=-2.50)，残差IC=-0.0174(t=-0.78)，前后半段同向且lag=1稳健（注意：经验方向与先验假设相反，需经济学复核！） |
| `O04_opt_pcr_oi` | 期权持仓量看跌看涨比(log PCR OI) | `policy_risk_behavior` | `orthogonal_alpha_candidate` | 原始IC温和(+0.1162)，但剔除基线后正交残差IC=+0.0722(NW-t=+2.31)，具备组合分散增量 |
| `O05_opt_pcr_vol` | 期权成交量看跌看涨比(log PCR Vol) | `policy_risk_behavior` | `promising_candidate` | 5日截面IC=+0.0570(NW-t=+1.73)，残差IC=+0.0160(t=0.94)，前后半段同向且lag=1稳健（注意：经验方向与先验假设相反，需经济学复核！） |
| `O06_opt_oi_chg_skew_5d` | 期权5日看涨vs看跌增仓偏度 | `policy_risk_behavior` | `defensive_or_regime` | 线性IC偏弱(+0.0067)，但极端回撤区分度 Q1-Q5=+4.3%，更适合作为风控/状态过滤器而非单因子多空 |
| `O07_opt_butterfly_tail` | 期权蝶式尾部凸度(Butterfly) | `policy_risk_behavior` | `rejected_no_signal` | 全期5日截面IC=+0.0007(NW-t=0.02)，残差IC=-0.0094，扣10bp夏普=-0.59，当前样本未见有效信号 |
| `M01_fut_large_imbal_5d` | 期货主力5日大单净买入占比 | `policy_risk_behavior` | `orthogonal_alpha_candidate` | 原始IC温和(-0.0175)，但剔除基线后正交残差IC=-0.0519(NW-t=-2.14)，具备组合分散增量 |
| `M02_fut_smart_vs_retail_5d` | 期货大单vs小单资金背离(5日) | `policy_risk_behavior` | `promising_candidate` | 5日截面IC=+0.0625(NW-t=+2.16)，残差IC=+0.0482(t=3.09)，前后半段同向且lag=1稳健（与先验假设同向） |
| `C01_skew_sdi_resonance` | 期权偏度×供需基本面共振 | `supply_demand_inventory` | `exploratory_watch` | 全期5日IC=-0.0565(NW-t=-1.82)，但前后半段或lag=1衰减明显，列为观察候选待长历史复验（注意：经验方向与先验假设相反，需经济学复核！） |
| `C02_caution_iv_risk_regime` | 分析师犹疑风险×期权VRP三重警戒 | `policy_risk_behavior` | `promising_candidate` | 5日截面IC=-0.0791(NW-t=-2.19)，残差IC=-0.0559(t=-1.70)，前后半段同向且lag=1稳健（与先验假设同向） |
| `C03_sdi_large_flow_confirm` | 供需基本面×期货大单资金确认 | `policy_risk_behavior` | `orthogonal_alpha_candidate` | 原始IC温和(-0.0350)，但剔除基线后正交残差IC=-0.0374(NW-t=-1.50)，具备组合分散增量 |
| `C04_skew_minus_consensus_gap` | 期权偏度领先分析师共识预期差 | `expectation_structure` | `sector_specific` | 全市场截面偏弱(-0.0137)，但在局部板块显著：新能源(+0.27,n=3), 有色(+0.12,n=8), 黑色(+0.13,n=8) |
