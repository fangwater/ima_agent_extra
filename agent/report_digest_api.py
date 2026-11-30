"""Read-only, safe projection of PDF digests for data evidence and research views."""
from collections import Counter
import csv
import hashlib
import io
import json
import math
import re
from urllib.parse import parse_qs
from .report_catalog import text
from .report_digest_review_updates import load_review_updates
from .report_digest_measure import MEASURE_FIELDS,MEASURE_TYPES,COMPARISON_KINDS,measure_gaps,semantics_payload
from .report_digest_assertion_role import ASSERTION_ROLES,assertion_api_fields,assertion_semantics

KIND_LABELS={'observed':'观测数据','estimate':'估计数据','forecast':'预测','viewpoint':'作者观点','derived':'派生推断'}
ROLE_LABELS={'data_producer':'数据生产者','intermediary':'中介 / 汇总平台','cited_source':'被转引来源','report_publisher':'报告发布机构','subject':'研究对象','metric':'指标','region':'地区','exchange':'交易所','data_product':'图表 / 数据集候选','attributed_author':'归属作者','analyst':'分析师','researcher':'研究员','other':'其他提及'}
MEASURE_GAP_LABELS={'measure_semantics_not_annotated':'量类型和比较基期尚未标注（历史记录未回填）','measure_type_unknown':'量类型未明确','comparison_kind_unknown':'比较基期类别未明确','comparison_basis_text_missing':'比较基期原词缺失','measure_unit_unknown':'数值单位未明确','subject_identity_missing':'研究对象未登记','metric_identity_missing':'指标未登记','subject_identity_unresolved':'研究对象别名未确认','metric_identity_unresolved':'指标别名未确认'}
DIRECTION_LABELS={'up':'上升','down':'下降','stable':'持平','flat':'持平','mixed':'方向混合'}
PRICE_DIRECTION_LABELS={'up':'看涨','down':'看跌','flat':'持平','mixed':'多空并存'}
METRIC_LABELS={'price':'价格','inventory':'库存','supply':'供给','demand':'需求','production':'产量','operating_rate':'开工率','cost_profit':'成本与利润','policy':'政策','other':'其他','unknown':'类目未明确'}
SOURCE_ROLES={'data_producer','intermediary','cited_source','data_product'}
RELATION_TYPE_LABELS={'contribution':'贡献关系','support':'支撑关系','pressure':'压力关系','constraint':'约束关系','causal':'因果关系','background':'背景关系','unknown':'未明确'}
RELATION_MODALITY_LABELS={'asserted':'作者陈述','possible':'可能','conditional':'有条件','unknown':'未明确'}
RELATION_NOTICE='作者陈述的作用关系；支撑、压力或约束不自动代表价格涨跌预期、事件已发生或因子评分。'

def relation_semantics():
    return {'relation_types':[{'id':k,'label':v} for k,v in RELATION_TYPE_LABELS.items()],'modalities':[{'id':k,'label':v} for k,v in RELATION_MODALITY_LABELS.items()],'notice':RELATION_NOTICE}

def public_relation(claim,mentions,evidence):
    """Project only explicit relations; legacy omission and explicit null stay distinct."""
    if 'relation' not in claim:return {}
    raw=claim['relation']
    if raw is None:return {'relation':None}
    if not isinstance(raw,dict):return {}
    actors=[mentions[v] for v in raw.get('actor_mention_ids',[]) if v in mentions]
    targets=[mentions[v] for v in raw.get('target_mention_ids',[]) if v in mentions]
    relation={'actor_mention_ids':[v['id'] for v in actors],'target_mention_ids':[v['id'] for v in targets],'actors':actors,'targets':targets,'predicate_text':_safe(raw.get('predicate_text'),2000),'relation_type':raw.get('relation_type') if raw.get('relation_type') in RELATION_TYPE_LABELS else 'unknown','modality':raw.get('modality') if raw.get('modality') in RELATION_MODALITY_LABELS else 'unknown','modality_text':_safe(raw.get('modality_text'),2000),'qualifier_text':_safe(raw.get('qualifier_text'),2000),'field_evidence':{key:[evidence[v] for v in ids if v in evidence] for key,ids in raw.get('field_evidence',{}).items() if key in {'actor_mention_ids','target_mention_ids','predicate_text','relation_type','modality','modality_text','qualifier_text'} and isinstance(ids,list)}}
    relation['relation_type_label']=RELATION_TYPE_LABELS[relation['relation_type']]
    relation['modality_label']=RELATION_MODALITY_LABELS[relation['modality']]
    relation['notice']=RELATION_NOTICE
    return {'relation':relation}

