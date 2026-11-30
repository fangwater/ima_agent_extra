import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from reconcile_transfer import reconcile


class ReconcileTest(unittest.TestCase):
    def test_receipt_ahead_of_ledger_and_final_readback(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            output = root / '商品期货研报'
            folder = output / '01_上期所'
            folder.mkdir(parents=True)
            data = root / 'data/bulk_transfer'
            (data / 'receipts').mkdir(parents=True)
            rows = [{'title': name + '.pdf', 'source_media_ids': [name], 'exchange_folder': '01_上期所'} for name in ['first', 'second']]
            (output / 'manifest.json').write_text(json.dumps({'summary': {'by_folder': {'01_上期所': 2}}, 'reports': rows}))
            pdf = folder / 'first.pdf'
            pdf.write_bytes(b'%PDF-original-bytes')
            digest = hashlib.sha256(pdf.read_bytes()).hexdigest()
            state = {'media_id': 'first', 'title': 'first.pdf', 'local_path': str(pdf), 'bytes': pdf.stat().st_size, 'sha256': digest}
            (data / 'ledger.jsonl').write_text(json.dumps(state) + '\n')
            (data / 'status.json').write_text('{"finished":false}')
            receipt = data / 'receipts' / (hashlib.sha256(b'first').hexdigest()[:24] + '.json')
            receipt.write_text(json.dumps({'committed': True, 'media_id': 'cloud-first', 'title': 'first.pdf', 'sha256': digest}))
            summary = reconcile(root, verify_sha256=True)
            self.assertEqual(summary['downloaded'], 1)
            self.assertEqual(summary['in_personal_library'], 1)
            self.assertEqual(summary['cloud_verified'], 0)
            self.assertFalse(summary['overall_task_complete'])
            self.assertEqual((output / '待转存标题.txt').read_text(), 'second.pdf\n')
            state.update(cloud_media_id='cloud-first', cloud_verified=False)
            (data / 'ledger.jsonl').write_text(json.dumps(state) + '\n')
            (data / 'status.json').write_text('{"finished":true}')
            summary = reconcile(root)
            self.assertEqual(summary['cloud_missing_on_final_readback'], 1)
            self.assertFalse(summary['overall_task_complete'])
            state['cloud_verified'] = True
            deleted = {'media_id': 'second', 'title': 'second.pdf', 'error': '[0] 当前内容已被删除'}
            (data / 'ledger.jsonl').write_text(json.dumps(state) + '\n' + json.dumps(deleted) + '\n')
            summary = reconcile(root)
            self.assertEqual(summary['source_deleted'], 1)
            self.assertTrue(summary['available_scope_complete'])
            self.assertFalse(summary['overall_task_complete'])
            self.assertEqual((output / '待转存标题.txt').read_text(), '')
            self.assertEqual((output / '源文件已删除.txt').read_text(), 'second.pdf\n')
            deleted['error'] = 'temporary network error'
            (data / 'ledger.jsonl').write_text(json.dumps(state) + '\n' + json.dumps(deleted) + '\n')
            self.assertFalse(reconcile(root)['available_scope_complete'])
            # Same-length corruption must be caught even though the PDF signature remains.
            pdf.write_bytes(b'%PDF-corrupted-byte')
            with self.assertRaisesRegex(ValueError, 'hash mismatch'):
                reconcile(root, verify_sha256=True)


if __name__ == '__main__':
    unittest.main()
