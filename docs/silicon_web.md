# 商品基本面数据台只读前端

入口：**http://172.16.30.38:8786/**。服务监听 `0.0.0.0:8786`，由用户服务 `ima-silicon-web.service` 保持运行，不依赖本次终端或助手会话。8766–8768已有服务，部署时未触碰。

页面的列表、筛选、统计和详情每次请求读取本项目 PostgreSQL 5435 的 `ima_reports.analysis_silicon_archive`，先按来源SHA/原始条目ID选择最新版本，再应用同一筛选；不是从Excel或旧导出JSON读取记录。当前有1026条活动档案（原硅671条＋新增五专题355条），新档案来自58个原PDF且来源一致性全部待复核；最终核对见 [db.final.receipt.json](../data/agent/commodity_archive/db.final.receipt.json)。原硅基线中的129条作者判断及36条预测继续保留。未知口径不自动拼成可比序列；报告一致性与严格可比状态分别展示。报告日、目录日及统计期保留独立。

数据库仍仅使用项目Unix socket，HTTP进程数据库会话设置 `default_transaction_read_only=on`。基本面与研报目录查询只接受GET/HEAD，无通用写入或模型接口。`/ima` 的固定POST动作单独桥接本机控制器，可由用户启动资料同步与目录导入，HTTP查询数据库会话仍只读。静态文件限定 `frontend/silicon/`；原基本面PDF按档案引用SHA校验，研报目录PDF另按当前分类索引已校验的本地SHA、PGcatalog路径、研报物理目录边界及再次哈希校验开放，支持Range/ETag。不提供项目文件树或任意文件下载。

## 启停与日志

```bash
systemctl --user status ima-silicon-web.service
systemctl --user stop ima-silicon-web.service
systemctl --user start ima-silicon-web.service
systemctl --user restart ima-silicon-web.service
```

项目内服务定义为 `deploy/ima-silicon-web.service`，启动脚本为 `scripts/run_silicon_web.sh`。已link并启用用户服务自动启动（default.target），当前为enabled。需要重建用户服务链接时：

```bash
systemctl --user link /mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/deploy/ima-silicon-web.service
systemctl --user daemon-reload
systemctl --user enable --now ima-silicon-web.service
```

应用日志：`logs/silicon_web.log`；PID快照：`run/silicon_web.pid`（停止后可能保留旧值，以systemctl状态为准）。项目临时目录与pip缓存由启动脚本固定在NVMe；不会改变PostgreSQL服务或其他监听端口。仅修改前端静态文件通常不需重启，修改Python后端/字段helper后应重启。

## 只读检查与接口

- `/api/health`：服务及本地只读数据库检查。
- `/api/bootstrap`：筛选选项与当前过滤统计。
- `/api/records`、`/api/records/{id}`：分页列表及原始字段、证据、范围/阈值、缺失口径。
- `/api/reports`、`/api/reports/{sha}/pdf#page=N`：来源报告与物理页。
- `/api/coverage`：来源读取/归档缺口；有证据页不等于该页已完整归档。

筛选：`commodity/type/category/subject/metric/publisher/q/status/comparability/date_from/date_to`。日期仅筛报告日，不拿目录日补空；`scope=viewpoints`同时选择作者判断与预测，可与type再取交集。分页 `page/page_size`，每页最多100条；排序固定为 `report_date_desc/report_date_asc/metric/publisher`。统计不受当前页大小影响。

当前验收：5项HTTP边界集成测试通过；独立PG/HTTP核对30组筛选、7条语义详情和22项边界通过，见 `data/agent/silicon_archive/http_pg_audit.json`。原目录2929报告/2793文件、185条既有标准观测保持不变。

## 物理页截图与证据定位

2026-11-11硅历史基线的54份来源共833个物理页均已有144DPI JPEG截图和独立单页PDF，保存在 `artifacts/silicon_pages/{sha}/`，不修改原始PDF。`manifest.json`记录渲染参数、页号、尺寸与每个产物的SHA-256；`python -m agent.silicon_pages --all`按校验和重用缓存。无模型调用、无OCR。

- `/api/reports/{sha}/pages?page=1&page_size=24`：物理页分页目录（每页最多100）。
- `/api/reports/{sha}/pages/{N}/image`、`/pdf`：完整页面截图、独立单页PDF，支持Range/ETag。
- `/api/records/{id}/evidence/{index}/crop`：证据索引从0开始。已有明确框时裁切；否则只接受唯一原生文本块匹配，歧义或未定位时返回完整页。响应头 `X-Evidence-Crop-Status` 说明实际定位方式。
- `/api/series`、`/api/series/{id}`：独立维护的指标序列，读取PostgreSQL；PDF引用附原页图片、单页PDF和原报告链接，外部公开引用保留来源URL。统计日期序列与报告日快照分开；冲突点不擅自选值。

