#!/usr/bin/env python3
"""Steady-state decode step rate vs concurrency on the side port.

For each concurrency c: start c streaming /v1/completions with ignore_eos and a long
max_tokens, wait until every stream has produced tokens plus a settle time, then read
the engine's own counters over a fixed window:
  vllm:iteration_tokens_total histogram _count  -> engine steps (one per scheduler step)
  vllm:generation_tokens_total                  -> output tokens
  vllm:spec_decode_num_accepted_tokens_total / num_drafts (if present)
GPU usage (amd-smi -u) and per-thread CPU (top -H) are sampled during the window.
Streams are then closed (server aborts them) before the next level.
"""
import argparse, json, re, subprocess, sys, threading, time
import requests

BASE = "http://127.0.0.1:9234"
MODEL = "qwen4-35b-canary"

WORDS = ("river mountain copper lantern orbit falcon meadow quartz harbor ember "
         "violet canyon signal tundra marble cobalt willow prism glacier thunder").split()


def prompt(i):
    w = " ".join(WORDS[(i * 7 + k) % len(WORDS)] for k in range(24))
    return (f"Story {i}. Write a long, detailed technical essay about distributed systems, "
            f"using these words as section themes: {w}.\n\n")


def metrics():
    t = requests.get(BASE + "/metrics", timeout=10).text
    out = {}
    for line in t.splitlines():
        if line.startswith("#"):
            continue
        m = re.match(r'^(vllm:[a-z_]+)(\{[^}]*\})?\s+([0-9.eE+-]+)$', line)
        if not m:
            continue
        name, val = m.group(1), float(m.group(3))
        if name.endswith("_created"):
            continue
        out[name] = out.get(name, 0.0) + val
    return out


class Stream(threading.Thread):
    def __init__(self, i, max_tokens):
        super().__init__(daemon=True)
        self.i, self.max_tokens = i, max_tokens
        self.chunks = 0
        self.stop = False
        self.err = None

    def run(self):
        body = {"model": MODEL, "prompt": prompt(self.i), "max_tokens": self.max_tokens,
                "ignore_eos": True, "stream": True, "temperature": 0.0}
        try:
            with requests.post(BASE + "/v1/completions", json=body, stream=True, timeout=600) as r:
                for line in r.iter_lines():
                    if self.stop:
                        break
                    if line.startswith(b"data: ") and line != b"data: [DONE]":
                        self.chunks += 1
        except Exception as e:  # noqa
            self.err = repr(e)


def amd_usage():
    try:
        t = subprocess.run(["amd-smi", "metric", "-u"], capture_output=True, text=True, timeout=20).stdout
    except Exception:
        return None
    gfx = [int(x) for x in re.findall(r"GFX_ACTIVITY:\s+(\d+)", t)]
    umc = [int(x) for x in re.findall(r"UMC_ACTIVITY:\s+(\d+)", t)]
    return {"gfx": gfx, "umc": umc}


def top_threads(seconds):
    t = subprocess.run(["top", "-H", "-b", "-n", "2", "-d", str(seconds), "-w", "200"],
                       capture_output=True, text=True).stdout
    parts = t.split("\ntop - ")
    last = parts[-1].splitlines()
    rows = []
    hdr = False
    for line in last:
        if line.strip().startswith("PID"):
            hdr = True
            continue
        if hdr and line.strip():
            f = line.split(None, 11)
            if len(f) >= 12:
                try:
                    cpu = float(f[8])
                except ValueError:
                    continue
                if cpu >= 5.0:
                    rows.append({"tid": f[0], "cpu": cpu, "cmd": f[11][:40]})
    return rows[:25]


