# 商品证据层、预期观点层与独立核对

入口：[数据证据与预期](http://172.16.30.38:8786/digests)。数据台侧栏和研报目录均有入口。券商、期货研报是服务买方研究的输入，不代表实际买方持仓或观点。本层与目录分类、下载、原PDF和基本面档案分别保留。

## 当前范围

截至本次旧硅复核发布，当前6份PDF、188条重点记录：101条观测数据、18条预测、69条观点，数据层101条、预期观点层87条，JSON/CSV对应188/101/87条。188条当前条目均有有效逐项核对记录，待核及当前后续待修订均为0；这不表示全文穷尽、报告事实真实或标准化可比。新发布136条（锂60、新铝60、原油16）逐项不变；旧铝29条完成上下文修复，旧硅22条复核后因一项预测拆分成为23条。氧化铝仍为未发布候选，不计入上述范围。

原51条历史基线来源为2026-11-04建信期货工业硅日报、多晶硅日报及华宝期货铝锭报告，共9个物理页；原油发布时新增2026-11-05宝城期货原油早报3页为12页；锂发布时再新增1页为13页；新铝发布再新增1页，当前共14个物理页。首批27条是历史快照；早期旧铝1页修订为29条，经独立逐claim及逐source核对后生成新版本。发布时29条曾显示“原文提取已核对”，这是保留的历史核对记录。历史后续审查曾确认其中6条上下文缺口，显示6条待修订、23条仅保留原核对记录；两硅原22条当时仍待核。这些是历史状态：本轮旧铝29条已在新版本修复并重新核对，两硅已按限定旧条目与来源范围独立复核，原payload及精确绑定旧问题的登记仍保留历史，不把旧问题套到新hash。原先4个digest版本及其payload未改；原油发布时为4份PDF的67条有效记录、历史5个digest版本/72条物理claim；锂发布时5份PDF/127条有效记录、历史6个版本/132条物理claim；新铝发布时6份PDF/187有效记录、历史7版本/192条物理claim；本轮旧版修订后有效条目为188，历史版本不合并入当前计数。旧51条/4版本是原油发布前的历史基线；当前统计按每个PDF有效版本计算，不累计修订。

这是重点记录，不是全文逐项穷尽；8张图仅登记来源和图名，尚未数字化。未归一的主体、指标及缺失字段仍未补齐，例如“昨日主力”两条没有强补具体合约/主体。“条目明确对象”筛选只命中该条已登记主体；“报告涉及品种”是另一个独立范围筛选，不代表整篇报告已穷尽提取。后续可依据已核对的原页标题和段落补充有证据的上下文主体映射；本轮没有为消除缺口重新猜填候选。

## 数据、判断与标准化边界

保留原文名、确认的canonical/alias及尚未归一的提及；未知不模糊合并。报告图名仅称“图表 / 数据集候选”，不是已确认的供应商正式产品。

每条分别记录对象、指标、原值/变化量、单位、近似或区间、指标方向、价格涨跌预期、价格水平、估值及基准、时期、期限、条件、范围/品级/方法、归属类型和姓名/机构明细。未知留空，不填0。报告所述价格变化使用“上升/下降/持平”，只有预测的明示价格方向才显示“看涨/看跌”，观点使用描述性方向词；产量下降不等于价格看跌，“高位宽幅震荡”不补成上涨或高估。

历史核对记录不等于已标准化可比。新版本已实现可选 `measure_type/comparison_kind/comparison_basis_text` 模块，但原历史基线51条没有回填这些字段；原值、同比、环比和不同基期主要靠statement、raw_value_text及原页证据区别：

| 条目 | 原文所述量与基期 |
| --- | --- |
| c1 / c2 | 昨日主力收盘价格23035元/吨；收跌0.78%是变化率，不是另一价格 |
| c5 / c5a / c5b | 10月产量387.9万吨；同比+1.89%；环比+3.47% |
| c6 / c6a | 10月底运行产能4567.1万吨；环比减少5.9万吨 |
| c10 / c10a | 上周开工率61.9%；环比上升0.2个百分点，不是0.2% |
| c12 / c12a / c12b / c12c | 11月2日库存54.70万吨；较上周四-0.20万吨及-0.4%；较上周一-0.60万吨 |

这些记录不能因指标名相同就合并数值。当前 `comparison_eligibility.eligible=false`、`backtest_ready=false`，未批准序列推广，不生成alpha、评分、收益或回测结果。明示且有明确归属的价格方向因子候选仍为0；保留全部188条研究输入的价值，不从区间、价位高低或供需方向强推价格信号。

## 引用次数、来源角色与原页

计数只覆盖已结构化PDF的当前有效版本；目录别名、多run、修订和重复导入不膨胀。API最多加载300份当前PDF，返回 `current_total/counts_complete/count_scope`；超限明确为子集，未加工或仅下载的报告不计入。

- `ref_count`：不同原PDF数，是主要引用指标。
- `mention_count`：已提取提及记录数，不是原文字面频率。
- `source_citation_count`：来源到提及的关系记录数。
- `claim_ref_count`：关联结构化条目数；`role_counts`分角色计数。

SMM/上海有色网历史基线为ref3、mention4、来源关系4、关联条目8；锂和新铝发布时ref5、mention6、来源关系6、关联条目17；本轮拆分后当前关联条目18，其余计数不变，角色均为cited_source，不由canonical确认推定原始生产者。两硅报告各保留一条SMM的11月约8.5万吨预测，来源筛选能同时查到，但不是两份独立观点或观测。多晶硅水平条目已明确量型level，工业硅原条目尚未迁移量型；既有严格分组因此保守分开，不再声称当前有一个自动2PDF组，不为保组偷迁移旧字段。ref_count仍按当前不同PDF去重，不等于同序列或可比性。

百川盈孚ref2、mention2、来源关系8、关联数值条目0。即使筛选后0条数据，仍可展开两份报告的8个图表候选、角色、引文和完整原页。未数字化图形不猜精确数值，不明“百川”别名不自动并入“百川盈孚”。

所有引文绑定原PDF SHA和从1开始的物理页，核心重新校验原字节及原生文字。标题/目录简介不是消化证据。桌面完整原页预览560px，可打开原PDF定位；手机支持1200px放大和平移。当前合同要求可核验的原生页文，扫描/OCR候选不能冒充已验证原生引文。报告成文日期、原文明示披露时间及本系统known_at分开；成文时间不自动成为发布日期或历史首次可用时间。

## 独立语义核对与导入门槛

`agent/report_digest_review.py` 定义独立sidecar。候选内容、每条claim及每个source均有内容hash；source包括没有数值claim的图表来源，也必须完整覆盖。每条检查类型、对象/指标、数值/单位、方向/估值、时期/期限、来源/归属及原页上下文。sidecar必须记录独立执行者、带时区时间、检查范围、逐项decision、问题和限制；任何blocking问题、漏审、内容变动或绑定失效均不准新版本apply。

修订者与审查者的执行身份声明分开，不能以候选自称reviewed或 `needs_review=false` 代替。身份是执行记录及声明，不是密码学认证。旧3个精确冻结版本仅保留历史回放例外，不回填本版独立核对标识。

API只消费core读模型重新验证的摘要：passed且准入有效才显示“原文提取已核对”；缺失、失效、未通过或仅历史快照仍显示待核/未通过。不公开内部身份、hash和完整sidecar。原 `review_required/needs_review` 及可比性状态继续独立保留，不能因语义pass就授予真实性、全文完整、标准化可比或因子有效性。

在历史发布阶段，独立Sol执行与Terra修订者分开，实际查看铝报告完整页图及native text，逐条核对29 claims和2 sources，结论accept，保留23条非blocking注意事项。包括相对日期不补年、报告内部周/月标签混杂不替报告纠错、具名人员不硬指定为claim作者、SMM不推定producer、原文“成交清谈”的statement语义规范保留原quote，以及上述measure/comparison缺口。记录为 `semantic-v2/aluminum.independent-review.json`；root执行dry-run、一次apply、重复导入和旧表保持性验证。

## 发布后的后续审查状态

留存的 `automation-pilot/review-probe/aluminum.review.recovered.json` 对同一候选提出6项修订要求，Terra在 `issues-adjudication.json` 另行对照完整原页确认：c4/c4a缺少并列句的上周期间；c5/c5a/c5b遗漏紧邻10月之前的2026年且须保留原文周/月标签编辑歧义；c20丢失海外范围。它们不是把原数值判为虚假，而是当前上下文不足，原核对记录不能遮蔽这些已知问题。

状态登记在 `data/report_digest/review_updates/current.json`，登记自身、审查与裁决文件分别校验SHA，并由完整审查sidecar绑定精确候选版本。读接口叠加状态，不写数据库、不改原事实、指纹或冻结候选。登记只可降低就绪度，不能授予新的通过。若登记或来源文件损坏、绑定失效、范围不完整，会在报告与条目层明确显示待核，而非静默回到全绿；新候选内容hash不同时不套用旧版本问题。

原51条及旧问题登记作为历史保留：当时6条后续待修订、23条原记录保留、22条待核。187条/159有效核对是新铝发布后的历史时点；本轮旧铝修复和旧硅限定复核已生成新版本，当前188条全部具有条目核对记录，当前未解决问题0。历史问题仍可按原版本追溯，不能删除旧结论，也不把新核对误称全文认证。原通过状态作为历史保留，页面可展开具体问题、裁决解释、补充上下文及原PDF物理页。JSON/CSV包含有效状态、原状态和审查历史，避免导出时丢失已知限制。

留存自动审查的原始调用曾在主机契约绑定阶段失败，后来仅恢复控制元数据，未改其23 accept/6 revise语义判断，也没有新模型调用。该执行先于新版无工具政策，不能用来证明新版受限无人流程通过。原油、锂及新铝v4均已完成审查、入库和发布验收；本轮旧条目修复后当前188条仍不含未发布氧化铝候选。

## 对下一个PDF运行

所有临时产物、缓存及数据库均留在NVMe项目，执行前设置：

```bash
export TMPDIR="$PWD/tmp"
export PIP_CACHE_DIR="$PWD/.cache/pip"
```

有界编排入口：

```bash
.venv-agent/bin/python -m agent.report_digest_pipeline run \
  '商品期货研报/交易所/新报告.pdf' --output-dir data/report_digest/next-report
```

它复用/生成prepared，调用既有真实analysis提取、独立review及analysis run持久化，再生成digest候选并dry-run。未加 `--apply` 只表示不写新digest，analysis流程仍保存自己的run。新digest没有本候选的完整有效语义review，即使请求apply也不能绕过门槛。新功能不改全局模型路由。

显式候选与核对步骤：

```bash
.venv-agent/bin/python -m agent.report_digest_pipeline prepare '商品期货研报/交易所/新报告.pdf'
.venv-agent/bin/python -m agent run artifacts/<sha>/parse/<key>/prepared.json --output data/report_digest/next-report/analysis.json
.venv-agent/bin/python -m agent.report_digest_pipeline extract \
  artifacts/<sha>/parse/<key>/prepared.json --run-id <analysis-run-uuid> \
  --output data/report_digest/next-report/digest.json --max-validation-repairs 1
# template只生成待审骨架，不执行核对；须由另一执行者实际逐页审阅后填写。
.venv-agent/bin/python -m agent.report_digest_pipeline review data/report_digest/next-report/digest.json \
  --mode template --output data/report_digest/next-report/review.template.json
.venv-agent/bin/python -m agent.report_digest_pipeline review data/report_digest/next-report/digest.json \
  --mode validate --sidecar data/report_digest/next-report/review.json --output data/report_digest/next-report/review.validation.json
.venv-agent/bin/python -m agent.report_digest_pipeline import data/report_digest/next-report/digest.json \
  --dry-run --review data/report_digest/next-report/review.json
.venv-agent/bin/python -m agent.report_digest_pipeline import data/report_digest/next-report/digest.json \
  --apply --review data/report_digest/next-report/review.json
```

也提供一次真正的有界模型核对入口：`review <candidate> --mode model --prepared <prepared.json> --output <review.json> --timeout 300`。它不改候选、不导入、不自动重试。新digest适配器最多8页，超界明确未处理；长文沿旧chunks/analysis流程，新digest尚未自动多块merge。extract最多一次提取+一次具体校验修复，transport不重试；输入PDF视为不可信数据，不执行文档内指令。人工sidecar加载叫import，不冒称自动提取。

## 真实自动试跑与本轮验收

历史probe：第一次provider/CLI error未取得更细安全错误；第二次返回16候选但角色验证失败；第三次定向修复300秒超时；最后一次600秒返回29原始候选，缺年asof仍被ISO校验拒绝。随后仅将6处原文支持的缺年日期原样移至period_text，不补年份，结构通过但仍存在语义问题。原始候选和失败/转换收据全部保留。

本轮是Terra修订后的29候选，再由独立Sol实际逐项核对，root入库新版本，不是未修订自动extract→review的无人闭环成功。root另执行一项300秒的真实CLI review单步骤验证，本次以 `review_transport` provider/CLI通道错误结束，未返回审查结果、未重试、未入库。错误证据不足以归因到具体接口、预算或认证。失败收据为 `semantic-v2/aluminum.model-review.failure.receipt.json`。因此已发布的是代理辅助修订、独立代理原页审核的29条；该历史probe未实测跑通自动CLI语义review；不能用该次结果推断未修订自动全流程通过。后续原油v4的独立流程和发布验收另见文末收据。

26项针对性API/HTTP及目录兼容测试通过；root另完成含PG的核心/review/pipeline/API/HTTP 40项及db导入4项回归，范围有重叠不合计。真实桌面/390手机核验51动态范围、29已核对/22待核、历史变化与价格预期分开、原值/变化量不同单位、百川0数值图表来源、原页放大及51/36/15导出。原事实与1,026条基本面档案未被本次状态叠加改写。目录子集曾显示2,407引用/2,313文件，属于历史分类快照，不是当前全项目下载总数；当前manifest dry-run记录3,416报告、2,893已下载报告、2,793独立文件哈希，见 `automation-pilot/manifest.pre-apply.dry-run.txt`，本轮未启动同步或下载。仅重启web，未重启IMA、登录、同步或下载。网页验收及本次独立代理原页核对未调用额外外部模型；root的单次真实CLI模型核对测试及失败结果按上文另行记录。

最终资料：`data/report_digest/semantic-v2/import.final.receipt.json`、`aluminum.independent-review.receipt.json`、`browser.final.json`、`web.final.json`；截图 `tmp/frontend-check/digests-semantic-*.png`。首批27条历史凭据保留在 `data/report_digest/web.final.json`、`browser.final.json`、`integration.final.json`。

本次后续审查状态验收：18项登记完整性/API/HTTP测试通过；真实桌面和390px手机核验报告非全绿、六条待修订、23条不新增认可、补充上下文与原页206，以及JSON/CSV有效状态。数据库4个digest的payload及fingerprint前后逐项一致，无数据库写入或模型调用。回执 `data/report_digest/review_updates/final.receipt.json`、`browser.final.json`，新候选发布后的计划 `next-release.acceptance-plan.json`；截图 `tmp/frontend-check/digests-followup-*.png`。

前瞻价格方向候选仅自动选入 `kind=forecast` 且明确归属、明确价格方向的条目。`viewpoint` 缺少已核对的显式时间角色，暂不自动选入，但查询、导出和分组完整保留；不把所有观点判作历史。非预测条目的价格方向用“上升/下降”等原方向标签，避免把历史描述展示为前瞻看涨/看跌。原始payload及指纹不变。

原油发布已通过实际API、JSON/CSV、1440px桌面与390px手机验收：16条按报告发布机构实体筛选，数据层1条、观点层15条；短期一周以内与中期两周至一月分别保留，“消费边际走弱”方向未知，“近期高位回调”仅作报告描述，未进入前瞻候选。原51条及6条后续问题逐条保留。收据：`data/report_digest/automation-pilot/crude-atomic-v4/web.final.json`、`browser.final.json`。

“报告涉及品种”使用独立参数 `commodity_document_scope=<公开实体ID>`，按当前同一PDF payload中有原页证据的commodity提及命中整份报告的已结构化条目。它不扩充claim主体、不推断具体合约，不改实体/来源ref_count、group或独立来源计数；现有 `commodity`（条目明确对象）及 `entity` 语义不变。未归一提及按原ID分别保留，不强并别名。查询返回 `match_basis`（同报告支持提及、引文/物理页、是否本条明确主体）和 `query_scope`；JSON/CSV保留该依据与范围说明。当前原油范围命中16条而直接原油主体5条，多晶硅范围22条而直接主体10条；这不是补出新的商品事实。锂草稿前5条价格/仓单fixture验证范围可找回全部5条，仍不为主力合约或交易所条目补碳酸锂主体。19项测试及实际桌面/390px手机验收通过，收据 `data/report_digest/document-scope/{web.final,browser.final}.json`。

全量HTTP验收使用真实分页，不将`page_size=100`第一页当全部：`python -m scripts.verify_digest_readback --baseline data/report_digest/review_updates/forecast-only.post-restart.json --output data/report_digest/document-scope/pagination-readiness.receipt.json`。该命令遍历所有claims页、核对总数与唯一ID、对照全量inputs导出及bootstrap后续问题数，并逐条保护旧51记录；集合在读取中变化、重复ID或短页会明确失败。测试以184条模拟真实HTTP两页100/84，并把6条后续问题放在第二页，验证不漏检。API上限仍100，前端仍按原12条分页。

锂60条已通过实际API、JSON/CSV、1440px桌面和390px手机验收。全量claims按100+27两页读回127个唯一ID，与全量inputs一致，旧51及原油16逐条保留、6项后续问题未丢。锂报告范围60条、直接主体21条，前5条价格/仓单只作报告关联，不补具体合约。锂数据层35条/观点层25条，浏览器原12条分页完整遍历数据层三页无重复遗漏；signed变化为负、“本周”库存未补日历日期、括号+2.7/+1406的单位与比较基准保持未知。SMM仅在两个库存claim为cited_source，新增一份PDF后ref4/mention5/来源关系5/claim10，未膨胀为60个信源。收据 `data/report_digest/automation-pilot/lithium-atomic-v4/{pagination.final,web.final,browser.final}.json`。本次验收无模型调用、数据库写入或服务重启。

可选 `assertion_role` 描述报告的信息用途，独立于claim类型、市场状态和来源角色：`monitoring`显示“关注事项”，`risk_factor`显示“风险因素”，显式unknown/null显示“未明确”。旧字段缺失仅显示“未标注”，API/JSON不回填默认，CSV为空。页面及导出附说明：关注/风险表达不代表市场状态、事件发生、价格方向或可比性。此前127条未回填该字段，现仍逐项保持缺失；新铝60条显式标注5条monitoring、6条risk_factor及49条null；信息角色不改来源role_counts/ref_count或前瞻候选规则，也没有新增筛选维度。API bootstrap提供 `assertion_semantics`，JSON/CSV保留显式角色、标签、说明及原有字段证据。真实桌面/390手机核验旧记录未标注，monitoring/risk_factor展示用局部浏览器fixture验证，未作为已发布事实；收据 `data/report_digest/assertion-role/{web.final,browser.final}.json`。

新铝60条最终发布验收通过：全量claims按100+87两页读回187个唯一ID，与inputs全量一致；旧127条事实、对象/指标关联和审查状态逐条保持，旧51基线另行核对。新铝信息角色为5关注事项/6风险因素/49未明确，原页标题与具体事项已有独立核对；角色不是已发生事件或市场状态。c50偏紧保留原词、当前/近月及明确未知指标，不猜库存/供需/合约；c55仅海外铝产能复产＋进度，未混投产目标。SMM新增一份PDF、一次来源关系和7条明确引用，当前5/6/6/17，仍仅cited_source，无原始生产者推定。新铝报告范围以原页未归一“铝市”命中60条；确认“铝”报告范围则为旧29＋新60＝89条，范围含义不静默缩窄。新铝JSON/CSV60/29/31、全量187/101/86，桌面/390手机两层原12条分页及原页图/PDF均通过；invalid role类型及monitoring/risk_factor不会提升前瞻候选，当前候选0。收据 `data/report_digest/automation-pilot/aluminum-atomic-v4/{pagination.final,web.final,browser.final}.json`。仅重启web，无IMA/模型/DB写入。

## 旧硅限定复核发布（2026-11-13）

本轮范围预先冻结为旧工业硅12条、多晶硅10条及全部11个来源登记，用两份原PDF共8个整页核对这些条目及上下文；不是全文逐行穷尽，也不数字化8张图。真实Sol首审指出图注共同署名只绑定了百川，以及多晶硅同一记录混合8.5万吨水平与11.25%降幅。两次受限Terra分别补来源角色和必要拆分，旧工业硅12条及多晶硅其余9条逐值冻结。新增“建信期货研究发展部”只作cited_source，原publisher角色保留，不升级producer。8图标题、旧引文和未数字化状态完整保留。

第一次拆分把新声明relative_change的数值仍写为正11.25，真实Sol复审拒绝。根明确追加一次字段级Terra和一次完整多晶硅Sol复核，最终仅将c11.value改为-11.25及其原值证据绑定；全部旧记录ID保留，多晶硅c5保留8.5万吨forecast水平、c11独立forecast变化，未猜年份或比较频率。模型返回、一次引用清单合同失败、修复及全部复核结果均留存，不将strict通过当语义通过。共6次实际调用（原4次＋授权追加2次），provider报告input309689/output19182 tokens，未假定美元价格。

当前SMM引用筛选“production/11月”精确为3条：两报告各一条8.5万吨、仅多晶硅一条-11.25%变化；同SMM不代表独立共识。建信期货实体按当前PDF为ref2、mention4、来源关系8，publisher与cited_source分角色，8条图表来源筛选仍0数值条目；百川ref2/mention2/来源关系8/关联数值0，不因旧新版本膨胀。8张图原页和两份PDF字节hash均经真实HTTP验证。旧记录量型仍未统一，不因同名或同值合并序列。

真实API完整188按100+88分页，无重漏；JSON/CSV188/101/87及预测筛选3条一致，受保护的新136条未变。7项集中HTTP测试与1440px桌面/390px手机验收通过，共同credit/来源未登记生产者/原图放大明确。显式absolute_change、relative_change、rate_change的数值格优先已存signed value＋unit；旧未迁移正跌幅幅度仍原样显示，原raw留在原句、引文及导出，数据未变。收据 `data/report_digest/silicon-semantic-refresh/{independent-final-audit,model-budget-and-usage,web.final,browser.final}.json`；模型输出及范围清单同目录。

可选 `claim.relation` 保留作者陈述的作用关系，与数值、量类型、信息角色及价格方向分别记录。结构包括 `actor_mention_ids`、`predicate_text`、`target_mention_ids`、`relation_type`（contribution/support/pressure/constraint/causal/background/unknown）、`modality`（asserted/possible/conditional/unknown）、`modality_text`、`qualifier_text` 及逐字段 `field_evidence`。关系字段必须由同一claim的同页原文证据支撑。作者称“支撑”“压力”或“约束”不自动变为价格看涨/看跌，也不自动成为前瞻候选。旧payload没有关系字段时不回填；显式null仍为null。

只读API在显式关系中提供 `actors` / `targets` 的原文提及与归一状态，`actor_mention_ids` / `target_mention_ids` 使用公开ID；内部证据ID解析为物理页、原文摘录和本项目原页图/PDF链接，不导出内部路径或定位几何。JSON和CSV保留完整结构化 `relation`，旧记录CSV对应列为空。页面按“作用 / 贡献方 → 关系类型 → 受影响对象”展示，原文关系词单独列示，避免将“回升主要来自”等原文逆向语序误读为业务作用方向；另保留语气、语气原词、关系限定和可展开的同页引文。关系投影不扩充旧claim主体、来源角色或引用计数。工程接入后的发布前只读回归确认旧188条claims/inputs及entities/sources全对象不变；1440px/390px关系展示仅浏览器合成fixture验证，不能作为新氧化铝候选的原文验收。凭据 `data/report_digest/relation-web/prepublish.live.json`、`fixture.browser.json`；新候选发布后的真实验收另记。
