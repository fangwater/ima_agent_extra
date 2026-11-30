# 使用 Luna 研报分类规则

规则正文是 [luna_report_classification.md](luna_report_classification.md)，由程序原样读取为system prompt。共享分类ID来自 `agent/report_taxonomy.py`；本地输入及输出合同由 `agent/luna_classification.py` 生成。规则要求语义归纳，并不要求主题名称逐字出现在报告中。

当前规则版本为 `luna-semantic-rules-v2`。v2依据v1独立审评反馈加固证据充分性，使用相同12篇再次试跑；这不是独立新样本准确率。v1规范、任务、结果及评审保留在冻结的 `data/luna_classification/pilot-v1/`，仅按该冻结包及其原有校验记录复现；当前validator只接受v2，不用新规范重写或重新解释v1引用校验结果。

## 准备一次小规模任务

在项目物理根目录运行，临时文件与缓存仍留在NVMe：

```bash
export TMPDIR="$PWD/tmp"
export PIP_CACHE_DIR="$PWD/.cache/pip"
.venv-agent/bin/python scripts/prepare_luna_classification.py prepare \
  --selection data/report_categories/luna-pilot-v1/sample_selection.json \
  --output data/luna_classification/pilot-v2-new
```

selection只需包含公开ID，例如 `{"entries":[{"public_id":"…"}]}`；也接受对象数组。程序只读取ID，再从本地完整catalog重建原标题、缓存简介与有效用户覆盖，不把评审预期、历史分类、筛选理由或其他报告结果送入模型。每次最多12篇，输出目录必须为空，不能指向现有发布目录、报告目录或数据库目录。

输出包括 `rules.md`、`taxonomy.json`、`result.schema.json`、`manifest.json`、`tasks/` 和空的 `results/`。当前12篇试点位于 `data/luna_classification/pilot-v2/`。其正文来源合计约3,618字，规则约4,713字；共享taxonomy及schema可各读一次。任务不裁剪缓存字符串，但缓存本身可能已经被上游截断；两者须区分。

## 交给 Luna 与校验结果

运行模式是 `agent_assisted`：由操作者明确选择Luna代理，提供共享规则、taxonomy、schema及指定任务，逐篇按schema生成JSON，并写入隔离的 `results/`。这不是模型API批处理或自动调度；准备脚本不会调用模型、登录、下载、提取PDF或发布目录。没有可信执行环境返回模型名时，`returned_model` 保持null。

程序调用方也可使用 `build_prompt(task)` 获取唯一规范正文及任务结构，不另写一套提示。若已有经过核对的真实本地PDF物理页摘录，可用 `make_task(..., pdf_fragments=[...])` 显式提供本篇公开ID、物理页、PDF SHA-256及摘录。该接口校验来源身份和结构，不替代原PDF摘录真实性检查，不会自行读取PDF。

每个结果单独校验：

```bash
.venv-agent/bin/python scripts/prepare_luna_classification.py validate \
  --task data/luna_classification/pilot-v2/tasks/01-0cf8b5f191ae444b324bdf166354c0e7.json \
  --result data/luna_classification/pilot-v2/results/01-0cf8b5f191ae444b324bdf166354c0e7.json \
  --output data/luna_classification/pilot-v2/results/01-validation.json
```

通过表示身份、版本、受控ID与原样引用符合合同，不代表语义支持已获独立确认，更不代表全文已读。频率与覆盖期混淆等疑点会列入质量警告，需审阅；无法判断时保留null、问题和证据缺口。27个主题不足以表达时可提出带证据的新主题建议，由后续审阅决定是否扩展共享taxonomy，模型不能自行添加受控ID。

## 复用与重跑

任务记录公开ID、原标题及原简介SHA、实际模型输入SHA、规则和taxonomy版本及SHA、完整task SHA。规则与输入哈希一致时可复用已校验结果，继续保留其模型来源与限制；不得将另一个任务的结果当作本篇结果。

原标题、简介、用户覆盖、PDF摘录或规范发生变化，应新建任务目录并重新准备、校验；旧任务和结果保留供审计。新证据只对其精确身份生效，不把跨报告上下文当作本篇原文。本轮没有接入全局模型路由，也不会自动覆盖现有19,619条分类；任何扩大试点或发布须另行形成可审阅变更。
