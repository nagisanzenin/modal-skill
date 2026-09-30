# Run pattern: fire-and-forget, bounded in the cloud

## Onboarding (once per machine or host)

```bash
pip install modal            # behind an egress proxy (cloud VMs): pip install 'modal[api-proxy-support]'
modal token new              # laptop: token lands in ~/.modal.toml
                             # cloud/CI: set MODAL_TOKEN_ID + MODAL_TOKEN_SECRET as env vars, never in files you commit
modal billing summary --json # month-to-date metered cost: the meter the budget guard reads
```

- GPUs need a payment method on file even while free credits last ("Please add a payment method").
- The workspace spending limit is set on the Modal dashboard ("Workspace usage: $X left"). The billing CLI does not
  expose it, so **ask the account owner for the current "left" figure**; `ledger.py init --workspace-left` needs it.
- Check a token's scopes (`modal token info`) before concluding it cannot do something.

## The launch

```bash
nohup modal run --detach scripts/modal_task.py --job train_01 > runs/logs/train_01.log 2>&1 &
grep -o 'ap-[A-Za-z0-9]*' runs/logs/train_01.log | head -1     # the app id → ledger.py dispatched --app-id
modal volume ls myproj-results train_01                         # finished when status.json exists
```

- Without `--detach`, an ephemeral app lives only while a local client is attached: your shell dying cancels the run
  ("Received a cancellation signal"). With `--detach` it keeps running, so it **must** carry its own bounds (below).
- Launch `modal run` as its own process with a log file, not as a child the agent harness will reap.
- Use absolute or repo-root paths: `modal run /abs/path/script.py`. Agent shells reset their cwd; relative paths die.
- `modal run file.py::entry` selects one of several local entrypoints.
- `modal app logs` on a *live* app is flaky (header only). Read your local redirect log; `modal app logs` on a stopped
  app dumps the history.

## Server-side bounds (every paid function)

`scripts/modal_task.py` sets all of these; keep them when you adapt it:

| Bound | Setting | Why |
|---|---|---|
| Work deadline | in-container: child gets TERM, then KILL of its process group at `WORK_S` | ends the work even if the platform timeout is generous |
| Platform kill | `timeout=WORK_S + 120` (1 s – 24 h; never `None`; applies per attempt) | outer fallback if the container itself wedges |
| Startup | `startup_timeout=300` (size it to your image) | a container stuck in startup still bills |
| No retries | `retries=0` | a crashed job is diagnosed, not silently re-run. It does **not** stop platform restarts: a preempted GPU input is restarted on the same input (GPU functions cannot be `nonpreemptible`), and a crashed container's work is rescheduled. The replay guard below handles those |
| Replay guard | the job refuses to run if `/results/<job>` already exists | a replayed or double-dispatched input cannot redo (and re-bill) the work |
| Idle cost zero | `min_containers=0`, `buffer_containers=0`, `scaledown_window=2` (the documented minimum), `single_use_containers=True` (replaces the deprecated `max_inputs=1`), `max_containers=1` | warm GPUs bill by the second while idle |
| Done marker | `status.json` written **last**, then `vol.commit()` | its presence means "finished"; everything before it is on the Volume |

Add the independent layers in `guardrails.md` (watchdog / guardian) for anything unattended.

## Windows and resume

- **Windows ≤ ~20 min.** Checkpoint at the window end (weights + optimizer + RNG), then continue under a **new job
  id** with a new reservation. A lost window then costs at most one window. The template's `WORK_S = 1100` s
  (18 min 20 s) is such a window.
- Load RNG states on CPU (`map_location` moves them to the GPU and the resume crashes). Test save → load → resume on
  CPU before paying for it.

## Canary first

Run one job alone and check: setup (imports, paths, payload), numerics (loss moves, no NaN), speed (steps/s vs your
estimate) and its **first bill ≤ 1.25× the estimate**. Canaries catch payload and API bugs in 30–120 s; a fleet pays
for the same bug N times.

## Image

```python
image = (
    modal.Image.debian_slim(python_version="3.11")
    .pip_install("torch==2.5.1", index_url="https://download.pytorch.org/whl/cu124")
    .pip_install("transformers>=4.48", "accelerate", "safetensors", "numpy", "pyyaml", "tqdm")
)
```

- Build from `debian_slim` + the torch wheel index. Registry image tags rot (`manifest unknown` for old
  `pytorch/pytorch` tags).
- Keep the package list byte-identical across jobs: a cached image builds in ~15 s, a cold one in minutes.
- Pin the Python minor version to the one that built your data (see `payloads-data.md`).

## Inner-script rules

- `mkdir -p` a directory **before** writing into it (`FileNotFoundError .../_inner.py` otherwise).
- `PYTHONUNBUFFERED=1` and `print(..., flush=True)` stage markers. A silent log is usually buffering, not a hang.
- Set `PYTHONPATH` / `sys.path` explicitly to the unpacked source dir.
- Write metrics to `/results/<job>/*.json` on the Volume *and* return them; fail soft per unit of work (a missing
  split returns `{"error": "missing"}` instead of crashing the whole job).
- Loading a checkpoint: accept both a file and a directory at the expected path; `load_state_dict(strict=False)` must
  be followed by printing missing/unexpected keys, or a wrong checkpoint loads silently.
