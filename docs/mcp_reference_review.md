# highkay/tencent-ima-copilot-mcp 参考核对

后续已找到并验证“已登录导出 PDF → 官方技能上传”的自动流程，见 [GitHub 调研与成功方案](github_transfer_research.md)。下文的复制失败只描述对应直接复制请求，不代表目前自动转存仍未成功。

核查来源：<https://github.com/highkay/tencent-ima-copilot-mcp> 的 main 分支。

## 已确认的功能范围

- `ima_server_simple.py` 只注册两个 MCP 工具：`ask` 和 `ask_with_kb`。
- `src/ima_client.py` 使用 `/cgi-bin/assistant/qa`、`/cgi-bin/session_logic/init_session`、`/cgi-bin/auth_login/refresh`。
- 使用 `x-ima-cookie`、`x-ima-bkn` 等网页登录凭证，不使用官方 OpenAPI 的 Client ID / API Key。
- 构造请求时包含 Referer、User-Agent、浏览器相关字段，并按需注入刷新后的 token。
- 未实现订阅文件复制、加入个人库或原始 PDF 下载工具。

可参考它的网页登录态管理和 SSE 处理；安装这个 MCP 本身不会新增文件转存能力。

## 对此前权限结论的修正

此前确认的服务器响应：

1. 官方 OpenAPI `get_media_info` 对订阅库文件返回 220030，提示不能通过 skill 获取订阅库文件。
2. 登录网页后可以读取全库目录，说明网页登录态并非整体失效。
3. `knowledge_tab_writer/copy_knowledge` 返回 80001；`knowledge_tab_sse/copy_knowledge_sse` 返回“暂无权限复制到该位置”。
4. `knowledge_tab_writer/add_knowledge` 返回 600100“服务繁忙，请稍后重试”；此响应不能当作权限结论。

此前复现这些 CGI 请求时，在浏览器外使用 APIRequestContext，只保留四项请求头，没有完整保留浏览器原始上下文。
因此，错误只证明这些具体请求未成功，不能据此断定“网页版禁止所有转存”。请求上下文、接口语义和参数是否匹配，均尚未完全排除。

`scripts/ima_web_session.cjs` 改为在已登录的 ima 页面中使用同源 fetch，让浏览器自行设置 Origin、Referer、User-Agent 和 Cookie。
2026-11-10 已重新扫码登录实测：从已登录网页内发出同源复制请求，源文件读取正常，但复制仍返回 `80001：暂无权限复制到该位置`。个人库回读仍为两篇，新增 0 篇。
这说明改用网页内同源请求仍未解决本次调用问题；确切原因尚未定位，不能据此断言所有网页转存方式均不可用。汇总回执为 `data/browser_context_retest_summary.json`。

参考代码：

- <https://github.com/highkay/tencent-ima-copilot-mcp/blob/main/ima_server_simple.py#L273>
- <https://github.com/highkay/tencent-ima-copilot-mcp/blob/main/src/ima_client.py#L367>
