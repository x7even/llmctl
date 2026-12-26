# llmstack model registry — reference

All profiles are defined in `config/models.yaml` and routed by llama-swap based
on the OpenAI `model` field. This document explains each profile's purpose,
configuration rationale, and benchmark data.

---

## Hardware context

4× AMD Radeon AI PRO R9700 (gfx1201 / RDNA4), 32 GB VRAM each → 128 GB total.
No screen; GPU-only headless rig. PCIe 5.0 ×16 per slot.

---

## Backend images

| Image | vLLM | ROCm | Use when |
|---|---|---|---|
| `docker.io/vllm/vllm-openai-rocm:v0.34.0` | 0.34.0 | 10.0 (userspace) | All vLLM profiles except `glimmer-1.5-30b`, Flash-Next included (pinned 2026-11, `docs/upgrade-plan-2026-11.md`) |
| `docker.io/vllm/vllm-openai-rocm:v0.36.0` | 0.36.0 | not recorded | `glimmer-1.5-30b` only, with a three-file backport (`docs/glimmer-1.5-bringup.md`) |
| `docker.io/vllm/vllm-openai-rocm:v0.26.0` | 0.26.0+rocm723 | 7.2.3 | Previous pin; **emergency rollback only** since 2026-11-27 (0.34.0 is the minimum for all new work). Same image as `localhost/llmstack-vllm-rollback:v0.26.0` |
| `localhost/llmstack-llama:latest` | llama.cpp | Vulkan | GGUF models |

All vLLM profiles use `--entrypoint="" ... vllm serve` because the AMD official
image has `ENTRYPOINT ["vllm", "serve"]` — omitting the explicit `vllm serve`
prefix results in `vllm serve serve /models/...` which fails.

**v0.34.0 notes** (from `docs/upgrade-plan-2026-11.md`):
- MTP profiles state their capture sizes with `--compilation-config` (prefill token sizes and
  decode request sizes). No-MTP profiles keep `--cudagraph-capture-sizes`.
- TRITON_ATTN is auto-selected and works with MTP. At 130K, `qwen3.6-35b-code` went from 7.3 to
  140.4 tok/s.
- Stock KV pools are 13-36% smaller than on 0.26: 0.34's default (extensible) KV sizing keeps a
  3 GiB ROCm margin per card. Tuned 2026-11-27 (Phase 3c): `qwen3.8-27b-code`,
  `qwen3.8-flash-next-vllm` and `qwen3.6-35b-code` mount a patched `extensible_kv_cache.py`
  (upstream PR #69994 + 1 GiB floor), measured at 891,289 → 1,005,399, ~394K → ~553K and
  1,088,989 → 1,217,331 tokens. Other profiles keep stock sizing. Moderate confidence: 6 clean
  floor-1 spawns, one per arm on the 35B.
- **Policy (2026-11-27): v0.34.0 is the minimum** for new profiles, canaries and benchmarks;
  older images are emergency rollback only.
- Responses carry `reasoning` in place of `reasoning_content`.
- The per-profile history below is mostly 0.26-era.

### vLLM cold start time

Measured on v0.34.0: a cold compile (empty `.vllm-cache/`) takes 142–217 s, and warm starts take
70–147 s. The 18–20 min first boots in older notes are from vLLM ≤0.25.

The compilation cache is mounted via `-v .vllm-cache:/root/.cache/vllm` and
`-v .triton-cache:/root/.triton/cache`. `llmctl up` creates the directories.
After the first start they are populated and subsequent starts skip the Inductor compilation.
`glimmer-1.5-30b` uses its own pair, `.vllm-cache-0.36` and `.triton-cache-0.36`, created the same way.

`healthCheckTimeout` and the `llmctl swap` timeout are both 2100 s. That is a ceiling, not the
expected wait. Run `llmctl logs <profile>` and wait for "Application startup complete."

---

## Profiles

The per-profile tables below are the headline figures. Every measured cell —
prefill and decode in one row, cold and prewarmed kept apart, with the
steady-state decode distribution — is generated into
`docs/benchmark-results-full.md` by `bench/report_full_table.py`.

### Qwen3.8-27B FP8 — the default family (`qwen3.8-27b-code` / `-think` / `-fast`)

Official `Qwen/Qwen3.8-27B-FP8` (Apache 2.0, 30.9 GB including the bundled MTP head).
Dense 27B, 262 144 native context (served at 131 072), vision-capable, tool calls via the
`qwen3_xml` parser, reasoning via the `qwen3` parser. One checkpoint, three profiles:

| Profile | MTP | Thinking default | Use for |
|---|---|---|---|
| `qwen3.8-27b-code` | yes (2 draft tokens) | on, `reasoning_effort=medium` | interactive coding, Claude Code / OpenCode |
| `qwen3.8-27b-think` | no | on, `reasoning_effort=medium` | many parallel agents (no draft/verify overhead) |
| `qwen3.8-27b-fast` | yes | off (`enable_thinking=false`) | quick answers, bulk and batch work |

Per-profile defaults are set server-side with `--default-chat-template-kwargs`; any request can
override them with its own `chat_template_kwargs` (the request wins). The model's own template
default is `reasoning_effort=xhigh`, which produces very long or runaway think blocks, so the thinking
profiles default to `medium` (finishes typical code tasks in roughly 2–8k tokens).

Decode throughput, `medium-256`, `--no-thinking`, 32 requests per level, vLLM 0.26.0, MTP on:

| serial | conc=1 | conc=2 | conc=4 | conc=8 | conc=16 |
|---|---|---|---|---|---|
| 66 | 66 | 113 | 194 | 361 | 549 |

Comparison against Qwen3.6-27B: `bench/benchmark-qwen3.8-vs-3.6-27b-2026-10-05.md`
(throughput is equal; Qwen3.8 was weaker on the expression-evaluator task).

### Qwen3.6-35B — retained previous generation (`qwen3.6-35b-code`, `-128k-nomtp`, `-fast`)

Three Qwen3.6-35B-A3B FP8 MoE profiles stay in `config/models.yaml` as a reference set: MTP +
thinking (`-code`), thinking without MTP (`-128k-nomtp`), and thinking off (`-fast`). The sections
below describe them in detail.

### `qwen3.6-35b-code` — primary coding assistant

**Aliases:** `qwen3.6`, `qwen3.6-35b`, `qwen3.6-35b-fp8`

**Use for:** Claude Code, OpenCode, agentic multi-step coding, any task where
output quality matters more than raw latency.

**Key settings:**
- `--speculative-config '{"method": "mtp", "num_speculative_tokens": 2}'` — Multi-Token
  Prediction using the bundled `mtp.safetensors` draft head. Lossless: main model
  verifies every proposed token. Gains are largest at higher concurrency where
  batch decoding amortises verification cost.
- `--kv-cache-dtype fp8` — KV values stored in FP8; reduces VRAM per token,
  enabling larger effective batch sizes.
- `--enable-expert-parallel` — MoE experts distributed across GPUs for better
  utilisation with TP=4.
- `--reasoning-parser qwen3` — strips `<think>…</think>` from `content` and
  exposes it in the response's reasoning field. Thinking is ON by default (Qwen3.6 native).
  **Field name changed in vLLM 0.24.0:** responses now carry `message.reasoning`
  (streaming: `delta.reasoning`); vLLM ≤0.22.x used `message.reasoning_content`.
  Clients parsing the old field silently get nothing. v0.34.0 returns only `reasoning`.
- `--enable-prefix-caching` — caches common prompt prefixes across requests.
  Agentic workflows with shared system prompts see 2–3× effective throughput gain.
- `--cudagraph-capture-sizes 1 2 4 8 16 32` — explicit graph sizes instead of
  the default ~2000. Cuts graph capture from ~14 min to 13 s with no throughput
  loss at practical concurrency levels (batches > 32 fall back to eager).
- Context: 262,144 tokens (native hybrid linear+full attention)

**Benchmark — vLLM 0.22.1, no-thinking, no-MTP (2026-06-06):**

> **Note:** These figures were measured *before* MTP was added to this profile. MTP has
> since been enabled via `--speculative-config`. A fresh conc=8 baseline with MTP active
> is pending. The numbers below reflect the pre-MTP FP8 baseline.

| Prompt | serial | conc=2 | conc=4 | conc=8 | conc=16 |
|--------|--------|--------|--------|--------|---------|
| short-64    | 38 | 56  | 90  | **208** | 347 |
| medium-256  | 43 | 77  | 145 | **261** | 481 |
| long-512    | 47 | 82  | 155 | **274** | 507 |
| xlarge-2048 | 43 | 81  | 155 | **335** | 651 |

Decode tok/s. p90 latency at conc=8: ~5 s (medium), ~12 s (long), ~49 s (xlarge).

**Comparison across configurations (medium-256, conc=8):**

| Config | decode tok/s |
|--------|-------------|
| vLLM 0.20.0 + MTP + thinking | 485 |
| vLLM 0.20.0 no-MTP no-thinking | 222 |
| vLLM 0.22.1 no-MTP no-thinking | **261** |
| AWQ Int4 no-MTP no-thinking | 250 |

The 0.20.0 thinking number is not directly comparable (thinking tokens inflate
measured throughput). The 0.22.1 and AWQ no-thinking numbers are clean comparisons.
The 261 figure is the pre-MTP baseline; a fresh conc=8 run with MTP enabled is pending.

---

### `qwen3.6-35b-128k-nomtp` — the deep-context profile

**Aliases:** `35b-nomtp`

Same FP8 checkpoint as `-code`, no speculative decoding, `--max-model-len 131072`, TP4 with
expert parallelism. Carries two load-bearing flags: `-e GPU_MAX_HW_QUEUES=1` and
`--attention-backend TRITON_ATTN`. Without MTP every decode step has `query_len=1`, which is
what keeps TRITON_ATTN's 3D split-KV path open — the only kernel on gfx1201 that parallelises
over context length.

**This is the fastest deep-context profile in the stack.** Measured 2026-10-19, both arms
fast-band, one variable, `--no-thinking`, gen 128, aggregate tok/s (per-stream in brackets):

| depth × streams | ROCM_ATTN (auto) | TRITON_ATTN (shipped) | ratio |
|---|---|---|---|
| 2,048 × 1 | 59.2 | 97.1 | 1.64× |
| 2,048 × 8 | 341.3 [44.1] | 469.5 [61.5] | 1.38× |
| 16,384 × 1 | 18.4 | 91.5 | 4.97× |
| 16,384 × 8 | 106.9 [15.6] | 300.7 [50.1] | 2.81× |
| 16,384 × 8 *prewarmed* | 131.9 [16.6] | **439.8** [55.4] | 3.33× |
| 65,536 × 1 | 4.6 | 76.3 | 16.6× |
| 65,536 × 4 | 16.1 [4.8] | 108.4 [45.9] | 6.73× |
| 65,536 × 4 *prewarmed* | 20.7 [5.2] | **231.1** [58.3] | 11.2× |
| 129,984 × 1 | 2.2 | **62.4** | 28.4× |

Decay across the whole window is **1.56×** (97.1 at 2K → 62.4 at 130K) where ROCM_ATTN decays
26.9×. At 130K on one stream it serves 62.4 tok/s against `qwen3.8-27b-think`'s 33.4 — the
expected direction for 3B active parameters against 27B dense, now measured. Prefill improves
too: TTFT at 65,536 × 4 falls 55.21 s → 23.77 s (2.32×), at 16,384 × 8 11.73 → 7.72 s.

Retrieval is gated, not assumed: `bench/needle_check.py`, 3 depths (16K/64K/130K) × 5 needle
positions, **15/15**. A split-KV kernel that mis-combines its softmax segments benchmarks
perfectly while silently losing context, so this gate runs on every attention change.

**What it costs at short prompts: nothing measurable.** An earlier version of this entry said
the profile was 19% slower than `-code`'s configuration at `medium-256` conc=8 (347.9 vs
431.1). That is withdrawn: both figures were single runs at `--requests 32`, and the request
count alone moves a conc=8 reading by +4% to +32% here. Re-measured as a matched pair (fresh
spawn per arm, 3 reps, `--requests 128`, `--serial-n 8`, `--attention-backend` the single
variable), TRITON_ATTN is **faster** at every level — serial 91.5 vs 88.1, conc=8 463.9 vs
446.7, conc=32 1208.6 vs 1180.2 — with non-overlapping spreads and verified KV-pool parity.

