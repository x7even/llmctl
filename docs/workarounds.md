# Known issues and workarounds

---

## vLLM streaming tool calls — null function name

**Status:** Active workaround in place. Remove `llmproxy` once fixed upstream.

### Symptom

OpenCode (and any client using `@ai-sdk/openai-compatible`) raises:

```
Expected 'function.name' to be a string.
```

when the model tries to call a tool (e.g. reading a file, running glob).

### Root cause

The OpenAI SSE spec for streaming tool calls says follow-on argument chunks
should **omit** the `name` field entirely. vLLM instead sends it explicitly
as `null`:

```jsonc
// First chunk — correct, name is present
{"delta": {"tool_calls": [{"function": {"name": "read_file", "arguments": ""}}]}}

// Follow-on chunks — vLLM sends null instead of omitting the field
{"delta": {"tool_calls": [{"function": {"name": null, "arguments": "\"/tmp\""}}]}}
```

`@ai-sdk/openai-compatible` validates each chunk strictly and fails on `null`.

Non-streaming requests (`"stream": false`) are unaffected — vLLM correctly
omits the name there.

### Workaround: llmproxy shim

`bin/llmproxy` is a thin HTTP proxy that intercepts SSE streams and deletes
the `"name": null` field before forwarding to the client.

**It is the front door by default.** `llmctl up` runs it on `0.0.0.0:8080` with llama-swap
behind it on `127.0.0.1:8081`, so every client on `:8080` gets this fix (and the image trim
below) without changing its URL:

```
clients :8080 → llmproxy (front proxy) → llama-swap 127.0.0.1:8081 → vLLM :910x
```

PID file: `~/.local/share/llmstack/llmproxy-front.pid`
Log file: `~/.local/share/llmstack/llmproxy-front.log` (`llmctl logs proxy`)

`LLMSTACK_NO_PROXY=1 llmctl up` restores the old layout (llama-swap directly on `:8080`, no
proxy). The legacy shim on `:9000` still exists for clients configured for it, and forwards
to wherever the router listens:

```bash
llmctl proxy-up       # start the shim on :9000
llmctl proxy-down     # stop it
llmctl proxy-status   # check state
```

PID file: `~/.local/share/llmstack/llmproxy.pid`
Log file: `~/.local/share/llmstack/llmproxy.log`

Since everything on `:8080` now passes through it (llmpanel, the llama-swap web UI and its
log/event streams, benches), the proxy is a general pass-through: any method, any status
and body unchanged, streams relayed as they arrive, redirects passed to the client, a client
disconnect closed through to the upstream. The SSE rewrite applies only to
`POST .../chat/completions`; llama-swap's own streams pass through byte for byte. If it
cannot reach llama-swap it answers `502` with `{"error": {"type": "llmproxy_error", ...}}`.

**The front-proxy layout was run against the real llama-swap** (v235) on 2026-12-25. The automated
tests use stand-in servers. What was checked live, through `:8080`:

- `/v1/models` listed all 15 profiles, on loopback and on the LAN address. `/` returned 302;
  `/ui/`, `/running`, `/health` and `/logs/stream` returned 200.
- `qwen4-35b-code` loaded in 189 s with a cold compile cache. A non-streaming chat, a streaming
  chat (first chunk after 1.5 s) and a one-image prompt were all answered correctly.
- An 11-image conversation, against a limit of 8, returned 200 both streaming and
  non-streaming. The proxy logged `had=11 kept=7 limit=8 step=4`.
- `llmctl status` and `llmpanel --status` reported the loaded model and the two processes.

Not checked: llmpanel's interactive TUI through the proxy, and the two unmeasured costs below
(throughput at high concurrency, and what batched trimming does for prefix-cache hits).

The way back is `LLMSTACK_NO_PROXY=1 llmctl up`, after `llmctl down`.

**Throughput through it is not measured.** It is a threaded Python process relaying every
byte; at 32+ concurrent streams a benchmark through `:8080` may read lower than the router
delivers. Benchmarks meant to be comparable with `bench/baselines/` should target the router
directly: `--url http://127.0.0.1:8081/v1/chat/completions` (`:8080` under
`LLMSTACK_NO_PROXY=1`). `llmctl bench` already does.

### Removing the workaround

