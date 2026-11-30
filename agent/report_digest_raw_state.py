"""A guarded raw qualitative-state carrier, never a normalized state or factor."""
import re

VERSION='report-digest-raw-state-v1'


def raw_state_carrier(claim,evidence,*,pdf_path=None):
    """Check structural eligibility only; independent semantic review is required.

    No fields/defaults are added and no state is translated into a direction.
    """
    def result(eligible,reason,state=None):return {'version':VERSION,'eligible':eligible,'reason':reason,'raw_state':state,'normalized_state':None,'semantic_single_state_verified':False,'independent_semantic_review_required':True,'comparability_granted':False,'direction_inferred':False}
    if claim.get('measure_type')!='qualitative_state' or claim.get('value') is not None:return result(False,'Only qualitative_state with null numeric value can use the raw state carrier')
    if claim.get('assertion_role') in {'monitoring','risk_factor'}:return result(False,'Monitoring/risk relationships are not market-state assertions')
    if not claim.get('subject_mention_ids'):return result(False,'Explicit same-document subject and metric references are required')
    unresolved=not claim.get('metric_mention_ids')
    if unresolved and claim.get('metric_category')!='unknown':return result(False,'Missing metric requires an explicit unresolved metric category, never an inferred metric')
    raw=claim.get('raw_value_text')
    if not isinstance(raw,str) or not raw.strip():return result(False,'No original state phrase')
    compact=lambda value:re.sub(r'\s+','',value)
    text=compact(raw)
    if len(text)>32 or re.search(r'[0-9%％，,。；;!?！？：:、]',text):return result(False,'Raw state must be a short nonnumeric single phrase, not a sentence, list or quantitative value')
    if re.search(r'因为|由于|因此|所以|导致|从而|使得|以致|如果|倘若|除非|对.+(?:形成|构成|有利|不利|支撑|抑制)',text):return result(False,'A full causal, purpose or conditional relationship is not a raw state phrase')
    if isinstance(evidence,list):evidence={item['id']:item for item in evidence}
    refs=claim.get('field_evidence',{}).get('raw_value_text',[]);scope=claim.get('evidence_ids',[])
    if not isinstance(refs,list) or not refs or len(refs)!=len(set(refs)) or any(ref not in evidence or ref not in scope for ref in refs):return result(False,'Raw state requires existing same-claim original field evidence')
    native_proof=None
    if not any(isinstance(evidence[ref].get('page_number'),int) and not isinstance(evidence[ref]['page_number'],bool) and evidence[ref]['page_number']>0 and text in compact(evidence[ref].get('quote','')) for ref in refs):
        if pdf_path is None:return result(False,'State phrase is absent from its original physical-page field evidence')
        try:
            from .report_digest import _native_mention_proof
            native_proof=_native_mention_proof(pdf_path,raw,[evidence[ref] for ref in refs])
        except ValueError:return result(False,'State phrase has no unique strict original native character proof')
    if unresolved:
        target=next((key for key in ['horizon','period_text'] if isinstance(claim.get(key),str) and claim[key].strip()),None)
        target_refs=claim.get('field_evidence',{}).get(target,[]) if target else [];subject_refs=claim.get('field_evidence',{}).get('subject_mention_ids',[])
        if not subject_refs or target and not target_refs or any(ref not in evidence or ref not in scope for ref in subject_refs+target_refs):return result(False,'Unresolved state archive needs same-claim subject and any declared period evidence')
        if target and not any(compact(claim[target]) in compact(evidence[ref].get('quote','')) for ref in target_refs):return result(False,'Unresolved state target period is absent from its bound source text')
        archived=result(True,'Raw original state archived with explicit unresolved metric; reviewer must verify the source truly does not specify a metric, never ignore an available metric',raw)
        archived.update(archive_mode='explicitly_unresolved_metric',unresolved_gaps=['metric_identity_unresolved'],metric_absence_requires_independent_review=True)
        if target is None and not any(claim.get(key) for key in ['asof','statistical_period_start','statistical_period_end','horizon_start','horizon_end']):
            archived['unresolved_gaps'].append('target_period_unspecified');archived['time_absence_requires_independent_review']=True
        if native_proof:archived['native_state_proof']=native_proof
        return archived
    supported=result(True,'Structurally supported unstandardized raw state; reviewer must still judge one state, exact meaning, object/metric/period and source support',raw)
    if native_proof:supported['native_state_proof']=native_proof
    return supported