So route to this profile on depth, not away from it on burstiness. The caveat that survives is
about quoting: the depth grid above launched exactly `conc` streams once, so it is a no-arrival
best case, and gate 4 (the 3D predicate is evaluated per *batch*) means a co-batched prefill
chunk still drops deep decoders to the 2D grid — how much that costs at depth is unmeasured.
Keep `--max-num-seqs` at 32 — above the nearest CUDA-graph capture size the 3D path closes
with nothing in the log. Full write-up: `docs/rdna4-long-context.md`.

---

### `qwen3.6-35b-fast` — low-latency general use

**Aliases:** `qwen3.6-fast`, `qwen3.6-nothin`

**Use for:** Quick lookups, chat, summarisation, tasks where TTFT matters and
extended reasoning is unnecessary overhead.

**Key differences from code profile:**
- Thinking **OFF** by default via custom template `config/templates/qwen3.6-no-think.jinja`.
  The template inverts the default condition — thinking only activates if the client
  explicitly passes `chat_template_kwargs: {"enable_thinking": true}`.
- `--gpu-memory-utilization 0.97` — no MTP draft head; reclaims headroom for KV cache.
- No MTP — removes speculative decoding overhead. At conc=1 with short tasks, MTP
  verification cost slightly hurts throughput when draft hit rate is low.

---

### `qwen3.8-flash-next-vllm` — Flash-Next for concurrent agents

**Aliases:** `flash-next-vllm`

**Use for:** the same model as `qwen3.8-flash-next` (125B MoE, 6B active) when more than
one agent is running. llama-server layer-splits across GPUs, so only one GPU works at a
time and 4 streams drop to ~8.5 tok/s each; TP4 + expert-parallel keeps all four busy.

**Setup:**
- Checkpoint: `albucino/Qwen3.8-Flash-Next-W4A16-FP8PLE` (121 GB): AutoRound INT4 (W4A16)
  transformer, FP8 per-layer-embedding (PLE) table. Not a full-FP8 model.
- Image: `vllm-openai-rocm:v0.34.0` since 2026-11 (KV margin patch mounted; pool ~553K tokens).
  History: until then it ran **nightly** `nightly-8cbd5d03006c33185f402249ff2b448efd594986`
  (vLLM 0.31.1rc1.dev173), because `v0.31.0` rejects the compressed-tensors PLE table. The
  figures below are from that nightly unless marked v0.34.
- TP4 + `--enable-expert-parallel`, `VLLM_ROCM_USE_AITER=0` (Triton MoE path; no AITER
  path for `Qwen4Exp`). No EP crash with INT4 MoE, unlike the AWQ case in `config/CLAUDE.md`.
- The FP8 PLE table (47.7 GiB) is CPU-offloaded into pinned host RAM (~96 GB of host RAM is
  needed in total; workers measure 16-21 GiB of anonymous host memory each). It is pinned by
  the HIP pinned-host allocator (engine log `pinned=True`), not `mlock`, so the profile's
  `--ulimit memlock=-1:-1` is inert under rootless podman: the hard limit stays ~23.5 GiB
  (`ulimit -Hl` inside the container) with or without it, and speed and behaviour are identical
  without the flag (checked 2026-10-16). Kernel `VmLck` / `Mlocked` read 0 even though the table
  is pinned, so they cannot be used to judge pinning, and the cap is not what causes
  half-speed starts (`docs/flash-next-half-speed.md`).
- Checkpoint breakdown (116 GiB, 121 GB on disk): experts INT4 58.4 GiB, PLE FP8 47.7 GiB,
  attention BF16 5.6, embed 1.2, lm_head 1.2, vision 0.8.
- Per card (31.86 GiB): weights 18.79 GiB, CUDA graphs 0.72, KV 6.91, ~3 spare, ~124 GB peak
  across all four cards. Exclusive VRAM.
- Needs all four cards: TP3 fails (`248320 is not divisible by 3`, the vocab size) and TP2
  OOMs while loading weights (31.20 GiB allocated, 50 MiB free); see `docs/gpu-counts.md`.
- Server-side default `reasoning_effort=medium` (`--default-chat-template-kwargs`); requests
  can override. The template's own default (xhigh) runs away on this model (see 0.4.1 below).
- `--max-model-len 262144` (native). KV pool is ~535K tokens at 131K and ~551K at 262K.
- Cold start through the router: ~4.5 min first time (compile), ~2 min with warm cache.

**Results** (`--no-thinking`, decode tok/s, 4× R9700):

| Prompt | serial | conc=2 | conc=4 | conc=8 | conc=16 |
|--------|--------|--------|--------|--------|---------|
| medium-256 | 55 | 106 | 94 | 149 | **232** |
| xlarge-2048 | 23 | n/a | 89 | 201 | n/a |

(xlarge-2048 requests generate long outputs, so p90 latency is 70–90 s per request at every level.) An 88K-token
needle prompt prefills in ~27 s (~3.2K tok/s) and retrieves correctly. Tool calling
(`qwen3_coder` parser) and default thinking (terminates, ~100 tokens on a simple question) work.
Baselines: `bench/baselines/qwen3.8-flash-next-vllm-nightly-8cbd5d0-*.json`. For comparison
the GGUF profile does ~50 tok/s single-stream (with MTP) but only ~34 aggregate at 4 streams.

**`--gpu-memory-utilization` sweep** (2026-10-16, single run each, 262K context, serial decode
~57 tok/s at every value). Stress = 7 concurrent unique ~100K-token prompts (~690K tokens total):

| Utilization | KV pool (tokens) | Concurrency at 262K | Peak VRAM under stress | Stress result |
|-------------|------------------|---------------------|------------------------|---------------|
| **0.90 (shipped)** | 550,959 | 2.10x | ~32.0 / 34.2 GB | all 7 OK, 255 s |
| 0.93 | 627,926 (+14%) | 2.40x | 33.1 GB | all 7 OK, 255 s |
| 0.95 | 678,221 (+23%) | 2.59x | 33.76 GB (~0.45 GB headroom) | all 7 OK, 254 s |
| 0.97 | 729,278 (+32%) | 2.78x | ~34.0 GB (~0.2 GB headroom) | **stalled**: 3 of 7 timed out at 3600 s |

0.97 stalled with ~20% of the KV pool in use, no preemptions and no logged errors (probably
allocator thrash with almost no free VRAM; not proven). The extra pool only matters with several
100K+ contexts live at once, so 0.90 stays shipped; 0.93 is the safer step up and 0.95 works with
thin headroom. Do not go to 0.97 on this profile.

**Tuning findings (do not "fix" these back):**
- `--cudagraph-capture-sizes 1 2 4 8`, not the usual `1 2 4 8 16 32`. Larger captured sizes
  slow low-batch decode on this model (medium-256 serial / conc=8 / conc=16 decode tok/s:
  sizes ≤8 ≈ 52/148/209; ≤16 ≈ 37/122/231; ≤32 ≈ 27/128/227). Single-stream matters most
  for agents; batches above 8 run uncaptured and lose ~8% at conc=16.
- Context length (262144 native, was 131072) and `--max-num-seqs 32` have no measurable cost:
  the KV pool is ~535K tokens at 131K and ~551K at 262K, with the same speed.
- **MTP is not enabled.** The checkpoint ships an INT4 draft head (`runtime/mtp-int4-g32`);
  at 2 speculative tokens it accepts ~2.0 tokens/step (52% draft acceptance) but throughput
  was flat (serial 54.7 vs 53.2, conc=8 166 vs 162) and KV capacity fell by ~40% (the MTP-on pool was not re-measured against the ~535K baseline).

**0.4.1 measurements** (nightly-8cbd5d0, TP4+EP, 262144 context, 4× R9700):

| Metric | Result |
|--------|--------|
| Decode, serial / conc=8 / conc=16 / conc=32 (tok/s aggregate) | 55.5 / 204 / 251 / 460 (flagged spawn, 2026-10-19; see below) |
| Decode vs context depth, 1K to 258K | flat, 57 to 55 tok/s |
| Code tests, `reasoning_effort=medium` | 29-32/32 (two runs of 8 samples x 4 tasks: 29/32 with an explicit flag, 32/32 with the server-side default; sampling noise) |
| Code tests, template default (xhigh) | 4/32 at a 32K cap, 3/8 at 256K (runaway thinking) |

conc=8 was the unstable cell on this config, and `GPU_MAX_HW_QUEUES=1` raised it. Keep the
request counts apart when reading the evidence, because `--requests` alone moves this cell by up
to a third (`bench/CLAUDE.md`), and there are only six readings on the shipped config at
`--requests 128`.

