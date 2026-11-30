# 新 PDF 的有界正文试跑

## 2026-11-16 新版批次入口

显式选择 `--route fresh` 后，由代码依次执行：一次首次抽取 → 原生证据、数值、日期和升贴水工具 → 一次首次字段复核 → 如有具体结构错误且首次审核未失败，再做最多一次字段补丁及变化条目复核。`--repair-pending` 开启后者；每个选定页预留4次，不等同实际调用4次。默认 `legacy` 保持原入口，没有迁移既有生产模型。`--max-document-pages` 可显式4–40页，语义处理仍限每份1–2个原页。

```bash
TMPDIR="$PWD/tmp" PIP_CACHE_DIR="$PWD/.cache/pip" PYTHONPATH=. \
  .venv-agent/bin/python -m agent.luna_digest_batch \
  MANIFEST.json BATCH_DIR --route fresh --repair-pending \
  --max-document-pages 12 --max-model-calls 12
```

`agent.luna_digest_batch_recovery` 消费已完成fresh批次。只有成功返回、但claims完全为空的原始页才进入一次解释性补提取；非空页、提取失败页均不重提取。它用已保留的阶段reservation计数，预算包含原批次，剩余不足2次时不调用。已有恢复收据复用，已中断阶段不自动重试；空结果不是处理完成。

```bash
.venv-agent/bin/python -m agent.luna_digest_batch_recovery \
  BATCH_DIR RECOVERY_DIR --max-total-model-calls 12
```

`agent.luna_digest_batch_archive` 自动检查批次与逐页收据、原PDF及哈希，生成逐条JSON、Markdown、调用账本和待办。可传 `--recovery-overlay FRESH_DIR` 和 `--repair-overlay BACKLOG_DIR`。只有整个claim/mention/evidence子图相同的审核可复用，数量缺口和升贴水阻断始终保留。档案必须放在原不可变运行目录之外，不写DB、不授予因子或全文准入。

```bash
.venv-agent/bin/python -m agent.luna_digest_batch_archive BATCH_DIR ARCHIVE_DIR
```

fresh-review v2.3新增无年份月日的原文迁移：误填入ISO-only `asof` 的“11 月12 日”，仅在同条目有原文证明且没有既有 `period_text` 时改放原文时间字段；不解析或补年份。projection v2仅在native合同中去掉相同页/引文别名解析后产生的重复引用，原始重复引用仍拒绝；角色不符、不同引文和事实错误仍需复核。旧legacy重放保持原结果。真实样本和限制见PLAN本日条目。

`agent/luna_digest_initial.py` 是隔离的首次按页提取入口，`agent/luna_digest_batch.py` 负责小批次调度。既有生产路线、旧候选、review 和数据库保持原样。任务标记 `initial_page`；内部复用稀疏 delta 的线格式，不伪造已由审核发现的遗漏。

一个批次明确列出最多三份原始 PDF，每份最多四个物理页，本轮每份选择一至两个正文页。选择页码不会重排原 PDF；未处理页保持可见。正常页面保存宽度至少 1200 像素的完整原页。每页最多一次 Luna 提取和一次不同上下文的局部复核，显式请求 `gpt-6-luna`，不自动换模型或重试。

代码负责原文片段、哈希、稳定 ID、字段展开、证据校验、模型预算预留、响应保存和重复运行复用。Luna 负责数据/估计/预测/观点、指标和主体的语义归属。每页最多提取 16 条，优先库存、产量、开工、消费、需求及其预期；高密度页未处理的信息保持缺口，不能用 16 条额度冒充覆盖完成。

示例：

```bash
export TMPDIR="$PWD/tmp"
export PIP_CACHE_DIR="$PWD/.cache/pip"
export PYTHONPATH=.
.venv-agent/bin/python -m agent.luna_digest_initial \
  ORIGINAL.pdf NEW_JOB_DIR --page 2
.venv-agent/bin/python -m agent.luna_digest_batch \
  SELECTION.json NEW_BATCH_DIR --max-model-calls 6
```

`SELECTION.json` 结构如下，SHA-256 必须是原 PDF 的实际哈希：