校验凭据：`page_assets_receipt.json`与`page_evidence_receipt.json`位于 `data/agent/silicon_archive/`。全部54个原PDF哈希、833页产物哈希/图片尺寸/单页PDF页数验证通过；671条记录的1190个证据链接中，866为已有框、214为唯一文本块、110回退完整页。新增HTTP测试覆盖三种裁切状态、页面Range、分页与路径边界。

初始GFEX探针历史记录见同目录 `gfex_public_access_receipt.json`：当时仅测试2026-11-10和2025-11-10两日，工业硅/多晶硅仓单与期货日行情8次官方POST均返回成功数据，当时未导入数据库；后续完整历史采集与入库已完成，见 `docs/public_sources.md`。仓单报表单位为手，不能当成社会库存吨数；此测试不推断全历史范围或使用限额。

公开历史下载固定白名单：`/api/history/download`返回 `exports/silicon/silicon-public-history-20261111.zip`，`/api/history/manifest`返回其清单；只有这两个固定文件可访问，支持附件下载/HEAD/Range，未开放data/tmp或通用文件路径。下载内容是带原文、口径与异常标签的公开采集候选，数据库审核与订正状态以指标界面为准。

阅读上下文图：证据与图表PDF引用新增 `context_image_url/context_bbox/context_status/context_pixel_width/context_pixel_height/context_dpi`。默认复用完整144DPI物理页，保留报告标题、日期/单位/表头、行名和相邻行；未有可信上下文边界时不靠扩大数字框猜裁切。原 `bbox` 与 `crop_url` 仍表示原精确证据，不作为默认阅读截图。`context_image_url` 当前指向已有 `page_image_url`，不重新渲染54份/833页，不修改原PDF、不运行OCR或模型。前端大图可打开整页及单页PDF；三真实记录HTTP检查与原PDF哈希凭据见 `data/agent/silicon_archive/reading_context_receipt.json`。

## 2026-11-11硅历史基线：默认指标视图与图表

原28个来源系列继续由 `/api/series` 与 `/api/series/{id}` 保留；页面默认使用 `/api/chart-views` 与 `/api/chart-views/{id}` 的20个只读指标视图。其中SMM原20个来源分组归并为12个同范围指标，1622个日期节点、4处同日冲突不变，不重新导入或改写来源值。是否提及交割库等差异保留为逐点口径备注，不据此切碎同一统计范围；全国/主要地区/三地、总量/变化、统计日/披露日轴仍各自独立。每点继续保留原series、值/引用身份、采用与撤回状态，以及同值引用和异值冲突。

GFEX视图依据已缓存的官方交易日历、已知no_data和显式断点连接：节假日休市保持连续，实际缺报保留断开，不按自然日间隔机械切线。5项纯函数聚合/断点案例已通过，数据回执为 `data/agent/silicon_archive/chart_views_receipt.json`；阅读上下文HTTP与图片凭据为 `data/agent/silicon_archive/reading_context_receipt.json`。

前端由Terra使用本地 `/assets/vendor/echarts.min.js` 实现ECharts图表，研报点悬停可展示来源和完整物理页context预览，点击打开大图/原页。真实桌面与手机浏览器验收已完成：指标/原始分组切换、10周合并点、广期所假期与缺失日断线、研报悬停大图和手机触摸原页均已实测；范围与局限见 `tmp/frontend-check/echarts-final-receipt.json`。

## 多商品专题扩展

页面品牌为“商品基本面数据台”，兼容原服务名称、URL和硅专题表。专题按钮由 `/api/bootstrap` 当前归档数据的 `facets.commodity` 构建；无条目品种不显示空导航。受控代码为 `industrial_silicon`、`polysilicon`、`lithium_carbonate`、`aluminum`、`alumina`、`platinum`、`palladium`；专题与实际统计对象继续分开。

新增报告来源登记在 `data/agent/commodity_archive/inventory.json` 的 `documents` 中，字段沿用硅来源清单。整页渲染器合并两份清单并按原SHA复用截图；详情默认保持完整物理页阅读上下文。HTTP数据库权限、路径边界、只读接口及原硅图表的审核/订正状态沿用。

