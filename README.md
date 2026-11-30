# ima 研报目录 API

包含腾讯官方 OpenAPI 工具，以及已验证的订阅研报导出、个人库上传和本地分类流程。基础 Python 工具只依赖标准库；批量流程还需要 Node.js、官方 ima 技能和用户授权的网页登录会话。

## NVMe 存储与 PostgreSQL

项目已整体迁移至 `/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra`；原 home 路径保留为软链接。存储规则已写入 [AGENTS.md](AGENTS.md)。PDF、压缩包、缓存、虚拟环境以及 PostgreSQL 数据和日志都位于 NVMe。

独立 PostgreSQL 16 数据目录为 `postgresql/data/`，数据库和 schema 均为 `ima_reports`，通过项目的本机 Unix socket 连接，用户服务 `ima-reports-postgres.service` 已启用自动启动。已导入 2,929 条报告记录和 2,793 条文件记录，完成重复导入和服务重启后的回读验证。连接和维护命令见 [数据库说明](docs/postgres_design.md)。

## 研报消化 Agent

已实现本地 PDF 拆页、原生文字与 bbox、RapidOCR 独立环境、候选表格/区域、整页渲染、证据校验、结构化陈述、摘要与图表登记、PostgreSQL 事务幂等入库，以及可阅读 HTML/Markdown 导出。PDF 解析使用 PyMuPDF/MuPDF，未使用 Rust 解析器。默认使用 **GPT-6.1 Terra 提取 + GPT-6.1 Sol 独立复核**。实际内容保留 `partial` 及未解决事项，不将页登记等同于全文充分理解。

从 [工程总入口](exports/engineering/index.html) 阅读本轮长文、工业硅和扫描测试结果、基本面图与验收回执，点击证据可回到原页。旧的 [8份历史试点](exports/pilot/index.html) 与 [Markdown 索引](exports/pilot/index.md) 单独保留。 当前累计10个真实源、41登记页，全部保留partial及缺口；本轮73项回归通过。18页铜使用已核实要点降级，4页工业硅全文摘要支持检查通过；单页v5探针仅验证与回滚，不替代整份报告。未启动全库模型消费。[操作说明](docs/agent_usage.md) 提供 `prepare / analyze / validate / ingest-analysis / export` 命令；[运行回执](data/agent/pilot_run.json) 区分会话辅助与非交互自动流程。

[基本面与图表维护说明](docs/fundamentals.md)支持显式指标/口径配置、源序列、观测修订与冲突、CSV 导出、图表模板和确定性重绘。候选及定性曲线不自动写成精确观测。自动长文分块、阶段缓存、Sol 全文综合与 Terra 支持性核对、有租约/心跳/恢复的 PG 持久队列已接入，worker 采用有限样本和调用/token 预留预算，默认全局并发上限 2。官方 World Bank、CSV/JSON 显式刷新、双轴/季节/多面板图和版本主数据也已接入；行业口径未核实的内容仍保留候选。可执行命令见[操作手册](docs/agent_usage.md)与[安装/健康/有限服务运维](docs/operations.md)，剩余质量验收与全库推广边界见 [PLAN.md](PLAN.md)。

## 商品期货批处理的当前结果

**已完成全部可获取报告的自动入库、下载和校验。** 从当前可见的 20,962 条目录（430 页、含子文件夹）中，按标题和品种关键词初筛 2,929 篇候选报告；2,893 篇已下载、存入个人知识库并通过逐篇回读确认，另有 36 篇源文件已删除。PDF 共 5,943,299,438 字节（约 5.54 GiB），2,893 篇的本地 SHA-256 与下载记录、上传回执一致。

结果和执行记录：

- `商品期货研报/处理状态.md`：汇总和各交易所数量。
- `商品期货研报/商品期货研报清单.csv`、`manifest.json`：逐篇下载、入库和最终回读状态。
- `data/bulk_transfer/status.json`：主任务最终状态；`official_cloud_readback.json` 为最终官方 API 回读结果。
- `商品期货研报/未能获取报告.csv`：36 篇已删除源文件的标题和报错。
- `data/bulk_transfer/receipts/`：逐篇上传回执，`ledger.jsonl`：执行记录。
- [GitHub 调研及成功方案](docs/github_transfer_research.md)：来源、限制、原先权限结论的修正。

本地 PDF 按交易所分类；个人库中当前写入根目录。分类基于标题规则，未经逐篇正文复核，综合及跨交易所报告单列。

### 批量脚本

`scripts/bulk_transfer.cjs` 依赖已登录的 ima 浏览器会话和内存中的协议适配器；它不是仅凭 OpenAPI Key 就能启动的独立下载器。上传子进程 `scripts/upload_pdf_to_ima.cjs` 严格使用已安装的官方技能。共享回执锁和已提交回执检查避免重叠执行造成重复入库；任何未解决的上传失败会暂停后续新上传。

