# llmctl — command reference

`llmctl` is the lifecycle and model management CLI for llmstack.  
It manages llama-swap (the OpenAI-compatible router), model loading, the
llmproxy shim, and log access — all from a single script.

**Install (one-time):**
```bash
ln -sf "$(pwd)/bin/llmctl" ~/.local/bin/llmctl
```

---

## Commands

### `llmctl up`

Start the stack. If the llama-swap binary is not present it is downloaded
automatically from the llama-swap GitHub releases.

```
llmctl up
```

By default the stack has two processes, so that every client on `:8080` goes through
`bin/llmproxy` (tool-call SSE fix, image trimming) without changing its URL:

```
clients ──► llmproxy 0.0.0.0:8080 (front proxy) ──► llama-swap 127.0.0.1:8081 ──► vLLM / llama-server :91xx
```

- Creates missing compile-cache directories (`.vllm-cache/`, `.triton-cache/`). The list comes from
  `config/models.yaml`: every host path inside the repo that a profile mounts on
  `/root/.cache/vllm` or `/root/.triton/cache`. Without them podman refuses to start the
  container. Paths outside the repo and other mounts are never created. If one cannot be
  created, `up` prints a warning and carries on. This runs even when the stack is already up
- Starts llama-swap on `127.0.0.1:8081` (loopback only), writes its PID to
  `~/.local/share/llmstack/llama-swap.pid` and appends its output to `llama-swap.log`
- Polls the router's `/v1/models` for up to 10 s
- Starts `bin/llmproxy --host 0.0.0.0 --upstream http://127.0.0.1:8081 8080`, writes
  `llmproxy-front.pid` and appends to `llmproxy-front.log`, and waits up to 10 s for
  `:8080/v1/models` to answer through it. `0.0.0.0` binds IPv4 and IPv6, so LAN clients
  reach `:8080` exactly as they reached llama-swap before
- Records the layout in `~/.local/share/llmstack/router.json`
  (`{"mode": "proxy", "router_port": 8081, "public_port": 8080}`); every other llmctl
  command reads it to find the router
- Refuses to start (exit 1, nothing launched) if `:8080` or `:8081` is already taken

**If the front proxy fails to start**, `llmctl up` stops llama-swap again, removes the
state file, prints the proxy log path and exits 1. The stack is either fully up or down,
never a router on a loopback port nobody can reach. To run without the proxy, use the
escape hatch below.

**Already running:** `up` is idempotent. If the router is up but the front proxy has died,
`up` restarts only the proxy (the loaded model is untouched). If the running stack was
started without a front proxy (escape hatch, or by an llmctl older than this layout), `up`
leaves it alone and says `llmctl down && llmctl up` is needed to switch layouts.

**Escape hatch:** `LLMSTACK_NO_PROXY=1 llmctl up` is the old layout: llama-swap directly
on `0.0.0.0:8080`, no front proxy. Use it if the proxy misbehaves, or to benchmark the
router with nothing in front of it.

| env var | default | meaning |
|---------|---------|---------|
| `LLMSTACK_NO_PROXY` | unset | `1`/`true`/`yes`/`on`: no front proxy, llama-swap on the public port |
| `LLMSTACK_PORT` | `8080` | public port (front proxy, or llama-swap under the escape hatch) |
| `LLMSTACK_ROUTER_PORT` | `8081` | llama-swap's loopback port behind the front proxy |

llmctl's own calls (`swap`, `unload`, `status`, health waits, `bench`) go to the router
directly on its internal port, so they work even if the front proxy is down.

**Run against the real llama-swap** (v235) on 2026-12-25; `docs/workarounds.md` lists what was
checked. The automated tests use stand-in servers. If something misbehaves, use the escape hatch.

**Throughput through the proxy is not measured.** The front proxy is a threaded Python
process that relays every byte. At high concurrency (32+ streams) a benchmark through
`:8080` may read lower than the router itself delivers, and this has NOT been measured.
`llmctl bench` already targets the router directly. For `bench/*.py` numbers comparable
with `bench/baselines/`, pass `--url http://127.0.0.1:8081/v1/chat/completions`
(or `:8080` under `LLMSTACK_NO_PROXY=1`).

---

### `llmctl down`

Stop the front proxy, then llama-swap.

```
llmctl down
```

