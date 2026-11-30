"""Remove redundant proofs for explicitly empty references, never choose roles."""
from copy import deepcopy

VERSION = 'luna-digest-empty-reference-proofs-v1'
REFERENCES = frozenset({'subject_mention_ids', 'metric_mention_ids',
                        'attribution_mention_ids', 'source_ids'})


def normalize(wire):
    result = deepcopy(wire)
    changes = []
    for claim in result.get('claims', []):
        kept = []
        for row in claim.get('field_proofs', []):
            # Malformed/unknown proofs remain visible to the validator.
            if (isinstance(row, dict) and set(row) == {'name', 'evidence_ids'}
                    and isinstance(row['name'], str) and row['name'] in REFERENCES
                    and claim.get(row['name']) == []
                    and isinstance(row['evidence_ids'], list)
                    and all(isinstance(e, str) and e for e in row['evidence_ids'])):
                changes.append({'claim_key': claim['key'], 'removed_proof': row,
                                'reason': 'reference array explicitly empty; no relationship asserted'})
            else:
                kept.append(row)
        if 'field_proofs' in claim:
            claim['field_proofs'] = kept
    return {'version': VERSION, 'response': result, 'changes': changes,
            'model_calls': 0, 'database_writes': 0, 'admission_allowed': False}
