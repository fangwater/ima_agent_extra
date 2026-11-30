#!/usr/bin/env python3
"""Publish a versioned catalog taxonomy with explicitly separated evidence sources."""
import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sys
import os
import subprocess

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from agent.report_categories import CATEGORIES, RULE_VERSION, classify_title
from agent.pdf_stat_cache import VerifiedPdfStatCache


def digest(data):
    return hashlib.sha256(data).hexdigest()


def project_path(path):
    resolved = Path(path).resolve()
    if not resolved.is_relative_to(ROOT):
        raise ValueError('All source and output data must remain in project NVMe storage')
    return resolved


def title_key(value):
    return re.sub(r'\s+', '', value)


def latest_complete_catalog():
    paths = sorted((ROOT / 'data/ima_sync/jobs').glob('*/catalog.json'), key=lambda p: p.stat().st_mtime, reverse=True)
    for path in paths:
        if json.loads(path.read_text()).get('complete') is True:
            return path
    raise ValueError('No complete cached catalog; this command never starts a remote scan')


def apply_content_evidence(public, private, output_root):
    """Fixed local validator; calling interpreter does not need PyMuPDF."""
    entries = []; sources = {}
    for name in ('content_evidence.current.json', 'content_visual_approved.json'):
        source = ROOT / 'data/report_categories' / name
        if source.is_file():
            raw = source.read_bytes(); sources[name] = digest(raw)
            entries.extend(json.loads(raw).get('entries', []))
    if not entries:
        return {'applied_references': 0, 'sources': sources}
    bindings = {x['public_id']: x.get('verified_relative_path') for x in private}
    paths = {x['pdf_sha256']: bindings[x['public_id']] for x in public if x['downloaded'] and bindings[x['public_id']]}
    eligible = {x['pdf_sha256'] for x in public if x['downloaded'] and x['main_category'] == 'unclassified'}
    selection = {'historical_entries': len(entries),
                 'inactive_entries': sum(e.get('source_sha256') not in paths for e in entries),
                 'title_already_classified_entries': sum(e.get('source_sha256') in paths and e.get('source_sha256') not in eligible for e in entries)}
    entries = [entry for entry in entries if entry.get('source_sha256') in eligible and entry.get('source_sha256') in paths]
    selection['active_entries'] = len(entries)
    if not entries:
        return {'applied_references': 0, 'sources': sources, 'selection': selection}
    validator = ROOT / 'scripts/verify_category_content.py'
    payload = json.dumps({'entries': entries, 'paths': paths}, ensure_ascii=False)
    key = digest((payload + digest(validator.read_bytes())).encode())
    cache = output_root / 'content_validation_cache' / (key + '.json')
    if cache.is_file():
        validation = json.loads(cache.read_text())
    else:
        environment = {**os.environ, 'TMPDIR': str(ROOT / 'tmp'), 'PIP_CACHE_DIR': str(ROOT / '.cache/pip')}
        result = subprocess.run([str(ROOT / '.venv-agent/bin/python'), str(validator)], input=payload,
                                text=True, capture_output=True, cwd=ROOT, env=environment, timeout=60)
        if result.returncode:
            raise ValueError('Content evidence invalid; previous public index retained')
        validation = json.loads(result.stdout)
        if validation.get('ok') is not True:
            raise ValueError('Content validator did not confirm evidence')
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(validation) + '\n')
    if validation.get('ok') is not True:
        raise ValueError('Invalid local validation cache')
    by_sha = {entry['source_sha256']: entry for entry in entries}
    applied = 0
    for item in public:
        entry = by_sha.get(item['pdf_sha256']) if item['downloaded'] and item['main_category'] == 'unclassified' else None
        if entry is None:
            continue
        item['title_classification'] = {key: item[key] for key in ('main_category', 'basis', 'confidence', 'rule_ids')}
        item.update(main_category=entry['main_category'], basis='cover_or_abstract_evidence',
                    confidence=entry['confidence'], needs_review=True,
                    rule_ids=entry.get('rule_ids') or ['CONTENT_COVER_OR_ABSTRACT'],
                    secondary_categories=sorted({c for c in entry.get('secondary_categories', []) if c in CATEGORIES and c not in {'unclassified', entry['main_category']}}),
                    review_reasons=['依据所引物理页的封面、摘要或整页证据补类；未审阅全文，保留复核状态'])
        for key in item['tags']:
            values = entry.get('tags', {}).get(key, [])
            if not isinstance(values, list) or any(not isinstance(value, str) or len(value) > 100 for value in values):
                raise ValueError('Invalid evidence tags')
            item['tags'][key] = sorted(set(item['tags'][key] + values))
        item['content_evidence'] = [{k: evidence[k] for k in ('source_sha256', 'physical_page', 'quote', 'method')} for evidence in entry['content_evidence']]
        applied += 1
    return {'applied_references': applied, 'sources': sources, 'validation': validation,
            'validation_cache': cache.relative_to(output_root).as_posix(), 'selection': selection}


