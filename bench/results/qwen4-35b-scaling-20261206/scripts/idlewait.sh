#!/usr/bin/env bash
# Wait until production :9114 (qwen4-35b-code) has had no running/waiting requests and no
# new generated tokens for IDLE_S seconds. Logs a line every check to idlewait.log.
IDLE_S=${IDLE_S:-600}
LOG=$HOME/.local/share/llmstack/canary-034/drivers/scaling/idlewait.log
start=$(date +%s); quiet_since=""; prev=""
echo "start $(date -Is)" >> "$LOG"
while true; do
  m=$(curl -s --max-time 5 localhost:9114/metrics)
  run=$(echo "$m" | awk '/^vllm:num_requests_running\{/ {print $2}')
  wait=$(echo "$m" | awk '/^vllm:num_requests_waiting\{/ {print $2}')
  gen=$(echo "$m" | awk '/^vllm:generation_tokens_total\{/ {print $2}')
  now=$(date +%s)
  if [ -z "$m" ]; then echo "$(date -Is) metrics unreachable" >> "$LOG"; quiet_since=""; sleep 30; continue; fi
  if [ "$run" = "0.0" ] && [ "$wait" = "0.0" ] && [ "$gen" = "$prev" ]; then
    [ -z "$quiet_since" ] && quiet_since=$now
  else
    quiet_since=""
  fi
  prev=$gen
  echo "$(date -Is) running=$run waiting=$wait gen=$gen quiet_for=$([ -n "$quiet_since" ] && echo $((now-quiet_since)) || echo 0)" >> "$LOG"
  if [ -n "$quiet_since" ] && [ $((now-quiet_since)) -ge "$IDLE_S" ]; then
    echo "IDLE ${IDLE_S}s reached at $(date -Is), waited $((now-start)) s total" | tee -a "$LOG"; exit 0
  fi
  sleep 30
done
