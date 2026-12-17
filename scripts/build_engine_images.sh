#!/usr/bin/env bash
# Build self-contained, immutable Docker engine images layered atop
# `constellation-bench-polyglot:0.1.0` directly from pinned official upstream
# releases—with zero dependency on any pre-existing host agent instance.
#
# Usage:
#   scripts/build_engine_images.sh [--only native|amplifier|claude|codex|amplifier-app-acp|copilot|gemini-cli|opencode|all] \
#                                  [--base-image constellation-bench-polyglot:0.1.0] \
#                                  [--dry-run]
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BASE_IMAGE="${BASE_IMAGE:-constellation-bench-polyglot:0.1.0}"
ONLY="all"
DRY_RUN=0

# Pinned upstream release versions (override via env vars if testing newer tags).
NATIVE_VERSION="${NATIVE_VERSION:-0.15.21}"
AMPLIFIER_VERSION="${AMPLIFIER_VERSION:-0.31.3}"
CLAUDE_ACP_VERSION="${CLAUDE_ACP_VERSION:-0.118.1}"
CODEX_VERSION="${CODEX_VERSION:-0.178.0}"
CODEX_ACP_VERSION="${CODEX_ACP_VERSION:-2.16.1}"
NODE_VERSION="${NODE_VERSION:-22.24.0}"
AMPLIFIER_APP_ACP_VERSION="${AMPLIFIER_APP_ACP_VERSION:-0.1.7}"
COPILOT_VERSION="${COPILOT_VERSION:-1.0.128}"
GEMINI_CLI_VERSION="${GEMINI_CLI_VERSION:-0.74.0}"
OPENCODE_VERSION="${OPENCODE_VERSION:-1.19.6}"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --only)
      ONLY="${2:?--only requires native|amplifier|claude|codex|amplifier-app-acp|copilot|gemini-cli|opencode|all}"
      shift 2
      ;;
    --base-image)
      BASE_IMAGE="${2:?--base-image requires an image tag or digest}"
      shift 2
      ;;
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    -h|--help)
      sed -n '2,12p' "$0"
      exit 0
      ;;
    *)
      echo "Unknown argument: $1" >&2
      exit 2
      ;;
  esac
done

case "$ONLY" in
  all|native|amplifier|claude|codex|amplifier-app-acp|copilot|gemini-cli|opencode) ;;
  *)
    echo "Unsupported --only value '$ONLY' (expected native|amplifier|claude|codex|amplifier-app-acp|copilot|gemini-cli|opencode|all)" >&2
    exit 2
    ;;
esac

UNAME_ARCH="$(uname -m)"
case "$UNAME_ARCH" in
  aarch64|arm64)
    NATIVE_ARCH="linux-aarch64"
    CLAUDE_ARCH="linux-arm64"
    CODEX_ARCH="linux-arm64"
    CODEX_TRIPLE="aarch64-unknown-linux-musl"
    NODE_ARCH="linux-arm64"
    ;;
  x86_64|amd64)
    NATIVE_ARCH="linux-x86_64"
    CLAUDE_ARCH="linux-x64"
    CODEX_ARCH="linux-x64"
    CODEX_TRIPLE="x86_64-unknown-linux-musl"
    NODE_ARCH="linux-x64"
    ;;
  *)
    echo "Unsupported host architecture: $UNAME_ARCH" >&2
    exit 1
    ;;
esac

want() {
  [[ "$ONLY" == "all" || "$ONLY" == "$1" ]]
}

if [[ "$DRY_RUN" -eq 1 ]]; then
  echo "DRY RUN (arch=$UNAME_ARCH, base=$BASE_IMAGE, only=$ONLY)"
  want native            && echo "  would build: constellation-bench-polyglot-native:${NATIVE_VERSION} (microsoft/amplifier-constellation-runtime v${NATIVE_VERSION}, ${NATIVE_ARCH})"
  want amplifier         && echo "  would build: constellation-bench-polyglot-amplifier:${AMPLIFIER_VERSION} (microsoft/amplifier-agent v${AMPLIFIER_VERSION})"
  want claude            && echo "  would build: constellation-bench-polyglot-claude:${CLAUDE_ACP_VERSION} (agentclientprotocol/claude-agent-acp v${CLAUDE_ACP_VERSION}, ${CLAUDE_ARCH})"
  want codex             && echo "  would build: constellation-bench-polyglot-codex:${CODEX_VERSION} (codex ${CODEX_VERSION} + codex-acp ${CODEX_ACP_VERSION} + node ${NODE_VERSION}, ${CODEX_ARCH})"
  want amplifier-app-acp && echo "  would build: constellation-bench-polyglot-amplifier-app-acp:${AMPLIFIER_APP_ACP_VERSION} (microsoft/amplifier-app-acp v${AMPLIFIER_APP_ACP_VERSION})"
  want copilot           && echo "  would build: constellation-bench-polyglot-copilot:${COPILOT_VERSION} (@github/copilot@${COPILOT_VERSION})"
  want gemini-cli        && echo "  would build: constellation-bench-polyglot-gemini-cli:${GEMINI_CLI_VERSION} (@google/gemini-cli@${GEMINI_CLI_VERSION})"
  want opencode          && echo "  would build: constellation-bench-polyglot-opencode:${OPENCODE_VERSION} (opencode-ai@${OPENCODE_VERSION})"
  exit 0