**Unflagged, `n=128`:** 181.5 on one spawn, then 154.4, 140.1 and 140.5 on a second server in
that order — so the variation was not only spawn-to-spawn, that server drifted 10% down across
three consecutive sweeps, and the honest reading of the cell was 140-181 rather than a figure.
**Flagged, `n=128`:** 204.3 and 204.1 on two spawns; 204.1 is the published figure. Every
flagged reading is above every unflagged one, and the two flagged spawns agree to 0.1%, which
hints the flag steadies the cell as well as raising it — but two readings cannot establish that,
so treat it as something to re-check on the next spawn rather than a finding. Do not read a
difference between 204.3 and 204.1.

Lower-request-count readings exist and are not comparable with the above: 149, 157, 165 and 185
across earlier runs at `--requests 8-16` (including 157 in the same-config 262K A/B), and a
2026-10-18 matched pair at `n=16` reading 187.4 unflagged against 197.2 flagged. That pair is
internally valid — same count both sides — but its figures must not be mixed into the `n=128`
spans.

An earlier version of this section said conc=16 and conc=32 "reproduce across spawns to within
0.5%". **That was two spawns agreeing, and it does not hold.** Counting only `medium-256`
`n=128` cells on this profile's own config, the 2026-10-19 spawns give conc=16 **222.6 / 244.3 /
244.5 / 251.3** stock across four spawns against 249.9 / 250.6 flagged, and conc=32 **390.7 /
451.0 / 452.9 / 453.3** stock across four spawns against 459.6 / 465.9 flagged. So both are
~±7-13% cells and no two figures inside either should be read as a difference. Neither is a
flag gain: conc=16 lands inside the stock spread, and the flagged conc=32 readings clear the
stock maximum by only 1.4% and 2.8%. (An earlier version of this paragraph listed 359.1 and
441.5 in the conc=32 stock span; neither is a Flash-Next reading — they belong to other
profiles and were swept up by a numeric grep.) What *is* reproducible at those levels
is that they are insensitive to the state the server is in: the 22.6-tok/s-serial spawn below
still turned in 452.9 at conc=32, near the top of the stock range, so a slow draw costs ~60% on
one stream, ~9% at conc=16 and nothing measurable at conc=32.

**Open issue: an intermittent single-stream latency tail.** This profile's one-stream cells are
not reliably reproducible, and the failure is in the latency distribution rather than in the
rate. Five one-stream cells on one server on 2026-10-19:

| cell | n | decode tok/s | mean lat | p90 lat |
|---|---|---|---|---|
| serial | 32 | 55.48 | 2.82 s | 3.03 s |
| conc=1 | 128 | 55.38 | 2.81 s | 3.09 s |
| serial | 32 | 55.37 | 2.79 s | 3.06 s |
| conc=1 | 128 | **42.90** | 3.64 s | **5.72 s** |
| serial | 8 | **29.60** | 5.54 s | **10.21 s** |

The three clean cells agree to 0.2% and reproduce the 55.3 measured independently on an earlier
spawn, so 55.4 is the profile's single-stream rate. The other two are the same server minutes
later or earlier, with a tail that stretches rather than a mode that shifts. The episodes do not
trend — a clean n=32 cell ran immediately before the 42.90 one, and a normal conc=8 cell
immediately after it — and `scripts/llmband` classified the server fast throughout.

That last point was once read as "so this is not the decode band". **It no longer rules the band
in or out.** On 2026-10-19 this profile was observed changing state *mid-process*, in both
directions: a stock spawn that came up slow (23.0 tok/s single-stream) served two long loads and
a full sweep at that rate and then read 56.9 on the next probe, while two other stock spawns went
the other way, 57 → 29. A server that flips mid-life can read fast at an `llmband` probe and slow
in the bench cell minutes later, and a flip *inside* a cell produces exactly the stretched-tail
shape in the table above rather than a shifted mode. So the tail and the slow-state observations
are plausibly one phenomenon. **Cause not established**, and `mem_busy` — the discriminator that
separated the 27B's bands — has still never been sampled on a slow Flash-Next spawn, which is
the single most useful missing measurement here. It matters more than a benchmarking footnote
suggests: this is the interactive profile, and a request that takes 10 s instead of 2.8 s is
visible to whoever is waiting for it. Worth a dedicated investigation, with host memory state
(this profile pins ~48 GiB of host RAM) as one thing to rule in or out. The
0.4.1 serial/conc=16 numbers come from local runs, not a saved
baseline; `bench/baselines/qwen3.8-flash-next-vllm-*.json` holds the earlier 55 / 149 / 232. Unlike the dense 27B, Flash-Next does not slow down with context depth, which makes
the 262K window usable in practice. Medium effort is the server default because xhigh
thinks without converging on this model; medium solves the code tests in 2-4K tokens.

**Qwen3.8-27B decode vs context depth** (vLLM 0.26.0, TP4, MTP), for comparison with Flash-Next:

| Context | 1K | 32K | 66K | 132K | 207K | 258K |
|---------|----|-----|-----|------|------|------|
| decode tok/s | 83 | 19.5 | 11.2 | 6.0 | 3.8 | 3.3 |

The dense 27B loses most of its decode speed by 32K tokens, so for very long contexts
Flash-Next is the better fit. (In the 262K code-test runs the 27B converged within about 40K
tokens at xhigh, while Flash-Next at xhigh ran away.)

**Hard code tasks (2026-10):** at an 81,920-token cap Flash-Next scores 91% / 66% / 54% / 50% mean tests on
date_math / json_strict / mini_scheme / regex_engine, with no truncation; at a 32K cap three of those are 0%
(truncation, not quantisation). A 200K cap gives no further gain. Full write-up, including the 27B's
empty-reply early stops: `docs/hard-code-tasks.md`.

**Client settings for agent harnesses (measured 2026-11-20).** Three things a client config
(DeepSeek Harness / pi-ai, OpenCode, anything OpenAI-compatible) has to get right, each measured
against this profile through the router:

- **`reasoning_effort` accepts only `low`, `medium`, `xhigh` and `none`.** The checkpoint's
  `chat_template.jinja` checks the value against `('xhigh','medium','low')` and calls
  `raise_exception` otherwise, which vLLM returns as HTTP 400. `high`, `minimal`, `max` and
  `off` all returned 400. `none` is outside that list yet returned 200 with **0 reasoning
  tokens** — thinking genuinely off. That holds for the top-level `reasoning_effort` field only;
  `chat_template_kwargs: {"reasoning_effort": "none"}` reaches the template and returns 400. A client whose level names are passed through verbatim
  (pi-ai does this for unmapped levels) therefore needs an explicit map. The one used:

  | client level | API value | why |
  |---|---|---|
  | off, minimal | `none` | the only way to switch thinking off |
  | low | `low` | |
  | medium, high | `medium` | `high` is not accepted; medium is the server default |
  | xhigh, max | `xhigh` | opt-in only — xhigh runs away on this model (4/32 code-test passes vs 29-32/32) |

- **Output cap 81,920, not 128K.** vLLM enforces `prompt + max_tokens <= max_model_len`
  (262,144), so a 131,072 cap returns 400 on any prompt past 131K. 81,920 is also the cap the
  hard code tasks measured as truncating nothing (see below). It matters for compaction too: a
  harness that compacts at `floor(min(W*0.8, W-O-headroom))` compacts at 163,840 with O=81,920
  and 16,384 headroom, but at 114,688 with O=131,072 — below the old 131K window.

- **Image input is on as of 2026-11-20.** The checkpoint is multimodal
  (`Qwen4ExpForConditionalGeneration`: a Qwen3-VL vision tower, 27 blocks, BF16, all 333
  `visual.*` tensors present in shard 15), its chat template emits
  `<|vision_start|><|image_pad|><|vision_end|>` for image parts, and the nightly image
  implements the tower (`vllm/models/qwen4_exp/amd/model.py:819-876`). Until this date the
  profile carried `--language-model-only`, which swaps the tower for a `StageMissingLayer`
  (`:856-863`), skips the `visual.` weights at load (`:996`), and answers any image with
  `At most 0 image(s) may be provided in one prompt.` That flag landed in `3792a62` with no
  reason recorded. Clients can now declare image input for this profile (pi-ai / dsh:
  `input: [text, image]`); `gemma4-26b-q8` stays the vision profile for llama-server.
  **The text-only configuration is kept as its own profile, `qwen3.8-flash-next-vllm-text`**
  (alias `flash-next-vllm-text`, served name the same as the profile): identical argv with
  `--language-model-only` instead of the two image flags. Use it for pure-text fleets, where
  the cost below matters most; use `qwen3.8-flash-next-vllm` whenever a client may send an
  image. The two cannot be loaded together (exclusive VRAM), so a switch is a ~5-6 min respawn.
  Clients route by model name, so a client configured for one does not reach the other.

**Vision canary (run 2026-11-20).** One spawn with the shipped argv minus
`--language-model-only`, plus the two flags now in the profile; the shipped profile was
re-spawned straight after and benchmarked as the same-day reference.

