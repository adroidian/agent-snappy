#!/usr/bin/env bash
# Agent Snappy 95 — Fly.io Sprite Installer
# Creates or selects a Sprite, pushes the Snappy workers & kit, installs Python deps,
# Snapmaker Orca slicer, voice TTS & offline Whisper STT, and runs a health check.
# Never prints tokens or API keys.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

SPRITE_BIN="${SPRITE_BIN:-${SNAPPY_SPRITE_BIN:-}}"
if [[ -z "${SPRITE_BIN}" ]]; then
  if command -v sprite >/dev/null 2>&1; then
    SPRITE_BIN="$(command -v sprite)"
  elif [[ -x "${HOME}/.local/bin/sprite" ]]; then
    SPRITE_BIN="${HOME}/.local/bin/sprite"
  else
    SPRITE_BIN="sprite"
  fi
fi

SPRITE_ORG="${SPRITE_ORG:-${SNAPPY_SPRITE_ORG:-}}"
SPRITE_NAME="${SPRITE_NAME:-${SNAPPY_SPRITE_NAME:-}}"
SPRITE_TOKEN_FILE="${SPRITE_TOKEN_FILE:-${SNAPPY_SPRITE_TOKEN_FILE:-}}"
INSTALL_ROOT="${SNAPPY_INSTALL_ROOT:-/home/sprite/workshop}"
REMOTE_ENV_FILE=""
OWNER_NAME="${OWNER_NAME:-}"
AI_GATEWAY_CONNECTION="${AI_GATEWAY_CONNECTION:-}"
AI_GATEWAY_URL="${AI_GATEWAY_URL:-}"
OPENAI_API_KEY_FILE="${OPENAI_API_KEY_FILE:-}"
AI_MODEL="${AI_MODEL:-}"
PRINTER_MOONRAKER_URL="${PRINTER_MOONRAKER_URL:-}"
VOICE_NAME="${VOICE_NAME:-en-GB-ThomasNeural}"
VOICE_RATE="${VOICE_RATE:--9%}"
CONFIG_OUT="${CONFIG_OUT:-}"
ORCA_URL="${SNAPPY_ORCA_URL:-https://github.com/Snapmaker/OrcaSlicer/releases/download/v2.4.3/Snapmaker_Orca_Linux_ubuntu_V2.4.3_x86_64.AppImage}"
SKIP_ORCA=0
SKIP_STT=0
NON_INTERACTIVE=0

usage() {
  cat <<'EOF'
Usage: scripts/install-sprite.sh [options]

Options:
  --org <org>                    Fly Sprites organization slug (required)
  --sprite <name>                Sprite name to create or reuse (default: agent-snappy)
  --token-file <path>            Path to chmod 0600 file holding Fly Sprites API token
  --install-root <path>          Remote install root on Sprite (default: /home/sprite/workshop)
  --owner <name>                 Name Snappy flatters (optional; defaults to "sire")
  --ai-gateway <id-or-url>       Fly Sprites OpenAI connector ID or full gateway URL
  --openai-key-file <path>       Path to chmod 0600 file holding OPENAI_API_KEY
  --model <model>                Model name (default: gpt-6.2-sol for gateway, gpt-4o-mini for OpenAI)
  --printer <url>                Optional Snapmaker U1 Moonraker URL (e.g. http://192.168.1.50)
  --config <path>                Write local snappy.env (chmod 0600) to this path
  --orca-url <url>               Override Snapmaker Orca AppImage download URL
  --skip-stt                     Skip downloading the offline Whisper STT model
  --skip-orca                    Skip downloading/extracting Snapmaker Orca
  --non-interactive              Fail instead of prompting for missing required values
  -h, --help                     Show this help
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --org) SPRITE_ORG="$2"; shift 2 ;;
    --sprite) SPRITE_NAME="$2"; shift 2 ;;
    --token-file) SPRITE_TOKEN_FILE="$2"; shift 2 ;;
    --install-root) INSTALL_ROOT="$2"; shift 2 ;;
    --remote-env-file) REMOTE_ENV_FILE="$2"; shift 2 ;;
    --owner) OWNER_NAME="$2"; shift 2 ;;
    --ai-gateway)
      if [[ "$2" == http://* || "$2" == https://* ]]; then
        AI_GATEWAY_URL="$2"
      else
        AI_GATEWAY_CONNECTION="$2"
      fi
      shift 2 ;;
    --openai-key-file) OPENAI_API_KEY_FILE="$2"; shift 2 ;;
    --model) AI_MODEL="$2"; shift 2 ;;
    --printer) PRINTER_MOONRAKER_URL="$2"; shift 2 ;;
    --config) CONFIG_OUT="$2"; shift 2 ;;
    --orca-url) ORCA_URL="$2"; shift 2 ;;
    --skip-stt) SKIP_STT=1; shift ;;
    --skip-orca) SKIP_ORCA=1; shift ;;
    --non-interactive) NON_INTERACTIVE=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