```bash
# 更新清单，保留已完成文件的状态；不要重新运行分类脚本覆盖批量结果
python3 scripts/reconcile_transfer.py
# 任务结束后，校验本地 PDF 与原下载、已上传字节的 SHA-256
python3 scripts/reconcile_transfer.py --verify-sha256
# 分类规则和重复写入保护检查
python3 -m unittest test_classify_reports.py
node --test scripts/test_upload_receipt_guard.cjs
```

### 成功验证

最终使用官方 OpenAPI 分 58 页读取个人库，共 2,894 个条目（含原有使用指南），2,893 篇目标报告全部找到且标题一致，没有缺失。网页目录接口在最后核对时返回“服务繁忙”，该历史报错保留在 `data/bulk_transfer/browser_verification_error.json`；最终成功结果以 `official_cloud_readback.json` 为准。

《20261110_方正中期期货_能源日度策略报告.pdf》已全自动导出、校验、上传并在个人库回读找到，4,273,764 字节、27 页。证据见 `data/automatic_transfer_success.json` 和 `data/energy_upload_receipt.json`。用户此前手动加入个人库的《苯乙烯日度策略报告》也已成功下载，保留原有个人库条目。

下面保留最初官方接口的实测，**这些限制仅针对所述接口，不代表整个自动化流程不可行**。

## 直接读取订阅库的实测

2026-11-10 使用用户提供的凭证访问「智汇研」券商投行研报精选：

- `search_knowledge_base` 成功，库 ID 为 `ima_kb_MtF8IIQm`，账号为普通成员，已加入该订阅库。
- 知识库信息返回 21,054 个内容；这是服务返回的数量，未逐条盘点。
- `get_knowledge_list` 成功，首批 50 条已保存到 `data/catalog_first_page.json`；其中 5 个文件夹、44 篇 PDF、1 个 Excel。该批次不是完整目录，`is_end=false`。
- 对首篇 PDF 调用 `get_media_info` 返回 `220030`：`没有权限通过skill获取订阅知识库的文件，请前往ima客户端尝试`。回执保存在 `data/pdf_access_probe.json`，未下载 PDF。
- 结论：该账号可通过 OpenAPI 获取这个库的目录，原始文件下载被订阅库权限限制。MCP 封装同一接口也受相同权限约束。

凭证没有保存在项目文件中。

## 官方技能安装与复测

已从用户指定的腾讯官方下载地址安装 `ima-skill 1.1.10`，位置为
`/home/fanghaizhou/.codex/skills/ima-skill`。ZIP 的 SHA256 为
`7e0d07cae0f98145dc5147e84b77bcc557e2fc4b256b08907922637952c20a7b`。

直接运行官方包内 `ima_api.cjs` 复测：目录读取成功，媒体原文件接口仍返回
`220030` 和相同的订阅库权限提示。完整回执为 `data/official_skill_validation.json`。
此复测使用临时进程环境传入已提供的凭证，没有保存凭证文件。

## 使用

到 <https://ima.qq.com/agent-interface> 获取 Client ID 和 API Key。
脚本优先读取环境变量 `IMA_CLIENT_ID`、`IMA_API_KEY`；未设置时，交互终端会隐藏输入。

```bash
# 搜索目标知识库
python3 ima_api.py bases --query '智汇研'

# 保存当前文件夹首页，输出文件必须尚不存在
python3 ima_api.py --output data/catalog.json catalog --kb-id ima_kb_MtF8IIQm

# 获取根目录所有分页；不会自动进入子文件夹
python3 ima_api.py --output data/catalog_root_all.json catalog --kb-id ima_kb_MtF8IIQm --all

# 文件夹条目 media_type=99，使用其 media_id 作为 folder-id
python3 ima_api.py catalog --kb-id ima_kb_MtF8IIQm --folder-id FOLDER_ID --all

# 按关键词搜索资料；可通过 --cursor 继续翻页
python3 ima_api.py search --kb-id ima_kb_MtF8IIQm --query '银行'

# 对具备原文件访问权限的 PDF 进行下载
python3 ima_api.py download --media-id MEDIA_ID --file data/report.pdf
```

`catalog` 返回 `complete`、`next_cursor` 和条目列表；`--all` 跟随游标直至结束，并按 media_id 去重。订阅库实时更新时，分页期间的增删可能导致遗漏；需要完整快照时应在同步后核对。

所有请求使用 `POST https://ima.qq.com/openapi/wiki/v1/<endpoint>`，带上
`ima-openapi-clientid`、`ima-openapi-apikey` 和 `Content-Type: application/json`。
只有 `code=0` 才视为成功；脚本会原样报告业务错误码和消息。

成功的文件访问响应需提供 `data.url_info.url` 和可选的 `headers`；下载时只将这些响应头用于文件请求，不向文件域名转发 OpenAPI 凭证。

官方参考：

- [授权入口](https://ima.qq.com/agent-interface)
- [官方技能包 1.1.10](https://app-dl.ima.qq.com/skills/ima-skills-1.1.10.zip)，API 文档位于 `ima-skill/knowledge-base/references/api.md`
- [腾讯 Octop 的 ima 网关适配器](https://github.com/TencentCloud/Octop/blob/main/src/octop/infra/connectors/gateway/adapters/tencent_ima.py)
