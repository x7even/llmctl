# Qwen4-35B-A3B-FP8 on v0.34.0: canary bring-up (2026-12-04)

**Result:** the model serves on the pinned image `docker.io/vllm/vllm-openai-rocm:v0.34.0` at TP4+EP
on 4x R9700, through a Python-only backport of upstream vllm-project/vllm#71659. No image was
pulled and nothing compiled was changed. It passed every correctness check that was run:

- token IDs match the model README;
- all effort levels, tool calls and the reasoning/content split behave as expected;
- needle retrieval works out to 1.04M tokens;
- images are read correctly.

On `medium-256` it beats Flash-Next everywhere and sits below `qwen3.6-35b-code` at concurrency
(39% of it at conc=32). Its decode rate barely changes with depth: about 86-89 tok/s from 2K to 519K
without MTP, and 122-148 with MTP.

**It shipped as `qwen4-35b-code`** (aliases `qwen4`, `qwen4-35b`) on the canary's t3 argv: MTP=1
and `--compilation-config` capture, with no KV margin patch. Two live spawns through llama-swap
validated the shipped profile; see [Live validation](#live-validation-of-the-shipped-profile-2026-12-04)
at the end. The per-profile notes are in `docs/models.md`.

**Update, 2026-12-06: image input is on.** The profile now has
`--limit-mm-per-prompt '{"image": 8, "video": 0}'` where it had `--language-model-only`. It was
verified live with a test image through the router. The KV pool is 1,140,626 tokens with the vision
tower loaded and the 8-image limit (read on 2026-12-25), against 1,174,359 text-only, one spawn each.
The 1,137,196 in the table below is canary arm t6, with a limit of 4. Throughput with
the vision tower loaded was never measured, and a per-image token cap has not been tried. Every
figure below that is not from arm t6 is text-only.

The canary sections below are unchanged. Every canary figure comes from **one spawn per arm**, and
no canary spawn is band-classified, because `llmband` had no Qwen4 baseline at the time.

The patch is in `config/patches/vllm-v0.34.0-qwen4moe/`; its README has the full per-file table.
Raw results, scrubbed, are in `bench/results/qwen4-35b-canary-20261204/`, one directory per spawn.

## What the backport is

The image already ships `vllm.models.qwen4_exp`, the Flash-Next model family. Qwen4-35B-A3B
(`Qwen4MoeForConditionalGeneration`, `model_type: qwen4_moe`) is the same architecture:

- 40 layers of gated-delta-net plus QSA;
- 256 experts, 8 routed and 1 shared;
- hidden size 2048;
- PLE n-gram embedding in FP8, pinned on the CPU;
- a 1-layer MTP head;
- `max_position_embeddings` of 1,048,576.

The PR's Python glue maps the model onto that existing code. There are 16 mounted files, all
`:ro`, over `/usr/local/lib/python3.12/dist-packages/`:

| File | Status | What |
|------|--------|------|
| `vllm/config/engram.py` | applied (fuzz 2) | engram arch check accepts the new arch |
| `vllm/config/model.py` | adapted | `qwen4` tokenizer mode, plus the default `tokenizer_mode` for the arch |
| `vllm/config/vllm.py` | applied, hunk 1 of 2 | arch list; hunk 2 edits a ubatching block absent in 0.34 |
| `vllm/model_executor/models/config.py` | adapted | arch → `Qwen4ExpForConditionalGenerationConfig` |
| `vllm/model_executor/models/registry.py` | applied | arch alias → `vllm.models.qwen4_exp` |
| `vllm/parser/engine/registered_adapters.py` | applied | `qwen4` parser-engine adapter |
| `vllm/parser/qwen4.py` | new | |
| `vllm/reasoning/__init__.py` | applied | reasoning parser `qwen4` |
| `vllm/reasoning/qwen4_engine_reasoning_parser.py` | new | |
| `vllm/renderers/chat_utils/chat_message.py` | applied | `normalize_for_jinja` |
| `vllm/renderers/qwen4.py` | new, adapted | rebased from `BaseHfRenderer` onto `BaseRenderer`; the PR's base class did not exist in 0.34 (`ImportError`) |
| `vllm/renderers/registry.py` | applied | `qwen4` renderer |
| `vllm/tokenizers/registry.py` | applied | `qwen4` tokenizer mode |
| `vllm/tool_parsers/__init__.py` | applied | tool parser `qwen4` |
| `vllm/tool_parsers/qwen4_engine_tool_parser.py` | new | |
| `vllm/transformers_utils/config.py` | adapted | `qwen4_moe` → `Qwen4ExpConfig` adapter |

Skipped and not needed here:

- compiled code and PDL;
- the AITER and FlyDSL gfx950 paths (every launch sets `VLLM_ROCM_USE_AITER=0`);
- the NVIDIA-only paths;
- performance-only Triton specialisations;
- the compressed-tensors MTP path (this checkpoint is block FP8);
- the DP-only engram check.

## The working launch (best arm, `t3-mtp1`)

```bash
__LLMSTACK_DIR__/scripts/llm-prestart --need-free-gib 80 --keep /mnt/models/llm/Qwen4-35B-A3B-FP8 -- true
podman run -d --name llmstack-canary-qwen4-<tag> \
  --device=/dev/kfd --device=/dev/dri --group-add keep-groups \
  --security-opt seccomp=unconfined --security-opt apparmor=unconfined \
  --ipc=private --shm-size=32g --ulimit memlock=-1:-1 --network=host \
  -v /mnt/models/llm:/models:ro \
  -v ~/.local/share/llmstack/canary-034/vllm-cache:/root/.cache/vllm \
  -v ~/.local/share/llmstack/canary-034/triton-cache:/root/.triton/cache \
  -v __LLMSTACK_DIR__/config/patches/vllm-v0.34.0-qwen4moe/patched/vllm/<each of the 16>:/usr/local/lib/python3.12/dist-packages/vllm/<same>:ro \
  -e HSA_ENABLE_SDMA=0 -e TORCH_BLAS_PREFER_HIPBLASLT=1 -e VLLM_ROCM_USE_AITER=0 -e GPU_MAX_HW_QUEUES=1 \
  --entrypoint= docker.io/vllm/vllm-openai-rocm:v0.34.0 \
  vllm serve /models/Qwen4-35B-A3B-FP8 \
    --host 127.0.0.1 --port 9234 --served-model-name qwen4-35b-canary \
    --tensor-parallel-size 4 --enable-expert-parallel --load-format safetensors \
    --max-model-len -1 --max-num-seqs 32 --max-num-batched-tokens 8192 \
    --gpu-memory-utilization 0.90 \
    --enable-prefix-caching --enable-chunked-prefill --trust-remote-code \
    --reasoning-parser qwen4 --enable-auto-tool-choice --tool-call-parser qwen4 \
    --language-model-only \
    --speculative-config '{"method":"mtp","num_speculative_tokens":1,"index_share_for_mtp_iteration":true}' \
    --compilation-config '{"prefill_cudagraph_capture_token_sizes":[1,2,4,8,16,32],"decode_cudagraph_capture_request_sizes":[1,2,4,8,16,32]}'
```

- **Vision:** replace `--language-model-only` with `--limit-mm-per-prompt '{"image": 4, "video": 0}'`.
- **No-MTP arm:** drop `--speculative-config` and use `--cudagraph-capture-sizes 1 2 4 8 16 32`.
- **Flags compared with the recipe:**
  - the recipe's `--speculative-config` (`mtp`, `num_speculative_tokens: 3`,
    `index_share_for_mtp_iteration: true`) is accepted by 0.34 unchanged, since the field is native;
  - the recipe's `--kv-cache-dtype nvfp4` and `--attention-config.indexer_kv_dtype fp8` were left out
    on purpose: the KV dtype is held fixed in this stack, and the indexer setting is a B300 nvfp4 path.