INSTALL_ROOT="${INSTALL_ROOT%/}"
if [[ -z "${REMOTE_ENV_FILE}" ]]; then
  if [[ "${INSTALL_ROOT}" == "/home/sprite/workshop" ]]; then
    REMOTE_ENV_FILE="/home/sprite/.config/agent-snappy/sprite.env"
  else
    REMOTE_ENV_FILE="${INSTALL_ROOT}/sprite.env"
  fi
fi

if ! command -v "${SPRITE_BIN}" >/dev/null 2>&1 && [[ ! -x "${SPRITE_BIN}" ]]; then
  echo "Error: sprite CLI not found (${SPRITE_BIN}). Install from https://sprites.dev first." >&2
  exit 1
fi

if [[ -z "${SPRITE_ORG}" && "${NON_INTERACTIVE}" -eq 0 && -t 0 ]]; then
  read -r -p "Fly Sprites organization slug: " SPRITE_ORG
fi
if [[ -z "${SPRITE_NAME}" ]]; then
  if [[ "${NON_INTERACTIVE}" -eq 0 && -t 0 ]]; then
    read -r -p "Sprite name [agent-snappy]: " SPRITE_NAME
  fi
  SPRITE_NAME="${SPRITE_NAME:-agent-snappy}"
fi
if [[ -z "${SPRITE_ORG}" ]]; then
  echo "Error: --org is required." >&2
  exit 1
fi

if [[ -n "${SPRITE_TOKEN_FILE}" ]]; then
  if [[ ! -f "${SPRITE_TOKEN_FILE}" ]]; then
    echo "Error: token file not found: ${SPRITE_TOKEN_FILE}" >&2
    exit 1
  fi
  export SPRITE_TOKEN="$(tr -d '\r\n' < "${SPRITE_TOKEN_FILE}")"
fi

echo "==> [1/6] Ensuring Sprite '${SPRITE_NAME}' exists in org '${SPRITE_ORG}'..."
if "${SPRITE_BIN}" info -o "${SPRITE_ORG}" -s "${SPRITE_NAME}" >/dev/null 2>&1; then
  echo "    Reusing existing Sprite '${SPRITE_NAME}'."
else
  "${SPRITE_BIN}" create --skip-console -o "${SPRITE_ORG}" "${SPRITE_NAME}"
  echo "    Created Sprite '${SPRITE_NAME}'."
fi

SPRITE_URL="$("${SPRITE_BIN}" info -o "${SPRITE_ORG}" -s "${SPRITE_NAME}" 2>/dev/null | awk '/^URL:/ {print $2}' || true)"

echo "==> [2/6] Pushing Snappy workers and CAD kit to ${INSTALL_ROOT}..."
# Use the installed package files, regardless of the caller's working directory.
ROOT_PY=()
for source_file in "${REPO_ROOT}"/*.py; do
  if [[ -f "${source_file}" ]]; then ROOT_PY+=("${source_file##*/}"); fi
