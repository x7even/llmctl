import json, sys, time, urllib.request, base64, struct, zlib
U = "http://127.0.0.1:9234/v1/chat/completions"
def call(body, timeout=600):
    body = {"model": "glimmer-canary", **body}
    t = time.time()
    r = urllib.request.urlopen(urllib.request.Request(U, json.dumps(body).encode(), {"Content-Type": "application/json"}), timeout=timeout)
    d = json.load(r); return d, time.time() - t
def png(w, h, rgb):
    raw = b"".join(b"\x00" + bytes(rgb) * w for _ in range(h))
    def ch(t, d): return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    return b"\x89PNG\r\n\x1a\n" + ch(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + ch(b"IDAT", zlib.compress(raw)) + ch(b"IEND", b"")
def show(name, d, dt):
    m = d["choices"][0]["message"]; u = d["usage"]
    print(f"== {name}: finish={d['choices'][0]['finish_reason']} prompt={u['prompt_tokens']} completion={u['completion_tokens']} {dt:.1f}s ({u['completion_tokens']/dt:.0f} tok/s wall)")
    print("   content:", repr((m.get("content") or "")[:220]))
    print("   reasoning:", repr((m.get("reasoning") or "")[:120]), "| tool_calls:", json.dumps(m.get("tool_calls"))[:260])
tests = sys.argv[1:] or ["chat", "low", "tool", "image", "speed"]
for t in tests:
    try:
        if t == "chat":
            show("chat (default effort)", *call({"messages": [{"role": "user", "content": "What is 17 * 23? Answer with the number only."}], "max_tokens": 4000}))
        if t == "low":
            show("chat (reasoning_effort=low)", *call({"messages": [{"role": "user", "content": "Name the capital of Australia in one word."}], "max_tokens": 2000, "reasoning_effort": "low"}))
        if t == "tool":
            tools = [{"type": "function", "function": {"name": "get_weather", "description": "Get current weather for a city", "parameters": {"type": "object", "properties": {"city": {"type": "string"}, "unit": {"type": "string", "enum": ["c", "f"]}}, "required": ["city"]}}}]
            show("tool call", *call({"messages": [{"role": "user", "content": "What's the weather in Lisbon in celsius? Use the tool."}], "tools": tools, "max_tokens": 4000}))
        if t == "image":
            b = base64.b64encode(png(96, 96, (220, 20, 20))).decode()
            show("image", *call({"messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/png;base64," + b}}, {"type": "text", "text": "What single colour fills this image? One word."}]}], "max_tokens": 3000}))
        if t == "speed":
            show("speed (long output, low effort)", *call({"messages": [{"role": "user", "content": "Write a detailed 900-word technical explanation of how B-trees handle insertion and node splitting."}], "max_tokens": 1500, "reasoning_effort": "low", "temperature": 0.7}))
    except Exception as e:
        body = e.read().decode()[:400] if hasattr(e, "read") else ""
        print(f"== {t}: FAILED {type(e).__name__} {e} {body}")