`python -m agent.commodity_series data/agent/commodity_archive/series.json` 为已导入的新商品原文观测构建来源限定的报告日快照，再由 `agent.silicon_series` dry-run/apply导入。它只接受原始单值、已知单位/对象/机构/报告日的 `reported_observation`；预测与估计不进入实际走势。完整原文统计日优先；原文只有月日但报告年可推定时，轴与逐点依据明确标明“年份按报告推定、外部年份未确认”；其余保留独立报告披露日快照。按全部口径身份隔离；任一维度未知再按原PDF隔离，库存与仓单及不同单位各自独立。所有点保留报告日、原统计期与原页来源；不会将报告披露日称为统计日期。默认指标视图优先显示多日期序列及已审查来源视图，单点数量在页面提示，并可切换“原始分组”查看；完整归档列表保留所有记录。此生成器不请求模型、不采集外网、不提供HTTP写入。

信达8份同模板铝早报经逐份复核，以 `reviewed_chart_offers.json` 的完整SHA白名单，仅对5组相同原文对象、指标、单位的来源offer构建只读视图：氧化铝周度总产量、开工率、周度运行产能、铝锭库存、铝棒库存。原始来源/地区/方法/样本未知仍逐点保留；同日重复引用仅并列来源，不计为新增独立观测，异值仍冲突。光大/华宝沿用旧周数据且统计日期未明确，不依据报告日机械并成统计趋势。原始PDF分组、旧版本及订正历史继续可审计。

## 2026-11-12最终扩展验收

新增58来源的786个完整物理页已渲染，原PDF SHA均重验；活动档案1026条，原671条ID/指纹保留。当前API提供283个全部投影视图，网页默认显示30个有多日期或已审查来源依据的指标视图（保留原20个硅视图）；326个当前原始来源系列仍可追溯，单点不冒充连续走势。最终报告/官方仓单范围、待核状态及IMA待登录见 [commodity_archive.md](commodity_archive.md)，最终数据库与浏览器回执为 [db.final.receipt.json](../data/agent/commodity_archive/db.final.receipt.json) 和 [browser.final.receipt.json](../data/agent/commodity_archive/browser.final.receipt.json)。早期批次及 `final_db_receipt.json` 为历史快照。

## IMA 登录与更新入口

固定管理页为 **http://172.16.30.38:8786/ima**，主侧栏可直接进入。该页显示服务器会话官方二维码、检测登录、手动拉取更新及安全进度；不把个人电脑另开IMA当成服务器登录。管理动作仅固定本机控制器桥接，既有研报查询数据库仍只读、普通写入API继续拒绝。防跨站/缓存/会话与真实登录验收范围见 [ima_manager.md](ima_manager.md)。不预设每天扫码，官方会话失效或常驻服务重启后可能需要重新登录。

## 四类研报目录（06:47历史快照）

入口：**http://172.16.30.38:8786/reports**，主数据台侧栏“研报目录”可进入。标题关键词初分类为商品期货、行业研究、股票研究、宏观研究，保留“全部”与“待分类”；商品期货可按交易所/品种二级筛选，关联标签可跨主分类查询。机构和报告日仅保留标题中明确的元数据，不以同步日期补未知日期。

最终快照 `20261112T064756352391Z_b4f4934a35eb_46229ba8` 含19619个PDF目录条目（原19682目录条目中排除63个非PDF项）：商品期货2225、行业研究2987、股票研究7281、宏观研究794、待分类6332。当前分类目录关联2407个已下载条目、2313个独立本地PDF；这些不是整个项目所有历史文件总数。17212条未下载不提供本地PDF链接。目录收录不代表已下载，也不代表已完成内容提取；分类置信度是标题规则匹配明确度，不是全文核实。

`/api/catalog/bootstrap` 提供快照时间、分类统计与筛选选项；`/api/catalog/reports` 支持category/exchange/commodity/publisher/download_status/q/date_from/date_to、分页和固定排序，最多100条/页。`/api/catalog/reports/{sha}/pdf` 只开放当前目录已验证下载SHA与受控本地原件，完整GET/Range/ETag均已实测；不返回内部媒体ID、目录ID、原始路径或临时签名URL，不开放任意文件下载。已关联原PDF SHA有基本面归档条目时只标“已有基本面提取条目”，不称全文提取完成。

原1026条基本面档案、7商品专题及ECharts入口保持，分类不重写原PDF路径或数据库标准观测。6项分类投影/真实HTTP/PDF边界验证通过，桌面与390手机实测四类/待分类、关联标签、搜索、分页、本地PDF与未下载显示、原导航通过。浏览器回执保留实际测试快照；最后定向标题规则修复后的线上counts已独立核对。最终证据：`data/report_categories/web/final_receipt.json`、`browser_receipt.json`；截图 `tmp/frontend-check/catalog-desktop.png`、`catalog-commodity.png`、`catalog-mobile-top.png`、`catalog-mobile-records.png`。

