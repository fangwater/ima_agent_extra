"""Bounded fresh-receipt backlog: code first, one semantic patch, one review."""
from collections import Counter
import fcntl
import json

from .luna_digest_initial import ROOT, _rooted, _read, _write, _sha, _hash, _dependencies
from .luna_digest_native_wire import verified_run
from .luna_digest_page_repair import source_page, review_schema, normalize_review, PATCH_GUIDE
from .luna_digest_patch_followup import canonicalize_patch, REVIEW_GUIDE
from .luna_digest_wire_patch import make_scope, patch_schema, apply_wire_patch
from .luna_digest_wire_diagnostics import diagnose
from .luna_digest_initial_projection import project
from .luna_digest_omission_delta import NATIVE_VERSION
from .luna_digest_signed_change import normalize
from .luna_digest_source_contract import literal_proof, bind_existing_proofs, materialize_declared_ranges
from .luna_digest_stage import run_stage
from .luna_digest_fresh_review import DEPENDENCIES as FRESH_DEPS
from .luna_digest_empty_proofs import normalize as empty_proofs
from .luna_digest_wire_repair import repair
from .luna_digest_partial_date import normalize as partial_dates
from .luna_digest_patch_partition import partition as partition_patch

VERSION='luna-digest-backlog-v5'
DEPENDENCIES=sorted(set(FRESH_DEPS+['agent/'+n+'.py' for n in
    ('luna_digest_backlog','luna_digest_wire_diagnostics','luna_digest_wire_patch','luna_digest_empty_proofs','luna_digest_partial_date','luna_digest_patch_partition')]))


def literal_questions(wire, document):
    """Collect independent field-proof errors even if another mention fails first."""
    evidence={e['key']:{**e,'id':e['key']} for e in wire['evidence']}
    issues=[]
    for c in wire['claims']:
        for f in c['fields']:
            if f['name'] not in {'unit','raw_value_text','period_text','scope_text','grade_text','method_text','condition'} or f['value'] is None:
                continue
            try:
                if not set(f['evidence_ids'])<=set(c['evidence_ids']):raise ValueError('Field evidence outside claim')
                literal_proof(document,f['value'],[evidence[e] for e in f['evidence_ids']])
            except (ValueError,KeyError) as exc:
                issues.append({'claim_key':c['key'],'field':f['name'],'value':f['value'],
                               'issue':str(exc),'automatic_rewrite':False})
    return issues