def public_id(*parts):return hashlib.sha256('|'.join(str(v) for v in parts).encode()).hexdigest()[:32]

def parameters(query):
    raw=parse_qs(query,keep_blank_values=True);allowed={'panel','commodity','commodity_document_scope','metric_category','period','kind','source','entity','q','page','page_size','format'}
    if set(raw)-allowed or any(len(v)!=1 for v in raw.values()):raise ValueError('Unknown digest parameters')
    values={k:v[0].strip() for k,v in raw.items()}
    if any(len(v)>200 for v in values.values()):raise ValueError('Digest parameter too long')
    if values.get('panel') and values['panel'] not in {'data','views'}:raise ValueError('Unknown digest panel')
    if values.get('kind') and values['kind'] not in KIND_LABELS:raise ValueError('Unknown digest kind')
    for key in ('commodity','commodity_document_scope','source','entity'):
        if values.get(key) and values[key]!='__unmarked__' and not re.fullmatch('[a-f0-9]{32}',values[key]):raise ValueError('Unknown digest entity')
    for key,default,maximum in [('page',1,100000),('page_size',20,100)]:
        value=values.get(key,str(default))
        if not value.isdecimal() or not 1<=int(value)<=maximum:raise ValueError('Invalid digest pagination')
        values[key]=int(value)
    if values.get('format') and values['format'] not in {'json','csv'}:raise ValueError('Unsupported export format')
    return values

def _safe(value,limit=2000):return text(value,limit)

def report_title(connection,digest_id,sha,title):
    """Missing metadata may use only the basename of the exact admitted PDF."""
    if value:=_safe(title,1000):return value
    if not re.fullmatch('[a-f0-9]{64}',sha):return '来源报告'
    row=connection.execute("SELECT r.payload->>'pdf_path' AS pdf_path FROM ima_reports.analysis_digest_runs d JOIN ima_reports.analysis_runs r ON r.id=d.run_id WHERE d.id=%s AND d.pdf_sha256=%s AND r.sha256=%s AND r.payload->>'sha256'=%s",(digest_id,sha,sha,sha)).fetchone()
    path=row.get('pdf_path') if isinstance(row,dict) else None
    if not isinstance(path,str) or not path or path.startswith('/') or '\\' in path or '..' in path.split('/') or any(ord(c)<32 for c in path):return '来源报告'
    from .storage import project_path,digest_file
    try:
        original=project_path(path)
        if original.suffix.lower()!='.pdf' or digest_file(original)!=sha:return '来源报告'
    except (OSError,ValueError):return '来源报告'
    return '原文件名：'+_safe(original.name,1000)

def period_key(value):
    return re.sub(r'(?<=[\u4e00-\u9fff0-9])\s+(?=[\u4e00-\u9fff0-9])','',re.sub(r'\s+',' ',value).strip())

def _mention(value,digest_id):
    norm=value.get('normalization') or {};status=norm.get('status') if norm.get('status') in {'confirmed','unresolved','ambiguous'} else 'unresolved'
    canonical=_safe(norm.get('canonical_name'),200) if status=='confirmed' else None
    key=public_id('canonical',norm['entity_id']) if status=='confirmed' and norm.get('entity_id') else public_id('mention',digest_id,value['id'])
    return {'id':key,'literal':_safe(value.get('literal'),500),'kind':_safe(value.get('entity_kind'),50),'role':value.get('role') if value.get('role') in ROLE_LABELS else 'other','role_label':ROLE_LABELS.get(value.get('role'),'其他提及'),'canonical_name':canonical,'normalization_status':status,'normalization_reason':_safe(norm.get('reason'),1000)}

