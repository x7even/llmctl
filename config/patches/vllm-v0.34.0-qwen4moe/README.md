# Qwen4-35B-A3B (`qwen4_moe`) on vLLM v0.34.0: Python-only backport of vllm-project/vllm#71659

The `qwen4-35b-code` profile in `config/models.yaml` mounts this backport; no other profile does.
It is the Python glue from upstream PR #71659 that lets the pinned image
`docker.io/vllm/vllm-openai-rocm:v0.34.0` load `Qwen4MoeForConditionalGeneration`
checkpoints. Nothing compiled is changed, and no image was pulled.

**How it works.** The v0.34.0 image already ships the `vllm.models.qwen4_exp` model, which is
the code Flash-Next runs on this rig. Qwen4-35B-A3B is the same family (GDN + QSA layers,
hyper-connections, PLE n-gram embedding, a 1-layer MTP head). The PR therefore does not add a
model. It adds:

- the `qwen4_moe` architecture alias and a config adapter, which rewrites the `model_type`
  values to `qwen4_exp` / `qwen4_exp_text` / `qwen4_exp_vision` so that Transformers 5.22's
  `Qwen4ExpConfig` parses the config;
- the native `qwen4` tokenizer/renderer mode;
- the `qwen4` reasoning parser and tool parser.

Bring-up evidence and measurements: `docs/qwen4-35b-bringup.md`.

## Layout

- `orig/vllm/...`: the files as shipped in v0.34.0. Only modified files appear here.
- `patched/vllm/...`: what is mounted. This includes the four new files.
- `qwen4moe-backport.diff`: `diff -u orig patched`, one section per file. New files are
  diffed against `/dev/null`.

## Mounted files (16, all `:ro`)

Mount target: `/usr/local/lib/python3.12/dist-packages/<path>`. Status key:

- **applied**: the PR hunk, as is.
- **adapted**: the PR hunk, changed by hand to fit this image.
- **new**: a file the PR adds.

| File | Status | Notes |
|------|--------|-------|
| `vllm/config/engram.py` | applied | Engram arch check also accepts `Qwen4MoeForConditionalGeneration` (applied with fuzz 2). |
| `vllm/config/model.py` | adapted | `"qwen4"` added to the `TokenizerMode` Literal and its doc line. `Qwen4MoeForConditionalGeneration` now defaults to `tokenizer_mode="qwen4"`. Hand-ported because the context differed. The Literal entry is not in this PR's diff (upstream's base already widened the type). It was added so the image's `TokenizerMode` type admits the value; whether validation would reject it without the entry was not tested. |
| `vllm/config/vllm.py` | applied (hunk 1 of 2) | Arch list. Hunk 2 skipped: the Qwen4Exp ubatching block it edits does not exist in v0.34.0. |
| `vllm/model_executor/models/config.py` | adapted | Maps `Qwen4MoeForConditionalGeneration` to `Qwen4ExpForConditionalGenerationConfig`. Inserted by hand; the context differed. |
| `vllm/model_executor/models/registry.py` | applied | Alias to `("vllm.models.qwen4_exp", "Qwen4ExpForConditionalGeneration")`. |
| `vllm/parser/engine/registered_adapters.py` | applied | Registers the `qwen4` parser-engine adapter. |
| `vllm/parser/qwen4.py` | new | |
| `vllm/reasoning/__init__.py` | applied | Registers reasoning parser `qwen4`. |
| `vllm/reasoning/qwen4_engine_reasoning_parser.py` | new | |
| `vllm/renderers/chat_utils/chat_message.py` | applied | `normalize_for_jinja`. |
| `vllm/renderers/qwen4.py` | new, adapted | The PR derives from `BaseHfRenderer` and imports `HF_SERVER_OWNED_CHAT_TEMPLATE_KWARGS`. Neither exists in v0.34.0, which failed with an `ImportError` at import. Rebased onto `BaseRenderer`, as the image's own `KimiK3Renderer` is. The server-owned-kwargs filter is dropped with it, so request `chat_template_kwargs` reach the encoder unfiltered, as with every other renderer in this image. |
| `vllm/renderers/registry.py` | applied | Registers the `qwen4` renderer. |
| `vllm/tokenizers/registry.py` | applied | `qwen4` tokenizer mode. |
| `vllm/tool_parsers/__init__.py` | applied | Registers tool parser `qwen4`. |
| `vllm/tool_parsers/qwen4_engine_tool_parser.py` | new | |
| `vllm/transformers_utils/config.py` | adapted | The `qwen4_moe` -> `Qwen4ExpConfig` adapter branch, inserted after the `Gemma4TextConfig` branch and before `qwen3_asr`. The context differed. |

## PR files not mounted, and why

| PR files | Decision | Why |
|----------|----------|-----|
| `csrc/**`, `vllm/_custom_ops.py` (`enable_pdl`), `causal_conv1d.py` PDL refactor | skipped | Compiled code or PDL. The image's compiled ops lack the new argument. Not needed on gfx1201. |
| `vllm/_aiter_ops.py`, `models/qwen4_exp/amd/ops/qsa.py`, `amd/qsa_indexer.py` (`has_prefill` kwarg), `qwen_gdn_linear_attn.py` (FlyDSL fused prefill), `fused_gdn_prefill_post_conv.py`, `fla/ops/__init__.py`, ROCm parts of `qwen_triton_warmup.py`, `gdn_attn.py` (`non_spec_query_lens_cpu`), `gather_initial_states.py` dtype | skipped | AITER / FlyDSL fast paths for gfx950 (MI355X). Every launch here sets `VLLM_ROCM_USE_AITER=0`, and gfx1201 has no AITER. |
| `models/qwen4_exp/nvidia/**`, `cute_dsl/skinny_gemm_plans.py`, `qwen3_next.py` shared-expert hook | skipped | NVIDIA-only paths. The hook is overridden only by the NVIDIA model. |
| `mamba/checkpoint.py`, `spec_decode/rejection_sampler.py`, `fused_gdn_decode_post_conv_mtp.py` (MI355X tiles), `warmup/qwen4_exp_qsa_warmup.py` (nvfp4 / hisparse) | skipped | Performance-only Triton specialisation or other targets. Not needed for correctness. |
| `models/qwen4_exp/amd/mtp.py` | skipped | Compressed-tensors MTP handling. This checkpoint is block FP8. |
| `vllm/distributed/parallel_state.py` | skipped | A data-parallel engram arch check that does not exist in v0.34.0. Matters only with DP > 1. |
| `rust/**`, `docs/**`, `tests/**`, `.buildkite/**` | skipped | Not part of the Python serving path in this image. |

## Rules

- **v0.34.0 only.** Every mounted file replaces a whole module. On any other image it would
  silently revert unrelated upstream changes. Drop it at the next image bump.
- **Mount all 16 files or none.** The registries import the new modules.
- It composes with the KV margin patch (`../vllm-v0.34.0/extensible_kv_cache.py`). The two
  touch disjoint files. One spawn ran both (canary arm `t5-mtp1-kvpatch`): it started, passed
  the correctness probes, and grew the KV pool from 1,150,917 to 1,222,957 tokens. No throughput
  sweep was run on it. See the bring-up doc.
