"""Conservative point-in-time replay of explicitly attributed price forecasts."""
from collections import Counter, defaultdict
from datetime import date, datetime, time
import re
from zoneinfo import ZoneInfo

from .fundamental_backtest import evaluate, walk_forward
from .fundamental_research_inputs import PRODUCTS

DIRECTION = {'up': 1, 'down': -1, 'flat': 0}
MIN_INSTITUTIONS = 2
VERSION = 'analyst-direction-v1'
LOCAL_TIME = ZoneInfo('Asia/Shanghai')
CONTRACT = re.compile(r'(?<![A-Za-z0-9])(?:si|ps|cu|al|ao)[0-9]{2}(?:0[1-9]|1[0-2])(?![A-Za-z0-9])', re.I)


def timestamp(value):
    if value is None:
        return None
    result = datetime.fromisoformat(value)
    if result.tzinfo is None:
        raise ValueError('Point-in-time evidence requires a timezone')
    return result


def screen(graph):
    nodes = {n['node_id']: n for n in graph['nodes']}
    outgoing = defaultdict(lambda: defaultdict(list))
    owners = {}
    for edge in graph['edges']:
        outgoing[edge['origin']][edge['relation']].append(edge)
        if edge['relation'] == 'contains_assertion':
            owners[edge['target']] = edge['origin']

    results = []
    for claim in nodes.values():
        payload = claim['payload']
        if claim['kind'] != 'assertion' or payload['claim_kind'] != 'forecast' or payload['metric_category'] != 'price':
            continue
        ident = claim['node_id']
        report = nodes[owners[ident]]['payload']
        reasons = []
        reviewed_at = timestamp(payload['reviewed_at'])
        if (not payload['review_admission_allowed'] or not reviewed_at or not payload['review_integrity_verified']
                or not report['pdf_path']):
            reasons.append('original_or_independent_review_unverified')
        if (payload['condition'] is not None or payload['assertion_role'] in {'monitoring', 'risk_factor'}):
            reasons.append('conditional_or_monitoring_statement')
        if payload['price_direction'] not in DIRECTION:
            reasons.append('missing_explicit_price_direction')

        evidence = defaultdict(set)
        for edge in outgoing[ident]['supported_by']:
            for field in edge['payload']['fields']:
                evidence[field].add(edge['target'])
        required = ('price_direction', 'subject_mention_ids', 'attribution_mention_ids', 'horizon_start', 'horizon_end')
        if any(not evidence[field] for field in required):
            reasons.append('missing_field_evidence')
        horizon_start, horizon_end = payload['horizon_start'], payload['horizon_end']
        if not horizon_start or not horizon_end:
            reasons.append('missing_verified_calendar_horizon')
        start = date.fromisoformat(horizon_start) if horizon_start else None
        end = date.fromisoformat(horizon_end) if horizon_end else None
        if start and end and start > end:
            reasons.append('invalid_calendar_horizon')

        authors = set()
        attribution_edges = outgoing[ident]['attribution']
        for edge in attribution_edges:
            mention = nodes[edge['target']]['payload']
            norm = mention['normalization']
            if (mention['entity_kind'] == 'organization' and norm['status'] == 'confirmed'
                    and mention['role'] in {'report_publisher', 'attributed_author'}):
                authors.add(norm['entity_id'])
        if payload['attribution_kind'] != 'author' or len(authors) != 1 or len(attribution_edges) != 1:
            reasons.append('missing_unambiguous_author_institution')
        issuer = next(iter(authors)) if len(authors) == 1 else None

        scope_evidence = evidence['price_direction'] | evidence['statement'] | evidence['metric_mention_ids']
        scope_evidence |= evidence['subject_mention_ids']
        contracts = {match.group().lower() for proof in scope_evidence
                     for match in CONTRACT.finditer(nodes[proof]['payload']['original_quote'])}
        contract = next(iter(contracts)) if len(contracts) == 1 else None
        products = set()
        for edge in outgoing[ident]['subject']:
            mention = nodes[edge['target']]['payload']
            if mention['entity_kind'] == 'commodity':
                norm = mention['normalization']
                products.add(norm['canonical_name'] if norm['status'] == 'confirmed' else None)
        if not contract or products != {PRODUCTS[contract[:2]]}:
            reasons.append('missing_exact_futures_contract_scope')

        archived_at = timestamp(report['digest_known_at'])
        available_at = max(archived_at, reviewed_at) if archived_at and reviewed_at else None
        blocked_at = timestamp(payload['review_blocked_at'])
        superseded_at = timestamp(report['superseded_at'])
        if not available_at:
            reasons.append('verified_availability_missing')
        elif end and end < available_at.astimezone(LOCAL_TIME).date():
            reasons.append('horizon_expired_at_digest_availability')
        if payload['semantic_review'] in {'changes_required', 'pending'} and not blocked_at:
            reasons.append('unverified_review_time')
        results.append({
            'assertion_id': ident, 'report_id': owners[ident], 'contract': contract, 'issuer_id': issuer,
            'available_at': available_at.isoformat() if available_at else None, 'superseded_at': report['superseded_at'],
            'review_blocked_at': payload['review_blocked_at'], 'horizon_start': horizon_start, 'horizon_end': horizon_end,
            'direction': DIRECTION.get(payload['price_direction']), 'reasons': reasons,
            'evidence_ids': sorted(set().union(*evidence.values())),
        })
    return sorted(results, key=lambda row: row['assertion_id'])


def factor_samples(samples, screens):
    by_contract = defaultdict(list)
    for event in screens:
        if not event['reasons']:
            by_contract[event['contract']].append((event, timestamp(event['available_at']),
                timestamp(event['superseded_at']), timestamp(event['review_blocked_at'])))
    for sample in samples:
        if sample['exit_date'] is None:
            continue
        cutoff = datetime.combine(date.fromisoformat(sample['signal_date']), time(15), LOCAL_TIME)
        issuers = defaultdict(list)
        for event, available, replaced, blocked in by_contract[sample['contract']]:
            if (available >= cutoff or (replaced and replaced < cutoff) or (blocked and blocked < cutoff)
                    or event['horizon_end'] < sample['exit_date']
                    or (event['horizon_start'] and event['horizon_start'] > sample['entry_date'])):
                continue
            issuers[event['issuer_id']].append(event)
        votes = []
        for issuer, events in sorted(issuers.items()):
            directions = {event['direction'] for event in events}
            if len(directions) == 1:
                votes.append({'issuer_id': issuer, 'direction': next(iter(directions)),
                              'assertion_ids': sorted(event['assertion_id'] for event in events)})
        if len(votes) >= MIN_INSTITUTIONS:
            factor = sum(vote['direction'] for vote in votes) / len(votes)
            yield {**sample, 'features': [*sample['features'], factor], 'analyst_votes': votes}


def run_analyst(samples, screens, *, min_train, penalty):
    paired = list(factor_samples(samples, screens))
    predictions = walk_forward(paired, min_train=min_train, penalty=penalty,
                               ridge_models={'warehouse_ridge': (0, 1, 2), 'analyst_ridge': (0, 1, 2, 3)})
    summary = {'factor_observations': len(paired), 'paired_out_of_sample_predictions': len(predictions),
               'minimum_institutions': MIN_INSTITUTIONS, 'metrics': None}
    if predictions:
        stats, _ = evaluate(predictions, models=('warehouse_ridge', 'analyst_ridge'))
        summary['metrics'] = stats if stats['realized_predictions'] else None
    observations = [{key: row[key] for key in ('signal_date', 'contract', 'analyst_votes')} | {'value': row['features'][-1]}
                    for row in paired]
    return summary, observations, predictions
