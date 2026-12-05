#!/usr/bin/env bash
# Single-source Contabo deployment script for Drover v2 (collectors + frontend + Go binary).
# Usage:
#   ./scripts/deploy_contabo.sh                  # full test + web build + go build + sync + backup + restart
#   ./scripts/deploy_contabo.sh --collectors-only # test + sync collectors only (no restart)
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OPT="/opt/drover"
COLLECTORS_ONLY=0
if [[ "${1:-}" == "--collectors-only" ]]; then
  COLLECTORS_ONLY=1
fi

echo "==> [1/5] Running Python collector unit tests..."
python3 -m unittest discover -s "$REPO/collectors" -p "test_*.py" -v

echo "==> [2/5] Syncing collectors from repo -> $OPT/collectors..."
for f in common.py cockpit_sync.py gpu_collect.py infohub_refresh.py infohub_sync.py \
         intact_sheet_sync.py learn_classifier.py learn_migrate_entries.py learn_sync.py quota_collect.py \
         research_sync.py test_collectors.py watchdog_collect.py; do
  if [[ -f "$REPO/collectors/$f" ]]; then
    cp "$REPO/collectors/$f" "$OPT/collectors/$f"
  fi
done
chmod +x "$OPT/collectors/research_sync.py" "$OPT/collectors/learn_sync.py" "$OPT/collectors/watchdog_collect.py"

if [[ "$COLLECTORS_ONLY" -eq 1 ]]; then
  echo "==> Collectors-only sync complete."
  exit 0
fi

echo "==> [3/5] Building frontend & Go binary..."
(cd "$REPO/web" && npm run build)
export PATH="$HOME/.local/toolchains/go/bin:$PATH"
export GOTOOLCHAIN=local
(cd "$REPO" && go test ./internal/api ./internal/runner && go build -o /tmp/droverd.new ./cmd/droverd)

echo "==> [4/5] Backing up binary & SQLite DB, installing new binary..."
TS="$(date -u +%Y%m%dT%H%M%SZ)"
BDIR="$OPT/backups/$TS"
mkdir -p "$BDIR"
cp "$OPT/bin/droverd" "$BDIR/droverd"
sqlite3 "$OPT/drover.db" ".backup '$BDIR/drover.db'"
install -m 755 /tmp/droverd.new "$OPT/bin/droverd"
rm -f /tmp/droverd.new

echo "==> [5/5] Restarting droverd and verifying health..."
OLD_PID="$(systemctl show -p MainPID --value droverd.service)"
kill -TERM "$OLD_PID"
for _ in $(seq 1 20); do
  sleep 0.5
  NEW_PID="$(systemctl show -p MainPID --value droverd.service)"
  if [[ -n "$NEW_PID" && "$NEW_PID" != "$OLD_PID" && "$(systemctl is-active droverd.service)" == "active" ]]; then
    break
  fi
done
sleep 1
curl -sf -H "Host: 127.0.0.1:18097" http://127.0.0.1:18097/api/v1/health/collectors >/dev/null 2>&1 || \
  curl -sf -H "Host: 127.0.0.1:18097" http://172.29.250.1:18097/api/v1/health/collectors >/dev/null
echo "==> Running idempotent learn entries & people migration verification..."
python3 "$OPT/collectors/learn_migrate_entries.py" --addr http://172.29.250.1:18097
echo "==> Deploy OK (PID $OLD_PID -> $(systemctl show -p MainPID --value droverd.service), backup: $BDIR)"
