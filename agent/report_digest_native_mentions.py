"""Prove report-local native mention text without fabricating PDF quotations.

Proofs are derived from original page characters and already-bound evidence, never
from arbitrary concatenation. This helper does not alter the candidate or PDF.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
import unicodedata
import pymupdf


def _norm(value):
    return ''.join(unicodedata.normalize('NFKC', ch) for ch in value if not ch.isspace())


def _line_chars(line):
    chars = []
    for span in line.get('spans', []):
        for char in span.get('chars', []):
            for unit in unicodedata.normalize('NFKC', char['c']):
                if not unit.isspace():
                    chars.append((unit, char['c'], list(char['bbox'])))
    return chars


def verify_mention_literal(pdf_path, literal, bound_evidence):
    """Return JSON-safe character proof or raise ValueError for absent/ambiguous proof.

    Evidence must be a list of {id, page_number, quote} bound to this mention.
    Every quote is checked against the original same-page sorted native text.
    Whitespace/NFKC normalization is used only for matching; proof fragments retain
    actual PDF characters and bounding boxes. One crossing of adjacent same-column
    lines is permitted only at the first line's end and second line's beginning.
    """
    target = _norm(literal) if isinstance(literal, str) else ''
    if not target or not isinstance(bound_evidence, list) or not bound_evidence:
        raise ValueError('nonempty literal and bound evidence required')
    with pymupdf.open(pdf_path) as pdf:
        evidence = {}
        for ev in bound_evidence:
            if not isinstance(ev, dict) or not isinstance(ev.get('id'), str) or ev['id'] in evidence:
                raise ValueError('invalid or duplicate evidence id')
            page, quote = ev.get('page_number'), ev.get('quote')
            if not isinstance(page, int) or isinstance(page, bool) or not 1 <= page <= len(pdf) or not isinstance(quote, str) or not quote.strip():
                raise ValueError('invalid evidence page or quote')
            if pdf[page - 1].get_text('text', sort=True).count(quote) != 1:
                raise ValueError('evidence quote must be unique exact same-page native text')
            evidence[ev['id']] = (page, _norm(quote))
        proofs = []
        for page_number in sorted({v[0] for v in evidence.values()}):
            page = pdf[page_number - 1]
            lines = []
            for bi, block in enumerate(page.get_text('rawdict', sort=True)['blocks']):
                for li, line in enumerate(block.get('lines', [])):
                    chars = _line_chars(line)
                    if chars:
                        lines.append({'block': bi, 'line': li, 'bbox': list(line['bbox']), 'chars': chars, 'text': ''.join(c[0] for c in chars)})
            def make_fragment(line, start, end):
                chars = line['chars'][start:end]
                normalized = ''.join(c[0] for c in chars)
                ids = sorted(eid for eid, (pn, quote) in evidence.items() if pn == page_number and normalized in quote)
                if not ids:
                    return None
                return {'original_text': ''.join(c[1] for c in chars), 'normalized_text': normalized,
                        'evidence_ids': ids, 'block_index': line['block'], 'line_index': line['line'],
                        'line_bbox': line['bbox'], 'character_bboxes': [c[2] for c in chars]}
            for line in lines:
                start = 0
                while True:
                    idx = line['text'].find(target, start)
                    if idx < 0:
                        break
                    fragment = make_fragment(line, idx, idx + len(target))
                    if fragment:
                        proofs.append({'page_number': page_number, 'kind': 'same_line', 'fragments': [fragment]})
                    start = idx + 1
            # Only a line-end + next same-column line-start may cross a line.
            for first in lines:
                a = first['bbox']
                for second in lines:
                    b = second['bbox']; dy = b[1] - a[1]
                    height = max(a[3] - a[1], b[3] - b[1])
                    if not (0 < dy <= 2.5 * height and min(a[2], b[2]) - max(a[0], b[0]) > 0):
                        continue
                    # Any intervening line overlapping both column ranges prevents joining.
                    if any(a[1] + 0.5 < middle['bbox'][1] < b[1] - 0.5 and
                           min(a[2], middle['bbox'][2]) > max(a[0], middle['bbox'][0]) and
                           min(b[2], middle['bbox'][2]) > max(b[0], middle['bbox'][0])
                           for middle in lines):
                        continue
                    for split in range(1, len(target)):
                        if first['text'].endswith(target[:split]) and second['text'].startswith(target[split:]):
                            f1 = make_fragment(first, len(first['text']) - split, len(first['text']))
                            f2 = make_fragment(second, 0, len(target) - split)
                            if f1 and f2:
                                f1['evidence_ids'] = [eid for eid in f1['evidence_ids'] if evidence[eid][1].endswith(f1['normalized_text'])]
                                f2['evidence_ids'] = [eid for eid in f2['evidence_ids'] if evidence[eid][1].startswith(f2['normalized_text'])]
                                if not f1['evidence_ids'] or not f2['evidence_ids']:
                                    continue
                                proofs.append({'page_number': page_number, 'kind': 'adjacent_line_suffix_prefix', 'fragments': [f1, f2],
                                               'geometry': {'vertical_offset': dy, 'same_column_overlap': min(a[2], b[2]) - max(a[0], b[0]), 'intervening_column_lines': 0}})
        if len(proofs) != 1:
            raise ValueError('native mention proof missing or ambiguous: ' + str(len(proofs)))
        result = proofs[0]
        result.update({'literal': literal, 'normalization': 'NFKC and whitespace removal for matching only',
                       'unique': True, 'pdf_sha256': hashlib.sha256(Path(pdf_path).read_bytes()).hexdigest(),
                       'evidence_ids': sorted({eid for frag in result['fragments'] for eid in frag['evidence_ids']})})
        return result