def apply_title_semantic_review(public):
    source=ROOT/'data/report_categories/title_semantic.current.json'
    if not source.is_file():return {'reviewed_refs':0,'resolved_refs':0}
    raw=source.read_bytes();document=json.loads(raw);entries=document.get('entries',[]);by_id={}
    for entry in entries:
        if entry.get('public_id') in by_id:raise ValueError('Duplicate semantic reference')
        by_id[entry.get('public_id')]=entry
    stats={'reviewed_refs':0,'resolved_refs':0,'reviewed_unresolved_refs':0,'inactive_refs':0,
           'already_classified_refs':0,'title_sha_mismatch_refs':0,'sidecar_sha256':digest(raw)}
    present={item['public_id'] for item in public}
    stats['inactive_refs']=sum(key not in present for key in by_id)
    for item in public:
        entry=by_id.get(item['public_id'])
        if entry is None:continue
        if item['main_category']!='unclassified':stats['already_classified_refs']+=1;continue
        if digest(item['title'].encode())!=entry.get('title_sha256'):stats['title_sha_mismatch_refs']+=1;continue
        evidence=entry.get('title_semantic_evidence',{})
        if entry.get('basis')!='title_semantic_review' or entry.get('main_category') not in CATEGORIES or entry.get('confidence') not in {'high','medium','low'}:raise ValueError('Invalid semantic classification')
        if not isinstance(entry.get('needs_review'),bool) or evidence.get('reviewed') is not True or evidence.get('reviewer') not in {'Sol','Terra'}:raise ValueError('Actual semantic review status required')
        if not isinstance(evidence.get('literal_span'),str) or not evidence['literal_span'] or evidence['literal_span'] not in item['title'] or not isinstance(evidence.get('reason'),str) or len(evidence['reason'].strip())<4:raise ValueError('Semantic evidence absent from exact title')
        item['title_classification']={key:item[key] for key in ('main_category','basis','confidence','rule_ids')}
        item.update(main_category=entry['main_category'],basis='title_semantic_review',confidence=entry['confidence'],
                    needs_review=entry['needs_review'],rule_ids=['TITLE_SEMANTIC_REVIEW_V1'],
                    secondary_categories=sorted({c for c in entry.get('secondary_categories',[]) if c in CATEGORIES and c not in {'unclassified',entry['main_category']}}),
                    review_reasons=[evidence['reason'],'仅阅读目录标题，未阅读原PDF'],
                    title_semantic_evidence={key:evidence[key] for key in ('literal_span','reason','reviewed','reviewer','review_id') if key in evidence})
        stats['reviewed_refs']+=1
        if item['main_category']=='unclassified':stats['reviewed_unresolved_refs']+=1
        else:stats['resolved_refs']+=1
    return stats