done
tar -C "${REPO_ROOT}" -czf - \
  --exclude='*.env' \
  --exclude='*.env.*' \
  --exclude='.env*' \
  --exclude='*.pem' \
  --exclude='*.key' \
  --exclude='*.secret' \
  --exclude='*.token' \
  --exclude='__pycache__' \
  --exclude='*.pyc' \
  --exclude='.venv' \
  --exclude='recipes/first_snow/tests' \
  live/sprite \
  requirements.txt \
  recipes/first_snow/requirements.txt \
  "${ROOT_PY[@]}" \
  printer \
  slicer \
  recipes/first_snow/generate.py \
  recipes/first_snow/card_geometry.py \
  recipes/first_snow/geometry.cjs \
  recipes/first_snow/assets \
  recipes/first_rain/generate.py \
  | "${SPRITE_BIN}" exec --stdin -o "${SPRITE_ORG}" -s "${SPRITE_NAME}" --env "INSTALL_ROOT=${INSTALL_ROOT}" -- bash -lc '
    set -euo pipefail
    mkdir -p "${INSTALL_ROOT}/snappy" "${INSTALL_ROOT}/snappy-live" "${INSTALL_ROOT}/snappy-workspace" "${INSTALL_ROOT}/print-handoff"
    tar -xzf - -C "${INSTALL_ROOT}/snappy"
    cp -a "${INSTALL_ROOT}/snappy/live/sprite/." "${INSTALL_ROOT}/snappy-live/"
    rm -rf "${INSTALL_ROOT}/snappy/live"
  '
echo "    Workers and kit synced."

echo "==> [3/6] Installing Python 3.11 CAD kit venv & edge-tts voice deps..."
"${SPRITE_BIN}" exec --no-stdin -o "${SPRITE_ORG}" -s "${SPRITE_NAME}" --env "INSTALL_ROOT=${INSTALL_ROOT}" -- bash -lc '
  set -euo pipefail
  export PATH="/usr/local/bin:${HOME}/.local/bin:${PATH}"
  if ! command -v uv >/dev/null 2>&1; then
    curl -LsSf https://astral.sh/uv/install.sh | sh
    export PATH="${HOME}/.local/bin:${PATH}"
  fi
  if [[ ! -x "${INSTALL_ROOT}/snappy/.venv/bin/python" ]]; then
    uv venv --python 3.11 "${INSTALL_ROOT}/snappy/.venv"
  fi
  uv pip install --python "${INSTALL_ROOT}/snappy/.venv/bin/python" -r "${INSTALL_ROOT}/snappy/requirements.txt"
  mkdir -p "${INSTALL_ROOT}/voice-deps/site"
  uv pip install --system --target "${INSTALL_ROOT}/voice-deps/site" --upgrade edge-tts==7.3.1
'
echo "    Kit venv and TTS installed."

if [[ "${SKIP_STT}" -eq 0 ]]; then
  echo "==> [4/6] Installing offline Whisper STT (faster-whisper-base)..."
  "${SPRITE_BIN}" exec --no-stdin -o "${SPRITE_ORG}" -s "${SPRITE_NAME}" --env "INSTALL_ROOT=${INSTALL_ROOT}" -- bash -lc '
    set -euo pipefail
    export PATH="/usr/local/bin:${HOME}/.local/bin:${PATH}"
    mkdir -p "${INSTALL_ROOT}/voice/models"
    if [[ ! -x "${INSTALL_ROOT}/voice/.venv/bin/python" ]]; then
      uv venv --python 3.11 "${INSTALL_ROOT}/voice/.venv"
    fi
    uv pip install --python "${INSTALL_ROOT}/voice/.venv/bin/python" faster-whisper==1.2.1 av==16.1.0
    if [[ ! -f "${INSTALL_ROOT}/voice/models/faster-whisper-base/model.bin" ]]; then
      "${INSTALL_ROOT}/voice/.venv/bin/python" - <<'PY'
import os
from faster_whisper import download_model
out = os.path.join(os.environ["INSTALL_ROOT"], "voice/models/faster-whisper-base")
path = download_model("base", output_dir=out)
print("STT model ready:", path)
PY
    fi
  '
else
  echo "==> [4/6] Skipping offline Whisper STT (--skip-stt)."
fi