```json
{"tasks":[{"key":"silicon","pdf":"商品期货研报/05_广期所/ORIGINAL.pdf","sha256":"ACTUAL_SHA256","pages":[2]}]}
```

队列严格按选择顺序执行，先预留每页两次的调用上限。预留数不是实际调用数；实际次数、usage 和工具审计须以阶段回执为准。预算不够的任务记为 `budget_blocked`；失败任务保留原产物，继续其他独立报告。已经预留但中断的任务不自动重投。批次复用核对来源、代码依赖和原产物，不因名称相似复用其他 PDF。

本入口输出仍为候选，不写数据库，不发布因子。`source_ids` 的标准来源关系构建尚未接入首次提取；当前 wire 支持的转引来源和数据产品角色可通过原文绑定的 mention/attribution 或独立上下文台账保留，报告发布方和生产者关系仍待构建。不能声称已完成来源图谱。图中曲线没有可验证原生数值时保持待处理。局部支持、局部完整、全文覆盖和最终准入是不同状态；同一 Luna 的不同上下文不称为独立模型或独立原始数据源。

## 真实失败后的修正

首次三篇执行使用 v1，模型把“本页尚未完整覆盖”写进了原补漏 wire 的 `unresolved` 控制字段，导致页面上的候选无法整体合并。v2 将候选与唯一物理页的对应关系交回宿主代码，模型输出 `decisions=[]`，不再判断这种流程状态。v1 的响应、失败、调用身份和源码快照完整保留。

`luna_digest_initial_projection.project` 不修改原 claim 的陈述、性质、字段值或实体原名，只构建逐条引用子图并通过原完整校验器。输出对所有原候选的精确分区：`accepted_for_review` 只表示结构与证据合同通过；`validation_pending` 原样保留错误候选。无关联的来源或其他上下文另存，不冒充已建立的来源关系。重复局部 ID、错误来源引用仍被拒绝。一个错误候选不会阻断其他候选，但通过的候选也不会自动获得语义认可。

保留响应的恢复入口只做代码投影和最多每个有效页一次局部复核，不再次提取：

```bash
.venv-agent/bin/python -m agent.luna_digest_initial_recover \
  ORIGINAL_INITIAL_RUN NEW_RECOVERY_DIR
```

`luna_digest_semantic_questions.questions(candidate)` 会对已填估值、但未提供估值依据的字段产生具体复核问题。这个标记不直接判错，不修改值。`luna_digest_flag_review.review_flags(projection_path, document_path, image_path, output_dir)` 对同页最多四个问题进行一次有界字段复核；保留原候选和先前整页复核。重复执行核验产物后零调用复用，失败预留不自动重试。这两个工具已经过实际样本验证，完整预算调度与生产准入的自动串接仍待实现。

## 2026-11-14 结果

三篇共 11 个物理页保存完整截图，实际选取 3 个正文页：氧化铝第 1 页、工业硅第 2 页、原油第 1 页。首轮共返回 34 条原始候选；代码恢复后 10 条进入局部复核，24 条仍有字段或引用问题。局部 Luna 对 10 条给出支持且两页均判 partial；root 发现原油的“高位支撑”与 `valuation=high` 不等价，单独的字段复核明确判为 unsupported。因此当前只有 9 条没有这次发现的局部字段阻断，另 1 条估值待修，全部仍不准入。

实际 6 次 Luna 请求：3 次首次提取、2 次局部复核、1 次字段复核；无重复提取。input 106,538、output 12,190，其中 reasoning output 375 已包含在 output 内；开发编码调用另计。83 项回归通过。三份恢复结果及字段复核重复执行零调用、产物不变；发布库保持 7 PDF / 250 条、11 个历史版本不变。

真实首次提取发生在 v1。v2 的主机映射、逐条投影和原响应复算已经验证，改进后的 v2 首次提取提示词尚未在新来源上发起真实调用，不把历史 v1 请求改称 v2，也未切换生产默认路线。24 条候选待修不等于只有 24 个全文遗漏：未选页、选中页其他遗漏和来源关系仍待处理。

试跑记录与原页：`data/agent_improvements/20261114-initial-batch/`。`result.json` 为总回执，`candidate-archive.json` 保留全部 34 条原候选、可用的标准化字段、局部及字段复核状态和原页路径。
