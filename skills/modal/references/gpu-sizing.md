# GPU sizing, timing and honest latency

Measured Sept–Dec 2026 on 149M / 421M encoders, 27B LoRA, and 30B Sparse MoE (`llama.cpp` GGUF). Prices move: always
run `ledger.py quote` (which queries `modal billing rates --json` live).

## What fits & memory-bandwidth per dollar (2026-12-23 live rates)

| Class | VRAM | Bandwidth | Base GPU $/hr | Lean container $/hr *(2c/24G)* | BW per $/hr | Best for |
|---|---:|---:|---:|---:|---:|---|
| `T4` | 16 GB | 320 GB/s | `$0.54` | `$0.83` | 386 | Tiny 149M–421M fp16 jobs |
| `L4` | 24 GB | 300 GB/s | `$0.74` | `$1.03` | 291 | Small SFT (`149M`); **poor value for LLM decode** |
| `L40S` | 48 GB | 864 GB/s | `$1.99` | `$2.28` | 379 | 8B–30B GGUF eval (`17.5m` for 2,019 prompts on 30B MoE) |
| `A100-40GB` | 40 GB | 1,555 GB/s | `$2.19` | `$2.48` | 627 | 421M–7B fp32/bf16 training (`1.75 steps/s` on 421M) |
| `A100-80GB` | 80 GB | 1,935 GB/s | `$2.69` | `$2.98` | 649 | Large-context training / 30B bf16 fit on a budget |
| `H100` | 80 GB | 3,350 GB/s | `$4.29` | `$4.58` | **731** | **Cheapest per token for batched LLM decode** + 27B–30B bf16 |
| `H200` | 141 GB | 4,800 GB/s | `$4.99` | `$5.28` | **909** | 35B–70B bf16 (`70 GB`+ weights) where 80 GB H100 is tight |
| `CPU 32c/96G` | — | — | `$0.00` | `$2.28` | — | **`llama-quantize`, HF convert, data prep** (`2.55×` cheaper than H100) |

\*fp16 diverged with heavy high-K (extreme-shaped) batches on 421M: use fp32 when > 10% of batches are extreme-shaped.

Rules:

- **Choose the cheapest class per unit of finished work, not per hour.** For memory-bandwidth-bound batched LLM decode
  (`llama-server -np 32..48`), an `H100` (`731 GB/s per $/hr`) is both **~2.5× faster AND cheaper per token** than an
  `L40S` (`379 GB/s per $/hr`) or `L4` (`291 GB/s per $/hr`).
- **Keep GPU container CPU & RAM lean.** Modal bills CPU and RAM additively on top of GPU at `max(request, actual)`:
  requesting `cpu=16, memory=98304` (96 GiB) on an H100 adds **`+$1.52/hr` (`+35.5%`)** for the entire container
  lifetime! Size inference/eval GPU containers to `cpu=2–4, memory=24576–32768`.
- **Never run heavy CPU-bound steps on a GPU container.** Downloads (`hf_transfer`), `convert_hf_to_gguf.py`, and
  especially `llama-quantize IQ3_XXS` (which took >15 min at 0% GPU on 30B weights) burn `$5.81/hr` on an H100 while
  the GPU sits idle. Split them onto a pure multi-core CPU container (`$2.28/hr` for `32c / 96 GiB`), pass small
  intermediates (`imatrix`, configs) via the Volume, and keep the GPU container doing GPU kernels only.
- **Size host RAM for all processes sharing a GPU** (10 processes on 24 GiB were OOM-killed); memory-map read-only data.
- L4 OOM → batch 8 + gradient accumulation 4, or move up a class.

## Timing reference

| Step | Time |
|---|---|
| Image build, cached | ~15–25 s |
| Load a 421M checkpoint from a Volume + evaluate 5 splits (A100) | ~3–6 min (≈ `$0.20`) |
| `llama-imatrix` on 30B 48-layer MoE (`128×1024` tokens, `-b 1024 -ub 1024 --output-frequency 500`, H100) | ~3.0–3.5 min |
| `llama-quantize IQ3_XXS` on 30.5B MoE (8 CPU threads) | ~15 min — **run on CPU-only container, never H100!** |
| Download a 1.9 GB checkpoint Volume → laptop | 5–10 min, sometimes times out — **evaluate on Modal instead** |

Read checkpoints from the Volume inside the job; do not upload multi-GB weights with every launch.

## Latency benchmarks that mean something

- `torch.cuda.synchronize()` before and after each timed forward.
- Warm up ≥ 3 calls; report p50/p95 over ≥ 200 inputs.
- Batch 1 = API latency; batch 64 = throughput. Report both, labelled.
- Record `torch.cuda.get_device_name()` in the result JSON.
- Keep the latency loop **separate** from the accuracy loop, and run accuracy on the **full** set. Capping accuracy at
  the latency sample size (N = 200) once inflated a score from 0.35 to 0.675.
- A laptop (e.g. Apple M-series) is for debugging only, never for published numbers.

## When not to use Modal

Jobs over ~4 h per run with a stable supply (reserved or marketplace GPUs are cheaper per hour), or needs for a fixed
public IP or SSH. For bursty, agent-driven work, serverless with server-side bounds was the most reliable option in
Sept–Dec 2026 field testing against RunPod and Vast.ai.
