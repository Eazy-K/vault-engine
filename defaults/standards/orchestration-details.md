---
layer: orchestration
keywords: [subagent, subagents, orchestration, parallel, worktree, sonnet, effort, delegation, delegate, token cost, model choice, claude code, codex, spawn_agent, hooks, agent-guard]
links:
  - "[[orchestration]]"
  - "[[vault-notes]]"
weights:
  orchestration: 0.8
  vault-notes: 0.5
---

# Orchestration details

The core rules are in [[orchestration]] (always loaded). This note maps them to each tool and explains the reasoning.

## Why
Delegating keeps the orchestrator's context clean and is cheaper on multi-turn work, because its large context is not re-read on every turn. For a single trivial call the subagent start-up overhead outweighs that (approximate, from one limited measurement), so only a truly trivial one-line or single-step change stays inline; small bounded implementation (a function and its test, two small file changes) still goes to a worker, bundled with related tasks. If you mostly work in short conversational sessions, override this with your own note at the same relative path in your data repo (a vault note replaces the engine's copy).

## When to split
- At least 2 independent, non-trivial pieces of work (e.g. reviewing several tools in parallel, writing independent modules).
- Small or tightly coupled work goes to one worker rather than several; splitting only adds token and coordination cost.

## Discovery before implementation

Discovery and implementation run in separate agents. When it is not yet known which files a task touches, a read-only `Explore` agent (no `model` given; the guard sets `haiku`) looks first and returns a list of file, symbol name (function/class) and line range, the ranges themselves where needed, and a do-not-touch list; never a prose summary. Line numbers drift, the symbol lets the worker find the spot again. The writing worker opens only the files on that list and does not search on its own. When the files are known up front, the discovery step is skipped. A `codex-worker` task is never dispatched without a file list; peer calls (the `codex` / `claude` skills) are not bound by this.

## Flow
1. **Plan:** a short plan (pieces, subagent, model/effort) may be shared when useful; it is not a gate: within an explicitly authorized scope reversible steps proceed without asking again; ask before destructive, irreversible or out-of-scope actions.
2. **Task definition:** a subagent starts with zero context: give goal, scope, file paths, acceptance criteria and only the rules this task can break. Do not paste whole rule notes.
3. **Worktree:** parallel agents that change code use separate git worktrees.
4. **Verification:** a separate worker with a clean context (Claude Code: `worker-verify`, Sonnet, read-only plus the acceptance command; input: task file, diffstat plus diff file, acceptance output (the orchestrator writes the diff to a file and passes its path with the `git diff --stat` output); the engine's verify command does the mechanical part; for UI/visual design work `worker-design-verify`, Opus, the same checks plus the PNGs from the task's `## Screenshots` command, and a missing command or PNG is FAIL (missing input)) checks the result against the spec, the diff and the acceptance command and returns PASS or FAIL plus items; the writing worker does not verify itself, the orchestrator checks only the whole. The fix list goes to a new writing worker; after two rounds the task is `blocked`. Nothing unverified is presented as correct.
5. **Merge:** PR, push, merge and `reinforce` happen only in the orchestrator.
6. Split feature work: one agent for code and tests, another for docs and PR. Keep jobs small (one PR, narrow scope) and name the function or line range when known.
7. The orchestrator watches CI itself (`gh pr checks <no> --watch`, short output); agents are not woken for it.

## In Claude Code
- Start a subagent with the `Agent` tool: `subagent_type` `worker-low`, `worker-medium`, `worker-verify` (verification only), `worker-design` (UI/visual design: layout, styling, page or component appearance), `worker-design-verify` (verification of design work) `worker-advisor` (independent Fable advisor for strategy, direction or review questions; use only when the user or orchestrator explicitly delegates one; it may write deliverables only into the output folder named in its brief, never project files) or `worker-viewer` (blind first-impression viewer for short clips: frames in, audio not evaluated, four free-form answers out, never PASS/FAIL; use only when asked; for a viewer that hears the sound run `codex_worker.py viewer --clip <path>` instead, never passing the brief) and either omit `model` or pass the worker's own configured model (default `sonnet`; `opus` for the design roles and `worker-viewer`, `fable` for `worker-advisor`). Routing to the design roles is automatic when the task is UI/visual; the orchestrator states the choice in its report. Software design (architecture, specs, ADRs) stays with `worker-medium`. The design roles are Claude-only: Codex has no counterpart yet (a `worker-design` Codex profile waits on the visual-output experiment). `general-purpose`, `fork`, `claude` and `default` are not allowed. Read-only built-ins are allowed: `Explore` (omit `model`; the guard sets `haiku`, another model is denied), `Plan` and `claude-code-guide` (inherit). Roles and models come from `models` in `vault.config.json`; `python "$VAULT_ENGINE/tools/graph.py" models` shows them.
- `isolation: worktree` only when the orchestrator has not already created the worktree; otherwise the agent opens its own and cannot write to the prompt's folder.
- Stop a subagent with `TaskStop`. An agent that returns at `maxTurns` ("partial") may keep running background work.
- Resume only if the completion notice's `subagent_tokens` (approximate last context size) is 50K or less; otherwise start a new agent with short instructions (PR number, failing test, file/line).
- The `agent-guard` hook denies disallowed `Agent` calls (enforced); `delegation-warn` and `context-warn` hooks remind the orchestrator. Adapter note: the Claude `delegation-warn` nudges after 3 inline tool calls (Claude-specific tuning). A subagent's permission requests are decided by the `permission-request` hook's policy (allow list in a worktree, else deny and log), not by a prompt, so a denied call is a blocker to report, not to retry.
- Each worker role has one turn cap (`budgets.roles` in `vault.config.json`: `worker-low` 20, `worker-medium` 60, `worker-verify` 25, `worker-design` 60, `worker-design-verify` 25, `worker-viewer` 12, `worker-advisor` 30 by default); the `subagent-log` SubagentStop hook warns at 80% and blocks at 100% of it with a request for a short `blocked` report. Tokens are measured, not capped.
- Definitions live in `$VAULT_ENGINE/tools/claude-agents/` and are copied to `~/.claude/agents/`. Subagents do not load `CLAUDE.md` at startup (`omitClaudeMd: true`), but reading vault files adds `CLAUDE.md`/`AGENTS.md` as nested memory, so the definitions say not to follow it.