- **Image size cap.** The processor's default `longest_edge` is 16,777,216 pixels; at patch 16
  and merge 2 a full-size image is pixels / 1024 = **16,384 tokens**, twice this profile's
  `--max-num-batched-tokens 8192`. In this image's transformers (5.19) `size.longest_edge` *is*
  the max-pixels cap (`min_pixels`/`max_pixels` are deprecated aliases), so
  `--mm-processor-kwargs '{"size": {"longest_edge": 4194304, "shortest_edge": 65536}}'` caps an
  image at 2048² px = **4,096 tokens**. Verified: a 4000×3000 PNG produced a 4,094-token prompt
  and was still read exactly. The startup log confirms the encoder budget ("budget of 8192
  tokens, profiled with 2 image items of the maximum feature size").
  `--limit-mm-per-prompt '{"image": 4, "video": 0}'` bounds a request; a fifth image returns
  400 `At most 4 image(s) may be provided in one prompt.`
- **KV pool: no cost.** 500,664 tokens with vision on; the shipped text-only profile re-spawned
  minutes later read 480,851, and the morning's spawn 485,423. The ~4% spawn-to-spawn spread is
  larger than anything the tower takes. (The documented ~551K from 2026-10-15 is still not
  reproduced by either arm; that gap predates this change.)
- **Quality gate: 7/7.** A card with `CODE: R9700-VX-4183`, a red circle (left), blue square
  (right) and green triangle (bottom): exact text and all three shapes with positions on every
  request — 1024×768 at `low` and `medium`, 4000×3000 through the cap, and four concurrent
  requests (~6 s each). Two images in one prompt: counted and compared correctly. The BF16
  tower in front of the W4A16 language model shows no visible damage on this test.
- **Text: tool calls fine; throughput -4.5% at conc=8, -11% at conc=16.**
  `medium-256`, `--no-thinking`, `--requests 128`, same day:

  | | conc=1 | conc=8 | conc=16 |
  |---|---|---|---|
  | shipped, text-only | 55.9 | 205.6 | 246.0 |
  | vision on | 53.7 | 196.3 | 218.3 |

  **Probably a real cost, cause not established.** Compare flagged spawns only — both arms
  carry `GPU_MAX_HW_QUEUES=1`, so the unflagged spread is the wrong reference. Flagged conc=8
  has read 204.1, 204.3 and 205.6 (under 1% wide) and 196.3 is below all three; flagged
  conc=16 has read 249.9, 250.6 and 246.0 and 218.3 is below all three. The one confound runs
  the other way: the shipped arm was benchmarked straight after spawn, unwarmed (serial 50.4
  vs conc=1 55.9), while the vision arm had been warmed by the image tests — and the cold
  server still won. One spawn pair; a second would confirm the size. At ~7 concurrent agent
  requests the price is ~4-5%.
- Do not use `--skip-mm-profiling`: it hides exactly the memory the KV pool figure prices.

**Not used from the checkpoint:** its `runtime/` directory is a CUDA/RTX 3090 overlay
(UVA expert offload, `humming` MoE backend); it does not apply to ROCm.

---

### `qwen4-35b-code` — Qwen4-35B-A3B, 1M context

**Aliases:** `qwen4`, `qwen4-35b`

**What it is:** the official `Qwen/Qwen4-35B-A3B-FP8` checkpoint (block FP8, 33 shards). It is a
Qwen4 MoE, the same architecture family as Flash-Next:

- 40 layers of gated-delta-net plus QSA;
- 256 experts, 8 routed and 1 shared, about 3B active;
- hidden size 2048;
- an FP8 PLE n-gram embedding table, kept in pinned host RAM;
- a 1-layer MTP head;
- a native window of 1,048,576 tokens.

Thinking is on by default. The profile takes image input, up to 8 images per prompt (see
**Vision** below).

**How it is served:**

- Image `vllm-openai-rocm:v0.34.0`, TP4 + `--enable-expert-parallel`, `VLLM_ROCM_USE_AITER=0`.
- v0.34.0 cannot load `qwen4_moe` on its own. The profile mounts a 16-file, Python-only backport
  of upstream vllm#71659 from `config/patches/vllm-v0.34.0-qwen4moe/`. It maps the model onto
  the image's existing `qwen4_exp` code (the Flash-Next code) and adds the `qwen4` tokenizer,
  renderer, reasoning parser and tool parser. Nothing compiled changes. The rules for it are in
  the root `CLAUDE.md`, and the full story is in `docs/qwen4-35b-bringup.md`.
- `scripts/llm-prestart` runs in front of podman, as on Flash-Next, because the PLE table is
  pinned in host RAM.
- No KV margin patch, no `--kv-cache-dtype`, no `PYTORCH_ALLOC_CONF`, and no server-side
  reasoning-effort default.
- `--max-num-batched-tokens 8192`, `--max-num-seqs 32`, `--gpu-memory-utilization 0.90`, and
  `--max-model-len -1`, which resolves to the full 1,048,576.

**Why MTP=1 and not the recipe's 3.** The model card's recipe sets
`num_speculative_tokens: 3`. On v0.34.0 that is slower at every concurrency level. 0.34 re-runs
the single MTP layer for every extra draft token, and warns that this "may result in lower
acceptance rate". Acceptance fell from 66.7% at MTP=1 to 35.1% at MTP=3 (65.4%, 30.7% and 9.3% by
position). One canary spawn per arm, `medium-256`, decode tok/s:

| Arm | serial | conc=8 | conc=16 | conc=32 |
|-----|--------|--------|---------|---------|
| MTP=1 (shipped) | 117.6 | 379.3 | 484.4 | 610.3 |
| MTP=3 (recipe) | 112.0 | 315.3 | 377.7 | 437.4 |
| no MTP | 86.5 | 339.4 | 465.5 | 637.9 |

No MTP is ahead only at conc=32, by 4%, which is inside one-spawn noise. MTP also costs about 16%
of the KV pool (1,363,148 tokens without it, 1,150,917 with it). **MTP=2 was measured live too** (side-port arm t7, one spawn, `medium-256` only). It ties MTP=1
serially and falls behind as the batch widens: serial 119.9, conc=8 365.6, conc=16 443.4, conc=32
509.8, against spawn B's 119.4 / 377.8 / 479.5 / 586.8 (-3%, -8%, -13%). Acceptance fell to 48.5%:
65.9% at position 0 and 31.1% at position 1. The KV pool shrank to 1,125,593 tokens. So MTP=1
stays. Files: `bench/results/qwen4-35b-canary-20261204/t7-mtp2/`.

**Thinking controls and sampling.**

- Effort levels are `xhigh`, `high`, `low` and `off`; the default is `high`. These are not the
  Qwen3.8 levels: `medium` and `max` return HTTP 400.
- To turn thinking off, send `chat_template_kwargs: {"enable_thinking": false}` or
  `{"reasoning_effort": "off"}`. The top-level `reasoning_effort` request field is checked
  against vLLM's generic list, which spells off as `"none"`; `"off"` there is a 400.
- `concurrent_bench.py --no-thinking` already sends `enable_thinking: false`.
- Reasoning arrives in `reasoning` and the answer in `content`, as on the other 0.34 profiles.
- Tool calls use `--tool-call-parser qwen4`.
- The model card's sampling recommendations, which the server does not enforce (clients
  should send them):
  - thinking: temperature 1.0, top_p 0.95, top_k 20, min_p 0, presence_penalty 0,
    repetition_penalty 1.0;
  - non-thinking: temperature 0.7, top_p 0.80, top_k 20, min_p 0, presence_penalty 1.5,
    repetition_penalty 1.0.
- The card also says `preserve_thinking` is on by default.

**Memory:**

| | Measured |
|---|---|
| VRAM per GPU | 26,899-26,987 MB (spawn A, out of 32 GB) |
| Model weights per GPU | 10.74 GiB (canary) |
| KV pool | Text-only: **1,150,917 tokens**, 1.10x concurrency at the full 1,048,576 window (canary t3 and live spawn A; live spawn B read 1,152,061). As shipped, with the vision tower loaded and the 8-image limit: **1,140,626** (one spawn) |
| Context | 1,048,576 (auto-fit picks the native window) |
| Pinned host RAM | about 42 GiB (`Shmem` 44,726,336 kB on live spawn A, 44,730,896 kB on spawn B) |
| Host RAM to plan for | ~96 GB. `llm-prestart` wants 80 GiB free at launch |

The profile needs all four GPUs and exclusive VRAM. `metadata.requires` is `gpus: [4]`; TP2 was
not tried.

**Measured on the shipped profile** (live, through the router):

Two live spawns, both through llama-swap. Spawn A was a cold compile into the repo's
`.vllm-cache/` and took 164 s to swap. Spawn B was warm and took 114 s.

- **Routing:** `qwen4-35b-code`, `qwen4` and `qwen4-35b` all answer (spawn A).
- **Correctness** (spawn A): the effort levels, the tool call and streaming behave as listed above.
  `/tokenize` on the backend port returns the README's 36 token IDs exactly.
- **Needle** (`bench/needle_check.py --no-thinking`, spawn A, MTP=1): **10/10.** That is 131,072
  and 258,000 x 3 positions, 524,288 x 3, and 1,040,000 (1,037,456 actual) x 1. This is the
  shipped MTP=1 argv; the canary had only checked MTP=1's neighbours that deep.
- **Band:** `scripts/llmband --calibrate` on spawn A gave 75.27 steps/s, 1.741 accepted/step and
  mem_busy 27%. **That baseline came from a spawn that was only believed to be fast:** nothing on
  this model has been seen in a slow band to compare against. Spawn B classified **fast** against
  it, before the sweep (75.43 steps/s, mem_busy 28%) and after it (75.35, 28%). The `amd-smi`
  umc sampler over spawn B's sweep and depth run read a 22.0% mean (median 24%) while gfx_activity
  was at or above 90%. The baseline lives in `config/band-baselines.json`, which is gitignored, so
  every machine has to calibrate its own.
- **`medium-256`** (spawn B, `--no-thinking --requests 128 --serial-n 8`, decode tok/s):

  | serial | c1 | c2 | c4 | c8 | c16 | c32 |
  |--------|----|----|----|----|-----|-----|
  | 119.4 | 118.5 | 189.6 | 264.1 | 377.8 | 479.5 | 586.8 |

  Within 2% of canary t3 at every level up to conc=16; conc=32 is 3.9% lower (610.3). MTP
  acceptance over spawn B's whole session was 66.5% (67,768 of 101,896 draft tokens). Baseline:
  `bench/baselines/qwen4-35b-code-v0.34.0-peak-nothink-20261204.json`.
- **Depth** (spawn B, `depth_bench.py --prewarm --no-thinking`, 128-token generations, decode
  tok/s):

  | Depth | 2K | 16K | 64K | 130K | 258K | 519K |
  |-------|----|-----|-----|------|------|------|
  | 1 stream | 125.2 | 129.1 | 131.2 | 119.8 | 127.3 | 123.0 |

  16K x 8: **315.1** aggregate (57.3 per stream, TTFT 1.06 s). 64K x 4: **212.0** aggregate (70.8
  per stream, TTFT 0.77 s). The 130K cell is the low one, and it is also the cell with the lowest
  MTP acceptance (1.65 accepted/step against 1.72-1.81 elsewhere). Canary t3 read 131.8 there.
  Each cell is one prompt and one 128-token generation, so the decode rate moves with how well
  that one prompt drafts. Read the curve as flat. Files:
  `bench/baselines/depth/qwen4-35b-code-v0.34.0-depth-{c1,c8,c4}-prewarm-20261204.json`.
