# 研报数据库与 NVMe 存储

## 已部署

整个项目已迁移到 `/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra`，位于 `/dev/md0` NVMe 阵列。原路径 `/home/fanghaizhou/ima_agent_extra` 是兼容软链接。迁移后逐篇验证了 2,893 个 PDF、压缩包 SHA-256 和其余原项目文件，核对成功后清除了系统盘旧副本。

用户要求已写入项目 `AGENTS.md`：项目原件、归档、目录、缓存、临时文件、虚拟环境、PostgreSQL 数据和日志均存放在 NVMe 项目目录。

| 内容 | 项目内路径 |
| --- | --- |
| 按交易所分类的 PDF | `商品期货研报/` |
| 下载压缩包 | `商品期货研报_可获取报告_按交易所.zip` |
| PostgreSQL 数据及 WAL | `postgresql/data/` |
| PostgreSQL 日志 | `postgresql/logs/` |
| PostgreSQL Unix socket | `postgresql/run/` |
| 连接配置 | `postgresql/pg_service.conf` |
| PostgreSQL 项目配置 | `postgresql/project.conf` |
| Python 数据库环境 | `.venv-db/` |
| 项目临时文件、缓存 | `tmp/`、`.cache/` |

## PostgreSQL 服务

独立使用 PostgreSQL 16.14，复用 `/mnt/nvme-raid0-28t/apps/pgsql16/bin/` 内的程序。数据库为 `ima_reports`，业务 schema 为 `ima_reports`。数据目录、WAL、日志和 socket 都在上述 NVMe 项目目录。

仅启用本机 Unix socket，端口标识为 `5435`，操作系统账号 `fanghaizhou` 使用 peer 认证，不需要在项目中存储密码。没有开启 TCP 监听，也没有改动现有 5432–5434 实例。集群已开启数据页校验。

用户服务 `ima-reports-postgres.service` 已启用，当前用户已启用 linger，可随用户服务管理器自动启动。服务定义文件在 `db/ima-reports-postgres.service`，用户 systemd 目录仅保存指向该文件的软链接。

```bash
systemctl --user status ima-reports-postgres.service
systemctl --user restart ima-reports-postgres.service
```

连接示例：

```bash
export PGSERVICEFILE=/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/postgresql/pg_service.conf
export PGSERVICE=ima_reports
/mnt/nvme-raid0-28t/apps/pgsql16/bin/psql
```

## 已导入的数据

- 2,929 条候选报告目录记录。
- 2,893 条报告有 PDF，均已确认加入个人 ima 知识库。
- 36 条来源已删除记录仍保留，不当作成功下载。
- 2,793 条不同 SHA-256 的文件记录；内容相同的不同标题保留各自的报告记录。

PDF 保持外部原始文件，数据库记录根目录及相对路径。没有把 5.54 GiB 的 PDF 二进制直接写进 PostgreSQL，也没有删除本地同内容文件。

| 对象 | 内容 |
| --- | --- |
| `storage_roots` | PDF 根目录 |
| `files` | SHA-256、字节数、文件类型 |
| `reports` | 标题、文件名日期、可识别机构、交易所、品种、文件路径、同步状态；保留人工标签和备注 |
| `pages` | 预留逐页正文和提取方式，尚未提取 |
| `ingestion_runs` | 清单校验值、导入统计和时间 |
| `catalog` | 汇总视图，包含完整 PDF 路径 |

日期使用 B-tree 索引，交易所和品种数组使用 GIN 索引。`db/queries.sql` 提供查询示例。分类依据是标题和品种关键词，日期来自文件名；中文正文分词、OCR、向量检索尚未配置。

## 维护与验证

在项目根目录运行：

```bash
export TMPDIR=/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/tmp
.venv-db/bin/python db/import_manifest.py --dry-run
.venv-db/bin/python db/import_manifest.py --apply
.venv-db/bin/python -m unittest discover -s db -p 'test_*.py'
```

没有显式连接参数时，导入程序自动选择本项目的连接配置；显式 `IMA_RESEARCH_DATABASE_URL` 或 libpq `PG*` 设置优先。不要意外将其他实例的连接环境传给本项目导入程序。

导入在单个事务内完成，按来源 ID 更新记录；失败回滚，旧清单不覆盖新清单，人工标签、备注和已归档文件引用保留。已实测重复导入，报告仍为 2,929 条、文件仍为 2,793 条、导入记录仍为 1 条；服务重启后数量及文件路径再次核对通过。所有 2,893 个文件路径均位于 NVMe。

迁移回执：`data/nvme_migration.json`。数据库验证回执：`data/postgres_status.json`。

NVMe 当前是 RAID0；这次完成了存储迁移，尚未配置独立磁盘备份。
