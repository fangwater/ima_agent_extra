# sh_dev 基本面数据库

| 项目 | 配置 |
|---|---|
| SSH 别名 | `sh_dev` |
| PostgreSQL | 16.15，Ubuntu 系统包 |
| 数据库和默认 schema | `fundamentals` |
| 数据库角色 | `fundamentals_owner` |
| 认证 | SSH 用户 `ubuntu` 通过 Unix socket 的 peer 认证映射到数据库角色 |
| Socket | `/var/run/postgresql/.s.PGSQL.5435` |
| 数据目录 | `/var/lib/postgresql/16/fundamentals` |
| 服务 | `postgresql@16-fundamentals.service`，开机启动 |

直接在服务器上打开 psql。

```bash
ssh -t sh_dev 'psql -X -h /var/run/postgresql -p 5435 -U fundamentals_owner -d fundamentals'
```

从当前 Linux 工作区连接时，可在一个终端打开 SSH Unix socket 转发。

```bash
install -d -m 700 "$PWD/tmp/sh-dev-fundamentals"
ssh -N -o ExitOnForwardFailure=yes \
  -L "$PWD/tmp/sh-dev-fundamentals/.s.PGSQL.5435:/var/run/postgresql/.s.PGSQL.5435" \
  sh_dev
```

另一个终端使用项目 PostgreSQL 客户端。

```bash
/mnt/nvme-raid0-28t/apps/pgsql16/bin/psql -X \
  -h "$PWD/tmp/sh-dev-fundamentals" -p 5435 -U fundamentals_owner -d fundamentals
```

服务只监听 Unix socket。已核对开机依赖、SSH 直连、Unix socket 转发，并以数据库角色在独立事务里执行建表、精确小数写入、读回及回滚。数据库时区为 UTC，业务表可在 `fundamentals` schema 中创建。

Agent 可直接从公网读取操作说明，在 `19420` 端口提交基本面数据和原始图片。图片同步到当前 NVMe 工作区。 [提交接口说明](industry_submission_api.md)

## 商品图谱和回测

研究流程使用同一份冻结输入构图、生成因子并逐日向前训练。PDF 保存在本地 NVMe，数据库记录 PDF 的相对路径、SHA-256、物理页和原文证据。每个回测版本以 `run_id` 固定输入、参数和代码指纹。

| 表 | 查询内容 |
|---|---|
| `research_run` | 参数、手续费假设及各品种绩效 |
| `graph_node`、`graph_edge` | 产业环节、报告历次版本、原文断言、作者关系、数据角色及因子定义 |
| `exchange_contract_quote` | 逐日单合约行情、交易所原始文件和上期所快照自报更新时间 |
| `exchange_warehouse_receipt` | 广期所仓单数量（手）、上期所仓单重量（吨）及明细来源 |
| `factor_prediction`、`factor_prediction_input` | 每期模型预测值和各输入对应的行情或仓单外键 |
| `backtest_trade` | 五种策略的逐笔模拟交易、方向和成本后收益 |
| `analyst_factor_screen`、`analyst_factor_observation` | 观点准入缺口和通过准入的机构方向因子值 |

市场模型使用过去五个交易日的同合约动量和近远月价差。仓单模型加入 T−1 和 T−6 的仓单数量对数差。两套岭回归使用相同日期和训练窗口，夜盘品种使用下一交易日的交易所开盘数据。每笔持有五个交易日，样本外信号按合约成交和持仓规则选取。主结果按每笔双边 10 个基点成本、单位名义敞口及互不重叠的持仓窗口计算。交易所历史文件可能包含后续修订。上期所快照在信号日北京时间 21:00 前已更新的日期才能生成对应信号，训练标签同样检查行情源更新日期。

研报方向因子要求独立语义审核、已核对的原文和具体期货合约、明确日期区间以及可验证作者归属。最早使用时间取本地入库与独立审核时间的较晚者。每家机构最多一票，同一机构相互冲突的观点跳过，至少两家机构才给出分值。加入研报因子的模型与仓单模型使用相同的合格日期比较。当前历史样本数为零。

冻结批次可直接重算及重复导入。

```bash
export TMPDIR="$PWD/tmp" PIP_CACHE_DIR="$PWD/.cache/pip"
bundle=data/fundamental_research/pilot_20261119_v3
.venv-agent/bin/python -m agent.fundamental_research backtest "$bundle"
.venv-agent/bin/python -m agent.fundamental_research publish "$bundle"
.venv-agent/bin/python -m agent.fundamental_research publish "$bundle" --apply
```

[本轮结果目录](../data/fundamental_research/pilot_20261119_v3/latest-run.json) · [市场和仓单数据入口](https://www.shfe.com.cn/reports/tradedata/dailyandweeklydata/) · [广期所](https://www.gfex.com.cn/)
