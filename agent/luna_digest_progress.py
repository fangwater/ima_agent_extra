"""Exact claim/lineage progress across immutable initial and repair artifacts."""
from collections import Counter
from copy import deepcopy

from .luna_digest_initial import ROOT, _read, _sha
from .luna_digest_scalar_carrier import numeric_coverage

VERSION = 'luna-digest-progress-v2'


def _graph(wire, key):
    claim = next((c for c in wire['claims'] if c['key'] == key), None)
    if claim is None:
        return None
    mids = {m for name in ('subject_mention_ids', 'metric_mention_ids', 'attribution_mention_ids') for m in claim[name]}
    mentions = [m for m in wire['mentions'] if m['key'] in mids]
    eids = set(claim['evidence_ids'])
    for row in claim['fields'] + claim['field_proofs'] + mentions:
        eids.update(row['evidence_ids'])
    return {'claim':claim, 'mentions':mentions, 'evidence':[e for e in wire['evidence'] if e['key'] in eids]}


def page_ledger(source_page, repair_dir, *, followup_dir=None, prior_review_dir=None, additional_dirs=()):
    """Reuse only reviews of exactly unchanged claim/evidence subgraphs."""
    raw = _read(source_page / 'extract/response.json')['response']
    stages = []
    prior = prior_review_dir or source_page
    if (prior / 'review/review.json').exists() and (prior / 'projection.json').exists():
        projection = _read(prior / 'projection.json')
        review = _read(prior / 'review/review.json')
        inverse = {v:k for k,v in projection['wire_claim_id_map'].items()}
        rows = {inverse[c['claim_key']]: {'effective_status':c['decision'], 'issues':[], 'kind':'prior_local_review'}
                for d in review['decisions'] for c in d['claims'] if c['claim_key'] in inverse}
        stages.append((raw, rows, prior / 'review/review.json'))
    lineage = []
    folders = [repair_dir, followup_dir, *additional_dirs]
    for folder in folders:
        if folder is None or not (folder / 'run.json').exists():
            continue
        wire = _read(folder / 'wire-final.json')
        projection = _read(folder / 'projection-final.json')
        inverse = {v:k for k,v in projection['wire_claim_id_map'].items()}
        rows = {}
        path = folder / 'review-normalized.json'
        if path.exists():
            review = _read(path)
            rows = {inverse[c['claim_id']]:c for c in review['claims'] if c['claim_id'] in inverse}
        stages.append((wire, rows, path))
        for filename in ('applied.json', 'canonical-applied.json'):
            if (folder / filename).exists():
                applied = _read(folder / filename)
                for row in applied['field_changes']:
                    if row['successors']:
                        lineage.append({'predecessor_key':row['claim_key'],
                            'successor_keys':[c['key'] for c in row['successors']],
                            'predecessor':row['before'], 'artifact':str((folder / filename).relative_to(ROOT))})
    final = next(folder for folder in reversed(folders) if folder is not None and (folder / 'run.json').exists())
    wire = _read(final / 'wire-final.json'); projection = _read(final / 'projection-final.json')
    run = _read(final / 'run.json')['result']
    valid = set(projection['accepted_claim_keys']); pending = set(run.get('semantic_pending_claim_keys',[]))
    doc = _read(source_page / 'document.json')
    page = _read(source_page / 'task.json')['page_number']
    rows = []
    quantity_pending = set(numeric_coverage(wire)['pending_claim_keys'])
    premium_pending = set()
    for folder in folders:
        if folder is not None and (folder/'run.json').exists():
            premium_pending.update(_read(folder/'run.json')['result'].get('premium_pending_claim_keys',[]))
    if (final / 'quantity-coverage.json').exists():
        quantity_pending.update(_read(final / 'quantity-coverage.json')['pending_claim_keys'])
    for c in wire['claims']:
        key = c['key']; reviews = []
        for old_wire, decisions, path in stages:
            if key in decisions:
                reviews.append({'artifact':str(path.relative_to(ROOT)), 'artifact_sha256':_sha(path),
                    'same_subgraph':_graph(old_wire,key) == _graph(wire,key), **deepcopy(decisions[key])})
        matching = [r for r in reviews if r['same_subgraph']]
        current = matching[-1] if matching else None
        status = ('validation_pending' if key not in valid else 'semantic_pending' if key in pending else
                  current['effective_status'] if current else 'review_pending')
        if status == 'supported' and key in quantity_pending:
            status = 'quantity_coverage_pending'
        if status == 'supported' and key in premium_pending:
            status = 'premium_measure_pending'
        rows.append({'claim_key':key, 'status':status, 'structural_valid':key in valid,
            'claim':deepcopy(c), 'reviews':reviews, 'source_subgraph':deepcopy(_graph(wire,key)),
            'evidence_page_image':str((source_page / 'page.png').relative_to(ROOT)),
            'source_pdf_sha256':doc['sha256'], 'source_pdf_path':doc['pdf_path'], 'page_number':page,
            'admission_allowed':False, 'source_graph_status':'pending'})
    return {'source_page':str(source_page.relative_to(ROOT)), 'final_artifact':str(final.relative_to(ROOT)),
        'original_claim_count':len(raw['claims']), 'final_claim_count':len(rows), 'lineage':lineage,
        'counts':dict(Counter(r['status'] for r in rows)), 'claims':rows, 'admission_allowed':False}