fi

for cmd in docker curl tar; do
  command -v "$cmd" >/dev/null 2>&1 || { echo "Missing required command: $cmd" >&2; exit 1; }
done
if want native || want amplifier || want claude || want amplifier-app-acp; then
  command -v gh >/dev/null 2>&1 || { echo "Missing required command: gh (GitHub CLI)" >&2; exit 1; }
fi
if want amplifier || want amplifier-app-acp; then
  command -v uv >/dev/null 2>&1 || { echo "Missing required command: uv" >&2; exit 1; }
fi
if want amplifier-app-acp; then
  command -v git >/dev/null 2>&1 || { echo "Missing required command: git" >&2; exit 1; }
fi

STAGE_ROOT="${AMPLIFIER_SCRATCH_DIR:-/tmp}"
STAGE="$(mktemp -d "${STAGE_ROOT%/}/cbench-engines-XXXXXX")"
cleanup() { rm -rf "$STAGE"; }
trap cleanup EXIT

BUILT_TAGS=()

if want native; then
  echo "=== [native] Downloading agent-runtime v${NATIVE_VERSION} (${NATIVE_ARCH}) ==="
  mkdir -p "$STAGE/native"
  gh release download "v${NATIVE_VERSION}" -R microsoft/amplifier-constellation-runtime \
    -p "agent-runtime-${NATIVE_VERSION}-${NATIVE_ARCH}.tar.gz" \
    -p "agent-runtime-${NATIVE_VERSION}-${NATIVE_ARCH}.tar.gz.sha256" \
    -D "$STAGE/native"
  (cd "$STAGE/native" && sha256sum -c "agent-runtime-${NATIVE_VERSION}-${NATIVE_ARCH}.tar.gz.sha256")
  tar -xzf "$STAGE/native/agent-runtime-${NATIVE_VERSION}-${NATIVE_ARCH}.tar.gz" -C "$STAGE/native"
  cat > "$STAGE/native/constellation-container.json" <<'EOF'
{"services": [], "loopback_ports": [], "container_admin": true, "command_boundary": "container"}
EOF
  TAG="constellation-bench-polyglot-native:${NATIVE_VERSION}"
  docker build \
    --build-arg "BASE_IMAGE=${BASE_IMAGE}" \
    -t "$TAG" \
    -f "$REPO_ROOT/docker/Dockerfile.engine-native" \
    "$STAGE/native"
  docker run --rm --network=none --read-only --entrypoint "" "$TAG" /opt/bench-engine/agent-runtime --version
  BUILT_TAGS+=("$TAG")
fi

if want amplifier; then
  echo "=== [amplifier] Downloading amplifier-agent v${AMPLIFIER_VERSION} wheel ==="
  mkdir -p "$STAGE/amplifier"
  gh release download "v${AMPLIFIER_VERSION}" -R microsoft/amplifier-agent \
    -p "amplifier_agent_acp-${AMPLIFIER_VERSION}-py3-none-any.whl" \
    -D "$STAGE/amplifier"
  cp "$(command -v uv)" "$STAGE/amplifier/uv"
  TAG="constellation-bench-polyglot-amplifier:${AMPLIFIER_VERSION}"
  docker build \
    --build-arg "BASE_IMAGE=${BASE_IMAGE}" \
    -t "$TAG" \
    -f "$REPO_ROOT/docker/Dockerfile.engine-amplifier" \
    "$STAGE/amplifier"
  docker run --rm --network=none --read-only --entrypoint "" "$TAG" \
    /opt/bench-engine/venv/bin/python -c 'import amplifier_agent, amplifier_agent_acp; print("amplifier-agent-acp OK")'
  BUILT_TAGS+=("$TAG")
