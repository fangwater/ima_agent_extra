"""Deterministic bounded physical-page batches and collision-free merging."""
import copy
import hashlib
import json
from .paths import read_json, write_json, relative

def plan_chunks(prepared, max_pages=8, max_text_chars=65000):
    if not 1 <= max_pages <= 8 or max_text_chars < 1000:
        raise ValueError('Invalid chunk budget')
    if prepared.get('chunk'):
        if len(prepared['pages'])>max_pages:raise ValueError('Existing chunk exceeds page budget')
        return [prepared]
    batches=[]; current=[]; size=0
    for page in prepared['pages']:
        n=len(json.dumps({k:page.get(k) for k in ('page_number','text','blocks','ocr','regions','tables')},ensure_ascii=False))
        if n>max_text_chars:
            raise ValueError('Single physical page exceeds context budget; increase budget or region-split explicitly')
        if current and (len(current)>=max_pages or size+n>max_text_chars):
            batches.append(current);current=[];size=0
        current.append(page);size+=n
    if current:batches.append(current)
    result=[]
    for i,pages in enumerate(batches):
        doc=copy.deepcopy(prepared);doc['pages']=copy.deepcopy(pages)
        doc['chunk']={'id':f'chunk-{i+1:04d}','physical_page_numbers':[p['page_number'] for p in pages],
                      'source_page_count':prepared['page_count'],
                      'previous_page_tail':prepared['pages'][pages[0]['page_number']-2]['text'][-1200:] if pages[0]['page_number']>1 else '',
                      'next_page_head':prepared['pages'][pages[-1]['page_number']]['text'][:1200] if pages[-1]['page_number']<prepared['page_count'] else ''}
        result.append(doc)
    return result

def _map_refs(value,evidence,claims,charts):
    if isinstance(value,list):
        for child in value:_map_refs(child,evidence,claims,charts)
    elif isinstance(value,dict):
        for key,child in value.items():
            if key in ('source_content_snapshot','current_source_binding'):continue
            if key=='evidence_ids' or key.endswith('_evidence_ids'):value[key]=[evidence[x] for x in child]
            elif key=='claim_ids' or key.endswith('_claim_ids'):value[key]=[claims[x] for x in child]
            elif key=='chart_ids' or key.endswith('_chart_ids'):value[key]=[charts[x] for x in child]
            elif key=='claim_id' and child is not None:value[key]=claims[child]
            elif key=='chart_id' and child is not None:value[key]=charts[child]
            else:_map_refs(child,evidence,claims,charts)

def merge_chunks(prepared, analyses):
    merged=copy.deepcopy(analyses[0]);merged['page_coverage']=[];merged['evidence']=[];merged['claims']=[];merged['charts']=[]
    merged['summary']={'title':analyses[0]['summary'].get('title','Report'),'topics':[],'points':[],'risks':[],'open_items':[]}
    records=[];assets=[]
    for i,source in enumerate(analyses):
        a=copy.deepcopy(source);prefix=f'b{i+1:04d}_'
        em={e['id']:prefix+e['id'] for e in a['evidence']};cm={c['id']:prefix+c['id'] for c in a['claims']};hm={c['id']:prefix+c['id'] for c in a['charts']}
        for key in ('evidence','claims','charts'):
            for item in a[key]:
                item['id']=prefix+item['id']
                _map_refs(item,em,cm,hm)
        for key in ('points','risks'):
            for item in a['summary'].get(key,[]):
                item['evidence_ids']=[em[x] for x in item.get('evidence_ids',[])]
                item['claim_ids']=[cm[x] for x in item.get('claim_ids',[])]
        for key in ('page_coverage','evidence','claims','charts'):merged[key].extend(a[key])
        for key in ('topics','points','risks','open_items'):merged['summary'][key].extend(a['summary'].get(key,[]))
        r=copy.deepcopy(a['provenance']['reviewer_record']);_map_refs(r,em,cm,hm)
        records.append(r);assets.extend(a['provenance'].get('input_assets',[]))
    covered={p['page_number'] for p in merged['page_coverage']}
    for p in prepared['pages']:
        if p['page_number'] not in covered:merged['page_coverage'].append({'page_number':p['page_number'],'status':'not_reviewed','region_types':[],'open_items':['Chunk unavailable']})
    merged['page_coverage'].sort(key=lambda x:x['page_number']);merged['status']='partial'
    prov=merged['provenance'];prov['summary_support']={'status':'pending','mode':'merged_chunk_summaries'};prov['chunk_records']=[a['provenance'] for a in analyses];prov['input_assets']=assets
    prov['reviewer_record']={'status':'reviewed','summary_supported':False,'reviewer':prov['reviewer_model'],'reviewed_claim_ids':[x for r in records for x in r['reviewed_claim_ids']], 'notes':['Independent per-chunk review; whole-document synthesis separately recorded.'],'chunk_records':records,'claim_decisions':[d for r in records for d in r.get('claim_decisions',[])],'chart_identity_decisions':[d for r in records for d in r.get('chart_identity_decisions',[])]}
    prov['input_fingerprint']=hashlib.sha256(json.dumps(assets,sort_keys=True).encode()).hexdigest()
    return merged
