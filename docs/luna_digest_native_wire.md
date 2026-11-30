# 原生跨行证据、区间和数值归档

入口 `agent.luna_digest_native_wire` 消化已保存的页面候选，不重新提取PDF。默认只运行代码；`--review` 才允许对新恢复或实际改变的条目作一次局部 Luna 复核。

```bash
export TMPDIR="$PWD/tmp"
export PIP_CACHE_DIR="$PWD/.cache/pip"
PYTHONPATH=. .venv-agent/bin/python -m agent.luna_digest_native_wire \
  data/agent_improvements/20261114-comprehensive-repair/followup/silicon-p3 \
  data/agent_improvements/example-native-wire --point-scalars --review
```

输入是具有完整 `run.json`/`run.sha256`、`wire-final.json` 的旧页面修复或本入口的完成目录。输出必须使用新目录。相同输入、选项和依赖下重跑只核验并复用结果；改变源码、规则或开启新选项需要新目录。中断和失败保留预留，不自动重试。

## 代码负责什么

- **原生证据**：新接口显式使用 `luna-digest-omission-delta-v2-native`。逐字引文保持原样；跨行字段只有在原PDF字符、相邻同行栏几何、引用范围和唯一位置均有证明时才可成立。数字截断、丢失符号、跨列拼接、缺少下一行引用继续拒绝。
- **引用补齐**：仅补模型已选择的实体原始证据，或当前条目证据范围内、可由唯一字符路径证明的数值载体引用；不搜索任意页面寻找相似数字，不更换主体/指标。引用重复次数不代表独立来源数。
- **区间承接**：仅当模型已声明 `measure_type=range`，原文两端、单位及顺序均可证明且没有标量时，补齐冗余的 `value_relation=range`。支持连字符及原文最低/最高表达；保留两端原始数字，Decimal数值另存证明，不取中点、不改单位、不将一端当作观测值。已有冲突或 unknown 关系不被覆盖。
- **点值归档**：`--point-scalars` 只把模型已选择的单个原文数字复制到缺省的 `value` 列。必须已声明 level、已有单位、完整边界与原页证据一致；不缩放、不四舍五入、不猜单位。显式 `value=null`、区间、阈值、近似或不完整单位保持待办。
- **量化覆盖检查**：原文数字在 `raw_value_text` 中、标准数值却缺失时，单独记录覆盖缺口。不能因为模型认为一句话符合原文就把数量归档标成完整。“突破700万吨”不能自动写成精确库存700万吨。

## 复核与产物

Luna只看新恢复/改变的条目、必要引用子图和完整原页截图；未变化条目不反复送审。复核保留 supported、具体字段问题、来源及其他遗漏。结构校验、语义支持、量化完整性和全文准入是不同状态。

主要文件：`bindings.json` 保存引用及字符证明；`ranges.json` 保存区间两端；`point-scalars.json` 保存可选点值复制；`quantity-coverage.json` 保存量化缺口；`projection-final.json` 保存逐条结构分区；`review-normalized.json` 保存真实审核；`run.json` 保存版本、依赖、计数和产物哈希。原始模型响应及历史失败目录不改写。

本入口不写数据库、不授予可比序列或全文准入。来源生产者/数据产品/作者角色、引用计数、未处理页、图表和上下文关系仍按完整准入流程处理。两个Luna上下文不是两个独立模型或来源。

## 兼容边界

`luna_digest_omission_delta.schema/merge` 和 `luna_digest_initial_projection.project` 新增显式 `contract_version` 参数，默认仍为旧接口。旧版7页完整投影已逐字回放比较；当前源码哈希变化不会冒充旧运行，升级前源码快照另存。`numeric_range_carrier` 的既有生产覆盖规则没有被静默改写，本入口的新增范围证明不自动迁移生产默认流程。

真实验证及成本见 `data/agent_improvements/20261114-native-wire/` 与 `PLAN.md`。报告处理调用、代码恢复、复用及开发期AI用量分别核算。
