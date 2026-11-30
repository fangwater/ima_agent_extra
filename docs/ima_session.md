# IMA 登录与拉取

最新交接：受控升级后的新会话二维码首次生成超时，当前入口尚未完成真实登录验证；真实PDFprobe和续传也未执行。服务与487条恢复队列保持，用户稍后登录时从同一常驻进程继续定位。此前旧会话成功显示二维码不能替代本次新会话验证，详见`data/ima_session/cutover_activation_receipt.json`。

固定入口为现有网页服务的 `/ima`。页面可显示、刷新官方微信登录二维码，执行一次实际只读登录检查，并由用户点击拉取商品期货研报。二维码与后续目录、文件下载属于同一常驻浏览器会话。页面本身不会启动定时同步或模型任务。

本次未证明 IMA 登录会每日过期。以前的临时浏览器进程结束时丢失了内存会话；现在 `ima-session.service` 常驻保留该会话，直到官方失效或进程重启。未保存 Cookie、认证请求头或 storageState，也没有调用 persistent browser context。Chromium 的无认证临时启动文件位于项目 `tmp/`。服务重启后需要重新扫码，不能承诺永远免扫码。

服务只开放项目 `run/ima-session.sock`，权限0600。没有 inspector 或任意脚本执行入口。固定操作为 `status`、`check`、`qr`、`sync_start`、`sync_status`；HTTP 服务仅桥接必要操作。GET 状态只读缓存，显式检查与拉取前核验调用官网只读目录接口。网络故障、订阅权限不足、未登录及会话失效分别显示，认证头出现本身不算登录成功。

每次拉取使用新的任务ID和目录，即使同一天也真正重新查询远端。仅按报告标题及品种关键词筛选商品期货PDF，保留旧清单、原PDF和来源缺失记录，不上传或转存个人知识库。一次只能执行一个任务；同步期间不能刷新二维码打断页面。完整目录后才准备增量下载；原件字节、路径与SHA检查后更新清单，随后执行项目PG导入dry-run、事务apply、重复apply与路径/计数回读。单报告失败、认证中断、PG失败均留下安全账本，已有原件保留；已有本地成果但尚未完成导入/验证时显示部分完成。

运行文件：

- `scripts/ima_browser_session.cjs`：浏览器、内存认证、官网读取与官方二维码图像格式处理。
- `scripts/ima_session_controller.cjs`：仅Unix socket的白名单操作、单飞任务与安全状态。
- `scripts/ima_sync_job.cjs`：目录、PDF和数据库同步流程。
- `data/ima_session/deployment_receipt.json`：部署与测试边界；真实扫码和已登录下载未完成时明确标记未验证。
- `data/ima_sync/jobs/<任务ID>/sync_receipt.json`：每次实际任务的安全回执。

只管理本项目服务：

```bash
systemctl --user status ima-session.service
systemctl --user restart ima-session.service
```

该user service已启用，无timer。用户管理器原有Linger开启。重启会清除登录内存，运行中的任务标记中断，历史报告不会删除。日志位于NVMe项目 `logs/ima_session.log`，只写固定安全摘要；不写官方原始错误、认证头或临时文件链接。

隔离验证：

```bash
TMPDIR="$PWD/tmp" PIP_CACHE_DIR="$PWD/.cache/pip" node --test scripts/test_ima_session.cjs
TMPDIR="$PWD/tmp" PIP_CACHE_DIR="$PWD/.cache/pip" python3 -m unittest discover -s db -p 'test_*.py'
```

隔离测试的完整同步使用临时目录和假本地子进程，不连接生产数据库、不下载真实订阅报告。必须由用户实际扫码后再验证真实已登录链路和官方会话持续时长。