def process(source_dir, output_dir, *, semantic=False, review=False, extra_review_questions=(), transport=None, source_kind='fresh', reuse_patch_from=None):
    if source_kind not in {'fresh','backlog'}:raise ValueError('Unsupported source receipt kind')
    source_lock='.fresh-review.lock' if source_kind=='fresh' else '.backlog.lock'
    source=_rooted(source_dir);prior=verified_run(source,lock_name=source_lock)
    if prior['identity'].get('simulation'):raise ValueError('Production source cannot be simulated')
    folder=_rooted(ROOT/prior['result']['source']);page=_read(folder/'task.json')['page_number']
    folder,_,doc,task,empty=source_page(folder.parent.parent,page)
    before=_read(source/'wire-final.json');old_projection=_read(source/'projection-final.json')
    reuse=None;reuse_source=None
    if reuse_patch_from is not None:
        if not semantic or transport is not None:raise ValueError('Patch reuse requires explicit real semantic route')
        reuse_source=_rooted(reuse_patch_from);reuse=verified_run(reuse_source,lock_name='.backlog.lock')
        if (reuse['identity'].get('simulation') or reuse['identity']['source']!=str(source.relative_to(ROOT))
                or reuse['identity']['source_sha256']!=_sha(source/'run.json')
                or reuse['result']['patch_status']!='application_failed'):
            raise ValueError('Patch reuse source/failure binding mismatch')
    keys={c['key'] for c in before['claims']}
    if any(q.get('claim_key') not in keys or not q.get('reason') for q in extra_review_questions):
        raise ValueError('Concrete reason and existing key required for extra review')
    namespace=old_projection['proposal']['additions']['provenance']['namespace'] if old_projection['proposal'] else _hash(prior['identity'])
    out=_rooted(output_dir,exists=False);out.mkdir(parents=True,exist_ok=True)
    identity={'version':VERSION,'source':str(source.relative_to(ROOT)),'source_kind':source_kind,'source_sha256':_sha(source/'run.json'),
        'semantic':bool(semantic),'review':bool(review),'extra_review_questions':list(extra_review_questions),
        'simulation':transport is not None,
        'reuse_patch':{'source':str(reuse_source.relative_to(ROOT)),'run_sha256':_sha(reuse_source/'run.json')} if reuse else None,
        'dependencies':{p:_sha(ROOT/p) for p in DEPENDENCIES},
        'runtime':{k:v for k,v in _dependencies().items() if k.startswith('runtime:')}}
    with (out/'.backlog.lock').open('a+') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if (out/'run.json').exists():
            saved=verified_run(out,lock_name='.backlog.lock')
            if saved['identity']!=identity:raise ValueError('Backlog inputs/options/dependencies changed')
            return {**saved['result'],'reused':True,'new_model_calls':0}
        if any(p.name!='.backlog.lock' for p in out.iterdir()):raise RuntimeError('Uncommitted backlog; no automatic retry')
        _write(out/'input-binding.json',identity)
        signed=normalize(before,doc);wire=signed['response'];_write(out/'signed-changes.json',signed)
        dates=partial_dates(wire,doc);wire=dates['response'];_write(out/'partial-dates.json',dates)
        pre_empty=empty_proofs(wire);wire=pre_empty['response'];_write(out/'pre-empty-reference-proofs.json',pre_empty)
        pre_mechanical=repair(wire,doc,task);wire=pre_mechanical['response'];_write(out/'pre-mechanical.json',pre_mechanical)
        projection=project(empty,doc,task,wire,namespace=namespace,contract_version=NATIVE_VERSION)
        selected=projection['validation_pending_claim_keys']
        diagnostics={'wire':diagnose(wire),'literal_questions':literal_questions(wire,doc),
                     'partitions':[p for p in projection['partitions'] if not p['structural_valid']]}
        _write(out/'diagnostics.json',diagnostics)
        _write(out/'wire-mechanical.json',wire);_write(out/'projection-mechanical.json',projection)
        stages=[];pending=set();status='not_requested'
        if semantic and selected:
            scope=make_scope(wire,doc,task,selected,atomicity_claim_keys=[]);_write(out/'scope.json',scope)
            context={'scope':scope,'selected_claims':[c for c in wire['claims'] if c['key'] in selected],
                'mentions':wire['mentions'],'evidence':wire['evidence'],'questions':diagnostics}
            guide=(PATCH_GUIDE+'\nOnly resolve the selected existing claims; no new observations or splits in this call. '
                'A sidebar researcher is not automatically the producer or explicit attribution for an adjacent statistic. Remove unsupported claim attribution if source does not assign it; do not relocate the same unsupported relationship just to pass literal validation. '
                'Do not manufacture 百分点 for a bare rate change, or choose relative versus point change solely from arithmetic. Unknown is preferable to an invented unit or comparison. '
                'Metric literals crossing native lines require all original line evidence; alternatively select the actual original shorter metric with correctly separate subject. Shared mentions are immutable. '
                'Non-replace decisions must have NO patch row. Numeric fields use signed decimal strings; preserve source typos literally and flag them rather than silently repairing units.\n')
            if reuse:
                old_scope=_read(reuse_source/'scope.json')
                if old_scope!=scope:raise ValueError('Returned patch scope no longer matches current wire')
                raw=_read(reuse_source/'patch/response.json')
                _write(out/'patch-reuse.json',{'source':str(reuse_source.relative_to(ROOT)),
                    'response_sha256':_sha(reuse_source/'patch/response.json'),'new_model_calls':0})
                stage={'status':'returned','response':raw['response'],'model_calls':0,'simulated_calls':0}
            else:
                stage=run_stage(out/'patch',stage='fresh_backlog_scoped_patch',prompt=guide+json.dumps(context,ensure_ascii=False),
                    schema=patch_schema(scope),images=[folder/'page.png'],
                    inputs=[source/'run.json',out/'wire-mechanical.json',out/'scope.json',out/'diagnostics.json'],
                    dependencies=DEPENDENCIES,transport=transport)
            stages.append(stage);status=stage['status']
            if stage['status']=='returned':
                canonical=canonicalize_patch(stage['response']);_write(out/'canonical-patch.json',canonical)
                try:
                    isolated=partition_patch(wire,doc,task,scope,canonical['response'])
                    _write(out/'patch-partition.json',isolated)
                    applied=isolated['applied']
                    _write(out/'applied.json',applied);wire=applied['response'];pending.update(applied['pending_claim_keys'])
                    status='applied'
                except (ValueError,KeyError,TypeError) as exc:
                    _write(out/'patch-failure.json',{'type':type(exc).__name__,'reason':str(exc),'retry':False})
                    pending.update(selected);status='application_failed'
            else:pending.update(selected)
        cleared=empty_proofs(wire);wire=cleared['response'];_write(out/'empty-reference-proofs.json',cleared)
        mechanical=repair(wire,doc,task);wire=mechanical['response'];_write(out/'post-patch-mechanical.json',mechanical)
        binding=bind_existing_proofs(wire,doc,[c['key'] for c in wire['claims']]);wire=binding['response']
        ranges=materialize_declared_ranges(wire,doc);wire=ranges['response']
        _write(out/'bindings.json',binding);_write(out/'ranges.json',ranges)
        projection=project(empty,doc,task,wire,namespace=namespace,contract_version=NATIVE_VERSION)
        _write(out/'wire-final.json',wire);_write(out/'projection-final.json',projection)
        original={c['key']:c for c in before['claims']}
        changed={c['key'] for c in wire['claims'] if c!=original.get(c['key'])}
        requested=changed|{q['claim_key'] for q in extra_review_questions}
        review_keys=[k for k in projection['accepted_claim_keys'] if k in requested and k not in pending]
        result={'source':str(folder.relative_to(ROOT)),'selected_patch_keys':selected,'signed_changes':len(signed['changes']),
            'partial_date_changes':len(dates['changes']),
            'changed_claim_keys':sorted(changed),'review_claim_keys':review_keys,'patch_status':status,
            'validation_pending_claim_keys':projection['validation_pending_claim_keys'],'semantic_pending_claim_keys':sorted(pending),
            'model_calls':0,'simulated_calls':0,'extraction_calls':0,'database_writes':0,'admission_allowed':False,
            'full_document_coverage':False,'unchanged_support_not_reassessed':True}
        if review and review_keys:
            candidate=projection['proposal']['candidate'];ids=[projection['wire_claim_id_map'][k] for k in review_keys]
            claims=[c for c in candidate['claims'] if c['id'] in ids]
            mids={m for c in claims for name in ('subject_mention_ids','metric_mention_ids','attribution_mention_ids') for m in c[name]}
            mentions=[m for m in candidate['mentions'] if m['id'] in mids]
            eids={e for c in claims for e in c['evidence_ids']}|{e for m in mentions for e in m['evidence_ids']}
            context={'claims':claims,'mentions':mentions,'evidence':[e for e in candidate['evidence'] if e['id'] in eids],
                'signed_literal_proofs':signed['changes'],'partial_date_literal_proofs':dates['changes'],
                'extra_questions':list(extra_review_questions)}
            prompt=(REVIEW_GUIDE+'\nReview only selected claims; unchanged claims are outside scope. '
                'Code may copy an explicitly signed raw change into its scalar with the same magnitude and declared unit; verify meaning and subject rather than assuming the sign correction makes all fields true. '
                'A period described as “since / 以来” can be ongoing and historical-to-date; it does not require the entire calendar half-year to have finished. '
                'A literal month/day moved from ISO-only asof to verbatim period_text has no resolved year; do not supply a year from a title or sidebar. '
                'Do not infer a percentage-point unit from a printed bare change. Source typos retained in raw units are source gaps, not license to invent a corrected unit.\n'+json.dumps(context,ensure_ascii=False))
            stage=run_stage(out/'review',stage='fresh_backlog_changed_field_review',prompt=prompt,schema=review_schema(ids),
                images=[folder/'page.png'],inputs=[source/'run.json',out/'projection-final.json',out/'signed-changes.json',out/'partial-dates.json'],
                dependencies=DEPENDENCIES,transport=transport)
            stages.append(stage);result['review_status']=stage['status']
            if stage['status']=='returned':
                try:
                    normalized=normalize_review(stage['response'],ids);_write(out/'review-normalized.json',normalized)
                    result['review_counts']=dict(Counter(x['effective_status'] for x in normalized['claims']))
                except (ValueError,KeyError,TypeError) as exc:
                    _write(out/'review-failure.json',{'type':type(exc).__name__,'reason':str(exc),'retry':False})
                    result['review_status']='invalid_review'
        for stage in stages:
            for k in ('model_calls','simulated_calls'):result[k]+=stage[k]
        verified_run(source,lock_name=source_lock);source_page(folder.parent.parent,page)
        if any(_sha(ROOT/p)!=h for p,h in identity['dependencies'].items()):raise ValueError('Implementation changed during backlog')
        artifacts={str(p.relative_to(out)):_sha(p) for p in out.rglob('*') if p.is_file() and p.name!='.backlog.lock'}
        _write(out/'run.json',{'identity':identity,'result':result,'artifacts':artifacts})
        (out/'run.sha256').write_text(_sha(out/'run.json')+'\n')
        return {**result,'reused':False,'new_model_calls':result['model_calls']}
