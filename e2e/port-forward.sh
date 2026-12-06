#!/usr/bin/env bash
# Keep a kubectl port-forward to the OpenShell gateway alive for a whole test run.
# kubectl port-forward exits on the first broken stream (seen in nightly runs as
# "http2 error" / "transport error"), so it runs inside a restart loop.
#   bash e2e/port-forward.sh start   # (re)start the loop, wait until the port answers
#   bash e2e/port-forward.sh stop    # stop the loop and its kubectl child
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
WORK="${OSLAB_WORK:-$ROOT/.work}"
NS="${OSLAB_NAMESPACE:-openshell}"
PORT="${OSLAB_PORT:-18080}"
PID="$WORK/port-forward.pid"
mkdir -p "$WORK"

stop() {
  if [ -f "$PID" ]; then
    pkill -P "$(cat "$PID")" 2>/dev/null || true
    kill "$(cat "$PID")" 2>/dev/null || true
    rm -f "$PID"
  fi
  # a bare port-forward left by an older script version
  pkill -f "port-forward svc/openshell $PORT:8080" 2>/dev/null || true
}

start() {
  stop
  nohup bash -c "while true; do kubectl -n '$NS' port-forward svc/openshell '$PORT:8080'; echo \"port-forward exited (\$?), restarting\"; sleep 1; done" \
    >>"$WORK/port-forward.log" 2>&1 &
  echo $! >"$PID"
  for _ in $(seq 1 30); do (echo >"/dev/tcp/127.0.0.1/$PORT") 2>/dev/null && return 0; sleep 1; done
  echo "gateway port $PORT did not answer; see $WORK/port-forward.log" >&2
  return 1
}

case "${1:-start}" in
  start) start ;;
  stop) stop ;;
  *) echo "usage: $0 start|stop" >&2; exit 2 ;;
esac
