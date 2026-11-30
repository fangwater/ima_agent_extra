#!/usr/bin/env bash
set -euo pipefail
root=/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra
mode=${1:---check}
case "$mode" in
 --check)
  test "$(readlink -f /home/fanghaizhou/ima_agent_extra)" = "$root" || { printf '%s\n' 'FAIL: compatibility symlink'; exit 1; }
  test -x /usr/bin/python3.12 || { printf '%s\n' 'FAIL: /usr/bin/python3.12 missing'; exit 1; }
  test -x "$root/.venv-agent/bin/python" || { printf '%s\n' 'FAIL: agent environment missing'; exit 1; }
  test -x "$root/.venv-ocr/bin/python" || { printf '%s\n' 'FAIL: OCR environment missing'; exit 1; }
  PYTHONDONTWRITEBYTECODE=1 "$root/.venv-agent/bin/python" -c 'import pymupdf, PIL, psycopg; print("agent dependencies: OK")'
  PYTHONDONTWRITEBYTECODE=1 "$root/.venv-ocr/bin/python" -c 'import cv2, onnxruntime, rapidocr_onnxruntime; print("OCR dependencies: OK")'
  ;;
 --dry-run)
  printf '%s\n' 'Would create project-local .venv-ocr with /usr/bin/python3.12 and install the pinned OCR lock with --no-deps.' 'Existing .venv-agent is required; its lock is requirements-agent.lock.txt.'
  ;;
 --install)
  mkdir -p "$root/tmp" "$root/.cache/pip"
  export TMPDIR="$root/tmp" PIP_CACHE_DIR="$root/.cache/pip" PYTHONDONTWRITEBYTECODE=1
  /usr/bin/python3.12 -m venv "$root/.venv-ocr"
  "$root/.venv-ocr/bin/python" -m pip install --no-deps -r "$root/requirements-ocr.lock.txt"
  "$0" --check
  ;;
 *) printf '%s\n' 'Usage: bootstrap_agent.sh [--check|--dry-run|--install]' >&2; exit 2 ;;
esac