def build_index(catalog_path, manifest_path, output_root, *, stat_cache=None):
    catalog_path, manifest_path, output_root = map(project_path, (catalog_path, manifest_path, output_root))
    catalog_bytes, manifest_bytes = catalog_path.read_bytes(), manifest_path.read_bytes()
    catalog, manifest = json.loads(catalog_bytes), json.loads(manifest_bytes)
    if catalog.get('complete') is not True:
        raise ValueError('A complete frozen catalog is required')
    rows = catalog.get('knowledge_list')
    if not isinstance(rows, list):
        raise ValueError('Missing knowledge_list')
    by_id, by_title = {}, {}
    for report in manifest.get('reports', []):
        for media_id in report.get('source_media_ids', []):
            by_id[media_id] = report
        by_title.setdefault(title_key(report.get('title', '')), report)
    report_root = (ROOT / '商品期货研报').resolve()
    verification = VerifiedPdfStatCache(report_root, path=stat_cache)
    verified = {}; verify_counts = Counter()

    def local_state(report):
        if not report:
            return {'download_status': 'not_downloaded', 'downloaded': False, 'pdf_sha256': None}, None
        raw_path = report.get('local_path')
        if not raw_path:
            return {'download_status': 'not_downloaded', 'downloaded': False, 'pdf_sha256': None}, None
        file = Path(raw_path).resolve()
        expected = report.get('sha256')
        key = file, expected, report.get('bytes')
        if key in verified:
            return verified[key]
        state = {'download_status': 'unknown', 'downloaded': False, 'pdf_sha256': None}
        internal = None
        if not file.is_relative_to(report_root):
            verify_counts['outside_report_boundary'] += 1
        elif not file.is_file():
            state['download_status'] = 'missing'; verify_counts['missing'] += 1
        elif isinstance(expected, str) and re.fullmatch('[a-f0-9]{64}', expected):
            try:
                info = file.stat()
                if report.get('bytes') is not None and report['bytes'] != info.st_size:
                    raise ValueError('File size mismatch')
                relative = report.get('relative_path') or file.relative_to(report_root).as_posix()
                hit = verification.verify(file, relative, info, expected)
            except ValueError:
                verify_counts['sha256_or_pdf_signature_mismatch'] += 1
            else:
                state = {'download_status': 'downloaded', 'downloaded': True, 'pdf_sha256': expected}
                internal = file.relative_to(ROOT).as_posix()
                verify_counts['sha256_verified'] += 1
                if hit:
                    verify_counts['stat_cache_hits'] += 1
        else:
            verify_counts['missing_expected_sha256'] += 1
        verified[key] = state, internal
        return verified[key]

    now = datetime.now(timezone.utc)
    rules_sha = digest((ROOT / 'agent/report_categories.py').read_bytes())
    version = now.strftime('%Y%m%dT%H%M%S%fZ') + '_' + digest(catalog_bytes)[:12] + '_' + rules_sha[:8]
    public, private, seen = [], [], set()
    skipped = Counter()
    for row in rows:
        if row.get('media_type') != 1:
            skipped[str(row.get('media_type'))] += 1; continue
        if not isinstance(row.get('title'), str) or not row['title'].strip() or not isinstance(row.get('media_id'), str):
            raise ValueError('Document lacks explicit title or internal ID')
        if row['media_id'] in seen:
            raise ValueError('Duplicate catalog media ID')
        seen.add(row['media_id'])
        report = by_id.get(row['media_id'])
        linkage = 'media_id' if report else None
        if report is None:
            report = by_title.get(title_key(row['title']))
            if report:
                linkage = 'exact_normalized_title'
        state, relative_path = local_state(report)
        item = {'public_id': digest(('report-category:' + row['media_id']).encode())[:32],
                'title': row['title'], **classify_title(row['title']), **state}
        public.append(item)
        private.append({'public_id': item['public_id'], 'media_id': row['media_id'],
                        'parent_folder_id': row.get('parent_folder_id'), 'manifest_linkage': linkage,
                        'verified_relative_path': relative_path})
    content = apply_content_evidence(public, private, output_root)
    semantic = apply_title_semantic_review(public)
    from scripts.catalog_intro_review import apply_catalog_intro_review
    intro = apply_catalog_intro_review(public, rows, ROOT)
    from scripts.gpt_contextual_review import apply_gpt_contextual_review
    contextual = apply_gpt_contextual_review(public, rows, ROOT)
    from scripts.user_taxonomy_override import apply_user_taxonomy_overrides
    user_overrides = apply_user_taxonomy_overrides(public, ROOT)
    from agent.report_taxonomy import enrich_classification, TAXONOMY_VERSION
    taxonomy_module_sha = digest((ROOT / 'agent/report_taxonomy.py').read_bytes())
    public = [enrich_classification(item['title'], item) for item in public]
    public.sort(key=lambda x: (x['report_date'] or '', x['title'], x['public_id']), reverse=True)
    main_counts = dict(Counter(x['main_category'] for x in public))
    summary = {'catalog_entries': len(rows), 'pdf_document_references': len(public),
               'excluded_non_document_entries': sum(skipped.values()), 'excluded_media_types': dict(skipped),
               'by_main_category': {k: main_counts.get(k, 0) for k in CATEGORIES},
               'secondary_categories': dict(Counter(c for x in public for c in x['secondary_categories'])),
               'download_status': dict(Counter(x['download_status'] for x in public)),
               'needs_review': sum(x['needs_review'] for x in public),
               'unknown_title_date': sum(x['report_date'] is None for x in public),
               'downloaded_unique_pdf_sha256': len({x['pdf_sha256'] for x in public if x['downloaded']}),
               'local_verification': dict(verify_counts)}
    summary['dimensions'] = {'research_themes_marked':sum(bool(x['research_themes']) for x in public),'research_themes_unmarked':sum(not x['research_themes'] for x in public),'report_form':dict(Counter(x['report_form'] or 'unmarked' for x in public)),'frequency':dict(Counter(x['frequency'] or 'unmarked' for x in public)),'dimension_basis':dict(Counter(x['dimension_basis'] for x in public))}
    summary['classification_basis'] = dict(Counter(x['basis'] for x in public))
    document = {'schema_version': 1, 'version': version, 'classifier_version': RULE_VERSION,
                'generated_at': now.isoformat(), 'taxonomy_version': TAXONOMY_VERSION, 'taxonomy_sha256':taxonomy_module_sha, 'source_catalog_sha256': digest(catalog_bytes),
                'source_manifest_sha256': digest(manifest_bytes), 'classifier_sha256': rules_sha,
                'classification_basis': 'mixed_evidence_with_user_taxonomy_overrides' if user_overrides['applied_refs'] else 'mixed_title_page_semantic_catalog_and_gpt_context_evidence' if contextual['reviewed_refs'] else 'mixed_title_page_semantic_and_catalog_introduction_evidence' if intro['reviewed_refs'] else 'mixed_title_page_and_semantic_evidence' if semantic['reviewed_refs'] else 'mixed_title_and_page_evidence' if content['applied_references'] else 'title_keywords', 'categories': CATEGORIES,
                'notice': '分别标明标题规则、标题语义、目录摘要、GPT上下文暂归与少量原页证据；目录摘要及标题审查未读取原PDF，原页补类非全文审阅，未自动下载全库。',
                'summary': summary, 'items': public}
    directory = output_root / version
    directory.mkdir(parents=True, exist_ok=False)
    text = json.dumps(document, ensure_ascii=False, indent=2) + '\n'
    (directory / 'metadata.json').write_text(text)
    (directory / 'index.internal.json').write_text(json.dumps({'version': version, 'source_catalog': str(catalog_path.relative_to(ROOT)), 'source_manifest': str(manifest_path.relative_to(ROOT)), 'items': private}, ensure_ascii=False, indent=2) + '\n')
    samples = {key: [x for x in public if x['main_category'] == key][:12] for key in CATEGORIES}
    receipt = {'version': version, 'summary': summary, 'metadata_sha256': digest(text.encode()),
               'source_catalog_sha256': digest(catalog_bytes), 'source_manifest_sha256': digest(manifest_bytes),
               'original_manifest_unchanged_at_finish': manifest_path.read_bytes() == manifest_bytes,
               'samples': samples, 'scope': 'Complete cached catalog taxonomy with separately labeled title, cached introduction and cited local page evidence; not full-text review',
               'remote_requests': 0, 'pdf_bytes_modified': False, 'database_modified': False,
               'download_selection_logic_modified': False, 'private_ids_in_public_metadata': False}
    receipt['content_evidence'] = content
    receipt['title_semantic_review'] = semantic
    receipt['catalog_intro_review'] = intro
    receipt['gpt_contextual_review'] = contextual
    receipt['user_taxonomy_overrides'] = user_overrides
    receipt['taxonomy_enrichment'] = {'taxonomy_version':TAXONOMY_VERSION,'taxonomy_sha256':taxonomy_module_sha,'enriched_refs':len(public),'coverage':summary['dimensions'],'scope':'Additive dimensions from title keywords and explicitly identified user topic tags; no original PDF inference'}
    (directory / 'receipt.json').write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + '\n')
    verification.save()
    temporary = output_root / 'current.json.tmp'
    temporary.write_text(text); temporary.replace(output_root / 'current.json')
    (output_root / 'latest_receipt.json').write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + '\n')
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--catalog', type=Path)
    parser.add_argument('--manifest', type=Path, default=ROOT / '商品期货研报/manifest.json')
    parser.add_argument('--output', type=Path, default=ROOT / 'data/report_categories')
    parser.add_argument('--stat-cache', type=Path, help='Use an explicit local PDF verification cache')
    args = parser.parse_args()
    result = build_index(args.catalog or latest_complete_catalog(), args.manifest, args.output, stat_cache=args.stat_cache)
    print(json.dumps({k: v for k, v in result.items() if k != 'samples'}, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