def _evidence(value,sha):
    page=value.get('page_number')
    if not isinstance(page,int) or isinstance(page,bool) or page<1:return None
    return {'physical_page':page,'quote':_safe(value.get('quote'),10000),'page_image_url':f'/api/reports/{sha}/pages/{page}/image','page_pdf_url':f'/api/reports/{sha}/pages/{page}/pdf','pdf_url':f'/api/reports/{sha}/pdf#page={page}'}

def public_semantic_review(summary,claim_id=None):
    """Only the core read wrapper's revalidated projection can grant checked state."""
    summary=summary if isinstance(summary,dict) else {}
    original=summary.get('status');passed=original=='passed' and summary.get('admission_allowed') is True
    status='passed' if passed else 'changes_required' if original in {'changes_required','rejected'} else 'invalid' if original=='invalid' else 'pending'
    label={'passed':'原文提取已核对','changes_required':'原文提取复核未通过','invalid':'复核绑定失效，待重核','pending':'待独立核对'}[status]
    actor=summary.get('reviewer') if passed and isinstance(summary.get('reviewer'),dict) else {}
    warnings=[]
    for issue in summary.get('warnings',[]) if passed else []:
        if not isinstance(issue,dict) or issue.get('claim_id') not in (None,claim_id):continue
        warnings.append({key:_safe(issue.get(key),2000) for key in ('field','code','reason')})
    return {'status':status,'label':label,'reviewer_name':_safe(actor.get('name'),100),'reviewed_at':_safe(actor.get('reviewed_at'),100),'warning_count':len(warnings),'warnings':warnings,'legacy_snapshot':original=='legacy_reviewed_snapshot','notice':'仅表示本条提取与原文的对应已经独立核对，不证明报告数据真实、口径可比、因子有效或全文完整。'}

def public_followup_update(update,sha):
    if not update:return None
    quotes=[]
    for item in update.get('context_quotes',[]):
        if (proof:=_evidence({'page_number':item.get('physical_page'),'quote':item.get('quote')},sha)):quotes.append(proof)
    return {'status':update['status'],'label':_safe(update.get('label'),200),'recorded_at':_safe(update.get('recorded_at'),100),'issues':[{key:_safe(issue.get(key),2000) for key in ('field','code','reason')} for issue in update.get('issues',[])],'context_quotes':quotes,'notice':'后续问题登记，不改原事实或原核对记录；上下文摘录用于复核，不是新增独立观测。'}

def effective_review(initial,update):
    if not update:return dict(initial)
    return {**initial,'status':update['status'],'label':update['label'],'reviewer_name':None,'reviewed_at':None,'review_origin':'registered_followup','notice':'本版后续审查存在未解决问题；原核对记录仅保留为历史，不能覆盖当前待核或待修订状态。'}

