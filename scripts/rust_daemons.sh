#!/usr/bin/env bash
# Unified lifecycle & health controller for local Rust daemons:
#   - luna-transportd (HTTP/2 /v1/responses multi-gateway UDS daemon)
#   - luna-ocrd       (shared-weight ONNXRuntime PP-OCRv4 + grid_ocr UDS daemon)
#
# Usage:
#   scripts/rust_daemons.sh {start|stop|restart|status|health} [all|transport|ocr]
#
# Configurable env overrides (also handy for isolated tmp/ smoke tests):
#   LUNA_ROOT, LUNA_DAEMONS_RUN_DIR, LUNA_DAEMONS_LOG_DIR, STOP_TIMEOUT
#   LUNA_TRANSPORTD_SOCK, LUNA_TRANSPORTD_CONFIG, LUNA_TRANSPORTD_STOP_GRACE
#   LUNA_OCRD_SOCK, LUNA_OCRD_WORKERS (16), LUNA_OCRD_DET_WORKERS (6),
#   LUNA_OCRD_INTRA_THREADS (3), LUNA_OCRD_ALLOWED_ROOT, ORT_DYLIB_PATH, LUNA_OCRD_MODELS_DIR

set -euo pipefail

ROOT="${LUNA_ROOT:-/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra}"
RUN_DIR="${LUNA_DAEMONS_RUN_DIR:-$ROOT/run}"
LOG_DIR="${LUNA_DAEMONS_LOG_DIR:-$ROOT/logs}"
STOP_TIMEOUT="${STOP_TIMEOUT:-35}"

export TMPDIR="${TMPDIR:-$ROOT/tmp}"
export PIP_CACHE_DIR="${PIP_CACHE_DIR:-$ROOT/.cache/pip}"

TRANSPORT_BIN="${LUNA_TRANSPORTD_BIN:-$ROOT/rust/target/release/luna-transportd}"
TRANSPORT_SOCK="${LUNA_TRANSPORTD_SOCK:-$RUN_DIR/luna-transportd.sock}"
TRANSPORT_CFG="${LUNA_TRANSPORTD_CONFIG:-$ROOT/config/luna_transportd.json}"
TRANSPORT_PID="$RUN_DIR/luna-transportd.pid"
TRANSPORT_LOG="$LOG_DIR/luna-transportd.log"
TRANSPORT_GRACE="${LUNA_TRANSPORTD_STOP_GRACE:-30}"

OCR_BIN="${LUNA_OCRD_BIN:-$ROOT/rust/target/release/luna-ocrd}"
OCR_SOCK="${LUNA_OCRD_SOCK:-$RUN_DIR/luna-ocrd.sock}"
OCR_PID="$RUN_DIR/luna-ocrd.pid"
OCR_LOG="$LOG_DIR/luna-ocrd.log"
OCR_WORKERS="${LUNA_OCRD_WORKERS:-16}"
OCR_DET_WORKERS="${LUNA_OCRD_DET_WORKERS:-6}"
OCR_INTRA_THREADS="${LUNA_OCRD_INTRA_THREADS:-3}"
OCR_ALLOWED_ROOT="${LUNA_OCRD_ALLOWED_ROOT:-$ROOT}"
OCR_MODELS_DIR="${LUNA_OCRD_MODELS_DIR:-$ROOT/.venv-ocr/lib/python3.12/site-packages/rapidocr_onnxruntime/models}"
OCR_DYLIB="${ORT_DYLIB_PATH:-$ROOT/.venv-ocr/lib/python3.12/site-packages/onnxruntime/capi/libonnxruntime.so.1.31.1}"
OCR_GRACE="${LUNA_OCRD_STOP_GRACE:-30}"

PYTHON_BIN="$ROOT/.venv-agent/bin/python"
if [[ ! -x "$PYTHON_BIN" ]]; then
    PYTHON_BIN="python3"
fi

mkdir -p "$RUN_DIR" "$LOG_DIR" "$TMPDIR"

is_pid_running() {
    local pid_file="$1"
    if [[ ! -f "$pid_file" ]]; then
        return 1
    fi
    local pid
    pid="$(cat "$pid_file" 2>/dev/null || true)"
    [[ -n "$pid" && "$pid" =~ ^[0-9]+$ ]] && kill -0 "$pid" 2>/dev/null
}