- **Code tests** (spawn A, `run_codetests.py --modes think,nothink --samples 2 --top-k 20
  --max-tokens 81920`, harness default temperature 0.6 and top_p 0.95, think mode at the
  template default `high`):

  | | think, full passes | think, mean tests | nothink, full passes | nothink, mean tests |
  |---|---|---|---|---|
  | 7 easier tasks | **14/14** | 100% | 9/14 | 50-100% |
  | `date_math` | 0/2 | 78.6% | 0/2 | 7.1% |
  | `json_strict` | 0/2 | 14.3% | 0/2 | 14.3% |
  | `mini_scheme` | 0/2 | 10.7% | 0/2 | 0.0% |
  | `regex_engine` | 0/2 (2 truncated) | 0.0% | 0/2 (1 truncated) | 3.8% |

  The seven easier tasks are `cron_next`, `expr_eval`, `log_stats`, `retry_decorator`,
  `shopping_cart`, `todo_repo` and `ttl_cache`.
  - **3 of 44 samples hit the 81,920 cap.** All three are `regex_engine`. Both think samples were
    still reasoning at the cap and never reached content. The nothink one wrote its deliberation
    into `content`, ending "OK, let me use 10^7 as the threshold. FINAL ANSW".
  - **No repetition loops.** No repeated 200-character shingle and no runaway line in any of the
    three. The long samples are long deliberation, not a repeating trap.
  - At the canary's 24K cap, 10 of 22 think samples truncated. At 81,920 no think sample outside
    `regex_engine` did; `mini_scheme` think used 68K tokens on average.
  - **On the hard set it trails Flash-Next.** At the same cap Flash-Next read
    91.1 / 66.1 / 53.6 / 50.0% on `date_math` / `json_strict` / `mini_scheme` / `regex_engine`
    (4 samples, `medium` effort, `docs/hard-code-tasks.md`). Here it is 78.6 / 14.3 / 10.7 / 0.0%
    on 2 samples. With samples this small, treat it as a direction, not a margin.
  - Nothink mode fails easy tasks too: `expr_eval/nothink-s1` ended its turn 270 tokens in, with
    the code fence closed, and scored 0/18. Use thinking for code.
  - Results: `bench/results/qwen4-35b-code-live-20261204/A/codetests-summary.md`.

**Against the two neighbours** (v0.34.0 rows, one spawn each):

| | serial | conc=8 | conc=16 | conc=32 | 1 stream at 130K | 16K x 8 | 64K x 4 |
|---|---|---|---|---|---|---|---|
| `qwen4-35b-code` (live spawn B) | 119.4 | 377.8 | 479.5 | 586.8 | 119.8 | 315.1 | 212.0 |
| `qwen3.6-35b-code` | 150.2 | 671.4 | 986.9 | 1562.9 | 140.4 | 608.7 | 297.7 |
| `qwen3.8-flash-next-vllm` | 60.8 | 244.9 | 242.8 | 461.6 | 61.7 | 169.9 | 144.5 |

Every `qwen4-35b-code` figure in this section (throughput, depth, needle, code tasks) was measured
text-only, with `--language-model-only`, before image input was switched on. Throughput with the
vision tower loaded was never measured.

Against Flash-Next it is 1.96x serial, 1.54x at conc=8, 1.97x at conc=16, 1.27x at conc=32 and
1.94x at 130K. The window is 4x longer (1M against 262K), the weights are FP8 against W4A16, and
the host-RAM footprint is a little smaller. Against `qwen3.6-35b-code` it gets the 1M window and
a flat depth curve. The 35B-code is capped at 131K and its own rate falls from 167 at 2K to 140
at 130K.

