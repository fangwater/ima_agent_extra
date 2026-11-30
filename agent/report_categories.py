"""Independent title-only research taxonomy. Never changes download selection or PG tags."""
from datetime import date
import re

from classify_reports import PRODUCTS

RULE_VERSION = 'research-categories-v2'
CATEGORIES = {
    'commodity_futures': '商品期货', 'industry_research': '行业研究',
    'equity_research': '股票研究', 'macro_research': '宏观研究',
    'comprehensive_research': '综合研究', 'fixed_income': '固定收益',
    'financial_derivatives': '金融衍生品', 'funds_asset_management': '基金与资管',
    'unclassified': '待分类',
}
INDUSTRIES = {
    '有色金属': r'有色|铜铝|铅锌|贵金属', '钢铁': r'钢铁|钢材|螺纹|热卷',
    '煤炭': r'煤炭|煤焦|焦煤|焦炭|动力煤', '石油石化': r'石油|石化|原油|油气',
    '基础化工': r'化工|聚酯|氯碱|纯碱|甲醇', '农业': r'农业|农林牧渔|农产品|养殖|生猪|饲料',
    '电力设备及新能源': r'电力设备|新能源|光伏|储能|风电|锂电|电池',
    '医药生物': r'医药|医疗|生物医|创新药|CDMO', '电子半导体': r'半导体|电子行业|消费电子|芯片',
    '计算机': r'计算机|软件行业|人工智能|算力', '通信': r'通信行业|通信设备|运营商',
    '传媒': r'传媒|游戏行业|影视', '机械设备': r'机械|机器人|机床|工程机械',
    '汽车': r'汽车|汽零|车零|汽车零部件', '房地产': r'房地产|地产行业',
    '建筑建材': r'建筑|建材|水泥|玻璃', '银行': r'银行行业|银行业',
    '非银金融': r'证券行业|保险行业|非银', '食品饮料': r'食品|饮料|白酒|乳制品',
    '家用电器': r'家电|家用电器', '商贸零售': r'零售行业|商贸|电商',
    '社会服务': r'社会服务|酒店|餐饮|旅游', '交通运输': r'交通运输|航运|快递|物流|航空行业',
    '公用事业': r'公用事业|电力行业|燃气行业|环保行业', '国防军工': r'军工|国防',
    '纺织服装': r'纺织|服装|纺服', '轻工制造': r'轻工|造纸|家居',
}
FINANCIAL = re.compile(r'股指|国债|金融期货|利率期货|沪深300|上证50|中证\d+|债券|债市|固定收益|信用债|城投债|可转债|基金|ETF|双融|融资融券', re.I)
MACRO = re.compile(r'宏观|CPI|PPI|PMI|GDP|非农|美联储|货币政策|货政|财政政策|社会融资|社融|通胀|央行|经济数据|经济增长|经济展望|全球经济|工业企业利润|财政收支|固定资产投资|社会消费品零售|进出口数据|贸易数据|汇率|美国.*选举', re.I)
INDUSTRY = re.compile(r'(?<!银)行业|银行业(?!绩|务)|产业(?:研究|深度|专题|全景|链研究)|板块(?:研究|周报|月报|点评)|产业链深度|\b(?:Industry|Sector)\s+(?:Research|Update|Weekly|Outlook|Review)', re.I)
COMPANY = re.compile(r'公司(?:研究|点评|事件|深度|报告|信息|动态|跟踪)|北交所信息更新|个股|公司发布|投资评级|目标价')
EQUITY_EVENT = re.compile(r'首次覆盖|业绩|[一二三四1234]季报(?:点评|业绩)|年报点评|盈利|利润|归母|净利|营收|收入|分红|回购|增持|减持|股份')
EQUITY_MARKET = re.compile(r'股票(?:研究|策略|市场)|A股(?:策略|市场|展望)|港股(?:策略|市场|展望|周观点)|权益策略|投资策略周报|北交所(?:周|月|策略|投资策略)|市场策略|全A盈利')
MACRO_TOPIC = re.compile(r'^(?:【[^】]*】)?(?:宏观|(?:中国|美国|欧元区|日本|英国|国内|海外)?(?:20\d{2}年)?(?:\d{1,2}月)?(?:CPI|PPI|PMI|GDP|非农|通胀)|工业企业利润|货币政策|货政|财政|央行|美联储|汇率)|(?:CPI|PPI|PMI|GDP|非农|通胀|货政|货币政策).{0,12}(?:数据|报告|点评|解读|简评)', re.I)
COMMODITY_CONTEXT = re.compile(r'期货|期权|日报|周报|月报|早报|晨报|早班车|早盘|日度|周度|日评|跟踪|调研|贸易|套利|升贴水|策略|供需|供给|供应|库存|基差|现货|价差|月差|盘面|产量|价格|去库|累库|产能|成本|价|回落|震荡|偏强|偏弱|反弹|下跌|上涨|承压', re.I)
COMMODITY_GENERAL = re.compile(r'商品期货|商品期权|大宗商品|商品(?:日报|周报|月报|期市|日度|周度|月度|策略)|能化|黑色|煤焦|钢矿|贵金属|农产品|油脂|软商品|有色(?:金属)?|新能源期权|烯烃|聚酯|双焦|双硅|三油两粕|(?:能源|化工)(?:日|周|月|早|策略)', re.I)
DERIVATIVES = re.compile(r'(?<![A-Za-z])股指(?!数)|国债期货|金融期货|利率期货|股票期权|ETF期权|(?:沪深300|上证50|中证500|中证1000).{0,12}(?:期货|期权)|(?:Equity|Stock)\s*Index\s*(?:Futures|Options)|Treasury\s*Futures', re.I)
FIXED_INCOME = re.compile(r'债券|债市|固定收益|固收|信用债|城投债|利率债|可转债|绿色债券|国债|票据|Fixed\s*Income|\bBonds?\b|Yield\s*Curve', re.I)
FUNDS = re.compile(r'基金|资管|资产管理|公募|私募|理财|(?<![A-Za-z])(?:ETF|FOF|REITs?|Funds?)(?![A-Za-z])', re.I)
STOCK_STRATEGY = re.compile(r'选股|股票量化|权益量化|量化选股|双融|融资融券|北证(?:50|新股)|北交所(?:周|月|策略|投资策略)|股票(?:研究|策略|市场)|A股(?:策略|市场|展望)|港股(?:策略|市场|展望|周观点)|权益策略|Equity\s*Strategy|Stock\s*Selection', re.I)
CROSS_ASSET = re.compile(r'跨资产|多资产|大类资产|资产配置|Multi[ -]?Asset|Cross[ -]?Asset', re.I)
COMPREHENSIVE = re.compile(r'晨会|晨报|早报|日报|早班车|早盘|晨讯|日刊|晨间|每日|周度观点|研究早观点|主要品种点评|日度策略参考|Morning\s*(?:Meeting|Brief|Call|Note)|Daily\s*(?:Brief|Market\s*Update)', re.I)
ENGLISH_EQUITY = re.compile(r'\b(?:Earnings|Results|Profit|Revenue|Initiation|Company\s*Update|Target\s*Price)\b|[1-4]Q(?:FY)?\d{2}', re.I)
ENGLISH_MACRO = re.compile(r'\b(?:Macro|Economic\s*Outlook|Inflation|Payrolls|Monetary\s*Policy|Fiscal\s*Policy)\b', re.I)
PUBLISHER = re.compile(r'^(?P<name>[\u4e00-\u9fffA-Za-z·（）()]{2,20}?(?:期货|证券|国际证券|证券集团)|中金公司|申万宏源|摩根士丹利|摩根大通|高盛|瑞银|野村|花旗|美银证券|麦格理|中证鹏元|上海国际货币经纪)(?=[_\-—:：]|$)')
STOCK_SH = r'(?:60[0135]\d{3}|68[89]\d{3})'
STOCK_SZ = r'(?:00[0123]\d{3}|30[012]\d{3})'
STOCK_BJ = r'(?:[48]\d{5}|92\d{4})'
STOCK_CODES = re.compile(rf'(?<![A-Za-z0-9])(?:{STOCK_SH}\.SH|{STOCK_SZ}\.SZ|{STOCK_BJ}\.BJ|\d{{4,5}}\.HK|[A-Z][A-Z0-9]{{0,5}}\.US)(?=Q[1-4]|F?[1-4]Q|[^A-Za-z0-9]|$)', re.I)
BARE_CODES = re.compile(rf'[（(]({STOCK_SH}|{STOCK_SZ}|{STOCK_BJ})[）)]')


