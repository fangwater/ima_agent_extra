"""Evidence validation and title/content separation on isolated NVMe fixtures."""
import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import patch

from scripts.classify_report_catalog import ROOT, apply_content_evidence
from scripts.verify_category_content import validate_entries


@unittest.skipUnless(importlib.util.find_spec('pymupdf'), 'Run with .venv-agent/bin/python for PDF evidence fixtures')
class ContentValidation(unittest.TestCase):
    def setUp(self):
        import pymupdf
        self.temporary = tempfile.TemporaryDirectory(dir=ROOT / 'tmp', prefix='category-content-test-')
        self.addCleanup(self.temporary.cleanup); self.root = Path(self.temporary.name)
        reports = self.root / '商品期货研报'; reports.mkdir()
        self.file = reports / 'fixture.pdf'
        with pymupdf.open() as pdf:
            page = pdf.new_page(); page.insert_text((60, 60), 'Commodity Futures weekly 100')
            pdf.save(self.file)
        self.sha = hashlib.sha256(self.file.read_bytes()).hexdigest()
        self.paths = {self.sha: '商品期货研报/fixture.pdf'}
        self.entry = {'source_sha256': self.sha, 'main_category': 'commodity_futures',
                      'basis': 'cover_or_abstract_evidence', 'confidence': 'medium', 'needs_review': True,
                      'content_evidence': [{'source_sha256': self.sha, 'physical_page': 1,
                                            'quote': 'Commodity\n Futures weekly 100', 'method': 'native_quote'}]}

    def test_native_quote_whitespace_is_normalized_but_numbers_are_not(self):
        self.assertEqual(validate_entries([self.entry], self.paths, root=self.root)['native_quotes_verified'], 1)
        bad = copy.deepcopy(self.entry); bad['content_evidence'][0]['quote'] = 'Commodity Futures weekly 101'
        with self.assertRaisesRegex(ValueError, 'Quote absent'):
            validate_entries([bad], self.paths, root=self.root)
        bad['content_evidence'][0]['physical_page'] = 2
        with self.assertRaisesRegex(ValueError, 'page'):
            validate_entries([bad], self.paths, root=self.root)

    def test_visual_page_hash_is_verified_without_claiming_native_quote(self):
        import pymupdf
        folder = self.root / 'data/report_categories/content_evidence/pages'; folder.mkdir(parents=True)
        image = folder / 'full-page.png'
        with pymupdf.open(self.file) as pdf:pdf[0].get_pixmap().save(image)
        entry = copy.deepcopy(self.entry); evidence = entry['content_evidence'][0]
        evidence.update(method='full_page_visual_review', quote='Visual full-page review',
                        artifact_path=image.relative_to(self.root).as_posix(),
                        artifact_sha256=hashlib.sha256(image.read_bytes()).hexdigest())
        result = validate_entries([entry], self.paths, root=self.root)
        self.assertEqual(result['visual_artifacts_verified'], 1)
        self.assertFalse(result['visual_quotes_native_verified'])
        evidence['artifact_sha256'] = '0' * 64
        with self.assertRaisesRegex(ValueError, 'Visual artifact mismatch'):
            validate_entries([entry], self.paths, root=self.root)

    def test_pdf_checksum_and_disclaimer_cannot_be_evidence(self):
        self.file.write_bytes(self.file.read_bytes() + b'changed')
        with self.assertRaisesRegex(ValueError, 'PDF SHA mismatch'):
            validate_entries([self.entry], self.paths, root=self.root)


class ContentProjection(unittest.TestCase):
    def test_historical_inactive_sidecar_is_preserved_without_blocking_refresh(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'tmp', prefix='category-history-test-') as temporary:
            root = Path(temporary); folder = root / 'data/report_categories'; folder.mkdir(parents=True)
            source = folder / 'content_evidence.current.json'
            original = json.dumps({'entries': [{'source_sha256': 'a' * 64, 'main_category': 'commodity_futures'}]})
            source.write_text(original)
            with patch('scripts.classify_report_catalog.ROOT', root), patch('scripts.classify_report_catalog.subprocess.run') as run:
                receipt = apply_content_evidence([], [], folder)
            run.assert_not_called();self.assertEqual(source.read_text(), original)
            self.assertEqual(receipt['applied_references'], 0)
            self.assertEqual(receipt['selection']['inactive_entries'], 1)

    def test_only_unclassified_downloaded_items_are_changed_and_artifacts_stay_private(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'tmp', prefix='category-projection-test-') as temporary:
            root = Path(temporary); folder = root / 'data/report_categories'; folder.mkdir(parents=True)
            scripts = root / 'scripts'; scripts.mkdir(); (scripts / 'verify_category_content.py').write_text('fixture')
            sha = 'a' * 64
            entry = {'source_sha256': sha, 'main_category': 'commodity_futures', 'basis': 'cover_or_abstract_evidence',
                     'confidence': 'medium', 'needs_review': True, 'content_evidence': [{
                         'source_sha256': sha, 'physical_page': 1, 'quote': 'original cover quote',
                         'method': 'full_page_visual_review', 'artifact_path': 'PRIVATE_PATH', 'artifact_sha256': 'b' * 64}]}
            (folder / 'content_evidence.current.json').write_text(json.dumps({'entries': [entry]}))
            base = {'public_id': 'one', 'pdf_sha256': sha, 'downloaded': True, 'main_category': 'unclassified',
                    'basis': 'title_keywords', 'confidence': 'low', 'rule_ids': ['unknown'], 'tags': {'commodities': []}}
            known = {**copy.deepcopy(base), 'public_id': 'two', 'main_category': 'industry_research'}
            absent = {**copy.deepcopy(base), 'public_id': 'three', 'downloaded': False, 'pdf_sha256': None}
            items = [base, known, absent]
            result = types.SimpleNamespace(returncode=0, stdout='{"ok":true,"entries":1}')
            with patch('scripts.classify_report_catalog.ROOT', root), patch('scripts.classify_report_catalog.subprocess.run', return_value=result) as run:
                receipt = apply_content_evidence(items, [{'public_id': 'one', 'verified_relative_path': '商品期货研报/f.pdf'},
                                                         {'public_id': 'two', 'verified_relative_path': '商品期货研报/f.pdf'}], folder)
            self.assertEqual(receipt['applied_references'], 1)
            self.assertEqual(base['title_classification']['basis'], 'title_keywords')
            self.assertEqual(base['basis'], 'cover_or_abstract_evidence')
            self.assertEqual(known['main_category'], 'industry_research'); self.assertEqual(absent['main_category'], 'unclassified')
            self.assertNotIn('PRIVATE_PATH', json.dumps(items)); self.assertNotIn('artifact_sha256', json.dumps(items))
            self.assertTrue(str(run.call_args.args[0][0]).endswith('.venv-agent/bin/python'))


if __name__ == '__main__':
    unittest.main()