query_uds_json() {
    local sock="$1"
    local endpoint="$2"
    "$PYTHON_BIN" - "$sock" "$endpoint" <<'PY'
import http.client, json, socket, sys

sock_path, endpoint = sys.argv[1], sys.argv[2]

class UnixHTTP(http.client.HTTPConnection):
    def __init__(self, path, timeout=5.0):
        super().__init__('localhost', timeout=timeout)
        self._path = path
    def connect(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(self.timeout)
        s.connect(self._path)
        self.sock = s

conn = UnixHTTP(sock_path, timeout=5.0)
try:
    conn.request('GET', endpoint, headers={'Host': 'localhost', 'Connection': 'close'})
    resp = conn.getresponse()
    body = resp.read().decode('utf-8', errors='replace')
finally:
    conn.close()
if resp.status != 200:
    sys.stderr.write(f"HTTP {resp.status}: {body}\n")
    sys.exit(1)
data = json.loads(body)
print(json.dumps(data, ensure_ascii=False))
PY
}

wait_for_healthy() {
    local name="$1"
    local sock="$2"
    local pid_file="$3"
    local timeout_s="${4:-30}"
    local deadline=$(( $(date +%s) + timeout_s ))
    while [[ $(date +%s) -le $deadline ]]; do
        if ! is_pid_running "$pid_file"; then
            echo "ERROR: $name exited before becoming healthy" >&2
            return 1
        fi
        if [[ -S "$sock" ]]; then
            local mode
            mode="$(stat -c '%a' "$sock" 2>/dev/null || true)"
            if [[ "$mode" != "600" ]]; then
                echo "ERROR: $name socket $sock has mode $mode (expected 600)" >&2
                return 1
            fi
            if query_uds_json "$sock" "/health" >/dev/null 2>&1; then
                return 0
            fi
        fi
        sleep 0.1
    done
    echo "ERROR: timed out waiting for $name health on $sock" >&2
    return 1
}

start_transport() {
    if is_pid_running "$TRANSPORT_PID"; then
        echo "luna-transportd already running (pid $(cat "$TRANSPORT_PID"))"
        return 0
    fi
    if [[ ! -x "$TRANSPORT_BIN" ]]; then
        echo "ERROR: missing release binary $TRANSPORT_BIN (run cargo build --release --workspace)" >&2
        return 1
    fi
    if [[ ! -f "$TRANSPORT_CFG" ]]; then
        echo "ERROR: missing transport config $TRANSPORT_CFG" >&2
        return 1
    fi
    nohup "$TRANSPORT_BIN" \
        --config "$TRANSPORT_CFG" \
        --socket "$TRANSPORT_SOCK" \
        --base-dir "$ROOT" \
        --stop-grace "$TRANSPORT_GRACE" \
        >>"$TRANSPORT_LOG" 2>&1 </dev/null &
    local pid=$!
    echo "$pid" >"$TRANSPORT_PID"
    wait_for_healthy "luna-transportd" "$TRANSPORT_SOCK" "$TRANSPORT_PID" 20
    echo "luna-transportd started (pid $pid, sock $TRANSPORT_SOCK, mode 0600)"
}

start_ocr() {
    if is_pid_running "$OCR_PID"; then
        echo "luna-ocrd already running (pid $(cat "$OCR_PID"))"
        return 0
    fi
    if [[ ! -x "$OCR_BIN" ]]; then
        echo "ERROR: missing release binary $OCR_BIN (run cargo build --release --workspace)" >&2
        return 1
    fi
    if [[ ! -f "$OCR_DYLIB" ]]; then
        echo "ERROR: missing ORT shared library $OCR_DYLIB" >&2
        return 1
    fi
    if [[ ! -d "$OCR_MODELS_DIR" ]]; then
        echo "ERROR: missing RapidOCR models dir $OCR_MODELS_DIR" >&2
        return 1
    fi
    local allowed_args=(--allowed-root "$OCR_ALLOWED_ROOT")
    if [[ -n "${LUNA_OCRD_EXTRA_ALLOWED_ROOT:-}" ]]; then
        allowed_args+=(--allowed-root "$LUNA_OCRD_EXTRA_ALLOWED_ROOT")
    fi
    ORT_DYLIB_PATH="$OCR_DYLIB" nohup "$OCR_BIN" \
        --socket "$OCR_SOCK" \
        --base-dir "$ROOT" \
        "${allowed_args[@]}" \
        --ort-dylib "$OCR_DYLIB" \
        --models-dir "$OCR_MODELS_DIR" \
        --workers "$OCR_WORKERS" \
        --det-workers "$OCR_DET_WORKERS" \
        --intra-threads "$OCR_INTRA_THREADS" \
        --inter-threads 1 \
        --stop-grace "$OCR_GRACE" \
        >>"$OCR_LOG" 2>&1 </dev/null &
    local pid=$!
    echo "$pid" >"$OCR_PID"
    wait_for_healthy "luna-ocrd" "$OCR_SOCK" "$OCR_PID" 30
    echo "luna-ocrd started (pid $pid, sock $OCR_SOCK, mode 0600, workers=$OCR_WORKERS/$OCR_DET_WORKERS/$OCR_INTRA_THREADS)"
}

stop_one() {
    local name="$1"
    local pid_file="$2"
    local sock="$3"
    if ! is_pid_running "$pid_file"; then
        rm -f "$pid_file"
        if [[ -S "$sock" ]]; then
            rm -f "$sock"
        fi
        echo "$name not running"
        return 0
    fi
    local pid
    pid="$(cat "$pid_file")"
    kill -TERM "$pid" 2>/dev/null || true
    local deadline=$(( $(date +%s) + STOP_TIMEOUT ))
    while kill -0 "$pid" 2>/dev/null; do
        if [[ $(date +%s) -ge $deadline ]]; then
            echo "WARNING: $name (pid $pid) did not exit within ${STOP_TIMEOUT}s; sending SIGKILL" >&2
            kill -KILL "$pid" 2>/dev/null || true
            break
        fi
        sleep 0.1
    done
    rm -f "$pid_file"
    if [[ -S "$sock" ]]; then
        rm -f "$sock"
    fi
    echo "$name stopped (pid $pid)"
}

status_one() {
    local name="$1"
    local pid_file="$2"
    local sock="$3"
    if is_pid_running "$pid_file"; then
        local pid rss_kb rss_mb mode
        pid="$(cat "$pid_file")"
        rss_kb="$(ps -o rss= -p "$pid" 2>/dev/null | tr -d ' ' || echo 0)"
        rss_mb="$(awk "BEGIN { printf \"%.1f\", ${rss_kb:-0} / 1024 }")"
        mode="$(stat -c '%a' "$sock" 2>/dev/null || echo 'missing')"
        echo "$name: RUNNING pid=$pid rss=${rss_mb}MB sock=$sock mode=$mode"
        return 0
    else
        echo "$name: STOPPED sock=$sock"
        return 1
    fi
}

health_one() {
    local name="$1"
    local sock="$2"
    if [[ ! -S "$sock" ]]; then
        echo "$name: UNHEALTHY (socket missing: $sock)" >&2
        return 1
    fi
    local mode
    mode="$(stat -c '%a' "$sock" 2>/dev/null || echo 'unknown')"
    if [[ "$mode" != "600" ]]; then
        echo "$name: UNHEALTHY (socket mode $mode != 600)" >&2
        return 1
    fi
    local h m
    h="$(query_uds_json "$sock" "/health")"
    m="$(query_uds_json "$sock" "/metrics")"
    echo "$name health=$h"
    echo "$name metrics=$m"
}

CMD="${1:-}"
TARGET="${2:-all}"

case "$TARGET" in
    all|transport|ocr) ;;
    *)
        echo "Usage: $0 {start|stop|restart|status|health} [all|transport|ocr]" >&2
        exit 2
        ;;