RAW_STATE_PROMPT='''原短状态归档：measure_type=qualitative_state、value=null，raw_value_text只存原文短小单一状态，不存完整因果/条件/目的句。原文没有指标时metric_category=unknown、metric_mention_ids=[]；原文没有时间时对应时间字段保持null，不猜报告日/目标期，诊断保留metric_identity_unresolved/target_period_unspecified，仍不可比。主体与raw原词须有同claim原页证明；任何已声明时间须有其真实field_evidence。若短状态恰被原PDF换行拆开，可用两个精确原生引文片段及唯一相邻同栏字符几何proof证明，不能拼造连续quote。你须独立核对原页：原文明示的指标/时间被忽略仍须revise，unknown不是免审；raw为空或关系句仍不能覆盖。'''

NUMERIC_RANGE_PROMPT='''数值区间合同：value是单个decimal scalar字符串，不能存区间、不能取中点或只留一端。measure_type=range、value_relation=range且value=null时，raw_value_text保存两端完整原数值与范围原词/单位，并有同claim原页field_evidence.raw_value_text证明两端；这是当前合同认可的区间结构载体，完整且语义受原文支持时可映射raw_value_text，不因value=null或没有独立上下界字段本身而拒绝。不虚构本schema不存在的上下界字段。仍须独立核对两端、单位、对象、统计期/期限、range性质与证据；只有statement出现区间或缺一端/缺原文证据仍不足。此载体不等于数据真实或可比序列。'''


def numeric_range_carrier(claim,evidence):
    """Permit proven two-bound raw ranges; never invent scalar/endpoint fields."""
    def result(ok,reason,bounds=None):return {'version':'report-digest-raw-numeric-range-v1','eligible':ok,'reason':reason,'reported_bounds':bounds,'scalar_inferred':False,'independent_semantic_review_required':True,'comparability_granted':False}
    if claim.get('measure_type')!='range' or claim.get('value_relation')!='range' or claim.get('value') is not None:return result(False,'Numeric range carrier requires explicit range labels and a null decimal scalar')
    raw=claim.get('raw_value_text')
    if not isinstance(raw,str) or not raw.strip() or len(raw)>128:return result(False,'Numeric range needs a short original two-bound phrase')
    number=r'[+−-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?'
    match=re.fullmatch(r'\s*(?:约|大约)?\s*('+number+r')\s*[^\d+−–—~～至到-]*?(?:[-–—~～]|至|到)\s*('+number+r')[^\d\n，,、。；;：:!?！？（）()]*\s*',raw)
    if not match:return result(False,'Numeric range must retain two explicit ordered bounds, not one point or several measures')
    bounds=list(match.groups())
    if isinstance(evidence,list):evidence={e['id']:e for e in evidence}
    refs=claim.get('field_evidence',{}).get('raw_value_text',[]);scope=claim.get('evidence_ids',[])
    if not isinstance(refs,list) or not refs or len(refs)!=len(set(refs)) or any(ref not in evidence or ref not in scope for ref in refs):return result(False,'Numeric range needs existing same-claim original raw field proof')
    pages={evidence[ref].get('page_number') for ref in refs}
    if len(pages)!=1 or any(not isinstance(page,int) or isinstance(page,bool) or page<=0 for page in pages):return result(False,'Both range bounds need proof on the same original physical page')
    quotes=[re.sub(r'\s+','',evidence[ref].get('quote','')) for ref in refs]
    if not all(any(re.search(r'(?<![\d.])'+re.escape(bound)+r'(?![\d.])',quote) for quote in quotes) for bound in bounds):return result(False,'Both original numeric bound literals must occur in the bound field evidence')
    compact=lambda value:re.sub(r'\s+','',value).replace('％','%')
    between=raw[match.end(1):match.start(2)];separator=re.search(r'(?:[-–—~～]|至|到)\s*$',between)
    units=[compact(between[:separator.start()]) if separator else '',compact(raw[match.end(2):])]
    unit=claim.get('unit')
    if isinstance(unit,str) and unit.strip():
        unit=compact(unit);unit_refs=claim.get('field_evidence',{}).get('unit',[])
        if not unit_refs or any(ref not in evidence or ref not in scope for ref in unit_refs):return result(False,'A declared range unit needs same-claim original unit field proof')
        if not any(unit in compact(evidence[ref].get('quote','')) for ref in unit_refs):return result(False,'The declared range unit is absent from original unit proof')
        if any(text and text!=unit for text in units):return result(False,'Raw range cannot mix another metric or a unit different from its declared unit')
    for text in units:
        if text and not any(text in compact(quote) for quote in quotes):return result(False,'Original raw range unit wording must occur in bound field proof')
    return result(True,'Original raw interval is mechanically bound; reviewer must judge complete meaning, unit, object and period independently',bounds)
