# 研报消化 Agent 工程运行手册

使用现有本地PDF，原件与派生产物全部位于NVMe。默认Terra 6.1提取、Sol 6.1独立来源复核。本轮18页铜专题和4页工业硅已自动分块、合并、入库、导出；扫描测试副本独立验收，未写入研报目录。入口为[工程总阅读页](../exports/engineering/index.html)、[最终机器回执](../data/agent/engineering_verification.json)，[旧8份试点](../exports/pilot/index.html)作为历史快照保留。

当前按真实SHA最新有效版本累计10份PDF、41登记页、297证据、134条陈述（65已核实/62待审/7候选）、43图，全部partial。铜全文综合超时后显示34条“已核实要点”，不宣称摘要通过；工业硅全文摘要支持检查通过。v5单页图身份schema探针严格2调用、正常校验及领域后处理回滚通过，不替代正式完整报告。73项回归全部通过，无跳过。未启动全库模型消费。

## 环境

在项目根目录执行。已安装环境为 `.venv-agent/`（Python 3.14），直接依赖见 `requirements-agent.txt`，完整锁定见 `requirements-agent.lock.txt`。

```bash
export TMPDIR=/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/tmp
export PIP_CACHE_DIR=/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/.cache/pip
# 重建环境时使用项目内 venv
python3 -m venv .venv-agent
.venv-agent/bin/python -m pip install -r requirements-agent.lock.txt
.venv-agent/bin/python -m agent --help
```

配置 `config/agent.json` 没有密钥。数据库写入固定使用本项目 PostgreSQL Unix socket、5435、数据库/schema `ima_reports`，仅增量创建 `analysis_` 对象。已有目录、人工标注及其他 PostgreSQL 实例不受此流程管理。

## 无模型准备

```bash
.venv-agent/bin/python -m agent prepare '商品期货研报/05_广期所/20261104_建信期货_工业硅日报.pdf'
```

输出 `prepared_path`。每个物理页都有拆页 PDF、全文 `.txt`、文字块与归一化 bbox、120 DPI 整页 PNG 和校验值。bbox 采用旋转校正后显示页、左上原点 `[x0,y0,x1,y1]`，各值在 `[0,1]`。原始 PDF 字节不改变。

目录按原 PDF SHA 和解析配置组织。相同 SHA 的不同来源复用一次解析；资产缺失或校验失败会重建。原生文字不足的页面标记 `ocr_required`，不把空文字当成已读空白页。OCR 使用项目独立 `.venv-ocr/` 的 RapidOCR/ONNX Runtime，保留识别行、置信度、图像 SHA 和候选表格；OCR 不会混入原生文字证据。规则线表格、选区无线表与保守续表匹配仍需语义核对。配置 `ocr.enabled` 控制是否执行。

复现真实样本选择与准备：

```bash
PYTHONPATH=. .venv-agent/bin/python data/agent/select_pilot.py
```

样本是有目的选取的短报告，覆盖原油、铜、铝、碳酸锂、工业硅、多晶硅及两期原油观点对比，不是可报告精度的随机留出集。另有真实同 SHA 两来源的解析复用回执 `data/agent/duplicate_prepare_receipt.json`，其语义内容没有计入消化试点。

## 模型分析与人工辅助结果

`run` 按物理页和序列化上下文预算自动分块，每块最多 8 页；保留原页号和相邻页文字上下文，不重编号。块内 Terra 提取、Sol 独立复核后合并命名空间，再由 Sol 综合全文、Terra 核对摘要支持性。块缓存、提取缓存和复核缓存可恢复；页面、OCR、解析配置、模型、prompt 或执行代码变化时不会复用旧缓存。单页超预算会明确拒绝，不能静默截断；全文综合账本超过配置上限会转待处理。

非交互适配器通过本机 Codex CLI 的既有 provider 配置调用 Terra 提取、Sol 独立复核；不会修改全局配置或打印认证。单独的 Responses API 适配使用进程环境里的 `OPENAI_API_KEY`，不会自动读取或转换 Codex 登录凭证。能否调用由实际运行决定。

```bash
.venv-agent/bin/python -m agent run <prepared_path> --output <project-relative-reviewed-analysis.json>
# 单独提取/复核阶段也可执行
.venv-agent/bin/python -m agent analyze <prepared_path> --adapter codex_cli --output <project-relative-analysis.json>
.venv-agent/bin/python -m agent review <prepared_path> <analysis_path> --output <project-relative-reviewed-analysis.json>
```

`run` 顺序执行提取、独立复核、证据校验、PG 入库和导出。已校验的最终结果会复用；只完成提取时可从复核恢复。`--force-model` 明确要求重新调用模型；建议为新版本指定新输出路径。`--max-model-retries 0` 可关闭本次模型修复重试。prompt/model 配置不同时，旧输出仍可通过 ingest/export 读取；run 要求选择新的输出路径。

