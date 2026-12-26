# Muse Glimmer 1.5 30B on v0.36.0: bring-up (2026-12-25)

**Result:** the model serves at TP4 on 4x R9700 with its DFlash drafter, on
`docker.io/vllm/vllm-openai-rocm:v0.36.0` plus a three-file backport of upstream vllm#75696. Basic
smoke checks passed, and it retrieved a needle from prompts of up to 704,652 tokens. Throughput was
measured with an ad-hoc script, one run per cell. Output quality was not tested.

It ships as `glimmer-1.5-30b` (aliases `glimmer`, `muse-glimmer`). The measurements below come from
direct container launches with the same vLLM flags. The profile was then loaded through llama-swap
and `scripts/llm-prestart` on 2026-12-25; see "Through the router".

**Status: parked, not finished.** The profile works and is in use on the rig. "To finish" at the end
lists what is still owed before this is treated like the other profiles.

## Model

| | |
|---|---|
| Model | `meta-models/Muse-Glimmer-1.5-30B`, BF16, 56 GiB, revision `4bc2b4050e6e7ea0d989131dbe55d7eb5b1a72aa` |
| Drafter | `meta-models/Muse-Glimmer-1.5-30B-assistant`, `DFlash2DraftModel`, 5.2 GiB. Downloaded from `main`; the revision was not recorded |
| License | Apache 2.0 |
| Decoder | Dense, 52 layers, hidden size 6656, 32 heads, 2 KV heads |
| Attention | 39 sliding-window layers (window 2048) and 13 full-attention layers |
| Context | `max_position_embeddings` 1,048,576 |
| Vision | Encoder included |

## Why this profile is on v0.36.0

