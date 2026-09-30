# modal-skill: maintainer notes

This repo ships one Agent Skill, `skills/modal/`, with thin per-platform manifests (`.claude-plugin/`, `.codex-plugin/`,
`.agents/plugins/`, root `plugin.json`), following https://github.com/nagisanzenin/omniplugin.

- The skill folder is the portable core and must stay self-contained: `SKILL.md`, `references/`, `scripts/`. Never make
  it depend on files outside `skills/modal/`.
- Scripts stay stdlib-only. Run `python3 skills/modal/scripts/selftest.py` before every commit.
- Every rule needs a receipt: a new lesson goes into `references/lessons.md` as symptom → cause → fix, with the date.
- Modal facts are dated (client 1.5.5, 2026-09-30). When you touch one, re-check it against `modal --help` or
  modal.com/docs and update the date in README "Scope".
- Release: bump `version` in `.claude-plugin/plugin.json` and `.codex-plugin/plugin.json` together, update README
  honest status, tag `vX.Y.Z`.
- Before adding a root-level file or directory, check which platforms scan that name (omniplugin rule R9).
