# Payloads and data

## Code payload

`scripts/modal_task.py` tars `PROJECT_ITEMS` into a base64 bundle and unpacks it in the container.

- **Every file a job command references must be in the payload.** Build `PROJECT_ITEMS` from the command list and
  test the bundle (unpack it into a temp dir and run the import) before paying for a GPU.
- **Ship the whole import graph.** A package `__init__.py` that eagerly imports a CLI or heavy submodule drags files
  you did not ship (`ModuleNotFoundError` in the container). Make package `__init__` exports lazy, or ship the
  subpackage whole.
- Tar on macOS with `COPYFILE_DISABLE=1` (and exclude `._*`). AppleDouble `._*` files broke a UTF-8 merge step on
  Linux. The template already skips `._*` and `.pyc`.
- **Never ship symlinks**, least of all ones pointing into a home directory.
- Never ship `.env`, tokens or credentials. Secrets reach containers through `modal.Secret`.
- Data-pipeline shape bugs are cheapest to find on CPU: run one batch of the real collate/pad path locally
  (e.g. pad variable-length dims to the batch max before `torch.cat`; collate dataset items, not raw records).

## Data

- **Gitignored data exists only where it was built.** Use a content-addressed store: a private dataset repo (e.g. on
  Hugging Face) with blobs at `blobs/<sha[:2]>/<sha>`, never overwritten, plus a `data/MANIFEST.json` in git mapping
  path → {sha256, size}. Job configs pin the shas they read. `push` after building; `pull --config <job>` before
  launch verifies every sha and writes atomically. A missing sha blocks the launch; it is not a reason to rebuild.
- **Pin the Python that built the data.** Float `sum()` changed between Python 3.11 and 3.12+, so a rebuild on
  another minor version produced different bytes (and different shas).
- **Held-out / sealed evaluation data never goes to git or a shared store.** A cloud host that needs it pulls it from
  a private Modal Volume.

## Volumes

- One results Volume per project, one directory per job id. Checkpoints and adapters stay there.
- `vol.commit()` after writing; print the paths you wrote.
- `modal volume get <vol> <remote> <local> --force` for receipts only (see `budget-guard.md` §3).
