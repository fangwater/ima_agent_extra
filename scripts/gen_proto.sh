#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
export TMPDIR="$ROOT/tmp"

echo "[1/2] Generating Python gRPC + Protobuf SDK stubs..."
mkdir -p "$ROOT/sdk/python/ima_analyst_db/pb"
"$ROOT/.venv-agent/bin/python" -m grpc_tools.protoc \
  -I "$ROOT/proto" \
  --python_out="$ROOT/sdk/python/ima_analyst_db/pb" \
  --grpc_python_out="$ROOT/sdk/python/ima_analyst_db/pb" \
  --pyi_out="$ROOT/sdk/python/ima_analyst_db/pb" \
  "$ROOT/proto/analyst_db/v1/analyst_db.proto"
touch "$ROOT/sdk/python/ima_analyst_db/pb/__init__.py" \
      "$ROOT/sdk/python/ima_analyst_db/pb/analyst_db/__init__.py" \
      "$ROOT/sdk/python/ima_analyst_db/pb/analyst_db/v1/__init__.py"

if [[ -x "$ROOT/frontend-v2/node_modules/.bin/protoc-gen-es" ]]; then
  echo "[2/2] Generating TypeScript Protobuf-ES stubs..."
  (cd "$ROOT/frontend-v2" && npm run proto:gen)
else
  echo "[2/2] Skipped TS stubs (run npm install in frontend-v2 first)"
fi
echo "Done."
