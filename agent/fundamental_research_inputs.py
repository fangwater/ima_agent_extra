"""Grounded report graph and immutable GFEX inputs for the industry pilot."""
from collections import Counter, defaultdict
import csv
from datetime import date
from decimal import Decimal
import hashlib
import json

from .paths import ROOT, local_path, read_json, sha256, write_json
from .report_categories import title_parts
from .report_digest import DigestStore, SOURCE_ROLES, aggregate_entities, current_digests, group_claims
from .report_digest_api import report_title
from .report_digest_review_updates import load_review_updates
from .silicon_series import list_series, read_series
from .storage import canonical

PRODUCTS = {'si': '工业硅', 'ps': '多晶硅', 'cu': '铜', 'al': '铝', 'ao': '氧化铝'}
QUOTES = {'open_price': '开盘价', 'close_price': '收盘价', 'settlement_price': '结算价',
          'volume': '成交量', 'open_interest': '持仓量'}
WAREHOUSE_URL = 'http://www.gfex.com.cn/u/interfacesWebTdWbillWeeklyQuotes/loadList'
METRIC_BLOCKS = {'supply': 'supply', 'production': 'supply', 'operating_rate': 'supply',
                 'demand': 'demand', 'inventory': 'inventory', 'price': 'price',
                 'cost_profit': 'cost', 'policy': 'external_drivers'}
FACTOR_BLOCKS = {
    'same_contract_momentum_5': 'price',
    'near_far_calendar_spread': 'price',
    'lagged_warehouse_log_change_5': 'warehouse',
    'institution_price_direction': 'price',
}


