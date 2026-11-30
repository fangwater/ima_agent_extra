"""Versioned explicit entities. Aliases find candidates, never merge series."""
import hashlib
import json
import uuid
from .storage import AnalysisStore, ROOT, NAMESPACE, canonical, project_path

class TaxonomyStore(AnalysisStore):
    def install(self, path='config/taxonomy/v1.json'):
        from psycopg.types.json import Jsonb
        payload=json.loads(project_path(path).read_text())
        with self.session() as con:
            con.execute('INSERT INTO ima_reports.analysis_taxonomy_versions(version,payload) VALUES(%s,%s) ON CONFLICT DO NOTHING',(payload['version'],Jsonb(payload)))
            actual=con.execute('SELECT payload FROM ima_reports.analysis_taxonomy_versions WHERE version=%s',(payload['version'],)).fetchone()['payload']
            if actual != payload: raise ValueError('Vocabulary version immutable; increment version')
        return payload['version']
    def resolve(self, literal, kind='commodity', *, context=None, version='1', persist=True):
        from psycopg.types.json import Jsonb
        with self.session() as con:
            row=con.execute('SELECT payload FROM ima_reports.analysis_taxonomy_versions WHERE version=%s',(version,)).fetchone()
            if not row: raise ValueError('Unknown vocabulary version')
            p=row['payload']; context=context or {}
            def valid_alias(a):
                at=context.get('as_of_date')
                if (a.get('effective_from') or a.get('effective_to')) and not at: return False
                return (not a.get('effective_from') or at>=a['effective_from']) and (not a.get('effective_to') or at<=a['effective_to'])
            matches=[e['id'] for e in p['entities'] if e['kind']==kind and literal in [e['name'],e['id']]]
            matches += [a['entity_id'] for a in p['aliases'] if a['literal']==literal and a['kind']==kind and valid_alias(a) and all(context.get(k)==v for k,v in a.get('context',{}).items())]
            control_key={'unit':'units','frequency':'frequencies','metric':'metrics','scope':'scopes'}.get(kind)
            if control_key and literal in p['controlled'].get(control_key,[]): matches.append(literal)
            matches=sorted(set(matches))
            result={'literal':literal,'kind':kind,'version':version,'matches':matches,'status':'resolved' if len(matches)==1 else 'review_required'}
            if persist and len(matches)!=1:
                cid=uuid.uuid5(NAMESPACE,canonical(result)+canonical(context))
                con.execute('INSERT INTO ima_reports.analysis_entity_candidates(id,kind,literal,context,candidates) VALUES(%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING',(cid,kind,literal,Jsonb(context),Jsonb(matches)))
                result['candidate_id']=str(cid)
        return result
    def search(self, query, limit=30):
        from psycopg.rows import dict_row
        if not isinstance(limit,int) or not 1<=limit<=100: raise ValueError('limit 1..100')
        with self.session() as con, con.cursor(row_factory=dict_row) as cur:
            cur.execute("SELECT run_id,page_number,left(text_body,1200) AS excerpt FROM ima_reports.analysis_pages WHERE to_tsvector('simple',text_body) @@ plainto_tsquery('simple',%s) OR text_body ILIKE %s ORDER BY run_id,page_number LIMIT %s",(query,'%'+query+'%',limit))
            return json.loads(canonical(cur.fetchall()))

def main(argv=None):
    import argparse
    p=argparse.ArgumentParser(); sub=p.add_subparsers(dest='command',required=True)
    i=sub.add_parser('install'); i.add_argument('--path',default='config/taxonomy/v1.json')
    r=sub.add_parser('resolve'); r.add_argument('literal'); r.add_argument('--kind',default='commodity'); r.add_argument('--context',default='{}'); r.add_argument('--version',default='1')
    s=sub.add_parser('search'); s.add_argument('query'); s.add_argument('--limit',type=int,default=30)
    a=p.parse_args(argv); store=TaxonomyStore()
    result=store.install(a.path) if a.command=='install' else store.resolve(a.literal,a.kind,context=json.loads(a.context),version=a.version) if a.command=='resolve' else store.search(a.query,a.limit)
    print(json.dumps(result,ensure_ascii=False,default=str))
if __name__=='__main__': main()

def convert_unit(value, from_unit, to_unit):
    """Only exact mass scaling; no guessed FX, density or bushel conversion."""
    from .fundamentals import decimal_value
    from decimal import Decimal
    factors={('万吨','吨'):Decimal('10000'),('吨','万吨'):Decimal('0.0001')}
    factor=Decimal(1) if from_unit==to_unit else factors.get((from_unit,to_unit))
    if factor is None: raise ValueError('No sourced deterministic conversion for these units')
    return {'value':str(decimal_value(value)*factor),'raw_value':str(value),'raw_unit':from_unit,'unit':to_unit,'conversion':{'factor':str(factor),'version':'mass-decimal-v1','source':'SI decimal mass scaling'}}