- **Exact argv per spawn:** `bench/results/qwen4-35b-canary-20261204/<tag>/prov.txt`.

## Spawns

| Tag | Variable | Start (s) | KV pool (tokens) | VRAM/GPU (MB) |
|-----|----------|-----------|------------------|---------------|
| `t1-nomtp` | no MTP, legacy capture | 142 (cold compile) | **1,363,148** | 26,836-26,924 |
| `t2-mtp3` | recipe MTP=3 + index_share, cc capture | 168 | 1,116,887 | 26,920-27,008 |
| `t3-mtp1` | MTP=1 + index_share, cc capture | 152 | 1,150,917 | 26,873-26,961 |
| `t4-mtp1-legacy` | as t3 with `--cudagraph-capture-sizes 1 2 4 8 16 32` | 152 | 1,161,781 | 26,874-26,962 |
| `t5-mtp1-kvpatch` | as t3 + KV margin patch mount | 71 (warm) | **1,222,957** (+6.3%) | 27,643-27,730 |
| `t6-vision` | as t3 with vision on | 163 | 1,137,196 | 26,870-26,957 |

The startup log of each spawn shows:

- **Context:** `--max-model-len -1` resolved to **1,048,576** on every spawn, the checkpoint's full
  native window. At t1's pool that is 1.30x concurrency at the full window.
