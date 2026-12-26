# Muse Glimmer 1.5 on vLLM v0.36.0: backport of vllm-project/vllm#75696

`glimmer-1.5-30b` in `config/models.yaml` bind-mounts these three files over the pinned image
`docker.io/vllm/vllm-openai-rocm:v0.36.0`. No other profile uses them. They are Python only, and
nothing compiled is changed.

**Why it is needed.** v0.36.0 was released on 2026-12-25, but its release branch was cut before
upstream merged Glimmer 1.5 support (vllm#75696, 2026-12-21). The image has the older
`muse_glimmer` model file and the Muse parsers, without the 1.5 changes.

**How it was made.** The PR changes three non-test files. All three are byte-identical in v0.36.0
and in the PR's parent commit (`b7ea27e9813d1e0e63ca8918268dd2a13e8398ec`), so the files from the
merge commit (`db427dc2d09f1f655bbf4bd5ef5b84e1c4cdd6d9`) are used verbatim. No hunk was adapted
by hand.

Bring-up evidence and measurements: `docs/glimmer-1.5-bringup.md`.

## Layout

- `orig/vllm/...`: the files as shipped in v0.36.0.
- `patched/vllm/...`: what is mounted, verbatim from the merge commit.
- `glimmer15-backport.diff`: `diff -u orig patched`, one section per file.

## Mounted files (3, all `:ro`)

Mount target: `/usr/local/lib/python3.14/dist-packages/<path>`. This image has Python **3.14**; the
v0.34.0 image has 3.12. A mount left on the 3.12 path shadows nothing and gives no error.

| File | Status | Notes |
|------|--------|-------|
| `vllm/model_executor/models/muse_glimmer.py` | verbatim | The 1.5 vision and video changes. Video is disabled in the profile. |
| `vllm/reasoning/muse_reasoning_parser.py` | verbatim | Treats the `commentary` channel as user-visible content, joins several content blocks, and counts reasoning tokens for Glimmer. |
| `vllm/tool_parsers/muse_glimmer_tool_parser.py` | verbatim | Accepts `commentary` as a content recipient, not a tool name. |

## Not mounted, and why

| Upstream change | Why |
|-----------------|-----|
| The PR's two test files (`tests/entrypoints/unit_tests/tool_use/test_muse.py`, `tests/models/multimodal/generation/test_muse_vision_encoders.py`) | Not part of the serving path. |
| vllm#76086, the later performance PR | 21 files, aimed at MI350-class cards. Not backported. |

## Rules

- **v0.36.0 only.** Each mounted file replaces a whole module. On another image it would silently
  revert unrelated upstream changes. `tests/test_configure.py` fails if the image and the directory
  name disagree.
- **Mount all three or none.** The model file and the two parsers come from one upstream change and
  were only tested together.
- **Drop it** when a pinned release that contains vllm#75696 is adopted.
- **Do not add the v0.34.0 patches here.** The KV margin patch
  (`../vllm-v0.34.0/extensible_kv_cache.py`) replaces a v0.34.0 module and has not been ported.
