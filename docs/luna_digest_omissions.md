# 从覆盖遗漏生成局部处理任务

此前碳酸锂的整篇补漏返回空候选，铂钯的整篇补漏超时。已有条目、遗漏原文和独立审核记录都在，重复提交整篇会增加开销，也容易丢失成功内容。

`agent/luna_digest_omissions.py`负责准备任务，不负责抽取或批准入库。它核对原PDF、候选、独立语义审核、全文覆盖收据，再按既有遗漏逐项绑定原文位置、相邻原生文本行、相关已提取条目以及整页截图。原审核中的类型、主体和指标仍是历史模型判断；代码生成任务不代表重新认可这些判断。

处理边界：

- 每个原遗漏都有独立任务，保留原`omission_id`。一项遗漏可能包含多个待补数据，任务数不等于将来新增claim数。
- 重复原文保留全部匹配位置，不凭标题或相似词决定图表位置。相邻文本仅作为上下文，不证明同栏、同一指标或事实关系。
- 整页截图按页共享，保留足够宽度用于查询。原有图表不可读状态继续保留；截图生成成功不代表能可靠读取曲线数值。
- 相关旧claim用于避免重复抽取，不自动合并、不增加`ref_count`。来源角色修订、已有字段问题、未读页等仍在待办中。
- 超出上下文预算的任务保留并标明原因，不截断后冒充完整输入。后续需要进一步限定证据范围。
- 输入、依赖和产物一致时复用；变化后需建立新任务目录。原候选、历史审核和失败记录保持原样。

准备过程没有模型调用，也不写数据库。所有任务仍待语义处理；补漏后还需要核验新条目、遗漏对应关系、完整覆盖和来源角色，现有准入要求继续适用。本模块尚未提供自动调用Luna和合并补漏结果的执行器。

在项目根目录执行：

```bash
export TMPDIR="$PWD/tmp"
export PIP_CACHE_DIR="$PWD/.cache/pip"
export PYTHONPATH=.
.venv-agent/bin/python -m agent.luna_digest_omissions \
  CANDIDATE_JSON DOCUMENT_JSON SOURCE_PDF \
  INDEPENDENT_REVIEW_JSON COVERAGE_SUMMARY_JSON JOB_DIR \
  --max-packet-chars 30000
```

Python入口为`prepare(candidate_path, document_path, pdf_path, review_path, coverage_path, job_dir, *, max_packet_chars=30000)`。参数预算按每项任务的紧凑JSON字符数核对，不能等同于模型token预算。相同任务目录重复运行时，预算也是复用条件之一。

输出包括`tasks.json`、`blocker-backlog.json`、共享的`native-pages.json`、`resources/`下的整页截图、`inputs/`下的原始输入副本，以及记录依赖和产物哈希的`manifest.json`。这些是宿主待办材料；未来执行器必须检查任务状态、证据和预算，不能把整个目录或所有任务一次性发送给模型。清单完整性校验用于发现误改，不是对审核者身份的密码学认证。

2026-11-13真实验收：碳酸锂27项、铂钯30项遗漏全部生成任务，两份各共享1张整页图；全部在默认30,000字符预算内。保留2项和16项重复引文歧义，所有任务仍为`pending_semantics`。首次和重复CLI均0报告处理模型调用，重跑产物字节不变。38项相关测试通过，原始材料、历史审核和数据库版本未改动。验收收据位于`data/agent_improvements/20261113-omission-packets/result.json`。