- **Memory:** 16.59 GiB available for KV per GPU (t1).
- **Model load:** 10.74 GiB per GPU.
- **Pinned host RAM:** **about 42 GiB.** `Shmem` read 44,113,400 kB in `/proc/meminfo` during the
  t1 run (read by hand, not kept in a committed file). That is the pinned PLE table, a near
  neighbour of Flash-Next's ~48 GiB. `Mlocked` stayed at 9 MB, so the pinning does not count as
  mlock.
- **Total host pressure:** MemFree fell from about 84 GB after prestart to 19-28 GB once the server
  was up. That drop includes the checkpoint read into page cache on top of the pinned buffer. Treat
  this profile like Flash-Next and keep `llm-prestart` in front of it.
- **MoE kernel:** `Using TRITON Fp8 MoE backend` with
  `Using default MoE config ... E=64,N=512,device_name=AMD_Radeon_R9700,dtype=fp8_w8a8,block_shape=[128,128].json`.
  A file of exactly that name exists in `vllm-tuned-configs/`, but no shipped profile mounts it. It
  was reverted after measuring -33% at conc=8 on the 35B, so no Qwen4 arm was run with it.

## Correctness

- **Token-ID path:** `/tokenize` returned the IDs listed in the model's README exactly (t1, t3, t5, t6).
- **Effort levels:**
  - The native renderer accepts `xhigh`, `high`, `low` and `off`; the default is `high`.
  - `medium` and `max` are rejected cleanly with HTTP 400. They are not levels this model defines.
  - The top-level `reasoning_effort` field validates against vLLM's generic list. That list has no
    `off`, so the top-level spelling is `none`.
  - `chat_template_kwargs: {"enable_thinking": false}` turns thinking off. So does
    `concurrent_bench.py --no-thinking`, and no harness change was needed.
  - The server stayed healthy after the effort probes, and the split was correct at every level:
    reasoning in `reasoning`, the answer in `content`, `finish_reason: stop`.
- **Tool call:**
  - `finish_reason: tool_calls` with
    `get_weather({"city": "Paris", "unit": "c"})`.
  - The follow-up turn carrying the tool result answered with `stop`.
  - Passed on t1 through t6.
- **Streaming:** reasoning deltas were followed by content deltas, then `stop`. t2 gave 5 reasoning
  deltas and 1 content delta.
