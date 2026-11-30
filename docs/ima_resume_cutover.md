# 本轮下载恢复与最小维护切换

当前交接状态：已按根授权完成一次受控升级，服务和487条队列保留。新会话首次二维码生成在打开登录弹窗时超时，尚未验证新登录入口；没有执行真实单文件probe或续传。用户已选择稍后登录，本轮停止外部动作，后续从当前常驻进程入口定位，不另开会话或自动刷新二维码。最终状态以`data/ima_session/cutover_activation_receipt.json`为准。

当前已登录的旧进程没有resume或固定业务重载入口，磁盘上的修复不会改写它捕获的函数。不得开inspector、注入代码、擅自重启或重新扫描目录。此次旧任务已终止为partial：完整目录404页/19682项，新候选487，0份成功、1份失败、486份未尝试。PG3416条目录记录不等于新增PDF已下载。

已经保存：

- `data/ima_sync/jobs/2026-11-12T06-05-29-649Z_46039b8f/catalog.json`：完整源目录，续传不再请求全目录。
- 同目录`download_jobs.json`：487条固定报告队列。
- 同目录`download_ledger.jsonl`：旧版首失败没有错误阶段/类型，不可断言登录过期。
- `data/ima_catalog_index/latest.json`：版本化本地索引；历史不可见项保留，原PDF不删除。

静态修复恢复了原成功导出协议使用的`content-type: application/json`和accept，并在内存保留官方自定义x-ima请求头。旧版本只保留3项认证字段。此差异是候选原因，尚未通过真实单文件导出证实。新版导出仅保存固定安全错误阶段、错误类型、HTTP状态和业务数字码，绝不保存原始异常、登录头或签名URL。

切换需根协调，不能自行执行：

1. 确认任务已终止且web固定resume API/按钮通过测试，预先向用户说明此次升级需重新扫码一次，因为当前认证只存在旧进程内。
2. 根统一重启一次本项目`ima-session.service`加载新controller，随后页面只生成此新会话的二维码，用户扫码并实际检查认证。
3. 通过Unix socket内部固定`sync_probe`动作，最多尝试1条未完成PDF。它复用已完整目录和固定队列，验证/跳过已有成功文件SHA，记录协议诊断；不扫描目录、不上传、不调用模型。
4. 如果真实首份验证通过，使用固定`sync_resume`继续其余队列。无需jobID或路径输入；仅controller最后一个partial/failed/interrupted任务可恢复。每次恢复先归档上一回执，原件不同字节拒绝覆盖。
5. 再做PG dry-run、事务apply、重复apply和NVMe文件路径回读。若报告不可得、协议/网络/权限错误，保留具体安全原因、已完成文件及未处理数量，不能称全成功。

新controller只在任务开始重载3个固定业务模块（`ima_sync_job.cjs`、`collect_web_catalog.cjs`、`subscribed_media_export.cjs`），BrowserSession对象与其内存认证保持不动。不接受外部模块路径、任意脚本或eval。此后业务协议修复可在同一已登录会话的下一次resume加载，不因业务更新再强制扫码；浏览器进程或官方认证真正失效仍需重新登录。

索引策略与恢复分开。本轮有可用的完整索引和元数据/PDF复用，但尚未证明可省远端目录请求。官方源码证实sort_type9为更新时间降序；旧完整目录未保留时间原值、单位和version。`ima_catalog_policy.cjs`只给保守计划，early_stop=false；不按已知ID早停、不声称近期窗口已启用。此次恢复绝不为了索引校准再次扫404页。
