"""Explicit fundamentals maintenance, revisions, export and deterministic SVG.

Extracted candidates remain in their immutable run payload until a reviewer
explicitly promotes them. No keyword or chart-title heuristic merges series.
"""
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
import csv
import hashlib
import html
import io
import json
from pathlib import Path
import re
import uuid

from .storage import AnalysisStore, NAMESPACE, ROOT, canonical, project_path

DIMENSIONS = ('subject', 'region', 'grade', 'scope', 'frequency', 'method')
EMPTY_VALUES = {'', 'unknown', 'unspecified', 'null', 'none', '未知', '不明', '待确认'}


def _required(value, label):
    if not isinstance(value, str) or value.strip().lower() in EMPTY_VALUES:
        raise ValueError(label + ' must be explicit; unknown dimensions remain candidates')
    return value.strip()


def decimal_value(value):
    if isinstance(value, (float, bool)) or value is None:
        raise ValueError('Use a decimal string, Decimal or integer, never a binary float')
    try:
        result = Decimal(value)
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError('Invalid decimal value') from None
    if not result.is_finite():
        raise ValueError('Observation values must be finite')
    return result


def _date(value):
    if isinstance(value, datetime):
        raise ValueError('Statistical period requires an ISO calendar date')
    return value if isinstance(value, date) else date.fromisoformat(value)


def _timestamp(value):
    if value is None:
        return None
    result = value if isinstance(value, datetime) else datetime.fromisoformat(value.replace('Z', '+00:00'))
    if result.tzinfo is None:
        raise ValueError('Publication timestamp must include timezone; do not invent historical availability')
    return result


def _series_identity(series):
    return {key: series[key] for key in ('metric_code', 'unit', 'dimensions', 'source',
                                         'standardization_level', 'comparability')}


def _candidate_claim_identity(candidate, claim, *, subject, claim_metric, scope, source):
    """Check literal source identity; semantic metric-code mapping is audited separately."""
    for value, label in ((subject, 'subject'), (claim_metric, 'claim_metric'),
                         (scope, 'scope'), (source, 'source')):
        _required(value, 'mapping.' + label)
    if claim_metric != claim.get('metric') or scope != claim.get('scope') or source != claim.get('source'):
        raise ValueError('Mapping metric/scope/source differs from the verified source claim')
    if candidate['dimensions'].get('subject') != subject or candidate['dimensions'].get('scope') != scope:
        raise ValueError('Mapping commodity/scope differs from the proposed series')
    if candidate['source'].get('publisher') != source:
        raise ValueError('Mapping original source differs from the proposed series')
    claim_subject = claim.get('dimensions', {}).get('subject')
    if claim_subject is not None and claim_subject != subject:
        raise ValueError('Mapping commodity differs from the verified claim')
    normalize = lambda text: re.sub(r'\s+', '', text)
    if claim_subject is None and normalize(subject) not in normalize(claim['text']):
        raise ValueError('Commodity is not explicit in the verified claim; obtain an independently reviewed typed claim')
    return {'subject': subject, 'metric': claim_metric, 'scope': scope, 'source': source}


