# 研报目录与分类框架

入口：[研报目录](http://172.16.30.38:8786/reports)。目录浏览不依赖IMA登录；基本面数据台及七个商品专题、历史归档和图表独立保留。

## 分类轴分别记录

共享定义位于 `agent/report_taxonomy.py`，完整口径见 [report_classification_policy.md](report_classification_policy.md)。网页和API消费同一份 `taxonomy_payload()`，不维护另一套主题词库。

| 维度 | 含义及边界 |
| --- | --- |
| 主分类 | 按主要研究对象，在商品期货、行业、股票、宏观、综合、固定收益、金融衍生品、基金与资管八类中选一；待分类是处理状态，不是第九类 |
| 研究主题 | 按研究问题记录受控ID，可多个；未知留空并显示“未标注”，不能因选定主类而自动补满主题 |
| 对象标签 | 商品、交易所、行业、股票代码、语言、地区等可跨主类关联；语言或机构所在地不直接决定主类或地区 |
| 报告形式 | 深度、策略、点评、跟踪等形式；与研究对象、频率独立 |
| 发布频率 | 标题明确的日、周、月等频率；不根据报告日期间距猜测 |
| 分类依据与复核 | 标题规则、标题语义、缓存简介、原PDF页、GPT上下文推断或用户分类口径，分别显示来源、理由和待核状态 |
| 文件与提取 | 目录收录、已存原PDF、已有基本面提取条目分别计数；均不表示已完成全文审阅 |

网页可展开“分类框架与边界说明”，查看八类定义、排除边界和例子，以及主题、形式、频率的定义。研究主题筛选按当前主类的适用范围显示，切换主类后清除失效选项。可单独筛选“未标注”；未标注表示现有依据不足，不表示报告没有相关内容。

本轮附加维度只按标题及用户明确主题保守补充，未下载或读取全目录PDF，也没有批量改写既有主分类。附加维度的依据与主类 `classification_basis` 分开；即使某条主类有原PDF页证据，其主题、形式和频率也不能称作正文提取结果。新报告审查优先同时读取标题和已缓存的 `introduction`，两者仍不足才进入原文复核队列；该流程不表示已实现自动模型调用。

市场整体流动性、情绪、稳市政策和整体底部周期按用户明确口径归宏观。公司融资、公司经营、行业景气、商品库存周期等仍按具体研究对象判断；“市场”“策略”“流动性”等弱词不能一律改主类。商品期货类覆盖相关现货基本面，归入该类不表示该对象已有上市期货合约。跨资产或多对象综合研究保留自己的边界。

## 证据与历史

| 当前依据 | 页面说明与保护 |
| --- | --- |
| `title_keywords` | 标题关键词初分；规则明确度不是内容真实性或全文确认 |
| `title_semantic_review` | “标题语义判断，未读取原文”，显示实际标题片段、理由和审查状态；片段必须属于本条标题 |
| `catalog_cached_introduction_evidence` | “目录缓存简介，未读取PDF原文”，显示简介引文和理由；保留先前标题审查结论 |
| `cover_or_abstract_evidence` | 仅核对已登记的PDF封面、摘要或目录页证据，展示物理页及受控原页链接；不是全文审阅 |
| `gpt_contextual_inference` | “GPT上下文推断，待本期原文核对”，`provisional`且强制待复核；相关报告标题/短引仅是上下文，不能当成本篇原文 |
| `user_taxonomy_override` | “按用户分类口径”，显示用户理由及主题；`user_classified`和`user_specified`表示用户指定，不是模型置信度或原文确认 |

原生页证据为 `native_quote`。整页图视觉转录为 `full_page_visual_review`，明确显示“页面图像识别，待复核”，不能冒充原生文本。内容证据必须绑定条目自身已验证的本地PDF SHA及合法物理页；无效或缺失依据保留待复核。标题、简介和上下文判断不生成PDF页码或提取状态。

原3792条标题语义证据、198条缓存简介证据及历次未决结论保留。16条GPT上下文暂定分类继续待原文核对。最后12条由用户指定归宏观，旧GPT低置信股票建议仅作为历史显示“已由用户分类口径替代”，不再显示为当前待分类或当前建议。待分类归零不等于全部报告已读原文。

复核筛选与下载筛选独立：“分类待复核”按 `needs_review=true`；“未标记待复核”按false；另可筛用户已指定和GPT暂定。“未标记待复核”不代表全文已经核实。

## 只读API与文件边界

- `GET /api/catalog/bootstrap`：当前版本、计数、筛选元数据和完整共享 `taxonomy`。
- `GET /api/catalog/reports`：`category, research_theme, report_form, frequency, review_status, exchange, commodity, publisher, download_status, q, date_from, date_to, page, page_size, sort`。每页最多100条；主题、形式、频率仅接受共享受控ID，`__unmarked__`用于筛选未标注。`review_status`接受 `needs_review, no_review_required, user_classified, provisional`。
- 条目附加字段：`taxonomy_version, research_themes[], report_form, frequency, dimension_basis, dimension_evidence`。`dimension_evidence`仅返回本标题真实命中短语及有有效用户来源的主题映射；与主分类依据独立。不认识的维度ID或版本保持未标注，不在读接口自动猜测。分类主依据、历史证据、下载和提取字段继续独立返回。
- `GET /api/catalog/reports/{sha}/pdf`：仅接受当前已验证下载SHA、项目PG catalog路径及NVMe研报物理边界；读取前再次核验PDF magic及SHA，支持Range/ETag。

未下载条目不提供本地PDF链接。已有提取条目也不表示全文提取完成。API不公开媒体ID、文件夹ID、私有路径、上下文摘要哈希、override内部ID、签名URL或凭据，不提供任意文件访问、自动下载或模型处理入口。目录查询数据库会话保持只读。

## 当前快照与验收

当前分类总数19,619：商品2,867、行业3,694、股票9,228、宏观981、综合1,533、固定收益544、金融衍生品259、基金资管513、待分类0。股票中16条为GPT暂定、宏观中12条为用户指定；下载仍2,407条关联引用、2,313个独立本地PDF，未下载17,212。原90条PDF页依据（85原生、5视觉）和1,026条基本面档案保留。当前附加框架版本为 `research-framework-v1`，快照 `20261112T094548537743Z_b4f4934a35eb_40e9e5df`，元数据SHA-256 `fc253a376834c0bf1b2734304ff38a75cb59c6be3fee35e2c3639f2f2b826061`。主题已标注9,634条、形式10,333条、频率4,346条，其余保持未标注。

15项针对性API/投影测试通过，覆盖共享词库、受控维度、组合筛选、未标注、独立复核状态，以及旧标题/简介/GPT/用户口径的安全边界。真实浏览器验收覆盖桌面/390px手机的框架说明、主题随主类变化、形式/频率/复核筛选及条目维度；只部署web，不重启IMA或触发登录、同步、下载。实际组合主题/形式/频率筛得18条，三维均未标注4,454条；复核筛选待核10,899、未标记待核8,720、用户指定12、GPT暂定16。

最终回执：[final_receipt.taxonomy.json](../data/report_categories/web/final_receipt.taxonomy.json)、[browser_receipt.taxonomy.json](../data/report_categories/web/browser_receipt.taxonomy.json)、[validation.taxonomy.final.json](../data/report_categories/validation.taxonomy.final.json)。截图位于 `tmp/frontend-check/catalog-taxonomy-guide.png`、`catalog-taxonomy-desktop.png`、`catalog-taxonomy-mobile-filters.png`、`catalog-taxonomy-mobile-evidence.png`。全部19,619条既有分类/依据字段保持，47项核心测试通过，重复构建一致。

历史收据保留原测试版本，不冒称已在新版本重跑：

- 八类和原页：[final_receipt.eight.json](../data/report_categories/web/final_receipt.eight.json)。
- 标题语义：[final_receipt.semantic.json](../data/report_categories/web/final_receipt.semantic.json)。
- 缓存简介：[final_receipt.intro.json](../data/report_categories/web/final_receipt.intro.json)。
- GPT分层：[final_receipt.gpt.json](../data/report_categories/web/final_receipt.gpt.json)。
- 用户口径：[final_receipt.user.json](../data/report_categories/web/final_receipt.user.json)、[validation.user_taxonomy.final.json](../data/report_categories/validation.user_taxonomy.final.json)。
