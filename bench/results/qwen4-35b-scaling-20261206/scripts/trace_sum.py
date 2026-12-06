#!/usr/bin/env python3
"""Summarise a torch profiler trace: GPU kernel time by name, steps, busy fraction."""
import gzip, json, sys, collections, re

def load(p):
    with gzip.open(p) as f:
        return json.load(f)

def main(p, top=30):
    t = load(p)
    ev = [e for e in t["traceEvents"] if e.get("ph") == "X"]
    cats = collections.Counter(e.get("cat") for e in ev)
    gpu = [e for e in ev if e.get("cat") in ("kernel", "gpu_memcpy", "gpu_memset")]
    steps = [e for e in ev if e.get("cat") in ("user_annotation", "cpu_op", "python_function") and re.search(r"execute_model|sample_tokens|_model_forward|propose", e.get("name", ""))]
    stepnames = collections.Counter(e["name"][:60] for e in steps)
    print("file", p.split("/")[-1])
    print("cats", dict(cats))
    print("step-ish annotations", stepnames.most_common(12))
    if not gpu:
        return
    t0 = min(e["ts"] for e in gpu); t1 = max(e["ts"] + e["dur"] for e in gpu)
    busy = sum(e["dur"] for e in gpu)
    # union busy
    iv = sorted((e["ts"], e["ts"] + e["dur"]) for e in gpu)
    u = 0; cs, ce = iv[0]
    for s, e_ in iv[1:]:
        if s > ce:
            u += ce - cs; cs, ce = s, e_
        else:
            ce = max(ce, e_)
    u += ce - cs
    print(f"gpu span {(t1-t0)/1e3:.1f} ms, kernel sum {busy/1e3:.1f} ms, union {u/1e3:.1f} ms ({100*u/(t1-t0):.1f}%), n_kernels {len(gpu)}")
    by = collections.defaultdict(lambda: [0, 0.0])
    for e in gpu:
        n = re.sub(r"\s+", " ", e["name"])[:110]
        by[n][0] += 1; by[n][1] += e["dur"]
    for n, (c, d) in sorted(by.items(), key=lambda x: -x[1][1])[:top]:
        print(f"{d/1e3:9.2f} ms {c:7d}  {d/c:8.1f} us  {n}")

if __name__ == "__main__":
    main(sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 30)
