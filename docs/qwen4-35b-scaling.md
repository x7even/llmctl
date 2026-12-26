# qwen4-35b-code: why decode batches badly (2026-12-06)

**Status: partial. The investigation was cut short by a host crash (below).** One profiled spawn
was completed. The discriminating arms and the microbenchmark were not run. Raw data:
`bench/results/qwen4-35b-scaling-20261206/`.

## Question

`qwen4-35b-code` (Qwen4-35B-A3B FP8, TP4 + EP, MTP=1, v0.34.0 + the vllm#71659 backport) slows
its decode step ~6.5x from 1 to 32 streams. `qwen3.6-35b-code` (also EP + MTP, same image) slows
~3.1x. Flash-Next (the same `qwen4_exp` model code, no MTP) slows ~4.2x. At conc=32 qwen4 serves
~38% of the 35B's tokens/s. Where does the per-step time go as rows grow?

## Answer so far

**About half of the step-time growth is one kernel: the QSA indexer's scorer,
`_qsa_mqa_paged_kernel` in `vllm/models/qwen4_exp/amd/ops/qsa.py`.** From c1 to c32, its GPU
time per engine step goes from 1.08 to 30.2 ms (rank 0; all four ranks agree within 3%). That is
29.2 of the 54.4 ms by which kernel time per step grows. With the QSA sparse attention that
follows it, it is ~60%.

The code reading gives a reason (inferred, not yet measured in isolation). The AMD scorer is
launched over a grid of `(rows, cdiv(columns, 32))`, and `columns = page_table width × page
size`. That is set by `max_model_len / compress_ratio` (~262,144 at the shipped 1M context), not
by how deep the sequences are. Every program loads its query and writes a logit, `-inf` past the
row's visible length. So the scorer does capacity-sized work for every row, every QSA layer,
every step, however short the context. Upstream's CUDA decode path
(`nvidia/ops/qsa_indexer.py`, `_qsa_mqa_paged_uniform_kernel`) is built differently:
- one program per request, covering all of that request's draft rows;
- a per-program loop over tiles (`TILES_PER_PROG` 1-8);
- an early exit past `visible`;
- no stores past `visible`.

The ROCm top-k that follows (`ops.top_k_per_row_decode`) is bounded by `visible_blocks` and costs
0.3-0.6 ms per step. It is not the problem.

## Step time against rows (spawn A, shipped argv, steady decode)

Long generations: `/v1/completions`, `ignore_eos`, 6,000-token cap, temperature 0, thinking not
involved. Measured over a 20 s window after all streams were decoding. Engine steps come from
`vllm:iteration_tokens_total_count`; rows = streams × (1 + 1 draft).

| conc | rows | steps/s | step ms | tok/s | tok/step | GPU busy % | UMC % |
|---|---|---|---|---|---|---|---|
| 1 | 2 | 75.81 | 13.19 | 131.7 | 1.738 | 99 | 29 |
| 2 | 4 | 63.31 | 15.79 | 220.8 | 1.743 | 99 | 29 |
| 4 | 8 | 44.88 | 22.28 | 310.9 | 1.732 | 99.6 | 26 |
| 8 | 16 | 33.42 | 29.92 | 459.5 | 1.719 | 99 | 24 |
| 16 | 32 | 23.03 | 43.42 | 628.6 | 1.706 | 99 | 23.6 |
| 32 | 64 | 14.45 | 69.22 | 782.5 | 1.693 | 99.7 | 21.6 |

- The step grows 5.2x from c1 to c32. Its mean slope is 0.90 ms per row (13.2 → 69.2 ms over
  62 rows). The incremental slope is steepest at low rows (1.3-1.6 ms/row up to 8 rows) and
  flattens to 0.8 ms/row from 32 to 64 rows.
- The earlier fit of "~10 ms + 1.25 ms/row" came from `medium-256` sweeps, where prefill is mixed
  into decode steps (87-91 ms per step at c32). On pure decode the slope is ~0.9 ms/row.
  Pure-decode c32 is 782 tok/s, against 587-610 on `medium-256`.
- MTP acceptance does not move with load (1.74 → 1.69 tokens/step).
- c1 at 75.8 steps/s matches the live profile's 75.3, so this spawn was in the fast band.

## GPU kernel time per engine step, by family

Source: torch profiler (`--profiler-config`, `/start_profile` with `max_iterations=12`) at c1, c8
and c32 on the same spawn, all four ranks. The CUDA-graph-replayed kernels are in the trace. The
table is rank 0; the other ranks are within a few percent (`trace-families.txt`).

| family | c1 | c8 | c32 | growth c1→c32 |
|---|---|---|---|---|
| QSA score (`_qsa_mqa_paged_kernel`) | 1.08 | 7.01 | **30.24** | **+29.2** |
| QSA top-k | 0.28 | 0.31 | 0.61 | +0.3 |
| QSA sparse attention | 0.08 | 0.33 | 3.07 | +3.0 |
| MoE experts (`fused_moe`, Triton FP8) | 1.30 | 4.59 | 9.45 | +8.2 |
| MoE routing / aux | 0.64 | 1.18 | 1.06 | +0.4 |
| all-reduce (PYNCCL) | 2.86 | 4.96 | 8.80 | +5.9 |
| dense GEMM | 3.92 | 7.22 | 8.99 | +5.1 |
| GDN | 0.23 | 0.53 | 1.72 | +1.5 |
| hyper-connections | 0.31 | 0.38 | 0.70 | +0.4 |
| PLE / n-gram embedding | 0.03 | 0.04 | 0.07 | +0.0 |
| copies + other | 0.46 | 0.59 | 0.82 | +0.4 |
| **total kernel time** | **11.24** | **27.20** | **65.61** | +54.4 |
| wall step time (profiled windows) | 13.3 | 29.7 | 68.7 | |

- Per launch, the scorer takes 98 µs at 2 rows, 637 µs at 16 rows and 2,750 µs at 64 rows,
  ~43 µs per row per launch. Each engine step has 11 launches (10 backbone QSA layers + 1 MTP),
  so the scorer costs ~0.47 ms per row per step. That is about half of the 0.9 ms/row slope.
- Everything else together grows ~0.36 ms/row.
- During the window the context was shallow (short prompts plus a few thousand generated tokens).
  So almost all of the 262K columns per row were past `visible` and did no useful work.

## Per-hypothesis verdicts

| | Hypothesis | Verdict | How |
|---|---|---|---|
| — | QSA scorer sized by `max_model_len`, not depth | **Leading cause, ~54% of growth (measured); the capacity-sized grid is the inferred reason** | Profiler families above; grid read from the AMD op code; the MML and microbench arms that would confirm the mechanism were not run |
| a | PLE table in pinned host RAM, looked up on CPU per row | **Ruled out** | PLE kernels 0.03-0.07 ms/step; GPU kernel time is ≥85% of wall time at every level |
| b | Per-sequence Python loops in GDN / QSA decode | **Ruled out for GDN (1.7 ms at c32). QSA cost is a GPU kernel, not a Python loop** | Profiler: constant ~1,640 kernels per iteration at every level |
| c | FP8 MoE on default kernel config (E=64,N=512) | **Contributor, not cause** | +8.2 ms c1→c32 (15% of growth); "Using TRITON Fp8 MoE backend" plus the default-config warning in the log. Tuning untested |
| d | EP all-reduce / communication over PCIe | **Contributor, not cause** | +5.9 ms (11% of growth) |
| e | Steps falling out of CUDA-graph capture | **Ruled out at these levels** | Kernel count per iteration constant; ~340 runtime calls per iteration (graph replay), not one per kernel |
| f | API server / detokeniser / tokenizer on CPU | **Ruled out** | Kernel time 11.2/27.2/65.6 ms against wall 13.3/29.7/68.7 ms. Every worker and EngineCore thread reads 99.9% CPU at every level, which is the HIP spin-wait, not host work |
| g | Hyper-connections, sampler / rejection sampler per row | **Ruled out as a cause** | HC 0.3 → 0.7 ms; sampler kernels inside "other" (<1 ms) |

On the comparison to the other profiles (inferred, not measured): `qwen3.6-35b-code` has no QSA
layers, which fits it scaling 3.1x. Flash-Next runs the same AMD QSA code at 262K context, which
gives 4x fewer columns per row than qwen4 at 1M and fits its intermediate 4.2x.

## Established against inferred

**Established, from one profiled spawn of the shipped argv:**
- the step-time table;
- the per-family kernel times;
- the scorer as the largest single growth term;
- PLE, the host side and graph capture ruled out at these levels.

**Inferred from code, not measured:**
- that the scorer's cost is set by `max_model_len`, not depth. The two tests that would decide it
  were written and not run: a `--max-model-len 131072` spawn (8x fewer columns), and the
  one-card microbenchmark `scripts/qsa_micro.py`, which sweeps rows × columns × depth and times two
  graph-safe early-exit variants against the shipped kernel;
- that the cost is depth-independent at shallow depth;
- the size of the gain from a fix;
- the explanation of the 35B and Flash-Next ratios.

**Also untested:**
- MoE tile tuning under load;
- a spawn without `--enable-expert-parallel`;
- capture lists extended to 64.

## Proposal (code change, not made)

Port upstream's uniform-decode structure to the AMD scorer in `amd/ops/qsa.py`:
- a static grid of `(requests or rows, cdiv(columns, BLOCK_N × TILES_PER_PROG))`, so it stays
  CUDA-graph safe;
- a per-program tile loop that stops at `visible`;
- an early return for programs that start past `visible`;
- no `-inf` stores past `visible`. The ROCm top-k already limits itself to `visible_blocks`; this
  must be checked, and `qsa_micro.py`'s `topk_check` does that.

Upstream's `tl.dot` formulation may not compile on gfx1201 for this shape (N = draft rows × 4
heads < 16). The variant in `qsa_micro.py` keeps the shipped per-head FMA math and changes only the
grid and the exits.