- Stops the front proxy first, so clients get a refused connection instead of a run of 502s
- Sends SIGTERM to llama-swap and waits up to 20 s for it to exit
- Removes both PID files and `router.json`
- A PID file whose process is not ours (checked against `/proc/<pid>/cmdline`) is treated
  as stale and removed, never signalled

Does **not** stop individual backend containers — those are stopped by
llama-swap itself as part of its shutdown sequence, or after their TTL elapses.
Does not stop the legacy `:9000` shim (`llmctl proxy-down`).

---

### `llmctl status`

Show running state of both processes, loaded models, and a quick VRAM snapshot.

```
llmctl status
```

Example output (default layout):
```
llama-swap: RUNNING  pid=12345  port=8081 (127.0.0.1, internal)
front proxy: RUNNING  pid=12346  port=8080 → :8081
Loaded models (1):
  • qwen3.8-27b-code

GPU VRAM:
  GPU[0]  : VRAM Total Memory (B): 34208743424
  ...
```

If the front proxy has died, status shows `front proxy: STOPPED` and a warning that
clients on `:8080` cannot reach llama-swap; `llmctl up` restarts it. Under the escape hatch
the first line reads `llama-swap: RUNNING  pid=12345  port=8080  (no front proxy)`.

---

### `llmctl list`

