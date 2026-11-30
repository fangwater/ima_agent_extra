#!/usr/bin/env python3
"""Validate native page quotes in a local content evidence sidecar."""
import hashlib
import json
import re
from pathlib import Path

import pymupdf

ROOT = Path(__file__).resolve().parents[1]
SIDECAR = ROOT / 'data/report_categories/content_evidence.current.json'
CATEGORIES = {'commodity_futures', 'industry_research', 'equity_research', 'macro_research', 'comprehensive_research', 'fixed_income', 'financial_derivatives', 'funds_asset_management'}


def normalized(s):
    return re.sub(r'\s+', '', s)


def main():
    public = json.loads((ROOT / 'data/report_categories/current.json').read_text())
    private = json.loads((ROOT / 'data/report_categories' / public['version'] / 'index.internal.json').read_text())
    paths = {x['public_id']: x['verified_relative_path'] for x in private['items']}
    by_sha = {x['pdf_sha256']: paths[x['public_id']] for x in public['items'] if x['downloaded'] and paths[x['public_id']]}
    entries = json.loads(SIDECAR.read_text())['entries']
    seen = set()
    for e in entries:
        sha = e['source_sha256']
        assert sha not in seen and re.fullmatch(r'[0-9a-f]{64}', sha)
        seen.add(sha)
        assert e['main_category'] in CATEGORIES
        assert e['basis'] == 'cover_or_abstract_evidence'
        assert e['content_evidence']
        path = (ROOT / by_sha[sha]).resolve()
        assert path.is_relative_to(ROOT / '商品期货研报')
        with path.open('rb') as f:
            assert hashlib.file_digest(f, 'sha256').hexdigest() == sha
        with pymupdf.open(path) as pdf:
            for ev in e['content_evidence']:
                assert ev['source_sha256'] == sha and ev['method'] == 'native_quote'
                assert isinstance(ev['physical_page'], int) and 1 <= ev['physical_page'] <= len(pdf)
                quote = normalized(ev['quote'])
                assert len(quote) >= 4 and quote in normalized(pdf[ev['physical_page'] - 1].get_text(sort=True))
    print(json.dumps({'entries': len(entries), 'verified_quotes': sum(len(x['content_evidence']) for x in entries)}))


if __name__ == '__main__':
    main()
