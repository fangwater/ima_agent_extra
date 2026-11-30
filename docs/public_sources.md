# 公开互联网来源采集

`agent/public_sources.py`仅读取公开网页或官方公开数据接口，不使用登录、Cookie、API密钥，不写数据库、不配置定时器。默认复用本地缓存和最近成功目录快照；`--refresh`才重新请求，成功后更新目录快照指针。所有缓存、原始响应和清理后的证据位于NVMe项目目录。

```bash
export TMPDIR=/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/tmp
.venv-agent/bin/python -m agent.public_sources smm
.venv-agent/bin/python -m agent.public_sources smm --refresh --limit 20
.venv-agent/bin/python -m agent.public_sources gfex --date 2026-11-10 --variety si --kind warehouse
.venv-agent/bin/python -m agent.public_sources gfex --date 2026-11-10 --variety ps --kind quotes --refresh
```

SMM入口为 `https://hq.smm.cn/silicon/list/11138`，最多读取20篇公开库存文章。当前缓存20篇可获得5个绝对库存总量和20个周度净变化（减少负、增加正、原文明确持平才为0）。仅提取登录提示前的公开句子；未公开的库存总量保持缺失，不从变化量倒推。日期月日取自统计句，年份来自文章发布日期并显式标识。5个总量较早，不代表已获得2026年11月最新总量。SMM多晶硅企业周度库存目录可见2025历史，但已测试的2025-11-06文章公开预览仅标题、无吨数；厂库数值尚未取得，后续需授权服务或报告证据补充，不能称该目录是最新2026数据。

GFEX仓单接口 `/u/interfacesWebTdWbillWeeklyQuotes/loadList` 参数为 `gen_date=YYYYMMDD,variety=si|ps`；日行情 `/u/interfacesWebTiDayQuotes/loadList` 参数为 `trade_date=YYYYMMDD,trade_type=0,variety=si|ps`，均使用官网公开POST。仓单单位为手，只选择唯一“总计”并要求唯一目标品种小计且与总计一致，不把明细、总计和小计相加；仓单不等于社会库存或厂家库存。行情仅输出明确合约的结算价候选，跳过总计/小计。已成功测试2026-11-10、2025-11-10，不承诺所有历史日期可用。

输出为 `data/agent/public_sources/{smm,gfex}_latest.json`，其中`candidates`供审核后维护独立来源序列。SMM候选包含`measure_kind=absolute_total|weekly_change`、日期、值/单位、原句、来源URL、抓取时间、原始内容SHA、不可变清理快照路径与文件SHA。采集不自动完成口径认证或图表入库。域维护通过reviewed JSON及 `agent.silicon_series` 的dry-run/apply流程导入；现有图表不会因刷新自动改写。

新抓取的原始字节保存在 `raw/{内容SHA}.bin`，清理证据保存在 `snapshots/{快照SHA}.json`，两者均按内容寻址且不覆盖；旧研究快照不修改。`*_latest.json`仅是可重建的最新候选索引，不能作为持久引用。旧缓存缺原始HTML时明确`raw_available=false`，不伪造原始字节或抓取时间。刷新失败记录错误、无观测候选且非零退出，不把网络错误写成0；之前的成功单日GFEX缓存保留。不同抓取时刻可保留多份证据；导入器负责重复引用复用及版本维护。

检查：`python -m unittest discover -s tests -p test_public_sources.py`，覆盖5总量/20变动分离、未公开数值不变0和GFEX汇总防重复。

## 工业硅公开历史分页

```bash
.venv-agent/bin/python -m agent.smm_history
# 仅明确重试失败项；成功条目/目录按不可变快照复用
.venv-agent/bin/python -m agent.smm_history --retry-errors
```

官网HTML有直接`?page=N`分页，首目录明确尾页17；已真实检查第2页跨2026/2025，第17页到2020-01-17。此边界是公开目录边界，不证明此前没有统计数据，也不代表所有文章公开数字。采集每次请求至少间隔0.5秒（可配置但不低于0.3秒），最多2000篇，逐页去重并拒绝重复页/空页；每10篇原子保存断点与候选，失败保留请求URL、页号、时间及异常类别，失败数值不写0。

产物为 `data/agent/public_sources/smm_history/{state,candidates}.json`。目录页原始HTML、清理快照与文章原始HTML均按SHA不可变保存；候选包含目录标题/日期与正文发布日期/统计月日，原始范围和公开口径提示。跨年造成“统计日晚于发布日期”的候选标记`date_review_required`，不能机械用发布日期年份入库。已知交割库、样本或统计范围变化需另行审核；同名序列不代表已认证跨年口径一致。旧文章即使目录可见，登录前没有数字时只登记`no_parseable_public_inventory_numbers`，不读取登录后内容。

`--refresh-catalog`显式重新发现当前首页的尾页数，新目录快照与旧目录并存；`--reparse-only`完全离线按当前规则重建候选，并列出`unparsed_articles`供检查公开数字中的未识别句型。原始“全国社会库存”和“主要地区社会库存”分别保留范围，不自动合并；“较春节前”等非周度基准不写入周变动。`historical_errors`保留历史失败事件，`unresolved_errors`仅指仍失败的条目。

本轮完整历史结果：17页、328唯一文章，目录2020-01-17至2026-11-05；全部328文章原HTML及清理快照SHA校验通过。406候选包含125绝对总量、272周度净变化、9非周度基准变化；325明确统计日候选、81披露日快照，1条日期异常待核。对所有0解析文章审查公开数值后，未解析数值句型剩余0；第18页实测HTTP200且文章列表空，未无限翻页。不可变候选batch与分组审计见 `smm_history/final_receipt.json`；未公开数字仍缺失。

浏览器下载：`http://172.16.30.38:8786/api/history/download`，清单：`/api/history/manifest`。固定包名 `silicon-public-history-20261111.zip`，含SMM候选CSV/JSON及异常、GFEX8份官方原字节年度CSV、14982单合约结算候选、1209仓单候选、来源manifest和入库状态说明；不是全部人工认证值。原始HTML/接口响应留在NVMe，来源清单可追溯，不开放data/tmp目录。构建脚本 `scripts/build_public_history_package.py`；下载HTTP哈希、Range、Zip CRC和8官方CSV检查通过，凭据 `data/agent/public_sources/history_download_receipt.json`。
