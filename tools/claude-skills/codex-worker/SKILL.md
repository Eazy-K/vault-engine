---
name: codex-worker
description: Hand one vault task to Codex through the codex-worker wrapper. Use on `/codex-worker <task>` and on requests like "Codex'e yaptır" or "have Codex do it".
---

Run the wrapper directly in the background (Bash `run_in_background`), with the task file and the worktree you created. No relay subagent.

```
python "$VAULT_ENGINE/tools/graph.py" codex-worker --task <id|path> --worktree <dir> --commit
```

Wait for it to finish, then read its report (status, changed files, evidence, blockers). Then run worker-verify on the diff and open the PR.

Full procedure (worktree and branch setup, `--profile`, `--prompt-file` only for smoke tests, verification): the "Codex worker" bullet in the "In Codex" section of the `orchestration-details` standard note.

## Blind viewer

When the orchestrator wants a blind first impression of a clip that includes its sound (the Claude `worker-viewer` sees frames only), run the viewer instead of a task:

```
py -3 "$VAULT_ENGINE/tools/codex_worker.py" viewer --clip <path>
```

The creative brief is never passed on (`--brief` is ignored); `--lang en` switches the answer from Turkish. Report the four answers and the `Audio:` line as they are, with no PASS/FAIL or score of your own. Any non-zero exit (old codex, invalid output, timeout) is reported with its reason; do not retry with another model.
