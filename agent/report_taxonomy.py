"""Shared research taxonomy and conservative, additive title enrichment.

Research object (main category), research question (theme), document form and
frequency are separate axes. Existing classification evidence is never rewritten.
"""
from copy import deepcopy
import re

TAXONOMY_VERSION = 'research-framework-v1'
MAIN_CATEGORIES = {
    'commodity_futures': {'label':'商品期货','definition':'商品期现市场、合约及实物供需的研究。','boundary':'商品公司经营归股票、产业整体归行业；股指及国债期货归金融衍生品。','examples':['铜期货周报：库存与基差','原油供需月报']},
    'industry_research': {'label':'行业研究','definition':'产业、行业及细分赛道的整体运行、竞争与发展研究。','boundary':'单一公司为主体归股票；商品期现价格、库存及实物供需为主体归商品期货。','examples':['半导体行业深度','房地产行业年度策略']},
    'equity_research': {'label':'股票研究','definition':'公司、股票、权益策略与股票估值的研究。','boundary':'市场整体流动性、情绪、稳市政策及底部周期研判可按用户口径归宏观；企业融资和公司基本面仍依主体判断。','examples':['某公司三季报点评','A股行业轮动与选股策略']},
    'macro_research': {'label':'宏观研究','definition':'总量经济、宏观政策，以及市场整体流动性、情绪、稳市政策和底部周期研判。','boundary':'不能将标题含资金、情绪或周期的公司、行业、单一品种报告一律归宏观。','examples':['中国PMI数据点评','市场流动性与情绪观察','稳市政策工具与市场底部研判']},
    'comprehensive_research': {'label':'综合研究','definition':'明确覆盖多类研究对象的综合简报、跨资产配置或通用研究方法。','boundary':'不是未知对象的收纳类；单一明确对象的晨报仍依其主体分类。','examples':['跨资产配置月报','多主题研究晨会','通用量化研究方法']},
    'fixed_income': {'label':'固定收益','definition':'债券、利率、信用及转债等固定收益市场研究。','boundary':'国债期货归金融衍生品；单一发债公司经营研究仍依公司主体判断。','examples':['信用债利差周报','可转债估值研究']},
    'financial_derivatives': {'label':'金融衍生品','definition':'金融资产期货、期权及相关定价、对冲和交易结构研究。','boundary':'商品期货及商品期权归商品期货；基金产品研究归基金与资管。','examples':['股指期货基差月报','ETF期权波动率策略']},
    'funds_asset_management': {'label':'基金与资管','definition':'基金、资管产品、投资组合及基金经理投资管理行为的研究。','boundary':'管理公司经营财报归股票、基金业竞争格局归行业；底层资产不自动决定产品主类。','examples':['公募基金持仓分析','REITs产品跟踪','FOF组合配置']},
}
CATEGORY_LABELS={key:value['label'] for key,value in MAIN_CATEGORIES.items()} | {'unclassified':'待分类'}
_ALL=tuple(MAIN_CATEGORIES)
# IDs are stable; themes are research questions, never industry or commodity IDs.
_THEME_SPECS = [
 ('market_liquidity','市场流动性','市场整体资金供需、交易流动性及传导。',_ALL,r'市场流动性|全市场流动性|流动性(?:担忧|冲击|负反馈)|资金(?:供需|面)|稳定资金|增量资金|市场(?:资金|融资环境)'),
 ('market_sentiment','市场情绪','市场整体情绪、信心与风险偏好。',_ALL,r'市场情绪|市场信心|风险偏好|情绪(?:企稳|修复|逆转|低迷)|超跌反弹'),
 ('stabilization_policy','稳市政策工具','面向市场稳定的政策支持与工具。',('macro_research','equity_research','comprehensive_research'),r'稳市|稳定资本市场|政策工具|政策托底|政策底|股票回购增持再贷款'),
 ('market_cycle','市场底部与周期','市场整体底部、拐点及周期阶段。',_ALL,r'市场(?:底部|周期|拐点|磨底)|底部(?:形成|已现|初具)|(?:短期|大级别)底部|周期拐点|超跌(?:修复|反弹)'),
 ('monetary_policy','货币政策','央行、利率及货币政策研究。',_ALL,r'货币政策|央行|美联储|降准|加息|降息|Monetary\s*Policy|FOMC'),
 ('fiscal_policy','财政政策','政府收支、财政与化债政策。',_ALL,r'财政|政府债务|地方化债|地方债务|专项债|Fiscal\s*Policy'),
 ('economic_growth','经济增长与景气','总量增长及经济景气数据。',_ALL,r'经济(?:增长|景气|展望|复苏)|宏观展望|GDP|PMI|固定资产投资|工业增加值|Economic\s*Outlook'),
 ('inflation','通胀与物价','通胀及总量物价指标。',_ALL,r'通胀|CPI|PPI|物价数据|Inflation'),
 ('employment','就业与劳动力','就业、薪酬及劳动力市场。',_ALL,r'非农|失业率|就业|劳动力|Payrolls|Labor\s*Market'),
 ('external_trade','对外贸易','进出口、关税与贸易政策。',_ALL,r'进出口|出口|进口|关税|贸易政策|External\s*Trade|Tariffs?'),
 ('exchange_rates','汇率','汇率变化及其影响。',_ALL,r'汇率|人民币升值|人民币贬值|Exchange\s*Rate|FX\s*Strategy'),
 ('geopolitics','地缘与国际政策','地缘冲突、选举与国际秩序。',_ALL,r'地缘|选举|国际秩序|中选|Geopolitic'),
 ('supply_demand','供需平衡','供给、需求与产销平衡。',_ALL,r'供需|供应|供给|需求|产销|Supply\s*(?:and|&)\s*Demand'),
 ('inventories','库存','库存、去化与补库。',_ALL,r'库存|去库|补库|累库|Inventory|Inventories'),
 ('valuation','估值','资产、企业或产品估值。',_ALL,r'估值|目标价|Valuation|Target\s*Price'),
 ('earnings','经营与业绩','收入、利润及经营业绩。',_ALL,r'业绩|营收|利润|盈利|财报|(?:[一二三四1234]季报|年报|中报)点评|Earnings|Revenue|Profit'),
 ('corporate_actions','公司资本行为','公司融资、并购、回购与分红等行为。',('equity_research','industry_research','fixed_income','funds_asset_management','comprehensive_research'),r'企业融资|公司融资|并购|重组|增发|股权激励|分红|回购|减持|增持'),
 ('industry_structure','产业结构与竞争','行业结构、竞争及技术演进。',_ALL,r'竞争格局|产业结构|行业格局|国产替代|技术迭代|产业升级'),
 ('asset_allocation','资产配置','资产与组合配置。',_ALL,r'资产配置|大类资产|多资产|跨资产|组合配置|Asset\s*Allocation|Multi[ -]?Asset'),
 ('investment_strategy','投资与交易策略','投资、配置与交易策略。',_ALL,r'投资策略|交易策略|策略(?:周报|月报|展望|研究)|年度策略|选股|行业轮动|Investment\s*Strategy'),
 ('quantitative_methods','量化与研究方法','因子、模型及量化研究方法。',_ALL,r'量化|因子|金融工程|技术分析|(?:量化|因子|择时|风险|定价)模型|回测|机器学习|HMM|Quantitative|Factor\s*Model'),
 ('risk_management','风险管理','风险计量、对冲及压力测试。',_ALL,r'风险管理|对冲|套期保值|压力测试|风险预算|Hedg(?:e|ing)|Risk\s*Management'),
 ('derivatives_pricing','衍生品定价与结构','期权、期货定价、波动率、基差及期限结构。',_ALL,r'波动率|基差|期权定价|期限结构|月间价差|跨期|Volatility|Option\s*Pric'),
 ('credit_risk','信用与偿付风险','信用利差、违约及偿债风险。',_ALL,r'信用(?:风险|利差|评级)|违约|偿债|债务重组|Credit\s*Risk'),
 ('fund_flows','基金资金流','基金份额、申赎及产品资金流。',_ALL,r'基金申赎|基金份额|ETF.{0,12}(?:流入|流出|份额)|基金.{0,10}(?:申购|赎回)|Fund\s*Flows?'),
 ('portfolio_holdings','组合持仓','基金、机构及组合持仓结构。',_ALL,r'基金持仓|机构持仓|陆股通持仓|重仓股|组合持仓|Portfolio\s*Holdings'),
 ('esg','ESG与可持续投资','可持续、ESG与绿色金融。',_ALL,r'(?<![A-Za-z])ESG(?![A-Za-z])|可持续投资|绿色金融|绿色债券'),
]
RESEARCH_THEMES={key:{'label':label,'definition':definition,'applicable_main_categories':list(allowed)} for key,label,definition,allowed,_ in _THEME_SPECS}
_THEME_PATTERNS={key:re.compile(pattern,re.I) for key,_,_,_,pattern in _THEME_SPECS}
_FORM_SPECS=[
 ('earnings_review','业绩与财报点评','明确财报、季报或经营业绩点评。',r'财报(?:点评|分析|综述|总结)|(?:[一二三四1234]季报|年报|中报)点评|业绩(?:点评|快报|预告|分析|综述)|Earnings|Results\s*Review'),
 ('strategy','策略报告','明确投资、市场或交易策略。',r'策略|配置展望|Strategy'),
 ('methodology','方法研究','明确研究方法或模型方法论。',r'方法论|研究方法|(?:风险|定价|量化|因子|统计)模型研究|因子研究|技术分析系列|Methodology'),
 ('deep_dive','深度报告','明确深度或全景研究。',r'深度|全景|Deep\s*Dive|In[ -]Depth'),
 ('survey','调研与访谈','明确调研、访谈或纪要。',r'调研|访谈|会议纪要|电话会|Survey|Interview'),
 ('data_review','数据点评','明确经济或统计数据点评。',r'数据(?:点评|解读|简评)|PMI点评|CPI点评|PPI点评|Data\s*Review'),
 ('statistics','统计与数据表','明确统计表、数据库或数据汇总。',r'统计表|统计月报|数据表|统计图谱|Data\s*Table'),
 ('brief','简报与晨会','明确晨会、早报、快讯或简报。',r'晨会|早报|晨报|早参|晨讯|简报|快讯|Morning\s*(?:Brief|Meeting|Snapshot)|Daily\s*Brief'),
 ('special_topic','专题报告','明确专题或系列主题研究。',r'专题|系列研究|Special\s*Topic'),
 ('tracking','跟踪报告','明确跟踪与监测报告。',r'跟踪|监测|Tracking|Monitor'),
 ('commentary','点评报告','明确事件、市场或政策点评。',r'点评|快评|评论|Commentary'),
 ('company_update','公司报告','明确公司研究或公司动态。',r'公司(?:研究|报告|动态|更新)|Company\s*(?:Report|Update)'),
 ('industry_review','行业报告','明确行业研究报告。',r'行业(?:研究|报告|周报|月报)|(?:Industry|Sector)\s*(?:Research|Update)'),
 ('periodic_report','定期报告','明确日、周、月等定期报告，形式未更具体标明。',r'日报|周报|月报|季报|年报|日度|周度|月度|定期报告|Daily|Weekly|Monthly|Quarterly'),
]
REPORT_FORMS={key:{'label':label,'definition':definition} for key,label,definition,_ in _FORM_SPECS}
_FREQUENCY_SPECS=[
 ('biweekly','双周','明确双周频率。',r'双周|Bi[ -]?weekly|Bi[ -]?Weekly'),
 ('daily','日度','明确日度、日报、每日或日刊发行。',r'日报|日度|每日|日刊|Daily'),
 ('weekly','周度','明确周报、周度或一周频率。',r'周报|周度|周专题|周观点|一周回顾|Weekly'),
 ('monthly','月度','明确月报或月度频率。',r'(?<!\d)月报|月度|Monthly'),
 ('quarterly','季度','明确季刊、每季度或季度定期研究发行；不以公司季报覆盖期推断。',r'季刊|每季度|季度(?:定期报告|研究报告|跟踪报告)|Quarterly\s*(?:Monitor|Bulletin)' ),
 ('semiannual','半年度','明确半年刊或半年度定期发行；不以公司中报覆盖期推断。',r'半年刊|半年度(?:定期报告|跟踪报告)|Semi[ -]?annual\s*(?:Monitor|Bulletin)' ),
 ('annual','年度','明确年刊或年度定期发行；不以公司年报或年度展望覆盖期推断。',r'年刊|年度(?:定期报告|跟踪报告)|Annual\s*(?:Monitor|Bulletin)' ),
 ('irregular','不定期','明确不定期或临时发布。',r'不定期|临时报告|不定时'),
]
FREQUENCIES={key:{'label':label,'definition':definition} for key,label,definition,_ in _FREQUENCY_SPECS}
_USER_TOPIC_MAP={'市场流动性':'market_liquidity','市场情绪':'market_sentiment','政策工具':'stabilization_policy','市场周期':'market_cycle'}