def title_parts(title):
    stem = re.sub(r'\.pdf$', '', title.strip(), flags=re.I)
    report_date = None
    match = re.match(r'^(20\d{2})(?:-?)(\d{2})(?:-?)(\d{2})(?=[_\-—\s]|$)', stem)
    if match:
        try:
            report_date = date(*(int(x) for x in match.groups())).isoformat()
            stem = stem[match.end():].lstrip('_-— ')
        except ValueError:
            pass
    publisher = None
    match = PUBLISHER.match(stem)
    if match:
        publisher = match['name']
        stem = stem[match.end():].lstrip('_-—:： ')
    return stem, publisher, report_date


def commodity_tags(body, eligible):
    """Prefer longest literal aliases; ambiguous one-character brands need report context."""
    aliases = sorted({(a.upper(), ex, product) for ex, products in PRODUCTS.items()
                      for product, names in products.items() for a in names}, key=lambda x: (-len(x[0]), x))
    occupied = set(); matches = set(); upper = body.upper()
    for alias, exchange, product in aliases:
        metal_pair = len(alias) == 1 and any(alias in pair and pair in body for pair in ('铜铝', '铝铜', '铅锌', '锌铅', '铜镍', '镍锡', '锌锡'))
        if len(alias) == 1 and not eligible and not metal_pair:
            continue
        if alias in {'苹果', '玻璃', '塑料', '淀粉', '制造'} and not eligible:
            continue
        pattern = re.escape(alias)
        if alias.isascii() and alias.isalpha():
            pattern = r'(?<![A-Z])' + pattern + r'(?![A-Z])'
        for match in re.finditer(pattern, upper):
            span = set(range(match.start(), match.end()))
            if span & occupied:
                continue
            occupied |= span; matches.add((exchange, product))
    return sorted({x for x, _ in matches}), sorted({x for _, x in matches})


