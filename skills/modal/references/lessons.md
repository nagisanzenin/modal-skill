# Lessons: symptom → fix

Every row cost real time or money between 2026-09-22 and 2026-09-29. Add new rows at the bottom, with the date.

| Symptom | Cause | Fix | See |
|---|---|---|---|
| "Received a cancellation signal"; the run dies with your shell | attached ephemeral app, local client died | `modal run --detach` under `nohup`; never blanket-`pkill modal` | run-pattern |
| `FileNotFoundError` on a path you never wrote | relative script path after the agent shell reset its cwd | `modal run /abs/path/script.py` | run-pattern |
| `FileNotFoundError .../_inner.py` in the container | wrote a file before creating its directory | `mkdir(parents=True, exist_ok=True)` first | run-pattern |
| `ModuleNotFoundError` in the container | payload missed part of the import graph; eager `__init__` imports | ship the whole import graph; lazy package exports | payloads-data |
| `manifest unknown` pulling a `pytorch/pytorch` tag | registry tags rot | `debian_slim` + torch wheel index | run-pattern |
| Log freezes after model load | stdout buffering, the job is fine | `PYTHONUNBUFFERED=1`, flushed stage markers | run-pattern |
| `modal app logs` shows only a header | live logs are flaky | read the local redirect log; `app logs` on a stopped app | run-pattern |
| Script hangs on a prompt | `modal app stop` confirmation | `modal app stop -y <id>` | budget-guard |
| N GPUs billing for one job | relaunched while the old app ran | `modal app list` before every launch; job-id refusal on the Volume | guardrails |
| "Please add a payment method" | GPUs need a card even on credits | add a card; credits still apply | run-pattern |
| CUDA OOM on the first batches (L4, 421M fp32 b16) | model × batch too big | batch 8 + grad accumulation 4, or A100 | gpu-sizing |
| Loss diverges in fp16 | extreme-shaped batches | fp32 when > 10% of batches are extreme | gpu-sizing |
| 10 processes OOM-killed on one GPU host | host RAM sized for one process | size RAM for all processes; memory-map read-only data | gpu-sizing |
| `Sizes of tensors must match` in `torch.cat` | variable-length dim across items | pad to the batch max first | payloads-data |
| Silent wrong checkpoint | `strict=False` hid missing keys; path was a dir not a file | print missing/unexpected keys; handle file or dir | run-pattern |
| Accuracy looks 2× too good | accuracy computed on the latency sample (N = 200) | accuracy on the full set, latency loop separate | gpu-sizing |
| Local checkpoint download times out | 1.9 GB over home internet | evaluate on Modal, fetch receipts only | budget-guard |
| Completion hangs ~43 min | fetched the whole job dir incl. a checkpoint | receipts-only fetch | budget-guard |
| Guard refuses with little own spend | shared workspace meter + held reservations | reconcile; size cap ≈ 2× in-flight; separate workspace | budget-guard |
| Reservations stuck for hours | reconcile refused: app no longer listed | reconcile within ~2 h; ledger-bounded aged-out reconcile; keep ticking | budget-guard |
| Launch refused on a new host: shas differ | data rebuilt on another Python minor version | content-addressed data store + pinned Python | payloads-data |
| `UnicodeDecodeError` in a merge step on Linux | macOS `._*` AppleDouble files in the tar | `COPYFILE_DISABLE=1 tar`, exclude `._*`, no symlinks | payloads-data |
| Healthy run killed mid-window | watchdog deadline reached | last dispatch ≤ deadline − worst-case lifetime; extend first | guardrails |
| Resume crashes at start | RNG state moved to GPU by `map_location` | load RNG states on CPU; test resume on CPU first | run-pattern |
| Double dispatch, conflicting commits | two drivers (laptop scheduler + cloud session) | one driver; uninstall the old one before handoff | drivers |
| Two agents' jobs collide in one app | shared app name | one app name per job/campaign; claim before launch | drivers |
| Cloud session cannot reach `api.modal.com` | "Trusted" network allow-list | network access Full + `modal[api-proxy-support]` | drivers |
| Container restarts during imports, never hits the in-process deadline | startup failure loop | CPU guardian that stops the whole app | guardrails |
| Definition-time SDK errors (value below a server minimum, unhydrated `Dict` in a closure, Python serialization mismatch) | caught only at launch | keep one CPU smoke launch per new app shape before any GPU | guardrails |
| Actual bill exceeded reservation (`$2.11` vs `$1.85`; `$1.39` in 14.5 m vs `$1.48` reserve; `+$0.84` over `$3.20` cap, 2026-12-23) | stale GPU-only rate (`$3.95/h`) ignored updated `$4.29/h` H100 + additive `max(request, actual)` CPU (`16c = +$0.76/h`) & RAM (`96 GiB = +$0.77/h`) = `$5.81/h` actual (`+35.5%`) | always quote & reserve via `ledger.py reserve --gpu ... --cpu ... --memory-gib ... --timeout-s ...` against live `modal billing rates --json`; keep GPU CPU/RAM lean (`2–4c`, `24–32 GiB`) | budget-guard |
| H100 timed out at 25 m mid-CPU `llama-quantize` (`IQ3_XXS` on 30B MoE, 2026-12-23) | bundled heavy CPU-bound quantization into `$5.81/h` H100 container (`0%` GPU util); also `llama-imatrix` default `--output-frequency 10` flushed 230 MB every 10 chunks | split CPU-bound quantize/convert onto pure multi-core CPU container (`32c/96G = $2.28/h`); commit small intermediates (`imatrix`) to Volume; pass `--output-frequency 500 -c 1024 -b 1024 -ub 1024` | gpu-sizing |
| Gross `metered_cost` jumped while `billed_cost` stayed flat (2026-12-23) | `metered_cost` includes `volumes` storage offset 100% by `free_storage` credit | track `metered_cost_breakdown.ephemeral_apps` + `billed_cost` in `ledger.py status`; keep gross `metered_cost` only for workspace cap | budget-guard |