## 八类目录扩展

`/reports`现扩为八个主类：保留商品期货、行业研究、股票研究、宏观研究，新增综合研究、固定收益、金融衍生品、基金与资管。待分类仍是独立处理状态，不强归类。标题依据与PDF封面/摘要/目录页依据分别显示；原生文本引文与整页图视觉复核区分，视觉条目保留“页面图像识别，待复核”。只通过已验证自身SHA与受控PDF物理页追溯，不公开内部图路径或签名链接。范围和最新回执见 [report_catalog.md](report_catalog.md)。原四类计数与回执为历史快照。

八类最终快照 `20261112T071241134850Z_b4f4934a35eb_40e9e5df` 已线上核对：商品2630/行业2901/股票7450/宏观721/综合1139/固定收益346/金融衍生品177/基金与资管463，另待分类3792，总19619。标题依据19529、PDF页证据90（85原生/5视觉）；下载状态仍2407条已关联原件/2313独立PDF，基本面档案1026不变。现已下载条目均有主分类，不等于已全文核实或全部结构化。最终回执为 `data/report_categories/web/final_receipt.eight.json`，前述四类及07:00八类行为截图均保留其历史测试版本。商品卡“期货与现货基本面”不表示碳配额/电力现货等对象已有上市期货合约。

## 标题语义审查后的当前快照

`/reports`最新083508快照已覆盖原3,792条待分类引用的逐条标题语义审查（3,330个严格去重主体）：3,594条取得标题分类，仍198条待分类。八类现为2844商品/3666行业/9151股票/952宏观/1519综合/526固定收益/256金融衍生品/507基金资管，总19,619。页面将 `title_semantic_review` 明确显示为“标题语义判断，未读取原文”，提供标题片段、中文理由和review状态，不生成PDF页码/下载链接/提取状态。中文短理由不因不足6字被拒。

原90条PDF页依据、15,827条原已分类对象及1,026基本面档案保留；下载状态仍2,407关联引用/2,313独立本地PDF。真实已判、仍未判各1条及390手机验收通过。当前回执为 `data/report_categories/web/final_receipt.semantic.json`，原八类计数章节为历史基线，详细范围见 [report_catalog.md](report_catalog.md)。

## 缓存目录简介复核后的当前快照

最终版本 `20261112T085212207387Z_b4f4934a35eb_40e9e5df`，元数据SHA-256 `ffdaa813b96c4eee1d854d9b6ad8109caf90cc8db93c02a176bde309a758110b`。Sol与Terra实际审查剩余198条的已缓存目录简介，170条补充主分类，28条仍待分类；本轮未读取这些PDF原文。页面单独标记“目录缓存简介，未读取PDF原文”，展示简介引文、判断理由和“已审查，待原文复核”，同时保留先前标题语义片段与结论。简介依据不生成PDF页码、下载链接或提取状态，内部摘要哈希/标识不公开。

当前19,619条：商品2,867、行业3,694、股票9,212、宏观969、综合1,533、固定收益544、金融衍生品259、基金资管513、待分类28。当前依据为标题关键词15,737、标题语义3,594、缓存简介198、PDF页证据90；历史3,792条标题语义证据全部保留。原19,421条已分类对象和90条原页依据逐对象不变；下载仍2,407引用/2,313独立本地PDF，未下载17,212，原1,026档案保持。

10项针对性目录/API测试通过。最终真实浏览器仅检查一个缓存简介样本和390px手机（无溢出），核对来源、理由、历史标题结论及无虚构PDF/提取标志，并回读90页依据与1,026档案；未重复整套八卡测试，未触发IMA重启、登录、同步、下载或模型动作。最终回执 `data/report_categories/web/final_receipt.intro.json`，浏览器回执 `browser_receipt.intro.json`，分类验证 `data/report_categories/validation.catalog_intro.final.json`；截图 `tmp/frontend-check/catalog-intro-desktop.png`、`catalog-intro-mobile.png`。此前标题语义及八类快照均保留为历史记录。

后续审查流程：新报告分类优先同时读取标题和已缓存的 `introduction`，两者仍不足才进入原文复核队列。此为审查流程要求，不表示已实现自动模型调用。当前精准待原文清单为28条目录引用、22个目录身份，见 `data/report_categories/unresolved-investigation-20261112/remaining.dispositions.final.json`。

## GPT上下文推断的分层展示（当前快照）