if [[ "${SKIP_ORCA}" -eq 0 ]]; then
  echo "==> [5/6] Installing bubblewrap and Snapmaker Orca slicer..."
  "${SPRITE_BIN}" exec --no-stdin -o "${SPRITE_ORG}" -s "${SPRITE_NAME}" --env "INSTALL_ROOT=${INSTALL_ROOT},SNAPPY_ORCA_URL=${ORCA_URL}" -- bash -lc '
    set -euo pipefail
    if ! command -v bwrap >/dev/null 2>&1 && sudo -n true 2>/dev/null; then
      sudo apt-get update -qq
      sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq \
        bubblewrap libgtk-3-0t64 libwebkit2gtk-4.1-0 libglu1-mesa libegl1 libgl1 libglx-mesa0 \
        libxkbcommon0 libgstreamer1.0-0 libgstreamer-plugins-base1.0-0 libsoup-3.0-0 \
        libsecret-1-0 fonts-dejavu-core >/dev/null 2>&1 || \
      sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq \
        bubblewrap libgtk-3-0 libglu1-mesa libegl1 libgl1 libxkbcommon0 fonts-dejavu-core >/dev/null 2>&1 || true
    fi
    mkdir -p "${INSTALL_ROOT}/orca/deps/usr/lib/x86_64-linux-gnu"
    cd "${INSTALL_ROOT}/orca"
    if [[ ! -x squashfs-root/bin/snapmaker-orca ]]; then
      curl -fL --retry 3 -o orca.AppImage "${SNAPPY_ORCA_URL}"
      chmod +x orca.AppImage
      rm -rf squashfs-root
      ./orca.AppImage --appimage-extract >/dev/null
      rm -f orca.AppImage
    fi
    sha256sum squashfs-root/bin/snapmaker-orca | cut -d" " -f1 > orca.sha256
    echo "    Orca extracted and SHA recorded."
  '
else
  echo "==> [5/6] Skipping Snapmaker Orca (--skip-orca)."
fi

echo "==> [6/6] Writing Sprite runtime config (0600) and running Sprite health check..."
{
  printf '# Generated by scripts/install-sprite.sh (mode 0600)\n'
  printf 'OWNER_NAME=%s\n' "${OWNER_NAME}"
  printf 'VOICE_NAME=%s\n' "${VOICE_NAME}"
  printf 'VOICE_RATE=%s\n' "${VOICE_RATE}"
  [[ -n "${AI_MODEL}" ]] && printf 'AI_MODEL=%s\n' "${AI_MODEL}"
  [[ -n "${AI_GATEWAY_URL}" ]] && printf 'AI_GATEWAY_URL=%s\n' "${AI_GATEWAY_URL}"
  [[ -n "${AI_GATEWAY_CONNECTION}" ]] && printf 'AI_GATEWAY_CONNECTION=%s\n' "${AI_GATEWAY_CONNECTION}"
  if [[ -n "${OPENAI_API_KEY_FILE}" && -f "${OPENAI_API_KEY_FILE}" ]]; then
    printf 'OPENAI_API_KEY=%s\n' "$(tr -d '\r\n' < "${OPENAI_API_KEY_FILE}")"
  elif [[ -n "${OPENAI_API_KEY:-}" ]]; then
    printf 'OPENAI_API_KEY=%s\n' "${OPENAI_API_KEY}"
  fi
  printf 'SNAPPY_LIVE_ROOT=%s/snappy-live\n' "${INSTALL_ROOT}"
  printf 'SNAPPY_KIT_DIR=%s/snappy\n' "${INSTALL_ROOT}"
  printf 'SNAPPY_KIT_PYTHON=%s/snappy/.venv/bin/python\n' "${INSTALL_ROOT}"
  printf 'SNAPPY_VOICE_PYTHON=%s/voice/.venv/bin/python\n' "${INSTALL_ROOT}"
  printf 'SNAPPY_VOICE_DEPS=%s/voice-deps/site\n' "${INSTALL_ROOT}"
  printf 'SNAPPY_ORCA_DIR=%s/orca\n' "${INSTALL_ROOT}"
  printf 'SNAPPY_STT_MODEL_DIR=%s/voice/models/faster-whisper-base\n' "${INSTALL_ROOT}"
} | "${SPRITE_BIN}" exec --stdin -o "${SPRITE_ORG}" -s "${SPRITE_NAME}" --env "REMOTE_ENV_FILE=${REMOTE_ENV_FILE}" -- bash -lc '
  umask 077
  mkdir -p "$(dirname "${REMOTE_ENV_FILE}")"
  cat > "${REMOTE_ENV_FILE}"
  chmod 600 "${REMOTE_ENV_FILE}"