List the profiles in `config/models.yaml` that can run on this machine's hardware
(judged from each profile's `metadata.requires`, see `llmctl hw`). Marks currently
loaded models with `*`. If any profiles were hidden because the GPU count or host RAM
is too small, a final line says how many.

```
llmctl list            # supported profiles only
llmctl list --all      # every profile; unsupported ones are marked with the reason
```

Example output (`LLMSTACK_GPU_COUNT=2`):
```
Profiles (11)  [* = loaded]:
  qwen3.8-27b-code  (aliases: qwen3.8, 27b-3.8, qwen3.8-27b)
  qwen3.8-27b-think  (aliases: 27b-think)
  ...
  gemma4-26b-fp8  (aliases: gemma4-fp8, gemma4-fast-vllm)
5 profile(s) hidden (need more GPUs/RAM): use 'llmctl list --all' to show them
```

With `--all`:
```
  qwen3.8-flash-next-vllm  (aliases: flash-next-vllm)  [UNSUPPORTED: needs gpus [4], detected 2]
  qwen3.8-flash-next-vllm-text  (aliases: flash-next-vllm-text)  [UNSUPPORTED: needs gpus [4], detected 2]
  qwen4-35b-code  (aliases: qwen4, qwen4-35b)  [UNSUPPORTED: needs gpus [4], detected 2]
  glimmer-1.5-30b  (aliases: glimmer, muse-glimmer)  [UNSUPPORTED: needs gpus [4], detected 2]
  gemma4-26b-a4b  (aliases: gemma4-vllm, gemma4-concurrent)  [UNSUPPORTED: needs gpus [4], detected 2]
```

If hardware detection is unavailable, `list` shows every profile exactly as before
(see "Hardware awareness and fail-open" below).

---

### `llmctl hw [--json]`

Show the detected hardware and which profiles it can run.

```
llmctl hw
LLMSTACK_GPU_COUNT=2 llmctl hw          # simulate a 2-GPU rig
llmctl hw --json                        # {hw, profiles:{name:{ok,tp_or_split,estimate,reasons,requires}}}
```

Example output (`LLMSTACK_GPU_COUNT=2`):
```
GPUs:      2 (override)
VRAM/GPU:  unknown
Host RAM:  188 GiB
Note:      GPU count overridden (LLMSTACK_GPU_COUNT / --gpu-count); simulation only

PROFILE                  OK  USES     EST         REASONS
qwen3.8-27b-code         OK  TP2
...
qwen3.8-flash-next       OK  split 2
qwen3.8-flash-next-vllm  NO  -                    needs gpus [4], detected 2
qwen4-35b-code           NO  -                    needs gpus [4], detected 2
glimmer-1.5-30b          NO  -        (estimate)  needs gpus [4], detected 2
gemma4-26b-q8            OK  split 2
```

- `USES` is what `scripts/configure` would pick: `TP<n>` (vLLM tensor-parallel size, the
  largest listed `gpus` entry that fits) or `split <n>` (llama-server `min_gpus` profiles).
- `(estimate)` means the profile's requirements were derived, not measured on this rig.
- GPU/RAM detection and the checks are `scripts/llmhw.py`; sources are `sysfs`, `rocm-smi`
  or `override`. `VRAM/GPU` is unknown for an override.
- Exit code 1 if the GPU count could not be detected (a warning explains why), else 0.
  If `scripts/llmhw.py` loads but finds no GPU count, `--json` still prints the full
  report with `ok` true for everything. If `scripts/llmhw.py` cannot be loaded (or
  detection raises), `--json` prints `{"hw": null, "profiles": {}}`, plain `hw` prints
  nothing but the `llmctl: warning: ... cannot report hardware` line on stderr, and
  both exit 1.

---

### `llmctl swap [--force] <profile>`

Load a model profile and wait until it is ready to serve requests.

```
llmctl swap qwen3.8-27b-code
llmctl swap --force gemma4-26b-a4b     # skip the hardware check
```

If the profile (or the profile an alias resolves to) declares `metadata.requires` that this
machine does not meet, the swap is **refused with exit code 2** before the router is
contacted. The message names the unmet requirement(s), the detected hardware, a warning
that the profile will probably fail to start, and the override. If the requirement is an
`estimate` (see `llmctl hw`) the message says so, since the verdict is then a best guess.
The last line appears only when the GPU count is a simulated one (`LLMSTACK_GPU_COUNT` /
`--gpu-count`):

```
llmctl: 'gemma4-vllm' (profile 'gemma4-26b-a4b') does not meet its hardware requirements:
  - needs gpus [4], detected 2
Detected: 2 GPUs (override), 188 GiB host RAM
This profile will probably fail to start (out of memory or an invalid tensor-parallel size).
Run 'llmctl hw' to see what fits, or 'llmctl swap --force gemma4-26b-a4b' to try anyway (a failed start can leave the router waiting on a slow health check).
LLMSTACK_GPU_COUNT / --gpu-count only simulate a different rig; unset them to use the real hardware.
```

`--force` skips the refusal and runs the swap, adding a warning on stderr
(`warning: --force: '<profile>' does not meet its requirements (<reasons>); expect the
start to fail`). Expect it to fail: the container can run out of memory or reject the
tensor-parallel size, and a failed start can leave the router waiting on a slow health
check. A profile with no `requires` block, a name that is
not in `config/models.yaml` (the router decides), or a failed hardware detection are all
allowed.

- Sends a warm-up chat completion request (max_tokens=1) which causes
  llama-swap to start the backend container
- Blocks until the container is healthy and responds (2100 s timeout, a ceiling rather than the
  expected wait)
- **First boot** on a new machine is a cold compile: 142–217 s measured on v0.34.0. Run
  `llmctl logs <profile>` to watch progress and wait for "Application startup complete."
  Later starts use the cached compilation (`.vllm-cache/`) and took 70–147 s.
- GGUF cold start: ~5 s (35B) or 90–180 s (122B, first disk read)

**Aliases work:** `llmctl swap qwen3.8` is equivalent to
`llmctl swap qwen3.8-27b-code` if `qwen3.8` is listed as an alias.

---

### `llmctl unload`

Unload all running model backends without stopping llama-swap itself.

```
llmctl unload
```

- Calls `GET /unload` on llama-swap, which stops all backend containers
- llama-swap (and the front proxy) remain running and ready for the next `swap`
- Use this to free VRAM for other workloads (LM Studio, rocm benchmarks,
  compute tasks) without a full `down`/`up` cycle

---

### `llmctl pick [--all]`

Interactive model picker. Uses `fzf` if installed, falls back to a numbered
list. Like `llmctl list`, it offers only profiles this hardware can run; `--all`
includes the rest, tagged `[unsupported on this hardware]`. Picking a tagged profile is
always refused with the `swap` message (the picker cannot pass `--force`); to load one
anyway run `llmctl swap --force <id>`.

```
llmctl pick
llmctl pick --all
```

With `fzf`:
```
Load model ›  qwen3.8-27b-code
              qwen3.8-27b-think
              ...
```

Without `fzf`:
```
Available profiles:
   1) qwen3.8-27b-code
   2) qwen3.8-27b-think
   ...
Select [number]:
```

After selection, calls `llmctl swap` on the chosen profile.

---

### `llmctl logs [profile]`

Tail logs.

```bash
# Tail the llama-swap process log (model routing, start/stop events)
llmctl logs

# Tail a specific model's container log (vLLM or llama-server output)
llmctl logs qwen3.8-27b-code

# Tail the front proxy's log (startup, tracebacks)
llmctl logs proxy
```

Without a profile argument, tails `~/.local/share/llmstack/llama-swap.log`
via `tail -f`.

With a profile, looks for a running podman container named:
- `llmstack-vllm-<profile>` (vLLM backends)
- `llmstack-llama-<profile>` (llama-server backends)

Tails it with `podman logs -f`.

---

### `llmctl bench [profile]`

Run the concurrent benchmark against a loaded profile.

```
llmctl bench qwen3.8-27b-code
```

Wraps `bench/concurrent_bench.py`. Prints aggregate tok/s, TTFT, and per-GPU VRAM.
A profile this hardware cannot run is refused with the same exit-2 message as `swap`
(the router would otherwise load it by name); `llmctl bench --force <profile>` skips that check.
Used to establish throughput baselines and detect regressions after config changes.
It targets the router's internal port directly (`--url http://127.0.0.1:8081/...` in the
default layout), so its figures stay comparable with `bench/baselines/` and do not include
the front proxy.