def dataset(connection):
    from .report_digest import DigestStore,current_digests,aggregate_entities,group_claims,factor_candidates,research_inputs
    from .report_digest_document_scope import document_commodity_scope
    current_total=connection.execute('SELECT count(DISTINCT pdf_sha256) AS n FROM ima_reports.analysis_digest_runs').fetchone()['n']
    versions=DigestStore(connection=connection).list_digests(limit=300)
    documents=current_digests(versions)
    claims=[];entities={};reports=[];seen=set();source_refs=[];evidence_by_digest={}
    for row in documents:
        if row['pdf_sha256'] in seen:continue
        seen.add(row['pdf_sha256'])
        payload=row['payload'];digest_id=str(row['digest_id']);sha=row['pdf_sha256'];report=row.get('report') or {}
        if not re.fullmatch('[a-f0-9]{64}',sha):continue
        report_id=public_id('report',sha)
        public_report={'id':report_id,'title':report_title(connection,digest_id,sha,report.get('title')),'publisher':_safe(report.get('publisher'),200),'report_date':_safe(report.get('date'),50),'page_count':report.get('page_count'),'pdf_url':f'/api/reports/{sha}/pdf','scope':_safe(payload.get('provenance',{}).get('scope'),2000),'needs_review':True,'coverage_status':'partial','exhaustive':False,'semantic_review':public_semantic_review(row.get('semantic_review'))}
        updates=load_review_updates(payload,page_count=report.get('page_count'))
        if updates['report']:
            initial=public_report['semantic_review']
            public_report['initial_semantic_review']=dict(initial)
            public_report['review_state']={key:updates['report'][key] for key in ('status','label','affected_claims','integrity_valid','notice')}
            public_report['semantic_review']=effective_review(initial,updates['report'])
        reports.append(public_report)
        mentions={v['id']:_mention(v,digest_id) for v in payload.get('mentions',[])}
        evidence={v['id']:e for v in payload.get('evidence',[]) if (e:=_evidence(v,sha))}
        evidence_by_digest[digest_id]=evidence
        report_commodities=document_commodity_scope(payload,mentions,evidence,public_report,sha)
        public_report['commodity_document_scope']=report_commodities
        def refs(ids):return [mentions[v] for v in ids if v in mentions]
        source_map={}
        source_fields={'data_producers':'producer_mention_ids','intermediaries':'intermediary_mention_ids','cited_sources':'cited_source_mention_ids','datasets':'dataset_mention_ids'}
        for source in payload.get('sources',[]):
            projected={key:refs(source.get(field,[])) for key,field in source_fields.items()}
            projected.update(dataset_label=_safe(source.get('dataset_label'),500),evidence=[evidence[v] for v in source.get('evidence_ids',[]) if v in evidence])
            source_map[source['id']]=projected
        for mention in mentions.values():
            key=mention['id'];entry=entities.setdefault(key,{**mention,'original_names':[],'roles':[],'reports':[],'claim_ids':[],'citations':[],'source_refs':[]})
            original=next(v for v in payload['mentions'] if v['id'] in mentions and mentions[v['id']] is mention)
            entry['citations'].append({'literal':mention['literal'],'role':mention['role'],'role_label':mention['role_label'],'report':public_report,'evidence':[evidence[v] for v in original.get('evidence_ids',[]) if v in evidence]})
            if mention['literal'] not in entry['original_names']:entry['original_names'].append(mention['literal'])
            if mention['role'] not in entry['roles']:entry['roles'].append(mention['role'])
            if public_report['id'] not in [r['id'] for r in entry['reports']]:entry['reports'].append(public_report)
        for sid,source in source_map.items():
            entry={'id':public_id('source_ref',digest_id,sid),'report':public_report,'dataset_label_status':'report_chart_or_dataset_candidate','notice':'报告图名或数据集候选，不代表供应商确认的正式产品；未数字化图表不转为数值观测。',**source}
            source_refs.append(entry)
            for mid in {m['id'] for field in source_fields for m in source[field]}:
                if mid in entities:entities[mid]['source_refs'].append(entry)
        for claim in payload.get('claims',[]):
            kind=claim.get('kind')
            if kind not in KIND_LABELS:continue
            ident=public_id('claim',digest_id,claim['id']);subjects=refs(claim.get('subject_mention_ids',[]));metrics=refs(claim.get('metric_mention_ids',[]));authors=refs(claim.get('attribution_mention_ids',[]));sources=[source_map[v] for v in claim.get('source_ids',[]) if v in source_map]
            source_mentions=[m for s in sources for field in source_fields for m in s[field]]
            related={m['id'] for m in subjects+metrics+authors+source_mentions}
            for key in related:
                if key in entities and ident not in entities[key]['claim_ids']:entities[key]['claim_ids'].append(ident)
            # Unknown fields stay unknown. These are never inferred from a report date or title.
            optional={k:claim.get(k) for k in ('value','unit','asof','horizon','condition','valuation','price_level','valuation_benchmark','metric_category','period_text','statistical_period_start','statistical_period_end','horizon_start','horizon_end','scope_text','grade_text','method_text','raw_value_text','value_relation','attribution_kind','price_direction','price_level')}
            optional={k:_safe(str(v),1000) if v is not None else None for k,v in optional.items()}
            optional['period']=optional['period_text']
            optional['publication_date']=_safe(payload.get('report_publish_time'),100)
            optional['known_at']=_safe(row.get('known_at'),100)
            optional['comparability_status']='not_promoted'
            gap=[]
            if not subjects:gap.append('研究对象未登记')
            if not metrics:gap.append('指标未登记')
            if any(m['normalization_status']!='confirmed' for m in subjects+metrics):gap.append('对象或指标别名未确认')
            if not sources:gap.append('原文数据源未登记')
            if not claim.get('asof') and not claim.get('horizon') and not claim.get('period_text'):gap.append('统计期 / 预期期限未明确')
            if not optional['known_at']:gap.append('可用时间未确认')
            value={'id':ident,'kind':kind,'kind_label':KIND_LABELS[kind],'panel':'data' if kind in {'observed','estimate'} else 'views','statement':_safe(claim.get('statement'),5000),'subjects':subjects,'metrics':metrics,'authors':authors,'sources':sources,'direction':claim.get('direction') if claim.get('direction') in DIRECTION_LABELS else None,'direction_label':DIRECTION_LABELS.get(claim.get('direction')),'price_direction_label':(PRICE_DIRECTION_LABELS if kind=='forecast' else DIRECTION_LABELS).get(claim.get('price_direction')),'report':public_report,'evidence':[evidence[v] for v in claim.get('evidence_ids',[]) if v in evidence],'needs_review':True,'semantic_review':public_semantic_review(row.get('semantic_review'),claim['id']),'semantic_review_required':public_semantic_review(row.get('semantic_review'),claim['id'])['status']!='passed','normalization_gaps':gap,'entity_ids':sorted(related),'source_entity_ids':sorted({m['id'] for m in source_mentions}),'commodity_ids':sorted({m['id'] for m in subjects if m['kind']=='commodity'}),**optional}
            value.update(public_relation(claim,mentions,evidence))
            value['document_commodity_scope']=report_commodities
            value['document_commodity_ids']=[item['commodity_id'] for item in report_commodities]
            initial=dict(value['semantic_review'])
            update=public_followup_update(updates['claims'].get(claim['id']),sha)
            if updates['report']:
                value['initial_semantic_review']=initial
                value['review_history']=[{'status':initial['status'],'label':'原核对记录（历史）','reviewed_at':initial.get('reviewed_at')},*[{key:_safe(event.get(key),2000) if key=='notice' else event.get(key) for key in ('status','recorded_at','affected_claims','notice')} for event in updates['events']]]
                if update:
                    value['followup_review']=update
                    value['semantic_review']=effective_review(initial,update)
                elif initial['status']=='passed':
                    value['semantic_review']={**initial,'label':'原核对记录保留','followup_status':'not_flagged_by_this_review','notice':'本次后续审查未对本条提出问题，不表示新增全面核对认可；报告仍有其他未解决问题。'}
                value['semantic_review_required']=value['semantic_review']['status']!='passed'
            for field in MEASURE_FIELDS:
                if field not in claim:continue
                raw_value=claim[field]
                if field=='measure_type' and (raw_value is None or isinstance(raw_value,str) and raw_value in MEASURE_TYPES):value[field]=raw_value
                elif field=='comparison_kind' and (raw_value is None or isinstance(raw_value,str) and raw_value in COMPARISON_KINDS):value[field]=raw_value
                elif field=='comparison_basis_text':value[field]=_safe(raw_value,2000)
            assertion=assertion_api_fields(claim)
            role=assertion.get('assertion_role')
            if assertion and (role is None or isinstance(role,str) and role in ASSERTION_ROLES):
                value.update(assertion)
                value['assertion_role_label']={'monitoring':'关注事项','risk_factor':'风险因素'}.get(role,'未明确')
                value['assertion_role_notice']=assertion_semantics()['notice']
            value['measure_gaps']=measure_gaps(claim,{m['id']:m for m in payload.get('mentions',[])})
            value['measure_gap_labels']=[MEASURE_GAP_LABELS.get(g,g) for g in value['measure_gaps']]
            value['comparability_status']=value['comparability_status'] or 'not_assessed'
            claims.append(value)
    for aggregate in aggregate_entities(documents):
        citation=aggregate['citations'][0]
        key=public_id('canonical',aggregate['entity_id']) if aggregate['entity_id'] else public_id('mention',citation['digest_id'],citation['mention_id'])
        if key in entities:
            entities[key].update({k:aggregate[k] for k in ('ref_count','mention_count','claim_ref_count','source_citation_count','role_counts','known_source_count','identified_cited_source_count','independent_source_count')})
    by_claim={c['id']:c for c in claims};groups=[]
    for group in group_claims(documents):
        ids=[public_id('claim',v['digest_id'],v['claim_id']) for v in group['citations']]
        public_group={'id':public_id('group',group['group_id']),'ref_count':group['report_ref_count'],'claim_ref_count':group['claim_ref_count'],**{key:group[key] for key in ('known_source_count','identified_original_source_count','identified_cited_source_count','independent_source_count','potential_duplicate','potential_related','deduplication_status','comparable')},'notice':'同源转引仅是报告引用，不是新增独立观测或独立观点；统计口径未批准合并。','claim_ids':ids}
        groups.append(public_group)
        for ident in ids:
            if ident in by_claim:by_claim[ident]['reference_group']=public_group
    candidates=[]
    for candidate in factor_candidates(documents):
        ident=public_id('claim',candidate['digest_id'],candidate['claim_id'])
        if ident in by_claim:candidates.append({**by_claim[ident],'direction_code':candidate['direction_code'],'factor_candidate_status':candidate['status'],'backtest_ready':False,'factor_notice':'仅原文明示且有明确归属的价格方向编码；不是因子分数或收益信号。'})
    inputs=[]
    for raw_input in research_inputs(documents):
        ident=public_id('claim',raw_input['digest_id'],raw_input['claim_id'])
        if ident in by_claim:
            by_claim[ident].update({k:raw_input[k] for k in ('input_type','numeric_precision','comparison_eligibility')})
            safe_evidence=evidence_by_digest[raw_input['digest_id']]
            inputs.append({**by_claim[ident],**{k:raw_input[k] for k in ('input_type','numeric_precision','comparison_eligibility','backtest_ready','status','source_citation_count')},'field_evidence':{field:[safe_evidence[eid] for eid in eids if eid in safe_evidence] for field,eids in raw_input['field_evidence'].items()}})
    source_entities=[v for v in entities.values() if set(v['roles'])&SOURCE_ROLES]
    facets={'commodities':[{'id':v['id'],'label':v['canonical_name'] or v['literal']} for v in entities.values() if v['kind']=='commodity'], 'metric_categories':[{'id':k,'label':METRIC_LABELS.get(k,k)} for k in sorted({c['metric_category'] for c in claims if c['metric_category'] and c['metric_category']!='unknown'})],'periods':sorted({period_key(v) for c in claims for v in (c['period'],c['asof'],c['horizon']) if v}),'kinds':[{'id':k,'label':v} for k,v in KIND_LABELS.items()],'sources':[{'id':v['id'],'label':v['canonical_name'] or v['literal'],'normalization_status':v['normalization_status'],'report_count':v.get('ref_count',len(v['reports'])),'role_counts':v.get('role_counts',{})} for v in source_entities], 'entities':[{'id':v['id'],'label':v['canonical_name'] or v['literal'],'normalization_status':v['normalization_status'],'report_count':v.get('ref_count',len(v['reports'])),'role_counts':v.get('role_counts',{})} for v in entities.values()]}
    report_commodity_facets={}
    for report in reports:
        for item in report['commodity_document_scope']:
            facet=report_commodity_facets.setdefault(item['commodity_id'],{'id':item['commodity_id'],'label':item['label'],'normalization_status':item['normalization_status'],'report_count':0})
            facet['report_count']+=1
    facets['report_commodities']=list(report_commodity_facets.values())
    return {'claims':claims,'entities':entities,'source_entities':source_entities,'reports':reports,'facets':facets,'groups':groups,'factor_candidates':candidates,'research_inputs':inputs,'source_refs':source_refs,'limited':len(documents)<current_total,'current_total':current_total,'counts_complete':len(documents)==current_total,'count_scope':'current structured PDF digests only; unprocessed/downloaded catalog reports excluded','summary':{'reports':len(reports),'claims':len(claims),'semantic_review_checked':sum(c['semantic_review']['status']=='passed' for c in claims),'semantic_review_pending':sum(c['semantic_review']['status']!='passed' for c in claims),'semantic_review_pending_only':sum(c['semantic_review']['status'] not in {'passed','changes_required'} for c in claims),'followup_changes_required':sum(c.get('followup_review',{}).get('status')=='changes_required' for c in claims),'reports_with_followup_issues':sum(bool(r.get('review_state')) for r in reports),'direction_candidates':len(candidates),'data':sum(c['panel']=='data' for c in claims),'views':sum(c['panel']=='views' for c in claims),'identified_cited_sources':sum(v['normalization_status']=='confirmed' and 'cited_source' in v['roles'] for v in source_entities),'identified_original_sources':sum(v['normalization_status']=='confirmed' and 'data_producer' in v['roles'] for v in source_entities),'independent_original_source_count':None}}

