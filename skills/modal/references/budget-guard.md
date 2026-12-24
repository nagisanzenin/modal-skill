# Budget guard: quote → reserve → dispatch → complete → reconcile

Driven by `scripts/ledger.py` (stdlib only; talks to Modal only through the `modal` CLI; POSIX file locking, so
macOS/Linux/WSL). Copy it into the project's `scripts/` so the ledger and the code that wrote it stay together.

```bash
# Always quote & reserve from live `modal billing rates --json` + exact container hardware:
python3 scripts/ledger.py quote      --gpu H100 --cpu 2 --memory-gib 24 --work-s 600 --timeout-s 900
python3 scripts/ledger.py init       --ledger runs/ledger_s1.json --cap 10 --workspace-left 25 \
                                     [--max-in-flight 1] [--previous runs/ledger_s0.json] --authorization "..."
python3 scripts/ledger.py reserve    --ledger L --job train_01 --gpu H100 --cpu 2 --memory-gib 24 --work-s 600 --timeout-s 900
python3 scripts/ledger.py dispatched --ledger L --job train_01 --app-id ap-XXXX
python3 scripts/ledger.py complete   --ledger L --job train_01 [--failed "why"]
python3 scripts/ledger.py reconcile  --ledger L --job train_01      # after the bill for its last hour
python3 scripts/ledger.py status     --ledger L
python3 scripts/ledger.py close      --ledger L --reason "why"
```

## 1 · Exact additive pricing & reservation per job

**Never estimate a GPU job from GPU list price alone.** Modal bills **GPU + CPU + Memory additively**, and bills CPU
and Memory at **`max(request, actual_usage)`** (containers can burst above their request if host capacity is free, and
you pay for the burst):

```
rate_hr = n_gpu × gpu_hr + max(cpu_req, cpu_burst) × cpu_hr + max(mem_req, mem_actual) × mem_hr
R       = containers × (timeout_s + startup_s + 152s) × (rate_hr / 3600) × 1.10     (rounded UP to the cent)
```

where `152 s = 120 s schedule allowance + 30 s kill overshoot + 2 s scaledown_window`, and **Modal Sandboxes apply a
3× multiplier** to CPU and Memory rates (`--sandbox`).

### Verified live rates (`modal billing rates --json`, client 1.7.1, 2026-12-23)

Prices move — `ledger.py quote` and hardware-backed `ledger.py reserve` query `modal billing rates --json` live:

| Resource | Rate ($/hr) | Rate ($/s) | Notes |
|---|---:|---:|---|
| CPU core (Function / Sandbox) | `$0.04730` / `$0.14190` | `$0.00001314` / `$0.00003942` | `max(request, actual)` |
| Memory GiB (Function / Sandbox) | `$0.00800` / `$0.02400` | `$0.00000222` / `$0.00000667` | `max(request, actual)` |
| `T4` / `L4` / `A10G` | `$0.54` / `$0.74` / `$0.99` | `$0.000150` / `$0.000206` / `$0.000275` | |
| `L40S` / `A100-40GB` / `A100-80GB` | `$1.99` / `$2.19` / `$2.69` | `$0.000553` / `$0.000608` / `$0.000747` | |
| `RTX6000` / `H100` / `H200` | `$3.39` / `$4.29` / `$4.99` | `$0.000942` / `$0.001192` / `$0.001386` | |
| `B200` / `B300` | `$7.49` / `$8.99` | `$0.002081` / `$0.002497` | |

### Why CPU + RAM surcharge breaks hand estimates (real 2026-12-23 receipt)

| Container spec | GPU $/hr | CPU + RAM $/hr | **Total $/hr** | Surcharge over GPU |
|---|---:|---:|---:|---:|
| `H100 + 2c + 24 GiB` *(lean inference/eval)* | `$4.29` | `$0.095 + $0.192 = $0.287` | **`$4.58/hr`** | `+6.7%` |
| `H100 + 8c + 48 GiB` *(training)* | `$4.29` | `$0.378 + $0.384 = $0.762` | **`$5.05/hr`** | `+17.8%` |
| `H100 + 16c + 96 GiB` *(heavy host RAM)* | `$4.29` | `$0.757 + $0.768 = $1.525` | **`$5.81/hr`** | **`+35.5%`** |
| `CPU-only 32c + 96 GiB` *(quantize / prep)* | `$0.00` | `$1.514 + $0.768 = $2.282` | **`$2.28/hr`** | `2.55×` cheaper than H100! |

Field check (2026-12-23, `ap-sJ4geKEegfJr7JwMbitcky`, `H100 + 16c + 96 GiB`, `863 s` active): formula predicts
`863 × ($5.8148 / 3600) = $1.3939` vs actual Modal hourly bill **`$1.3940`** (`0.006%` error). Estimating from a stale
`$3.95/hr` GPU-only price under-reserved two H100 runs by `+$0.84` on a `$3.20` cap.

**Mandatory rule:** pass `--gpu --cpu --memory-gib --timeout-s` (and `--cpu-burst` if the code spawns multi-threaded CPU
work like `hf_transfer` or `llama-quantize` above `--cpu`) directly to `ledger.py reserve`. `ledger.py` computes the
exact worst-case reservation from live `modal billing rates --json` and **refuses at `$0`** any manual `--usd` below it.
Keep a per-job ceiling (e.g. `$2`) and size windows under it. Count a guardian/watchdog container's whole lifetime too.
`timeout` applies per attempt, and a preempted GPU input restarts: the replay guard (`guardrails.md` layer 4) keeps a
restart from doubling the work, and the ledger holds the reservation until the real bill shows what happened.