def identity(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def scope_from_title(title):
    body, _, _ = title_parts(title.removeprefix('原文件名：'))
    return [code for code, keyword in PRODUCTS.items()
            if keyword in (body.replace('氧化铝', '') if code == 'al' else body)]


def build_graph(connection, model):
    nodes, edges = {}, {}
    coverage = Counter()

    def node(kind, source_key, label, data=None):
        key = kind + ':' + identity(source_key)
        item = {'node_id': key, 'kind': kind, 'label': label, 'payload': data or {}}
        if nodes.setdefault(key, item) != item:
            raise ValueError('Conflicting graph node identity')
        return key

    def edge(origin, target, relation, layer, *, occurrence=None, details=None):
        ident = identity([origin, target, relation, layer, occurrence])
        item = {'edge_id': ident, 'origin': origin, 'target': target, 'relation': relation,
                'layer': layer, 'payload': details or {}}
        if edges.setdefault(ident, item) != item:
            raise ValueError('Conflicting graph edge identity')

    products = {code: node('commodity', code, name, {'code': code}) for code, name in PRODUCTS.items()}
    blocks = {}
    for code, spec in model['chains'].items():
        for key, label in spec['blocks'].items():
            blocks[code, key] = node('industry_block', [model['version'], code, key], label,
                                     {'model_version': model['version'], 'commodity': code, 'block': key})
            edge(products[code], blocks[code, key], 'has_block', 'model_structure')
        for origin, target, relation in spec['links']:
            edge(blocks[code, origin], blocks[code, target], relation, 'model_hypothesis')
    for a, b, relation in model['interchain_links']:
        edge(blocks[tuple(a)], blocks[tuple(b)], relation, 'model_hypothesis')

    for code in PRODUCTS:
        for name, block in FACTOR_BLOCKS.items():
            factor = node('factor_definition', [model['version'], code, name], name,
                          {'commodity': code, 'factor': name, 'block': block})
            edge(factor, blocks[code, block], 'measures', 'factor_definition')

    versions = defaultdict(list)
    for row in connection.execute("""
        SELECT d.*, r.payload AS document
        FROM ima_reports.analysis_digest_runs d
        JOIN ima_reports.analysis_runs r ON r.id=d.run_id
        ORDER BY d.pdf_sha256, d.created_at, d.id
    """):
        doc = DigestStore._read_row(row)
        doc['pdf_path'] = row['document'].get('pdf_path')
        versions[row['pdf_sha256']].append(doc)
    documents = []
    for history in versions.values():
        for i, doc in enumerate(history):
            latest = i + 1 == len(history)
            doc['superseded_at'] = None if latest else history[i + 1]['known_at']
            title = report_title(connection, doc['digest_id'], doc['pdf_sha256'], doc['report']['title'])
            scope = scope_from_title(title)
            entities = {m['normalization'].get('canonical_name') for m in doc['payload']['mentions']
                        if m['entity_kind'] == 'commodity' and m['normalization'].get('status') == 'confirmed'}
            if scope or entities.intersection(PRODUCTS.values()):
                documents.append((doc, title, scope, latest))
    current = [doc for doc, _, _, latest in documents if latest]
    fields = ('ref_count', 'mention_count', 'claim_ref_count', 'source_citation_count', 'role_counts')
    entity_counts = {e['entity_id']: {key: e[key] for key in fields} for e in aggregate_entities(current)}
    groups = {(c['digest_id'], c['claim_id']): {
        'reference_group': g['group_id'], 'ref_count': g['report_ref_count'],
        'independent_source_count': g['independent_source_count'],
    } for g in group_claims(current) for c in g['citations']}
    verified = {}
    for doc, title, scope, latest in documents:
        sha, version = doc['pdf_sha256'], doc['digest_id']
        payload = doc['payload']
        semantic = doc['semantic_review']
        updates = load_review_updates(payload, page_count=doc['report'].get('page_count'))
        pdf_path = doc['pdf_path']
        if pdf_path and local_path(pdf_path, must_exist=False).is_file():
            checked_source(pdf_path, sha, verified)
        else:
            pdf_path = None
        report = node('report_version', version, title, {
            'digest_id': version, 'pdf_sha256': sha, 'report_publish_time': payload.get('report_publish_time'),
            'digest_known_at': doc['known_at'], 'superseded_at': doc['superseded_at'], 'current_version': latest,
            'source_publication_timestamp': None, 'pdf_path': pdf_path,
            'physical_pages': doc['report'].get('page_count'), 'publisher': doc['report'].get('publisher'),
            'semantic_review': semantic.get('status'), 'title_commodity_scope': scope,
        })
        coverage['report_versions'] += 1
        coverage['reports'] += int(latest)
        for code in scope:
            edge(report, products[code], 'title_scope', 'title_classification')
        proof_nodes = {}
        for proof in payload.get('evidence', []):
            proof_nodes[proof['id']] = node('evidence', [version, proof['id']],
                                           '物理页 ' + str(proof['page_number']), {
                'report_digest_id': version, 'pdf_sha256': sha, 'physical_page': proof['page_number'],
                'original_quote': proof['quote'], 'quote_sha256': hashlib.sha256(proof['quote'].encode()).hexdigest(),
            })
        mentions, confirmed = {}, {}
        for literal in payload.get('mentions', []):
            key, normalization = literal['id'], literal.get('normalization') or {}
            m = node('mention', [version, key], literal['literal'], {
                'role': literal['role'], 'entity_kind': literal['entity_kind'], 'normalization': normalization,
            })
            mentions[key] = m
            for ref in literal.get('evidence_ids', []):
                edge(m, proof_nodes[ref], 'supported_by', 'report_evidence')
            if normalization.get('status') == 'confirmed' and normalization.get('entity_id'):
                eid, cname = normalization['entity_id'], normalization['canonical_name']
                edge(m, node('canonical_entity', eid, cname, {'vocabulary_id': eid, **entity_counts.get(eid, {})}),
                     'normalized_to', 'confirmed_mapping')
                if literal['entity_kind'] == 'commodity':
                    confirmed[key] = next((code for code, label in PRODUCTS.items() if label == cname), None)
        sources = {}
        for item in payload.get('sources', []):
            key = item['id']
            source = node('report_source', [version, key], item.get('dataset_label') or '报告内来源',
                          {'data_product_label': item.get('dataset_label')})
            sources[key] = source
            edge(report, source, 'lists_source', 'reported')
            for field in SOURCE_ROLES:
                for ref in item.get(field, []):
                    edge(source, mentions[ref], field.removesuffix('_mention_ids'), 'reported')
            for ref in item.get('evidence_ids', []):
                edge(source, proof_nodes[ref], 'supported_by', 'report_evidence')
        for claim in payload.get('claims', []):
            key = claim['id']
            update = updates['claims'].get(key) or {}
            status = update.get('status', semantic.get('status'))
            kind = claim['kind']
            c = node('assertion', [version, key], claim['statement'], {
                'claim_kind': kind, 'semantic_review': status, 'initial_semantic_review': semantic.get('status'),
                'review_admission_allowed': semantic.get('admission_allowed') is True,
                'reviewed_at': (semantic.get('reviewer') or {}).get('reviewed_at'),
                'review_blocked_at': update.get('first_recorded_at'), 'review_integrity_verified': not updates['integrity_issues'],
                'archived_at': doc['known_at'], 'source_publication_timestamp': None,
                'report_digest_id': version, 'claim_external_id': key,
                'value': claim.get('value'), 'unit': claim.get('unit'), 'asof': claim.get('asof'),
                'period_text': claim.get('period_text'), 'horizon': claim.get('horizon'),
                'horizon_start': claim.get('horizon_start'), 'horizon_end': claim.get('horizon_end'),
                'condition': claim.get('condition'), 'metric_category': claim.get('metric_category'),
                'measure_type': claim.get('measure_type'), 'direction': claim.get('direction'),
                'price_direction': claim.get('price_direction'), 'raw_value_text': claim.get('raw_value_text'),
                'attribution_kind': claim.get('attribution_kind'), 'assertion_role': claim.get('assertion_role'),
                **groups.get((version, key), {}),
            })
            coverage[kind] += int(latest)
            edge(report, c, 'contains_assertion', 'reported')
            for field, role in (('subject_mention_ids', 'subject'), ('metric_mention_ids', 'metric'),
                                ('attribution_mention_ids', 'attribution')):
                for ref in claim.get(field, []):
                    edge(c, mentions[ref], role, 'reported')
            for ref in claim.get('source_ids', []):
                edge(c, sources[ref], 'cites_source', 'reported')
            for ref in claim.get('evidence_ids', []):
                fields = [name for name, refs in claim.get('field_evidence', {}).items() if ref in refs]
                edge(c, proof_nodes[ref], 'supported_by', 'report_evidence', details={'fields': fields})
            slots = {confirmed.get(ref) for ref in claim.get('subject_mention_ids', [])} - {None}
            block = METRIC_BLOCKS.get(claim.get('metric_category'))
            if len(slots) == 1 and (slot := (next(iter(slots)), block)) in blocks:
                edge(c, blocks[slot], 'research_evidence_for', 'mapped_research')
                coverage['assertions_linked_to_model'] += int(latest)
            if relation := claim.get('relation'):
                coverage['author_relations'] += int(latest)
                for actor in relation['actor_mention_ids']:
                    for target in relation['target_mention_ids']:
                        edge(mentions[actor], mentions[target], relation['relation_type'], 'author_relation',
                             occurrence=c, details={'assertion': c, 'literal_predicate': relation['predicate_text'],
                                 'modality': relation['modality'], 'modality_text': relation.get('modality_text'),
                                 'qualifier_text': relation.get('qualifier_text'),
                                 'field_proof_nodes': {name: [proof_nodes[i] for i in refs]
                                                       for name, refs in relation['field_evidence'].items()}})
    return {'version': 'report-industry-graph-v2', 'model': model,
            'nodes': sorted(nodes.values(), key=lambda x: x['node_id']),
            'edges': sorted(edges.values(), key=lambda x: x['edge_id']), 'coverage': dict(coverage)}


def decimal_text(value):
    if value is None or str(value).strip() in ('', '-', '--', '—'):
        return None
    parsed = Decimal(str(value).replace(',', ''))
    if not parsed.is_finite():
        raise ValueError('Nonfinite exchange value')
    return format(parsed, 'f')


def checked_source(raw_path, expected_sha, verified):
    if raw_path not in verified:
        actual = sha256(local_path(raw_path))
        if actual != expected_sha:
            raise ValueError('Archived exchange snapshot changed')
        verified[raw_path] = actual
    elif verified[raw_path] != expected_sha:
        raise ValueError('Conflicting exchange source signatures')


def load_market(connection):
    verified = {}
    quotes = []
    observed_keys = set()
    for row in connection.execute("""
        SELECT id, variety, trade_date, contract, open_price, close_price, settlement_price,
               volume, open_interest, source_url, raw_snapshot_path, raw_snapshot_sha256, payload
        FROM ima_reports.analysis_gfex_contract_daily
        WHERE variety IN ('si', 'ps')
        ORDER BY variety, trade_date, contract, id
    """):
        key = (row['variety'], row['trade_date'], row['contract'])
        if key in observed_keys:
            raise ValueError('Conflicting official contract-day rows require reconciliation')
        observed_keys.add(key)
        checked_source(row['raw_snapshot_path'], row['raw_snapshot_sha256'], verified)
        literal = row['payload']['selected_row']
        values = {field: decimal_text(row[field]) for field in QUOTES}
        if any(values[field] != decimal_text(literal.get(original)) for field, original in QUOTES.items()):
            raise ValueError('Stored quote differs from the selected exchange value')
        quotes.append({
            'input_id': 'quote:' + str(row['id']), 'commodity': row['variety'],
            'trade_date': row['trade_date'].isoformat(), 'contract': row['contract'], **values,
            'source_url': row['source_url'], 'raw_path': row['raw_snapshot_path'],
            'source_sha256': row['raw_snapshot_sha256'], 'retrieved_at': row['payload'].get('retrieved_at'),
        })

    receipts = []
    definitions = {row['code']: row for row in list_series(connection)}
    for variety in ('si', 'ps'):
        series = read_series(definitions['gfex_' + variety + '_warehouse_receipts']['id'], connection)
        for point in series['points']:
            if point['status'] != 'observed' or point['correction_history']:
                continue
            variants = [row for row in point['variants'] if row['active']]
            if len(variants) != 1 or variants[0]['value'] != point['value']:
                raise ValueError('Warehouse observation is ambiguous')
            value = variants[0]
            citations = [c for c in value['citations'] if c['status'] == 'active']
            sources = []
            for c in citations:
                checked_source(c['raw_snapshot_path'], c['raw_snapshot_sha256'], verified)
                if c['unit'] != '手' or c['variety'] != variety or c['measure_kind'] != 'warehouse_receipts':
                    raise ValueError('Unexpected warehouse receipt scope')
                sources.append({k: c.get(k) for k in ['source_url', 'raw_snapshot_path',
                    'raw_snapshot_sha256', 'retrieved_at', 'citation_id']})
            receipts.append({'input_id': 'warehouse:' + value['id'], 'commodity': variety,
                             'trade_date': point['date'], 'lots': value['value'], 'sources': sources})
    return quotes, receipts


def refresh_recent(folder, through, quotes, receipts):
    """Fill only later exchange sessions and cache request receipts beside the raw bytes."""
    from .public_sources import fetch

    folder.mkdir(parents=True, exist_ok=True)
    start = {v: max(row['trade_date'] for row in quotes if row['commodity'] == v) for v in ('si', 'ps')}
    if not all(0 <= (through - date.fromisoformat(d)).days <= 31 for d in start.values()):
        raise ValueError('The recent refresh is limited to the next 31 calendar days')

    def obtain(key, url, params=None):
        path = folder / (key + '.json')
        if path.exists():
            receipt = read_json(path)
            if receipt['url'] != url or receipt['parameters'] != params:
                raise ValueError('Archived exchange request identity changed')
            content = local_path(receipt['raw_path']).read_bytes()
            if hashlib.sha256(content).hexdigest() != receipt['content_sha256']:
                raise ValueError('Archived exchange request bytes changed')
        else:
            content, receipt = fetch(url, params)
            write_json(path, receipt)
        return content, receipt

    new_quotes, new_receipts = [], []
    expected = set()
    for variety in ('si', 'ps'):
        url = f'http://www.gfex.com.cn/gfex/gfexfile/history/{variety.upper()}FUTURES{through.year}.csv'
        raw, meta = obtain(f'quotes_{variety}_{through.year}', url)
        lines = raw.decode('utf-8-sig').splitlines()
        if not lines or not lines[0].startswith('广州期货交易所期货历史行情表'):
            raise ValueError('Unexpected exchange annual CSV header')
        rows = csv.DictReader(lines[1:])
        if not {'交易日期', '合约代码', '品种名称', *QUOTES.values()} <= set(rows.fieldnames or []):
            raise ValueError('Incomplete exchange annual CSV columns')
        keys = set()
        for row in rows:
            compact, contract = row['交易日期'], row['合约代码']
            if not compact or len(compact) != 8 or not compact.isdecimal() or not contract:
                continue
            day = date(int(compact[:4]), int(compact[4:6]), int(compact[6:])).isoformat()
            if day <= start[variety] or day > through.isoformat():
                continue
            if not contract.startswith(variety) or row['品种名称'] != PRODUCTS[variety]:
                raise ValueError('Exchange quotation has an unexpected variety')
            if (day, contract) in keys:
                raise ValueError('Duplicate contract/date in refreshed exchange CSV')
            keys.add((day, contract))
            expected.add((variety, day))
            values = {field: decimal_text(row[original]) for field, original in QUOTES.items()}
            if values['settlement_price'] is None:
                continue
            point = {'commodity': variety, 'trade_date': day, 'contract': contract, **values,
                     'source_url': url, 'raw_path': meta['raw_path'], 'source_sha256': meta['content_sha256'],
                     'retrieved_at': meta['retrieved_at']}
            new_quotes.append({'input_id': 'quote:' + identity(point), **point})
    gaps = []
    for day in sorted({d for _, d in expected}):
        raw, meta = obtain('warehouse_' + day, WAREHOUSE_URL,
                          {'gen_date': day.replace('-', ''), 'variety': ''})
        result = json.loads(raw)
        if result.get('code') not in (0, '0') or not isinstance(result.get('data'), list):
            raise ValueError('Invalid official warehouse reply')
        for variety in ('si', 'ps'):
            if (variety, day) not in expected:
                continue
            rows = [r for r in result['data'] if r.get('varietyOrder') == variety]
            totals = [r for r in rows if str(r.get('variety', '')).endswith('小计')]
            details = [r for r in rows if not str(r.get('variety', '')).endswith('小计')]
            if not totals:
                gaps.append({'commodity': variety, 'trade_date': day, 'reason': 'no_official_subtotal'})
                continue
            if len(totals) != 1 or not details or any(r.get('wbillQty') is None for r in details):
                raise ValueError('Warehouse source missing a unique subtotal or details')
            lots = Decimal(str(totals[0]['wbillQty']))
            if lots < 0 or lots != lots.to_integral_value() or sum(Decimal(str(r['wbillQty'])) for r in details) != lots:
                raise ValueError('Official warehouse subtotal does not match detail rows')
            point = {
                'commodity': variety, 'trade_date': day, 'lots': str(lots),
                'sources': [{**meta, 'selected_subtotal': totals[0], 'detail_rows': len(details), 'unit': '手'}],
            }
            new_receipts.append({'input_id': 'warehouse:' + identity(point), **point})
    return new_quotes, new_receipts, {'previous_end': start, 'requested_through': through.isoformat(),
        'new_contract_days': len(new_quotes), 'new_warehouse_points': len(new_receipts), 'missing': gaps}