Expected effect, an estimate only: at shallow depth the scorer's ~30 ms per step at c32 should fall
to a small fraction of that. Step time at c32 would then be ~35-40 ms instead of ~69, roughly 1.7x
the c32 decode throughput. At deep context the saving shrinks towards zero, because `visible`
approaches capacity. Any change to this kernel must pass `bench/needle_check.py` out to at least
524K before it ships (root `CLAUDE.md`, Qwen4 backport rules).

A config-only alternative is to lower `--max-model-len`. It should shrink the scorer's work in
proportion, but it gives up the 1M context the profile exists for. It is unmeasured and not
proposed.

## Host crash and production incident (2026-12-06)

The timeline is from my session log, the llama-swap log and the kernel journal.

- **08:26:49** Production was `qwen3.8-27b-code`. I unloaded it (`llmctl unload`) before spawn A,
  as briefed.
- **08:27:04** Canary spawn A started on side port 9234 (`llmstack-canary-qwen4-A-shipped-prof`,
  all four GPUs).
- **08:28-08:32:30** Steady sweep, then the profiled run. The last profiler window ended at 08:32:30.
- **08:32:47** A LAN client (`deepseek-harness`) requested `qwen4-35b-code` on :8080. llama-swap
  started production container `llmstack-vllm-qwen4-35b-code` (behind `llm-prestart`) while the
  canary still held the GPUs. **I did not see this start.**
