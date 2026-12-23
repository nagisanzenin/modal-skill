# Modal Skill

**A field-tested playbook that teaches your coding agent to run GPU jobs on [Modal](https://modal.com) without
burning money: detached and bounded in the cloud, reserved before dispatch, reconciled against the real bill.**

One skill, native installs on Claude Code, OpenAI Codex, Antigravity, Pi, Hermes, ZCode, and anything else that reads
the [Agent Skills](https://agentskills.io) `SKILL.md` standard. Built on the
[omniplugin](https://github.com/nagisanzenin/omniplugin) pattern: one portable core, thin per-platform glue.

## Why

Agents are good at writing `modal run` and bad at noticing that their shell died, the job is still billing, the retry
doubled the spend, or the "spent" number includes another project. This skill is what one week of multi-agent GPU
campaigns (parallel H100 jobs, hard dollar caps, laptop and cloud drivers) taught, distilled into rules an agent
follows by default. Every rule has a receipt in [`lessons.md`](skills/modal/references/lessons.md).

## What your agent gets

| Piece | What it does |
|---|---|
| [`SKILL.md`](skills/modal/SKILL.md) | 10 golden rules, a task router, the standard job loop, the reporting contract |
| [`references/run-pattern.md`](skills/modal/references/run-pattern.md) | onboarding, `--detach` launches, server-side bounds, windows + resume, canary-first, image and inner-script rules |
| [`references/budget-guard.md`](skills/modal/references/budget-guard.md) | the reservation formula, the two refusal checks, complete → reconcile against hourly per-app bills |
| [`references/guardrails.md`](skills/modal/references/guardrails.md) | independent stopping layers: deadlines, replay guard, watchdog cron, CPU guardian, emergency recovery |
| [`references/gpu-sizing.md`](skills/modal/references/gpu-sizing.md) | measured fits and timings (T4 → H100), honest latency benchmarking, when *not* to use Modal |
| [`references/payloads-data.md`](skills/modal/references/payloads-data.md) | shipping code without import holes, content-addressed data, macOS tar traps |
| [`references/drivers.md`](skills/modal/references/drivers.md) | one driver per campaign, multi-agent etiquette, cloud agent sessions, macOS gotchas |
| [`references/lessons.md`](skills/modal/references/lessons.md) | 32 symptom → cause → fix rows |
| [`scripts/ledger.py`](skills/modal/scripts/ledger.py) | stdlib-only live cost quoter & budget ledger: `quote / init / reserve / dispatched / complete / reconcile / status / close`, refuses under-reservations at $0 |
| [`scripts/modal_task.py`](skills/modal/scripts/modal_task.py) | a detached, server-bounded task template with a replay guard and a `status.json` done marker |
| [`scripts/selftest.py`](skills/modal/scripts/selftest.py) | ledger tests against a fake `modal` CLI: no account, no network, no spend |

## Install

| Platform | Install | Invoke |
|---|---|---|
| **Claude Code** | `claude plugin marketplace add nagisanzenin/modal-skill` then `claude plugin install modal-skill@modal-skill` | auto, or `/modal-skill:modal` |
| **OpenAI Codex** | `codex plugin marketplace add nagisanzenin/modal-skill` then `codex plugin add modal-skill@modal-skill` | auto, or `$modal` |
| **Antigravity** | `agy plugin install https://github.com/nagisanzenin/modal-skill` | auto, or `/modal` |
| **Pi** | `pi install git:github.com/nagisanzenin/modal-skill` | auto, or `/skill:modal` |
| **ZCode** | Settings → Plugin Management → Discover → `+` add `github.com/nagisanzenin/modal-skill` | auto |
| **Hermes Agent** | `git clone https://github.com/nagisanzenin/modal-skill ~/modal-skill`, then add `~/modal-skill/skills` to `skills.external_dirs` in `~/.hermes/config.yaml` | auto, or `/skill modal` |
| **OpenClaw** | `openclaw plugins install modal-skill --marketplace nagisanzenin/modal-skill` | auto |
| **Anything that reads `SKILL.md`** | copy or symlink `skills/modal/` into the platform's skills directory (e.g. `~/.agents/skills/modal`) | auto |

The skill folder is self-contained (`SKILL.md` + `references/` + `scripts/`), so even installers that copy a single
skill directory get everything it needs.

Verify any install (CPU only, ~1 s):

```bash
python3 <install-path>/skills/modal/scripts/selftest.py     # prints: ok
```

### Honest status (per the omniplugin rule: verified-live or say so)

- **Claude Code — manifests verified, live load not yet:** `claude plugin validate` passes on the marketplace, the
  plugin manifest and the skill (2026-09-30). A live install-and-invoke check is still owed.
- **Selftest — verified** on macOS.
- **Codex, Antigravity, Pi, ZCode, Hermes, OpenClaw — not verified live yet.** The manifests mirror
  [omniplugin](https://github.com/nagisanzenin/omniplugin)'s, which mirror engram's shipped layout. The skill is plain
  markdown plus two stdlib scripts, so the worst failure mode is a skill that does not register; the copy-the-folder
  route is the fallback that always works. Tell me what you see and this section gets upgraded.
- **No hooks, no subagents, no background processes.** Nothing runs unless your agent invokes it; nothing talks to the
  network except the `modal` CLI calls `ledger.py` makes when you run it.
- `ledger.py` uses POSIX file locking: macOS, Linux, WSL. Native Windows is not supported.

## Use it

Just ask your agent to do Modal work — "train this on an A100 on Modal, cap $5", "why is my Modal job still billing",
"reconcile yesterday's runs". The skill loads on its own and the agent will:

1. ask for an explicit dollar cap and write it into a ledger,
2. reserve a worst-case amount per job and refuse, at $0, anything that would cross the cap,
3. launch detached with deadlines that live on Modal, canary first,
4. fetch receipts (never weights), stop apps by exact id, and reconcile each reservation against the real hourly bill,
5. report estimate, reservation, metered and final bill as four separate numbers.

## Scope

Measured on Modal client 1.5.x–1.7.1 (September–December 2026), with small encoders (149M–421M), a 27B LoRA, and 30B
Sparse MoE (`llama.cpp` GGUF) runs. Modal's API, limits and prices move; `ledger.py quote` and hardware-backed
`ledger.py reserve` query `modal billing rates --json` live (accounting for additive `max(request, actual)` CPU + RAM
charges on top of GPU). Facts about the CLI, billing rates, and SDK were re-checked against client 1.7.1 and the
official docs on 2026-12-23.

Not affiliated with Modal Labs.

## More from the same workshop

[omniplugin](https://github.com/nagisanzenin/omniplugin) · [engram](https://github.com/nagisanzenin/engram) ·
[effortmining](https://github.com/nagisanzenin/effortmining) · [idiolect](https://github.com/nagisanzenin/idiolect) ·
[less](https://github.com/nagisanzenin/less)

---

<sub>MITNC-1.0 · Distilled from running real GPU campaigns on a small budget, so the next agent starts from rules instead of
re-paying for them.</sub>
