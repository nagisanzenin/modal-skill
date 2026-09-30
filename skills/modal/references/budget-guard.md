# Budget guard: reserve → dispatch → complete → reconcile

Driven by `scripts/ledger.py` (stdlib only; talks to Modal only through the `modal` CLI; POSIX file locking, so
macOS/Linux/WSL). Copy it into the project's `scripts/` so the ledger and the code that wrote it stay together.

```bash
python3 scripts/ledger.py init       --ledger runs/ledger_s1.json --cap 10 --workspace-left 25 \
                                     [--max-in-flight 1] [--previous runs/ledger_s0.json] --authorization "..."
python3 scripts/ledger.py reserve    --ledger L --job train_01 --usd 1.90
python3 scripts/ledger.py dispatched --ledger L --job train_01 --app-id ap-XXXX
python3 scripts/ledger.py complete   --ledger L --job train_01 [--failed "why"]
python3 scripts/ledger.py reconcile  --ledger L --job train_01      # after the bill for its last hour
python3 scripts/ledger.py status     --ledger L
python3 scripts/ledger.py close      --ledger L --reason "why"
```

## 1 · Reservation per job

```
R = (schedule allowance + startup + work + cleanup + idle + overshoot) × rate × 1.10
rate = GPU $/s + cores × per-core $/s + GiB × per-GiB $/s       (from `modal billing rates`; count every container)
```

Worked example (list prices, Sept 2026 — re-read `modal billing rates`, prices move): one H100 + 2 physical cores +
48 GiB ≈ $0.001097 + 2 × $0.0000131 + 48 × $0.00000222 ≈ $0.00123/s. With 120 s dispatch allowance + 90 s startup +
1,100 s work + 60 s cleanup + 2 s idle + 30 s overshoot = 1,402 s → R ≈ 1,402 × 0.00123 × 1.10 ≈ **$1.90**.
Keep a per-job ceiling (e.g. $2) and size windows under it. Count a guardian/watchdog container's whole lifetime too.
`timeout` applies per attempt, and a preempted GPU input restarts: the replay guard (`guardrails.md` layer 4) is what
keeps a restart from doubling the work, and the ledger keeps the reservation until the real bill shows what happened.

## 2 · The two checks (at every reserve; a refusal costs $0)

```
session:   spent + held + R ≤ ledger cap           spent = max(meter_high − baseline, Σ reconciled bills)
workspace: meter_high + carried + held + R + buffer ≤ workspace cap
workspace cap = meter at ledger creation + owner-stated dashboard "left" − $1 margin (dashboard/meter lag)
```

Consequences that each bit a real campaign:

- **The meter is the whole workspace, not your project.** Other projects on the same workspace eat your ledger's
  cap. In one ledger, $15.44 of "spent" held only $5.60 of its own spend. Plan for others' spend, or give each project
  its own Modal workspace.
- **Double count → size the cap at ≈ 2 × the reservations in flight.** A finished but unreconciled job counts twice:
  once in the meter (its real cost b) and once in `held` (its reservation R). Cap ≳ other spend + Σ(b + R) + R_next ≈
  2 × ΣR when b ≤ R. A smaller cap is still safe, but jobs then serialize behind hourly bills (8 jobs took ~5 h at a
  cap that held 3 reservations).
- **Bills are hourly.** A reservation can be released only after the bill for the last hour the job touched, a few
  minutes past the next hour boundary (stopped 19:12 → reconcile from ~20:05).
- **Sequential ledgers.** Keep a hard per-ledger maximum (e.g. $20) and split bigger authorizations into ledgers s1,
  s2, … Close one before you init the next. Never reopen, relabel or reuse a ledger. A closed ledger still reconciles
  its held jobs, and those holds count against the next ledger's workspace check (`carried`).
- **A failed job blocks the ledger** until it is reconciled with evidence (app stopped, receipts pulled, bill in).
- **Month boundary:** the summary meter is month-to-date; `ledger.py` refuses to reserve across a month change. Open a
  new ledger.
- Report estimate, reservation, metered and final bill as **four separate numbers**.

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
a bill ≤ 0 (the bill has not landed yet: retry later).

- **Apps age out of `modal app list` after about 2 h** (observed Sept 2026; Modal documents only "recently stopped"). Reconcile inside that window, and never treat "missing from the list" as proof an app stopped. For an aged-out *completed* job,
  `ledger.py` bounds the lifetime from the ledger (reserve hour → finished hour + 2 h). A *failed* job whose app is
  gone needs a human decision with evidence.
- **Keep ticking until every bill is in**, including while a campaign is paused or closing. One campaign stopped its
  loop at a pause, and $7.59 of reservations stayed stuck for ~7 h against a $2.40 real bill.

## 5 · On uncertain completion

Lost the client, the log, or the network mid-job? Retain the reservation. Stop and inspect the recorded app, confirm
`stopped` + tasks 0, pull receipts, reconcile against the bill, and only then clear anything. **Never clear a
reservation or lock on elapsed time alone. No automatic resubmission.**

## 6 · Teardown checklist

0 live campaign apps (archive the `modal app list --json` output) · every job reconciled (or listed with the hour its
bill lands) · watchdog stopped · ledger closed · the four money numbers reported.
