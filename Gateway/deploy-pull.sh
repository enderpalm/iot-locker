#!/usr/bin/env bash
# Pull-based OTA updater for the Pi gateway.
# Priority of target revision:
#   1. GATEWAY_TRACK_BRANCH=1 -> origin/Gateway
#   2. `gateway-release` tag (automatically moved by GitHub Actions after pytest passes)
#   3. Latest `gateway-v*` tag
#   4. Fallback to origin/Gateway if no tags exist yet
# Runs `uv sync` + `uv run pytest -q` before restarting vault-gateway, and automatically rolls back on failure.
set -euo pipefail
cd "$(dirname "$0")"
export PATH="$HOME/.local/bin:$PATH"
UV=$(command -v uv || echo "$HOME/.local/bin/uv")

git fetch --tags --force --prune origin Gateway >/dev/null 2>&1 || exit 0
CUR=$(git rev-parse HEAD)

if [ "${GATEWAY_TRACK_BRANCH:-0}" = "1" ]; then
  TARGET=$(git rev-parse origin/Gateway)
elif git rev-parse -q --verify "refs/tags/gateway-release^{commit}" >/dev/null 2>&1; then
  TARGET=$(git rev-parse "refs/tags/gateway-release^{commit}")
elif TAG=$(git tag -l 'gateway-v*' --sort=-v:refname | head -n1) && [ -n "$TAG" ]; then
  TARGET=$(git rev-parse "$TAG^{commit}")
else
  TARGET=$(git rev-parse origin/Gateway)
fi

[ "$CUR" != "$TARGET" ] || exit 0
echo "[ota] updating gateway from ${CUR:0:7} to ${TARGET:0:7}..."

rollback() {
  echo "[ota] update failed; rolling back to ${CUR:0:7}"
  git checkout -q "$CUR"
  "$UV" sync --quiet || true
  if systemctl list-unit-files vault-gateway.service >/dev/null 2>&1; then
    sudo systemctl restart vault-gateway || true
  fi
  exit 1
}

git checkout -q "$TARGET" || rollback
"$UV" sync --quiet || rollback
"$UV" run pytest -q || rollback

if systemctl list-unit-files vault-gateway.service >/dev/null 2>&1 && systemctl is-enabled --quiet vault-gateway 2>/dev/null; then
  sudo systemctl restart vault-gateway
  sleep 4
  systemctl is-active --quiet vault-gateway || rollback
  echo "[ota] update to ${TARGET:0:7} succeeded and vault-gateway is healthy"
else
  echo "[ota] update to ${TARGET:0:7} succeeded (tests passed)"
fi