- **Needle** (`bench/needle_check.py`, `--no-thinking`):

  | Arm | Depth | Result | Prefill |
  |-----|-------|--------|---------|
  | t1 no MTP | 16K, 131K, 258K × 5 positions | 15/15 | about 80 s at 131K, about 170 s at 258K |
  | t1 no MTP | 524,288 (523,005 actual) × 3 | 3/3 | |
  | t1 no MTP | 1,040,000 (1,037,450 actual) × 1 | 1/1 | |
  | t2 MTP=3 | 131K and 258K × 3 | 6/6 | |

- **Image** (t6):
  - The test picture is a synthetic PNG with a red square on the left and a blue circle on the right.
  - Both modes named the shapes, the colours and the left/right placement correctly: nothink in
    1.3 s, `reasoning_effort: low` in 0.9 s.
  - **One oddity:** with `enable_thinking: false` and an image, the model wrote a
    "Thinking Process: ..." preamble into `content` before the answer, with 0 reasoning tokens. Its
    22 text-only nothink codetest outputs, and every text probe, were clean. This is n=1; see open
    questions.
- **codetests** (t1, `--samples 2 --modes think,nothink --parallel 8 --top-k 20`, harness default
  cap of 24,000 tokens):
  - **24/44 samples passed in full.** The full table is in `t1-nomtp/codetests-summary.md`.
  - Full passes in both modes: `expr_eval`, `retry_decorator`, `shopping_cart`, `todo_repo` and
    `ttl_cache`. `log_stats` passed in think mode only.
  - 0/2 in both modes: `cron_next`, `date_math`, `json_strict`, `mini_scheme` and `regex_engine`.
  - **10 of the 22 think samples hit the 24K cap with no content.** That covers every think sample
    of `date_math`, `json_strict`, `mini_scheme` and `regex_engine`, plus one `cron_next`.
  - `docs/hard-code-tasks.md` says the hard set needs a cap of 64-96K, so most of the hard-set zeros
    are truncation, not wrong code. This run is not comparable with the stored references.
  - One think sample (`cron_next/think-s0`) fell into a run of repeated "0". The model was
    deliberately writing a long digit string inside otherwise coherent reasoning and never left it.
    This is a model-side repetition trap, not kernel garbage, and it was 1 of 44 samples.
  - No sample was garbage.

## Speed

**Short prompts.** `concurrent_bench.py --prompt medium-256 --no-thinking --requests 128 --serial-n 8`,
decode tok/s. The two reference profiles are the v0.34.0 rows from `CLAUDE.md`.

| | serial | c1 | c2 | c4 | c8 | c16 | c32 |
|---|---|---|---|---|---|---|---|
| t1 no MTP | 86.5 | 86.7 | 151.3 | 245.2 | 339.4 | 465.5 | **637.9** |
| t2 MTP=3 (recipe) | 112.0 | 113.0 | 155.8 | 235.7 | 315.3 | 377.7 | 437.4 |
| **t3 MTP=1, cc capture** | 117.6 | 118.3 | 189.9 | 265.1 | **379.3** | 484.4 | 610.3 |
| t4 MTP=1, legacy capture | **120.4** | 117.8 | 188.9 | 262.8 | 378.0 | **485.3** | 606.6 |
| `qwen3.6-35b-code` (v0.34) | 150.2 | | | | 671.4 | 986.9 | 1562.9 |
| `qwen3.8-flash-next-vllm` (v0.34) | 60.8 | | | | 244.9 | 242.8 | 461.6 |

**Depth.** `depth_bench.py --prewarm`, single stream, decode tok/s:

| Depth | t1 no MTP | t2 MTP=3 | t3 MTP=1 | t4 MTP=1 legacy | `35b-code` | Flash-Next |
|-------|-----------|----------|----------|-----------------|------------|------------|
| 2K | 89.2 | 124.1 | 128.5 | 125.1 | | |
| 16K | 89.4 | 147.8 | | | | |
| 64K | 88.8 | 123.2 | | | | |
| 130K | 88.3 | 123.7 | **131.8** | 129.7 | 140.4 | 61.7 |
| 258K | 87.6 | 143.6 | | | | |
| 519K | 85.5 | 122.1 | | | | |

