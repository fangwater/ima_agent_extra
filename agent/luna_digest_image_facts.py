"""Image/OCR evidence sidecar, separate from native-text digest admission.

OCR and table geometry are carriers, not verified observations. Exact curve
values are never inferred. Every proposal remains pending until another
context reviews the original full page and the bound carriers.
"""
from copy import deepcopy
from decimal import Decimal, InvalidOperation
import re

from .paths import ROOT, local_path, sha256
from .luna_digest_initial import _hash

VERSION = 'luna-digest-image-facts-v1'
NUMBER = re.compile(r'(?<![\d.])[-+−]?\d[\d,]*(?:\.\d+)?(?![\d.])')


def catalog(page, pdf_sha256):
    image = local_path(page['image_path'])
    if sha256(image) != page['image_sha256']: raise ValueError('Visual source image changed')
    carriers = []
    for line in page.get('ocr', {}).get('lines', []):
        if line.get('overlaps_native'): continue
        item = {'kind': 'ocr_text', 'text': line['text'], 'bbox': line['bbox'],
                'confidence': line['confidence'], 'engine': page['ocr'].get('engine')}
        carriers.append(item)
    for table in page.get('tables', []):
        for row_index, row in enumerate(table.get('rows', [])):
            for col_index, cell in enumerate(row):
                if not isinstance(cell, dict) or not (cell.get('text') or '').strip(): continue
                carriers.append({'kind': 'printed_table_cell', 'text': cell['text'], 'bbox': cell['bbox'],
                    'table_id': table['id'], 'row': row_index, 'column': col_index,
                    'method': table.get('method'), 'confidence': None})
    unique = {}
    for item in carriers:
        box = item['bbox']
        if len(box) != 4 or not all(isinstance(v, (float, int)) and 0 <= v <= 1 for v in box) or not (box[0] < box[2] and box[1] < box[3]):
            raise ValueError('Visual carrier has invalid normalized coordinates')
        bound = {**item, 'pdf_sha256': pdf_sha256, 'page_number': page['page_number'],
                 'image_path': page['image_path'], 'image_sha256': page['image_sha256']}
        bound['id'] = 'image-evidence-' + _hash(bound); unique[bound['id']] = bound
    return {'version': VERSION, 'pdf_sha256': pdf_sha256, 'page_number': page['page_number'],
        'image_path': page['image_path'], 'image_sha256': page['image_sha256'],
        'ocr_status': page.get('ocr_status', 'not_available'), 'carriers': list(unique.values()),
        'curves': [r for r in page.get('regions', []) if r['kind'] == 'image_or_chart'],
        'all_precise_curve_values_unverified': True}


def proposal_schema():
    from .luna_digest_auto_contract import obj
    nullable = {'type': ['string', 'null']}
    return {'type': 'array', 'maxItems': 16, 'items': obj({
        'evidence_ids': {'type': 'array', 'items': {'type': 'string'}, 'minItems': 1},
        'encoding': {'enum': ['printed_number', 'qualitative_curve', 'source_relationship']},
        'kind': {'enum': ['observed', 'estimate', 'forecast', 'viewpoint']},
        'subject': {'type': 'string', 'minLength': 1}, 'metric': {'type': 'string', 'minLength': 1},
        'statement': {'type': 'string', 'minLength': 1},
        **{f: deepcopy(nullable) for f in ['value', 'raw_value_text', 'unit', 'period_text', 'source_text']}})}


def validate_proposals(proposals, evidence_catalog):
    known = {e['id']: e for e in evidence_catalog['carriers']}; accepted = []; pending = []
    for proposal in proposals:
        row = deepcopy(proposal); ident = 'image-fact-' + _hash({'catalog': _hash(evidence_catalog), 'proposal': row})
        try:
            refs = row['evidence_ids']
            if not refs or len(refs) != len(set(refs)) or not set(refs) <= known.keys(): raise ValueError('Image fact cites unknown/duplicate carriers')
            if row['encoding'] == 'qualitative_curve' and row['value'] is not None: raise ValueError('Curve pixels cannot establish a precise numeric value')
            if row['value'] is not None:
                if row['encoding'] != 'printed_number': raise ValueError('Only an explicitly printed carrier can contain a scalar')
                value = Decimal(row['value'])
                if not value.is_finite(): raise ValueError('Nonfinite image scalar')
                raw = row['raw_value_text']
                if not raw or not any(raw in known[e]['text'] for e in refs): raise ValueError('Scalar lacks a verbatim printed/OCR carrier')
                numbers = NUMBER.findall(raw)
                if len(numbers) != 1 or Decimal(numbers[0].replace(',', '').replace('−', '-')) != value:
                    raise ValueError('Image scalar differs from selected printed token')
            for field in ['unit', 'period_text', 'source_text']:
                if row[field] is not None and not any(row[field] in known[e]['text'] for e in refs):
                    raise ValueError('Visual literal field lacks its selected carrier: ' + field)
            accepted.append({'id': ident, **row, 'status': 'independent_image_review_pending'})
        except (ValueError, KeyError, TypeError, InvalidOperation) as exc:
            pending.append({'id': ident, 'proposal': row, 'reason': str(exc)})
    return {'version': VERSION, 'catalog_sha256': _hash(evidence_catalog), 'candidates': accepted,
        'pending': pending, 'admission_allowed': False, 'native_digest_admission_granted': False}


def review_schema(candidates):
    from .luna_digest_auto_contract import obj
    ids = [c['id'] for c in candidates]
    return obj({'decisions': {'type': 'array', 'minItems': len(ids), 'maxItems': len(ids), 'items': obj({
        'fact_id': {'type': 'string', **({'enum': ids} if ids else {})},
        'decision': {'enum': ['accept', 'revise', 'reject', 'unreadable']},
        'reason': {'type': 'string', 'minLength': 1}})},
        'coverage_complete': {'type': 'boolean'},
        'remaining_gaps': {'type': 'array', 'items': {'type': 'string', 'minLength': 1}}})


def bind_review(projected, response, *, execution_identity):
    result = deepcopy(projected); known = {c['id'] for c in result['candidates']}; seen = set()
    for row in response['decisions']:
        if row['fact_id'] not in known or row['fact_id'] in seen or not row['reason'].strip(): raise ValueError('Invalid image review identity/coverage')
        seen.add(row['fact_id'])
    if seen != known: raise ValueError('Image review misses candidates')
    result.update(review={'execution_identity': execution_identity, 'response': deepcopy(response),
        'candidate_sha256': _hash(result['candidates']), 'same_model_separate_context': True},
        admission_allowed=bool(known and not result['pending'] and response['coverage_complete'] and
            not response['remaining_gaps'] and all(r['decision'] == 'accept' for r in response['decisions'])))
    # Native-only DigestStore is deliberately not bypassed by image support.
    return result
