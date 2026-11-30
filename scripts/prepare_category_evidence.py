#!/usr/bin/env python3
"""Prepare first-page local PDF text for manual classification evidence review."""
import hashlib
import json
import sys
from pathlib import Path

import pymupdf

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from agent.report_categories import classify_title


def main():
    index = json.loads((ROOT / 'data/report_categories/current.json').read_text())
    private = json.loads((ROOT / 'data/report_categories' / index['version'] / 'index.internal.json').read_text())
    paths = {x['public_id']: x['verified_relative_path'] for x in private['items']}
    candidates = {}
    refs = 0
    for item in index['items']:
        if not item['downloaded'] or classify_title(item['title'])['main_category'] != 'unclassified':
            continue
        refs += 1
        sha = item['pdf_sha256']
        if sha in candidates:
            continue
        path = (ROOT / paths[item['public_id']]).resolve()
        if not path.is_relative_to(ROOT / '商品期货研报'):
            raise ValueError('PDF outside report storage')
        with path.open('rb') as stream:
            actual = hashlib.file_digest(stream, 'sha256').hexdigest()
        if actual != sha:
            raise ValueError('PDF checksum mismatch')
        with pymupdf.open(path) as pdf:
            page_text = pdf[0].get_text(sort=True) if len(pdf) else ''
            candidates[sha] = {'pdf_sha256': sha, 'title': item['title'],
                               'pages': len(pdf), 'first_page_text': page_text}
    out = ROOT / 'tmp/category_evidence_candidates.json'
    out.write_text(json.dumps({'reference_count': refs, 'candidates': list(candidates.values())}, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps({'reference_count': refs, 'unique_sha256': len(candidates), 'output': str(out.relative_to(ROOT))}))


if __name__ == '__main__':
    main()