def level(c, window, settle, max_tokens):
    ss = [Stream(i + c * 1000, max_tokens) for i in range(c)]
    for s in ss:
        s.start()
    t0 = time.time()
    while any(s.chunks < 3 for s in ss):
        if time.time() - t0 > 300:
            break
        if any(s.err for s in ss):
            break
        time.sleep(0.2)
    time.sleep(settle)
    m0, ch0, t_a = metrics(), [s.chunks for s in ss], time.time()
    usage = []
    topres = {}
    th = threading.Thread(target=lambda: topres.setdefault("t", top_threads(max(2, window // 2))))
    th.start()
    end = t_a + window
    while time.time() < end - 1:
        u = amd_usage()
        if u:
            usage.append(u)
        time.sleep(1.0)
    while time.time() < end:
        time.sleep(0.05)
    m1, ch1, t_b = metrics(), [s.chunks for s in ss], time.time()
    th.join()
    for s in ss:
        s.stop = True
    dt = t_b - t_a
    d = lambda k: m1.get(k, 0) - m0.get(k, 0)
    steps = d("vllm:iteration_tokens_total_count")
    toks = d("vllm:generation_tokens_total")
    res = {
        "conc": c, "window_s": round(dt, 2),
        "engine_steps": steps, "engine_steps_per_s": round(steps / dt, 2) if dt else None,
        "step_ms": round(1000 * dt / steps, 2) if steps else None,
        "gen_tokens": toks, "gen_tok_per_s": round(toks / dt, 1),
        "tokens_per_stream_step": round(toks / steps / c, 3) if steps else None,
        "client_chunks_per_s_per_stream": round(sum(b - a for a, b in zip(ch0, ch1)) / c / dt, 2),
        "spec_drafts": d("vllm:spec_decode_num_drafts_total"),
        "spec_accepted": d("vllm:spec_decode_num_accepted_tokens_total"),
        "iteration_tokens_sum": d("vllm:iteration_tokens_total_sum"),
        "running_end": m1.get("vllm:num_requests_running"),
        "stream_errors": [s.err for s in ss if s.err],
        "gfx_mean": [round(sum(u["gfx"][g] for u in usage) / len(usage), 1) for g in range(4)] if usage else None,
        "umc_mean": [round(sum(u["umc"][g] for u in usage) / len(usage), 1) for g in range(4)] if usage else None,
        "top_threads": topres.get("t"),
    }
    # let the aborts drain
    t0 = time.time()
    while time.time() - t0 < 60:
        if metrics().get("vllm:num_requests_running", 0) == 0:
            break
        time.sleep(0.5)
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--levels", default="1,2,4,8,16,32")
    ap.add_argument("--window", type=int, default=20)
    ap.add_argument("--settle", type=float, default=4.0)
    ap.add_argument("--max-tokens", type=int, default=6000)
    ap.add_argument("--out", required=True)
    ap.add_argument("--profile-at", default="", help="comma list of levels at which to call /start_profile")
    ap.add_argument("--profile-iters", type=int, default=12)
    a = ap.parse_args()
    # warmup
    level(2, 5, 2, 400)
    results = []
    prof = set(int(x) for x in a.profile_at.split(",") if x)
    for c in [int(x) for x in a.levels.split(",")]:
        r = level(c, a.window, a.settle, a.max_tokens)
        print(json.dumps({k: v for k, v in r.items() if k != "top_threads"}), flush=True)
        results.append(r)
        if c in prof:
            results.append({"profile": profile_level(c, a.profile_iters, a.max_tokens)})
    with open(a.out, "w") as f:
        json.dump(results, f, indent=1)


def profile_level(c, iters, max_tokens):
    ss = [Stream(i + c * 5000, max_tokens) for i in range(c)]
    for s in ss:
        s.start()
    t0 = time.time()
    while any(s.chunks < 3 for s in ss) and time.time() - t0 < 300:
        time.sleep(0.2)
    time.sleep(3)
    r1 = requests.post(BASE + "/start_profile", json={"max_iterations": iters}, timeout=120)
    time.sleep(8)
    r2 = requests.post(BASE + "/stop_profile", timeout=600)
    for s in ss:
        s.stop = True
    t0 = time.time()
    while time.time() - t0 < 60 and metrics().get("vllm:num_requests_running", 0) != 0:
        time.sleep(0.5)
    out = {"conc": c, "start": r1.status_code, "start_body": r1.text[:200], "stop": r2.status_code}
    print(json.dumps(out), flush=True)
    return out


if __name__ == "__main__":
    main()