最终版本 `20261112T091904921577Z_b4f4934a35eb_40e9e5df`，元数据SHA-256 `7f9ed4f5b5d2c2977fae747a3fc089223ac92938a3bc9e3696872a720653ae7d`。针对最后28条，16条以本篇缓存简介及同团队同期权益报告上下文暂列股票研究，独立依据 `gpt_contextual_inference`，状态 `provisional`、强制待复核，页面明确“GPT上下文推断，待本期原文核对”。另12条主类仍为待分类，只显示“仍待分类；GPT建议：股票研究（低）”、理由、替代类别和依据缺口。16条暂定推断不等于原文确认，12条建议不计入股票主类。

页面展示本篇缓存短引和相关报告标题/短引及推断理由，明确“上下文样本是其他报告，不能视为本篇原文证据”；不返回相关报告内部ID、路径或摘要哈希，不生成PDF页码/下载链接/提取状态。原3792标题语义证据、198简介证据及此前未决结论保留。19,591条此前已分类对象与90条原页依据逐对象不变，原1,026档案保留。

当前19,619条：商品2,867、行业3,694、股票9,228（含16条GPT暂定）、宏观969、综合1,533、固定收益544、金融衍生品259、基金资管513、待分类12（均附低置信建议）。当前basis计数：标题关键词15,737、标题语义3,594、缓存简介182、原页90、GPT上下文推断16；下载仍2,407引用/2,313独立本地PDF，未下载17,212。

11项针对性目录/API测试通过，含上下文安全白名单、待复核、无PDF证据、建议不改主类和原题搜索保持。最终真实浏览器各验1条暂定分类和低置信建议，旧标题/简介未决历史显示正常；390px手机无溢出，无JS错误，回读90页依据及1,026档案通过。仅部署web，不重启IMA、不登录/同步/下载，也未增加自动模型调用。回执 `data/report_categories/web/final_receipt.gpt.json`、`browser_receipt.gpt.json`，分类验证 `data/report_categories/validation.gpt_context.final.json`，截图 `tmp/frontend-check/catalog-gpt-provisional.png`、`catalog-gpt-suggested.png`、`catalog-gpt-mobile.png`。先前简介快照保留为历史。后续新报告仍优先联合标题与缓存introduction判断，不足再进入原文复核队列。

## 用户分类口径：最后12条归宏观（当前快照）

最终版本 `20261112T093005806439Z_b4f4934a35eb_40e9e5df`，元数据SHA-256 `64456379b60fd605d9678146b088f61e83e326771cf151db629878fabc5c2e59`。用户明确将市场整体流动性、市场情绪及相关稳市政策、底部周期判断按宏观层面分类，最后12条据此归宏观研究，basis为 `user_taxonomy_override`、状态 `user_classified`、明确度 `user_specified`。页面显示“按用户分类口径”、用户理由及相应主题标签，用户指定与模型置信度分开；这不表示PDF原文已确认。

旧标题、简介与GPT低置信建议继续保留。旧GPT建议只显示为“历史GPT低置信建议，已由用户分类口径替代”，不能作为当前主类、待分类标题或当前建议。相关内部override ID、路径及摘要哈希不公开；未下载条目仍无PDF链接。本轮只覆盖12条，其他分类保持；另16条GPT上下文推断仍为暂定、待本期原文核对。

当前19,619条：商品2,867、行业3,694、股票9,228（含16条GPT暂定）、宏观981（含12条用户指定）、综合1,533、固定收益544、金融衍生品259、基金资管513、待分类0。当前basis：关键词15,737、标题语义3,594、缓存简介170、原页90、GPT上下文16、用户口径12。历史3,792标题语义证据及198简介证据完整保留；下载仍2,407引用/2,313独立PDF，未下载17,212，90页依据与1,026档案不变。待分类归零不等于全部报告已读原文。

12项针对性目录/API测试及1条真实用户口径样本、390px手机验收通过：宏观主类/用户理由/主题/旧GPT历史与原题搜索正确，无误导的当前待分类提示，无PDF页码、链接或提取状态新增，手机无溢出、无JS错误。最终线上计数及90/1026已回读。回执 `data/report_categories/web/final_receipt.user.json`、`browser_receipt.user.json`，截图 `tmp/frontend-check/catalog-user-desktop.png`、`catalog-user-mobile.png`。未重扫目录、登录、下载、抽取PDF或重启IMA；前述GPT快照保留为历史。

用户口径保持性验证见 `data/report_categories/validation.user_taxonomy.final.json`（其他19,607对象及90页证据逐JSON不变）；口径定义见 `docs/report_classification_policy.md`。