**Why it batches so much worse than `qwen3.6-35b-code`: partly answered.** Both models have about
3B active parameters. Even so, `qwen3.6-35b-code` pulls away as concurrency rises: 79% of its rate serial, 56% at conc=8, 49% at conc=16 and 38% at conc=32 (live spawn B against the 35B-code's v0.34.0 row, one spawn each). One
profiled spawn points at a single kernel. The AMD QSA indexer's scorer grows from 1.08 to 30.2 ms per
step between 1 and 32 streams, about 54% of the growth in kernel time. The likely reason is that its
grid is sized by `max_model_len` and not by depth; that is inferred from the code. The arms that would
confirm it were cut by a host crash. Full write-up: `docs/qwen4-35b-scaling.md`.

Other candidates, none tested by changing them:

- the default (MI300X) MoE tile config on 256 experts. The startup log says
  `Using default MoE config ... E=64,N=512,...` for both models, but this one routes over 4x as
  many experts;
- `--max-num-seqs 32` and `--max-num-batched-tokens 8192`;
- the QSA and gated-delta-net layer mix, against the 35B's attention.

If you tune one, tune it under real inference load. The dense-FP8 tile sweep in the root
`CLAUDE.md` is the warning about doing it in isolation.

**Vision:** image input is on since 2026-12-06, through `--limit-mm-per-prompt '{"image": 8, "video": 0}'`.

- 8 images per prompt is the limit. llmproxy's image trim handles requests over it: it drops the
  oldest images in batches (`docs/workarounds.md`). An 11-image conversation was answered this way
  on 2026-12-25, with 7 images kept.
- Verified live with a test image through the router. Before that, canary arm t6 (limit 4) read a
  synthetic image correctly in both thinking modes: shapes, colours and left/right placement.
- KV pool: 1,140,626 tokens as shipped (vision tower loaded, 8-image limit) against 1,174,359
  text-only, one spawn each. The 4-image canary read 1,137,196. The two text-only
  spawns of 2026-12-04 read 1,150,917 and 1,152,061.
- Throughput with the vision tower loaded was never measured.
- There is no per-image token cap. One has not been tried on Qwen4.
- To go back to text only, replace the flag with `--language-model-only`.

**Known oddities:**

- With an image and `enable_thinking: false`, the canary's one probe wrote a
  "Thinking Process: ..." preamble into `content` with 0 reasoning tokens. Text-only output has
  been clean. n=1, vision only. The profile now takes images, so this can show up in normal use.
- With thinking off, the model sometimes deliberates in `content` (seen on
  `regex_engine/nothink-s0`, which wrote 81,920 tokens of reasoning-style prose there). It can
  also stop very early with valid-looking code: `expr_eval/nothink-s1` stopped at 270 tokens.
  Both are model behaviour under `enable_thinking: false`, not a parser fault: the think-mode
  split was clean on every sample.
- The router does not proxy `/tokenize`; it returns 404 there. The token-ID check has to go to
  the backend port.
- The startup log names no attention backend for the QSA layers. The lines it does print are
  `Using Triton/FLA GDN prefill kernel` and `GDN spec decode kernel: cuda`. The attention block
  size is set to 576 tokens to match the mamba page size.

---

### `glimmer-1.5-30b` — Muse Glimmer 1.5, dense 30B with a DFlash drafter

**Aliases:** `glimmer`, `muse-glimmer`

**Status:** new on 2026-12-25, with smoke checks and three retrieval runs behind it. The figures below come from direct container
launches with the same vLLM flags. The profile was then loaded through llama-swap once and answered there; the
bring-up doc has that run and the list of what is still owed.

`meta-models/Muse-Glimmer-1.5-30B` in BF16 (56 GiB) with the
`meta-models/Muse-Glimmer-1.5-30B-assistant` drafter (5.2 GiB). Dense, 52 layers: 39 sliding-window
(2,048 tokens) and 13 full-attention. TP4, `--gpu-memory-utilization 0.90`, `--max-num-seqs 32`.

It is the only profile on v0.36.0, with upstream vllm#75696 mounted over the image
(`config/patches/vllm-v0.36.0-glimmer15/`).

| | conc=1 | conc=4 | conc=8 | conc=16 | conc=32 |
|---|---|---|---|---|---|
| Total tok/s, as shipped | 93 | 236 | 387 | 646 | 904 |

1,024-token outputs, `reasoning_effort: low`, one run per cell, ad-hoc script. **Not comparable with
the `medium-256` tables in this file.**

- **Drafter schedule:** 15 draft tokens with 1-3 requests running, 7 with 4-9, 3 with 10-32. A fixed
  15 gave 461 tok/s at conc=32 against 904.
- **Context:** auto-fits to 992,000 tokens, and one request that long fills the 992,119-token KV
  pool. Without the drafter it is the full 1,048,576 with a 1,738,894-token pool, at ~35-38 tok/s on
  a single stream.
- **Retrieval:** a needle test passed at 28,402, 175,649 and 704,652 prompt tokens (7.5, 51.7 and
  344.5 s), one run each at low effort. Nothing deeper was tried.
- **VRAM:** about 27.2 GB per card with the model loaded. Hotspots read 52-61 °C during the tests.
- **Startup:** healthy in ~135 s.
- **Thinking:** the model default is `xhigh`; levels are `low`, `medium`, `high` and `xhigh`.
- **Sampling:** the model recommends temperature 1.0, top_p 0.95, top_k 64.
- **Images:** 8 per prompt, video off. One solid-colour test image was identified correctly. Vision
  throughput was not measured.
- **Not tested:** code quality, the repo benchmark suite, retrieval beyond 704,652 tokens, many-hour
  runs. The full list is in `docs/glimmer-1.5-bringup.md`.

---

### `qwen3.6-27b-code` — dense 27B with MTP

**Aliases:** `27b-code`, `qwen3.6-27b`

**Use for:** A second dense-27B MTP profile alongside `qwen3.8-27b-code`, kept for the
checkpoint difference rather than for speed. Restored to the config on 2026-10-19 after
having been archived.

Official `Qwen/Qwen3.6-27B-FP8`. MTP (`num_speculative_tokens: 2`), 131,072 token context,
`--max-num-seqs 32`, `--max-num-batched-tokens 16384`, `GPU_MAX_HW_QUEUES=1`,
`--gpu-memory-utilization 0.95`. TP4 or TP2 only — TP1 OOMs loading weights and TP3 fails on
16 linear-attention key heads not dividing by 3.

**`--max-num-batched-tokens 16384` is load-bearing.** Without it the MTP drafter OOMs during
startup profiling on this checkpoint. It is plain memory exhaustion, not fragmentation.

**Benchmark (vLLM 0.26.0, no-thinking, MTP, `medium-256`, 2026-10-19, `--requests 128`):**

| | conc=1 | conc=8 | conc=16 | conc=32 |
|--|--------|--------|---------|---------|
| decode tok/s | 67.7 | 347.3 | 584.6 | **869.5** |
| p90 latency s | 2.94 | 4.17 | 4.99 | 6.72 |

Baseline: `bench/baselines/qwen3.6-27b-code-v0.26.0-peak-nothink-matched-20261019.json`,
a fresh spawn classified **fast** by `scripts/llmband` before it was benchmarked. The earlier
`-peak-nothink-20261019.json` reading of the same profile sits within 1-3% of every cell here,
which is this harness's same-server spread.

**It is not faster than `qwen3.8-27b-code`** — equal at shallow prompts, a few percent behind
at depth. On the `medium-256` sweep the two are indistinguishable — 0.9% to 3.2% apart depending
on the level (67.7/347.3/584.6/869.5 against 66.0/350.4/569.4/842.7) — and with one
run per arm that is no basis for calling either one ahead. At depth the 3.8 profile is slightly ahead rather
than equal — the prewarmed decode rows, which are the comparable ones, read 168.0 against 178.8
tok/s at 16,384 x 8 (-6%) and 37.0 against 40.6 at 65,536 x 4 (-9%), with the cold rows 2-3%
apart. Nothing in that spread is a reason to pick one over the other; the 2026-10-05 comparison
found Qwen3.8 weaker on `expr_eval`
(`bench/benchmark-qwen3.8-vs-3.6-27b-2026-10-05.md`), and that difference is larger than
anything in these tables.

**Depth behaviour is the dense-27B profile's weakness**, the same as `qwen3.8-27b-code`'s:
34.7 tok/s serial at 16K, 12.0 at 64K, and a cold 16,384 x 32 cell that completed only 29 of
32 requests behind a ~17-minute prefill queue. For deep prompts use `qwen3.8-27b-think`, whose
`--attention-backend TRITON_ATTN` holds 45.0 tok/s serial at 16K and 39.0 at 64K.

Steady-state distribution at 2,048 x 32 (one-second sampling of
`vllm:generation_tokens_total`): run average 642.3 tok/s, p10 873.9, median 1007.9, p90 1075.9,
peak 1104.9 — the median is 1.57x the run average, because the run average also pays for
the ramp, where the slow seconds are.
Every measured cell for this profile, prefill and decode together, is in
`docs/benchmark-results-full.md`.

---

## Archived profiles (removed from `config/models.yaml`)

The profiles below are no longer shipped in the config. They are documented here because
their benchmark data is still referenced elsewhere, and they can be restored from git history
(`git log -- config/models.yaml`). From the 32K/64K/128K group only `qwen3.6-35b-128k-nomtp`
is still in the config.

### `qwen3.6-35b-512k` — deep context / large codebase

**Aliases:** `qwen3.6-512k`, `qwen3.6-long`

**Use for:** Ingesting entire repositories, long document QA, tasks that exceed
the native 262K context window.

**Context extension — YaRN RoPE scaling:**

```
--hf-overrides '{"text_config": {"rope_scaling": {
    "type": "yarn",
    "factor": 2.0,
    "original_max_position_embeddings": 262144
}}}'
```

Tested: needle-in-a-haystack retrieval at 420,000 tokens — correct output confirmed.

**Architecture note — why Qwen3.6 handles long context well:**

Qwen3.6 is a hybrid attention MoE: only 10 of 40 attention layers use full (quadratic)
attention; the remaining 30 use linear attention (O(n)). KV cache is needed for 25%
of layers only, making 512K context practical where it would OOM on a dense model.

**Concurrency limit:** 16. At 512K context, one sequence consumes most available KV cache.

---

### `qwen3.6-35b-32k` / `-64k` / `-128k` / `-128k-nomtp` — context-bounded variants

Clones of the code profile with `--max-model-len` bounded to 32K/64K/128K: a smaller
KV pool means faster warmup and more sequence headroom for tool-call/MCP sessions
that never approach 256K. The `-32k`/`-64k`/`-128k` variants keep MTP.

**`qwen3.6-35b-128k-nomtp` is NOT archived** — it is live in `config/models.yaml` and has its
own section above, which is the one to read. It is mentioned here only because this heading
covers the family it was cloned from. The table below is a vLLM **0.24.0** measurement from
2026-07-07 and is superseded: the profile has since gained `GPU_MAX_HW_QUEUES=1` and
`TRITON_ATTN`, which together take it from ~59 to 97.1 tok/s at 2K and from unusable to 62.4 at
130K. Kept for the MTP-vs-no-MTP comparison only, which is what it was run for:

| Profile | conc 1 tok/s | conc 8 tok/s | ITL p50 @ conc 8 |
|---|---|---|---|
| `-128k` (MTP) | **68.98** | 312.42 | 49.5 ms |
| `-128k-nomtp` | ~59 | **329.70** | **19.0 ms** |

Rule of thumb: **MTP for single-user interactive sessions; no-MTP for parallel agent
fleets** (conc ≥ 8). Switching between the two invalidates the vLLM compile-cache match —
budget ~16 min for the first swap in each direction. Full data: docs/upgrade-plan-2026-07.md.

---

### `qwen3.6-35b-awq` — AWQ Int4 quantisation

**Aliases:** `qwen3.6-awq`, `qwen3.6-q4`

**Use for:** Memory-constrained deployments; benchmarking quantisation quality/throughput
tradeoff vs FP8; loading alongside another model.

**Key settings:**
- `--quantization awq` — AWQ 4-bit weight quantisation.
- No `--enable-expert-parallel` — AWQ's MoE layers use a Triton WNA16 fallback kernel
  that is incompatible with expert parallelism (causes `IndexError: index out of bounds`).
- VRAM: ~20 GB (15 GB less than FP8) — leaves ~108 GB for KV cache and other models.

**Benchmark (vLLM 0.20.0, no-thinking, no-MTP, 2026-05-08):**

| Metric | medium-256 |
|--------|-----------|
| serial | 92 tok/s |
| conc=8 | 250 tok/s |

AWQ serial is faster than FP8 serial (92 vs 69 no-MTP) due to smaller model footprint.
At conc=8 it's slightly below FP8+MTP (250 vs 261) because FP8 benefits more from
batched execution.

**v0.26.0 note:** this profile combines two things CLAUDE.md flags as fragile — AWQ's
Triton WNA16 MoE fallback kernel (crashes under `--enable-expert-parallel`, not used
here) — so it was tested directly rather than assumed safe. `llmctl swap qwen3.6-35b-awq`
loaded cleanly in 3m21s on v0.26.0 (`Initial profiling/warmup run took 37.17s` — AWQ has
no FP8 KV calibration step, so it's faster than the FP8 profiles), served a live
completion correctly, no `IndexError`. Light no-thinking recheck:
serial 80.2 tok/s, conc=8 272.0 tok/s (`bench/baselines/qwen3.6-35b-awq-v0.26.0-nothink.json`).
Mixed against the 0.20.0 baseline above: conc=8 is above (272.0 vs 250, +8.8%), but serial
is below (80.2 vs 92, −12.8%). This is **not** a matched-version regression check like the
other Phase 6 tables — it spans six vLLM versions (0.20.0 → 0.26.0) with unrelated changes
in between, so the delta can't be attributed to this bump specifically. What this test does
establish is the thing it was run for: the crash risk (AWQ + expert-parallel WNA16 fallback)
does not reproduce on v0.26.0, and absolute throughput is still in a usable range.

---

### `qwen3.6-27b-fp8` — dense 27B model

**Aliases:** `qwen3.6-27b`, `qwen3.6-dense`

**Use for:** Tasks requiring the highest code quality; Qwen3.6-27B scores higher on
SWE-bench (77.2) than the 35B-A3B MoE (73.4) despite having a smaller total parameter
count — because all 27B parameters are active on every forward pass.

**Architecture note:**

Unlike the 35B-A3B (3B active parameters per token), the 27B model activates all 27B
parameters per forward pass. This makes it slower but more accurate:

| | 35B-A3B MoE | 27B dense |
|---|---|---|
| Total params | 35B | 27B |
| Active params/token | 3B | 27B |
| SWE-bench | 73.4 | **77.2** |
| serial decode | 43 tok/s | 23 tok/s |
| conc=8 decode | 261 tok/s | 153 tok/s |
| VRAM (FP8) | ~35 GB | ~29 GB |

**Benchmark (vLLM 0.22.1, medium-256, 2026-05-09):**

| | serial | conc=4 | conc=8 |
|---|---|---|---|
| decode tok/s | 23 | 125 | **153** |

No MTP. For the MTP-enabled variant with higher throughput see
`qwen3.6-27b-code` under Profiles above — it is in the config, this one is not.
The ~2.5x gain at conc=8 between these two rows (153 -> 351 on the newer run) is
primarily MTP; the profiles also differ in context length and KV dtype.

---

### `qwen3.6-27b-code-f16` — dense 27B BF16 (full precision)

**Aliases:** `27b-f16`, `27b-bf16`

**Use for:** Highest-quality code generation where quantisation fidelity matters; comparing
BF16 vs FP8 output quality on the 27B dense model.

**Key differences from `qwen3.6-27b-code` (FP8):**
- Full BF16 weights — zero W8A8 quantisation error in dense attention/FFN layers.
- Higher VRAM footprint: ~54 GB weights vs ~29 GB for FP8; leaves ~74 GB for KV cache.
- MTP enabled (`--speculative-config '{"method": "mtp", "num_speculative_tokens": 2}'`).
- 131,072 token context (BF16 KV, same as FP8 code profile).
- Decode throughput approximately half of FP8 (reads 2× weight bytes per step).

**Benchmark:** not benchmarked. Expected serial ~30–35 tok/s (half the FP8 rate).

---

### `qwen3.6-27b-q4km` — dense 27B Q4_K_M GGUF

**Aliases:** `qwen3.6-27b-gguf`, `qwen3.6-27b-q4`

**Use for:** Code tasks where VRAM is at a premium; comparing quantisation quality
(FP8 vs Q4) on the dense 27B model.

**Backend:** llama-server (Vulkan). ~17 GB across 4 GPUs.

**Benchmark (llama-server, medium-256, 2026-05-09):**

| | serial | conc=4 | conc=8 |
|---|---|---|---|
| decode tok/s | 22 | 45 | **41** |

Note: throughput drops at conc=8 vs conc=4 — llama-server's Vulkan threading
model saturates around 4–6 parallel sessions for a 27B dense model.
For concurrent workloads, prefer `qwen3.6-27b-fp8`.

---

### `qwen3.6-35b-q4ks` — 35B MoE GGUF

**Aliases:** `qwen3.6-gguf`

**Use for:** Serial interactive sessions where VRAM is already occupied; GPU-free
CPU inference is not needed but VRAM headroom matters.

**Backend:** llama-server (Vulkan). UD-Q4_K_S (unsloth quant). ~20 GB.

**When to prefer over vLLM profiles:**
- Conc=1: comparable serial throughput, fast cold start (~5 s vs ~2 min)
- Memory-constrained: frees ~15 GB vs FP8

**When to prefer vLLM:**
- Concurrency ≥ 2: FP8 PagedAttention scales; llama-server plateaus at ~10 parallel sessions

---

### `qwen3-coder-30b-fp8` — legacy code model

**Aliases:** `qwen3-coder`, `coder`

**Use for:** Retained as a benchmark reference. Qwen3.6 outperforms it on both
quality and concurrency throughput.

**Benchmark (vLLM 0.22.1, medium-256, 2026-05-07):**

| | serial | conc=8 |
|---|---|---|
| decode tok/s | 39 | **158** |

---

### `qwen3.5-122b-a10b-q4` and `qwen3.5-122b-a10b-q6`

**Aliases:** `qwen3.5-122b`, `122b` / `qwen3.5-122b-q6`, `122b-q6`

**Use for:** Heavyweight single queries requiring maximum reasoning depth.
Not suitable for concurrent serving — KV cache fills all 4 GPUs.

**Backend:** llama-server Vulkan. Split GGUF across 4 GPUs via `--tensor-split 1,1,1,1`.

| Variant | Quantisation | VRAM | ctx-size | concurrencyLimit |
|---|---|---|---|---|
| q4 | Q4_K_M | ~73 GB | 32768 | 8 |
| q6 | Q6_K   | ~98 GB | 16384 | 6 |

Cold start: ~90–180 s (first disk read of 73–98 GB over NVMe).

---

## Gemma 4

Google's Gemma 4 is a vision-capable MoE model family. Gemma 4 26B-A4B has 26B total
parameters but only 4B active per forward pass (top-8 routing across small 704-dim experts),
giving MoE-class throughput at a fraction of the VRAM of a dense model. It supports
multimodal input (image + text) via a bundled SigLIP-400M vision encoder. Thinking/reasoning
mode is active by default in the IT variant.

Four profiles are configured. As of 2026-06-13, only `gemma4-26b-q8` has model files on
disk and has been benchmarked. The other three require model downloads before use.

---

### `gemma4-26b-q8` — Gemma 4 26B Q8 GGUF (primary, on disk)

**Aliases:** `gemma4`, `gemma4-26b`, `gemma4-moe`, `gemma4-vision`

**Backend:** llama-server (Vulkan). GGUF Q8_0.
**Model path:** `/mnt/models/llm/lmstudio-community/gemma-4-26B-A4B-it-GGUF/`
**VRAM:** ~28 GB across 4 GPUs (~7 GB each) at Q8_0.

**Use for:** General reasoning, instruction following, vision tasks (image QA, OCR,
diagram analysis). Strong all-round alternative to Qwen3.6 for non-code tasks where
vision input is needed. Thinking mode active by default — token counts include `<think>`
blocks; use `--no-thinking` in bench to measure decode throughput cleanly.

**Special capabilities:**
- **Vision:** Accepts image URLs or base64 via the standard OpenAI multimodal format
  (`content: [{type: "image_url", ...}]`). The llama-server image must be built with
  vision support enabled (`--mmproj` flag in the profile).
- **Thinking/reasoning mode:** The IT model activates extended reasoning by default.
  This inflates measured token counts relative to models with thinking off. Benchmark
  numbers below reflect thinking active (not suppressed).
- **MoE efficiency:** 4B active params per token. At Q8_0, decode throughput scales
  well with concurrency — long-512 throughput nearly doubles from conc=1 to conc=16,
  consistent with effective request batching on longer contexts.

**Key config notes:**
- `--tool-call-parser gemma4` — Gemma 4 uses a non-JSON wire format
  (`<|tool_call>call:func_name{...}<tool_call|>`). The dedicated `gemma4` parser is
  required; `pythonic` or `json` parsers do not handle this format.
- `--reasoning-parser` intentionally omitted for the llama-server GGUF profile. The
  vLLM profile (`gemma4-26b-a4b`) would need it, but there is a confirmed upstream bug
  (vLLM #39130): adding `--reasoning-parser gemma4` while `enable_thinking=false`
  silently disables structured output (xgrammar) for all requests.
- `--enable-expert-parallel` omitted — not validated for Gemma 4's expert architecture
  (704-dim experts, top-8 routing); tested only for DeepSeek-V3 and Qwen3 MoE.

**Benchmark — thinking active (2026-06-13):**

| Prompt | conc=1 | conc=4 | conc=8 | conc=16 |
|--------|--------|--------|--------|---------|
| short-64    |  56.8 |  90.6 | **127.5** | 129.7 |
| medium-256  |  65.5 | 117.2 | **153.9** | 135.8 |
| long-512    |  66.8 | 119.0 | **155.5** | 129.7 |
| xlarge-2048 |  67.3 | 114.8 | **150.6** | 125.0 |

Decode tok/s. Baseline saved: `bench/baselines/gemma4-26b-q8-20260613.json`.
Peak VRAM: 32.1 GB (single GPU, tensor-split across 4 × R9700).
Sweet spot: conc=8 across all prompt sizes. conc=16 shows a slight dip (llama-server
queue saturation at `--parallel 16`). Decode rate is remarkably stable across prompt
sizes at the same concurrency — characteristic of the MoE architecture where only 4B
parameters are active per token regardless of prompt length.

**Benchmark — no-thinking (2026-06-18):**

| Prompt | conc=1 | conc=4 | conc=8 | conc=16 |
|--------|--------|--------|--------|---------|
| short-64    |  51.6 |  68.4 |   85.0 | **112.6** |
| medium-256  |  63.5 |  99.1 | **126.8** | 127.5 |
| long-512    |  66.5 | 107.6 | **129.5** | 119.9 |
| xlarge-2048 |  67.4 |  62.2 |   70.2 | **119.0** |

Decode tok/s. Baseline saved: `bench/baselines/gemma4-26b-q8-nothink-20260618.json`.
Thinking suppression confirmed: `chat_template_kwargs: {enable_thinking: false}` works
correctly — direct answers, no thinking tokens in content. Numbers appear ~10–18% lower
than the thinking-on baseline at conc=4–8; this is a measurement artifact: thinking tokens
inflate the completion token count in the thinking-on run, making its measured tok/s
artificially higher. Both baseline sets are kept; see `bench/CLAUDE.md` for the
dual-baseline convention.

---

### `gemma4-12b-q4` — Gemma 4 12B Q4 GGUF

**Aliases:** `gemma4-12b`, `gemma4-small`, `gemma4-fast`

**Backend:** llama-server (Vulkan). GGUF Q4_K_M.
**Model path:** `/mnt/models/llm/lmstudio-community/gemma-4-12B-it-GGUF/`
**VRAM:** ~13.4 GB across 4 GPUs (~3.4 GB each) — lowest footprint in the stack.

**Use for:** Lightweight inference and quick tasks. Dense 12B model — slower per token
than the MoE 26B Q8 but uses less than half the VRAM, making it co-loadable alongside
heavier profiles. Also vision-capable via the bundled mmproj.

**Benchmark — thinking active (2026-06-13):**

| Prompt | conc=1 | conc=4 | conc=8 | conc=16 |
|--------|--------|--------|--------|---------|
| short-64    |  32.6 |  62.5 |  **83.7** | 78.4 |
| medium-256  |  36.1 |  81.2 | **108.9** | 94.8 |
| long-512    |  36.3 |  83.9 | **108.5** | 94.0 |
| xlarge-2048 |  35.2 |  82.4 | **107.1** | 93.6 |

Decode tok/s. Baseline saved: `bench/baselines/gemma4-12b-q4-20260613.json`.
Peak VRAM: 13.4 GB. Sweet spot: conc=8 across all prompt sizes (2.6–3.0× serial).
Throughput is remarkably flat across prompt sizes (~35 tok/s serial) — consistent with
a dense model where bandwidth cost per token is fixed by parameter count, not context.

**Benchmark — no-thinking (2026-06-18):**

| Prompt | conc=1 | conc=4 | conc=8 | conc=16 |
|--------|--------|--------|--------|---------|
| short-64    |  31.4 |  51.3 |  **63.8** | 68.3 |
| medium-256  |  35.3 |  70.3 |  **87.7** | 81.9 |
| long-512    |  35.8 |  77.9 |  **95.9** | 83.7 |
| xlarge-2048 |  35.6 |  35.2 |  **47.5** | 85.8 |

Decode tok/s. Baseline saved: `bench/baselines/gemma4-12b-q4-nothink-20260618.json`.
`chat_template_kwargs: {enable_thinking: false}` confirmed effective — spot-check
response to "What is 2+2?" was a direct answer with no `<think>` block.
Notable: no-thinking throughput is lower than the thinking-on baseline (e.g. conc=8
medium-256: 87.7 vs 108.9). This is counterintuitive but consistent with the 26B-A4B
results — for Gemma 4, `enable_thinking: false` changes only the template scaffolding;
any throughput difference is within session-to-session measurement noise.
xlarge-2048 shows no speedup at conc=4 (35.2 tok/s ≈ serial), indicating KV cache
pressure at long contexts with 4 concurrent streams; speedup recovers at conc=16.

---

### `gemma4-26b-a4b` — Gemma 4 26B vLLM BF16

**Aliases:** `gemma4-vllm`, `gemma4-concurrent`

**Backend:** vLLM 0.34.0 (`docker.io/vllm/vllm-openai-rocm:v0.34.0`) since 2026-11, BF16 safetensors, stock KV sizing (no margin patch). The notes below were written on 0.26.0 and are history.
**Model path:** `/mnt/models/llm/google/gemma-4-26B-A4B-it`
**VRAM:** 122.7 GB across 4 GPUs — nearly fills all 128 GB. Profile is exclusive; cannot
co-load with any other model. The large VRAM footprint is the model weights (49 GB BF16)
plus the KV cache pool vLLM allocates at startup.

**v0.26.0 note:** upstream issue #49878 reports a ~40% KV-cache VRAM sizing regression
for Gemma 4 models between vLLM v0.25.1→v0.26.0 (reported on NVIDIA Blackwell running
a different Gemma 4 checkpoint with FP8 KV cache + speculative decoding). Given this
concern and that this profile already consumes 122.7/128 GB, it was tested directly as
part of the v0.24.0→v0.26.0 upgrade (2026-07-27): `llmctl swap gemma4-26b-a4b` loaded
cleanly in 3m07s, served a live completion correctly, and used ~124 GB total VRAM — in
line with the historical 122.7 GB figure, no OOM, no KV-cache blowup. The upstream
report does not reproduce on this hardware/config. A light conc=1/8/16 recheck on
medium-256 no-thinking gave 63.0/233.1/485.6 tok/s (`bench/baselines/gemma4-26b-a4b-v0.26.0-nothink.json`)
— conc=16 is close to the 0.22.1-era baseline below; conc=8 is softer, but this compares
against a baseline four vLLM versions back, not a matched 0.24.0→0.26.0 delta, so it
isn't read as a regression from this bump specifically.

**Use for:** High-concurrency agent workloads. vLLM's PagedAttention and MoE architecture
(4B active params per token) combine to give outstanding batching efficiency — on the
2026-10-19 matched sweep this is **the fastest profile on the stack at every concurrency
level**: 891 tok/s at conc=16 and 1443 at conc=32 on medium-256 prompts.

The 528 tok/s figure this section used to quote was measured before
`GPU_MAX_HW_QUEUES=1` shipped on this profile, and gemma4 is the one profile where a slow
band draw costs fleet throughput rather than just single-stream latency (it keeps 1.71× of
the flag's gain all the way to conc=8). The dated 2026-06-13 sweep below is kept as the
historical record, not as a current figure.
Use this profile when many parallel requests are hitting Gemma 4 simultaneously.

**First boot:** vLLM triggers Inductor/Triton compile on first start (~3–5 min with warm
`.vllm-cache/`). The 2100 s `healthCheckTimeout` in models.yaml covers this.
Subsequent starts: ~2–3 min.

**Key config notes:**
- `--tool-call-parser gemma4` — Gemma 4's tool-call wire format requires its own parser
- Triton attention backend is forced automatically by vLLM (heterogeneous head dims)
- No `--enable-expert-parallel` — not validated for this MoE architecture
- No `--kv-cache-dtype fp8` — BF16 weights; leave KV at default

**Benchmark — thinking active (2026-06-13):**

| Prompt | conc=1 | conc=4 | conc=8 | conc=16 | conc=32 |
|--------|--------|--------|--------|---------|---------|
| short-64    |  53.1 | 123.1 | 140.0 | 243.0 | **394.8** |
| medium-256  |  53.4 | 167.1 | 287.1 | **528.2** | 540.7 |
| long-512    |  53.5 | 170.8 | 289.8 | **476.1** | 483.1 |
| xlarge-2048 |  53.1 | 165.9 | 294.5 | **485.7** | 492.5 |

Decode tok/s. Baseline saved: `bench/baselines/gemma4-26b-a4b-20260613.json`.
Peak VRAM: 122.7 GB. Sweet spot: conc=16 for medium/long/xlarge (conc=32 adds <3%).
Scaling factor from serial to conc=16: **9.9×** on medium-256 — exceptional MoE batching.
The throughput plateau at conc=16→32 reflects the `--max-num-seqs 32` ceiling being
reached; the model is compute-bound, not queue-bound, at this level.

**Benchmark — no-thinking (2026-06-18):**

| Prompt | conc=1 | conc=4 | conc=8 | conc=16 | conc=32 |
|--------|--------|--------|--------|---------|---------|
| short-64    |  51.5 | 146.0 | 281.6 | **482.5** | 501.5 |
| medium-256  |  52.4 | 165.4 | 307.3 | **493.7** | 527.8 |
| long-512    |  52.6 | 160.9 | 283.7 | **476.1** | 470.9 |
| xlarge-2048 |  52.2 | 164.5 | 288.4 | **488.5** | 491.8 |

Decode tok/s. Baseline saved: `bench/baselines/gemma4-26b-a4b-nothink-20260618.json`.
`chat_template_kwargs: {enable_thinking: false}` confirmed effective — spot-check
response to "What is 2+2?" was a direct answer with no `<think>` block.
No-thinking throughput is effectively identical to thinking-on across all prompt sizes
(differences within ~6%, within session-to-session noise). Gemma 4 IT does not use
thinking by default in generation; `enable_thinking: false` changes template scaffolding
only and does not meaningfully alter throughput. The short-64 conc=16 thinking-on
result (243 tok/s) is anomalously low compared to no-thinking (482.5); the thinking-on
run likely generated additional reasoning tokens that changed the effective batch
dynamics at that concurrency level.

---

### `gemma4-26b-fp8` — Gemma 4 26B FP8 vLLM (long-context)

**Aliases:** `gemma4-fp8`, `gemma4-fast-vllm`

**Backend:** vLLM 0.34.0 (`docker.io/vllm/vllm-openai-rocm:v0.34.0`), FP8-Dynamic weights. Not canaried on 0.34; `GPU_MAX_HW_QUEUES=1` added 2026-11-27, unmeasured here.
**Model path:** `/mnt/models/llm/RedHatAI/gemma-4-26B-A4B-it-FP8-Dynamic`
**VRAM:** ~26 GB FP8 weights + BF16 KV cache across 4 GPUs.

**Use for:** Long-context coding sessions and document analysis. FP8 quantisation roughly
halves weight VRAM vs BF16, leaving far more headroom for KV cache at extended context.
Max context: 262,144 tokens. Heterogeneous attention architecture (25 sliding + 5 full
attention layers) makes this efficient at long contexts.

**Key config notes:**
- `--max-model-len 262144` — full native context window.
- No `--kv-cache-dtype fp8` — BF16 KV avoids calibration; ~2× VRAM per KV token vs FP8 KV
  but is simpler and avoids accuracy questions at long contexts.
- No `--enable-expert-parallel` — not confirmed supported for this MoE architecture.
- No `--reasoning-parser` — Gemma 4 has no structured thinking mode.

**Benchmark:** not benchmarked. Model requires download to `/mnt/models/llm/RedHatAI/`.

---

### Gemma 4 cross-model comparison

Three of four Gemma 4 profiles have benchmark data. Medium-256 prompt, decode tok/s:

| Model | backend | quant | VRAM | conc=1 | conc=8 | conc=16 |
|-------|---------|-------|------|--------|--------|---------|
| `gemma4-26b-a4b` | vLLM | BF16 | 123 GB | 53.4 | 287.1 | **528.2** |
| `gemma4-26b-fp8` | vLLM | FP8 | ~26 GB | — | — | — |
| `gemma4-26b-q8` | llama-server | Q8_0 GGUF | 32 GB | 65.5 | 153.9 | 135.8 |
| `gemma4-12b-q4` | llama-server | Q4_K_M GGUF | 13 GB | 36.1 | 108.9 | 94.8 |
| — | — | — | — | — | — | — |
| `qwen3.6-35b-code` (pre-MTP baseline, no-think) | vLLM | FP8 | 35 GB | 43 | 261 | 481 |

**Superseded for the two vLLM rows.** Every figure in this table predates
`GPU_MAX_HW_QUEUES=1`. On the 2026-10-19 matched sweep `gemma4-26b-a4b` reads
129.2 / 539.9 / 890.8 at conc=1/8/16 and `qwen3.6-35b-code` reads 109.7 / 302.0 / 584.8. The
llama-server rows are unaffected by that flag and still stand. The table is left as measured
so the pre-flag record survives.
| `qwen3.6-35b-fast` (no-think, no-MTP) | vLLM | FP8 | 35 GB | 69 | 222 | — |
| `qwen3.6-35b-q4ks` | llama-server | Q4_K_S | 20 GB | ~80 | ~175 | — |

**Key findings:**
- `gemma4-26b-a4b` **beats** `qwen3.6-35b-code` (pre-MTP baseline) at conc=16 (528 vs
  481 tok/s) despite being BF16 vs FP8 and having no speculative decoding. The 4B active
  params per token allows vLLM to pack dramatically more requests per batch.
- `gemma4-26b-q8` serial (65.5) is comparable to Qwen3.6 FP8 serial (43–69) but doesn't
  scale as well with concurrency — llama-server caps at `--parallel 16` without vLLM's
  PagedAttention. Advantage: 32 GB VRAM vs 123 GB, can co-load with other models.
- `gemma4-12b-q4` is the lightest vision-capable option at 13 GB — can run alongside any
  other profile in the stack. Throughput ~109 tok/s at conc=8 is solid for its size.

---

### Vision usage — image input with `gemma4-26b-q8`

Pass images using the OpenAI multimodal `content` array format. The `image_url` type
accepts either an HTTPS URL or a base64 data URI:

```bash
curl http://localhost:8080/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{
    "model": "gemma4-26b-q8",
    "max_tokens": 512,
    "messages": [
      {
        "role": "user",
        "content": [
          {
            "type": "image_url",
            "image_url": {
              "url": "https://upload.wikimedia.org/wikipedia/commons/thumb/4/47/PNG_transparency_demonstration_1.png/280px-PNG_transparency_demonstration_1.png"
            }
          },
          {
            "type": "text",
            "text": "Describe what you see in this image."
          }
        ]
      }
    ]
  }'
```

To use a local file, encode it as base64 and substitute the `url` value:

```bash
B64=$(base64 -w 0 /path/to/image.png)
# then set "url": "data:image/png;base64,${B64}"
```

The `--mmproj` flag in the profile points to the bundled SigLIP-400M multimodal
projector. If the model loads but image requests return errors, verify the `--mmproj`
path in `config/models.yaml` matches the actual filename in the GGUF directory.

---

## FP8 kernel config note

vLLM warns at startup:

```
Using default W8A8 Block FP8 kernel config. Performance might be sub-optimal!
Config file not found for device_name=AMD_Radeon_R9700, dtype=fp8_w8a8
```

The R9700 (gfx1201 / RDNA4) does not yet have hand-tuned FP8 GEMM kernel configs in
the vLLM kernel registry. vLLM falls back to MI300X defaults. Generating a custom
config (via `python -m vllm.tools.profiler`) is a future tuning opportunity that
could improve throughput by ~10–20%.

---

## Tensor parallelism rationale

Neither Qwen3.6-35B-FP8 (~31 GB) nor Qwen3-Coder-30B-FP8 (~31 GB) fits in a single
32 GB R9700. Even if they did, single-GPU throughput would be memory-bandwidth limited.
With TP=4 (TP must be 1, 2 or 4; other sizes and smaller GPU counts are covered in
`docs/gpu-counts.md`):

- **4× aggregate HBM bandwidth** across 4 GPUs
- **All-reduce cost** ~1.5 ms per token over PCIe 5.0 — small vs generation time
- **KV cache distributed** across 4 GPUs, enabling much larger effective batch sizes

At conc ≥ 4, TP=4 wins decisively over single-GPU.

---

## Adding a new profile

See the template section at the bottom of `config/models.yaml`. Key steps:

1. Add the YAML stanza (vLLM or llama-server template)
2. Include `--cudagraph-capture-sizes 1 2 4 8 16 32` and the cache volume mounts
3. Set `concurrencyLimit` explicitly — the default causes 429s under load
4. `llmctl list` to verify the profile appears
5. `llmctl swap <profile>` to load and warm it up
6. `bench/concurrent_bench.py --model <profile> --quick --no-thinking` for a smoke benchmark
7. Save a full baseline: `bench/concurrent_bench.py --model <profile> --sweep 1,2,4,8,16 --prompt all --no-thinking --save bench/baselines/<profile>.json`