For a full sweep across all prompt sizes and concurrency levels:
```bash
python3 bench/concurrent_bench.py \
  --model qwen3.8-27b-code \
  --sweep 1,2,4,8,16 \
  --prompt all \
  --no-thinking \
  --url http://127.0.0.1:8081/v1/chat/completions \
  --save bench/baselines/qwen3.8-27b-code-$(date +%Y%m%d).json
```

The `--url` above reaches llama-swap directly. Without it, `bench/*.py` scripts default to
`:8080`, which is now the front proxy: they still work, but throughput through a Python
proxy at 32+ streams has not been measured and may read lower.

---

### `llmctl proxy-up`

Start the legacy `llmproxy` shim on port 9000.

**Usually unnecessary now:** `llmctl up` already puts the same proxy in front of llama-swap
on `:8080`. Keep `proxy-up` for clients still configured for `:9000`, or for running the
proxy alongside an escape-hatch (`LLMSTACK_NO_PROXY=1`) stack.

```
llmctl proxy-up
```

`llmproxy` is a workaround for a vLLM streaming bug where `function.name` is
sent as `null` in tool-call SSE chunks, breaking `@ai-sdk/openai-compatible`
clients (OpenCode). The proxy intercepts SSE streams and restores the name
from earlier chunks.

- Starts `bin/llmproxy` as a background process on `127.0.0.1:9000`
  (`LLMPROXY_HOST` changes the bind address)
- Forwards to wherever the router actually listens: `127.0.0.1:8081` in the default
  layout, `:8080` under the escape hatch (read from `router.json`). It does not chain
  through the front proxy
- Writes PID to `~/.local/share/llmstack/llmproxy.pid`
- Appends log to `~/.local/share/llmstack/llmproxy.log`

Clients can use `http://localhost:8080/v1` (front proxy) or `http://localhost:9000/v1`.

The proxy also trims chat requests that carry more images than the target profile accepts
(`--limit-mm-per-prompt` or `--language-model-only`). It keeps the newest images and replaces
older ones with a text note, instead of letting vLLM return a 400. In the default layout
this applies on `:8080` too. Opt out with `LLMPROXY_TRIM_IMAGES=0` in the environment of
`llmctl up` (front proxy) or `llmctl proxy-up` (shim).

Images are dropped in batches of `S` (default `max(1, L // 2)` for a limit `L`; override with
`LLMPROXY_IMAGE_TRIM_STEP`, and `1` restores keep-exactly-`L`), so a trimmed request keeps
between `L - S + 1` and `L` images. Batching keeps the early prompt unchanged for `S - 1` of
every `S` turns that add an image. That is meant to let vLLM's prefix cache keep hitting on deep
conversations instead of re-prefilling for minutes. The effect on cache hits has not been measured.

See `docs/workarounds.md` for full context and removal instructions.

---

### `llmctl proxy-down`

Stop the llmproxy shim.

```
llmctl proxy-down
```

---

### `llmctl proxy-status`

Show llmproxy state.

```
llmctl proxy-status
```

Example output:
```
llmproxy: RUNNING  pid=23456  port=9000 → http://127.0.0.1:8081
```

---

## Hardware awareness and fail-open

