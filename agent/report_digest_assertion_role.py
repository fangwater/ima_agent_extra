"""Optional report assertion purpose, separate from claim kind and market state.

These checks establish only declared same-claim evidence and a literal context
marker. They do not verify section membership, market truth, future occurrence,
price direction, dataset equivalence, or comparability. Independent semantic
review must check the subject and its context on the original page.
"""
from copy import deepcopy
import re

VERSION = 'report-digest-assertion-role-v1'
ASSERTION_ROLES = {'monitoring', 'risk_factor', 'unknown'}
ASSERTION_FIELDS = {'assertion_role'}
_MARKERS = {
    'monitoring': re.compile(r'关注|留意|监测|跟踪|monitor(?:ing)?|watch', re.I),
    'risk_factor': re.compile(r'风险因素|风险提示|风险点|风险事件|risks?\s*(?:factors?|to|include)', re.I),
}


def assertion_semantics():
    return {'version': VERSION, 'roles': sorted(ASSERTION_ROLES),
            'notice': '报告关注/风险表达用途，不代表市场状态、价格方向、事件发生或可比性；需独立核对上下文。'}


def extend_extraction_schema(schema):
    """Return extended schema without altering the original or legacy payloads."""
    result = deepcopy(schema)
    claim = result['properties']['claims']['items']
    props = claim['properties']
    props['assertion_role'] = {'enum': sorted(ASSERTION_ROLES) + [None],
        'description': 'Optional report assertion purpose: monitoring or explicit risk factor. Separate from kind, market direction, and event occurrence. Unknown=null/unknown. Require same-claim original-page field evidence and verify section context.'}
    props['field_evidence']['properties']['assertion_role'] = {'type': 'array', 'items': {'type': 'string'}}
    claim['required'] = list(dict.fromkeys(claim.get('required', []) + ['assertion_role']))
    return result


def validate_assertion_role(claim, evidence):
    """Validate an optional role without modifying the claim or evidence.

    Caller must independently verify each evidence quote against the original PDF.
    A same-page header can establish literal marker presence only if an additional
    claim-bound same-page quote also binds the statement or subject/metric. This is
    not proof that a separate header actually governs that quote; review that on
    the full original page. An ordinary title is never treated as a marker.
    """
    if 'assertion_role' not in claim:
        return {'status': 'legacy_unchanged', 'annotated': False, 'comparability_granted': False}
    role = claim['assertion_role']
    if role is not None and role not in ASSERTION_ROLES:
        raise ValueError('unknown assertion_role')
    if role in (None, 'unknown'):
        return {'status': 'unknown', 'annotated': True, 'comparability_granted': False}
    if isinstance(evidence, list):
        evidence = {item['id']: item for item in evidence}
    if not isinstance(evidence, dict):
        raise ValueError('assertion role requires evidence')
    scope = claim.get('evidence_ids', [])
    fields = claim.get('field_evidence', {})
    ids = fields.get('assertion_role', [])
    if not isinstance(ids, list) or not ids or len(set(ids)) != len(ids) or not all(isinstance(i, str) and i in scope and i in evidence for i in ids):
        raise ValueError('assertion role requires same-claim original-page field evidence')
    supporting = []
    for ident in ids:
        ev = evidence[ident]; page = ev.get('page_number'); quote = ev.get('quote')
        if not isinstance(page, int) or isinstance(page, bool) or page < 1 or not isinstance(quote, str) or not quote.strip():
            raise ValueError('assertion role evidence requires original page and quote')
        if _MARKERS[role].search(quote):
            supporting.append((ident, page))
    if not supporting:
        raise ValueError('assertion role lacks explicit original context marker')
    substantive_ids = set(fields.get('statement', []) + fields.get('subject_mention_ids', []) + fields.get('metric_mention_ids', []))
    def substantive(quote):
        cleaned = re.sub(r'后期关注|重点关注|关注|留意|监测|跟踪|风险因素|风险提示|风险点|风险事件|monitor(?:ing)?|watch|risks?\s*(?:factors?|to|include)|[\s/:：、，,;；\-]', '', quote, flags=re.I)
        return len(cleaned) >= 2
    if not any(i in evidence and i in scope and evidence[i].get('page_number') == page and isinstance(evidence[i].get('quote'), str) and substantive(evidence[i]['quote']) for _, page in supporting for i in substantive_ids):
        raise ValueError('assertion role requires same-page claim content evidence')
    return {'status': 'context_marker_checked', 'annotated': True, 'role': role,
            'marker_evidence_ids': [ident for ident, _ in supporting], 'comparability_granted': False,
            'notice': 'Literal marker and same-page claim evidence checked; original section membership and meaning require independent review.'}


def validate_payload_assertion_roles(payload):
    evidence = payload.get('evidence', [])
    return [validate_assertion_role(claim, evidence) for claim in payload.get('claims', [])]


def assertion_identity(claim):
    """Presence-sensitive contribution to identity; absent leaves legacy unchanged."""
    return {'assertion_role': claim['assertion_role']} if 'assertion_role' in claim else {}


def assertion_api_fields(claim):
    """Expose only explicitly stored role, with no promotion or inferred default."""
    return {'assertion_role': claim['assertion_role']} if 'assertion_role' in claim else {}