def filtered(data,values):
    def matches(c):
        for key in ('panel','kind','metric_category'):
            if values.get(key) and (c[key] not in (None,'unknown') if values[key]=='__unmarked__' else c[key]!=values[key]):return False
        if values.get('period'):
            if values['period']=='__unmarked__':
                if any(c[k] for k in ('period','asof','horizon')):return False
            elif values['period'] not in {period_key(v) for v in (c['period'],c['asof'],c['horizon']) if v}:return False
        for key,column in [('commodity','commodity_ids'),('source','source_entity_ids'),('entity','entity_ids')]:
            if values.get(key) and ((bool(c[column])) if values[key]=='__unmarked__' else values[key] not in c[column]):return False
        if values.get('commodity_document_scope') and values['commodity_document_scope'] not in c.get('document_commodity_ids',[]):return False
        if values.get('q'):
            searchable=json.dumps({k:c[k] for k in ('statement','subjects','metrics','sources','evidence','relation') if k in c},ensure_ascii=False).casefold()
            if values['q'].casefold() not in searchable:return False
        return True
    from .report_digest_document_scope import scope_match
    return [{**c,'match_basis':scope_match(c,values['commodity_document_scope'])} if values.get('commodity_document_scope') else c for c in data['claims'] if matches(c)]

def response(path,query,connection):
    values=parameters(query);data=dataset(connection)
    if path=='/api/digests/bootstrap':
        if query:raise ValueError('Bootstrap accepts no parameters')
        return {'summary':data['summary'],'facets':data['facets'],'measure_semantics':semantics_payload(),'assertion_semantics':assertion_semantics(),'relation_semantics':relation_semantics(),'limited':data['limited'],'current_total':data['current_total'],'counts_complete':data['counts_complete'],'count_scope':data['count_scope'],'notice':'PDF页证据候选，仍待复核；来源引用数不等于独立观测数。'}
    if path in {'/api/digests/entities','/api/digests/sources','/api/digests/groups','/api/digests/source-refs'}:
        if path.endswith('/source-refs'):
            items=data['source_refs']
            if values.get('source') or values.get('entity'):
                target=values.get('source') or values['entity'];items=[s for s in items if any(m['id']==target for field in ('data_producers','intermediaries','cited_sources','datasets') for m in s[field])]
            return {'items':items,'total':len(items),'counts_complete':data['counts_complete'],'count_scope':data['count_scope']}
        if path.endswith('/groups'):return {'items':data['groups'],'total':len(data['groups']),'current_total':data['current_total'],'counts_complete':data['counts_complete'],'count_scope':data['count_scope'],'notice':'仅候选关联，不合并观测或认作独立共识。'}
        items=list(data['entities'].values()) if path.endswith('entities') else data['source_entities']
        if values.get('entity') or values.get('source'):items=[v for v in items if v['id']==values.get('entity',values.get('source'))]
        return {'items':items,'total':len(items),'current_total':data['current_total'],'counts_complete':data['counts_complete'],'count_scope':data['count_scope'],'same_source_notice':'同一数据源被多份报告引用属于同源转引，报告数量不等于独立数据来源或独立观测数量。'}
    if path not in {'/api/digests/claims','/api/digests/factors','/api/digests/inputs'}:return None
    selected=filtered(data,values)
    from .report_digest_document_scope import query_scope
    scope=query_scope(values);selection={c['id']:c for c in selected}
    def selected_exports(rows):
        return [{**c,**({'match_basis':selection[c['id']]['match_basis'],'query_scope':scope} if scope else {})} for c in rows if c['id'] in selection]
    if path.endswith('/inputs'):return {'input_type':'unscored_research_inputs','claims':selected_exports(data['research_inputs']),'query_scope':scope,'counts_complete':data['counts_complete'],'count_scope':data['count_scope'],'backtest_ready':False,'notice':'数据、估计、数值预测、区间与判断状态分开保留；不是alpha，不补零，不自动合并序列。'}
    if path.endswith('/factors'):return {'candidate_type':'explicit_attributed_forecast_price_direction','temporal_policy':'仅forecast自动选入前瞻方向候选；viewpoint缺少已核对的显式时间角色，仍保留查询与导出，不推断其均为历史。','counts_complete':data['counts_complete'],'count_scope':data['count_scope'],'claims':selected_exports(data['factor_candidates']),'query_scope':scope,'known_at_policy':'未知可用时间为null；不得用报告日期替代known_at，也不得据此直接回测。','comparability_policy':'不同指标、时期、单位、口径分别保留；同源转引不累计为独立观测。'}
    start=(values['page']-1)*values['page_size'];context=[]
    for key in ('entity','source'):
        if values.get(key) in data['entities']:
            e=data['entities'][values[key]];context.append({k:e[k] for k in ('literal','canonical_name','normalization_status','normalization_reason','original_names','roles','reports','ref_count','mention_count','claim_ref_count','source_citation_count','role_counts','independent_source_count','citations','source_refs')})
    return {'items':selected[start:start+values['page_size']],'query_scope':scope,'total':len(selected),'page':values['page'],'page_size':values['page_size'],'total_pages':math.ceil(len(selected)/values['page_size']),'trace_context':context,'current_total':data['current_total'],'counts_complete':data['counts_complete'],'count_scope':data['count_scope']}

