# Luna + 代码的研报消化设计与落地进度

2026-11-14 新增隔离的原生跨行/区间接口及量化完整性检查，操作见 [luna_digest_native_wire.md](luna_digest_native_wire.md)。旧wire默认和历史审核保持；新工具优先复用模型已有语义选择，将可证的引用、区间承接及点值字段交给代码，Luna仅复核改变部分。具体真实结果与剩余准入缺口见 PLAN.md 最新记录。

## 目标与边界

目标是让 Luna 完成研报语义判断，让确定性代码负责版面证据、数据结构、校验、覆盖核对和事务边界。结构合法不等于语义正确；PDF 全页覆盖也不等于事实真实。独立上下文复审可发现遗漏和前后矛盾，但同一 Luna 模型不称为独立模型或独立来源。首次试运行不自动升级 Terra/Sol；疑难项保留待审并写明原因，不猜缺失日期、图中曲线数值或来源角色。报价、预测、估计、作者观点与观测分开保存。

已实现隔离的局部修订工具链；完整语义抽取和全文覆盖迁移仍在计划中，尚未切换生产默认路线。下文总体流程包含待实现项，实际验收范围见文末。现有历史 payload、审查 hash 和旧调用契约保持原样。

## 职责边界

| Luna | 本地代码 | 
|---|---|
| 默认语义抽取；实体别名归一建议；观点/因果关系、模态、对象和期限拆分；以新的独立上下文逐条复审并盘点遗漏 | PDF 版面分区、原文字块与坐标定位；表格候选和行列定位；稳定 ID、可空字段和 Decimal/单位处理；证据坐标核验；逐行/逐区覆盖账本与差异核对；引文去重；事务、幂等及状态审计 |

语义模型只能提交版本化 typed delta，不提交可直接入库的全量对象。实体归一建议保留原名、规范名、依据与置信/待审状态；不以相同来源名称推定来源独立。

## 线格式与工具

版本化 compact wire 包含 `source{pdf_sha256,run_id,page_count}`、`layout[]`、`evidence[]`、`entities[]`、`claims[]`、`coverage[]` 与 `issues[]`。字段采用稀疏 delta：`add/replace/mark_unknown`，每项带稳定 ID、字段级证据 ID、页/块/坐标；删除须给理由和被替代 ID。缺失字段与显式未知不同。Decimal 以原始字串传输，单位独立编码；不经浮点转换。历史 payload 由只读 replay adapter 显式适配，不重写旧对象或审查 hash。

只读窄工具：`page_info(page)`、`find_text(query, page_range)`、`get_region(page, bbox, context_blocks)`、`table_candidates(page)`。裁剪必须保留相邻行/表头和足够上下文；工具返回原文字块、页码、坐标及哈希。宿主 action 接口不提供 shell、联网或数据库操作；截图由宿主写入 NVMe。现有 CLI 的 `forbid_tools=True` 是调用后的工具事件审计，不能据此声称执行前已经物理禁用全部 CLI 能力。宿主验证参数、PDF 哈希和预算，不在提示词中发送 DB 凭据。代码校验 delta 的 ID/类型/引用、原文坐标和字段证据后再合并，并检查精确字段差异；语义是否正确仍需上下文复审。

## 流程与安全边界

PDF → 代码解析/分区/候选表格与覆盖单元 → Luna 抽取 delta → 代码校验与合并 → Luna 独立上下文审查完整候选、原页及覆盖差异 → 代码门禁 → dry-run → 在用户既有授权范围内事务导入，不增加逐报告确认。每个阶段有不可变输入哈希、输出、版本、调用收据和状态。安全暂停点设在解析后、delta 合并后、复审后和导入前；缺页/哈希错、预算耗尽、工具越权、证据坐标不符、未解释覆盖差异、报价预测混淆或未解语义问题均停在当前阶段，不自动导入。Validator 收集并报告全部独立错误（含路径和 ID），不首错短路；只有错误聚合结束才允许受限修复。修复也是 typed delta，限定错误字段及证据，不发送整篇候选，不得改 ID 绕过错误。