## 2 · The three checks (at every reserve; a refusal costs $0)

```
hardware:  manual --usd >= computed worst-case reserve(gpu, cpu, memory_gib, timeout_s)
session:   max(meter_delta, rec + h_complete) + h_running + h_failed + R ≤ ledger cap
workspace: max(meter_high, baseline + rec + h_complete) + carried + h_running + h_failed + R + buffer ≤ workspace cap
workspace cap = meter at ledger creation + owner-stated dashboard "left" − $1 margin (dashboard/meter lag)
```

Consequences that each bit a real campaign:

- **Distinguish `metered_cost`, `ephemeral_apps`, and `billed_cost`.** `modal billing summary --json` reports gross
  `metered_cost`, which includes `volumes` storage (often 100% offset by `free_storage`). `ledger.py` tracks
  `metered_cost_breakdown.ephemeral_apps` for session compute spend (when present) and logs `billed_cost` in `status`,
  while keeping gross `metered_cost` for the workspace provider cap.
- **Zero-wait stopped-app hold tightening & exact anti-double-count (v1.2.0).** Previously, finished jobs held their
  full `timeout_s` worst-case reservation *and* got added on top of `meter_delta` until the hourly `:05` invoice landed,
  stalling tight-cap multi-stage campaigns for 40–55 min between jobs. Now:
  1. On `ledger.py complete` (non-failed jobs only), `ledger.py` queries `modal app list --json`; if Modal confirms
     `state == "stopped"` and `tasks == 0`, it tightens `held_usd` down to the server-verified actual-duration upper
     bound `ceil((actual_s + 60s) × rate_s × 1.15)` (never loosening above `reserved_usd`, and never tightening failed
     or still-active jobs).
  2. On `ledger.py reserve`, committed spend uses `max(meter_delta, reconciled + h_complete) + h_running + h_failed`,
     eliminating double-counting of completed jobs while still catching meter lag, burst overspend, and other projects.
- **The meter is the whole workspace, not your project.** Other projects on the same workspace eat your ledger's
  cap. In one ledger, `$15.44` of "spent" held only `$5.60` of its own spend. Plan for others' spend, or give each
  project its own Modal workspace.
- **Bills are still hourly for final reconciliation.** Always run `ledger.py reconcile` once the job's last hour closes
  (`~:05` past the hour) to log exact per-app `bill_usd` and `bill_to_reserve_ratio`, even though you no longer have to
  stall the next stage waiting for it.
- **Sequential ledgers.** Keep a hard per-ledger maximum (e.g. `$20`) and split bigger authorizations into ledgers s1,
  s2, … Close one before you init the next. Never reopen, relabel or reuse a ledger. A closed ledger still reconciles
  its held jobs, and those holds count against the next ledger's workspace check (`carried`).
- **A failed job blocks the ledger** until it is reconciled with evidence (app stopped, receipts pulled, bill in).
- **Month boundary:** the summary meter is month-to-date; `ledger.py` refuses to reserve across a month change. Open a
  new ledger.
- Report estimate, reservation, metered and final bill as **four separate numbers** (plus `billed_cost` delta when past
  free credits).

## 3 · Complete

When `status.json` exists on the Volume:

```bash
modal app stop -y <app-id>          # then confirm `modal app list --json` shows it stopped with tasks 0
mkdir -p runs/receipts/train_01
modal volume ls myproj-results train_01 | grep -v -e '[.]pt$' -e '/adapter' -e '/checkpoint' |
  while read -r f; do modal volume get myproj-results "$f" runs/receipts/train_01/ >/dev/null; done
python3 scripts/ledger.py complete --ledger L --job train_01          # or --failed "why"
```

Receipts only. Fetching a whole job dir once pulled a 400 MB checkpoint and completion hung for ~43 min.

## 4 · Reconcile

`ledger.py reconcile` sums `modal billing report --start … --end … -r h --json` rows whose `object_id` is the job's
app id, over **completed hours only**. It refuses while the app is listed and not stopped with tasks 0, and it refuses
a bill ≤ 0 (the bill has not landed yet: retry later). On success it records `bill_to_reserve_ratio` and prints a loud
warning if `bill > reserved_usd` so your Canary catches any CPU/RAM burst or rate drift immediately.

- **Apps age out of `modal app list` after about 2 h** (observed Sept 2026; Modal documents only "recently stopped").
  Reconcile inside that window, and never treat "missing from the list" as proof an app stopped. For an aged-out
  *completed* job, `ledger.py` bounds the lifetime from the ledger (reserve hour → finished hour + 2 h). A *failed* job
  whose app is gone needs a human decision with evidence.
- **Keep ticking until every bill is in**, including while a campaign is paused or closing. One campaign stopped its
  loop at a pause, and `$7.59` of reservations stayed stuck for ~7 h against a `$2.40` real bill.

## 5 · On uncertain completion

Lost the client, the log, or the network mid-job? Retain the reservation. Stop and inspect the recorded app, confirm
`stopped` + tasks 0, pull receipts, reconcile against the bill, and only then clear anything. **Never clear a
reservation or lock on elapsed time alone. No automatic resubmission.**

## 6 · Teardown checklist

0 live campaign apps (archive the `modal app list --json` output) · every job reconciled (or listed with the hour its
bill lands) · watchdog stopped · ledger closed · the four money numbers reported.