esac

case "$CMD" in
    start)
        if [[ "$TARGET" == "all" || "$TARGET" == "transport" ]]; then
            start_transport
        fi
        if [[ "$TARGET" == "all" || "$TARGET" == "ocr" ]]; then
            start_ocr
        fi
        ;;
    stop)
        if [[ "$TARGET" == "all" || "$TARGET" == "ocr" ]]; then
            stop_one "luna-ocrd" "$OCR_PID" "$OCR_SOCK"
        fi
        if [[ "$TARGET" == "all" || "$TARGET" == "transport" ]]; then
            stop_one "luna-transportd" "$TRANSPORT_PID" "$TRANSPORT_SOCK"
        fi
        ;;
    restart)
        "$0" stop "$TARGET"
        "$0" start "$TARGET"
        ;;
    status)
        rc=0
        if [[ "$TARGET" == "all" || "$TARGET" == "transport" ]]; then
            status_one "luna-transportd" "$TRANSPORT_PID" "$TRANSPORT_SOCK" || rc=1
        fi
        if [[ "$TARGET" == "all" || "$TARGET" == "ocr" ]]; then
            status_one "luna-ocrd" "$OCR_PID" "$OCR_SOCK" || rc=1
        fi
        exit "$rc"
        ;;
    health)
        rc=0
        if [[ "$TARGET" == "all" || "$TARGET" == "transport" ]]; then
            health_one "luna-transportd" "$TRANSPORT_SOCK" || rc=1
        fi
        if [[ "$TARGET" == "all" || "$TARGET" == "ocr" ]]; then
            health_one "luna-ocrd" "$OCR_SOCK" || rc=1
        fi
        exit "$rc"
        ;;
    *)
        echo "Usage: $0 {start|stop|restart|status|health} [all|transport|ocr]" >&2
        exit 2
        ;;
esac
