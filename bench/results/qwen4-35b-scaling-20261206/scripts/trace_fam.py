#!/usr/bin/env python3
"""Per-step GPU kernel time by family, for each trace given. steps = profiled iterations."""
import gzip, json, sys, collections, re

FAM = [
    ("qsa_score(_qsa_mqa_paged)", r"_qsa_mqa_paged_kernel"),
    ("qsa_topk", r"topKPerRow|expand_qsa|_expand"),
    ("qsa_sparse_attn", r"_qsa_sparse_paged|qsa_sparse"),
    ("qsa_other", r"qsa|indexer|_compress"),
    ("moe_experts(fused_moe)", r"fused_moe_kernel"),
    ("moe_routing/aux", r"vllm::moe::|silu_and_mul|per_token_group_quant|moe_"),
    ("allreduce(nccl)", r"nccl"),
    ("gdn", r"gdn|causal_conv1d|chunk_|fused_recurrent|_gated_delta"),
    ("hyperconn", r"_hc_"),
    ("ple", r"ple|ngram|short_conv"),
    ("dense_gemm", r"Cijk_|wvSplitK|gemm|_scaled_mm|LLMM"),
    ("copies", r"copyBuffer|Memcpy|memcpy|fillBuffer|Memset"),
]

def fam(name):
    for f, rx in FAM:
        if re.search(rx, name):
            return f
    return "other"

def main(steps, paths):
    rows = []
    for p in paths:
        t = json.load(gzip.open(p))
        acc = collections.Counter()
        for e in t["traceEvents"]:
            if e.get("ph") == "X" and e.get("cat") in ("kernel", "gpu_memcpy", "gpu_memset"):
                acc[fam(e["name"])] += e["dur"]
        rows.append((p.split("/")[-1][:40], acc))
    fams = [f for f, _ in FAM] + ["other"]
    print("family".ljust(28) + "".join(r[0][-14:].rjust(16) for r in rows))
    for f in fams + ["TOTAL"]:
        vals = [(sum(a.values()) if f == "TOTAL" else a.get(f, 0)) / 1e3 / steps for _, a in rows]
        print(f.ljust(28) + "".join(f"{v:16.2f}" for v in vals))

if __name__ == "__main__":
    main(int(sys.argv[1]), sys.argv[2:])