def taxonomy_payload():
    """Fresh JSON-safe shared API definition; unclassified is a workflow state."""
    return deepcopy({'version':TAXONOMY_VERSION,'notice':'主类按研究对象；主题按研究问题；形式和频率独立。附加字段依据标题及用户明确主题，不代表全文审阅；未知留空。',
      'main_categories':[{'id':key,**value,'theme_ids':[theme for theme,spec in RESEARCH_THEMES.items() if key in spec['applicable_main_categories']]} for key,value in MAIN_CATEGORIES.items()],
      'research_themes':[{'id':key,**value} for key,value in RESEARCH_THEMES.items()],
      'report_forms':[{'id':key,**value} for key,value in REPORT_FORMS.items()],
      'frequencies':[{'id':key,**value} for key,value in FREQUENCIES.items()],
      'dimension_policy':{'basis_values':['title_keywords','title_keywords_and_explicit_user_topics'],'empty_values':'空主题数组或形式/频率null表示标题未识别，不表示报告没有该信息。','sources':'主分类证据不授予维度原文依据；dimension_evidence区分标题命中与用户明确主题。','frequency_boundary':'财报季度及年度展望为覆盖期，不能据此推定出版频率。'},
      'unclassified_state':{'id':'unclassified','label':'待分类','definition':'证据不足或尚未判断的状态，不是第九种研究对象。'}})

