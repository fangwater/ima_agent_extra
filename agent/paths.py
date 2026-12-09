"""Project-local paths and atomic JSON artifacts."""
import hashlib
import json
import os
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PHYSICAL_ROOT = Path('/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra')

def local_path(value, root=ROOT, must_exist=True):
    root = Path(root).resolve()
    raw = Path(value)
    if '..' in raw.parts:
        raise ValueError('Parent traversal is not permitted')
    path = (root / raw).resolve() if not raw.is_absolute() else raw.resolve()
    if not path.is_relative_to(root):
        raise ValueError('Asset leaves the project storage root')
    if must_exist and not path.is_file():
        raise ValueError('Asset is missing: ' + str(value))
    return path

def digest_job_directory(base: Path, name: str) -> Path:
    """Resolve the exact version/model cache name under the NVMe component limit."""
    encoded = name.encode("utf-8")
    if len(encoded) > 255:
        name = "digest-v2-" + hashlib.sha256(encoded).hexdigest()
    return base / name

def relative(path, root=ROOT):
    return str(local_path(path, root, must_exist=False).relative_to(Path(root).resolve()))

def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()

def write_bytes_atomic(path, data, *, temp_dir=None, mode=None):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=path.name+'.',suffix='.tmp',dir=temp_dir or path.parent)
    tmp=Path(name)
    try:
        with os.fdopen(fd,'wb') as stream:
            if mode is not None:
                os.fchmod(stream.fileno(), mode)
            stream.write(data)
            stream.flush();os.fsync(stream.fileno())
        os.replace(tmp,path)
    finally:
        tmp.unlink(missing_ok=True)

def sanitize_utf8_text(text):
    """Strip PostgreSQL-illegal NUL bytes and replace lone UTF-16 surrogates from corrupted PDF fonts."""
    if not isinstance(text, str) or not text:
        return text
    if '\x00' in text:
        text = text.replace('\x00', '')
    try:
        text.encode('utf-8')
        return text
    except UnicodeEncodeError:
        return text.encode('utf-8', 'replace').decode('utf-8')

def sanitize_pg_value(value):
    """Recursively strip NUL bytes and lone UTF-16 surrogates before PostgreSQL TEXT/JSONB writes."""
    if isinstance(value, str):
        return sanitize_utf8_text(value)
    if isinstance(value, list):
        return [sanitize_pg_value(item) for item in value]
    if isinstance(value, dict):
        return {
            (sanitize_utf8_text(k) if isinstance(k, str) else k): sanitize_pg_value(v)
            for k, v in value.items()
        }
    return value

def write_json(path, value, *, temp_dir=None, mode=None):
    text = json.dumps(value, ensure_ascii=False, indent=2) + '\n'
    try:
        raw = text.encode('utf-8')
    except UnicodeEncodeError:
        raw = text.encode('utf-8', 'replace')
    write_bytes_atomic(path, raw, temp_dir=temp_dir, mode=mode)

def read_json(path):
    return json.loads(Path(path).read_text())
