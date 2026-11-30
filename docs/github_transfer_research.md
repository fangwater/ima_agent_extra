# GitHub 调研与自动转存验证

2026-11-10 核查。结论：**可以自动完成订阅库 PDF 下载和个人库入库，已经实测成功并执行批量任务。** 已验证的是“导出 PDF 再上传”，尚未找到在本账号上成功的“一步直接复制”请求。

| 项目 | 已核查的能力 | 对本次任务的作用 |
| --- | --- | --- |
| [William-Trader/ima-downloader](https://github.com/William-Trader/ima-downloader) | 已登录网页内采集目录；加密的文件导出请求；原文件下载 | 提供有效的导出协议线索，已据此独立实现并验证 |
| [lesterppo/hermes-ima-cli](https://github.com/lesterppo/hermes-ima-cli) | 文件上传、个人库提交；说明不同客户端请求配置的行为差异 | 支持进一步检查协议差异；本次上传实际使用官方技能 |
| [chenxiccc/obsidian-ima.copilot-sync](https://github.com/chenxiccc/obsidian-ima.copilot-sync) | 基于官方 API 同步；明确订阅/公共库文件只能同步摘要 | 解释仅使用官方 OpenAPI 时的限制，不能推出其他已登录导出方式也不可行 |
| [highkay/tencent-ima-copilot-mcp](https://github.com/highkay/tencent-ima-copilot-mcp) | MCP 的 `ask`、`ask_with_kb`；登录态和 SSE 问答 | 没有订阅文件复制或下载工具，安装本身不能解决转存 |

本次还检视了 ima-note-mcp、ima-kb-mcp、ima-sync、ima-knowledge-extract 等项目；大多包装官方笔记、检索或上传接口，没有独立验证订阅文件转存。

## 已验证的流程

1. 使用用户扫码授权且仍有效的 ima 浏览器会话读取订阅库目录。
2. 在该登录会话中调用文件导出接口，接收服务端返回的文件链接和文件请求头。
3. 下载原始 PDF，核对 PDF 签名、服务端返回的文件大小，并计算 SHA-256。
4. 严格按已安装的官方 ima 技能执行：原始文件预检 → 重名检查 → 创建媒体 → 原始二进制上传 → 加入「方海舟的知识库」。上传失败不继续提交。
5. 重新列出个人知识库，用新条目确认实际入库。批次结束时再次全量回读核对。

首先成功验证《20261110_方正中期期货_能源日度策略报告.pdf》：4,273,764 字节、27 页，标题、作者、日期与目标一致；自动上传后在个人库回读找到，条目归用户所有。

证据：`data/automatic_transfer_success.json`、`data/community_media_content_validation.json`、`data/energy_upload_receipt.json`。批量进度见 `data/bulk_transfer/status.json`，逐篇回执见 `data/bulk_transfer/receipts/`，整理后的结果见 `商品期货研报/处理状态.md` 和 `manifest.json`。

## 为什么之前会出现权限错误

- 官方 OpenAPI 的 `get_media_info` 对订阅文件返回 `220030`，明示不能通过 skill 读取订阅库原文件。这是真实的**该接口限制**。
- 网页普通请求配置返回“请前往客户端查看内容”。已登录状态本身有效，因为同时能正常读目录。
- 在实际登录页内补全 Origin、Referer、浏览器会话后，直接复制接口仍返回 `80001`。因此只补请求头不够，且具体复制接口的正确调用方式仍未确定。
- 社区下载项目指出另一套文件导出协议。使用扩展客户端配置及其安全封包后，服务端成功返回原文件。该步骤需要已登录会话，**仅有 Client ID 和 API Key 仍不足以读取订阅 PDF**。
- 因而此前“所有 API 都无法完成自动化”的结论过宽；目前完成自动化依赖已登录导出接口与官方上传接口的组合。

技术参考：

- [ima-downloader/api.ts](https://github.com/William-Trader/ima-downloader/blob/main/extension/lib/ima/api.ts)
- [ima-downloader/crypto.ts](https://github.com/William-Trader/ima-downloader/blob/main/extension/lib/ima/crypto.ts)
- [ima-downloader/account.ts](https://github.com/William-Trader/ima-downloader/blob/main/extension/lib/ima/account.ts)
- [ima-downloader/constants.ts](https://github.com/William-Trader/ima-downloader/blob/main/extension/lib/ima/constants.ts)
- [hermes-ima-cli/ima.py](https://github.com/lesterppo/hermes-ima-cli/blob/main/ima.py)
- [Obsidian 同步插件的能力说明](https://github.com/chenxiccc/obsidian-ima.copilot-sync/blob/main/README.md)

## 实现与适用范围

本项目 `scripts/subscribed_media_export.cjs` 使用 Node 标准加密库独立实现安全封包：AES-128-GCM 加密请求、RSA-OAEP SHA-256 封装随机密钥。公开的服务端公钥不是账号私钥。未接入社区项目的扩展、授权服务或商业后台。

协议线索来自 William-Trader；其项目声明 Copyright (c) 2026 William-Trader，使用 [PolyForm Noncommercial License 1.0.0](https://github.com/William-Trader/ima-downloader/blob/main/LICENSE)，源码含版权和水印。所查阅的上游文件在临时调研目录原样保留，未移除声明或将其代码整段集成进本项目。这里记录来源，不把上游项目当作官方保证。

账号凭证、登录头、临时文件链接和 COS 临时密钥不写入执行回执。文件服务器只接收服务端返回的文件请求头；官方 OpenAPI 密钥不转发给它。下载及上传保持 PDF 字节不变。真实的账号配额、存储或授权错误会暂停对应步骤。

本地按交易所归档；本批次入库目标是个人库根目录。筛选以标题和品种关键词为依据，属于候选筛选，没有逐篇审阅正文。订阅库实时更新，因此目录快照反映采集当时可见内容，不能保证涵盖之后的新报告。此导出协议不是官方公开稳定 API，后续版本变动可能需要适配。

## 本次目录快照的源文件缺失

下载阶段结束时，初筛 2,929 篇中 2,893 篇成功保存原始 PDF，36 篇明确返回“当前内容已被删除”。缺失条目保留在清单中，不把它们算作已下载或已入库。最终压缩包只包含成功获取且完成入库回读的报告，附缺失清单；完整目录快照与可获取报告的完成状态分别统计。

## 批量检查与写入节奏

官方技能明确支持一次检查 1–2,000 个文件名。剩余文件逐篇运行原始文件预检后，本次一次检查了 1,414 个文件名，结果均无重名，回执为 `data/bulk_transfer/batch_duplicate_check.json`。上传进程只在文件名、目标库、文件大小和 SHA-256 一致且回执未过期时复用该检查；其他文件仍单独检查。创建媒体接口同样会频控，因此批量检查没有取消服务端写入限制。

共享回执锁保证同一份文件只有一个上传流程；已提交的回执再次核对文件与目标后直接复用，未解决的旧回执不自动重写。有限并发消费者与主任务共用这些保护，实际频控响应按等待重试处理，其他失败停止后续新上传。

## 最终结果

2,893 篇可获取 PDF 全部下载并加入「方海舟的知识库」，PDF 共 5,943,299,438 字节。最终官方 OpenAPI 回读 58 页、2,894 个条目（含原有使用指南），2,893 篇目标报告全部找到、标题一致，无缺失；本地逐篇 SHA-256 校验通过。36 篇源文件已删除，未计入成功数。网页目录接口在最终核对时返回“服务繁忙”，官方 API 正常完成回读；此处仍不能由单个网页接口报错推出整体权限不足。
