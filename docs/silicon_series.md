# 库存曲线、原页证据和订正

[打开实时只读界面](http://172.16.30.38:8786/) · [系列列表JSON](http://172.16.30.38:8786/api/series)

当前默认列表为28条来源限定系列、1622个系列日期节点、1833次来源引用，保留4处同日值冲突。日期节点不是独立市场观测数：同日同口径同值合并引用，重复报告仍保留各自来源。统计日期轴与报告披露日期轴分开，库存总量、周度变化、厂库、港口和仓单不互相拼接。

SMM公开历史完整抓取17页328篇，共406候选；其中396条接受入库，9条非周度基准变化及1条日期异常仅归档，不画成周线。125总量、272周变化、9非周变化是抓取候选数，不能当作已接受数量。最早可用数字为2020-09-04披露快照，明确统计日最早2020-12-18；目录虽到2020-01-17，不能据此宣称1月有公开库存数字。

GFEX入库1209条仓单观测（工业硅820、多晶硅389），单位为手；另有14982个独立合约日保存于独立表，保留原始OHLC、结算、合法0与缺失NULL，不塞入库存指标下拉，也不构造主连。8份官方年度CSV原字节及带异常标签的候选包可从[固定下载入口](http://172.16.30.38:8786/api/history/download)获取，[清单](http://172.16.30.38:8786/api/history/manifest)保留来源和SHA。

范围按原文保留，明确写出的交割仓库分项与仅提及交割库、口径待核的系列分开；旧误标签组已退役，历史仍可追溯。工业硅仓单2023-12-01官方缺口不补0，HTTP数据与实际SVG均断开，12月4日节点标记`break_before=true`。原目录2929报告/2793文件、671条硅档案/54来源及185条既有标准观测保持不变。数据库与前端最终凭据分别为 `data/agent/silicon_archive/history_final_receipt.json`、`tmp/frontend-check/history-receipt.json`。

## 首批系列历史快照

以下8系列、49个系列日期节点、60次来源引用是完整历史采集前的快照，不是当前总量。

| 系列 | 日期节点 | 时间与范围限制 |
| --- | ---: | --- |
| 东证转引SMM工业硅社会库存 | 2 | 原文10月29日41.4、11月5日40.8万吨；2026年取自研报封面，推定依据保留，非官网绝对值确认 |
| 华泰转引SMM主要地区社会库存 | 1 | 原文10月22日42万吨；“主要地区”范围独立，不无条件合入其他泛称社会库存 |
| 华泰转引SMM周度社会库存 | 1 | 原文10月29日41.4万吨；未复述样本范围，单独保留 |
| 光大工业硅社库合计披露快照 | 6 | 横轴是实际报告日期；日度监测列头不当作库存统计日，综合来源未逐行归属 |
| 光大多晶硅表内社库合计披露快照 | 6 | 原表该行与厂库行同值，定义待核，不宣称独立全社会总库存 |
| 大越工业硅社会库存披露快照 | 8 | 原始来源和统计期不明，不能当作已核周度统计序列 |
| SMM未登录公开预览：主要地区社会库存总量 | 5 | 2026-06-11为56、06-18为55.9、06-25为55.6、07-02及07-09均55.3万吨，均登录提示前明确公开 |
| SMM未登录公开预览：周环比变动 | 20 | 减少规范为负、增加为正、持平为0；原幅度、原句与规范化规则同时保留，不反推后续总库存 |

公开数据通过原始URL、抓取时间、HTML内容SHA和不可变清洗快照追踪；正文只写月日时，年份来自同一公开文章发布时间并明确记录。首批20篇公开预览中只有5篇公开绝对总量；这是首目录快照，后续328篇历史采集及396条接受结果见上文。未公开日期的总量不补读或倒推。网络公开可读不等于完整数据库免费API。研报转引的10—11月绝对总量仍未获官网公开总量验证。所有来源都是可对比、可订正的信息offer，不认证市场真实性。

每个节点可追溯到具体档案版本、原SHA、物理页、原句及裁图/整页。`date_basis` 分别记录明确统计月日、研报年份推定或报告披露日。来源、范围、单位和轴类型进入系列身份；缺样本/方法时以 source_scoped 保存，不冒充跨源标准化。无标签曲线不读数，未给统计日不拿报告日补齐，缺周不插值。

## 读取与维护

`agent.silicon_series.list_series(connection=None)` 默认只列各code最高版本，排除明确退役版本；`read_series(uuid, connection=None)` 保留指定历史UUID读取。两者可复用只读PG连接，不执行DDL或写缓存。原正减少量14点原型已经退役，仍能按历史UUID读取，并返回 `is_current_version=false`。

维护文件为 `data/agent/silicon_archive/inventory_series_maintenance.json`，明确的事务命令如下：

```bash
export TMPDIR=/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/tmp
.venv-agent/bin/python -m agent.silicon_series data/agent/silicon_archive/inventory_series_maintenance.json
.venv-agent/bin/python -m agent.silicon_series data/agent/silicon_archive/inventory_series_maintenance.json --apply
```

无 `--apply` 完整验证后回滚。首批维护文件重复提交曾复用全部60次引用，新增0；完整历史入库验收见上文历史回执。不同值保留为同日不同版本，默认形成冲突缺口，不平均、不以最后写入覆盖。新来源或口径改变需新系列/版本，不能替换原引用。

## 显式订正CLI（网页与HTTP仍只读）

订正要求 actor、reason，目标必须同一series、同一日期。原值和原引用不可删，审计逐项保存old/new状态、操作、操作者、理由和时间。`--request-id` 是幂等键：同一请求重试复用原事件；同一键改内容会拒绝。无 `--apply` 只预演，以下命令没有在生产执行。

```bash
inventory_series_id=2bcaa94a-b429-5d2c-a83e-203a9f457bde
inventory_value_id=e1b04afd-9556-567a-b4ac-afe3719656bb

# 选择同日当前采用值（只是来源采用决定，不认证市场事实）
.venv-agent/bin/python -m agent.silicon_series correct "$inventory_series_id" 2026-10-29 \
  --action select_value --value-id "$inventory_value_id" \
  --actor local-reviewer --reason '核对原页后的来源采用决定' \
  --request-id 11111111-1111-4111-8111-111111111111

# 撤回该值，原值/引用和之前的选择审计继续可查
.venv-agent/bin/python -m agent.silicon_series correct "$inventory_series_id" 2026-10-29 \
  --action retract_value --value-id "$inventory_value_id" \
  --actor local-reviewer --reason '撤回当前采用，等待重新核对' \
  --request-id 22222222-2222-4222-8222-222222222222

# 解除选择，不恢复已经撤回的值；唯一值也不会自动回来
.venv-agent/bin/python -m agent.silicon_series correct "$inventory_series_id" 2026-10-29 \
  --action clear_selection --actor local-reviewer --reason '解除先前采用决定' \
  --request-id 33333333-3333-4333-8333-333333333333
```

要提交某条真实审核操作才添加 `--apply`。`restore_value` 可显式恢复撤回值；单条引用也有 `retract_citation / restore_citation`，使用 `--citation-id`。撤回状态与选择状态独立，因此 clear_selection 不会重新选回被撤回的唯一值；全部来源撤回时节点保持缺口。

读接口每节点返回 `current_selection`、全部 `variants/citations` 及 `correction_history`。值/引用分别带active/status，网页只展示，不提供写入入口。渲染只使用节点当前 `value`，不能用历史variant补回null。冲突、选择、撤回及解除选择均可追踪。

## 实际验证

完整历史最终回执 `data/agent/silicon_archive/history_final_receipt.json` 记录当前28系列/1622日期节点/1833引用/4冲突、SMM396条接受、GFEX1209仓单及14982合约日；重复导入新增0，原档案与目录计数保持不变。11项专项隔离测试及单独升版撤回测试通过；生产订正事件0、测试系列残留0。真实前端图线、缺口与来源展示凭据为 `tmp/frontend-check/history-receipt.json`。

首批历史回执 `data/agent/silicon_archive/series_final_receipt.json` 保存当时HTTP与PG回读：8/49/60、公开总量5、变动20、重复60引用复用，生产订正事件0。7项专项测试均在隔离回滚事务或本地临时快照中验证：select→retract→release不复活、引用撤回恢复、冲突选择、跨日期/系列拒绝、请求幂等与碰撞拒绝、预演回滚、来源日期错误拒绝、登录门槛及公开数值逐项检查。生产未造修订值或修订事件。

原档案仍671条，原catalog2929报告/2793唯一PDF、原观测185版本保持不变。54源833页拆页图片与单页PDF是查看原件的资产，不代表833页内容已完成语义归档。
