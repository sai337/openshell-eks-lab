#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
WORK="${OSLAB_WORK:-$ROOT/.work}"
OSLAB_WORK="$WORK" bash "$ROOT/e2e/port-forward.sh" stop
if [ "${TARGET:-kind}" = kind ]; then
  kind delete cluster --name "${KIND_CLUSTER_NAME:-oslab}"
else
  helm uninstall openshell -n openshell || true
fi
