#!/usr/bin/env bash
# usage: launch.sh <tag> [extra vllm serve args...]
# env: MTP=1|0 (default 1), PROF=1 torch profiler into canary-034/prof/<tag>, MML (default -1), NOEP=1, CC=<compilation-config json>, PTRACE=1
set -u
TAG=$1; shift
WT=$REPO
C=$HOME/.local/share/llmstack/canary-034
OUT=$WT/bench/results/qwen4-35b-scaling-20261206/$TAG
mkdir -p "$OUT" "$C/vllm-cache" "$C/triton-cache"
CTR=llmstack-canary-qwen4-$TAG
MTP=${MTP:-1}; PROF=${PROF:-0}; MML=${MML:--1}
CCDEF='{"prefill_cudagraph_capture_token_sizes":[1,2,4,8,16,32],"decode_cudagraph_capture_request_sizes":[1,2,4,8,16,32]}'
CC=${CC:-$CCDEF}
PATCH=$WT/config/patches/vllm-v0.34.0-qwen4moe/patched
SP=/usr/local/lib/python3.12/dist-packages
mounts=()
while IFS= read -r f; do rel=${f#$PATCH/}; mounts+=(-v "$f:$SP/$rel:ro"); done < <(find "$PATCH" -type f | sort)
if [ ${#mounts[@]} -ne 32 ]; then echo "expected 16 patch files, got $((${#mounts[@]}/2))"; exit 1; fi
args=(--host 127.0.0.1 --port 9234 --served-model-name qwen4-35b-canary
  --tensor-parallel-size 4 --load-format safetensors
  --max-model-len "$MML" --max-num-seqs 32 --max-num-batched-tokens 8192 --gpu-memory-utilization 0.90
  --enable-prefix-caching --enable-chunked-prefill --trust-remote-code
  --reasoning-parser qwen4 --enable-auto-tool-choice --tool-call-parser qwen4 --language-model-only)
if [ "${NOEP:-0}" != 1 ]; then args+=(--enable-expert-parallel); fi
if [ "$MTP" = 1 ]; then
  args+=(--speculative-config '{"method":"mtp","num_speculative_tokens":1,"index_share_for_mtp_iteration":true}' --compilation-config "$CC")
else
  args+=(--cudagraph-capture-sizes 1 2 4 8 16 32)
fi
pmount=()
if [ "$PROF" = 1 ]; then
  mkdir -p "$C/prof/$TAG"
  pmount=(-v "$C/prof/$TAG:/prof")
  args+=(--profiler-config '{"profiler":"torch","torch_profiler_dir":"/prof","torch_profiler_with_stack":false,"ignore_frontend":true}')
fi
extra=()
if [ "${PTRACE:-0}" = 1 ]; then extra=(--cap-add SYS_PTRACE); fi
args+=("$@")
{
  echo "=== $TAG $(date -Is) MTP=$MTP PROF=$PROF MML=$MML NOEP=${NOEP:-0} CC=$CC EXTRA=$*"
  grep MemFree /proc/meminfo
  "$WT/scripts/llm-prestart" --need-free-gib 80 -- true
  grep MemFree /proc/meminfo
} >> "$OUT/prov.txt" 2>&1
podman run -d --name "$CTR" --device=/dev/kfd --device=/dev/dri --group-add keep-groups \
  --security-opt seccomp=unconfined --security-opt apparmor=unconfined \
  --ipc=private --shm-size=32g --ulimit memlock=-1:-1 --network=host "${extra[@]}" \
  -v /mnt/models/llm:/models:ro -v "$C/vllm-cache:/root/.cache/vllm" -v "$C/triton-cache:/root/.triton/cache" \
  "${pmount[@]}" "${mounts[@]}" \
  -e HSA_ENABLE_SDMA=0 -e TORCH_BLAS_PREFER_HIPBLASLT=1 -e VLLM_ROCM_USE_AITER=0 -e GPU_MAX_HW_QUEUES=1 \
  --entrypoint= docker.io/vllm/vllm-openai-rocm:v0.34.0 \
  vllm serve /models/Qwen4-35B-A3B-FP8 "${args[@]}" > /dev/null || exit 1
podman inspect "$CTR" --format '{{json .Args}}' >> "$OUT/prov.txt"
t0=$(date +%s)
while true; do
  if curl -sf http://127.0.0.1:9234/health > /dev/null; then echo "startup OK after $(( $(date +%s)-t0 )) s" | tee -a "$OUT/prov.txt"; break; fi
  if ! podman ps -q --filter name="$CTR" | grep -q .; then echo "container died" | tee -a "$OUT/prov.txt"; podman logs "$CTR" > "$OUT/death.log" 2>&1; exit 1; fi
  if [ $(( $(date +%s)-t0 )) -gt 1500 ]; then echo timeout | tee -a "$OUT/prov.txt"; exit 1; fi
  sleep 5
done
podman logs "$CTR" > "$OUT/startup.log" 2>&1
grep -aE "GPU KV cache size|max_model_len=|Graph capturing finished|MoE backend|MoE config|PLE|Engram|engram|Using [A-Z_]+ backend" "$OUT/startup.log" | cut -c1-400 | sort -u | head -60 > "$OUT/startup-excerpt.txt"
amd-smi metric -m 2>/dev/null | grep -E 'USED_VRAM' | tr -s ' ' | tr '\n' ' ' >> "$OUT/prov.txt"; echo >> "$OUT/prov.txt"
grep -E 'MemFree|Shmem:' /proc/meminfo >> "$OUT/prov.txt"