coverage 以代码生成的原文行/块/表格行单元为分母，Luna 对每项标 covered/nonmaterial/omitted 并关联候选 claim；逐项比较差异，任何实质遗漏都阻塞 admission；补齐后重新审核，或依据原文确认其确为非实质内容，不能只靠人工标记跳过。区间字段、comparison_kind 和数值载体必须通过字段级证据与同一版面区域检查，防止相邻栏污染 raw text。引用按原文片段哈希去重但保留多处出处映射。

## 预算、故障与迁移

预算设计按 PDF/stage 记录调用、超时和累计 elapsed。当前实现以最大调用数、工具调用数、累计输入字符数和累计执行时间限额控制；CLI 不提供可靠的输出 token 硬限制，不声称已实现。实际 token 从返回 usage 记录；预算预留、调用开始、完成/失败分别落收据，未知 token 记 unknown，不估算。使用运行时提供的 `gpt-6-luna` 标识，不假定其他模型 ID、可用性或公开价格。故障分类至少为 transport/timeout、预算、schema、证据绑定、语义冲突、覆盖缺口、工具策略和人工待审；失败不隐式重试，重放只消费已记录结果且零新调用。

迁移步骤：1) 定义 wire v1、ID及错误聚合器；2) 为既有 PDF 解析输出增加版面块/坐标和覆盖账本；3) 实现只读工具代理、预算账本及 delta adapter；4) 离线回放历史输入，比较旧契约并确认旧 hash 不变；5) 对一个新 PDF 做影子运行，只生成候选、不导入；6) 验收后按用户既有授权进行小批次导入，疑难仍待审。

无需模型的测试：wire 编解码/版本拒绝、Decimal 与单位往返、ID 稳定和 delta 重放幂等、坐标及原文哈希绑定、跨栏污染拒绝、全量错误聚合、coverage 分母差异、预算/暂停状态机、工具权限拒绝、失败不重试、旧 payload/hash 不变、事务回滚与重复导入不增行。

少量真实 Luna 验收：选一份含表格、跨栏、比较词和图表的 PDF；人工逐条对照原页。检查遗漏行/区、claim 原子性、实体/关系、证据坐标、报价/预测与历史观测区分、未知日期和图值不被猜填；独立上下文复审确实指出遗漏或明确无遗漏且理由可追溯。至少覆盖正常完成与一次预算/工具边界暂停。验收仅证明该样本流程质量，不构成整批自动正确的承诺。

## 当前迁移约束与首个落地切口

现有全局配置校验只允许 Terra/Sol，但 `agent/models.py::structured_cli` 接受显式模型标识；现有 PDF-only 路线还将请求配置、模型和校验版本绑定进检查点；直接替换模型名既未验证接口能力，也可能破坏旧任务接续。新建隔离的 `luna_code_v1` 作业配置及适配器，保持旧运行和旧审查身份不变。先实现紧凑协议的确定性展开、全量诊断及只读PDF工具，再使用当前铝报告两项字段错误、碳酸锂27项遗漏、铂钯表格/图表作为真实验收材料；不要求重抽已验证的全部内容。

阶段暂停必须由runner在写完当前阶段产物后、预算预留和下一次模型调用前检查；不要使用进程级资源限制、强杀或改动在途核心来模拟正常暂停。隔离试运行已验证显式请求 `gpt-6-luna` 的结构化响应及宿主工具action，实际CLI工具事件审计为0；模型服务未回报独立的returned_model字段，因此不追加后端身份断言。生产默认路线未切换。