Fleet cells, aggregate tok/s:

| Cell | t1 no MTP | t2 MTP=3 |
|------|-----------|----------|
| 16K × 8 | 281.0 (TTFT 1.05 s) | 231.9 |
| 64K × 4 | 202.1 | 210.9 |

**Band telemetry** (`llmband --calibrate` into a scratch file, warmed). These are not
classifications.

| Arm | steps/s | accepted/step | mem_busy |
|-----|---------|---------------|----------|
| t1 | 90.7 | 1.0 | 27-28% |
| t2 | 58.4 | 2.10-2.21 | 29-30% |
| t3 | 75.35 | 1.77 | 28% |
| t4 | 75.43 | 1.70 | 28% |
| t5 | 75.41 | 1.71 | 28% |

The `amd-smi` umc sampler run across the whole t1 session read a 19.8% mean with gfx_activity at or
above 90%. Over t2's session it read 17.9%. The step rates agree within 0.1% across the three MTP=1
spawns, so there is no sign of a split draw among them. That is not the same as knowing which band
they are in.

How to read these results:

- **Against Flash-Next:** the canary is 1.9x at serial, 1.5x at conc=8, 2.0x at conc=16, 1.3x at
  conc=32, and 2.1x at 130K.
- **Against `qwen3.6-35b-code`:** the canary reaches 78% at serial, 56% at conc=8, 49% at conc=16
  and 39% at conc=32, and is close at 130K (131.8 against 140.4). The 3B-active 35B batches much
  better. One candidate cause is the default (MI300X) MoE tile config with 256 experts. This is
  untested.
- **Context:** this model's real advantage is depth. Its decode rate is flat out to 519K, the
  native window is 1M, and the KV pool holds 1.1-1.36M tokens at gmu 0.90.

## Tuning (one variable at a time, one spawn each)

- **MTP on or off:**
  - MTP=1 is the best arm from serial through conc=16, at +36% serial and +12% at conc=8.
  - At conc=32 it is 4% behind no-MTP (610.3 against 637.9), which is near the noise level for a
    single spawn.
  - MTP costs about 16% of the KV pool (1.36M down to 1.15M).
- **num_speculative_tokens 3 against 1:**
  - The recipe's 3 trails MTP=1 at every level. Against no-MTP it is ahead at serial and conc=2
    (155.8 against 151.3) and behind from conc=4 up. At conc=32 it trails no-MTP by 31% and MTP=1
    by 28%.
  - Its acceptance from `/metrics` was 87,976 accepted of 250,614 drafted, or 35.1%. By position:
    65.4%, 30.7% and 9.3%, which is 2.05 tokens per step.
  - vLLM 0.34 warns that num_speculative_tokens > 1 reruns the single MTP layer, "which may result
    in lower acceptance rate".
  - MTP=1 accepted 67,724 of 101,583 (66.7%). In t4 the figure was 66,998 of 101,062 (66.3%).
  - num_spec=2 was **not run** in the canary. It was run later as live arm t7 and lost to MTP=1 (see "Live validation").
- **Legacy capture against `--compilation-config`, with MTP=1:**
  - No measurable difference. Serial reads 120.4 legacy against 117.6 cc (+2.4%, inside one-spawn
    noise). Every concurrent cell is within 1%; at conc=8 the two read 378.0 and 379.3.
  - Under MTP=1 the legacy flag resolved decode request sizes to `[1, 2, 4, 8, 16]`, so 32 was
    dropped. That did not show at conc=32 (606.6 against 610.3).
  - Keep the `--compilation-config` form for consistency with the stack's other MTP profiles.
- **KV margin patch, with MTP=1:**
  - The pool grew from 1,150,917 to 1,222,957 tokens (+6.3%), at a cost of about 770 MB more VRAM
    per GPU.
  - Correctness passed and the step rate was unchanged (75.41 against 75.35).
  - **No throughput sweep was run on it**, so this is one spawn and only the pool is established.