结果标记 `codex_cli`，保留每阶段请求模型、返回模型（通道未提供时为 null）、输入图像指纹和原始 usage。它与本会话 Terra 读图、Sol 核对产生的 `agent_assisted` sidecar 分开保存。配置中的模型名不是已执行复核的证明；只有 `reviewer_record` 中实际核对过的 claim 才能使用 `verified`。

新模型提取通过确切 page/block ID 选择原生证据，程序复制来源块原文与 bbox；不让模型改写引文，也不通过模糊匹配修补错误。

拒答、截断、非 JSON、证据不符或超时均报错，不生成伪造结果。`run` 对结构化输出/证据错误最多修复重试两次，每次失败与阶段完成状态写入同目录 progress JSON；没有无限重试或模型替换。摘要拒绝时仅把证据账本交给 Sol 重写，再由 Terra 做支持性检查；拒绝回执和原摘要保留，空摘要不能通过，有界修复仍失败则待人工审核。结果契约见 [analysis_contract.md](analysis_contract.md)。

## 校验、入库与阅读导出

```bash
.venv-agent/bin/python -m agent init-db
.venv-agent/bin/python -m agent validate <prepared_path> <analysis_path>
.venv-agent/bin/python -m agent ingest-analysis <prepared_path> <analysis_path> --dry-run
.venv-agent/bin/python -m agent ingest-analysis <prepared_path> <analysis_path>
.venv-agent/bin/python -m agent export <prepared_path> <analysis_path>
```

校验覆盖原件和资产 SHA、实际页号、bbox、原生引文、视觉证据图像指纹、引用完整性和真实复核记录。存储层还从原 PDF 重新核对原生引文。相同内容与配置产生相同运行指纹，重复入库返回 `reused: true`；新分析版本保留旧版。

导出包含 HTML、Markdown、结构化 JSON、原图裁剪与页图链接。摘要既可直接引用证据，也可通过 claim 展开到证据。`partial` 保留尚未结构化、未读数或口径未核实事项；页登记率不是全文理解质量。

## 可维护基本面与图表

使用 `agent.fundamentals` 的显式维护接口，建立指标、具有完整统计维度的源序列、观测版本、图表模板及报告图映射。候选不会因为图名或两模型一致就自动合并。相同期同值补证据，异值保留修订或冲突，人工选择保留审计。

```bash
.venv-agent/bin/python -m agent.fundamentals --help
.venv-agent/bin/python -m agent.fundamentals maintain <project-relative-maintenance.json>
.venv-agent/bin/python -m agent.fundamentals maintain <project-relative-maintenance.json> --apply
.venv-agent/bin/python -m agent.fundamentals export <series_uuid> <project-relative.csv> --format csv
.venv-agent/bin/python -m agent.fundamentals render <chart_code> <project-relative.svg>
```

实际维护例与字段边界见 [fundamentals.md](fundamentals.md)。

真实试点记录以 `data/agent/` 与 `exports/fundamentals/` 的实际回执为准。没有验证自动外部源刷新，也没有从定性曲线估计数值以填满序列。预测与观测分开，缺日期、单位或统计口径的内容保留候选。

## 检查

```bash
.venv-agent/bin/python scripts/check_agent.py
# 同时回读当前试点、重复入库并重建索引（不调用模型）
.venv-agent/bin/python -m agent finalize-pilot
```

测试覆盖派生产物丢失后恢复、重复运行、坏证据、缺字段、边界路径、错误视觉指纹、摘要引用、拒答和不完整模型响应。试点不构成对全库的准确率承诺；OCR、候选表格、自动分块、租约队列和显式数据源刷新现已实现；复杂续表的完整召回、全库质量与预算评估、人工金标准评估仍需后续验证。


## 持久队列和有限预算 worker

入队与模型消费分开。队列幂等键包括源 SHA、解析配置/页资产/OCR 指纹、模型配置和执行版本；重复入队返回同一 job。队列仅使用本项目 PG5435。生产 worker 启动前请检查样本及预算；默认一次只消费一份，不安装无限消费的后台服务。

```bash
.venv-agent/bin/python -m agent enqueue <prepared_path> --dry-run
.venv-agent/bin/python -m agent enqueue <prepared_path>
.venv-agent/bin/python -m agent status
# 明确指定样本，默认全局并发上限为 2；本进程一次一份
.venv-agent/bin/python -m agent worker --job-id <id> --max-jobs 1 --max-calls 12 --max-tokens 500000 --concurrency 2
.venv-agent/bin/python -m agent retry <failed_or_review_required_job_id>
.venv-agent/bin/python -m agent health
```

`max-calls` 在每次真实模型调用前检查；`max-tokens` 是保守预留预算（文本字符、图像余量、输出余量），不是提供商账单的精确硬截断。每次调用保留原始实际 usage；实际 usage 超出预留时计入下一次准入，预算不足时不再调用，已完成阶段保留。receipt 在 `data/agent/workers/`，PG `analysis_worker_runs` 和 `status` 提供运行统计。配置中的模型、分块预算、OCR 和 worker 参数由可执行入口读取，CLI 显式参数优先。

