# GPU sizing, timing and honest latency

Measured Sept 2026 on 149M / 421M-parameter encoders and a 27B LoRA. Prices move: check `modal billing rates`.

## What fits

| GPU | fits | measured |
|---|---|---|
| T4 16GB | 149M fp32 b16, 421M b8 fp16* | — |
| L4 24GB | 149M fp32 b16 ✓; **421M fp32 b16 ✗ OOM** | 149M SFT: 3,786 steps ≈ 45 min |
| A100-40GB | 421M fp32 b8 ✓✓ | 421M: 1.75 steps/s → 3,786 steps ≈ 36 min |
| H100 80GB | 27B LoRA, bf16, fused kernels | ~12 s/update; a 1,100 s window ≈ $1.3 billed |

\*fp16 diverged with heavy high-K (extreme-shaped) batches: use fp32 when > 10% of batches are extreme-shaped.

Rules:

- Choose the **cheapest class that meets the deadline**, not the cheapest per hour: a weak GPU that takes 3× longer
  is not cheaper and costs wall-clock.
- L4 OOM → batch 8 + gradient accumulation 4, or move up a class.
- Size host RAM for **all** processes sharing a GPU (10 processes on 24 GiB were OOM-killed); memory-map read-only data.
- Never let a GPU wait on an API call, a download, an upload or a human. Prepare, download, tokenize, validate and
  analyze on CPU; the GPU does forward/backward only.

## Timing reference

| Step | Time |
|---|---|
| Image build, cached | ~15–25 s |
| Load a 421M checkpoint from a Volume + evaluate 5 splits (A100) | ~3–6 min (≈ $0.20) |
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
Sept 2026 field testing against RunPod and Vast.ai.