fi

if want claude; then
  echo "=== [claude] Downloading claude-agent-acp v${CLAUDE_ACP_VERSION} (${CLAUDE_ARCH}) ==="
  mkdir -p "$STAGE/claude"
  gh release download "v${CLAUDE_ACP_VERSION}" -R agentclientprotocol/claude-agent-acp \
    -p "claude-agent-acp-${CLAUDE_ARCH}.tar.gz" \
    -D "$STAGE/claude"
  tar -xzf "$STAGE/claude/claude-agent-acp-${CLAUDE_ARCH}.tar.gz" -C "$STAGE/claude"
  TAG="constellation-bench-polyglot-claude:${CLAUDE_ACP_VERSION}"
  docker build \
    --build-arg "BASE_IMAGE=${BASE_IMAGE}" \
    -t "$TAG" \
    -f "$REPO_ROOT/docker/Dockerfile.engine-claude" \
    "$STAGE/claude"
  docker run --rm --network=none --read-only --entrypoint "" "$TAG" /opt/bench-engine/claude --version
  BUILT_TAGS+=("$TAG")
fi

if want codex; then
  echo "=== [codex] Downloading codex ${CODEX_VERSION} + codex-acp ${CODEX_ACP_VERSION} + node ${NODE_VERSION} (${CODEX_ARCH}) ==="
  mkdir -p "$STAGE/codex/unpacked/node" "$STAGE/codex/unpacked/acp" "$STAGE/codex/unpacked/codex"
  curl -fsSL "https://nodejs.org/dist/v${NODE_VERSION}/node-v${NODE_VERSION}-${NODE_ARCH}.tar.gz" -o "$STAGE/codex/node.tar.gz"
  curl -fsSL "https://registry.npmjs.org/@agentclientprotocol/codex-acp/-/codex-acp-${CODEX_ACP_VERSION}.tgz" -o "$STAGE/codex/codex-acp.tgz"
  curl -fsSL "https://registry.npmjs.org/@openai/codex/-/codex-${CODEX_VERSION}-${CODEX_ARCH}.tgz" -o "$STAGE/codex/codex.tgz"
  tar -xzf "$STAGE/codex/node.tar.gz" --strip-components=1 -C "$STAGE/codex/unpacked/node"
  tar -xzf "$STAGE/codex/codex-acp.tgz" --strip-components=1 -C "$STAGE/codex/unpacked/acp"
  tar -xzf "$STAGE/codex/codex.tgz" --strip-components=1 -C "$STAGE/codex/unpacked/codex"
  TAG="constellation-bench-polyglot-codex:${CODEX_VERSION}"
  docker build \
    --build-arg "BASE_IMAGE=${BASE_IMAGE}" \
    --build-arg "CODEX_TRIPLE=${CODEX_TRIPLE}" \
    -t "$TAG" \
    -f "$REPO_ROOT/docker/Dockerfile.engine-codex" \
    "$STAGE/codex"
  docker run --rm --network=none --read-only --entrypoint "" "$TAG" /opt/bench-engine/node/bin/node --version
  docker run --rm --network=none --read-only --entrypoint "" "$TAG" \
    "/opt/bench-engine/codex/vendor/${CODEX_TRIPLE}/bin/codex" --version
  BUILT_TAGS+=("$TAG")
fi

