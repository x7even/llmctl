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

```
OpenCode :9000 → llmproxy → llama-swap :8080 → vLLM :910x
```

`~/.config/opencode/opencode.json` points to `:9000` (the proxy).

Managed via llmctl:

```bash
llmctl proxy-up       # start proxy on :9000
llmctl proxy-down     # stop proxy
llmctl proxy-status   # check state
```

PID file: `~/.local/share/llmstack/llmproxy.pid`
Log file: `~/.local/share/llmstack/llmproxy.log`

### Removing the workaround

When vLLM fixes the null serialisation (check release notes for "tool_call
streaming" or "SSE null name"), do the following:

1. `llmctl proxy-down`
2. In `~/.config/opencode/opencode.json`, change `baseURL` port from `9000`
   back to `8080`
3. The `bin/llmproxy` file and `proxy-*` llmctl commands can then be removed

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
(`qwen3.8-flash-next-vllm`: 4). A profile served with `--language-model-only`
(`qwen3.8-flash-next-vllm-text`, `qwen4-35b-code`) rejects any image. Agent harnesses
stop on that 400, and in a long multi-turn chat images pile up in history until the
limit trips, even though only the latest one or two matter.

### Workaround: llmproxy trims the request

For `POST /v1/chat/completions`, `bin/llmproxy` counts image content parts
(`image_url`, `input_image`, `image`) across all messages. It then looks up the request's
`model` in `config/models.yaml`, by profile name or alias, and reads the limit from that
profile's `cmd`. If the request has more images than that, the proxy keeps the N most
recent and replaces each older one with a text part:

```
[image omitted by llmproxy: this model accepts at most 4 images per prompt, so older images were dropped]
```

With a limit of 0 every image is replaced, with wording that says the model is text-only.
Message order and every other part are left alone. The proxy logs one line per trimmed
request to `llmproxy.log`, with the model, `had`, `kept` and `limit`, and adds the response
header `X-LLMProxy-Images-Dropped: <n>`.

It only acts when it knows the limit. Requests pass through byte-for-byte unchanged in
these cases:
- llama-server/GGUF profiles, vLLM profiles with neither flag, and unknown models
- a body that is not JSON, or a compressed body
- a request already at or under the limit

The config is re-read when its mtime changes, so an edited `models.yaml` takes effect
without restarting the proxy.

- **Opt-out:** start the proxy with `LLMPROXY_TRIM_IMAGES=0` in its environment.
  `llmctl proxy-up` passes its own environment through, so
  `LLMPROXY_TRIM_IMAGES=0 llmctl proxy-up` works. The default is on.
- **Scope:** only clients pointed at the proxy port (`:9000`) get this. A client talking to
  llama-swap on `:8080` directly still gets the 400.