- **08:33:05** I issued `podman stop -t 30` on the canary. The reason was to free the GPUs for the
  next planned arm (`--max-model-len 131072`), not the production start, which I did not yet know
  about. The canary's workers overran the 15 s engine grace period while the profiler shut down.
  podman removed the container at 08:33:11.
- **08:33:12** The stop command's output listed the production container. This was the first time
  I saw it. At 08:33:14, VRAM read 57-72 MB on all four cards, so the canary's memory was freed and
  production had not yet allocated.
- **08:33:34** GPU 0000:83:00.0 logged `MES(1) failed to respond to msg=INVALIDATE_TLBS`, a
  devcoredump, and SDMA ring timeouts, while production was loading.
- **08:34:00** The card's SMU stopped answering.
- **~08:35** Production reported healthy and served the client's requests. I left it alone: no
  further GPU use, only /metrics and log reads.
- **08:38:53** The card fell off the bus and the kernel logged `System is going to shutdown due to
  GPU SW CTF!`. That shutdown hung.
- **08:49:47** The last kernel messages were logged, followed by a hard reboot at 08:51.

From 08:32:47 to 08:33:11, two vLLM servers' processes existed together, the canary tearing down
and production starting. That overlap preceded the fault by 23 s. Whether it caused the fault is
not established. The card had not faulted in either process alone, and `journalctl` shows no PCIe
AER errors. All four GPUs enumerate after the reboot. No model has been restored, and no GPU work
has been done since the reboot, on the coordinator's instruction.

What a re-run needs: an agreed window with production stopped, and a guard that stops llama-swap
from starting a model while a side-port canary holds the GPUs. The existing method does not have
one; it relies on production being idle.
