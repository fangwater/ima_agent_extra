"""Immutable, one-call Luna stages shared by bounded digestion workflows."""
from __future__ import annotations

import fcntl
import json
from pathlib import Path

from . import models
from .luna_digest_initial import ROOT, MODEL, _rooted, _sha, _hash, _read, _write
from .luna_digest_initial_recover import _audit

VERSION = "luna-digest-stage-v1"


def run_stage(output_dir, *, stage, prompt, schema, images, inputs, dependencies=(), transport=None, timeout=300):
    """Return raw response, never claim semantic validity or automatically retry.

    ``inputs`` and ``dependencies`` are project file paths, hashed before use.
    A completed failed stage is reusable as a failure, not a new reservation.
    """
    if not isinstance(stage, str) or not stage or timeout not in (300, 600):
        raise ValueError("Explicit stage and bounded timeout required")
    models._strict_schema(schema)
    if len(prompt) + len(json.dumps(schema, ensure_ascii=False)) > 120000:
        raise ValueError("Stage input exceeds 120000 character budget")
    image_paths = [_rooted(p) for p in images]
    if not 1 <= len(image_paths) <= 4:
        raise ValueError("Stage must use one to four bounded original-page images")
    source_paths = list(dict.fromkeys([_rooted(p) for p in inputs] + image_paths))
    dep_paths = list(dict.fromkeys([Path(__file__).resolve(), ROOT / "agent/models.py"] + [_rooted(p) for p in dependencies]))
    request = {"version": VERSION, "stage": stage, "prompt": prompt, "schema": schema,
        "model": MODEL, "reasoning_effort": "medium", "timeout": timeout,
        "simulation": transport is not None,
        "inputs": {str(p.relative_to(ROOT)): _sha(p) for p in source_paths},
        "dependencies": {str(p.relative_to(ROOT)): _sha(p) for p in dep_paths},
        "images": [str(p.relative_to(ROOT)) for p in image_paths]}
    identity = _hash(request)
    out = _rooted(output_dir, exists=False)
    out.mkdir(parents=True, exist_ok=True)
    with (out / ".stage.lock").open("a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("Stage already in flight") from None
        result_path = out / "result.json"
        if result_path.exists():
            saved = _read(result_path)
            if (out / "result.sha256").read_text().strip() != _sha(result_path) or saved["request_sha256"] != identity:
                raise ValueError("Stage identity/result changed")
            actual = {str(p.relative_to(out)) for p in out.rglob("*") if p.is_file() and p.name not in {".stage.lock", "result.json", "result.sha256"}}
            if actual != set(saved["artifacts"]):
                raise ValueError("Stage artifact set changed")
            for rel, digest in saved["artifacts"].items():
                p = out / rel
                if not p.resolve().is_relative_to(out) or _sha(p) != digest:
                    raise ValueError("Stage artifact changed")
            return {**saved, "reused": True, "new_model_calls": 0}
        if any(p.name != ".stage.lock" for p in out.iterdir()):
            raise RuntimeError("Uncommitted stage artifacts/reservation exist; no retry")
        _write(out / "request.json", {**request, "request_sha256": identity})
        _write(out / "reservation.json", {"reserved_calls": 1, "status": "calling", "request_sha256": identity})
        result = {"request_sha256": identity, "stage": stage,
            "model_calls": int(transport is None), "simulated_calls": int(transport is not None),
            "admission_allowed": False, "semantic_validated": False}
        try:
            response, meta = (transport or models.structured_cli)(prompt, schema, MODEL, root=ROOT,
                timeout=timeout, image_paths=[str(p) for p in image_paths], forbid_tools=True, reasoning_effort="medium")
            _write(out / "response.json", {"response": response, "meta": meta,
                "request_sha256": identity, "response_sha256": _hash(response), "simulation": transport is not None})
            if transport is None:
                _audit(meta)
            if any(_sha(ROOT / p) != digest for group in (request["inputs"], request["dependencies"]) for p, digest in group.items()):
                raise ValueError("Stage source or implementation changed during execution")
            result.update(status="returned", response=response, meta=meta)
        except Exception as exc:
            error = {"type": type(exc).__name__, "message": str(exc), "retry": False}
            _write(out / "failure.json", error)
            result.update(status="failed", error=error, usage=None)
        result["artifacts"] = {str(p.relative_to(out)): _sha(p) for p in out.rglob("*") if p.is_file() and p.name != ".stage.lock"}
        _write(result_path, result)
        (out / "result.sha256").write_text(_sha(result_path) + "\n")
        return {**result, "reused": False, "new_model_calls": int(transport is None)}
