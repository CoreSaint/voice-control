#!/usr/bin/env bash
# Launch one of the benchmarked router GGUF models locally via llama-server (port 18766).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
LLAMA_SERVER_DIR="${LLAMA_SERVER_DIR:-$HOME/Projects/models/bench/llama-b13501-rdna35}"

if [[ -n "${LLAMA_SERVER:-}" ]]; then
  SERVER="$LLAMA_SERVER"
elif [[ -x "$LLAMA_SERVER_DIR/llama-server" ]]; then
  SERVER="$LLAMA_SERVER_DIR/llama-server"
  export LD_LIBRARY_PATH="$LLAMA_SERVER_DIR${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
else
  SERVER="$(command -v llama-server)"
fi

MODEL="${1:-gemma}"
case "$MODEL" in
  gemma|gemma4|e4b)
    GGUF="$PROJECT_DIR/.bench-models/gemma-4-E4B-it-Q4_K_M.gguf"
    ALIAS="gemma4:e4b"
    ;;
  ministral|3b)
    GGUF="$PROJECT_DIR/.bench-models/Ministral-3-3B-Instruct-2512-Q4_K_M.gguf"
    ALIAS="ministral-3:3b"
    ;;
  bielik|11b)
    GGUF="$PROJECT_DIR/.bench-models/Bielik-11B-v3.2-Instruct.Q4_K_M.gguf"
    ALIAS="bielik-11b-v3.2"
    ;;
  *)
    echo "Usage: $0 [gemma|ministral|bielik]" >&2
    exit 1
    ;;
esac

DEVICE_ARGS=()
if [[ "${LLAMA_DEVICE:-Vulkan0}" != "none" ]]; then
  DEVICE_ARGS=(--device "${LLAMA_DEVICE:-Vulkan0}")
fi

echo "Serving $ALIAS on http://127.0.0.1:18766/v1 ($SERVER)..."
exec "$SERVER" \
  -m "$GGUF" \
  --alias "$ALIAS" \
  --host 127.0.0.1 \
  --port 18766 \
  "${DEVICE_ARGS[@]}" \
  -ngl 99 \
  -c 4096 \
  --threads 8 \
  --batch-size 512 \
  --ubatch-size 256 \
  --cache-type-k q8_0 \
  --cache-type-v q8_0 \
  --flash-attn on \
  --kv-offload \
  --load-mode mmap \
  --parallel 1 \
  --no-webui \
  --jinja \
  --no-mmproj \
  --reasoning off
