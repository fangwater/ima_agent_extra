"""Query projections: reference counts, semantic groups and numeric disagreements."""
from collections import defaultdict
from decimal import Decimal,InvalidOperation
import re

from .paths import ROOT,local_path,read_json,write_json
from .luna_digest_initial import _hash
from .luna_digest_auto_index import build

VERSION='luna-digest-index-views-v1'


def summarize(index):
    facts={f['id']:f for f in index['facts']};parent={k:k for k in facts}
    def root(k):
        while parent[k]!=k:k=parent[k]
        return k
    for left,right in index.get('semantic_equivalence_edges',[]):
        if left not in parent or right not in parent:raise ValueError('Unknown semantic group member')
        a,b=root(left),root(right);parent[max(a,b)]=min(a,b)
    groups=defaultdict(list)
    for key in facts:groups[root(key)].append(facts[key])
    clusters=[]
    for members in groups.values():
        references={(r['pdf_sha256'],r['claim_id']) for f in members for r in f['references']}
        clusters.append({'id':'fact-group-'+_hash(sorted(f['id'] for f in members)),
            'members':sorted(f['id'] for f in members),'ref_count':len(references),
            'document_ref_count':len({pdf for pdf,claim in references}),
            'independent_original_source_count':None,
            'grouping':'separate_context_semantic_decision' if len(members)>1 else 'exact_research_and_evidence_identity'})
    comparison=defaultdict(list)
    for fact in facts.values():
        identity=fact['identity']
        if identity.get('value') is None or not identity.get('unit'):continue
        try:value=Decimal(identity['value'])
        except (InvalidOperation,ValueError):continue
        if not value.is_finite():continue
        dims={k:v for k,v in identity.items() if k not in {'statement','value','raw_value_text','native_proofs','direction','price_direction'}}
        asof=identity.get('asof');start=identity.get('statistical_period_start');end=identity.get('statistical_period_end')
        iso=lambda s:isinstance(s,str) and re.fullmatch(r'\d{4}-\d{2}-\d{2}',s) is not None
        cross_document=bool(iso(asof) or iso(start) and iso(end))
        if cross_document:dims.pop('pdf_sha256',None)
        comparison[_hash(dims)].append({'fact_id':fact['id'],'value':str(value.normalize()),
            'raw_value_text':identity.get('raw_value_text'),'references':fact['references'],
            'cross_document_period_explicit':cross_document})
    disagreements=[{'id':'comparison-'+key,'kind':'candidate_numeric_disagreement','claims':rows,
        'automatic_correction':False,'comparability_granted':False,
        'notice':'Preserve all source claims. Different values are not proof that either report is wrong.'}
        for key,rows in comparison.items() if len({r['value'] for r in rows})>1]
    return {'version':VERSION,'fact_groups':clusters,'numeric_disagreements':disagreements,
        'source_profiles':index['sources'],'entities':index['entities'],
        'unresolved_semantic_questions':index.get('unresolved_questions',index['semantic_questions']),
        'series_comparability_granted':False,'model_calls':0}


def publish(job):
    job=local_path(job,must_exist=False);state=read_json(job/'state.json');result=[]
    for doc in state['documents'].values():
        if doc.get('reference_index'):index=read_json(local_path(doc['reference_index']))
        else:index=build([read_json(local_path(w['projection']))['candidate'] for w in doc['windows'].values() if w.get('projection')])
        result.append({'pdf_sha256':doc['sha256'],'pdf_path':doc['path'],'publication_state':doc['state'],**summarize(index)})
    output=job/'reference-index-view.json';write_json(output,{'documents':result,'model_calls':0})
    return str(output.relative_to(ROOT))