if want amplifier-app-acp; then
  ACP_REF="${AMPLIFIER_APP_ACP_REF:-v${AMPLIFIER_APP_ACP_VERSION}}"
  ACP_TAG_SUFFIX="${AMPLIFIER_APP_ACP_TAG:-${AMPLIFIER_APP_ACP_VERSION}}"
  echo "=== [amplifier-app-acp] Cloning microsoft/amplifier-app-acp (${ACP_REF}) ==="
  mkdir -p "$STAGE/amplifier-app-acp"
  if [[ "$ACP_REF" =~ ^[0-9a-f]{7,40}$ ]]; then
    git init -q "$STAGE/amplifier-app-acp/amplifier-app-acp"
    git -C "$STAGE/amplifier-app-acp/amplifier-app-acp" remote add origin "https://github.com/microsoft/amplifier-app-acp.git"
    git -C "$STAGE/amplifier-app-acp/amplifier-app-acp" fetch --depth 1 origin "$ACP_REF"
    git -C "$STAGE/amplifier-app-acp/amplifier-app-acp" checkout --detach FETCH_HEAD
  else
    git clone --depth 1 --branch "$ACP_REF" \
      "https://github.com/microsoft/amplifier-app-acp.git" "$STAGE/amplifier-app-acp/amplifier-app-acp"
  fi
  cp "$(command -v uv)" "$STAGE/amplifier-app-acp/uv"
  cp "$REPO_ROOT/docker/amplifier-app-acp-bundle.md" "$STAGE/amplifier-app-acp/amplifier-app-acp-bundle.md"
  cp "$REPO_ROOT/docker/amplifier-app-acp-agent.json" "$STAGE/amplifier-app-acp/amplifier-app-acp-agent.json"
  TAG="constellation-bench-polyglot-amplifier-app-acp:${ACP_TAG_SUFFIX}"
  docker build \
    --build-arg "BASE_IMAGE=${BASE_IMAGE}" \
    -t "$TAG" \
    -f "$REPO_ROOT/docker/Dockerfile.engine-amplifier-app-acp" \
    "$STAGE/amplifier-app-acp"
  docker run --rm --network=none --read-only --tmpfs /tmp:rw,exec,nosuid,nodev,size=512m --entrypoint "" "$TAG" /opt/bench-engine/venv/bin/amplifier-acp --help >/dev/null
  BUILT_TAGS+=("$TAG")
fi

if want copilot; then
  echo "=== [copilot] Building @github/copilot@${COPILOT_VERSION} ==="
  mkdir -p "$STAGE/copilot"
  TAG="constellation-bench-polyglot-copilot:${COPILOT_VERSION}"
  docker build \
    --build-arg "BASE_IMAGE=${BASE_IMAGE}" \
    --build-arg "COPILOT_VERSION=${COPILOT_VERSION}" \
    -t "$TAG" \
    -f "$REPO_ROOT/docker/Dockerfile.engine-copilot" \
    "$STAGE/copilot"
  docker run --rm --network=none --read-only --tmpfs /tmp:rw,exec,nosuid,nodev,size=512m --entrypoint "" "$TAG" /opt/bench-engine/copilot/node_modules/.bin/copilot --version
  BUILT_TAGS+=("$TAG")
fi

if want gemini-cli; then
  echo "=== [gemini-cli] Building @google/gemini-cli@${GEMINI_CLI_VERSION} ==="
  mkdir -p "$STAGE/gemini-cli"
  TAG="constellation-bench-polyglot-gemini-cli:${GEMINI_CLI_VERSION}"
  docker build \
    --build-arg "BASE_IMAGE=${BASE_IMAGE}" \
    --build-arg "GEMINI_CLI_VERSION=${GEMINI_CLI_VERSION}" \
    -t "$TAG" \
    -f "$REPO_ROOT/docker/Dockerfile.engine-gemini-cli" \
    "$STAGE/gemini-cli"
  docker run --rm --network=none --read-only --tmpfs /tmp:rw,exec,nosuid,nodev,size=512m --entrypoint "" "$TAG" /opt/bench-engine/gemini-cli/node_modules/.bin/gemini --version
  BUILT_TAGS+=("$TAG")
fi

if want opencode; then
  echo "=== [opencode] Building opencode-ai@${OPENCODE_VERSION} ==="
  mkdir -p "$STAGE/opencode"
  cp "$REPO_ROOT/docker/opencode-models.json" "$STAGE/opencode/opencode-models.json"
  TAG="constellation-bench-polyglot-opencode:${OPENCODE_VERSION}"
  docker build \
    --build-arg "BASE_IMAGE=${BASE_IMAGE}" \
    --build-arg "OPENCODE_VERSION=${OPENCODE_VERSION}" \
    -t "$TAG" \
    -f "$REPO_ROOT/docker/Dockerfile.engine-opencode" \
    "$STAGE/opencode"
  docker run --rm --network=none --read-only --tmpfs /tmp:rw,exec,nosuid,nodev,size=512m --entrypoint "" "$TAG" /opt/bench-engine/opencode/node_modules/.bin/opencode --version
  BUILT_TAGS+=("$TAG")
fi

echo ""
echo "=== Built Immutable Engine Image Digests ==="
for tag in "${BUILT_TAGS[@]}"; do
  digest="$(docker image inspect --format '{{.Id}}' "$tag")"
  printf "  %-52s %s\n" "$tag" "$digest"
done
