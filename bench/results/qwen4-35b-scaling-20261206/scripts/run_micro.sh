#!/usr/bin/env bash
# Run qsa_micro.py on one GPU beside production, only when production is idle; record
# production's generated-token counter before and after (a change means the run overlapped
# user traffic and should be discarded).
set -u
OUT=$REPO/bench/results/qwen4-35b-scaling-20261206/qsa-micro
mkdir -p "$OUT"
S=$HOME/.local/share/llmstack/canary-034/drivers/scaling
gen() { curl -s --max-time 5 localhost:9114/metrics | awk '/^vllm:generation_tokens_total\{/ {print $2}'; }
run() { curl -s --max-time 5 localhost:9114/metrics | awk '/^vllm:num_requests_running\{/ {print $2}'; }
r=$(run); g0=$(gen)
echo "$(date -Is) before: running=$r gen=$g0" | tee -a "$OUT/guard.txt"
if [ "$r" != "0.0" ]; then echo "production busy, not running" | tee -a "$OUT/guard.txt"; exit 3; fi
podman run --rm --name llmstack-canary-qwen4-micro --device=/dev/kfd --device=/dev/dri --group-add keep-groups \
  --security-opt seccomp=unconfined --ipc=private -e HIP_VISIBLE_DEVICES=${GPU:-3} -e GPU_MAX_HW_QUEUES=1 \
  -v $HOME/.local/share/llmstack/canary-034/triton-cache:/root/.triton/cache \
  -v "$S/qsa_micro.py:/qsa_micro.py:ro" --entrypoint= docker.io/vllm/vllm-openai-rocm:v0.34.0 \
  python3 /qsa_micro.py > "$OUT/qsa-micro.jsonl" 2> "$OUT/stderr.txt"
rc=$?
g1=$(gen)
echo "$(date -Is) after: rc=$rc gen=$g1 (delta $(python3 -c "print(float('$g1')-float('$g0'))"))" | tee -a "$OUT/guard.txt"
