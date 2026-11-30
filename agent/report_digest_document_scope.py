"""Read-only report-level commodity evidence; never a claim-subject link."""
import re

NOTICE='按同一报告原页中的品种提及筛选该报告全部已结构化条目；仅表示报告关联，不证明每条主体是该品种或某个具体合约，不增加实体引用或独立来源计数。'

def _compact(value):return re.sub(r'\s+','',value or '')

def document_commodity_scope(payload,mentions,evidence,report,sha):
    """Use only explicit same-payload mentions and their own same-PDF quotations."""
    originals={e['id']:e for e in payload.get('evidence',[])};groups={}
    for mention in payload.get('mentions',[]):
        ident=mention.get('id');public=mentions.get(ident)
        if not public or public['kind']!='commodity':continue
        literal=_compact(mention.get('literal'))
        if not literal:continue
        proofs=[]
        for ref in mention.get('evidence_ids',[]):
            original=originals.get(ref);proof=evidence.get(ref)
            if not original or not proof or original.get('pdf_sha256',sha)!=sha:continue
            page=original.get('page_number')
            if not isinstance(page,int) or isinstance(page,bool) or not 1<=page<=(report.get('page_count') or 0):continue
            if literal not in _compact(original.get('quote')):continue
            proofs.append(proof)
        if not proofs:continue
        key=public['id'];entry=groups.setdefault(key,{'commodity_id':key,'label':public['canonical_name'] or public['literal'],'normalization_status':public['normalization_status'],'report_id':report['id'],'supporting_mentions':[]})
        entry['supporting_mentions'].append({'literal':public['literal'],'role':public['role'],'evidence':proofs})
    return list(groups.values())

def query_scope(values):
    ident=values.get('commodity_document_scope')
    return {'type':'document_commodity_mention','commodity_id':ident,'notice':NOTICE} if ident else None

def scope_match(claim,ident):
    basis=next((item for item in claim.get('document_commodity_scope',[]) if item['commodity_id']==ident),None)
    if not basis:return None
    return {'type':'document_commodity_mention',**basis,'direct_subject_match':ident in claim['commodity_ids'],'notice':NOTICE}
