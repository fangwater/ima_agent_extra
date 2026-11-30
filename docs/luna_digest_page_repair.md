# 保留原响应的页面修复

入口：`agent.luna_digest_page_repair`。此入口处理已有首次抽取响应，不重新抽取整页，不写数据库，也不授予全文准入。

```bash
export TMPDIR="$PWD/tmp"
export PIP_CACHE_DIR="$PWD/.cache/pip"
PYTHONPATH=. .venv-agent/bin/python -m agent.luna_digest_page_repair \
  data/agent_improvements/20261114-initial-batch/runs/alumina 1 \
  data/agent_improvements/example-repair
```

默认只执行代码阶段。显式添加 `--semantic` 后，每页至多一次 Luna 字段补丁和一次不同上下文的 Luna 局部复核；不是两种独立模型。使用 `--issues-json` 可附加已有审核提出的具体问题，每项包含 `claim_key`、`reason`，可选 `source_path` 会绑定问题来源的文件哈希。自动估值依据问题与逐条校验失败也进入宿主队列。

## 执行边界

1. 核验原始运行收据、全部文件、响应、原 PDF 和模型零工具审计。
2. 代码仅恢复唯一的空白差异、去除完全重复字段、补齐模型已选择且能由同页原生文字证明的引用。数值、方向、单位、时间和来源含义不由代码猜测。
3. 对仍未解决的条目生成字段补丁范围；旧共享实体、非选中条目和未修改字段保持。模型可以明确保留待办。多个数值仅触发“允许检查是否应拆分”，不是代码断言应拆分。
4. 拆分必须明确旧条目与新条目的对应关系，旧条目保存在 `retained_predecessors`；原抽取产物始终不改写。标量使用字符串/null，避免浮点转换。
5. 逐条运行原有结构及证据校验，独立保存全部失败候选。新复核仅处理改变或存在具体争议的有效条目。字段问题采用结构化数组；即使模型同时给出 supported 标签，非空字段问题仍产生阻断状态。
6. 页面遗漏、来源缺口及图表可读性分别保留。价格区间关系尚不在本补丁协议中，不能靠删除量化含义冒充完整结构化。

## 保存、预算与复用

每次修复在新目录保存机械证明、补丁范围、原始模型响应、实际补丁、拆分前记录、逐条投影及审核；旧失败和旧正面审核保持。运行绑定源码、规则、分类表、PyMuPDF版本和来源。完成后同一参数重跑是零调用复用；改变规则或输入须新目录。中断或失败不会自动重试，也不能靠删除 reservation 重开调用。

`model_calls` 是本次真实报告处理请求数，模拟请求单列。开发期编写/检查工具的 AI 使用不算生产报告处理的零调用。历史审核不会因为新工具生成了有效 JSON 而被替换。完整来源角色和全文覆盖仍需原有准入检查。

这一路线目前是隔离验收入口，未迁移生产默认模型。实际批次及剩余问题记录在 `PLAN.md` 和 `data/agent_improvements/20261114-comprehensive-repair/`。

## 后续修复与兼容性

`luna_digest_patch_followup.process(source_repair, output_dir, diagnostic_patch=False)` 可在新目录核验并复用已返回的补丁。它不会重提取PDF：代码删除无内容的多余补丁行；明确字段编辑与preserve标签冲突时，仅建立待复核候选，原标签、原因和字段内容全部保留。pending与非空编辑等冲突继续拒绝。`diagnostic_patch=True` 才允许再进行一次有具体字段诊断的Luna补丁；不能把它用作无限重试。

`luna_digest_wire_diagnostics.diagnose` 一次收集独立的字段合同问题；`luna_digest_progress.page_ledger` 按未改变的完整子图继承审核，保留拆分对应关系和历史分歧。结构化审核 issues 非空时不能计为支持。

wire-repair-v2 对同一已绑定引文中重复出现、文字完全相同的标量字串保存所有位置，只恢复空白，不选择一个位置；实体和statement仍保留原有位置限制。新版依赖不能冒充旧运行。该批v1源码快照与升级前零调用重跑凭证均已保存。

本批已得到74条活动候选，38条局部支持、12条字段审核阻断、24条结构/证据待修。25次真实模型调用的完整明细在 `call-ledger.json`，包含首次抽取和复核，不能把单独的机械恢复零调用说成整份PDF零AI。