def classify_title(title):
    body, publisher, report_date = title_parts(title)
    codes = sorted({m.group().upper() for m in STOCK_CODES.finditer(body)} | {m[1] for m in BARE_CODES.finditer(body)})
    future_source = bool(publisher and '期货' in publisher)
    industry_signal = INDUSTRY.search(body)
    driver_after_report = bool(industry_signal and re.search(r'日报|早报|晨报|周报|月报|早盘|早班车', body[:industry_signal.start()]) and re.match(r'行业(?:进入|处于|迎来|面临|持续|供需|盈利|需求|库存|供给|价格|利润|基本面|开工)', body[industry_signal.start():]))
    explicit_industry = bool(industry_signal) and not driver_after_report
    industry = explicit_industry or (not future_source and not FINANCIAL.search(body) and bool(any(re.search(p, body, re.I) for p in INDUSTRIES.values())) and bool(re.search(r'周报|月报|深度研究|产业全景|板块', body)))
    industry_match = industry_signal if explicit_industry else None
    code_positions = [m.start() for m in STOCK_CODES.finditer(body)] + [m.start() for m in BARE_CODES.finditer(body)]
    company_heading = bool(code_positions and industry_match and min(code_positions) < industry_match.start())
    company = bool(COMPANY.search(body)) or company_heading
    financial = bool(FINANCIAL.search(body))
    equity = bool(codes or company or ((EQUITY_EVENT.search(body) or ENGLISH_EQUITY.search(body)) and not financial))
    macro = bool(MACRO.search(body) or ENGLISH_MACRO.search(body) or re.search(r'中国物价数据|物价数据快报', body))
    commodity_context = bool(COMMODITY_CONTEXT.search(body))
    # Company/industry subjects can have related commodity tags without becoming futures reports.
    eligible = commodity_context and not industry and (not equity or future_source)
    exchanges, products = commodity_tags(body, eligible)
    commodity = bool((products and commodity_context) or COMMODITY_GENERAL.search(body))
    if financial and not products and not COMMODITY_GENERAL.search(body):
        commodity = False
    # A source name alone is never a category signal.
    fund_subject = bool(re.search(r'基金|ETF|指数基金', body, re.I))
    strong_commodity = commodity and not industry and (not equity or future_source) and not fund_subject and bool(products or (future_source and COMMODITY_GENERAL.search(body)) or re.search(r'大宗商品|商品期货', body))
    main = 'unclassified'; rules = []; confidence = 'low'; reasons = []
    derivatives = bool(DERIVATIVES.search(body))
    fixed_income = bool(FIXED_INCOME.search(body)) and not derivatives
    funds = bool(FUNDS.search(body))
    stock_strategy = bool(STOCK_STRATEGY.search(body))
    heading_match = re.search(r'公司(?:研究|点评|事件|深度|报告|信息|动态|跟踪)|行业(?:研究|周报|月报|日报|点评|报告)', body)
    topic_heading = body[:heading_match.end()] if heading_match else re.split(r'[：:]', body, maxsplit=1)[0]
    macro_match = MACRO_TOPIC.search(body)
    macro_heading = bool(macro_match and macro_match.start() == 0 and not re.match(r'^(?:【[^】]*】)?宏观', body) and not re.match(r'^【[^】]*(?:日报|周报|月报|早报)】', body)) or bool(re.search(r'(?:^|[_：:\-])(?:海外|国内|全球|中国|美国)?宏观(?:研究|周报|日报|月报|点评|专题|经济)', body))
    if (company or codes) and not (industry and not company):
        main = 'equity_research'; rules.append('E01_COMPANY_OR_EXPLICIT_STOCK_CODE'); confidence = 'high'
    elif industry and not company and not (FUNDS.search(topic_heading) or DERIVATIVES.search(topic_heading) or FIXED_INCOME.search(topic_heading)):
        main = 'industry_research'; rules.append('I01_EXPLICIT_INDUSTRY' if explicit_industry else 'I02_SECTOR_PERIODICAL'); confidence = 'high' if explicit_industry else 'medium'
    elif macro and macro_heading:
        main = 'macro_research'; rules.append('M02_EXPLICIT_MACRO_HEADING'); confidence = 'high'
    elif CROSS_ASSET.search(body):
        main = 'comprehensive_research'; rules.append('R01_CROSS_ASSET_ALLOCATION'); confidence = 'high'
    elif stock_strategy and not derivatives and not fixed_income:
        main = 'equity_research'; rules.append('E05_STOCK_STRATEGY_OR_MARGIN_FINANCING'); confidence = 'high'
    elif derivatives and not (funds and re.search(r'基金|FOF', body, re.I) and not re.search(r'ETF期权|股票期权', body)):
        main = 'financial_derivatives'; rules.append('D01_EXPLICIT_FINANCIAL_DERIVATIVE'); confidence = 'high'
    elif funds:
        main = 'funds_asset_management'; rules.append('F01_EXPLICIT_FUND_OR_ASSET_MANAGEMENT'); confidence = 'high'
    elif fixed_income and not ((company or codes) and not re.search(r'固定收益|固收|债券.{0,8}(?:月报|周报|研究|报告|跟踪|策略)', body)):
        main = 'fixed_income'; rules.append('B01_EXPLICIT_BOND_OR_FIXED_INCOME_SUBJECT'); confidence = 'high'
    elif industry and not company:
        main = 'industry_research'; rules.append('I01_EXPLICIT_INDUSTRY' if explicit_industry else 'I02_SECTOR_PERIODICAL'); confidence = 'high' if explicit_industry else 'medium'
    elif company or codes:
        main = 'equity_research'; rules.append('E01_COMPANY_OR_EXPLICIT_STOCK_CODE'); confidence = 'high'
    elif strong_commodity:
        main = 'commodity_futures'; rules.append('C01_COMMODITY_SUBJECT_AND_REPORT_CONTEXT'); confidence = 'high' if future_source else 'medium'
    elif equity and macro and not MACRO_TOPIC.search(body):
        main = 'equity_research'; rules.append('E04_COMPANY_EARNINGS_WITH_MACRO_DRIVER'); confidence = 'medium'
    elif macro:
        main = 'macro_research'; rules.append('M01_MACRO_DATA_OR_POLICY'); confidence = 'high' if not products else 'medium'
    elif equity:
        main = 'equity_research'; rules.append('E02_EARNINGS_OR_EQUITY_EVENT'); confidence = 'medium'
    elif EQUITY_MARKET.search(body):
        main = 'equity_research'; rules.append('E03_EXPLICIT_EQUITY_MARKET_RESEARCH'); confidence = 'medium'
    elif commodity and not financial:
        main = 'commodity_futures'; rules.append('C02_COMMODITY_THEME'); confidence = 'medium'
    elif COMPREHENSIVE.search(body):
        main = 'comprehensive_research'; rules.append('R02_GENERAL_BRIEF_WITHOUT_EXPLICIT_SUBJECT'); confidence = 'medium'
    else:
        rules.append('U02_INSUFFICIENT_TITLE_EVIDENCE'); reasons.append('标题信息不足，未强制归类')
    secondary = []
    if main in {'industry_research', 'equity_research'} and commodity:
        secondary.append('commodity_futures'); rules.append('X01_RELATED_COMMODITY_THEME')
    if main != 'macro_research' and macro:
        secondary.append('macro_research'); rules.append('X02_MACRO_CROSS_TOPIC')
    if main == 'industry_research' and codes:
        secondary.append('equity_research'); rules.append('X03_INDUSTRY_WITH_EXPLICIT_STOCK_CODES')
    if main == 'equity_research' and (industry or ('行业' in body and any(re.search(p, body, re.I) for p in INDUSTRIES.values()))):
        secondary.append('industry_research'); rules.append('X04_COMPANY_AND_INDUSTRY_CROSS_TOPIC')
    for code, matched in [('financial_derivatives', derivatives), ('fixed_income', fixed_income), ('funds_asset_management', funds)]:
        if matched and main != code and code not in secondary:
            secondary.append(code); rules.append('X05_ASSET_CROSS_TOPIC')
    if (industry or '行业' in body) and main in {'fixed_income', 'funds_asset_management'}:
        secondary.append('industry_research'); rules.append('X06_ASSET_WITH_INDUSTRY_TOPIC')
    if secondary:
        reasons.append('存在交叉主题；一级分类依据标题结构，仍待复核')
    if financial and main != 'unclassified':
        reasons.append('涉及金融工具，按明确研究主题归类；不当作商品期货')
    if confidence != 'high' and main != 'unclassified':
        reasons.append('仅由标题事件或主题关键词推定')
    industries = sorted(name for name, pattern in INDUSTRIES.items() if re.search(pattern, body, re.I))
    latin = len(re.findall('[A-Za-z]', body)); chinese = len(re.findall('[\u4e00-\u9fff]', body))
    languages = ['中英混合' if latin >= 10 and chinese >= 4 else '英文' if latin >= 10 else '中文'] if latin or chinese else []
    regions = sorted(name for name, pattern in {'中国': r'中国|国内|China|Chinese', '美国': r'美国|美股|U\.S\.|United States', '香港': r'香港|港股|Hong Kong', '欧洲': r'欧洲|欧元区|Europe', '日本': r'日本|Japan'}.items() if re.search(pattern, body, re.I))
    return {'main_category': main, 'secondary_categories': sorted(set(secondary)),
            'tags': {'exchanges': exchanges, 'commodities': products, 'industries': industries, 'stock_codes': codes, 'languages': languages, 'regions': regions},
            'basis': 'title_keywords', 'confidence': confidence, 'rule_ids': rules,
            'needs_review': bool(reasons) or main == 'unclassified', 'review_reasons': reasons,
            'publisher': publisher, 'report_date': report_date,
            'date_basis': 'title_explicit_prefix' if report_date else None}
