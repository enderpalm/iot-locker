#!/usr/bin/env bash
# Slim pull-based OTA updater & version switcher for the Pi gateway.
# Only deploys explicit `gateway-v*` tagged releases (not regular branch commits, unless --branch is requested).
#
# Usage on the Pi:
#   ./deploy-pull.sh                  # auto-update to the latest verified tag (or stay on pinned version)
#   ./deploy-pull.sh --list           # list all available gateway-v* tags on GitHub and show current version
#   ./deploy-pull.sh gateway-v0.1.0   # traverse/switch to a specific older or newer tag (pins until --unpin)
#   ./deploy-pull.sh --prev           # step back to the previous gateway-v* tag
#   ./deploy-pull.sh --next           # step forward to the next gateway-v* tag
#   ./deploy-pull.sh --unpin          # unpin and update to the latest release tag
#   ./deploy-pull.sh --branch         # pull latest origin/Gateway branch tip directly (for dev testing)
set -euo pipefail
cd "$(dirname "$0")"
export PATH="$HOME/.local/bin:$PATH"
UV=$(command -v uv || echo "$HOME/.local/bin/uv")
REPO_SSH="${GATEWAY_REPO_SSH:-git@github.com:enderpalm/iot-locker.git}"

CUR_TAG=$(awk '{print $1}' .version 2>/dev/null || echo "none")
CUR_SHA=$(awk '{print $2}' .version 2>/dev/null || echo "none")
PINNED=$(cat .pinned 2>/dev/null || echo "")

# Fetch all remote tags sorted by version (oldest -> newest)
list_tags() {
  git ls-remote --tags --refs "$REPO_SSH" "refs/tags/gateway-v*" 2>/dev/null |
    awk '{sub("refs/tags/", "", $2); print $2 "\t" $1}' |
    sort -V
}

resolve_ref() {
  local ref="$1"
  git ls-remote "$REPO_SSH" "refs/tags/$ref^{}" "refs/tags/$ref" "refs/heads/$ref" 2>/dev/null |
    head -n1 | awk '{print $1}'
}

ARG="${1:-}"

if [ "$ARG" = "--list" ] || [ "$ARG" = "-l" ]; then
  echo "Current installed version: $CUR_TAG (${CUR_SHA:0:7})${PINNED:+ [PINNED to $PINNED]}"
  echo "Available gateway-v* tags on GitHub:"
  TAGS=$(list_tags)
  if [ -z "$TAGS" ]; then
    echo "  (no gateway-v* tags pushed yet)"
  else
    while IFS=$'\t' read -r t sha; do
      mark="  "
      [ "$t" = "$CUR_TAG" ] && mark="* "
      echo "${mark}${t}  (${sha:0:7})"
    done <<< "$TAGS"
  fi
  exit 0
fi

if [ "$ARG" = "--unpin" ]; then
  rm -f .pinned
  PINNED=""
  ARG=""
  echo "[ota] unpinned; tracking latest release tag"
fi

