"""Generic fire-and-forget Modal GPU task (references/run-pattern.md). Edit the CONFIG block, then:

  python scripts/ledger.py reserve --ledger runs/ledger_s1.json --job <JOB> --usd <R>      # references/budget-guard.md
  nohup modal run --detach scripts/modal_task.py --job <JOB> > runs/logs/<JOB>.log 2>&1 &
  python scripts/ledger.py dispatched --ledger runs/ledger_s1.json --job <JOB> --app-id <ap-... from the log>
  modal volume ls <VOLUME> <JOB>            # done when status.json exists; then fetch receipts only (references/budget-guard.md §Complete)

Server-side bounds, so a dead laptop/agent cannot cost more than one window: `timeout` (platform kill), the child's own
deadline (TERM, then KILL of the whole process group), `retries=0`, one container, no warm pool, 2 s scale-down.
The job writes everything it needs to the Volume (status.json, compute.json, receipts, checkpoints); the local client
is only a launcher. A job id is used once: the job refuses to run if its output dir already exists.
"""
import base64
import io
import json
import os
import signal
import subprocess
import tarfile
import time
from pathlib import Path

import modal

# ---- CONFIG ----------------------------------------------------------------------------------------------------
APP_NAME = "myproj-task"           # one literal name per project/campaign, so a watchdog can stop it by name
VOLUME = "myproj-results"
GPU = "L4"                          # cheapest class that fits (references/gpu-sizing.md)
CPU = 2.0                           # keep GPU container CPU lean; Modal bills max(request, actual) additively!
MEMORY_MB = 16384                   # explicit MiB request (16 GiB) so ledger.py quote/reserve matches exact container
WORK_S = 1100                       # hard work deadline per window; checkpoint at the window end, resume under a new id
PROJECT_ITEMS = ["src", "configs", "pyproject.toml"]   # shipped code; data comes from the Volume or a data store
EXCLUDE = {".venv", ".git", "runs", "data", "__pycache__", ".pytest_cache"}
COMMANDS = [                         # run in /root/proj; $OUT is the job's Volume dir
    "pip install --no-deps --quiet -e .",
    "python -m myproj.train --config configs/train.yaml --out $OUT",
]
# ------------------------------------------------------------------------------------------------------------------

app = modal.App(APP_NAME)
image = (
    modal.Image.debian_slim(python_version="3.11")
    .pip_install("torch==2.5.1", index_url="https://download.pytorch.org/whl/cu124")
    .pip_install("transformers>=4.48", "accelerate", "safetensors", "numpy", "pyyaml", "tqdm")
)
vol = modal.Volume.from_name(VOLUME, create_if_missing=True)


@app.function(image=image, gpu=GPU, cpu=CPU, memory=MEMORY_MB, volumes={"/results": vol}, timeout=WORK_S + 120,
              startup_timeout=300, retries=0, max_containers=1, min_containers=0, buffer_containers=0,
              scaledown_window=2, single_use_containers=True)
def run(job: str, bundle_b64: str) -> dict:
    t0 = time.time()
    out = Path("/results") / job
    if out.exists():                                   # replay / double-dispatch guard: never reuse a job id
        return {"status": "refused", "why": "output dir exists"}
    out.mkdir(parents=True)
    root = Path("/root/proj")
    root.mkdir(parents=True, exist_ok=True)            # mkdir BEFORE writing anything into it
    tarfile.open(fileobj=io.BytesIO(base64.b64decode(bundle_b64)), mode="r:gz").extractall(root)
    env = {**os.environ, "PYTHONUNBUFFERED": "1", "HF_HUB_DISABLE_PROGRESS_BARS": "1", "OUT": str(out)}
    status = {"status": "ok"}
    for cmd in COMMANDS:
        left = WORK_S - (time.time() - t0)
        print("+", cmd, flush=True)
        p = subprocess.Popen(cmd, shell=True, cwd=root, env=env, start_new_session=True)
        try:
            rc = p.wait(timeout=max(1, left))
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGTERM)
            try:
                p.wait(timeout=30)
            except subprocess.TimeoutExpired:
                os.killpg(p.pid, signal.SIGKILL)
            status = {"status": "deadline", "cmd": cmd}
            break
        if rc != 0:
            status = {"status": "failed", "cmd": cmd, "rc": rc}
            break
    (out / "compute.json").write_text(json.dumps({"wall_s": time.time() - t0, "gpu": GPU}))
    (out / "status.json").write_text(json.dumps(status))       # written last: its presence means "finished"
    vol.commit()
    return status


@app.local_entrypoint()
def main(job: str):
    root = Path(__file__).resolve().parents[1]
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for item in PROJECT_ITEMS:
            p = root / item
            files = [p] if p.is_file() else sorted(f for f in p.rglob("*") if f.is_file()) if p.exists() else []
            for f in files:
                rel = f.relative_to(root)
                if f.suffix == ".pyc" or f.name.startswith("._") or f.is_symlink() or set(rel.parts) & EXCLUDE:
                    continue                                    # no AppleDouble files, no symlinks
                tf.add(f, arcname=str(rel))
    print(f"[bundle] {len(buf.getvalue()) / 1e6:.2f} MB", flush=True)
    print(json.dumps(run.remote(job, base64.b64encode(buf.getvalue()).decode())), flush=True)
