#!/usr/bin/env bash
set -euo pipefail
project_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
export TMPDIR="$project_root/tmp"
export PIP_CACHE_DIR="$project_root/.cache/pip"
export LD_LIBRARY_PATH="$project_root/.cache/ima-browser-libs${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export IMA_PLAYWRIGHT_MODULE="$project_root/.cache/ima-browser-tools/node_modules/playwright-core"
export IMA_BROWSER_EXECUTABLE="$project_root/.cache/ima-browser/chrome-linux64/chrome"
# A library link that leaves the project breaks as soon as its target is cleaned up.
broken_libs="$(find "$project_root/.cache/ima-browser-libs" -xtype l -printf '%f ')"
if [[ -n "$broken_libs" ]]; then
  echo "IMA browser libraries have broken links: $broken_libs" >&2
  exit 1
fi
mkdir -p "$TMPDIR" "$project_root/run" "$project_root/logs"
cd "$project_root"
exec /home/fanghaizhou/.local/bin/node "$project_root/scripts/ima_session_controller.cjs"