`llmctl hw`, `list`, `pick` and `swap` use `scripts/llmhw.py` (the same module as
`scripts/configure`) to detect GPUs / host RAM and to evaluate each profile's
`metadata.requires` (schema: `config/CLAUDE.md`). The module is located relative to the real
path of `llmctl`, so symlinks and other working directories are fine.

| Control | Effect |
|---------|--------|
| `LLMSTACK_GPU_COUNT=N` | Treat the machine as having N GPUs (source `override`). For simulating smaller rigs and testing; it does not change what is really installed, so a swap that passes the check can still fail at container start. |
| `--gpu-count N` | Same, as a global flag in any position (`llmctl --gpu-count 2 list`); wins over the env var. |
| `llmctl swap --force` | Skip the swap refusal. The profile will probably fail to start. |

**Fail open:** hardware checks never block or crash llmctl. If `scripts/llmhw.py` cannot be
loaded, detection raises, or no GPU count can be detected, `list`, `pick` and `swap` behave
exactly as before this feature (all profiles shown, any swap allowed) and print one short
`llmctl: warning: ...` line on stderr. An unusable `LLMSTACK_GPU_COUNT` value is warned
about and ignored. `llmctl hw` has nothing to show without detection and exits 1.

`scripts/configure` hides unsupported profiles from `/v1/models` with an `unlisted: true
# llmstack:auto` line; `llmctl list` / `pick` / `swap` apply the same `llmhw` verdict
(hidden from the lists, refused by `swap` without `--force`). The llmctl verdict comes
only from `metadata.requires`: a hand-written `unlisted: true` or `false` does not change
it.

---

## State files

| File | Purpose |
|------|---------|
| `~/.local/share/llmstack/llama-swap.pid` | llama-swap process ID |
| `~/.local/share/llmstack/llama-swap.log` | llama-swap stdout/stderr |
| `~/.local/share/llmstack/router.json` | Layout of the running stack (`mode`, `router_port`, `public_port`); absent means a stack from an older llmctl (llama-swap on `:8080`) |
| `~/.local/share/llmstack/llmproxy-front.pid` | front proxy (`:8080`) process ID |
| `~/.local/share/llmstack/llmproxy-front.log` | front proxy stdout/stderr |
| `~/.local/share/llmstack/llmproxy.pid` | legacy `:9000` shim process ID |
| `~/.local/share/llmstack/llmproxy.log` | legacy `:9000` shim stdout/stderr |
| `~/.local/share/llmstack/llmproxy-debug.log` | both proxies' debug trace (tool-call fixes, image trims) |
| `~/.local/bin/llama-swap` | llama-swap binary (auto-downloaded) |

---

## Troubleshooting

| Symptom | Action |
|---------|--------|
| `up` hangs past 10 s | Check `llama-swap.log`; confirm GPUs are free (`rocm-smi`) |
| `swap` times out | The limit is 2100 s, far above a cold first start on v0.34.0 (142–217 s measured); run `llmctl logs <profile>` to see what is stuck. |
| `swap` exits 2 "does not meet its hardware requirements" | The profile's `metadata.requires` is not met (`llmctl hw` shows why). Unset `LLMSTACK_GPU_COUNT` if you set it for a simulation; use `--force` only to knowingly override |
| A profile is missing from `list` | Hidden for this hardware; `llmctl list --all` shows it with the reason |
| `swap` returns no response | `llmctl logs <profile>` to see backend errors |
| `up` says port(s) already in use | Another process is on 8080 or 8081 (often a side llama-swap); `ss -ltnp 'sport = :8081'` to identify. Side routers belong on another port, e.g. 8082 |
| `up` says the front proxy failed to start | Read `llmproxy-front.log`; llama-swap was stopped again. `LLMSTACK_NO_PROXY=1 llmctl up` runs without it |
| Clients on 8080 get `502` with `"type": "llmproxy_error"` | The front proxy cannot reach llama-swap; `llmctl status`, then `llmctl down && llmctl up` |
| `status` shows `front proxy: STOPPED` | `llmctl up` restarts it without touching the loaded model |
| `unload` no-ops silently | Nothing was loaded; llama-swap returns OK regardless |
| `llmproxy` (`proxy-up`) fails to start | Check that `bin/llmproxy` exists and Python 3 is available; `llmctl logs proxy` for the front proxy |
| Container not found in `logs` | Profile uses a fixed container name (e.g. 122B GGUF); check `podman ps` |
