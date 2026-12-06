#!/usr/bin/env python3
"""Microbenchmark of the AMD QSA indexer scoring kernel (_qsa_mqa_paged_kernel, via
qsa_mqa_paged) and the full ROCm selection (qsa_select_paged_tokens = score + top-k + expand)
versus rows, score width (columns = max_model_len / compress_ratio) and context depth.
Also times two local, graph-safe variants of the scorer (same math, static grid):
  earlyexit  : original grid (rows, cdiv(columns, 32)); programs past `visible` return
               without loading or storing (no -inf fill).
  tiled<T>   : grid (rows, cdiv(columns, 32*T)); each program loops over up to T tiles and
               stops at `visible`. T=32 -> 256 programs per row at 1M context.
and checks that ROCm's top_k_per_row_decode ignores logits past `visible` (so the -inf fill
is not load-bearing). Run in the v0.34.0 image on one GPU. Timed with HIP events around 50
back-to-back launches after warmup."""
import json, sys, torch
from vllm.models.qwen4_exp.amd.ops.qsa import qsa_mqa_paged, qsa_select_paged_tokens
from vllm.triton_utils import tl, triton
from vllm import _custom_ops as ops

dev = torch.device("cuda:0")
HEADS, DIM, PAGE, CR, TOPK = 4, 128, 64, 4, 2048
BLOCK_N = 32


