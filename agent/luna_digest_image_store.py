"""Transactional image-evidence archives; cannot grant native digest admission."""
from copy import deepcopy
import uuid

from .paths import ROOT,local_path,read_json,sha256
from .storage import AnalysisStore
from .luna_digest_initial import _hash
from .luna_digest_image_facts import validate_proposals,bind_review

VERSION='luna-digest-image-store-v1'
NAMESPACE=uuid.UUID('74e693a1-aaea-40b7-a62e-d3b2d2692d92')


class ImageFactStore(AnalysisStore):
    def migrate(self):
        with self.session() as connection:
            connection.execute("SELECT pg_advisory_xact_lock(hashtext('ima_reports.image_fact.schema'))")
            connection.execute((ROOT/'db/image_fact_schema.sql').read_text())

    def ingest(self,catalog,reviewed,*,pdf_path,stage_path,dry_run=False):
        from .luna_digest_initial_recover import _audit
        pdf=local_path(pdf_path);image=local_path(catalog['image_path']);stage=local_path(stage_path,must_exist=False)
        if sha256(pdf)!=catalog['pdf_sha256'] or sha256(image)!=catalog['image_sha256']:raise ValueError('Image archive original bytes changed')
        raw=read_json(stage/'result.json')
        if (stage/'result.sha256').read_text().strip()!=sha256(stage/'result.json') or raw['status']!='returned':raise ValueError('Image archive requires an actual complete review stage')
        _audit(raw['meta'])
        request=read_json(stage/'request.json')
        for rel,h in request['inputs'].items():
            if sha256(local_path(rel))!=h:raise ValueError('Image review source/input changed')
        actual={str(p.relative_to(stage)):sha256(p) for p in stage.rglob('*') if p.is_file() and p.name not in {'result.json','result.sha256','.stage.lock'}}
        if actual!=raw['artifacts']:raise ValueError('Image review stage artifacts changed')
        proposals=[{k:v for k,v in r.items() if k not in {'id','status'}} for r in reviewed['candidates']]
        projected=validate_proposals(proposals,catalog)
        projected['pending']=deepcopy(reviewed['pending'])
        checked=bind_review(projected,raw['response'],execution_identity=reviewed['review']['execution_identity'])
        if checked!=reviewed:raise ValueError('Image archive does not reproduce the original reviewed payload')
        payload={'version':VERSION,'pdf_path':str(pdf.relative_to(ROOT)),'catalog':catalog,'reviewed':reviewed,
            'review_stage':str(stage.relative_to(ROOT)),'review_stage_sha256':sha256(stage/'result.json'),
            'native_digest_admission':False}
        fingerprint=_hash(payload);ident=uuid.uuid5(NAMESPACE,fingerprint)
        receipt={'id':str(ident),'candidate_count':len(reviewed['candidates']),
            'admission_allowed':reviewed['admission_allowed'],'native_digest_admission':False,
            'dry_run':bool(dry_run),'reused':False}
        if dry_run:return receipt
        from psycopg.types.json import Jsonb
        with self.session() as connection:
            connection.execute("SELECT pg_advisory_xact_lock(hashtext(%s))",('image-fact:'+fingerprint,))
            old=connection.execute('SELECT payload FROM ima_reports.analysis_image_fact_runs WHERE id=%s',(ident,)).fetchone()
            if old:
                if old['payload']!=payload:raise ValueError('Immutable image archive fingerprint collision')
                return {**receipt,'reused':True}
            connection.execute('INSERT INTO ima_reports.analysis_image_fact_runs(id,pdf_sha256,page_number,image_sha256,fingerprint,admission_allowed,payload) VALUES(%s,%s,%s,%s,%s,%s,%s)',
                (ident,catalog['pdf_sha256'],catalog['page_number'],catalog['image_sha256'],fingerprint,reviewed['admission_allowed'],Jsonb(payload)))
            decisions={r['fact_id']:r['decision'] for r in reviewed['review']['response']['decisions']}
            for fact in reviewed['candidates']:
                item=uuid.uuid5(NAMESPACE,str(ident)+':'+fact['id'])
                connection.execute('INSERT INTO ima_reports.analysis_image_fact_items(id,run_id,external_id,status,payload) VALUES(%s,%s,%s,%s,%s)',
                    (item,ident,fact['id'],decisions[fact['id']],Jsonb(fact)))
        return receipt

    def read(self,ident):
        with self.session() as connection:
            return connection.execute('SELECT * FROM ima_reports.analysis_image_fact_runs WHERE id=%s',(ident,)).fetchone()
