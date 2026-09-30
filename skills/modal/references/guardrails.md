# Guardrails: independent stopping layers

Goal: **losing the laptop, the network or the agent's quota can never cost more than one bounded window.** Every
layer below runs on Modal or in a ledger, and each works when the others fail.

## The layers

| # | Layer | Where it runs | Stops |
|---|---|---|---|
| 1 | In-container work deadline (TERM → KILL of the child's process group) | the job container | runaway work |
| 2 | Parent self-exit ~30 s after the deadline, even if a Volume commit blocks | the job container | a wedged cleanup |
| 3 | Function `timeout` | Modal platform | a wedged container |
| 4 | Replay guard: fixed, non-renewable ticket expiry + atomic job-start claim (e.g. "output dir must not exist") checked **before** model load | the job container | delayed or replayed inputs, double dispatch |
| 5 | Watchdog cron app, or a per-job CPU guardian (below) | a separate small CPU app | an app whose containers keep failing during startup, or a campaign past its deadline |
| 6 | Ledger reservation held until the bill | local disk | spend you cannot see yet |

A local `.get(timeout=...)` is **not** a remote cancellation and never proves billing stopped.

## Watchdog (campaigns)

Deploy a small cron app (CPU, every ~5 min; `modal deploy`, since scheduled functions only persist on deployed apps)
that stops your campaign's apps **by exact app name** once they are older than their maximum healthy lifetime or past
the campaign deadline.

- Stop only overdue apps of this campaign. Never "stop everything": other projects share the workspace.
- Dispatch nothing so late that its worst-case lifetime crosses the deadline. **Extend the deadline (redeploy) before
  that point, not after** — a watchdog once killed a healthy run mid-window.
- Test it once: a dummy app plus a killed client, and watch the watchdog stop it.
- Stop the watchdog at teardown; it is an app too.

## CPU guardian (single high-stakes jobs)

Before any GPU dispatch, start a minimal CPU app (stdlib + `modal` only, same Python minor version as your local
client for serialization) that calls app-stop on the job's app at a fixed deadline. Wait for its acknowledgement;
**no guardian ack, no GPU launch.** Successful work signals the guardian to finish early. Count the guardian's
lifetime in the reservation.

Why both a deadline and a guardian: a container that repeatedly fails during imports never reaches your in-process
deadline, and platform restarts can outlive `retries=0`. The guardian stops the *whole app* from outside.

## Locks and dispatch concurrency

- One active-dispatch lock per campaign (a Modal `Dict` or a file on the Volume), acquired before dispatch and
  recorded with the app id.
- Clear a lock only after the recorded app is confirmed `stopped` with tasks 0 and its receipts are pulled. Never on
  elapsed time.
- GPU concurrency is a budget decision. Default to one GPU worker; raise `max-in-flight` only with the owner's
  authorization, and size the cap per `budget-guard.md` §2.

## Emergency recovery

```bash
modal app list --json                   # find YOUR recorded app id; never stop unrelated apps
modal app stop -y <recorded-app-id>
modal app list --json                   # confirm state stopped, tasks 0
```

Then: retrieve committed receipts, inspect billing, keep the reservation, reconcile after the bill, clear the matching
lock, and resume only under a **new** job id with a new reservation.

## Known limits (say them out loud)

Image builds, Volume storage, provider recovery anomalies and billing lag can add cost outside a job's reservation.
The ledger is not an account spending limit; the Modal dashboard workspace limit is the provider-side backstop —
never bypass it. A control-plane outage could prevent app-stop; layers 1–3 remain independent fallbacks.
