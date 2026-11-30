"""Cross-process per-PDF locks so separate digestion queues never process the same SHA-256 at once."""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import re
from pathlib import Path
from typing import Iterator

from .paths import ROOT

SHA_LOCK_DIR = ROOT / "tmp" / "digest-v2-sha-locks"
# Real catalog keys are SHA-256 hex; accept any plain token so fixtures work, never a path.
_SHA = re.compile(r"[0-9A-Za-z_-]{1,128}")


@contextmanager
def try_sha_lock(sha256: str, directory: Path | None = None) -> Iterator[bool]:
    """Yield True when this process holds the exclusive non-blocking lock for ``sha256``."""
    if not _SHA.fullmatch(sha256 or ""):
        raise ValueError("Invalid PDF lock key")
    base = directory or SHA_LOCK_DIR
    base.mkdir(parents=True, exist_ok=True)
    with (base / f"{sha256}.lock").open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)
