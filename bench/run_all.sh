#!/usr/bin/env bash
# Download and benchmark Polish voice-presenter router models on Radeon 860M (Vulkan0).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
MODEL_DIR="$PROJECT_DIR/.bench-models"
RESULTS_DIR="$PROJECT_DIR/bench/results"
LLAMA_SERVER_DIR="${LLAMA_SERVER_DIR:-$HOME/Projects/models/bench/llama-b13501-rdna35}"
if [[ -n "${LLAMA_SERVER:-}" ]]; then
  SERVER="$LLAMA_SERVER"
elif [[ -x "$LLAMA_SERVER_DIR/llama-server" ]]; then
  SERVER="$LLAMA_SERVER_DIR/llama-server"
  export LD_LIBRARY_PATH="$LLAMA_SERVER_DIR${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
else
  SERVER="$(command -v llama-server)"
fi

PORT=18766
HOST=127.0.0.1

mkdir -p "$MODEL_DIR" "$RESULTS_DIR"

# Format: slug|label|size_gb|filename|url
MODELS=(
  "ministral-3-3b|Ministral 3 3B (Q4_K_M)|1.99|Ministral-3-3B-Instruct-2512-Q4_K_M.gguf|https://huggingface.co/unsloth/Ministral-3-3B-Instruct-2512-GGUF/resolve/main/Ministral-3-3B-Instruct-2512-Q4_K_M.gguf"
  "ministral-3-8b|Ministral 3 8B (Q4_K_M)|4.84|Ministral-3-8B-Instruct-2512-Q4_K_M.gguf|https://huggingface.co/unsloth/Ministral-3-8B-Instruct-2512-GGUF/resolve/main/Ministral-3-8B-Instruct-2512-Q4_K_M.gguf"
  "gemma-4-e4b|Gemma 4 E4B (Q4_K_M)|4.63|gemma-4-E4B-it-Q4_K_M.gguf|https://huggingface.co/unsloth/gemma-4-E4B-it-GGUF/resolve/main/gemma-4-E4B-it-Q4_K_M.gguf"
  "qwen3-4b|Qwen3 4B Instruct (Q4_K_M)|2.32|Qwen3-4B-Instruct-2507-Q4_K_M.gguf|https://huggingface.co/unsloth/Qwen3-4B-Instruct-2507-GGUF/resolve/main/Qwen3-4B-Instruct-2507-Q4_K_M.gguf"
  "qwen25-7b|Qwen2.5 7B Instruct (Q4_K_M)|4.36|Qwen2.5-7B-Instruct-Q4_K_M.gguf|https://huggingface.co/bartowski/Qwen2.5-7B-Instruct-GGUF/resolve/main/Qwen2.5-7B-Instruct-Q4_K_M.gguf"
  "bielik-4.5b|Bielik 4.5B v3.0 (Q8_0)|4.71|Bielik-4.5B-v3.0-Instruct.Q8_0.gguf|https://huggingface.co/speakleash/Bielik-4.5B-v3.0-Instruct-GGUF/resolve/main/Bielik-4.5B-v3.0-Instruct.Q8_0.gguf"
  "bielik-11b|Bielik 11B v3.2 (Q4_K_M)|6.26|Bielik-11B-v3.2-Instruct.Q4_K_M.gguf|https://huggingface.co/speakleash/Bielik-11B-v3.2-Instruct-GGUF/resolve/main/Bielik-11B-v3.2-Instruct.Q4_K_M.gguf"
)

SERVER_PID=""
cleanup() {
  if [[ -n "$SERVER_PID" ]] && kill -0 "$SERVER_PID" 2>/dev/null; then
    kill "$SERVER_PID" 2>/dev/null || true
    wait "$SERVER_PID" 2>/dev/null || true
  fi
}
trap cleanup EXIT

download_one() {
  local fname=$1 url=$2
  local dest="$MODEL_DIR/$fname"
  echo "[download] $fname"
  curl -fSL -C - --retry 3 --retry-delay 2 -o "$dest.part" "$url"
  mv -f "$dest.part" "$dest"
  echo "[ready]    $fname ($(du -h "$dest" | cut -f1))"
}

echo "=== STEP 1: Downloading GGUFs into $MODEL_DIR ==="
pids=()
for entry in "${MODELS[@]}"; do
  IFS='|' read -r slug label size_gb fname url <<< "$entry"
  if [[ -f "$MODEL_DIR/$fname" ]]; then
    echo "[cached]   $fname ($(du -h "$MODEL_DIR/$fname" | cut -f1))"
    continue
  fi
  download_one "$fname" "$url" &
  pids+=($!)
  if (( ${#pids[@]} >= 3 )); then
    wait "${pids[0]}"
    pids=("${pids[@]:1}")
  fi
done
for pid in "${pids[@]}"; do
  wait "$pid"
done

echo ""
echo "=== STEP 2: Running benchmarks sequentially on Vulkan0 (port $PORT) ==="
cd "$PROJECT_DIR"
for entry in "${MODELS[@]}"; do
  IFS='|' read -r slug label size_gb fname url <<< "$entry"
  model_path="$MODEL_DIR/$fname"
  log_file="$RESULTS_DIR/${slug}.server.log"
  out_json="$RESULTS_DIR/${slug}.json"

  echo ""
  echo ">>> Starting $label ($fname)..."
  "$SERVER" \
    -m "$model_path" \
    --alias "$slug" \
    --host "$HOST" \
    --port "$PORT" \
    --device Vulkan0 \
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
    --reasoning off \
    >"$log_file" 2>&1 &
  SERVER_PID=$!

  # Wait until /health returns 200
  ready=0
  for _ in $(seq 1 90); do
    if ! kill -0 "$SERVER_PID" 2>/dev/null; then
      echo "ERROR: llama-server crashed for $label. Tail of $log_file:" >&2
      tail -n 30 "$log_file" >&2
      break
    fi
    if curl -sf "http://${HOST}:${PORT}/health" >/dev/null 2>&1; then
      ready=1
      break
    fi
    sleep 1
  done

  if (( ready == 1 )); then
    uv run python bench/eval_router.py \
      --label "$label" \
      --base-url "http://${HOST}:${PORT}/v1" \
      --model "$slug" \
      --size-gb "$size_gb" \
      --out "$out_json"
  else
    echo "Skipping $label due to server startup failure." >&2
  fi

  cleanup
  SERVER_PID=""
  sleep 1
done

echo ""
echo "=== ALL BENCHMARKS COMPLETE ==="
ls -lh "$RESULTS_DIR"/*.json
