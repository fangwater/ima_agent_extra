# 自动研报消化：开发验收与日常运行

宿主为 `luna-digest-autopilot-v1.10`，每日控制器为 `luna-digest-daily-service-v1.4.1`。宿主代码执行目录索引、选择、拆页、预算、恢复、校验、发布和归档。Luna 处理有明确来源范围的语义问题。服务从 IMA 已成功下载的原 PDF 账本发现任务。

## 已实现的工程能力

| 项 | 实现及验收 |
|---|---|
| 兼容迁移 | `luna_digest_auto_migrate.fork`验证旧代码快照、PDF、源清单、原始返回和研究子图，生成新版本队列；`carry`保留全部已完成、失败和待执行任务以及遗漏子窗口，不重置调用、修复或补漏计数。原任务不改写。 |
| 返回后恢复 | 已返回的局部协议问题可生成零调用绑定任务；原失败及响应仍在原目录。未知中断或失败请求不自动重投。 |
| 局部字段修复 | 汇总原名、角色、字段证明等独立错误；显式清空引用对应的冗余证明由代码处理。模型已选择的精确原词只在原同字段证据中唯一匹配时回绑；没有唯一对应继续待核。 |
| 语义审核复用 | 仅完整claim/source/evidence/mention子图相同时保留原判定和问题，包括原非通过判定；变化条目另审。执行身份包含实际作业和请求，不把两个上下文当作两个模型或两个数据源。 |
| 全文分母和遗漏 | 所有物理页、每条非空原文行均登记ID/hash。遗漏编号由宿主隔离；明确遗漏回绑原句只会加强阻断。字段、来源、原文、视觉和遗漏后继准入分别保留。 |
| 来源和事实索引 | 已有审核别名与精确原文用于零调用归组；其他等价关系只做有界语义判断。保存角色、来源对象、ref_count、document_ref_count及原文，不把引用次数当独立来源数。 |
| 比较和订正入口 | `luna_digest_index_views`归并已验证的等价边，按相同维度列出数值分歧，保留所有原值。缺年份/期间时不跨报告比较，不自动选“正确值”或授予序列可比性。 |
| OCR和图表 | 接入现有CPU OCR、完整原页和表格单元格。每个载体保存PDF/image SHA、原页号及归一化坐标；打印值、定性曲线、来源关系分别归档。精确曲线值不从像素或坐标轴推断。 |
| 图片独立复核与PG | 结构证明后由另一上下文核对原图。`ImageFactStore`单独维护image_fact_runs/items，带强制`native_digest_admission=false`约束；支持dry-run、事务写入、重复写入及回读。图片的局部支持不冒充全文通过。 |
| 发布和可查询结果 | 每个检查点生成逐条字段/证据档案；即使语义索引预算不足，也先保存明确阻断的发布收据。未决索引问题和陈旧视觉上下文阻断正式准入。 |
| 每日自动运行 | 增量读取下载账本新增字节，不重新解析未变化行。SHA去重、固定产品范围、跨重启每日预算、每文档累计预算、缺失源保留、失败保留和结果发布均由代码执行。 |

完成这些工程能力不表示原稿里的年份、统计口径、数据原始生产者和未打印的曲线值能够被补造。缺失或实质争议继续以结构化待核数据和证据保存；正式数据准入保留原有门槛。

## 日常入口

当前每天 UTC 最多 256 次模型预留，每份原件累计最多 256 次，最多 4 个活动任务。每轮最多选择 2 份新文档，每份每轮最多 2 次预留，常规每小时触发一轮。日常关注工业硅、多晶硅、铜、铝和氧化铝。筛选取标题正文，去掉可识别的机构名和日期。相同 SHA 只排一次，单篇预算跨日累计。此分类基于标题。 [现行配置](../config/digest_autopilot_daily.json)

新任务在最新的 128 份标题候选中按文件名日期优先、同日短报告优先选择。页数来自物理 PDF 元数据，文件名日期只供排队。控制器按持久计数轮流分配调用，让长报告跨天推进。原 32 次单篇上限已显式迁移为 256 次，历史计数照常累计。到达单篇上限仍有未决任务时进入 `document_budget_exhausted`。

```bash
export TMPDIR="$PWD/tmp"
export PIP_CACHE_DIR="$PWD/.cache/pip"
export PYTHONPATH=.

# 只建索引、检查源文件和准备原页；零模型调用。
.venv-agent/bin/python -m agent.luna_digest_auto_service config/digest_autopilot_daily.json --prepare-only

# 执行一个有界检查点。
.venv-agent/bin/python -m agent.luna_digest_auto_service config/digest_autopilot_daily.json

systemctl --user status ima-digest-autopilot.timer
systemctl --user status ima-digest-autopilot.service
```