## In Codex
- Start a subagent with `spawn_agent` and `agent_type: worker-low` or `worker-medium`; never `default`. The worker TOML profiles set model and effort (there is no model parameter). Codex has no read-only built-in agents; only the two workers may be spawned (no design roles).
- Stop a subagent with `interrupt_agent`; confirm it stopped before giving the same work to a new one. Completion notices give no history size, so do not resume; start a new agent.
- A Codex session the user opens directly is a free agent: while orchestration is active (`VAULT_ORCH`) the `orchestration-context.py` SessionStart hook gives it the free agent rules, not the core rules, and its delegation reminders stay silent. Codex started by `codex-worker` (`VAULT_CODEX_DEPTH` set) is a worker that follows its brief and still gets the core rules. The same hook gives the vault pointer in every recognised folder. The `developer_instructions` managed block (installed by `user-config --install`) keeps only the test-output rule.
- Hooks: `context-warn` on every prompt; `delegation-warn` nudges once per turn at 8 inline calls (Codex adapter). Coordination calls (`collaborationspawn_agent`/`wait_agent`/`send_message`/`followup_task`/`interrupt_agent`, verified on Codex CLI 0.160.0) are not counted. Subagent calls are detected through the rollout `session_meta` and excluded.
- `agent-guard` (PR #117 matcher): a PreToolUse deny for spawns was enforced live on Codex CLI 0.160.0 (Windows, 2026-10-14); 0.159.2 did not dispatch it (openai/codex#49736); other versions are unverified. Re-run `codex-hooks --probe-deny` after Codex updates (or dismiss the doctor notice with `--ack-deny`).
- A read-only orchestrator does not work: workers inherit the parent's sandbox (the worker profile's `sandbox_mode` is ignored; tested on 0.159.2), and it would block the orchestrator's own commits.

- Codex worker (ADR 0016; the `codex-worker` skill, no relay subagent): routing is manual, only when the user asks for Codex. (1) The orchestrator opens the worktree and branch itself and supplies the file list in the task's Files section. (2) It runs the wrapper (command below) directly in the background (Bash `run_in_background`). Real work uses the task file (`--task`); `--prompt-file` is for smoke tests only. (3) Model and effort come from the installed profile (`agents` folder of the Codex home), else from `tools/codex-agents/*.toml`; rules always from `tools/codex-agents/*.toml`; `--profile` defaults to `worker-medium`, and `worker-low` only when the user explicitly asks. (4) It runs in `workspace-write` mode and Codex cannot commit in a worktree; `--commit` makes the wrapper save the changes as a WIP commit. (5) When done, read the report (status, changed files, evidence, blocker), run `worker-verify` on the diff, then open the PR.
```
python "$VAULT_ENGINE/tools/graph.py" codex-worker --task <id|path> --worktree <dir> --commit
```
- The verifier stays `worker-verify`; `danger-full-access` is never used.

## Inbox tasks and engine updates
- Tasks from `inbox/` (see the `inbox` note): worker prompts (`codex-worker`) carry the task's `## Files` section as a separate block before the task body.
- `worker-design` runs the task's `## Screenshots` command before reporting and `worker-design-verify` reads the PNGs; without that section the verifier answers FAIL (missing input).
- When an orchestrator hands a task to a worker, it gives the worker only the task path.
- When a task ends, the status and lessons notes are updated by a `worker-low` subagent; the orchestrator does not edit these notes inline.
- `stats` also shows, when the delegation hook has logged them, how often the orchestrator did multi-call work inline.
- `update --all` (run once the user agreed) refreshes hooks, agent files and model settings without prompts.

## Models
`python "$VAULT_ENGINE/tools/graph.py" models` shows the effective role-to-model config and whether the tool settings match; `--orchestrator`, `--effort`, `--worker-low`, `--worker-low-effort`, `--worker-medium`, `--worker-medium-effort`, `--worker-verify`, `--worker-verify-effort`, `--worker-design`, `--worker-design-effort`, `--worker-design-verify`, `--worker-design-verify-effort`, `--worker-viewer`, `--worker-viewer-effort` change it (`--this-computer` for one machine), `--apply` writes it out. This command manages Claude worker models only; Codex worker model/effort come from the installed `worker-*.toml` in the `agents` folder of the Codex home, else from `tools/codex-agents/worker-*.toml` (customized copies are kept and reported by doctor).

## Other tools
Without subagent support, work proceeds with a single agent.