- **Cut for budget (about 5 GPU-hours used):** `--max-num-seqs`, num_spec=2 (run later, see below), the tuned MoE config,
  vision throughput, and depth beyond 2K/130K on the tuning arms. Also cut: depth under churn,
  codetests at a 64-96K cap, and codetests on an MTP arm.

## Failures and warnings, with log excerpts

**Backport smoke import without GPU devices.** This was a harness mistake: the container lacked
the `--device` flags. Fixed by passing `--device=/dev/kfd --device=/dev/dri`.

```
RuntimeError: No CUDA GPUs are available
```

**The PR's renderer on 0.34.** `renderers/qwen4.py` was rebased onto `BaseRenderer` (see the hunk
table).

```
ImportError: cannot import name 'HF_SERVER_OWNED_CHAT_TEMPLATE_KWARGS' from 'vllm.renderers.base' (/usr/local/lib/python3.12/dist-packages/vllm/renderers/base.py)
```

**Effort levels this model does not define.** These are expected rejections:

```
effort_top_medium: HTTP 400 {"error":{"message":"unsupported reasoning_effort value: 'medium', expected one of ('xhigh', 'high', 'low', 'off')","type":"BadRequestError",...
effort_top_max: HTTP 400 {"error":{"message":"unsupported reasoning_effort value: 'max', expected one of ('xhigh', 'high', 'low', 'off')",...
```

**Top-level `reasoning_effort: "off"`.** vLLM's request schema rejects it before the renderer sees
it, so `none` is the top-level spelling. The first image probe on t6 hit this as well. That was a
spelling error in the harness, not a model failure; the rerun used `enable_thinking: false` and
`low`.

```
HTTP 400 ... 'type': 'literal_error', 'loc': 'body.reasoning_effort', 'msg': "Input should be 'none', 'minimal', 'low', 'medium', 'high', 'xhigh' or 'max'", 'input': 'off'
```

**MoE kernel config.** Expected; see Spawns above.

```
Using default MoE config. Performance might be sub-optimal! Config file not found at /usr/local/lib/python3.12/dist-packages/vllm/model_executor/layers/fused_moe/configs/E=64,N=512,device_name=AMD_Radeon_R9700,dtype=fp8_w8a8,block_shape=[128,128].json
```

**num_speculative_tokens 3 (t2).** 0.34's own warning; its acceptance figures are above.

```
Enabling num_speculative_tokens > 1 will run multiple times of forward on same MTP layer,which may result in lower acceptance rate
```

**codetests `cron_next/think-s0` repetition loop.** The model was reasoning about leading zeros in
cron fields, wrote an example digit string, and never left it. The reasoning is 39,571 characters
and ends in hundreds of `0` characters. The excerpt where it starts:

```
... But careful: "0000000000000000000005" is 22 chars but value 5, valid! Leading zeros are fine a...
...000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000
```

## Verified against inferred

**Verified**, on the spawn named:

- the model serves;
- every correctness item listed above;
- every number in the tables;
- the context resolution, the KV pools and VRAM;
- the MoE log line.

**Inferred:**

- that the hard-set codetest zeros are mostly truncation. The token counts show the cap was hit, but
  correctness above the cap was not measured;
- that the 42 GiB `Shmem` is the PLE table. This is not a per-allocation trace;
- that needle retrieval holds on the MTP=1 argv. Needle ran on t1 (no MTP) and t2 (MTP=3), not t3.
  *Resolved by the live validation: 10/10 on the shipped MTP=1 profile, out to 1.04M;*
- that the band is fast. There is no baseline. *Still partly open: the live baseline was
  calibrated on a spawn that was only believed fast;*
- that the MTP=1 lead over no-MTP is real. Each arm is one spawn.

## Open questions

1. Is the "Thinking Process:" preamble in `content` on image plus `enable_thinking: false` a template
   or renderer issue in the adapted `qwen4` renderer, or model behaviour? Check it against upstream
   with more than one image.
