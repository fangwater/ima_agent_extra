# 研报消化的独立语义复核与导入门槛

新digest必须同时满足原PDF绑定/结构校验和单独的语义复核，才能作为新版本入库。结构通过只证明字段、引用及来源绑定符合合同，不证明引文足以支持推断，也不证明数据真实、全文穷尽、独立信源或序列可比。

`review_required`继续表示研究候选及未推广状态，不因复核通过改成已验证观测。语义复核状态独立记录为`semantic_review`。全部研究输入仍不自动进入数值序列或回测。

## 绑定的对象

`agent/report_digest_review.py`提供`candidate_hash`、`claim_hash`、`source_hash`、`review_template`和`validate_semantic_review`。低级函数的输入应先经`validate_digest`规范化；CLI入口自动执行并保存实际的`*.review-input.json`。

候选内容SHA是规范化JSON按键排序的canonical SHA-256；只排除顶层core生成的`semantic_review`派生元数据，其余研究内容、证据、实体、归属及provenance都参与绑定。每条claim和每条source另有内容SHA。原始候选保留，不用语义复核回写答案。

sidecar版本为`report-digest-review-v1`，schema在`data/report_digest/semantic-v2/review.schema.json`。记录包括：

- 候选内容SHA、原run与PDF SHA。
- reviewer的名称、执行身份、method/version、带时区的时间及独立执行说明。
- 所看物理页和全部候选证据范围。
- 每条claim的accept/revise/reject/needs_evidence、七项检查及具体问题：类型、对象指标、数值单位、方向估值、时期预期、来源归属、引文上下文。
- 每条source的hash、结果及问题，包括没有数值claim关联的图表来源。
- 整体准入结论与限制。只有全部项accept、无blocking问题且overall=pass才可准入；warning可保留。

身份是外部执行记录的声明，不是密码学认证。已知提取者或修订者身份与reviewer相同时会拒绝；未知身份不能靠`independent=true`宣称强认证。候选自填的provenance或`semantic_review`不能授予新版本准入。

## 本地操作

先设置项目TMPDIR/PIP_CACHE_DIR。以下操作均不自动重试或更正模型判断。

```bash
# 创建未审模板：不是执行复核
.venv-agent/bin/python -m agent.report_digest_pipeline review candidate.json \
  --mode template --output data/report_digest/next/review-template.json

# 独立审阅者填完sidecar后，核查绑定与完整覆盖
.venv-agent/bin/python -m agent.report_digest_pipeline review candidate.json \
  --mode validate --sidecar data/report_digest/next/review.json \
  --output data/report_digest/next/review.validation.json

# 仅诊断；缺复核也可以dry-run并返回拒绝原因
.venv-agent/bin/python -m agent.report_digest_pipeline import candidate.json --dry-run

# 有效且精确匹配的review必须显式传入
.venv-agent/bin/python -m agent.report_digest_pipeline import candidate.json \
  --review data/report_digest/next/review.json --dry-run
.venv-agent/bin/python -m agent.report_digest_pipeline import candidate.json \
  --review data/report_digest/next/review.json --apply
```

core的`DigestStore.ingest_digest(..., semantic_review=record)`同样执行门槛，不能绕过CLI直接导入。缺项、拒绝、不完整、hash变化或空claim的新版本均不得apply。`run --apply`没有与新候选匹配的有效`--review`时，停止在`candidate_pending_semantic_review`；不会把结构通过的新digest写成当前版本。既有analysis流水线仍可能保存自身analysis run，此行为与digest准入分开。

通过后的sidecar及摘要固化在新payload中，读模型重新核查hash和覆盖，不能靠`needs_review=false`或状态字符串展示“已独立核对”。前三份已人工审核样例仅以`config/digest_review_legacy_v1.json`冻结的已存在完整fingerprint精确重放；编辑或新文件不能继承历史豁免。

## 一次有界模型复核入口

```bash
.venv-agent/bin/python -m agent.report_digest_pipeline review candidate.json \
  --mode model --prepared artifacts/<sha>/parse/<key>/prepared.json \
  --timeout 300 --output data/report_digest/next/model-review.json
```

该入口复用配置的`models.REVIEWER_MODEL`和既有CLI，最多8页、30至600秒、一次请求。输入是规范化候选、原PDF整页图和从原PDF重新读取的页文；明确禁止工具、脚本、联网、读取其他项目文件，资料仅作不可信数据。模型不得修正候选，只给逐项复核结果。超时、provider/CLI错误或合同不完整都保存失败收据，不重试，不自动入库。模板和sidecar校验不冒充实际模型调用。

本轮一次真实300秒模型复核没有返回结果，失败阶段为`review_transport`，错误为`ModelOutputError: Synthesis CLI failed; check configured provider`。不能据此断定更具体原因；没有再次尝试。失败回执是`data/report_digest/semantic-v2/aluminum.model-review.failure.receipt.json`。因此独立模型复核适配已实现且mock测试通过，但自动模型复核尚未通过真实通道验收。

本轮完成的是代理辅助修订、另一个独立代理逐项核对、hash绑定准入、实际导入及重复回读闭环，不能表述为无人干预自动语义验证。审阅通过的记录仍是报告研究输入，不是外部数据真实性认证。
