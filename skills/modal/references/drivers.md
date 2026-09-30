# Drivers: who launches, from where

## Exactly one driver per campaign

Two agents, two schedulers (cron/launchd/cloud triggers) or a laptop plus a cloud session dispatching the same work
will double-spend and write conflicting commits. Before a handoff, **uninstall** the old driver's scheduler and
heartbeat tasks; the new driver starts only after that. Hand off state as a tarball (no `._*`, no symlinks, no
weights) plus a short handoff doc: open ledger, held reservations and their bill hours, live apps, next action.

## Multiple agents on one workspace

- One app name per job or campaign (`<project>-<agent>-<task>`), never a shared app name another agent may use.
- Write a claim (a shared CLAIMS file or lock) before `modal run`.
- Don't take a GPU class another agent is using when the workspace GPU limit is tight.
- `modal app list` before every launch: a relaunch while the old app runs means N GPUs billing.

## Cloud agent sessions as the driver (e.g. Claude Code on the web)

| Need | Do |
|---|---|
| Reach `api.modal.com` | environment network access **Full** (a "Trusted" allow-list blocked it) and `pip install 'modal[api-proxy-support]'` |
| Tokens | `MODAL_TOKEN_ID`, `MODAL_TOKEN_SECRET`, `HF_TOKEN` as environment variables in the environment settings; never in chat, never printed, never committed |
| Private repo | install the platform's GitHub App on the account that owns the repo |
| Permissions | expect no bypass mode; auto-approval may block commands it reads as destructive (e.g. `ln -sf` over an existing link) |
| Bootstrap | create-only steps: venv if absent, link only if absent (stop if it differs), restore state only into an empty place, pull data by sha; never `rm`, never overwrite |
| Liveness | idle sessions are reclaimed and their background shells die: keep a monitored loop running; cloud jobs stay bounded anyway |
| Linux | no `caffeinate`; the clock is UTC |

## Local machine gotchas (macOS)

- There is no `timeout` command (and usually no `gtimeout`). Use a polling loop with a max count, or Python
  `subprocess.run(..., timeout=)`.
- For long waits: `nohup caffeinate -ims <cmd> &`.
- Do not `source` a `.env` that also sets your ledger or config variables. Export single keys.
- Agents misstate times: run `date` (with your `TZ`) before saying when a bill lands or a deadline hits.
- Disk is a budget: fetch receipts, not weights, and delete scratch when the task ends.
