# 商品期货基本面因子总纲：单品种内生框架 / 跨品种与主客耦合 × 分析师框架维度

冻结版本：`fundamental-factor-harness-v1`（2026-12-01）。机器目录见 [factor-atlas.json](factor-atlas.json)，实验协议见 [PROTOCOL.md](PROTOCOL.md)。

当前登记 **5 个基线对照因子** 与 **28 个新基本面候选因子**（共 33 个正式定义键，分属 4 大框架纵轴 × 2 大对象横轴）。所有目录位置仅表达经济学与分析师框架归属，不预设预测有效性或独立增量。

## 二维分类矩阵

| 纵轴：分析师框架维度 | 横轴 A：`single_product`（单品种内生框架） | 横轴 B：`cross_and_coupled`（跨品种产业链 / 主客观耦合） |
| --- | --- | --- |
| **01 供需与库存平衡** (`supply_demand_inventory`) | `F01_supply_tightness`（供给松紧度）<br>`F02_demand_strength`（需求强弱度）<br>`F03_inventory_draw_pressure`（库存去库压力）<br>`F07_sdi_fundamental_balance`（供需库存三支柱合成）<br>`F08_pillar_resonance_breadth`（多支柱共振广度）<br>`F22_obj_facts_inventory_draw`（研报客观事实去库方向） | `F17_reality_expectation_resonance`（月差现实×SDI预期共振）<br>`F18_expectation_curve_gap`（SDI预期与期限结构背离）<br>`F24_chain_upstream_cost_push`（产业链上游紧缩传导）<br>`F25_chain_downstream_demand_pull`（产业链下游需求拉动）<br>`F26_product_attention_weighted_sdi`（品种自适应注意力加权基本面） |
| **02 成本、利润与基差估值** (`cost_valuation_basis`) | `F04_cost_profit_support`（成本支撑与利润估值）<br>`F05_basis_structure_view`（主观基差与结构判断）<br>`F23_obj_facts_basis_strength`（研报客观事实基差强弱） | `F19_narrative_price_divergence`（基本面叙事与价格背离）<br>`F20_cost_floor_margin`（成本支撑×超跌安全边际） |
| **03 预期结构、分歧与拐点** (`expectation_structure`) | `F09_logic_conclusion_gap`（基本面逻辑与价格结论背离）<br>`F10_horizon_term_slope`（短周期 vs 中长周期预期斜率）<br>`F11_long_horizon_anchor`（中长期基本面锚）<br>`F13a_hedged_caution_ratio`（犹疑/对冲措辞占比）<br>`F13b_conviction_weighted_sdi`（确信度加权供需库存分）<br>`F15_sdi_revision_impulse`（供需库存边际改善脉冲）<br>`F16_institution_disagreement_sdi`（机构间基本面逻辑分歧） | —（跨品种预期差并入 01/02 耦合项，不重复造别名） |
| **04 政策、风险与交易行为** (`policy_risk_behavior`) | `F06_policy_macro_impulse`（政策与宏观驱动）<br>`F12_actionable_strategy_tilt`（可执行策略净倾向）<br>`F14a_risk_watch_asymmetry`（风险警戒多空不对称度）<br>`F14b_risk_crowding_share`（风险警示占比/拥挤度） | `F21_oi_fundamental_confirm`（资金增仓×基本面验证） |

## 独立基线对照区（不计入新因子）

| 基线 Key | 类别 | 角色说明 |
| --- | --- | --- |
| `B01_conclusion_score` | 现有主观基线 | 5日因果衰减机构投票价格结论得分（对应 `digest_v2` 现有主分） |
| `B02_conclusion_ema20` | 现有主观基线 | 20日因果 EMA 价格结论得分（对应现有 NHCI 回测信号） |
| `B03_market_mom_5d` | 客观行情基线 | 5日展期调整连续收益动量 |
| `B04_market_mom_20d` | 客观行情基线 | 20日展期调整连续收益动量 |
| `B05_obj_roll_yield` | 客观结构基线 | 近远月年化展期收益（Backwardation > 0, Contango < 0） |

## 口径边界声明

1. `F01`–`F06` 均采用「5 个自然日内符合 PIT 截点的同机构去重投票 + 指数时间衰减（半衰期 3 自然日）」构造日频连续序列，防止单日无研报造成过度稀疏；若 5 日内无任何符合条件观点，严格输出缺失而非填 0。
2. `F22`、`F23` 消费 `digest_v2_facts` 客观事实表；由于当前客观事实表主要覆盖 `2026-10` 至 `2026-11`，其覆盖率与有效日期区间在结果报告中独立列示，不与全期覆盖因子混用不同分母。
3. 产业链图谱（`F24`、`F25`）基于中国商品期货标准上下游工艺关系（黑色煤焦矿钢、有色氧化铝-铝、新能源工业硅-多晶硅、能化原油-下游化工、农产品大豆-粕油等）显式声明并冻结在源码中，不依据事后收益增删边。