2. Why does it batch so much worse than `qwen3.6-35b-code`? Next arms: a MoE tile tuning sweep under
   real inference load (not do_bench), `--max-num-seqs 64`, and `--max-num-batched-tokens` above
   8192.
3. num_spec=2, and the depth curve on the MTP=1 arm (only 2K and 130K were measured).
4. codetests at a 64-96K cap, on the MTP=1 arm, against the stored 27B and Flash-Next references.
5. Should a profile carry the KV margin patch? That needs its own spawns and a sweep, and the root
   `CLAUDE.md` rule pins which profiles may mount it.
6. A `llmband` calibration once a profile exists.

## Live validation of the shipped profile (2026-12-04)

`qwen4-35b-code` was added to the live checkout's `config/models.yaml` and the router was
restarted. Two spawns followed, both through llama-swap on :8080 and both on the shipped argv. Raw
results, scrubbed, are in `bench/results/qwen4-35b-code-live-20261204/{A,B}/`.

**Spawn A** (cold compile into the repo `.vllm-cache/`, swap 164 s):

- **Startup:** context 1,048,576; KV pool 1,150,917 tokens (1.10x at the full window); 10.74 GiB of
  weights per GPU; VRAM 26,899-26,987 MB per GPU; `Shmem` 44,726,336 kB. MemFree was 53.1 GB
  before the swap and 26.9 GB after.
- **Kernels:** the log prints `Using TRITON Fp8 MoE backend` with the default-config warning,
  `Using Triton/FLA GDN prefill kernel` and `GDN spec decode kernel: cuda`, and sets the attention
  block size to 576. It names no backend for the QSA layers. The four `queue-intercept` warnings
  in the log were also present in canary t3.
- **Routing:** `qwen4-35b-code`, `qwen4` and `qwen4-35b` all answer through the router.
- **Tokenize:** the router does not proxy `/tokenize` (404). On the backend port it returns the
  README's 36 IDs exactly.
- **Effort and tools:**
  - Top-level `low`, `high`, `xhigh` and `none` all work. So do `chat_template_kwargs` off, low,
    high and xhigh, and `enable_thinking: false`.
  - `medium`, `max` and top-level `off` are 400, as on the canary. The server was healthy after
    the probes.
  - The tool call returned `get_weather({"city":"Paris","unit":"c"})` with `tool_calls`, and the
    follow-up turn ended `stop`.
  - Streaming at `low` gave 2 reasoning deltas, then 2 content deltas, then `stop`.
- **Needle** (`--no-thinking`): 131,072 and 258,000 x 3 positions, 524,288 x 3, and 1,040,000
  (1,037,456 actual) x 1 gave **10/10**. This closes the canary's gap: needle had not been run on
  the MTP=1 argv.
- **Code tests** (`--modes think,nothink --samples 2 --top-k 20 --max-tokens 81920`, harness
  default temperature 0.6 and top_p 0.95, think at the template default `high`):
  - **Think mode:** 14/14 full passes on the seven easier tasks. On the hard set it read
    `date_math` 78.6%, `json_strict` 14.3%, `mini_scheme` 10.7% and `regex_engine` 0.0% mean
    tests passed, with no full passes.
  - **Nothink mode:** 9/14 full passes on the easier tasks, and 0-14% on the hard set.
  - **3 of 44 samples truncated**, all `regex_engine` (both think samples and nothink-s0). The
    think samples were still reasoning at 81,920 tokens.
  - **No repetition loops.** Each truncated sample was checked for repeated 200-character
    shingles and runaway lines; none was found, so the length is deliberation. The canary's
    `cron_next` digit-string trap did not recur (`cron_next` think 2/2 full passes).
  - Raising the cap from 24K to 81,920 turned the canary's hard-set truncations into answers on
    `date_math`, `json_strict` and `mini_scheme`, but mostly wrong ones. Flash-Next at the same
    cap read 91.1 / 66.1 / 53.6 / 50.0% (`docs/hard-code-tasks.md`, 4 samples, `medium` effort).
    That is a direction, not a margin.
