# 运行与维护

所有命令从物理项目根目录运行：

```bash
cd /mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra
export TMPDIR="$PWD/tmp" PIP_CACHE_DIR="$PWD/.cache/pip"
```

`/home/fanghaizhou/ima_agent_extra` 是兼容链接，数据、日志、模型和环境均留在 NVMe。不要向日志或配置写入认证信息。健康检查不发起模型调用、不迁移数据库、不刷新外部来源：

```bash
scripts/bootstrap_agent.sh --check
scripts/bootstrap_agent.sh --dry-run
scripts/agent_health.py
```

bootstrap 的 `--check` 只读取文件并导入依赖；`--dry-run` 只展示操作。`--install` 用 `/usr/bin/python3.12` 在项目内创建或更新 `.venv-ocr`，按 `requirements-ocr.lock.txt` 安装锁定包。锁含 headless OpenCV，以 `--no-deps` 安装全部锁定项，避免 RapidOCR 的依赖解析额外装入需要系统 libGL 的 OpenCV。它不更改系统 Python；需要联网或已缓存的 wheel。`.venv-agent` 使用当前 NVMe 上的 Python 3.14，其依赖锁为 `requirements-agent.lock.txt`；该脚本检查现有环境，不自动覆盖它。全部日志与缓存应保持项目目录内。

健康 JSON 包括链接、依赖、OCR 进程、专用 Unix socket PostgreSQL 5435、队列状态计数、最近一次来源刷新记录时间及本地索引。来源时间是最后一次尝试，可能失败或是测试；队列 `counts` 是当前队列表的全部状态累计快照，不按批次或时间筛选；`failed` 可能是历史任务，不能据此断言当前批次正在失败。`review_required` 是当前待人工核查数；各组件 `status: ok` 表示检查时可用，不代表历史任务全部成功。字段缺失、数据库不可用或依赖不可启动时标记失败并返回非零。输出不包含任务文本、连接凭证或来源 URL。

## 有限 worker

`deploy/ima-agent-worker.service` 是 user systemd 一次性服务，`deploy/worker-budget.env` 给出每次最多 1 个任务、12 次模型调用、500000 token 预算、并发 1 的示例。调用次数是执行前强制检查的上限；token 数采用调用前保守预留，返回实际用量后计入差额，因此单次实际用量可能超过预留或所设阈值，不能视为严格支出上限。预算不足可能使任务保留待审。服务无 timer、无自动重启、无启用入口，不会自动遍历全库。入队是单独步骤，见 CLI 帮助；启动一次会处理队列中符合条件的任务。安装和启动均需明确执行：

```bash
systemd-analyze --user verify deploy/ima-agent-worker.service
deploy/worker-service.sh install
deploy/worker-service.sh start
deploy/worker-service.sh status
```

安装只链接模板并 reload，不启动或 enable。修改预算前先检查队列和使用量；`systemctl --user stop ima-agent-worker.service` 可停止服务。PostgreSQL 使用现有 `ima-reports-postgres.service`，不要触碰其他集群。systemd 服务环境应具备既有 Codex CLI 可用的用户会话与 PATH，不要把密钥写入模板。

## 外部来源刷新

`deploy/source-list.example.json` 是空列表示例；另建项目内 JSON 数组，列出最多 10 个项目内来源配置文件路径。先执行 `deploy/refresh_sources.py <列表>`，只校验路径与数量，不发请求；显式加 `--run` 才逐个请求、验证并记录刷新回执（即使不加 `--apply` 也会写刷新记录），`--run --apply` 才尝试写入验证通过的数据。每项有 90 秒外层超时。具体来源格式和字段使用 `agent.sources` 的契约；示例空列表不会产生更新。本工具不输出 URL 或认证信息。

## 本地查看

优先在本机浏览器直接打开 `exports/engineering/index.html`；报告中的相对链接可以访问同一项目内的原件和证据。若必须通过 HTTP 查看，可临时以项目根目录为服务根目录并仅监听回环地址：

```bash
.venv-agent/bin/python -m http.server 8765 --bind 127.0.0.1 --directory "$PWD"
```

在本机访问 `http://127.0.0.1:8765/exports/engineering/`，结束时 Ctrl-C。此静态服务可读取运行账号能够访问的整个项目目录，包括数据库文件和其他非公开内容；只适合可信的本机用户，使用完立即关闭，绝不能绑定公网。不要将服务根目录设为 `exports/`，否则报告指向原 PDF、页图和机器回执的相对链接会返回 404。