Every other vLLM profile stays on v0.34.0. Glimmer 1.5 support was merged upstream on 2026-12-21
(vllm#75696), and the files it changes match v0.36.0 exactly, so the backport is a verbatim copy.
v0.36.0 as released does not include it: the release branch was cut earlier. The patch is in
`config/patches/vllm-v0.36.0-glimmer15/`.

Image digest on the rig: `sha256:dd3466f9a2bb631aba3072e8c62fe5c291190cb845aadb85f9d96965834a6dbf`.

This does not move the pin for the other profiles. None of them has been tried on v0.36.0.

## Before the first start

The profile has its own compile caches, because the v0.34.0 profiles run a different vLLM and a
different Python (3.12 against 3.14). `llmctl up` creates them. A direct `podman run` does not go
through it, and podman refuses to start a container whose mount source is missing, so make them first:

```bash
mkdir -p .vllm-cache-0.36 .triton-cache-0.36    # in the repo root
```

## Launch

```bash
vllm serve /models/Muse-Glimmer-1.5-30B \
  --tensor-parallel-size 4 --max-model-len -1 \
  --max-num-seqs 32 --max-num-batched-tokens 8192 \
  --gpu-memory-utilization 0.90 --enable-prefix-caching \
  --limit-mm-per-prompt '{"image": 8, "video": 0}' \
  --reasoning-parser muse_glimmer \
  --enable-auto-tool-choice --tool-call-parser muse_glimmer \
  --speculative-config '{"method":"dflash","model":"/models/Muse-Glimmer-1.5-30B-assistant","num_speculative_tokens":15,"num_speculative_tokens_per_batch_size":[[1,3,15],[4,9,7],[10,32,3]]}'
```

Container environment: `HSA_ENABLE_SDMA=0`, `TORCH_BLAS_PREFER_HIPBLASLT=1`,
`VLLM_ROCM_USE_AITER=0`, `GPU_MAX_HW_QUEUES=1`.

The batch-size schedule drafts 15 tokens with 1-3 requests running, 7 with 4-9, and 3 with 10-32.

## Measurements

Total output tok/s. 1,024-token outputs, `reasoning_effort: low`, one run per cell, ad-hoc script.
**Do not compare these with the `medium-256` tables elsewhere in this repo.** The prompts, output
lengths and script are different. A dash means not measured.

| | No drafter | Drafter, fixed 15 | Drafter, schedule (shipped) |
|---|---|---|---|
| Time to healthy | ~100 s | ~140 s | ~135 s |
| Context | 1,048,576 | 996,096 (auto-fit) | 992,000 (auto-fit) |
| KV pool, tokens | 1,738,894 | 996,215 | 992,119 |
| conc=1 | ~35-38 | 88 | 93 |
| conc=4 | - | - | 236 |
| conc=8 | - | 304 | 387 |
| conc=16 | - | - | 646 |
| conc=32 | - | 461 | 904 |

- The schedule beats the fixed setting most at high concurrency: 904 against 461 tok/s at conc=32.
  With a fixed 15 draft tokens, about 3.0-3.5 were accepted per step on average under load, so most
  of the long drafts were wasted.
- **The drafter costs KV space.** The pool drops from 1,738,894 to 992,119 tokens, and vLLM lowers
  the context to just under 1M to fit. One full-length request fills the whole pool.
- For the full 1,048,576 context or the larger pool, remove `--speculative-config`. Single-stream
  speed then falls to ~35-38 tok/s.
- VRAM with the model loaded was about 27.2 GB per card, about 109 GB in total.
- Hotspot temperatures were 52-61 °C during the tests.
- There were no amdgpu kernel errors across the three loads.

## Long-context retrieval

A needle test with the shipped drafter schedule, `reasoning_effort: low`, one run per depth, against
the direct container launch:

| Prompt tokens | Result | Time | Prompt tok/s |
|---|---|---|---|
| 28,402 | pass | 7.5 s | - |
| 175,649 | pass | 51.7 s | about 3,400 |
| 704,652 | pass | 344.5 s | about 2,045 |

Nothing deeper was tried, so the last ~290K tokens of the 992,000 window are unchecked. One run per
depth shows that retrieval can work there, not how reliably.

## Smoke checks

All passed with and without the drafter:

- an arithmetic question, with the reasoning in `reasoning` and the answer in `content`;
- a tool call, with correct `tool_calls` and `finish_reason: tool_calls`;
- a solid-colour test image, identified correctly;
- a request with `reasoning_effort: "low"`, accepted.

## Capture sizes: no explicit list

The other vLLM profiles state their graph capture sizes. This one leaves them at vLLM's defaults,
because that is what was measured. The startup logs show that the v0.36.0 defaults are short:

| | Prefill sizes | Decode request sizes | Capture time | Graph memory per GPU |
|---|---|---|---|---|
| No drafter | 11, up to 64 | 1, 2, 4, 8, 16, 24, 32 | 8 s | 0.39-0.59 GiB |
| Drafter, fixed 15 | 51, up to 512 | every size from 1 to 32 | 30 s | 4.12-4.96 GiB |

Capture time and graph memory were not read for the shipped schedule. Its container log is saved
outside the repo. A shorter explicit list might return some graph memory to the KV pool. That has
not been tried.

## Through the router

Loaded through llama-swap v235 from the profile as written, 2026-12-25, one load:

- Healthy in 93 s with a warm compile cache. `llm-prestart` passed with `--need-free-gib 64`.
- Context auto-fit to 967,936, with a KV pool of 968,055 tokens. The canary loads fitted 992,000 and
  996,096, so the fitted context varies between loads. Clients should assume less than 967,936.
- About 26.0 GB of VRAM per card.
- A chat, a streamed chat, a one-image prompt, a tool call and the default-effort reasoning split
  answered correctly. The `glimmer` alias resolved.
- Total output tok/s, same ad-hoc script as above: 86 at conc=1, 410 at conc=8, 925 at conc=32.
- `reasoning_effort` values `none`, `minimal` and `max` return HTTP 400.
- No amdgpu kernel errors.

## Client notes

- `reasoning_effort` takes `low`, `medium`, `high` or `xhigh`. The model's default is `xhigh`, and
  the profile does not change it.
- The model's `generation_config` recommends temperature 1.0, top_p 0.95 and top_k 64. The startup
  log shows vLLM applying these when a request sets none.
- Up to 8 images per prompt. Video is off. The startup log says the drafter gets text-only inputs, so
  it may help less on image prompts.

## Not tested

- Code-task quality, and the repo's benchmark suite
- Retrieval beyond 704,652 prompt tokens, or more than one run per depth
- Vision throughput, and video
- Behaviour over many hours
- `--max-num-seqs` above 32
- The KV margin patch, which is tied to v0.34.0 and is not mounted here
- A decode-band check: `scripts/llmband` has no baseline for this profile
- Host RAM needs. `--need-free-gib 64` is an estimate: 56 + 5.2 GiB of weight files, rounded up
- Fewer than 4 GPUs

## To finish

In rough order:

1. Code-task quality with `bench/codetests`, against `qwen3.8-flash-next-vllm` and `qwen4-35b-code`.
2. The standard `medium-256` sweep and a depth run, so the numbers are comparable with the other
   profiles. The figures here come from the ad-hoc scripts in
   `bench/results/glimmer-1.5-bringup-20261225/`, which point at a side-port canary
   (`127.0.0.1:9234`, model `glimmer-canary`).
3. An explicit capture-size list. The default list took 4-5 GiB per GPU with a fixed 15 draft
   tokens, and that memory comes out of the KV pool.
4. Throughput with images, and a longer soak.
5. `scripts/llmband --model glimmer-1.5-30b --calibrate`.
6. `llmpanel`: it reads only the `mtp` method, so it shows "MTP off" for a DFlash profile.
7. Drop the three patch mounts once a pinned vLLM release contains vllm#75696.
