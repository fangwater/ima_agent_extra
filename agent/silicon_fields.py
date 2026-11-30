"""Read-only display semantics shared by silicon SQL filters and the UI.

Categories describe explicit metric wording, never approve comparable identity.
"""
import re
from .silicon_archive_export import value_display

category_labels={'inventory':'库存/仓单','supply':'供应/产量/开工/产能','demand':'需求/消费','cost':'成本/利润','price':'价格/基差','trade':'进出口','other':'其他/多主题'}
CATEGORY_LABELS=category_labels
RULES=(('inventory','库存|仓单|社库|厂库'),('supply','产量|排产|开工|开炉|停炉|产能|复产|减产|检修|停产|生产(?!成本|完全成本|现金成本|综合成本|边际成本)|供应|供给'),('demand','消费|需求|采购|订单|耗硅'),('cost','成本|利润|毛利|盈利|亏损|电价|电费'),('price','价格|报价|均价|结算|收盘|基差|价差|价比|比值|贴水|升水'),('trade','出口|进口|进出口'))
# Only trusted fixed literals occur in SQL. Caller uses table alias r.
_hits=["CASE WHEN coalesce(r.metric,'') ~ '"+pattern+"' THEN 1 ELSE 0 END" for _,pattern in RULES]
category_sql="(CASE WHEN coalesce(r.metric,'') ~ '供需' THEN 'other' WHEN ("+' + '.join(_hits)+") > 1 THEN 'other' "+' '.join("WHEN coalesce(r.metric,'') ~ '"+pattern+"' THEN '"+code+"'" for code,pattern in RULES)+" WHEN coalesce(r.payload->>'view_kind','') <> 'strategy' AND coalesce(r.payload->>'target_variable','') ~ '价格|基差|价差|比值' THEN 'price' ELSE 'other' END)"
CATEGORY_SQL=category_sql

def category_for(record):
    metric=record.get('metric') or '';hits=[code for code,pattern in RULES if re.search(pattern,metric)]
    if '供需' in metric or len(hits)>1:return 'other'
    if hits:return hits[0]
    if record.get('view_kind')!='strategy' and re.search('价格|基差|价差|比值',record.get('target_variable') or ''):return 'price'
    return 'other'

TYPE_LABELS={'reported_observation':'报告所述观测','statistical_estimate':'统计估计','forecast':'未来预测','author_view':'作者判断'}
VIEW_LABELS={'state_assessment':'状态判断','trend_expectation':'趋势预期','price_expectation':'价格预期','strategy':'策略建议','risk_condition':'风险条件','unspecified':'未分类'}
MISSING_LABELS={'region':'地区','grade':'规格','original_source':'原始统计来源','method':'统计方法','sample':'统计样本','frequency':'频率','subject':'实际对象','report_publisher':'报告机构','target_variable':'目标变量','horizon_start':'明确期限起日','horizon_end':'明确期限止日','direction':'明确方向','unit':'单位','statistical_period_start':'统计期起日','statistical_period_end':'统计期止日','source_consistency':'报告一致性待核'}

def enrich_record(payload):
    """Return extra display fields while preserving every original field/null."""
    r=dict(payload);code=category_for(r);lo=r.get('range_low',r.get('value_lower'));hi=r.get('range_high',r.get('value_upper'))
    shape='point' if r.get('value') is not None else 'range' if lo is not None and hi is not None else 'upper_bound' if hi is not None else 'lower_bound' if lo is not None else 'unavailable'
    return {**r,'category':code,'category_label':category_labels[code],'type_label':TYPE_LABELS.get(r.get('record_type'),'未知类型'),'view_kind_label':VIEW_LABELS.get(r.get('view_kind'),'未分类'),'display_value':value_display(r),'display_unit':r.get('unit') or '单位未明','display_direction':r.get('direction_literal') or '原文未明确方向','source_consistency_label':{'report_consistent':'与报告一致（不代表市场真实性）','needs_review':'报告一致性待核'}.get(r.get('source_consistency'),'未标明'),'comparability_label':{'compatible_identity':'声明身份可对齐（非市场真实性认证）','review_required':'口径/时间待核，不可直接比较'}.get(r.get('comparability_status'),'尚未批准可比'),'missing_labels':[MISSING_LABELS.get(k,k) for k in r.get('comparability_missing',[])],'numeric':{'kind':shape,'value':r.get('value'),'lower':lo,'upper':hi,'unit':r.get('unit'),'boundary_literal':r.get('threshold_literal') or r.get('bound_literal'),'value_literal':r.get('value_literal'),'operator_literal':r.get('bound_operator')}}
