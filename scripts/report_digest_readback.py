"""Strict pagination for read-only digest acceptance, independent of page size."""
from urllib.parse import parse_qsl, urlencode

def all_claims(fetch_json,query='',*,page_size=100):
    """Return one complete snapshot or fail visibly on duplicates/drift/truncation.

    fetch_json receives a relative API path. A concurrently changing collection
    is rejected rather than silently accepted as a full readback.
    """
    if not isinstance(page_size,int) or isinstance(page_size,bool) or not 1<=page_size<=100:
        raise ValueError('Readback page size must be 1..100')
    pairs=parse_qsl(query,keep_blank_values=True)
    if any(key in {'page','page_size'} for key,_ in pairs):
        raise ValueError('Pagination is controlled by the full-readback helper')
    first=None;items=[];seen=set();pages=[];page=1
    while True:
        path='/api/digests/claims?'+urlencode(pairs+[('page_size',str(page_size)),('page',str(page))])
        result=fetch_json(path)
        total=result.get('total');total_pages=result.get('total_pages')
        if not isinstance(total,int) or isinstance(total,bool) or total<0 or total_pages!=(total+page_size-1)//page_size:
            raise ValueError('Inconsistent pagination total')
        if result.get('page')!=page or result.get('page_size')!=page_size:
            raise ValueError('Server pagination differs from request')
        if first is None:first=result
        elif any(result.get(key)!=first.get(key) for key in ['total','total_pages','current_total','counts_complete','count_scope','query_scope']):
            raise ValueError('Digest collection changed during full readback')
        batch=result.get('items');expected=min(page_size,max(0,total-len(items)))
        if not isinstance(batch,list) or len(batch)!=expected:
            raise ValueError('Incomplete digest page')
        for claim in batch:
            ident=claim.get('id')
            if not isinstance(ident,str) or ident in seen:
                raise ValueError('Duplicate or invalid claim identity across pages')
            seen.add(ident);items.append(claim)
        pages.append({'page':page,'count':len(batch)})
        if len(items)==total:break
        page+=1
    return {**first,'items':items,'readback_pages':pages,'all_pages_read':True}