class FundamentalsStore(AnalysisStore):
    def approve_claim_series_mapping(self, run_id, candidate_id, *, actor, reason,
                                     subject, claim_metric, scope, source):
        """Record explicit reviewer approval of a source claim -> full series identity.

        This separate review step is required even when a numeric claim and a
        candidate say ``verified``. It does not publish an observation. The actor
        is the authenticated local operator/reviewer represented by this call.
        """
        from psycopg.rows import dict_row
        from psycopg.types.json import Jsonb
        _required(actor, 'mapping.actor')
        _required(reason, 'mapping.reason')
        run = self.read_run(run_id)
        if not run:
            raise ValueError('Unknown analysis run')
        payload = run['payload']
        candidate = next((c for c in payload.get('fundamentals_candidates', []) if c.get('id') == candidate_id), None)
        if not candidate or candidate.get('status') != 'verified':
            raise ValueError('Mapping needs an existing verified candidate')
        claim = next((c for c in payload.get('claims', []) if c['id'] == candidate.get('claim_id')), None)
        record = payload.get('provenance', {}).get('reviewer_record', {})
        if (not claim or claim.get('status') != 'verified' or record.get('status') != 'reviewed'
                or claim['id'] not in record.get('reviewed_claim_ids', [])):
            raise ValueError('Mapping needs an independently reviewed source claim')
        claim_identity = _candidate_claim_identity(candidate, claim, subject=subject,
            claim_metric=claim_metric, scope=scope, source=source)
        if not set(candidate.get('evidence_ids', [])).issubset(claim.get('evidence_ids', [])):
            raise ValueError('Mapping evidence must belong to the reviewed claim')
        claim_id = uuid.uuid5(uuid.UUID(str(run_id)), 'claims:' + claim['id'])
        with self.session() as connection, connection.cursor(row_factory=dict_row) as cursor:
            store = FundamentalsStore(connection)
            metric_code = store.register_metric(candidate['metric'])
            series_id = store.register_series({**candidate, 'metric_code': metric_code})
            cursor.execute('SELECT * FROM ima_reports.analysis_series WHERE id=%s', (series_id,))
            identity = {'claim_identity': claim_identity, 'series_identity': _series_identity(cursor.fetchone())}
            mapping_id = uuid.uuid5(NAMESPACE, 'mapping:' + str(claim_id) + ':' + candidate_id + ':' + series_id)
            evidence_ids = [str(uuid.uuid5(uuid.UUID(str(run_id)), 'evidence:' + key))
                            for key in candidate['evidence_ids']]
            cursor.execute('''INSERT INTO ima_reports.analysis_claim_series_mappings
                (id,run_id,claim_id,candidate_id,series_id,identity,actor,reason,evidence_ids)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING''',
                (mapping_id, run_id, claim_id, candidate_id, series_id, Jsonb(identity), actor, reason, Jsonb(evidence_ids)))
            cursor.execute('SELECT identity FROM ima_reports.analysis_claim_series_mappings WHERE id=%s', (mapping_id,))
            if cursor.fetchone()['identity'] != identity:
                raise ValueError('An existing mapping has a different immutable identity')
        return {'mapping_id': str(mapping_id), 'series_id': series_id, 'candidate_id': candidate_id}

    def register_metric(self, metric):
        from psycopg.types.json import Jsonb
        fields = [_required(metric.get(key), 'metric.' + key)
                  for key in ('code', 'name', 'definition', 'standard_unit')]
        with self.session() as connection:
            connection.execute('''INSERT INTO ima_reports.analysis_metrics
                (code,name,definition,standard_unit,metadata) VALUES (%s,%s,%s,%s,%s)
                ON CONFLICT DO NOTHING''', (*fields, Jsonb(metric.get('metadata', {}))))
            from psycopg.rows import dict_row
            with connection.cursor(row_factory=dict_row) as cursor:
                cursor.execute('SELECT code,name,definition,standard_unit FROM ima_reports.analysis_metrics WHERE code=%s', (fields[0],))
                row = cursor.fetchone()
                if list(row.values()) != fields:
                    raise ValueError('Existing metric definition differs; use a new definition code or audited maintenance')
        return fields[0]

    def register_series(self, series):
        from psycopg.types.json import Jsonb
        metric = _required(series.get('metric_code'), 'metric_code')
        unit = _required(series.get('unit'), 'unit')
        dimensions, source = series.get('dimensions', {}), series.get('source', {})
        if not isinstance(dimensions, dict) or not isinstance(source, dict):
            raise ValueError('Series dimensions and source must be objects')
        level = series.get('standardization_level', 'fully_standardized')
        comparability = series.get('comparability', 'unverified')
        if level not in {'source_scoped', 'fully_standardized'} or comparability not in {'verified', 'unverified'}:
            raise ValueError('Unknown standardization or comparability status')
        if level == 'source_scoped' and comparability != 'unverified':
            raise ValueError('Source-scoped series cannot assert verified comparability')
        for key in DIMENSIONS:
            if key not in dimensions:
                raise ValueError('Missing dimension key; preserve unknown source dimensions as explicit null')
            if level == 'fully_standardized' or key in {'subject', 'scope'}:
                _required(dimensions.get(key), 'dimensions.' + key)
            elif dimensions[key] is not None:
                _required(dimensions[key], 'dimensions.' + key)
        for key in ('publisher', 'dataset'):
            _required(source.get(key), 'source.' + key)
        # Additional dimensions (currency, tax, contract etc.) also form identity.
        identity = {'metric_code': metric, 'unit': unit, 'dimensions': dimensions, 'source': source,
                    'standardization_level': level, 'comparability': comparability}
        fingerprint = hashlib.sha256(canonical(identity).encode()).hexdigest()
        series_id = uuid.uuid5(NAMESPACE, 'series:' + fingerprint)
        with self.session() as connection:
            from psycopg.rows import dict_row
            with connection.cursor(row_factory=dict_row) as cursor:
                cursor.execute('SELECT standard_unit FROM ima_reports.analysis_metrics WHERE code=%s', (metric,))
                metric_row = cursor.fetchone()
                if not metric_row or metric_row['standard_unit'] != unit:
                    raise ValueError('Series unit must match its explicitly registered metric standard unit')
            connection.execute('''INSERT INTO ima_reports.analysis_series
                (id,fingerprint,metric_code,unit,dimensions,source,standardization_level,comparability)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING''',
                (series_id, fingerprint, metric, unit, Jsonb(dimensions), Jsonb(source), level, comparability))
        return str(series_id)

    def add_observation(self, observation):
        """Add a value/citation without overwriting a conflict or manual selection.

        Distinct receipt events retain publication and knowledge times even when
        their numeric value reuses an earlier A in an A -> B -> A sequence.
        """
        from psycopg.rows import dict_row
        from psycopg.types.json import Jsonb
        series_id = uuid.UUID(str(observation['series_id']))
        value = decimal_value(observation['value'])
        raw = str(observation.get('raw_value', observation['value']))
        decimal_value(raw)
        raw_unit = _required(observation.get('raw_unit'), 'raw_unit')
        start, end = _date(observation['period_start']), _date(observation['period_end'])
        if end < start:
            raise ValueError('Statistical period ends before it starts')
        kind = observation.get('kind', 'observation')
        if kind not in {'observation', 'estimate', 'forecast'}:
            raise ValueError('Only observation, estimate and forecast can form a numeric series')
        context = observation.get('context', {})
        if kind == 'forecast':
            for key in ('formed_at', 'scenario', 'author'):
                _required(context.get(key), 'forecast.' + key)
            _timestamp(context['formed_at'])
        quality = observation.get('quality_kind', 'source_exact')
        if quality not in {'source_exact', 'digitized_estimate', 'manual_judgment'}:
            raise ValueError('Unknown numerical evidence quality')
        origin = observation.get('origin', 'report')
        if origin not in {'report', 'manual', 'source'}:
            raise ValueError('Unknown observation origin')
        actor, reason = observation.get('actor'), observation.get('reason')
        if origin == 'manual':
            _required(actor, 'manual.actor')
            _required(reason, 'manual.reason')
        source_available_at = _timestamp(observation.get('source_available_at'))
        evidence_ids = sorted({str(uuid.UUID(str(v))) for v in observation.get('evidence_ids', [])})
        claim_id = observation.get('claim_id')
        if origin == 'report' and (not evidence_ids or not claim_id):
            raise ValueError('Report observations need a verified claim and direct evidence')
        if not evidence_ids:
            _required(observation.get('source_reference'), 'source_reference')
        if quality == 'digitized_estimate':
            if not observation.get('digitization_method') or not observation.get('error_bounds'):
                raise ValueError('Digitized values require calibration method and error bounds')
        receipt = {**observation, 'series_id': str(series_id), 'value': str(value),
                   'evidence_ids': evidence_ids, 'source_available_at': str(source_available_at) if source_available_at else None}
        receipt = json.loads(canonical(receipt))
        event_fingerprint = hashlib.sha256(canonical(receipt).encode()).hexdigest()
        with self.session() as connection, connection.cursor(row_factory=dict_row) as cursor:
            # This serializes competing writes for a series, including first slots.
            cursor.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ('analysis.series:' + str(series_id),))
            cursor.execute('SELECT * FROM ima_reports.analysis_series WHERE id=%s', (series_id,))
            series = cursor.fetchone()
            if not series:
                raise ValueError('Unknown fundamentals series')
            if raw_unit != series['unit']:
                conversion = observation.get('conversion', {})
                if not all(conversion.get(key) for key in ('factor', 'version', 'source')):
                    raise ValueError('Different raw/standard units require an explicit sourced conversion')
                if decimal_value(raw) * decimal_value(conversion['factor']) != value:
                    raise ValueError('Converted value does not match the documented exact factor')
            elif decimal_value(raw) != value:
                raise ValueError('Same-unit raw and standard values disagree')
            if claim_id:
                cursor.execute('SELECT run_id,status,payload FROM ima_reports.analysis_claims WHERE id=%s', (claim_id,))
                claim = cursor.fetchone()
                if not claim or claim['status'] != 'verified':
                    raise ValueError('Fundamentals promotion needs an existing verified claim')
                payload = claim['payload']
                # A claim citation is never a license to change its semantic
                # target, even if a caller labels the write manual/source.
                # Independent manual entries without claim_id keep their own
                # actor/reason/source-reference review path.
                if claim_id:
                    cursor.execute('''SELECT identity,evidence_ids FROM ima_reports.analysis_claim_series_mappings
                        WHERE claim_id=%s AND series_id=%s''', (claim_id, series_id))
                    mappings = cursor.fetchall()
                    expected_series = _series_identity(series)
                    valid_mapping = False
                    for mapping in mappings:
                        identity = mapping['identity']
                        ci = identity['claim_identity']
                        if (identity['series_identity'] == expected_series
                                and ci['subject'] == series['dimensions']['subject']
                                and ci['metric'] == payload.get('metric')
                                and ci['scope'] == payload.get('scope') == series['dimensions']['scope']
                                and ci['source'] == payload.get('source') == series['source']['publisher']
                                and set(evidence_ids).issubset(mapping['evidence_ids'])):
                            valid_mapping = True
                            break
                    if not valid_mapping:
                        raise ValueError('Report observation lacks an independently reviewed matching commodity/metric/scope/source-to-series identity mapping')
                if payload.get('kind') != kind or decimal_value(payload.get('value')) != decimal_value(raw):
                    raise ValueError('Claim kind/value differs from promoted observation')
                if payload.get('unit') != raw_unit or payload.get('period_start') != str(start) or payload.get('period_end') != str(end):
                    raise ValueError('Claim unit/statistical period differs from promoted observation')
                cursor.execute('SELECT evidence_id FROM ima_reports.analysis_claim_evidence WHERE claim_id=%s', (claim_id,))
                linked = {str(row['evidence_id']) for row in cursor.fetchall()}
                if not evidence_ids or not set(evidence_ids).issubset(linked):
                    raise ValueError('Observation evidence must belong to its verified claim and run')
            elif evidence_ids:
                cursor.execute('SELECT id FROM ima_reports.analysis_evidence WHERE id=ANY(%s::uuid[])', (evidence_ids,))
                if len(cursor.fetchall()) != len(evidence_ids):
                    raise ValueError('Unknown source evidence')
            cursor.execute('''SELECT observation_id FROM ima_reports.analysis_observation_events WHERE fingerprint=%s''',
                           (event_fingerprint,))
            prior_event = cursor.fetchone()
            if prior_event:
                return {'observation_id': prior_event['observation_id'], 'reused': True, 'event_reused': True}
            cursor.execute('''INSERT INTO ima_reports.analysis_observation_slots
                (series_id,period_start,period_end,kind,context) VALUES (%s,%s,%s,%s,%s)
                ON CONFLICT DO NOTHING''', (series_id, start, end, kind, Jsonb(context)))
            cursor.execute('''SELECT * FROM ima_reports.analysis_observation_slots
                WHERE series_id=%s AND period_start=%s AND period_end=%s AND kind=%s AND context=%s FOR UPDATE''',
                (series_id, start, end, kind, Jsonb(context)))
            slot = cursor.fetchone()
            if observation.get('supersedes_id'):
                cursor.execute('SELECT slot_id FROM ima_reports.analysis_observation_versions WHERE id=%s',
                               (observation['supersedes_id'],))
                previous = cursor.fetchone()
                if not previous or previous['slot_id'] != slot['id']:
                    raise ValueError('A revision can only supersede a version in the same series, period and kind')
            cursor.execute('''SELECT * FROM ima_reports.analysis_observation_versions
                WHERE slot_id=%s ORDER BY version''', (slot['id'],))
            versions = cursor.fetchall()
            same = next((v for v in versions if v['value'] == value and v['quality_kind'] == quality), None)
            if same:
                observation_id = same['id']
            else:
                cursor.execute('''INSERT INTO ima_reports.analysis_observation_versions
                    (slot_id,version,value,raw_value,raw_unit,quality_kind,origin,provenance,source_available_at,supersedes_id)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id''',
                    (slot['id'], len(versions) + 1, value, raw, raw_unit, quality, origin,
                     Jsonb(receipt), source_available_at, observation.get('supersedes_id')))
                observation_id = cursor.fetchone()['id']
            for evidence_id in evidence_ids:
                cursor.execute('''INSERT INTO ima_reports.analysis_observation_citations
                    (observation_id,evidence_id,claim_id) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING''',
                    (observation_id, evidence_id, claim_id))
            correction = bool(observation.get('select_current'))
            if correction and origin != 'manual':
                raise ValueError('Explicit current-value selection requires audited manual maintenance')
            if correction:
                cursor.execute('''UPDATE ima_reports.analysis_observation_slots
                    SET selected_version_id=%s,manual_locked=true WHERE id=%s''', (observation_id, slot['id']))
                cursor.execute('''UPDATE ima_reports.analysis_conflicts SET status='manual_selected' WHERE slot_id=%s''', (slot['id'],))
                cursor.execute('''INSERT INTO ima_reports.analysis_reviews
                    (entity_type,entity_id,action,actor,reason,payload) VALUES ('observation_slot',%s,'select_current',%s,%s,%s)''',
                    (str(slot['id']), actor, reason, Jsonb({'previous': slot['selected_version_id'], 'selected': observation_id})))
            elif not versions:
                cursor.execute('UPDATE ima_reports.analysis_observation_slots SET selected_version_id=%s WHERE id=%s',
                               (observation_id, slot['id']))
            elif not same:
                cursor.execute('''INSERT INTO ima_reports.analysis_conflicts(slot_id,observation_id,reason)
                    VALUES (%s,%s,'Different value or evidence quality; explicit review required') ON CONFLICT DO NOTHING''',
                    (slot['id'], observation_id))
                if not slot['manual_locked']:
                    cursor.execute('UPDATE ima_reports.analysis_observation_slots SET selected_version_id=NULL WHERE id=%s', (slot['id'],))
            event_type = ('manual_correction' if correction else 'first_receipt' if not versions else
                          'revision_receipt' if any(v['value'] != value for v in versions) else 'additional_citation')
            cursor.execute('''INSERT INTO ima_reports.analysis_observation_events
                (fingerprint,observation_id,event_type,source_available_at,provenance) VALUES (%s,%s,%s,%s,%s)''',
                (event_fingerprint, observation_id, event_type, source_available_at, Jsonb(receipt)))
            return {'observation_id': observation_id, 'slot_id': slot['id'], 'reused': same is not None,
                    'event_reused': False, 'event_type': event_type,
                    'conflict': bool(versions and not same and not correction),
                    'manual_protected': slot['manual_locked'] and not correction}

    def promote_candidate(self, run_id, candidate_id):
        """Explicit promotion; incomplete dimensions raise while candidate is kept."""
        run = self.read_run(run_id)
        if not run:
            raise ValueError('Unknown analysis run')
        payload = run['payload']
        candidate = next((c for c in payload.get('fundamentals_candidates', []) if c.get('id') == candidate_id), None)
        if candidate is None:
            raise ValueError('Unknown fundamentals candidate')
        claim_key = candidate.get('claim_id')
        claim = next((c for c in payload.get('claims', []) if c['id'] == claim_key), None)
        if not claim or claim.get('status') != 'verified' or candidate.get('status') != 'verified':
            raise ValueError('Candidate and its supporting claim require explicit verification')
        # A single transaction covers dictionary, series, observation and citation.
        with self.session() as connection:
            store = FundamentalsStore(connection)
            metric_code = store.register_metric(candidate['metric'])
            series_id = store.register_series({**candidate, 'metric_code': metric_code})
            evidence_ids = [str(uuid.uuid5(uuid.UUID(str(run_id)), 'evidence:' + key))
                            for key in candidate.get('evidence_ids', [])]
            result = store.add_observation({**candidate, 'series_id': series_id, 'origin': 'report',
                                           'claim_id': str(uuid.uuid5(uuid.UUID(str(run_id)), 'claims:' + claim_key)),
                                           'evidence_ids': evidence_ids})
        return {**result, 'series_id': series_id, 'metric_code': metric_code}

    def create_chart_template(self, chart):
        from psycopg.rows import dict_row
        from psycopg.types.json import Jsonb
        code = _required(chart.get('code'), 'chart.code')
        version = chart.get('version', 1)
        if isinstance(version, bool) or not isinstance(version, int) or version < 1:
            raise ValueError('Chart version must be a positive integer')
        title = _required(chart.get('title'), 'chart.title')
        config = chart.get('config', {})
        bindings = chart.get('bindings', [])
        if not bindings:
            raise ValueError('A chart template needs at least one explicit series binding')
        with self.session() as connection, connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute('''INSERT INTO ima_reports.analysis_chart_templates(code,version,title,config)
                VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING''', (code, version, title, Jsonb(config)))
            cursor.execute('SELECT title,config FROM ima_reports.analysis_chart_templates WHERE code=%s AND version=%s', (code, version))
            if cursor.fetchone() != {'title': title, 'config': config}:
                raise ValueError('Chart configuration is immutable; increment its version')
            expected = []
            for binding in bindings:
                axis = binding.get('axis', 'left')
                if axis not in {'left', 'right'}:
                    raise ValueError('Chart axis must be left or right')
                entry = (str(uuid.UUID(binding['series_id'])), binding.get('panel', 'main'), axis,
                         _required(binding.get('label'), 'binding.label'))
                expected.append(entry)
                cursor.execute('''INSERT INTO ima_reports.analysis_chart_bindings
                    (chart_code,chart_version,series_id,panel,axis,label) VALUES (%s,%s,%s,%s,%s,%s)
                    ON CONFLICT DO NOTHING''', (code, version, *entry))
            cursor.execute('''SELECT series_id,panel,axis,label FROM ima_reports.analysis_chart_bindings
                WHERE chart_code=%s AND chart_version=%s''', (code, version))
            actual = [(str(row['series_id']), row['panel'], row['axis'], row['label']) for row in cursor.fetchall()]
            if sorted(actual) != sorted(expected):
                raise ValueError('Chart bindings are immutable; increment its version')
        return {'code': code, 'version': version}

    def match_report_chart(self, report_chart_id, chart_code, chart_version, *, rationale, status='candidate'):
        from psycopg.rows import dict_row
        _required(rationale, 'chart match rationale')
        if status not in {'candidate', 'verified', 'rejected'}:
            raise ValueError('Unknown chart match status')
        with self.session() as connection, connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute('''INSERT INTO ima_reports.analysis_chart_matches
                (report_chart_id,chart_code,chart_version,status,rationale) VALUES (%s,%s,%s,%s,%s)
                ON CONFLICT DO NOTHING''', (report_chart_id, chart_code, chart_version, status, rationale))
            cursor.execute('''SELECT status,rationale FROM ima_reports.analysis_chart_matches
                WHERE report_chart_id=%s AND chart_code=%s AND chart_version=%s''',
                (report_chart_id, chart_code, chart_version))
            if cursor.fetchone() != {'status': status, 'rationale': rationale}:
                raise ValueError('Existing chart match requires audited maintenance to change')

    def export_series(self, series_id, *, as_of=None):
        """Return all values, conflicts, citations and receipt events, including gaps.

        as_of filters by system knowledge time. It never asserts that the system
        knew a report before ingestion merely because that report has an old date.
        Current selection is omitted in historical queries to avoid future review
        decisions leaking into a past view.
        """
        from psycopg.rows import dict_row
        cutoff = _timestamp(as_of) if as_of else None
        with self.session() as connection, connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute('''SELECT s.*,m.name AS metric_name,m.definition FROM ima_reports.analysis_series s
                JOIN ima_reports.analysis_metrics m ON m.code=s.metric_code WHERE s.id=%s''', (series_id,))
            series = cursor.fetchone()
            if not series:
                raise ValueError('Unknown series')
            cursor.execute('''SELECT v.*,s.period_start,s.period_end,s.kind,s.context,s.selected_version_id,s.manual_locked
                FROM ima_reports.analysis_observation_versions v
                JOIN ima_reports.analysis_observation_slots s ON s.id=v.slot_id
                WHERE s.series_id=%s AND (%s::timestamptz IS NULL OR v.known_at<=%s)
                ORDER BY s.period_start,s.period_end,v.version''', (series_id, cutoff, cutoff))
            values = cursor.fetchall()
            for item in values:
                selected = item.pop('selected_version_id')
                item['selected'] = item['id'] == selected if cutoff is None else False
                if cutoff is not None:
                    item.pop('manual_locked')  # Current review state is not historical knowledge.
                cursor.execute('''SELECT c.evidence_id,c.claim_id,c.established_at,e.run_id,e.page_number,e.quote,e.bbox,r.sha256
                    FROM ima_reports.analysis_observation_citations c
                    JOIN ima_reports.analysis_evidence e ON e.id=c.evidence_id
                    JOIN ima_reports.analysis_runs r ON r.id=e.run_id
                    WHERE c.observation_id=%s AND (%s::timestamptz IS NULL OR c.established_at<=%s)
                    AND (%s::timestamptz IS NULL OR r.created_at<=%s)''',
                    (item['id'], cutoff, cutoff, cutoff, cutoff))
                item['citations'] = cursor.fetchall()
                cursor.execute('''SELECT * FROM ima_reports.analysis_observation_events
                    WHERE observation_id=%s AND (%s::timestamptz IS NULL OR known_at<=%s) ORDER BY known_at,fingerprint''',
                    (item['id'], cutoff, cutoff))
                item['events'] = cursor.fetchall()
            cursor.execute('''SELECT * FROM ima_reports.analysis_claim_series_mappings
                WHERE series_id=%s AND (%s::timestamptz IS NULL OR reviewed_at<=%s) ORDER BY reviewed_at,id''',
                (series_id, cutoff, cutoff))
            mappings = cursor.fetchall()
        return json.loads(canonical({'series': series, 'observations': values,
                                     'identity_mappings': mappings, 'as_of': cutoff}))

    def export_csv(self, series_id, path):
        output = project_path(path, must_exist=False)
        output.parent.mkdir(parents=True, exist_ok=True)
        exported = self.export_series(series_id)
        series = exported['series']
        rows = exported['observations']
        metadata = {'series_id': str(series_id), 'metric_name': series['metric_name'],
                    'standard_unit': series['unit'], 'standardization_level': series['standardization_level'],
                    'comparability': series['comparability'], 'source_publisher': series['source']['publisher'],
                    'source_dataset': series['source']['dataset'], **series['dimensions'],
                    'identity_mapping_ids': canonical([m['id'] for m in exported['identity_mappings']]),
                    'source_scope_notice': ('仅限研报转述口径；样本或方法未完全核对，可比性尚未验证。'
                                            if series['standardization_level'] == 'source_scoped' else '')}
        fields = list(metadata) + ['id', 'period_start', 'period_end', 'kind', 'value', 'raw_value', 'raw_unit',
                  'quality_kind', 'version', 'selected', 'manual_locked', 'known_at', 'source_available_at', 'evidence_ids']
        with output.open('w', encoding='utf-8', newline='') as stream:
            writer = csv.DictWriter(stream, fieldnames=fields, extrasaction='ignore')
            writer.writeheader()
            writer.writerows({**metadata, **row, 'evidence_ids': canonical([c['evidence_id'] for c in row['citations']])}
                             for row in rows)
        return str(output.relative_to(ROOT))

    def chart_data(self, code, version=1, *, as_of=None, record_snapshot=True):
        from psycopg.rows import dict_row
        from psycopg.types.json import Jsonb
        with self.session() as connection, connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute('SELECT * FROM ima_reports.analysis_chart_templates WHERE code=%s AND version=%s', (code, version))
            template = cursor.fetchone()
            if not template:
                raise ValueError('Unknown chart template')
            cursor.execute('''SELECT * FROM ima_reports.analysis_chart_bindings
                WHERE chart_code=%s AND chart_version=%s ORDER BY panel,axis,label,series_id''', (code, version))
            bindings = cursor.fetchall()
            store = FundamentalsStore(connection)
            data = []
            for binding in bindings:
                exported = store.export_series(binding['series_id'], as_of=as_of)
                all_values = exported['observations']
                if as_of:
                    # A historical knowledge snapshot exposes all known versions;
                    # ambiguity is kept as a gap rather than resolved using later review.
                    groups = {}
                    for point in all_values:
                        groups.setdefault(point['slot_id'], []).append(point)
                    points = [group[0] for group in groups.values() if len(group) == 1]
                else:
                    points = [point for point in all_values if point['selected']]
                data.append({'binding': binding, 'series': exported['series'], 'points': points,
                             'unresolved_versions': [p for p in all_values if p not in points]})
            snapshot = json.loads(canonical({'template': template, 'series': data,
                                            'as_of': as_of, 'partial_reconstruction': True,
                                            'notice': 'Only explicitly sourced points; missing dates are not interpolated.'}))
            render_id = uuid.uuid5(NAMESPACE, 'render:' + hashlib.sha256(canonical(snapshot).encode()).hexdigest())
            if record_snapshot:
                cursor.execute('''INSERT INTO ima_reports.analysis_chart_renders(id,chart_code,chart_version,snapshot)
                    VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING''', (render_id, code, version, Jsonb(snapshot)))
                cursor.execute('INSERT INTO ima_reports.analysis_chart_render_events(render_id) VALUES(%s) RETURNING requested_at', (render_id,))
                requested_at = cursor.fetchone()['requested_at'].isoformat()
            else:
                requested_at = datetime.now(timezone.utc).isoformat()
        return {**snapshot, 'render_id': str(render_id), 'requested_at': requested_at}

    def render_chart_svg(self, code, path, version=1, *, as_of=None):
        """Draw independent time points without synthesizing connecting values.

        A panel per binding keeps units/axes honest. Complex template transforms
        are retained as configuration and must use a dedicated renderer.
        """
        data = self.chart_data(code, version, as_of=as_of)
        config = data['template']['config']
        if config.get('type') in {'time_series', 'seasonal'}:
            from .chart_render import render
            return render(data, path)
        allowed = {'type', 'x_scale', 'y_scale', 'missing_policy', 'description'}
        if (set(config) - allowed or config.get('type', 'scatter') not in {'scatter', 'points'}
                or config.get('x_scale', 'time') != 'time'
                or config.get('y_scale', 'linear') != 'linear'
                or config.get('missing_policy', 'gaps') != 'gaps'):
            raise ValueError('SVG renderer supports sourced points on linear axes only; seasonal/log/derived transforms require a dedicated renderer')
        panels = data['series']
        width, panel_height = 960, 270
        height = 85 + max(1, len(panels)) * panel_height
        esc = lambda value: html.escape(str(value), quote=True)
        svg = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
               '<rect width="100%" height="100%" fill="white"/>',
               f'<metadata>{esc(canonical({"render_id": data["render_id"], "partial_reconstruction": True}))}</metadata>',
               '<style>text{font-family:Arial,"Noto Sans CJK SC",sans-serif;fill:#253348} .small{font-size:12px}</style>',
               f'<text x="35" y="32" font-size="20">{esc(data["template"]["title"])}</text>',
               '<text x="35" y="57" class="small">部分重建：仅绘有据可查的数据点，缺测不插值；各序列分别使用线性坐标。</text>']
        for index, panel in enumerate(panels):
            top = 85 + index * panel_height
            points = panel['points']
            series = panel['series']
            svg.append(f'<text x="35" y="{top + 18}" font-size="15">{esc(panel["binding"]["label"])} ({esc(series["unit"])})</text>')
            svg.append(f'<text x="35" y="{top + 38}" class="small">来源：{esc(series["source"]["publisher"])} / {esc(series["source"]["dataset"])}；口径：{esc(series["dimensions"]["scope"])}</text>')
            if series['standardization_level'] == 'source_scoped':
                svg.append(f'<text x="35" y="{top+55}" class="small">仅限研报转述口径；样本或方法未完全核对，可比性尚未验证。</text>')
            svg.append(f'<path d="M90,{top+57} V{top+200} H910" fill="none" stroke="#9baaba"/>')
            if not points:
                svg.append(f'<text x="120" y="{top+115}" font-size="16">暂无已选定且无歧义的有据数据点。</text>')
            else:
                xs = [date.fromisoformat(p['period_end']).toordinal() for p in points]
                ys = [Decimal(p['value']) for p in points]
                xmin, xmax, ymin, ymax = min(xs), max(xs), min(ys), max(ys)
                span = ymax-ymin or max(abs(ymin) * Decimal('0.02'), Decimal(1))
                ymin, ymax = ymin-span*Decimal('0.15'), ymax+span*Decimal('0.15')
                for tick in (ymin, (ymin+ymax)/2, ymax):
                    y = top+190-float((tick-ymin)/(ymax-ymin))*120
                    svg.append(f'<text x="82" y="{y+4:.2f}" text-anchor="end" class="small">{esc(format(tick,".6g"))}</text>')
                for point, xval, yval in zip(points, xs, ys):
                    x = 500 if xmin == xmax else 110+(xval-xmin)/(xmax-xmin)*770
                    y = top+190-float((yval-ymin)/(ymax-ymin))*120
                    stroke = '#a55e18' if point['quality_kind'] != 'source_exact' else '#166a9a'
                    svg.append(f'<circle cx="{x:.2f}" cy="{y:.2f}" r="5" fill="{stroke}"><title>{esc(canonical({"observation_id":point["id"],"value":point["value"],"period":point["period_end"],"citations":point["citations"]}))}</title></circle>')
                    svg.append(f'<text x="{x:.2f}" y="{y-10:.2f}" text-anchor="middle" class="small">{esc(point["value"])}</text>')
                    svg.append(f'<text x="{x:.2f}" y="{top+220}" text-anchor="middle" class="small">{esc(point["period_end"])}</text>')
            svg.append(f'<text x="35" y="{top+248}" class="small">已选 {len(points)} 点；另保留 {len(panel["unresolved_versions"])} 个历史或冲突版本。估值使用橙色。</text>')
        svg.append('</svg>')
        output = project_path(path, must_exist=False)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text('\n'.join(svg), encoding='utf-8')
        json_path = output.with_suffix('.data.json')
        json_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
        return {'svg_path': str(output.relative_to(ROOT)), 'data_path': str(json_path.relative_to(ROOT)),
                'render_id': data['render_id']}

    def apply_maintenance(self, payload, *, dry_run=False):
        """Apply a JSON maintenance batch atomically; dry-run always rolls back.

        Accepted lists: metrics, series, observations, charts. Series entries may
        define an ``alias``; observations and chart bindings can use that alias.
        """
        class DryRunRollback(Exception):
            pass
        result = {'metrics': [], 'series': {}, 'observations': [], 'charts': []}
        try:
            with self.session() as connection:
                store = FundamentalsStore(connection)
                for metric in payload.get('metrics', []):
                    result['metrics'].append(store.register_metric(metric))
                for series in payload.get('series', []):
                    series_id = store.register_series(series)
                    result['series'][series.get('alias', series_id)] = series_id
                for observation in payload.get('observations', []):
                    observation = dict(observation)
                    observation['series_id'] = result['series'].get(observation['series_id'], observation['series_id'])
                    result['observations'].append(store.add_observation(observation))
                for chart in payload.get('charts', []):
                    chart = {**chart, 'bindings': [{**b, 'series_id': result['series'].get(b['series_id'], b['series_id'])}
                                                     for b in chart.get('bindings', [])]}
                    result['charts'].append(store.create_chart_template(chart))
                if dry_run:
                    raise DryRunRollback()
        except DryRunRollback:
            result['dry_run'] = True
        return result


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    maintain = commands.add_parser('maintain')
    maintain.add_argument('json_path')
    maintain.add_argument('--apply', action='store_true', help='Without this flag the full transaction rolls back')
    export = commands.add_parser('export')
    export.add_argument('series_id')
    export.add_argument('output')
    export.add_argument('--format', choices=('json', 'csv'), default='json')
    render = commands.add_parser('render')
    render.add_argument('chart_code')
    render.add_argument('output')
    render.add_argument('--version', type=int, default=1)
    options = parser.parse_args(argv)
    store = FundamentalsStore()
    if options.command == 'maintain':
        result = store.apply_maintenance(json.loads(project_path(options.json_path).read_text()), dry_run=not options.apply)
    elif options.command == 'export':
        if options.format == 'csv':
            result = {'path': store.export_csv(options.series_id, options.output)}
        else:
            output = project_path(options.output, must_exist=False)
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(json.dumps(store.export_series(options.series_id), ensure_ascii=False, indent=2), encoding='utf-8')
            result = {'path': str(output.relative_to(ROOT))}
    else:
        result = store.render_chart_svg(options.chart_code, options.output, options.version)
    print(json.dumps(result, ensure_ascii=False, default=str))


if __name__ == '__main__':
    main()
