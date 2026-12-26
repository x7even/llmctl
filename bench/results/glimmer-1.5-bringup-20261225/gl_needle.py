import json, sys, time, random, urllib.request
U = "http://127.0.0.1:9234/v1/chat/completions"
random.seed(7)
words = "alpha bravo charlie delta echo foxtrot golf hotel india juliet kilo lima mike november oscar papa quebec romeo sierra tango".split()
for n_lines in [int(x) for x in sys.argv[1:]]:
    code = f"{random.randint(100000, 999999)}"
    pos = int(n_lines * 0.37)
    lines = [f"Log entry {i}: " + " ".join(random.choice(words) for _ in range(14)) + "." for i in range(n_lines)]
    lines[pos] = f"Log entry {pos}: the vault access code is {code}."
    body = {"model": "glimmer-canary", "messages": [{"role": "user", "content": "\n".join(lines) + "\n\nWhat is the vault access code mentioned in the log above? Reply with the six digits only."}], "max_tokens": 3000, "reasoning_effort": "low"}
    t = time.time()
    try:
        d = json.load(urllib.request.urlopen(urllib.request.Request(U, json.dumps(body).encode(), {"Content-Type": "application/json"}), timeout=3000))
        dt = time.time() - t; u = d["usage"]; ans = (d["choices"][0]["message"].get("content") or "").strip()
        print(f"prompt={u['prompt_tokens']:>7} tokens  {dt:6.1f}s  ({u['prompt_tokens']/dt:,.0f} tok/s incl. generation)  answer={ans[:20]!r} expected={code} {'PASS' if code in ans else 'FAIL'}", flush=True)
    except Exception as e:
        print(f"lines={n_lines}: FAILED {type(e).__name__} {e} {e.read().decode()[:300] if hasattr(e,'read') else ''}", flush=True)