@triton.jit
def _score_variant(q_ptr, k_ptr, pt_ptr, vis_ptr, logits_ptr, stride_q_row, stride_q_head,
                   stride_cb, stride_ct, stride_tr, stride_lr, score_divisor,
                   PAGE_SIZE: tl.constexpr, PAGE_TABLE_WIDTH: tl.constexpr,
                   NUM_HEADS: tl.constexpr, HEAD_DIM: tl.constexpr, BLOCK_N: tl.constexpr,
                   TPP: tl.constexpr):
    row = tl.program_id(0)
    visible = tl.load(vis_ptr + row)
    tile_start = tl.program_id(1) * TPP
    if tile_start * BLOCK_N >= visible:
        return
    tile_end = tl.minimum(tile_start + TPP, tl.cdiv(visible, BLOCK_N))
    dims = tl.arange(0, HEAD_DIM)
    for tile in range(tile_start, tile_end):
        columns = tile * BLOCK_N + tl.arange(0, BLOCK_N)
        valid = columns < visible
        page = tl.load(pt_ptr + row * stride_tr + tl.minimum(columns // PAGE_SIZE, PAGE_TABLE_WIDTH - 1),
                       mask=valid, other=0).to(tl.int64)
        off = columns % PAGE_SIZE
        score = tl.zeros((BLOCK_N,), dtype=tl.float32)
        for h in tl.static_range(0, NUM_HEADS):
            qv = tl.load(q_ptr + row * stride_q_row + h * stride_q_head + dims).to(tl.float32)
            keys = tl.load(k_ptr + page[:, None] * stride_cb + off[:, None] * stride_ct + dims[None, :],
                           mask=valid[:, None], other=0.0).to(tl.float32)
            score += tl.maximum(tl.sum(keys * qv[None, :], axis=1), 0.0)
        tl.store(logits_ptr + row * stride_lr + columns, score / score_divisor, mask=valid)


def timeit(fn, iters=50):
    for _ in range(5):
        fn()
    torch.cuda.synchronize()
    a, b = torch.cuda.Event(enable_timing=True), torch.cuda.Event(enable_timing=True)
    a.record()
    for _ in range(iters):
        fn()
    b.record(); torch.cuda.synchronize()
    return round(a.elapsed_time(b) / iters, 4)


def case(columns, rows, seq_len):
    width = columns // PAGE
    pool = 4096
    k_cache = torch.randn(pool, PAGE, 1, DIM, device=dev, dtype=torch.bfloat16)
    page_table = torch.randint(0, pool, (rows, width), device=dev, dtype=torch.int32)
    q = torch.randn(rows, HEADS, DIM, device=dev, dtype=torch.bfloat16)
    t2r = torch.arange(rows, device=dev, dtype=torch.int32)
    qpos = torch.full((rows,), seq_len - 1, device=dev, dtype=torch.int32)
    seql = torch.full((rows,), seq_len, device=dev, dtype=torch.int32)
    out = torch.empty((rows, TOPK + CR - 1), device=dev, dtype=torch.int32)
    vis = torch.full((rows,), seq_len // CR, device=dev, dtype=torch.int32)
    logits = torch.empty((rows, columns), device=dev, dtype=torch.float32)
    r = {"columns": columns, "rows": rows, "seq_len": seq_len}
    r["score_ms"] = timeit(lambda: qsa_mqa_paged(q, k_cache, page_table, t2r, qpos, seql, CR))
    r["select_ms"] = timeit(lambda: qsa_select_paged_tokens(q, k_cache, page_table, t2r, qpos, seql, TOPK, CR, out))
    for name, tpp in (("earlyexit_ms", 1), ("tiled8_ms", 8), ("tiled32_ms", 32)):
        grid = (rows, triton.cdiv(columns, BLOCK_N * tpp))
        def f(grid=grid, tpp=tpp):
            _score_variant[grid](q, k_cache, page_table, vis, logits, q.stride(0), q.stride(1),
                                 k_cache.stride(0), k_cache.stride(1), page_table.stride(0),
                                 logits.stride(0), DIM ** 0.5, PAGE_SIZE=PAGE,
                                 PAGE_TABLE_WIDTH=width, NUM_HEADS=HEADS, HEAD_DIM=DIM,
                                 BLOCK_N=BLOCK_N, TPP=tpp)
        try:
            r[name] = timeit(f)
        except Exception as e:  # noqa
            r[name] = "error: " + repr(e)[:120]
    return r


def topk_check():
    """Fill logits past `visible` with huge values; top-k must not pick them."""
    rows, columns, visible = 8, 262144, 1000
    logits = torch.randn(rows, columns, device=dev, dtype=torch.float32)
    logits[:, visible:] = 1e30
    vis = torch.full((rows,), visible, device=dev, dtype=torch.int32)
    blocks = torch.full((rows, TOPK // CR), -7, device=dev, dtype=torch.int32)
    ops.top_k_per_row_decode(logits, 1, vis, blocks, rows, logits.stride(0), logits.stride(1), TOPK // CR)
    torch.cuda.synchronize()
    sel = blocks[blocks >= 0]
    return {"max_index_selected": int(sel.max()), "any_past_visible": bool((sel >= visible).any()),
            "visible": visible, "n_selected_per_row": int((blocks[0] >= 0).sum())}


def correctness():
    """Variant tiled32 matches the shipped scorer on the visible prefix."""
    rows, columns, seq_len = 4, 32768, 8192
    width = columns // PAGE
    k_cache = torch.randn(512, PAGE, 1, DIM, device=dev, dtype=torch.bfloat16)
    pt = torch.randint(0, 512, (rows, width), device=dev, dtype=torch.int32)
    q = torch.randn(rows, HEADS, DIM, device=dev, dtype=torch.bfloat16)
    t2r = torch.arange(rows, device=dev, dtype=torch.int32)
    qpos = torch.full((rows,), seq_len - 1, device=dev, dtype=torch.int32)
    seql = torch.full((rows,), seq_len, device=dev, dtype=torch.int32)
    ref, vref = qsa_mqa_paged(q, k_cache, pt, t2r, qpos, seql, CR)
    vis = torch.full((rows,), seq_len // CR, device=dev, dtype=torch.int32)
    lg = torch.full((rows, columns), float("nan"), device=dev, dtype=torch.float32)
    _score_variant[(rows, triton.cdiv(columns, BLOCK_N * 32))](
        q, k_cache, pt, vis, lg, q.stride(0), q.stride(1), k_cache.stride(0), k_cache.stride(1),
        pt.stride(0), lg.stride(0), DIM ** 0.5, PAGE_SIZE=PAGE, PAGE_TABLE_WIDTH=width,
        NUM_HEADS=HEADS, HEAD_DIM=DIM, BLOCK_N=BLOCK_N, TPP=32)
    torch.cuda.synchronize()
    v = seq_len // CR
    return {"visible_ref": int(vref[0]), "max_abs_diff_visible": float((ref[:, :v] - lg[:, :v]).abs().max())}


if __name__ == "__main__":
    print(json.dumps({"topk_check": topk_check()}), flush=True)
    print(json.dumps({"variant_correctness": correctness()}), flush=True)
    # rows sweep at the shipped width (1M context) and the 128K width, shallow context
    for columns in (262144, 32768):
        for rows in (1, 2, 4, 8, 16, 32, 64):
            print(json.dumps(case(columns, rows, 4096)), flush=True)
    # depth at fixed width and rows
    for seq_len in (4096, 32768, 131072, 524288):
        print(json.dumps(case(262144, 64, seq_len)), flush=True)
    # width at fixed rows and depth
    for columns in (8192, 65536, 131072):
        print(json.dumps(case(columns, 64, 4096)), flush=True)