When vLLM fixes the null serialisation (check release notes for "tool_call
streaming" or "SSE null name"), do the following:

1. Check the image-trim workaround below is no longer needed either: the same proxy
   provides it, so removing the proxy brings the image-count 400s back
2. Run the stack with `LLMSTACK_NO_PROXY=1 llmctl up` (or make that the default in
   `bin/llmctl`), and `llmctl proxy-down`
3. In `~/.config/opencode/opencode.json`, change `baseURL` port from `9000`
   back to `8080` if it still points at the shim
4. The `bin/llmproxy` file and `proxy-*` llmctl commands can then be removed

### Upstream tracking

Search vLLM issues: `tool_call name null streaming`
Repo: https://github.com/vllm-project/vllm/issues

---

## Too many images in one prompt — llmproxy trims older images

### Symptom

vLLM rejects a chat request that carries more images than the profile allows:

```
400 {"message":"At most 4 image(s) may be provided in one prompt. (parameter=image)", ...}
```

The limit comes from the profile's `--limit-mm-per-prompt '{"image": N, ...}'`
(`qwen3.8-flash-next-vllm`: 4, `qwen4-35b-code` and `glimmer-1.5-30b`: 8). A profile served with
`--language-model-only` (`qwen3.8-flash-next-vllm-text`) rejects any image. Agent harnesses
stop on that 400, and in a long multi-turn chat images pile up in history until the
limit trips, even though only the latest one or two matter.

### Workaround: llmproxy trims the request

For `POST /v1/chat/completions`, `bin/llmproxy` counts image content parts
(`image_url`, `input_image`, `image`) across all messages. It then looks up the request's
`model` in `config/models.yaml`, by profile name or alias, and reads the limit from that
profile's `cmd`. If the request has more images than that, the proxy keeps the most
recent ones and replaces each older one with a text part:

```
[image omitted by llmproxy: this model accepts at most 4 images per prompt, so older images were dropped]
```

With a limit of 0 every image is replaced, with wording that says the model is text-only.

**The drop boundary moves in batches.** With `n` images, limit `L` and step `S`, the proxy
drops the `ceil((n - L) / S) * S` oldest images (always keeping at least one while `L >= 1`;
`L = 0` still drops them all), so between
`L - S + 1` and `L` images survive. **A trimmed request can carry fewer than `L` images.**
The reason is vLLM's prefix cache. Keeping exactly `L` would turn one more old image into a
note on every turn that adds an image. That changes the prompt early in the history each
time, the prefix cache misses from that point on, and a deep conversation re-prefills
everything after it: on a ~500K-token chat that is 6-7 minutes of silence, long enough for
the client to time out. Batched, the dropped set changes once every `S` new images, so
`S - 1` of every `S` such turns should be able to reuse the cached prefix. That is the design
intent: the effect on prefix-cache hits has not been measured. The rule is stateless (the same
request always trims the same way) and the note text depends only on `L`, so the note never
breaks the cache by itself.

- `S` defaults to `max(1, L // 2)`: 2 for `qwen3.8-flash-next-vllm` (`L = 4`), so a trimmed
  request keeps 3 or 4 images; 4 for `qwen4-35b-code` and
  `glimmer-1.5-30b` (`L = 8`), so they keep 5 to 8.
- Override with `LLMPROXY_IMAGE_TRIM_STEP=<positive int>` in the proxy's environment. Values
  above `L - 1` are clamped to `L - 1` when `L > 1`; an invalid value or one below 1 falls
  back to the default. `LLMPROXY_IMAGE_TRIM_STEP=1` restores the old keep-exactly-`L`
  behaviour. With `L = 1` every step keeps exactly one image.

Message order and every other part are left alone. The proxy logs one line per trimmed
request to its log (`llmproxy-front.log` for the front proxy, `llmproxy.log` for the
`:9000` shim), with the model, `had`, `kept`, `limit` and `step`, and adds the response
header `X-LLMProxy-Images-Dropped: <n>`.

It only acts when it knows the limit. Requests pass through byte-for-byte unchanged in
these cases:
- llama-server/GGUF profiles, vLLM profiles with neither flag, and unknown models
- a body that is not JSON, or a compressed body
- a request already at or under the limit

The config is re-read when its mtime changes, so an edited `models.yaml` takes effect
without restarting the proxy.

- **Opt-out:** start the proxy with `LLMPROXY_TRIM_IMAGES=0` in its environment.
  `llmctl up` and `llmctl proxy-up` pass their environment through, so
  `LLMPROXY_TRIM_IMAGES=0 llmctl up` works (after `llmctl down`). The default is on.
- **Scope:** every client on `:8080` in the default layout, and on the `:9000` shim. Under
  `LLMSTACK_NO_PROXY=1`, or for a client talking to llama-swap's internal port `8081`
  directly, the 400 comes back.
