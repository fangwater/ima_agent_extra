"""Lossless normalization of conservative out-of-batch not-read registrations."""
def normalize_chunk_coverage(prepared, analysis):
    if not prepared.get('chunk'):return analysis
    expected={p['page_number'] for p in prepared['pages']}
    extra=[p for p in analysis.get('page_coverage',[]) if p.get('page_number') not in expected]
    if not extra:return analysis
    outside={p.get('page_number') for p in extra}
    if any(p.get('status')!='not_reviewed' for p in extra):
        raise ValueError('Cannot normalize out-of-batch reviewed page coverage')
    if any(x.get('page_number') in outside for key in ('evidence','charts') for x in analysis.get(key,[])):
        raise ValueError('Cannot normalize out-of-batch evidence or charts')
    selected=[p for p in analysis['page_coverage'] if p.get('page_number') in expected]
    if len(selected)!=len(expected) or {p['page_number'] for p in selected}!=expected:
        raise ValueError('In-batch page coverage is incomplete')
    analysis['page_coverage']=selected
    analysis.setdefault('provenance',{}).setdefault('deterministic_repairs',[]).append({
        'method':'defer_out_of_batch_not_reviewed_v1','deferred_page_coverage':extra,
        'notice':'Preserved conservative not-read records outside current batch; no evidence, claims or images modified.'})
    return analysis