def enrich_classification(title, classification):
    """Return an additive copy. Never alter main classes, tags or evidence/history."""
    from agent.report_categories import title_parts
    result=deepcopy(classification);body,_,_=title_parts(title);main=classification.get('main_category')
    company_financial=main=='equity_research' and bool(re.search(r'公司|股份',body) or classification.get('tags',{}).get('stock_codes'))
    financial_report=bool(re.search(r'(?:行业|板块|全A).{0,8}(?:[一二三四1234]季报|年报|中报).{0,4}(?:综述|分析|总结)',body)) or (company_financial and bool(re.search(r'季报|年报|中报|财报',body)))
    themes={key for key,pattern in _THEME_PATTERNS.items() if pattern.search(body) and (main in RESEARCH_THEMES[key]['applicable_main_categories'] or main=='unclassified')}
    if financial_report:themes.add('earnings')
    # Explicit source validation prevents ordinary legacy tags becoming user evidence.
    user_source=classification.get('user_taxonomy_evidence',{})
    valid_user_source=classification.get('basis')=='user_taxonomy_override' and all(user_source.get(k) for k in ('override_id','source_text','decided_at'))
    user_themes={_USER_TOPIC_MAP[t] for t in classification.get('tags',{}).get('topics',[]) if t in _USER_TOPIC_MAP} if valid_user_source else set()
    whole_market=bool(re.search(r'全市场|市场整体|整体市场|资本市场整体|A股(?:整体|市场)|全A|稳市政策|稳定资本市场',body))
    single_object=main not in {'macro_research','comprehensive_research'} and not whole_market
    # A bare “市场” in a commodity or industry title is not the entire market.
    if single_object:
        themes-={'market_liquidity','market_sentiment','stabilization_policy','market_cycle'}
    title_themes=set(themes);themes.update(user_themes)
    form_match=next(((key,re.search(pattern,body,re.I)) for key,_,_,pattern in _FORM_SPECS if re.search(pattern,body,re.I)),None)
    if financial_report and (not form_match or form_match[0]!='earnings_review'):
        form_match=('earnings_review',re.search(r'季报|年报|中报|财报',body))
    frequency_match=next(((key,re.search(pattern,body,re.I)) for key,_,_,pattern in _FREQUENCY_SPECS if re.search(pattern,body,re.I)),None)
    result.update(taxonomy_version=TAXONOMY_VERSION,research_themes=sorted(themes),report_form=form_match[0] if form_match else None,frequency=frequency_match[0] if frequency_match else None)
    result['dimension_basis']='title_keywords_and_explicit_user_topics' if user_themes else 'title_keywords'
    matches=[{'dimension':'research_themes','id':key,'quote':(_THEME_PATTERNS[key].search(body) or re.search(r'季报|年报|中报|财报',body)).group()} for key in sorted(title_themes)]
    for dimension,matched in [('report_form',form_match),('frequency',frequency_match)]:
        if matched:matches.append({'dimension':dimension,'id':matched[0],'quote':matched[1].group()})
    result['dimension_evidence']={'title_theme_ids':sorted(title_themes),'user_topic_theme_ids':sorted(user_themes),'title_matches':matches,'user_topic_matches':[{'label':t,'theme_id':_USER_TOPIC_MAP[t]} for t in classification.get('tags',{}).get('topics',[]) if valid_user_source and t in _USER_TOPIC_MAP],'report_form_basis':'title_keywords' if form_match else None,'frequency_basis':'title_keywords' if frequency_match else None}
    return result

def market_macro_boundary(title):
    """Strong future-title guard; not a bulk relabeling of historical decisions."""
    from agent.report_categories import title_parts, STOCK_CODES, BARE_CODES, commodity_tags, INDUSTRIES
    body,_,_=title_parts(title)
    if re.search(r'公司|企业融资|企业经营|公司融资|个股|行业(?:周期|景气|底部)|库存周期|商品周期',body) or STOCK_CODES.search(body) or BARE_CODES.search(body):return False
    whole_market=bool(re.search(r'全市场|市场整体|整体市场|资本市场整体|A股(?:整体|市场)|全A|稳市政策|稳定资本市场',body))
    if not whole_market and (commodity_tags(body,True)[1] or any(re.search(pattern,body,re.I) for pattern in INDUSTRIES.values())):return False
    return bool(re.search(r'(?:全市场|市场整体|资本市场|股市|A股市场|市场)(?:.{0,6})(?:流动性|情绪|信心|底部|周期)|稳市政策|稳定资本市场|政策工具.{0,12}市场信心|稳定资金.{0,12}市场反弹',body))