def factor_csv(payload):
    output=io.StringIO();fields=['id','relation','match_basis','query_scope','assertion_role','assertion_role_label','assertion_role_notice','kind','statement','input_type','numeric_precision','comparison_eligibility','semantic_review','semantic_review_required','initial_semantic_review','followup_review','review_history','direction_code','factor_candidate_status','backtest_ready','subjects','metrics','metric_category','value','unit','direction','valuation','price_level','valuation_benchmark','period','statistical_period_start','statistical_period_end','asof','horizon','horizon_start','horizon_end','condition','scope_text','grade_text','method_text','raw_value_text','value_relation','measure_type','comparison_kind','comparison_basis_text','measure_gaps','attribution_kind','authors','sources','publication_date','known_at','comparability_status','normalization_gaps','report_title','report_date','source_citation_count','reference_group','field_evidence','evidence']
    writer=csv.DictWriter(output,fieldnames=fields);writer.writeheader()
    for claim in payload['claims']:
        row={key:claim.get(key) for key in fields};row.update(report_title=claim['report']['title'],report_date=claim['report']['report_date'])
        for key,value in row.items():
            if isinstance(value,(dict,list)):row[key]=json.dumps(value,ensure_ascii=False,separators=(',',':'))
            elif isinstance(value,str) and key not in {'value'} and value.startswith(('=','+','-','@')):row[key]="'"+value
        writer.writerow(row)
    return output.getvalue().encode('utf-8-sig')

def allowed_source(connection,sha):
    """Only a committed, validated digest admits a new source to existing page routes."""
    if not connection.execute("SELECT to_regclass('ima_reports.analysis_digest_runs') AS name").fetchone()['name']:return None
    row=connection.execute('''SELECT r.payload FROM ima_reports.analysis_digest_runs d JOIN ima_reports.analysis_runs r ON r.id=d.run_id WHERE d.pdf_sha256=%s ORDER BY d.created_at DESC,d.id LIMIT 1''',(sha,)).fetchone()
    if not row:return None
    document=row['payload'];meta=document.get('metadata',{});reports=document.get('reports') or []
    title=meta.get('title') or (reports[0].get('title') if reports else None)
    return {'sha256':sha,'pdf_path':document['pdf_path'],'page_count':document['page_count'],'titles':[title or '来源报告'],'report_publisher':meta.get('institution'),'report_date':meta.get('report_date')}
