"""Content-address frozen prepared OCR metadata without duplicating original PDF images."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

from .paths import PHYSICAL_ROOT, local_path, relative

_SHA = re.compile(r"[0-9a-f]{64}")
_PARSE_KEY = re.compile(r"[0-9a-f]{12}")


def _directory(digest, parse_key):
    if not _SHA.fullmatch(digest) or not _PARSE_KEY.fullmatch(parse_key):
        raise ValueError("Scanned basis prepared source identifiers are invalid")
    return PHYSICAL_ROOT / "artifacts" / digest / "parse" / parse_key


def _snapshot(directory, digest):
    if not _SHA.fullmatch(digest):
        raise ValueError("Scanned basis prepared snapshot checksum is invalid")
    return directory / "scanned-basis-snapshots" / digest / "prepared.json"


def prepared_path_matches(path, document):
    """Check the normal parser path or its exact content-addressed snapshot."""
    directory = _directory(document["sha256"], document["parse_key"])
    if path == directory / "prepared.json":
        return True
    return path == _snapshot(directory, path.parent.name) and hashlib.sha256(path.read_bytes()).hexdigest() == path.parent.name


def freeze_scanned_basis_prepared_ref(prepared, prepared_path=None):
    """Describe the immutable snapshot for the exact artifact returned by the host."""
    try:
        digest, key = prepared["sha256"], prepared["parse_key"]
        directory = _directory(digest, key)
        path = local_path(prepared_path if prepared_path is not None else directory / "prepared.json")
        if path != directory / "prepared.json":
            return None
        raw = path.read_bytes()
        if json.loads(raw) != prepared:
            return None
        source_hash = hashlib.sha256(raw).hexdigest()
        target = _snapshot(directory, source_hash)
        return {"path": relative(target), "sha256": source_hash, "pdf_sha256": digest, "parse_key": key}
    except (OSError, ValueError, TypeError, KeyError):
        return None


def archive_scanned_basis_prepared(prepared, prepared_path=None):
    """Save the matching prepared bytes once and validate the immutable snapshot."""
    reference = freeze_scanned_basis_prepared_ref(prepared, prepared_path)
    if reference is None:
        return None
    try:
        directory = _directory(reference["pdf_sha256"], reference["parse_key"])
        path = directory / "prepared.json"
        target = local_path(reference["path"], must_exist=False)
        if not target.exists():
            raw = path.read_bytes()
            if hashlib.sha256(raw).hexdigest() != reference["sha256"]:
                return None
            target.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=target.parent, prefix=".prepared-", delete=False) as handle:
                tmp = Path(handle.name)
                try:
                    handle.write(raw)
                    handle.flush()
                    os.fsync(handle.fileno())
                    tmp.chmod(0o400)
                    try:
                        os.link(tmp, target)
                    except FileExistsError:
                        pass
                finally:
                    tmp.unlink()
        load_scanned_basis_prepared_ref(reference)
        return reference
    except (OSError, ValueError, TypeError, KeyError):
        return None


def load_scanned_basis_prepared_ref(reference):
    """Load a snapshot by its exact versioned path and byte checksum."""
    path = local_path(reference["path"])
    expected = _snapshot(_directory(reference["pdf_sha256"], reference["parse_key"]), reference["sha256"])
    if path != expected:
        raise ValueError("Scanned basis prepared snapshot path differs")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != reference["sha256"]:
        raise ValueError("Scanned basis prepared snapshot checksum differs")
    prepared = json.loads(raw)
    if (reference["pdf_sha256"] != prepared["sha256"] or reference["parse_key"] != prepared["parse_key"]):
        raise ValueError("Scanned basis prepared snapshot identity differs")
    return path, prepared
