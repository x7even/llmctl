# llmstack

OpenAI-compatible LLM serving stack for **concurrent agent use**.  
Designed for: Claude Code · OpenCode · MCP testing · agent frameworks · raw API clients.

Reference hardware: 1–4× AMD Radeon AI PRO R9700 (gfx1201, 32 GB each) — `scripts/configure` auto-detects your GPU count and patches the config accordingly. See [Hardware compatibility](#hardware-compatibility) for details.  
Backends: **vLLM 0.34.0** (FP8/AWQ/safetensors, PagedAttention, high concurrency; 0.34.0 is the minimum, older images are emergency rollback only) + **llama-server Vulkan** (GGUF models)  
Router: **llama-swap** — one OpenAI endpoint, models loaded on demand by the `model` field

---

## Prerequisites

Before cloning, confirm these are in place:

- **ROCm installed** — `/dev/kfd` must exist. If `ls /dev/kfd` returns "No such file", install ROCm first: [ROCm installation guide](https://rocm.docs.amd.com/projects/install-on-linux/en/latest/)
- **podman installed** — `which podman`. Rootless podman is assumed throughout.
- **GPU device group membership** — your user must be in the `render` (and optionally `video`) group: `groups | grep render`. If not: `sudo usermod -aG render,video $USER` then log out and back in.
- **Models on disk** — the config expects models at `/mnt/models/llm/`. Adjust the `-v` mount paths in `config/models.yaml` if yours are elsewhere.

The vLLM container image (`docker.io/vllm/vllm-openai-rocm:v0.34.0`) is large (tens of GB) and will be pulled automatically on first `llmctl swap`. `glimmer-1.5-30b` uses a second one, `docker.io/vllm/vllm-openai-rocm:v0.36.0`. Make sure you have the disk space and a reasonable connection before starting.

---

## Quick start

```bash
# 1. Clone and install tools
git clone https://github.com/x7even/llmctl.git ~/ai/llmstack
cd ~/ai/llmstack
ln -sf "$(pwd)/bin/llmctl" ~/.local/bin/llmctl

# 2. Install llmpanel TUI (pre-built binary — no Go required)
curl -fsSL https://raw.githubusercontent.com/x7even/llmctl/master/install-llmpanel.sh | bash

# 3. Configure for your machine (GPU count + absolute paths)
#    This is required — models.yaml ships with __LLMSTACK_DIR__ placeholders
#    that configure replaces with the actual repo path, and patches GPU count.
scripts/configure

# 4. Start the router
llmctl up

# 5. Load a model cmd and wait until ready OR from the TUI using llmpanel
llmctl swap qwen3.8-27b-code
# OR
llmpanel #select a model

# 6. Make a request
curl http://localhost:8080/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{"model":"qwen3.8-27b-code","messages":[{"role":"user","content":"Write a Python quicksort"}]}'

# 7. Open the TUI control panel (optional) to monitor / observe utilization & throughput
llmpanel
```

> **First-boot note:** the first start of a vLLM profile is a cold compile: 142–217 s measured
> on v0.34.0. Compiled artifacts are cached in `.vllm-cache/` and `.triton-cache/`, which
> `llmctl up` creates if they are missing, and warm starts took 70–147 s.
> `glimmer-1.5-30b` runs on a newer image with its own pair, `.vllm-cache-0.36/` and
> `.triton-cache-0.36/`, created the same way.

---

## Client configuration

| Client | Setting |
|--------|---------|
| Claude Code | `ANTHROPIC_BASE_URL=http://localhost:8080/v1` |
| OpenCode | `baseURL: http://localhost:8080/v1` (`:9000`, the legacy shim, still works) |
| Continue.dev | `apiBase: http://localhost:8080/v1` |
| aichat / llm CLI | `--url http://localhost:8080/v1` |
| curl / scripts | `http://localhost:8080/v1/chat/completions` |

> **`:8080` is llmproxy, not llama-swap.** `llmctl up` puts `bin/llmproxy` in front of the
> router, so every client gets its fixes (tool-call SSE names for `@ai-sdk` clients such as
> OpenCode, and trimming of excess images) with no config change. llama-swap itself listens
> on `127.0.0.1:8081`. `LLMSTACK_NO_PROXY=1 llmctl up` restores the old layout. This layout
> was run against the real llama-swap (v235) on 2026-12-25; its throughput cost at high concurrency
> is unmeasured. Image trimming drops the oldest images in batches (`LLMPROXY_IMAGE_TRIM_STEP`;
> off with `LLMPROXY_TRIM_IMAGES=0`). See `docs/workarounds.md`.

---

## Model profiles (ready made)

| Profile | Backend | VRAM | Context | Best for |
|---------|---------|------|---------|---------|
| `qwen3.8-27b-code` | vLLM TP=4 + MTP | ~31 GB + KV | 131K | **Default.** Claude Code, OpenCode, agentic coding; thinking on (medium effort) |
| `qwen3.8-27b-think` | vLLM TP=4 + TRITON_ATTN | ~31 GB + KV | 131K | **The deep-context and agent-fleet profile.** Same weights, no MTP, `--attention-backend TRITON_ATTN` — keeps scaling with concurrency at 16K+, where the MTP default peaks at ~8 streams and then falls back |
| `qwen3.8-27b-fast` | vLLM TP=4 + MTP | ~31 GB + KV | 131K | Thinking off by default — quick answers, bulk work |
| `qwen3.8-flash-next` | llama-server Vulkan | ~81 GB | 262K (2 slots) | Qwen3.8-Flash-Next 125B (6B active), UD-IQ4_XS GGUF; single-user — throughput plateaus early, so for concurrent agents use `qwen3.8-flash-next-vllm` |
| `qwen3.8-flash-next-vllm` | vLLM TP=4 + EP (v0.34.0) | ~19 GB/GPU + ~48 GB pinned host RAM (~96 GB host RAM) | 262K | Same model, W4A16 INT4. Decode scales with concurrency and stays flat all the way out to its full 262K window — the one profile here whose speed barely cares how deep the prompt is. Defaults to medium reasoning effort. Exclusive VRAM; needs all 4 GPUs |
| `qwen3.8-flash-next-vllm-text` | vLLM TP=4 + EP (v0.34.0) | as above | 262K | The same profile without image input, for pure-text fleets. Exclusive VRAM; needs all 4 GPUs |
| `qwen4-35b-code` | vLLM TP=4 + EP + MTP (v0.34.0 + backport) | ~27 GB/GPU + ~42 GB pinned host RAM (~96 GB host RAM) | 1M | Qwen4-35B-A3B FP8 (MoE, ~3B active), thinking on (model default `high`). Its decode rate barely moves with depth, and the native 1,048,576-token window fits in the KV pool. Takes images (8 per prompt; speed with the vision tower loaded is unmeasured). Batches worse than `qwen3.6-35b-code` on short prompts. Runs through a Python-only backport mounted over the v0.34.0 image. Exclusive VRAM; needs all 4 GPUs |
| `glimmer-1.5-30b` | vLLM TP=4 + DFlash drafter (v0.36.0 + backport) | ~27 GB/GPU | 992K | Muse Glimmer 1.5 30B BF16 (dense), thinking on (model default `xhigh`). Takes images (8 per prompt). New: smoke-checked, and needle retrieval passed at up to 705K tokens (one run per depth); code quality is untested (`docs/glimmer-1.5-bringup.md`). Exclusive VRAM; needs all 4 GPUs |
| `qwen3.6-27b-code` | vLLM TP=4 + MTP | ~31 GB + KV | 131K | Previous-generation dense 27B (FP8) — MTP + thinking; fast on short prompts |
| `qwen3.6-35b-code` | vLLM TP=4 + MTP | ~35 GB | 131K | Previous generation (MoE, 3B active) — MTP + thinking |
| `qwen3.6-35b-128k-nomtp` | vLLM TP=4 + TRITON_ATTN | ~35 GB | 131K | Previous-generation MoE (3B active) — thinking, no MTP, and it ships `--attention-backend TRITON_ATTN`, so the deep-context fix in `docs/rdna4-long-context.md` **is** applied: 62 tok/s on a 130K prompt against 2.2 without it, measured on a single stream with no arrivals. Also the second-fastest profile here on short-prompt aggregate |
| `qwen3.6-35b-fast` | vLLM TP=4 | ~35 GB | 262K | Previous generation — thinking disabled by default |
| `gemma4-26b-a4b` | vLLM TP=4, BF16 | ~123 GB | 128K | Highest raw aggregate throughput on short prompts; vision; exclusive VRAM |
| `gemma4-26b-fp8` | vLLM TP=4, FP8 | — | 262K | Long-context Gemma 4 agent serving |
| `gemma4-26b-q8` | llama-server Vulkan | ~32 GB | 32K | Vision-capable; co-loadable |
| `gemma4-12b-q4` | llama-server Vulkan | ~13 GB | 32K | Lightest vision option; co-loadable with any profile |

These are just the profiles the stack ships; you can customize them and add your own. Most are
tuned for concurrent (agentic) workloads. Older Qwen profiles (3.6-35B 32K/64K/512K/AWQ/GGUF,
Qwen3-Coder-30B) were removed and can be restored from git history.

**Aliases** (short names that route to the same profile):

| Alias | Resolves to |
|-------|-------------|
| `qwen3.8`, `qwen3.8-27b`, `27b-3.8` | `qwen3.8-27b-code` |
| `27b-think` | `qwen3.8-27b-think` |
| `27b-fast`, `qwen3.8-nothink` | `qwen3.8-27b-fast` |
| `flash-next`, `qwen3.8-flash` | `qwen3.8-flash-next` |
| `flash-next-vllm` | `qwen3.8-flash-next-vllm` |
| `flash-next-vllm-text` | `qwen3.8-flash-next-vllm-text` |
| `qwen4`, `qwen4-35b` | `qwen4-35b-code` |
| `glimmer`, `muse-glimmer` | `glimmer-1.5-30b` |
| `27b-code`, `qwen3.6-27b` | `qwen3.6-27b-code` |
| `qwen3.6`, `qwen3.6-35b`, `qwen3.6-35b-fp8` | `qwen3.6-35b-code` |
| `35b-nomtp` | `qwen3.6-35b-128k-nomtp` |
| `qwen3.6-fast`, `qwen3.6-nothin` | `qwen3.6-35b-fast` |
| `gemma4`, `gemma4-26b`, `gemma4-moe`, `gemma4-vision` | `gemma4-26b-q8` |
| `gemma4-12b`, `gemma4-small`, `gemma4-fast` | `gemma4-12b-q4` |
| `gemma4-vllm`, `gemma4-concurrent` | `gemma4-26b-a4b` |
| `gemma4-fp8`, `gemma4-fast-vllm` | `gemma4-26b-fp8` |

See `docs/models.md` for benchmark data, architecture details, and tuning notes. Fewer than four GPUs: see `docs/gpu-counts.md`.

---

## Benchmarks

**The stack is now pinned to `v0.34.0`.** The table below is the 2026-10-19 `v0.26.0`
campaign. For the 0.34 figures, see the labelled v0.34.0 table in `CLAUDE.md` and
`docs/upgrade-plan-2026-11.md`. Each is one spawn per profile, 2026-11-25/26, at
`--requests 128`. For example, `qwen3.8-27b-code` reads 456 tok/s at conc=8 and 991 at
conc=32, and `qwen3.6-35b-code` 1563 at conc=32. Two other changes come with 0.34: stock KV
pools are 13-36% smaller, and responses use `reasoning` in place of `reasoning_content`. Three
profiles win most of that pool back with a KV margin patch (a backport of upstream PR #69994 plus
a 1 GiB margin floor): `qwen3.8-27b-code` 891,289 → 1,005,399 tokens, `qwen3.8-flash-next-vllm`
~394K → ~553K, `qwen3.6-35b-code` 1,088,989 → 1,217,331 (Phase 3c of the plan doc; moderate
confidence, few spawns). **Policy since 2026-11-27: v0.34.0 is the minimum for all new work;**
the 0.26 table below is history.

Best-case aggregate decode throughput, run-averaged over each cell.
`concurrent_bench.py --prompt medium-256 --no-thinking`: a 41-word prompt with
the completion capped at 256 tokens, on 4x R9700 (128 GB total) on the pinned
`v0.26.0` image (`qwen3.8-flash-next-vllm` on its nightly pin). One fresh spawn
per profile, six of the seven measured on 2026-10-19 in a single campaign and
each classified with `scripts/llmband` before its sweep.
`qwen3.8-flash-next-vllm` is the exception: that profile gained
`GPU_MAX_HW_QUEUES=1` later the same day, so its row is a separate flagged
spawn, classified before *and* after its sweep.

| Profile | serial | conc=8 | conc=16 | conc=32 | prefill @32 | mean latency @32 |
|---|---|---|---|---|---|---|
| `gemma4-26b-a4b` | 129.2 | 539.9 | 890.8 | **1442.9** | 727 | 3.32 s |
| `qwen3.6-35b-128k-nomtp` | 91.8 | 457.0 | 747.4 | **1198.9** | 553 | 4.15 s |
| `qwen3.6-35b-code` | 109.7 | 302.0 | 584.8 | **1065.7** | 481 | 4.71 s |
| `qwen3.6-27b-code` | 67.7 | 347.3 | 584.6 | **869.5** | 401 | 5.80 s |
| `qwen3.8-27b-code` | 66.0 | 350.4 | 569.4 | **842.7** | 326 | 6.98 s |
| `qwen3.8-27b-think` | 46.3 | 275.1 | 479.8 | **763.1** | 300 | 7.65 s |
| `qwen3.8-flash-next-vllm` | 55.5 | 204.1 | 250.6 | **459.6** | 224 | 10.47 s |

Zero errors on every cell above, at 128 requests per level (8 for the serial
column). `prefill @32` is the whole-batch rate -- the cell's prompt tokens over
its slowest TTFT -- so it shares no denominator with the decode columns and is
not a per-stream speed.

Two rows are far faster than the previous version of this table showed, and the
reason is dating rather than measurement. `gemma4-26b-a4b` (2.30x serial, 1.53x
at conc=32) and `qwen3.6-35b-code` (2.14x serial, 1.12x at conc=32) were last
measured before `GPU_MAX_HW_QUEUES=1` shipped on those two profiles, so they
correctly described a configuration the stack no longer runs. They are
superseded, not wrong. The three carried-over dense rows moved by 0.98-1.03x,
which is to say not at all, and `qwen3.6-35b-128k-nomtp` appears here for the
first time.

`qwen3.8-flash-next-vllm` is the one row to read with care, and its numbers moved
for a reason worth stating: this profile gained `GPU_MAX_HW_QUEUES=1` on
2026-10-19, so the row above is a fresh flagged spawn while the figures it
replaces were measured without the flag.

Read the gain narrowly, and mind how few readings it rests on. Comparing only
cells measured at the same request count (`--requests 128`, since the count
alone moves this cell by a third), **conc=8 is the one that moved**: four
unflagged readings from two spawns give 181.5, then 154.4 / 140.1 / 140.5 on a
second server in that order, against 204.3 and 204.1 from two flagged spawns. So
every flagged reading is above every unflagged one, and the two flagged spawns
agree to 0.1% where the unflagged server drifted 10% downward across three
sweeps -- suggestive that the flag steadies the cell as well as raising it, but
two readings cannot establish that. What earns conc=8 the word "moved" is its
margin against its own spread: 204.1 clears the highest unflagged reading by
12%. **conc=16 and conc=32 do not clear theirs.** At conc=16 four unflagged
spawns give 222.6 / 244.3 / 244.5 / 251.3 and the flagged ones 249.9 / 250.6 --
inside the spread outright. At conc=32 four unflagged spawns give 390.7 / 451.0 /
452.9 / 453.3 and the flagged ones 459.6 / 465.9, which *are* above the unflagged
maximum but by 1.4% and 2.8% against a 16% spread, so that is not a gain anyone
should quote. Serial is flat (55.4-55.6 either way) on spawns that come up
healthy. What the flag is actually for on this profile is
long generations, where it is worth 1.66x, and avoiding a slow spawn -- neither
of which this table measures. Evidence:
[docs/benchmarks.md](docs/benchmarks.md#the-short-prompt-sweep-in-detail).

Two open issues sit behind the one-stream cells. The profile has an intermittent
multi-second **single-stream latency tail** -- three clean cells on one server
agree to 0.2% at ~55.4 tok/s while two others on the same server read 42.90 and
29.6 -- and it has been seen **serving an entire spawn at roughly half rate**
(23.0 tok/s at 2K and 131K, 22.6 on this very sweep's serial cell), in one
unflagged spawn out of five. Those two are plausibly one phenomenon; neither
cause is established. A degraded server is only visible in the one-stream cells,
because that 22.6-serial spawn still turned in 452.9 at conc=32. Run
`scripts/llmband --model qwen3.8-flash-next-vllm` after a cold start: it catches
this.

**These are best-case figures on a 41-word prompt, and that is all they are.** A
prompt that short cannot see the behaviour that dominates real agent work: at
depth the ranking above inverts outright -- `qwen3.8-27b-think` is the slowest profile
here and the fastest by a wide margin from 16K tokens up.

Three further things to know before quoting any cell, each able to move a figure
by more than the gaps between these rows:

- **Aggregate throughput is not responsiveness.** A box can deliver 500 tok/s in
  total while every client reads at 15 and waits two minutes for a first token.
- **Cold and prewarmed are different workloads**, and the gap is large. Never
  compare across them.
- **On this GPU a server's decode band is drawn at spawn.** A profile can come up
  slow and serve its whole life at roughly half speed with nothing in the log to
  say so, so a figure without a band is not a measurement. On
  `qwen3.8-flash-next-vllm` the rate has also been seen changing *mid-process*, in
  both directions, so classify after the run as well as before
  (`scripts/llmband`, `docs/rdna4-decode-bands.md`).

Prefill, per-stream decode, TTFT p90, cold against prewarmed, the full depth x
concurrency grid per profile and the measurements behind those three caveats are
all in **[docs/benchmarks.md](docs/benchmarks.md)**.

### Which profile to use

| If you are | Use | Why |
|---|---|---|
| running agents on deep context (16K+), especially several at once | **`qwen3.8-27b-think`** | scales to 32 streams at 16K and holds up at 130K; the MTP default peaks at ~8 streams at depth and then falls |
| running many agents on short prompts | `qwen3.8-27b-code` | the fastest of the two dense 27B profiles here, though only by 0.9-3.2% — effectively a tie with `qwen3.6-27b-code`. MTP is what earns it: 43% serial and 10% at conc=32 over `qwen3.8-27b-think`, which drops MTP and switches attention backend. `gemma4-26b-a4b`, `qwen3.6-35b-128k-nomtp` and `qwen3.6-35b-code` all beat it on aggregate throughput at conc=32, with far fewer active parameters per token |
| serving one or two clients at very long context | `qwen3.8-flash-next-vllm` | per-stream decode is flat (~55 tok/s) from 4K to 250K |
| after raw short-prompt aggregate | `gemma4-26b-a4b` or `qwen3.6-35b-128k-nomtp` | 1443 and 1199 tok/s at conc=32, the two fastest cells measured here |
| doing vision work | `gemma4-26b-q8` / `gemma4-12b-q4` | the GGUF + mmproj profiles. `qwen3.8-flash-next-vllm` (4 images per prompt), `qwen4-35b-code` (8) and `glimmer-1.5-30b` (8) also take images |

### Where the rest of the data lives

- **[docs/benchmarks.md](docs/benchmarks.md)** — this campaign in full: the three
  caveats, depth x concurrency per profile, prefill as the batch widens, how to
  reproduce any row, and how to read a live `llmpanel` peak against these tables.
- **`docs/benchmark-results-full.md`** — every measured cell, prefill and decode
  together, with P10/P50/P90/peak distributions rather than single figures.
  Generated from `bench/baselines/` by `bench/report_full_table.py`.
- **`docs/models.md`** — per-profile architecture notes and measurement history,
  including the vision profiles this campaign did not re-measure.

---

## CLI reference (`llmctl`)

```
llmctl up                 start llama-swap on 127.0.0.1:8081 + llmproxy on :8080 (auto-downloads binary)
                          LLMSTACK_NO_PROXY=1: llama-swap directly on :8080, no proxy
llmctl down               stop the front proxy and llama-swap
llmctl status             both processes, loaded models, GPU VRAM snapshot
llmctl list [--all]       list profiles this hardware can run [* = loaded]; --all shows every profile
llmctl hw [--json]        detected GPUs / RAM and which profiles fit (LLMSTACK_GPU_COUNT=N simulates)
llmctl swap <profile>     load a model and wait until ready (refuses unsupported ones; --force overrides, expect the start to fail)
llmctl unload             unload all backends, free VRAM (llama-swap stays up)
llmctl pick               interactive fzf / numbered picker
llmctl logs               tail the llama-swap process log
llmctl logs <profile>     tail a model's container log
llmctl logs proxy         tail the front proxy's log
llmctl bench [profile]    run concurrent benchmark (against the router directly)
llmctl proxy-up           start the legacy llmproxy shim on :9000
llmctl proxy-down         stop the legacy shim
llmctl proxy-status       show the legacy shim's state
```

Full reference: [`docs/llmctl.md`](docs/llmctl.md)

### Common workflows

```bash
# Check what's running and VRAM state
llmctl status

# Switch between models
llmctl swap qwen3.8-27b-code     # default: MTP + thinking, best single-stream latency
llmctl swap qwen3.8-27b-think    # no MTP — better for many parallel agents
llmctl swap qwen3.8-27b-fast     # thinking off
llmctl swap flash-next           # Qwen3.8-Flash-Next 125B (GGUF, single user)
llmctl swap flash-next-vllm      # Qwen3.8-Flash-Next 125B (vLLM TP4+EP, concurrent agents)
llmctl swap qwen4                # Qwen4-35B-A3B FP8 (vLLM TP4+EP, MTP, 1M context)
llmctl swap glimmer              # Muse Glimmer 1.5 30B (vLLM TP4, DFlash drafter)
llmctl swap gemma4               # Gemma 4 26B Q8 vision (alias → gemma4-26b-q8)
llmctl swap gemma4-vllm          # Gemma 4 26B BF16 vLLM — highest concurrent tok/s

# Free VRAM without stopping the router
llmctl unload

# Benchmark the loaded model
llmctl bench qwen3.8-27b-code

# Tail model startup logs (useful during first boot)
llmctl logs qwen3.8-27b-code

# Interactive picker (requires fzf)
llmctl pick
```

---

## Terminal control panel (`llmpanel`)

`llmpanel` is a [roctop-style](https://github.com/x7even/roctop) TUI that combines monitoring and control in one
terminal window.
<img width="1457" height="707" alt="image" src="https://github.com/user-attachments/assets/57efccd0-94f4-498e-8d8c-af23cf7c2fdf" />


```bash
llmpanel [--url URL] [--interval DURATION] [--config PATH] [--log PATH] [--gpu-count N]
```

The Models panel applies the same hardware check as `llmctl`: it lists only the profiles this machine can run (from each profile's `metadata.requires`), shows the detected hardware in its header, and `a` toggles a greyed-out view of the rest with the reason. Swapping an unsupported profile is refused; use `llmctl swap --force` to try it anyway.

**Panels** (press `1`–`5` or `Tab` to focus, `f` for fullscreen):

| # | Panel | Shows |
|---|-------|-------|
| 1 | Inference | Active model, running/waiting requests, KV%, decode tok/s, TTFT, prefix hit rate |
| 2 | GPU | Per-GPU VRAM, use%, temperature — colour-coded |
| 3 | Models | Profiles this hardware can run; `▶` cursor, `●` loaded; `Enter`/`s` to swap, `u` to unload, `a` to show the rest |
| 4 | Config | Scrollable YAML for the selected profile; updates as cursor moves |
| 5 | Logs | Live tail of llama-swap log |

**Key bindings:**

| Key | Action |
|-----|--------|
| `Tab` / `Shift+Tab` | Cycle panel focus |
| `1`–`5` | Jump to panel |
| `f` / `Esc` | Toggle fullscreen |
| `↑↓` / `jk` | Navigate model list or scroll Config/Logs |
| `Enter` / `s` | Swap to selected model |
| `u` | Unload all models |
| `a` | Show / hide profiles this hardware cannot run (greyed, with the reason) |
| `p` | Cycle poll interval (500ms → 1s → 2s → 5s → 15s) |
| `r` | Reload models.yaml from disk and re-detect hardware |
| `q` / `Ctrl+C` | Quit |

Build from source: `cd tui && make install`  
Full reference: [`tui/README.md`](tui/README.md)

---

## Adding a new model

**vLLM (safetensors / FP8 / AWQ):**
1. Copy the vLLM template block at the bottom of `config/models.yaml`
2. Set `name:`, the model path in `vllm serve /models/<dir>`, `--served-model-name`, and `--dtype`
3. Include `--cudagraph-capture-sizes 1 2 4 8 16 32` and the `.vllm-cache` / `.triton-cache` volume mounts (already in the template) to keep cold starts fast
4. Adjust `--gpu-memory-utilization` and `--max-num-seqs` as needed
5. `llmctl swap <new-profile>` to load and verify
6. Press `r` in llmpanel to reload the profile list without restarting

**GGUF (llama-server):**
1. Copy the GGUF template block from `config/models.yaml`
2. Set the `-m /models/<path>.gguf` argument
3. For split GGUFs (`-00001-of-0000N`), point at part 1 — llama.cpp auto-discovers the rest

---

## Architecture

```
Clients  ──►  llmproxy 0.0.0.0:8080  ──►  llama-swap 127.0.0.1:8081  ──►  vLLM container    :910x
              (front proxy, default)            (router)            └──►  llama-server      :910x
```

- **llama-swap** runs on the host; one OpenAI endpoint, backends loaded on demand
- Each backend is a rootless podman container with GPU device passthrough
- **llmproxy** is the front door on `:8080`: a transparent pass-through that fixes vLLM SSE
  tool-call streaming for `@ai-sdk` clients and trims excess images. `LLMSTACK_NO_PROXY=1
  llmctl up` runs llama-swap directly on `:8080` instead. Throughput through the proxy at
  high concurrency has **not** been measured and may read lower; benchmark the router
  directly at `http://127.0.0.1:8081/v1/chat/completions` for numbers comparable with
  `bench/baselines/`
- Models swap by `model` field routing; TTL-based auto-unload configurable per profile
- Compilation caches (`.vllm-cache/`, `.triton-cache/`) are mounted into vLLM containers so Inductor kernels survive restarts; `llmctl up` creates any that a profile mounts
- No TLS or auth: `:8080` is reachable from the LAN, as llama-swap was before

---

## Smoke test

```bash
# Checks both backends — slow on first run (cold container pull + model load)
./tests/smoke.sh
```

---

## Troubleshooting

| Symptom | Fix |
|---------|-----|
| Container exits immediately with `invalid argument` | Run `scripts/configure` — `models.yaml` still has `__LLMSTACK_DIR__` placeholders. podman rejects them as invalid volume source paths. |
| `llmctl up` hangs | Check `~/.local/share/llmstack/llama-swap.log` |
| `llmctl swap` times out | The limit is 2100 s, far above a cold first start on v0.34.0 (142–217 s measured), so something is wrong; check `llmctl logs <profile>`. |
| Log shows `exit status 125` | The container failed to start before running. Most likely cause: `/dev/kfd` doesn't exist (ROCm not installed). Run `ls /dev/kfd` — if missing, see [Prerequisites](#prerequisites). Also check `podman images` to confirm the image was pulled. |
| vLLM fails to start | `llmctl logs <profile>`; confirm image exists with `podman images` |
| GGUF model not found | Verify path in `config/models.yaml` matches `/mnt/models/llm/...` |
| GPU not visible in container | Check user is in `video` and `render` groups: `groups` |
| Tool call errors in OpenCode | Check the front proxy is up (`llmctl status`); see `docs/workarounds.md` |
| `Expected 'function.name' to be a string` | Same — the client is bypassing llmproxy (escape hatch, or pointed at `:8081`) |
| `502` with `"type": "llmproxy_error"` | The front proxy cannot reach llama-swap: `llmctl status`, then `llmctl down && llmctl up` |

---

## Hardware compatibility

The containers and config in this repo are built for the **AMD Radeon AI PRO R9700 (gfx1201 / RDNA4)**. **1 to 4 GPUs are supported** — `scripts/configure` auto-detects your count and patches `tensor-parallel-size` and `tensor-split` accordingly and hides profiles that cannot run on your machine. The benchmarks in this repo use 4× R9700 (128 GB total); fewer GPUs reduce throughput and limit which models fit. Here is what each backend requires if you want to adapt it to other hardware:

| Backend | Requirement | Notes |
|---------|-------------|-------|
| **vLLM** | ROCm-compatible AMD GPU | Container image is `vllm/vllm-openai-rocm:v0.34.0` (ROCm 10.0 userspace), or `v0.36.0` for `glimmer-1.5-30b`. Other AMD cards need `HSA_OVERRIDE_GFX_VERSION` set appropriately. NVIDIA requires a CUDA build of vLLM instead. |
| **llama-server (Vulkan)** | Any Vulkan-capable GPU | Works on AMD, NVIDIA, and Intel out of the box. No code changes needed — just point the `-m` path at your GGUF. |
| **llama-swap** | None | CPU-only router; hardware-agnostic. |
| **GPU monitoring** | AMD with `rocm-smi` | `llmpanel` displays `rocm-smi unavailable` gracefully on other platforms. |

### Configuration (required after cloning)

`scripts/configure` must be run once after cloning. It does three things:

1. **Replaces `__LLMSTACK_DIR__`** — `config/models.yaml` ships with this literal placeholder in all volume mount paths. llama-swap executes container commands without a shell, so environment variables like `$HOME` aren't expanded at runtime. `configure` substitutes the placeholder with the absolute path to your repo clone.

2. **Patches GPU count** — auto-detected from sysfs VRAM size (with `rocm-smi` as fallback), or set with `--gpu-count`. What each profile needs is declared in its own `metadata: requires:` block in `config/models.yaml` (`gpus: [2, 4]` for vLLM, `min_gpus: 2` for llama-server, optional `host_ram_gib`; schema in `config/CLAUDE.md`), and `configure` reads it from there.

3. **Hides profiles this machine cannot run** — see [VRAM limits](#configuration-required-after-cloning) below.

```bash
scripts/configure                  # auto-detect GPU count, apply all fixes
scripts/configure --dry-run        # preview the result without writing
scripts/configure --gpu-count 2    # override GPU count (if rocm-smi isn't available)
```

What it adjusts in `config/models.yaml`:

| Setting | What changes |
|---------|-------------|
| `__LLMSTACK_DIR__` | Replaced with the absolute path to this repo (e.g. `/home/alice/ai/llmstack`) |
| `--tensor-parallel-size` | Set to the largest valid TP size (1, 2 or 4) not above your GPU count; TP must divide the model's head counts, so 3 GPUs gives TP2 |
| `--tensor-split` (llama-server) | Set to `1,1,...` matching GPU count (`1` for a single GPU) |
| `--enable-expert-parallel` | Never changed by `configure` |

**VRAM limits** — `qwen3.8-flash-next` (~81 GB) needs at least 2 GPUs (2 work, with no VRAM to spare), and `qwen3.8-flash-next-vllm`, `qwen4-35b-code` and `glimmer-1.5-30b` need all 4. The script reports profiles below their minimum GPU count (or host RAM) as `SKIP`. Their `cmd` stays untouched, but they get an auto-managed `unlisted: true  # llmstack:auto - needs gpus [4], detected 2` line, so llama-swap hides them from `/v1/models`. `llmctl list` / `pick` / `swap` apply the same `scripts/llmhw.py` verdict (hidden from the lists; `llmctl swap` refuses them with exit 2 unless `--force`, and they will probably fail to start). That verdict comes only from `metadata.requires`; a hand-written `unlisted: true` or `false` does not change it. Re-running `configure` on a machine where the profile is supported removes only those marker lines. A hand-written `unlisted:` line is never touched or duplicated. Per-profile behaviour on 3, 2 and 1 GPUs, with measured numbers: `docs/gpu-counts.md`.

---

## Files

```
bin/llmctl               CLI lifecycle manager (Python)
bin/llmpanel             Terminal control panel binary (Go, built from tui/)
bin/llmproxy             Front proxy on :8080: tool-call SSE fix, image trimming (Python)
config/models.yaml       Model profiles — edit here to add/change models
config/templates/        Custom Jinja chat templates (e.g. no-think variant)
containers/vllm/         vLLM Containerfile
containers/llama-server/ llama-server Vulkan Containerfile
tui/                     Go source for llmpanel
docs/llmctl.md           Full llmctl command reference
docs/benchmarks.md       Full benchmark campaign behind the README table (depth, prefill, caveats)
docs/models.md           Model benchmark data and tuning notes
docs/gpu-counts.md       Running with fewer than 4 GPUs (valid TP sizes, per-profile limits)
docs/workarounds.md      Known issues and active workarounds
tests/smoke.sh           Smoke test (both backends)
bench/                   Benchmark scripts and saved baselines
bench/baselines/         Saved benchmark JSON files (one per model/config)
.vllm-cache/             Persistent vLLM Inductor compilation cache (gitignored)
.triton-cache/           Persistent Triton kernel cache (gitignored)
.vllm-cache-0.36/, .triton-cache-0.36/  The same caches for glimmer-1.5-30b (gitignored)
```