'

if [[ -n "${CONFIG_OUT}" ]]; then
  umask 077
  mkdir -p "$(dirname "${CONFIG_OUT}")"
  {
    printf '# Generated by scripts/install-sprite.sh (mode 0600)\n'
    printf 'OWNER_NAME=%s\n' "${OWNER_NAME}"
    printf 'VOICE_NAME=%s\n' "${VOICE_NAME}"
    printf 'VOICE_RATE=%s\n' "${VOICE_RATE}"
    printf 'SNAPPY_THEME=ugly-sweater\n'
    printf 'SPRITE_ORG=%s\n' "${SPRITE_ORG}"
    printf 'SPRITE_NAME=%s\n' "${SPRITE_NAME}"
    [[ -n "${SPRITE_URL}" ]] && printf 'SPRITE_URL=%s\n' "${SPRITE_URL}"
    printf 'SPRITE_BIN=%s\n' "${SPRITE_BIN}"
    [[ -n "${SPRITE_TOKEN_FILE}" ]] && printf 'SPRITE_TOKEN_FILE=%s\n' "${SPRITE_TOKEN_FILE}"
    [[ -n "${AI_GATEWAY_URL}" ]] && printf 'AI_GATEWAY_URL=%s\n' "${AI_GATEWAY_URL}"
    [[ -n "${AI_GATEWAY_CONNECTION}" ]] && printf 'AI_GATEWAY_CONNECTION=%s\n' "${AI_GATEWAY_CONNECTION}"
    [[ -n "${AI_MODEL}" ]] && printf 'AI_MODEL=%s\n' "${AI_MODEL}"
    printf 'PRINTER_MOONRAKER_URL=%s\n' "${PRINTER_MOONRAKER_URL}"
    printf 'PORT=8463\n'
    printf 'SNAPPY_SPRITE_WORKSPACE=%s/snappy-workspace\n' "${INSTALL_ROOT}"
    printf 'SNAPPY_LIVE_ROOT=%s/snappy-live\n' "${INSTALL_ROOT}"
    printf 'SNAPPY_KIT_DIR=%s/snappy\n' "${INSTALL_ROOT}"
    printf 'SNAPPY_KIT_PYTHON=%s/snappy/.venv/bin/python\n' "${INSTALL_ROOT}"
    printf 'SNAPPY_VOICE_PYTHON=%s/voice/.venv/bin/python\n' "${INSTALL_ROOT}"
    printf 'SNAPPY_VOICE_DEPS=%s/voice-deps/site\n' "${INSTALL_ROOT}"
    printf 'SNAPPY_ORCA_DIR=%s/orca\n' "${INSTALL_ROOT}"
    printf 'SNAPPY_HANDOFF_DIR=%s/print-handoff\n' "${INSTALL_ROOT}"
    printf 'SNAPPY_STT_MODEL_DIR=%s/voice/models/faster-whisper-base\n' "${INSTALL_ROOT}"
    printf 'SNAPPY_SPRITE_ENV_FILE=%s\n' "${REMOTE_ENV_FILE}"
  } > "${CONFIG_OUT}"
  chmod 600 "${CONFIG_OUT}"
  echo "    Wrote local config to ${CONFIG_OUT} (mode 0600)."
fi

"${SPRITE_BIN}" exec --no-stdin -o "${SPRITE_ORG}" -s "${SPRITE_NAME}" \
  --env "SNAPPY_SPRITE_ENV_FILE=${REMOTE_ENV_FILE}" -- \
  python3 "${INSTALL_ROOT}/snappy-live/agent_turn.py" --health

echo ""
echo "Sprite '${SPRITE_NAME}' is provisioned! Next steps:"
echo "  1. Run: npx agent-snappy pair --org ${SPRITE_ORG} --sprite ${SPRITE_NAME}"
echo "  2. Run: npx agent-snappy doctor"
echo "  3. Run: npx agent-snappy start"