队列使用 `FOR UPDATE SKIP LOCKED`，有 owner、租约、后台心跳、过期恢复、attempts 和指数退避。最终 PG 入库与导出处于锁定有效 owner 的发布事务内；旧 worker 不可提交。任务状态区分 queued/running/review_required/completed/failed：内容为 partial 的真实结果仍进入待审，不标为全文已完成。语义拒绝不会作为成功记录；传输错误有限退避，预算耗尽也保留缓存。`retry` 是显式重新授权这一 job 的尝试次数；配置/输入变更应重新 enqueue 新版本。

无需模型的真实并发/终止恢复验收：

```bash
.venv-agent/bin/python scripts/check_queue_runtime.py
```

它运行两连接竞争、异常退出进程、真实租约过期与旧 owner 发布拒绝，保存 `data/agent/queue_runtime_verification.json` 后删除专用 fixture job。不会新增 files/reports。扫描测试副本显式 `is_test/parent_source`，只 dry-run 验证和导出，不永久入库为研报。

## 外部源和可维护图表

领域主数据通过 `python -m agent.taxonomy install|resolve|search` 管理。官方 World Bank Pink Sheet 的显式请求适配器、CSV/JSON 输入、内容 SHA 缓存、修订/冲突保留和失败回执可用，执行示例及真实回执见 [fundamentals.md](fundamentals.md)。不要把来源限定序列与已完成跨源标准化混同。图模板支持双轴、多面板、季节对齐；主题家族的人工视觉链接与数值序列匹配单独审核。每份分析另生成 `.paragraph_candidates.json`，仅提供数字段落候选入口，未知日期/口径不自动升为观测。

## 局部失败与恢复

来源复核和摘要支持性现在是两个独立阶段。Sol 每条 claim 的来源 decision 首先写入 `.review.json` 和 `.source-reviewed.json`；摘要被拒绝不会丢弃这些结果。后续仅在文字证据账本上进行 Sol 重写、Terra 支持核对（最多两轮），不再次读图核同一组 claim。预算暂停也可从已完成来源复核和待支持检查的摘要候选恢复。

若摘要仍被拒绝，文档继续处理其他块；输出明确使用 `verified_claim_digest`，阅读页显示“已核实要点”，逐字复制已有 verified claim.text 和原证据，不追加推论。此状态的 `summary_supported=false`、文档 partial、队列 review_required；它不表示全文摘要已验收。再次 retry 只尝试文字摘要支持检查，保留源复核。未知年份/单位/口径、未读图表与未完成区域继续列为待审核。

软件安全升级之间需要复用历史模型结果时，`agent.cache` 只允许重建完全相同的实际模型 prompt/图像输入指纹；历史 provenance 与原 input fingerprint 保留，并写明 cache_adoption。来源 decision 的迁移还需重建原来完整的 review prompt。无法证明时拒绝复用，不把配置中的模型名当作真实调用证明。普通自动缓存仍严格核当前配置和输入指纹。

## 原目录懒排队

无需先解析 2,793 份 PDF 才能建队列；以下命令只读取原目录 SHA 与项目内路径，不 OCR、不调用模型。缺失源记录保留，重复来源 SHA 去重。实际执行时，worker 先持有租约并开启心跳，再 prepare；准备后固定 OCR/页面资产指纹，接着进入模型阶段。

```bash
# 全目录可消费样本预览：当前2793唯一源、100同SHA别名、36缺失记录
.venv-agent/bin/python -m agent enqueue-catalog --dry-run --output data/agent/catalog-preview.json
# 可控小批入队；不开始模型消费
.venv-agent/bin/python -m agent enqueue-catalog --limit 2 --output data/agent/catalog-enqueued.json
# 查看返回job，再用worker --job-id显式选择
```

`attempts` 记录领取次数，`failure_count` 单独记录真正失败/过期崩溃。正常预算暂停不增加失败次数，缓存有进展的长报告不会因多次预算停顿被标为失败。传输错误和异常退出仍受 `max_attempts` 失败上限约束。

环境重建、独立只读健康检查、有限 oneshot 用户服务模板及显式源刷新运行入口见 [operations.md](operations.md)。worker 服务默认不启用自动启动，也不无限消费全库。


本轮可复现验收回执：`data/agent/engineering_verification.json`、`queue_runtime_verification.json`、`lazy_worker_verification.json`、`schema_v5_probe/receipt.json`。零模型重发布已复核缓存可用 `scripts/publish_cached_job.py <job_id>`，仍须新租约、当前配置匹配、来源绑定和事务发布门槛。

v5图身份字段保留raw_source、raw_label和同页证据，未知机构/来源/方法/范围继续null；source review同时逐图核对身份。仅summary改变时不重读原图，但旧摘要verdict不会自动沿用；历史实际input fingerprint和当前binding分列。对同ID的claim/evidence/chart内容修改、未归属任何chunk的对象、错误chunk映射及修改后摘要沿用旧批准均拒绝。旧已存有效版本仅允许原始不可变快照重入库，不重标历史调用。job39属于v4预算暂停验收，升级后实际处理应重新enqueue新版本。