- **Band calibration:** `scripts/llmband --calibrate` gave 75.27 steps/s, 131.1 tok/s, 1.741
  accepted/step and mem_busy 27%. **Spawn A was only believed to be fast:** no Qwen4 spawn has
  been seen in a slow band to compare against. Its step rate matches canary t3, t4 and t5
  (75.35-75.43). The baseline is in the gitignored `config/band-baselines.json`, so it is local to
  this machine.

**Spawn B** (fresh container after `llmctl unload`, warm cache, swap 114 s; KV pool 1,152,061; `Shmem`
44,730,896 kB):

- **Band:** **fast** against spawn A's baseline, both before the sweep (75.43 steps/s, mem_busy
  28%) and after it (75.35, 28%). The `amd-smi` umc sampler over the sweep and depth run read a
  22.0% mean (median 24%) while gfx_activity was at or above 90%.
- **`medium-256`** (`--no-thinking --requests 128 --serial-n 8`): serial 119.4, c1 118.5,
  c2 189.6, c4 264.1, c8 377.8, c16 479.5, c32 586.8. That is within 2% of canary t3 at every
  level up to conc=16, and 3.9% below it at conc=32. Session-wide MTP acceptance was 66.5%.
- **Depth** (`--prewarm`, single stream): 2K 125.2, 16K 129.1, 64K 131.2, 130K 119.8, 258K 127.3,
  519K 123.0. 16K x 8 gave 315.1 aggregate and 64K x 4 gave 212.0.
  - Against canary t1 (no MTP), those two fleet cells are +12% and +5%.
  - The 130K cell's 119.8 is below canary t3's 131.8. It also has the lowest acceptance of the
    curve (1.65 accepted/step against 1.72-1.81), and each cell is one 128-token generation.

**MTP=2 (arm t7, side port :9234, canary launcher, one spawn, `medium-256` only).** It started
in 158 s. KV pool 1,125,593 tokens.

| | serial | c1 | c2 | c4 | c8 | c16 | c32 |
|---|---|---|---|---|---|---|---|
| t7 MTP=2 | 119.9 | 121.1 | 169.3 | 259.5 | 365.6 | 443.4 | 509.8 |
| live spawn B, MTP=1 | 119.4 | 118.5 | 189.6 | 264.1 | 377.8 | 479.5 | 586.8 |

- Acceptance was 82,449 of 169,888 drafted (48.5%): 65.9% at position 0 and 31.1% at position 1.
- The llmband readout after the sweep was 65.67 steps/s at 2.048 accepted/step.
- MTP=2 ties MTP=1 serially and loses 3% at conc=8, 8% at conc=16 and 13% at conc=32, so MTP=1
  stays. This closes the canary's "num_spec=2 was not run".

**Answers to the canary's open questions:**

- **Q3, num_spec=2 and the depth curve on MTP=1:** both measured above. MTP=2 loses to MTP=1 from conc=2 up, and the MTP=1 depth curve is flat at 120-131 tok/s from 2K to 519K.
- **Q4, codetests at a high cap on MTP=1:** measured above.
- **Q6, a `llmband` calibration:** done, with the caveat above.
- **Q1, the image "Thinking Process" preamble:** still open. Image input has been on in the
  profile since 2026-12-06, so it can now show up in normal use.
- **Q2, the batching gap:** partly answered in [`qwen4-35b-scaling.md`](qwen4-35b-scaling.md).
  The AMD QSA indexer scorer takes ~54% of the step-time growth from 1 to 32 streams (1.1 → 30.2
  ms per step); the likely reason is its grid, which is sized by `max_model_len`, not by depth.
  One profiled spawn so far; the confirming arms were cut by a host crash.
- **Q5, the KV margin patch:** still open.
