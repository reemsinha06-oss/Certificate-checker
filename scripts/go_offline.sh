#!/usr/bin/env bash
# Switch the public link off. CertiGuard keeps running on http://localhost:8000.
# ./scripts/go_live.sh switches it on again (with a new public address).
set -euo pipefail
cd "$(dirname "$0")/.."
docker compose --profile public stop tunnel
docker compose --profile public rm -f tunnel >/dev/null
echo "The public link is off. CertiGuard still runs on http://localhost:8000"