if [ "$ARG" = "--prev" ] || [ "$ARG" = "--next" ]; then
  mapfile -t TAG_NAMES < <(list_tags | awk '{print $1}')
  COUNT=${#TAG_NAMES[@]}
  if [ "$COUNT" -eq 0 ]; then
    echo "[ota] no gateway-v* tags found on remote"
    exit 1
  fi
  IDX=-1
  for i in "${!TAG_NAMES[@]}"; do
    if [ "${TAG_NAMES[$i]}" = "$CUR_TAG" ]; then
      IDX=$i
      break
    fi
  done
  if [ "$ARG" = "--prev" ]; then
    NEW_IDX=$(( IDX > 0 ? IDX - 1 : 0 ))
  else
    NEW_IDX=$(( IDX >= 0 && IDX < COUNT - 1 ? IDX + 1 : COUNT - 1 ))
  fi
  ARG="${TAG_NAMES[$NEW_IDX]}"
  echo "$ARG" > .pinned
  echo "[ota] stepping to $ARG (pinned; use --unpin to resume auto-tracking)"
elif [ "$ARG" = "--branch" ]; then
  TARGET_LABEL="Gateway-branch"
  TARGET=$(resolve_ref "Gateway")
elif [ -n "$ARG" ]; then
  echo "$ARG" > .pinned
  PINNED="$ARG"
  echo "[ota] pinning to requested tag: $ARG"
fi

if [ "${ARG:-}" != "--branch" ]; then
  if [ -n "$PINNED" ]; then
    TARGET_LABEL="$PINNED"
    TARGET=$(resolve_ref "$PINNED")
  else
    # Track `gateway-release` (moved by GitHub Actions on gateway-v* tags) or the newest gateway-v* tag
    LATEST_LINE=$(list_tags | tail -n1)
    if [ -z "$LATEST_LINE" ]; then
      exit 0
    fi
    TARGET_LABEL=$(echo "$LATEST_LINE" | awk '{print $1}')
    TARGET=$(resolve_ref "gateway-release")
    [ -n "$TARGET" ] || TARGET=$(echo "$LATEST_LINE" | awk '{print $2}')
  fi
fi

if [ -z "${TARGET:-}" ]; then
  echo "[ota] could not resolve target '${TARGET_LABEL:-unknown}' on remote"
  exit 1
fi

if [ "$CUR_SHA" = "$TARGET" ] && [ "$CUR_TAG" = "$TARGET_LABEL" ]; then
  exit 0
fi
echo "[ota] switching gateway runtime from $CUR_TAG (${CUR_SHA:0:7}) -> $TARGET_LABEL (${TARGET:0:7})..."

TMP=$(mktemp -d)
BACKUP=$(mktemp -d)
trap 'rm -rf "$TMP" "$BACKUP"' EXIT

cp -a gateway.py inference.py node.py hardware.py dev.py matrix_frames.json pyproject.toml uv.lock scripts .version "$BACKUP/" 2>/dev/null || true

git -C "$TMP" init -q
git -C "$TMP" remote add origin "$REPO_SSH"
git -C "$TMP" config core.sparseCheckout true
cat <<'SPARSE' > "$TMP/.git/info/sparse-checkout"
Gateway/gateway.py
Gateway/inference.py
Gateway/node.py
Gateway/hardware.py
Gateway/dev.py
Gateway/matrix_frames.json
Gateway/pyproject.toml
Gateway/uv.lock
Gateway/.env.example
Gateway/deploy-pull.sh
Gateway/tools.sh
Gateway/scripts/download_models.py
Gateway/scripts/tui.py
SPARSE
git -C "$TMP" fetch -q --depth 1 origin "$TARGET" || exit 1
git -C "$TMP" checkout -q FETCH_HEAD

rollback() {
  echo "[ota] update failed; rolling back to $CUR_TAG (${CUR_SHA:0:7})"
  cp -a "$BACKUP/"* . 2>/dev/null || true
  "$UV" sync --no-dev --quiet || true
  if systemctl list-unit-files vault-gateway.service >/dev/null 2>&1 && systemctl is-enabled --quiet vault-gateway 2>/dev/null; then
    sudo systemctl restart vault-gateway || true
  fi
  exit 1
}

cp -a "$TMP/Gateway/"* .
chmod +x deploy-pull.sh
echo "$TARGET_LABEL $TARGET" > .version

"$UV" sync --no-dev --quiet || rollback
"$UV" run python -c "import gateway, inference, node, hardware" || rollback

if systemctl list-unit-files vault-gateway.service >/dev/null 2>&1 && systemctl is-enabled --quiet vault-gateway 2>/dev/null; then
  sudo systemctl restart vault-gateway
  sleep 4
  systemctl is-active --quiet vault-gateway || rollback
  echo "[ota] now running $TARGET_LABEL (${TARGET:0:7}) and vault-gateway is healthy"
else
  echo "[ota] now running $TARGET_LABEL (${TARGET:0:7})"
fi
