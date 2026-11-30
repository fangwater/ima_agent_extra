"""Share successful local PDF verifications between catalog and database tools."""
import hashlib
import json
import os
from pathlib import Path
import stat
from .paths import write_bytes_atomic

ROOT = Path(__file__).resolve().parents[1]
REPORT_ROOT = ROOT / '商品期货研报'
DEFAULT_PATH = ROOT / 'data/ima_sync/verified_pdf_stat_cache.json'


class VerifiedPdfStatCache:
    def __init__(self, storage_root, *, path=None, full_verify=False):
        self.path = None
        self.entries = {}
        self.dirty = False
        self.full_verify = full_verify
        if full_verify:
            return
        if path is None and Path(storage_root).resolve() == REPORT_ROOT.resolve():
            path = DEFAULT_PATH
        if path is not None:
            self.path = Path(path).resolve()
            if not self.path.is_relative_to(ROOT):
                raise ValueError('The PDF verification cache must remain on project storage')
            try:
                entries = json.loads(self.path.read_text())
            except (OSError, ValueError):
                return
            if isinstance(entries, dict):
                self.entries = entries

    @staticmethod
    def fingerprint(info, sha256):
        return {'size': info.st_size, 'mtime_ns': info.st_mtime_ns, 'ino': info.st_ino, 'sha256': sha256}

    def verify(self, file, relative_path, info, sha256):
        """Return True on a cache hit. All other successful checks read the bytes."""
        if not stat.S_ISREG(info.st_mode):
            raise ValueError('File is not a regular PDF')
        expected = self.fingerprint(info, sha256)
        if not self.full_verify and self.entries.get(relative_path) == expected:
            return True
        with file.open('rb') as stream:
            if stream.read(5) != b'%PDF-':
                raise ValueError('File has no PDF signature')
            stream.seek(0)
            actual = hashlib.file_digest(stream, 'sha256').hexdigest()
            observed = self.fingerprint(os.fstat(stream.fileno()), actual)
        if actual != sha256:
            raise ValueError('File SHA-256 mismatch')
        if observed != expected or self.fingerprint(file.stat(), actual) != expected:
            raise ValueError('File changed during PDF verification')
        if not self.full_verify:
            self.entries[relative_path] = expected
            self.dirty = True
        return False

    def save(self):
        if self.path is None or not self.dirty:
            return
        data = (json.dumps(self.entries, ensure_ascii=False, sort_keys=True) + '\n').encode()
        write_bytes_atomic(self.path, data, temp_dir=ROOT / 'tmp')
