import json, sys, time, urllib.request, concurrent.futures as cf
U = "http://127.0.0.1:9234/v1/chat/completions"
TOPICS = ["B-tree insertion", "TCP congestion control", "garbage collection in Go", "Raft leader election", "LSM tree compaction", "virtual memory paging", "TLS 1.3 handshake", "quicksort partitioning"]
def one(i):
    body = {"model": "glimmer-canary", "messages": [{"role": "user", "content": f"Write a detailed technical explanation of {TOPICS[i % 8]} (variant {i}). Then give a Python example."}], "max_tokens": 1024, "reasoning_effort": "low", "temperature": 0.7}
    r = urllib.request.urlopen(urllib.request.Request(U, json.dumps(body).encode(), {"Content-Type": "application/json"}), timeout=1200)
    return json.load(r)["usage"]["completion_tokens"]
for c in [int(x) for x in sys.argv[1:]]:
    t = time.time()
    with cf.ThreadPoolExecutor(c) as ex: toks = list(ex.map(one, range(c)))
    dt = time.time() - t
    print(f"conc={c}: {sum(toks)} tokens in {dt:.1f}s -> {sum(toks)/dt:.0f} tok/s total, {sum(toks)/dt/c:.0f} per stream")
