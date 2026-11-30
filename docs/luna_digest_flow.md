# 默认零模型的工具处理流程

入口为 `agent/luna_digest_flow.py`。它处理已经存在的结构化候选、分析文档记录和原始PDF，自动选择准备、代码恢复或结果复用。当前用于减少原文数值载体的修复与阶段调度调用，不是从任意PDF直接完成全文消化的入口。

在项目根目录运行：

```bash
export TMPDIR="$PWD/tmp"
export PIP_CACHE_DIR="$PWD/.cache/pip"
export PYTHONPATH=.
.venv-agent/bin/python -m agent.luna_digest_flow process CANDIDATE_JSON DOCUMENT_JSON SOURCE_PDF JOB_DIR
```

默认不调用模型。相同参数及相同目录再次执行会核验来源、产物及代码/词表依赖，再复用结果。输入内容或相关依赖变化时应使用新任务目录，原任务保持原样。

代码先运行当前版本诊断。若只是原文数值载体夹入多数字或旁栏文字，代码用已有标量和单位检索原始证据；检索词不直接成为事实。只有唯一的原生字符位置、同claim证据、数字边界、符号、单位与源PDF哈希全部满足时，才恢复原字符载体。跨行只接受同栏相邻行的字符证明，不伪造连续quote；不改既有数值、单位、主体、观点或其他条目。

随后运行完整结构校验，保存原页图、字符坐标证明、诊断、限定修复与校验结果。中文单位、千分位、负号跨行与数字片段都有回归例；不能证明或仍存在其他问题的情况保留待处理。

| 状态 | 含义 |
|---|---|
| `structure_checked` | 无需这种机械修复，候选通过结构检查。 |
| `repaired_pending_document_review` | 代码完成载体恢复并通过结构检查，等待文档审核。 |
| `needs_semantic_work` | 证据不足、存在歧义、无法自动恢复或仍有其他校验问题。 |

以上均为 `scope_kind=patch_only`、`admission=false`，`full_semantic_status`和`coverage_status`保持`pending`。结构检查不计算遗漏是否已经补齐，也不直接入库。

可选局部复核：

```bash
.venv-agent/bin/python -m agent.luna_digest_flow process CANDIDATE_JSON DOCUMENT_JSON SOURCE_PDF JOB_DIR --review
```

仅显式指定`--review`才允许一次Luna局部复核。宿主提供完整原页、字段证据及字符证明；最多4个受影响页、240,000输入字符和300秒。请求、schema、响应与原始usage/meta均留在任务目录，CLI工具事件必须有完整的零调用审计；此审计不等于执行前物理禁用所有CLI能力。

完成后重跑复用复核结果；调用失败或预留后中断不会自动重试。任务目录中的`PAUSE`文件在模型预留前生效，移除后可重新执行相同命令。测试传输明确标记`simulation`/`fake`，不能当作真实审查复用。单次局部复核通过也不授予全文准入。

2026-11-13验收：46项相关测试通过。真实单命令处理原铝、碳酸锂、铂钯三份既有候选，再原样重复：铝自动恢复`-7.3%`，其余两份不做无意义修复；首次与重跑均0模型调用，工具产物字节保持。原文语义与遗漏仍待全文审核；原7PDF/250条发布数据、11历史版本未变。

收据：`data/agent_improvements/20261113-deterministic-flow/result.json`。可选Luna分支本轮使用模拟传输测试，没有为了验证机械修复而额外调用真实模型。