OpenAI Docs依据：[Function calling](https://developers.openai.com/api/docs/guides/function-calling)说明工具调用由应用执行并将结果交回模型；本项目据此由宿主控制工具参数、预算和写入边界。该通用说明不证明特定Luna部署的兼容性、价格或可用性。

## 新版本的条目与文档进度

新路线应分别记录条目审核状态和文档消化进度：一个图表难以辨读，不应要求模型猜出曲线数值才能保存已经核对的其他事实。可以设计显式的部分归档入口，只接收已经通过原文与语义核对的条目；遗漏、未读图和待审字段继续可见，文档状态保持部分完成，不声称完整准入。图表优先登记指标、来源和原页，能映射到已维护数据源时复用底层序列，不能映射则保留缺口。该入口需新的版本化契约、界面及回归验证，不改变当前完整覆盖准入规则，也不能用它绕过任何已知条目错误。


## 已实现的代码组件（2026-11-13）

- `agent/luna_digest_tools.py`：PyMuPDF 原生版面读取，固定 PDF SHA-256，物理页/字块/坐标索引，`page_info`、`find_text`、`get_region` 和 `table_candidates`。`get_region` 始终给出完整物理页截图（正常页面宽至少 1200 像素），附所选区域与相邻块；不以几何接近冒充同栏语义证明。原生布局重建文本不冒充 `sort=True` 的连续字面引文。表格工具只返回检测候选和单元格文字/坐标，不推断指标含义。
- `agent/luna_digest_wire.py`：可逆键缩写、显式 null/空值、错误聚合及限定字段补丁。原值、单位、ID、提及和证据保留；数值载体须与原标量 Decimal 相等。错误聚合只是局部诊断，`diagnostics_complete=false`，后续仍必须执行原完整 `validate_digest`。
- `agent/luna_digest_runner.py`：独立 `luna_code_v1` 入口，显式请求 `gpt-6-luna`，宿主执行窄工具 action，保存请求/响应与工具结果、输入哈希、调用预算和阶段检查点。只处理诊断授权的 `comparison_kind`、`raw_value_text` 及其证据引用；没有自动入库功能。

铝候选 JSON 的无空白 UTF-8 序列化实测 47,934 → 30,936 字节，完整往返相同（缩减 35.46%）。这是 wire 编码体积，不是实际模型 token 或费用节省；运行时局部上下文是否使用该编码以保存的 prompt 为准。原始失败候选和历史 payload 不重写。

`raw_value_text=null` 表示载体仍有缺口。普通补丁接口仍不允许拼接 quote。新增 `agent/luna_digest_native_recovery.py` 作为独立恢复入口：仅消费已经保存的模型返回值，以现有严格原生字符校验器重新打开原PDF，证明唯一、同栏、相邻行的字符片段；随后仅补齐同claim既有证据ID。数字/单位须与原标量一致，原quote不改；不能证明时仍保留缺口。`table_candidates=no_candidates` 也不能解释成该页没有表格或图表信息。

运行环境（所有产物留在 NVMe）：

```bash
export TMPDIR="$PWD/tmp"
export PIP_CACHE_DIR="$PWD/.cache/pip"
export PYTHONPATH=.
.venv-agent/bin/python -m agent.luna_digest_runner prepare CANDIDATE_JSON DOCUMENT_JSON SOURCE_PDF NEW_JOB_DIR
.venv-agent/bin/python -m agent.luna_digest_runner inspect NEW_JOB_DIR/checkpoint.json
.venv-agent/bin/python -m agent.luna_digest_runner run NEW_JOB_DIR/checkpoint.json --stop-after validated
.venv-agent/bin/python -m agent.luna_digest_runner run NEW_JOB_DIR/checkpoint.json --resume
.venv-agent/bin/python -m agent.luna_digest_runner replay NEW_JOB_DIR/checkpoint.json
```

`prepare` 不调用模型；默认最多 4 次模型调用、12 次工具调用、240,000 输入字符和 900 秒累计执行时间。一个请求工具的模型 action 也计一次模型调用。`PAUSE` 文件用于在阶段结果持久化后、下一次调用预算预留前暂停；移除后显式 `--resume`。失败不自动重试，也不自动切换其他模型。`reviewed` 仅表示局部补丁审查通过，始终 `scope_kind=patch_only`、`admission=false`，不表示 PDF 全文消化完成。


## 跨行引用的确定性恢复

`recover_native_patch(source_checkpoint, output_dir)` 是零模型调用的恢复工具，仅接收终态 `needs_review`、保留真实响应及完整 CLI 工具审计的已拒绝任务。它重算诊断和字段权限，逐字符核对原PDF；恢复的是同条记录的字段引用，不是重新生成数值、单位、观点或引文。当前入口要求诊断中恰有一个原文数值载体待修复，claim ID由诊断动态决定。

输出分开保存原候选、模型原始响应、只含授权改动的候选、完整validator生成的归一化候选，以及字符坐标证明和字段差异。归一化附加字段属于代码派生元数据，不冒充模型修改。`verify_native_recovery(source_checkpoint, receipt_path)`可零调用重新计算全部恢复并核对artifact/hash；恢复结果固定为 `review_pending`、`admission=false`。下一步需独立上下文Luna审查原页和局部修改。

```python
from agent.luna_digest_native_recovery import recover_native_patch, verify_native_recovery
result = recover_native_patch("SOURCE_JOB/checkpoint.json", "NEW_RECOVERY_DIR")
verify_native_recovery("SOURCE_JOB/checkpoint.json", result["receipt_path"])
```

同目录不允许覆盖，保留原失败；不要修改源checkpoint或把新proof写回旧模型response。


局部恢复的复核入口为 `agent.luna_digest_native_review.review_native_recovery(receipt_path, output_dir)`：代码重算恢复证明、核对限定字段差异并提供完整原页，Luna只返回每个变更字段的判断。每个新目录限一次模型调用（超时300秒）；已有响应只回读核验，不重新调用。实际模型响应、用量和CLI工具审计均保存，模拟传输结果不能冒充真实运行。

```python
from agent.luna_digest_native_review import review_native_recovery
review = review_native_recovery("NEW_RECOVERY_DIR/native-recovery.json", "NEW_REVIEW_DIR")
```


## 真实样本验收结果与当前限制

铝样本完成4次真实Luna请求，65项相关代码测试通过。v2通过模型action调用host整页工具，保存工具结果后暂停并resume，未重复截图/模型响应。普通patch拦截错误引用；新增native恢复以零模型调用重建唯一字符证明，26候选通过原完整结构validator，但这不表示26条语义均已复审。

最后一次独立Luna复核支持c19的`-7.3%`恢复，拒绝c8从`wow`改`unknown`：原文“环比上周”明确了周度比较，旧词法校验规则却未覆盖这句话。这暴露的是需要单独修正并回归的校验规则，而不是应继续让模型顺从错误诊断。整体状态为`rejected`，不新增模型重试，不导入，不授予全文admission。

原始v1/v2失败、完整原页、各次prompt/response/usage、原生字符证明、独立review、repeat和最终存储核验都保留在`data/report_digest/luna-code-pilot/`。`root.final.json`为本轮事实口径；`root.final-protection-and-replay.json`确认原7PDF/250条、11历史版本及旧8核心/配置文件未变。两个Luna上下文仍是同一模型的不同调用，不是两个独立模型或数据源。


## 持续迭代更新：明确周度比较规则 v2（2026-11-13）

上轮独立review暴露的“环比上周”规则缺失已修复。当前measure规则为`report-digest-measure-v2`；只有同claim的比较基期、statement和原页字段证据支持新词组才认可wow，日期仍不推断。v1通过显式`measure_rules(LEGACY_VERSION)`保留。native恢复先核对当前完整诊断；不匹配时才重算v1，并且必须全部诊断完全相等，才允许重放旧scope。旧任务和旧rejected审查没有改写。

69项回归及原样本零模型重处理通过；原c8整条保持，新诊断不再要求错误地降为unknown。26条离线候选结构校验通过，仍不授予全文语义admission。旧35个产物、11历史版本保持；306条存储claim校验结果未变。详见`data/agent_improvements/20261113-weekly-comparison/result.json`。

持续工作方式已写入AGENTS.md：真实处理暴露问题后，定位根因，增加通用代码工具/规则或限定提示词，以原失败与反例验证，再回到实际报告处理并记录效果。既改进能力，也保留实际调用成本与未解决内容；不以格式通过替代语义正确。


## 工具阶段已改为单命令、默认零模型

新增`agent/luna_digest_flow.py`，操作见`docs/luna_digest_flow.md`。它以既有候选为输入，按当前诊断自动做原生字符载体恢复、完整结构校验、产物保存和复用；默认不调用模型，局部复核通过显式`--review`启用。三份真实既有候选首次及重跑均0模型，46项回归通过，全文语义/覆盖仍pending。既有Luna修订runner与旧收据保持，原发布数据没有变化。