定时器每小时检查一次，配置和日志实体都在NVMe。其user service只链接到`scripts/systemd/`中的配置；不改变其他PostgreSQL实例。`logs/digest-autopilot.log`记录运行结果。`data/digest_autopilot/daily-v1/status.json`及校验过的`service.json`、`download-index.json`保存进度、当日预留及账本offset/hash。生产调用与开发验证账本分开。

systemd 服务通过 `config/digest_autopilot_transport.env` 加载本机代理和 CA 路径。模型请求逐次预留。遇到超时、认证失败、额度拒绝等传输故障时，状态变为 `model_transport_paused`，保留失败证据并暂停当天新的模型调用。下载账本索引和可执行的代码任务仍可推进。下一 UTC 日继续尚未执行的任务。对于已超时的原始提取，可使用实际成功返回的提取阶段作为 `--transport-probe`，通过显式迁移为每个符合条件的窗口排一个后继任务，原失败和原预留计数照常归档。

指定一篇已成功下载的商品报告时，控制器支持 `--focus-sha256 SHA --focus-calls N`。`N` 可取 1 到 8，实际调用仍受 UTC 每日预算和该篇累计预算限制。若已满 4 个活动名额，先暂停排位较后的一个旧任务，释放名额时自动恢复。控制器核对下载账本、标题分类和原件 SHA，常规选取仍使用日常关键词。生产指定处理与定时服务共享控制器锁，并使用定时服务相同的代理和 CA 环境。

`ima-digest-monitor.timer` 每小时第 50 分采样一次。它读取队列、用量和 PostgreSQL 的正式结构化发布记录，将当期结果写入 `data/digest_autopilot/monitor/latest.md`，每小时的 JSON 快照保存在同目录的 `history/`。监测全程只读，模型调用为零。可通过 `systemctl --user start ima-digest-monitor.service` 手动刷新。

`PAUSE`文件放在日常输出目录后，下次tick不再提交新任务；作业目录中的同名文件在阶段检查点生效。`systemctl --user stop ima-digest-autopilot.timer`停止后续定时触发。已返回的原始产物保留。

## 版本升级与保留历史

兼容迁移不是修改旧状态的依赖hash。必须保留旧运行代码快照，并通过源码范围、原PDF、准备清单、任务产物及研究图校验。普通运行检测到未验证的规则/代码变化会拒绝静默复用。

```bash
# 优先使用完整检查点迁移：保留遗漏子任务、成功审核及所有计数。
.venv-agent/bin/python scripts/migrate_luna_digest_autopilot.py OLD_JOB NEW_JOB \
  --carry --additional-calls 0 --reason '说明已验证的兼容控制修正'

.venv-agent/bin/python -m agent.luna_digest_autopilot run NEW_JOB --max-new-calls 2
```

旧协议确需从原始主窗口重新投影时使用显式`fork`路线，所有旧补漏仍在原目录；完整carry适用于控制/绑定兼容修正，避免重抽和丢掉已做的补漏。两种路线都继承历史调用和预留。预算增量必须明确给出并记录原因；它不是自动重试或生产无限加预算。

控制器升级先停止 timer，确认 service 无在途请求，再执行 `scripts/upgrade_luna_digest_daily.py CONFIG --reason '验证依据'`。调整单篇和调度资源使用 `--allow-resource-policy-change`。调整标题范围和每日额度使用 `--allow-intake-policy-change`，额度至少覆盖当前 UTC 日已预留的调用。关键词变化时本地下载账本重新筛选一次，旧索引归档，范围外的已有任务显示 `outside_scope`。迁移保留全部每日和单篇预留及旧队列。升级后先执行 `--prepare-only`，再启动 timer。

## 查数据和证据

每个作业都有`candidate-archive.json`、`call-ledger.json`、`worklist.json`、`status.json`。已进入整页检查的结果还包含图片载体/提案/独立审核、`reference-index.json`及`publication.json`。图片以完整原页展示，坐标用于定位，原PDF字节保留。

```bash
.venv-agent/bin/python scripts/query_luna_digest.py JOB
```

此命令零模型调用生成`reference-index-view.json`：事实归组、引用/文档计数、来源角色、数值分歧及未决语义问题。原claim/source ID和历史审核不改写。档案中的局部支持、全文准入与可比因子资格是不同字段。

## 真实验证

本轮档案：[自动化收尾验证](../data/agent_improvements/20261116-autopilot-completion/REPORT.md)。包含原铝报告的完整分母、保留子任务的迁移、真实返回的零调用恢复、派生扫描件的OCR/原页复核、PG回滚事务中的dry-run/写入/重复/回读，以及日常目录的零调用初始化。派生扫描件明确标记为测试副本，不替换原PDF，也不计作新增独立报告。
