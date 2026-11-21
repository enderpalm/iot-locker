#!/usr/bin/env bash
# Slim pull-based OTA updater for the Pi gateway (~15 KB runtime bundle, no full git repo on the Pi).
# Fetches ONLY the verified `gateway-release` runtime files from GitHub, keeps .env / models / embeddings,
# runs a quick module import check, and restarts vault-gateway (with automatic rollback on failure).
set -euo pipefail
cd "$(dirname "$0")"
export PATH="$HOME/.local/bin:$PATH"
UV=$(command -v uv || echo "$HOME/.local/bin/uv")
REPO_SSH="${GATEWAY_REPO_SSH:-git@github.com:enderpalm/iot-locker.git}"
REF="${GATEWAY_REF:-gateway-release}"

# Resolve the target commit SHA via git ls-remote (requires only the SSH deploy key, no local .git needed)
TARGET=$(git ls-remote "$REPO_SSH" "refs/tags/$REF^{}" "refs/tags/$REF" "refs/heads/Gateway" 2>/dev/null | head -n1 | awk '{print $1}')
[ -n "$TARGET" ] || exit 0

CUR=$(cat .version 2>/dev/null || echo "none")
[ "$CUR" != "$TARGET" ] || exit 0
echo "[ota] updating slim gateway runtime from ${CUR:0:7} to ${TARGET:0:7}..."

TMP=$(mktemp -d)
BACKUP=$(mktemp -d)
trap 'rm -rf "$TMP" "$BACKUP"' EXIT

# Save current runtime files for rollback
cp -a gateway.py node.py hardware.py pyproject.toml uv.lock scripts .version "$BACKUP/" 2>/dev/null || true

# Shallow sparse fetch of ONLY the runtime files into a temp dir
git -C "$TMP" init -q
git -C "$TMP" remote add origin "$REPO_SSH"
git -C "$TMP" config core.sparseCheckout true
cat <<'SPARSE' > "$TMP/.git/info/sparse-checkout"
Gateway/gateway.py
Gateway/node.py
Gateway/hardware.py
Gateway/pyproject.toml
Gateway/uv.lock
Gateway/.env.example
Gateway/deploy-pull.sh
Gateway/tools.sh
Gateway/scripts/download_models.py
Gateway/scripts/tui.py
SPARSE
git -C "$TMP" fetch -q --depth 1 origin "$TARGET" || exit 0
git -C "$TMP" checkout -q FETCH_HEAD

rollback() {
  echo "[ota] update failed; rolling back to ${CUR:0:7}"
  cp -a "$BACKUP/"* . 2>/dev/null || true
  "$UV" sync --no-dev --quiet || true
  if systemctl list-unit-files vault-gateway.service >/dev/null 2>&1 && systemctl is-enabled --quiet vault-gateway 2>/dev/null; then
    sudo systemctl restart vault-gateway || true
  fi
  exit 1
}

cp -a "$TMP/Gateway/"* .
chmod +x deploy-pull.sh
echo "$TARGET" > .version

"$UV" sync --no-dev --quiet || rollback
"$UV" run python -c "import gateway, node, hardware" || rollback

if systemctl list-unit-files vault-gateway.service >/dev/null 2>&1 && systemctl is-enabled --quiet vault-gateway 2>/dev/null; then
  sudo systemctl restart vault-gateway
  sleep 4
  systemctl is-active --quiet vault-gateway || rollback
  echo "[ota] update to ${TARGET:0:7} succeeded and vault-gateway is healthy"
else
  echo "[ota] update to ${TARGET:0:7} succeeded"
fi
