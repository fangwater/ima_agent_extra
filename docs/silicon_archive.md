# 硅专题数据归档

[打开可筛选归档表](../exports/silicon_archive/index.html) · [下载Excel](../exports/silicon_archive/archive.xlsx) · [JSON](../exports/silicon_archive/records.json) · [CSV](../exports/silicon_archive/records.csv)

本轮硅专题交付是原报告数据归档和结构化作者观点，不是通用摘要。页面只呈现原文、类型、指标、口径、日期、覆盖与缺口；禁止添加助手主观市场判断。已有通用摘要工程保留供其他任务，不作为本轮归档内容。

契约为 [contract.json](../data/agent/silicon_archive/contract.json)，记录格式为逐条 JSONL。专题关联 `commodity` 与实际统计对象 `subject` 分开：工业硅报告中的有机硅DMC、铝合金等必须保留各自对象，不能冒充工业硅指标。

类型分为 `reported_observation`（报告所述观测）、`statistical_estimate`（统计估计）、`forecast`（未来预测）、`author_view`（作者判断）。这些是报告陈述类型，不是市场真实性认证；`report_consistent` 仅表示与报告一致。估计、预测、观点独立存放，不写入实际观测表。作者所称“需求疲弱”“库存压力大”归判断，不能当事实数值。

每条必须保留原PDF SHA、机构、报告日期、真实物理页、逐字引文或明确图读证据。导入会重新核对原件SHA、物理页和原生引文；无逐点标签的曲线不产生精确数值。视图和导出保留原文及来源版本。报告内日期优先；文件名日期为 `catalog_date`，日期来源、冲突状态单列，统计期不明保持 null，不用报告日补齐。

数值用十进制字符串，原值和单位直接归档，不隐式换算。数字已读清但单位未知时保留数值、unit=null，且只能标 needs_review、不可作为可比或标准观测。报告机构不明同样保留 null 待核，不从标题臆补。区间预测保留 `range_low/range_high`、目标对象/合约、期限原文及可确定的起止；value 为 null 不代表区间丢失。方向文字为“下降5.5%”时保留原文字面数值和下降含义，不擅自添加原文没有的负号。

作者观点保留 `target_variable`、原文方向、期限、条件/驱动、作者及证据；`view_kind` 区分状态判断、趋势预期、价格预期、策略建议、风险条件。旧记录缺分类显示 unspecified；建议做多不自动等同价格上涨，库存偏高不自动变成价格下跌。原文无法给方向时为 unspecified。

比较key包含专题、实际对象、记录类型、指标、适用口径及单位；观点另含目标、view_kind和明确期限。未知维度、来源或期限使记录进入独立的 `review_required` key，不把未知统一成一条可比序列。确不适用的维度可通过 `dimension_applicability` 明示 not_applicable，并附 `dimension_applicability_reason`；不能用“不适用”掩盖未知。“compatible_identity”仅指声明的身份字段可对齐，不认证市场事实。当前候选对照表可以并列原文，缺口原因单列。

仅使用项目PG5435的 `ima_reports.analysis_silicon_archive`，通过原SHA关联files/reports。归档每次修改形成新版本；同内容重跑复用，整批验证失败回滚。已有analysis runs和原PDF不修改，历史记录仍保留。

```bash
export TMPDIR=/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/tmp
export PIP_CACHE_DIR=/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/.cache/pip
.venv-agent/bin/python -m agent.silicon_archive import data/agent/silicon_archive/industrial_silicon_records.jsonl
.venv-agent/bin/python -m agent.silicon_archive import data/agent/silicon_archive/industrial_silicon_records.jsonl --apply
.venv-agent/bin/python -m agent.silicon_archive export exports/silicon_archive
```

导出包括 `records.json`、CSV、可按类型/原文筛选的HTML，以及 `archive.xlsx` 八sheet：报告观测、统计估计、未来预测、作者判断、观点候选对照、可比组、覆盖缺口、完整机器字段。主表为中文，另有可数值排序的单值/上下限单元格，原文阈值（如“9万吨以下”）独立保留；超过Excel15位精度的值保留有标识的文本。原PDF链接定位到物理页。筛选API为 `SiliconArchive.records(commodity=..., record_type=...)`，默认返回每个原SHA/记录ID的最新版本。

最终冻结三份ledger共 **671条报告归档条目/引用，来自54个原PDF SHA，证据涉及110个物理页**。其中495条报告所述观测、11条统计估计、36条未来预测、129条作者判断；542条包含明确数值或区间。这些是报告引用计数，不是独立市场观测数；同文异SHA和重复转引保留原始来源与重复线索，不据此增加独立验证权重。

`source_consistency` 为183条 report_consistent、488条 needs_review；**严格可比身份组为0**，全部671条的口径比较仍待核。165条作者观点/预测进入候选对照表，按明确实际对象、目标原文/合约并列，保留方向、上下限、期限、条件、驱动和差异原因；这不代表口径已统一，不合并、不求平均。

覆盖目录包括54份、833页原件；全部仍为 partial，110个证据页也不能被称为整页完整归档。覆盖缺口sheet/HTML逐份列出总页数、原生文本提取页数、确认的原生已读页（未知则空）、有记录页和未确认完整归档页；当前没有任何页被声明完整归档。31个工业硅图形候选另存 `data/agent/silicon_archive/industrial_silicon_chart_candidates.json`，并非所有图形的全面登记。无标签曲线、扫描图表未核区域、原文未说明的方法/样本、日期及期限不估补；非硅章节不作为本专题数据。

最终回执为 `data/agent/silicon_archive/import_receipt.json`：all_records.jsonl 完整dry-run通过，正式提交后671条重复导入全部复用，当前(source_sha,external_id)集合与三份冻结ledger完全相同，活动残项为0；历史版本保留。原catalog仍2929报告/2793唯一PDF，原标准及来源限定观测表合计185版本未增加。7项归档专项测试通过（含PG回滚、幂等、证据、数字符号/范围/单位与不可比检查），回执 `test_receipt.json`。
