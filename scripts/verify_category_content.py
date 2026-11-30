#!/usr/bin/env python3
"""Validate local classification evidence using the project's PyMuPDF interpreter."""
import hashlib
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from agent.report_categories import CATEGORIES


def normalized(value):
    return re.sub(r'\s+', '', value)


def validate_entries(entries, paths, *, root=ROOT):
    import pymupdf
    root = Path(root).resolve()
    if not root.is_relative_to(ROOT):
        raise ValueError('Evidence storage outside project')
    seen = set(); native = visual = 0
    for entry in entries:
        sha = entry.get('source_sha256')
        if not isinstance(sha, str) or not re.fullmatch('[a-f0-9]{64}', sha) or sha in seen:
            raise ValueError('Invalid or duplicate content SHA')
        seen.add(sha)
        if entry.get('main_category') not in CATEGORIES or entry['main_category'] == 'unclassified' or entry.get('basis') != 'cover_or_abstract_evidence':
            raise ValueError('Invalid content classification')
        if entry.get('confidence') not in {'high', 'medium', 'low'} or not isinstance(entry.get('content_evidence'), list) or not entry['content_evidence']:
            raise ValueError('Explicit content evidence required')
        path = (root / paths[sha]).resolve()
        if not path.is_relative_to((root / '商品期货研报').resolve()):
            raise ValueError('PDF leaves report storage')
        with path.open('rb') as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() != sha:
                raise ValueError('Original PDF SHA mismatch')
        with pymupdf.open(path) as pdf:
            for evidence in entry['content_evidence']:
                page, quote = evidence.get('physical_page'), evidence.get('quote')
                if evidence.get('source_sha256') != sha or isinstance(page, bool) or not isinstance(page, int) or not 1 <= page <= len(pdf):
                    raise ValueError('Invalid physical evidence page')
                if not isinstance(quote, str) or not 4 <= len(normalized(quote)) <= 1500:
                    raise ValueError('Explicit short original quote required')
                if re.search(r'免责声明|投资风险自担|从业资格|证监许可', quote):
                    raise ValueError('Disclaimer is not classification evidence')
                if evidence.get('method') == 'native_quote':
                    if normalized(quote) not in normalized(pdf[page - 1].get_text(sort=True)):
                        raise ValueError('Quote absent from original PDF page')
                    native += 1
                elif evidence.get('method') == 'full_page_visual_review':
                    artifact = (root / evidence.get('artifact_path', '')).resolve()
                    expected = evidence.get('artifact_sha256')
                    if not artifact.is_relative_to(root / 'data/report_categories/content_evidence/pages') or not artifact.is_file() or not isinstance(expected, str) or not re.fullmatch('[a-f0-9]{64}', expected):
                        raise ValueError('Invalid full-page visual artifact')
                    if hashlib.sha256(artifact.read_bytes()).hexdigest() != expected or entry.get('needs_review') is not True:
                        raise ValueError('Visual artifact mismatch or missing review status')
                    visual += 1
                else:
                    raise ValueError('Unsupported content evidence method')
    return {'ok': True, 'entries': len(entries), 'native_quotes_verified': native,
            'visual_artifacts_verified': visual, 'visual_quotes_native_verified': False}


if __name__ == '__main__':
    try:
        payload = json.load(sys.stdin)
        print(json.dumps(validate_entries(payload['entries'], payload['paths'])))
    except Exception:
        print(json.dumps({'ok': False, 'error': 'Local content evidence validation failed'}))
        sys.exit(1)
