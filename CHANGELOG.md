# Changelog

All notable changes to vault-engine. Versions follow [SemVer](https://semver.org/); while the version is 0.x, minor releases may include breaking changes, listed under **Upgrade notes**. A release that raises the vault data schema says so there (`schema N`) and asks to bring every computer that shares the vault to 0.3.0 or later first: 0.1.0 and 0.2.0 have no schema check.

## [0.22.0] - 2026-12-17

### Added
- `uninstall` removes what the installers wrote. Dry run by default (lists every piece it would remove and every piece it keeps, with the manual step); `--apply` writes, backing up each edited file as `<name>.bak-<date>`; `--orchestration` removes only the orchestration layer (the leftovers `doctor` lists under the memory profile) and keeps the memory-layer pieces. Removed only when provably the engine's: hook entries pointing at `claude-hooks/<name>.py` or `codex-hooks/<name>.py`, a `statusLine` running `statusline.py`, the `vault-engine` marker blocks in Codex `config.toml`, `rules/default.rules` and the workspace `AGENTS.md`/`CLAUDE.md`, and worker agent, skill and Codex worker files identical to a shipped version. Edited files, `model`/`effortLevel`, merged settings keys, `tool_output_token_limit`, `[hooks.state]` entries, `*.bak` files, environment variables and the engine and data folders are only listed. `docs/agent-setup.md` ("How to undo") and `docs/commands.md` ("Switching to memory") lead with it.
- Install profile `memory`: `init <data> --profile memory|full` writes `"profile"` to `vault.config.json` (absent means `full`, so existing vaults are unchanged). A memory vault gets `templates/AGENTS.memory.md` (no orchestration paragraph) as `AGENTS.md`; `setup` installs no worker agents or skills; `claude-hooks --install` installs only `reinforce-check`, `git-guard` and the statusLine; `update` skips the agents, models and user-config steps and runs the Codex step for the one vault-pointer hook entry only (see the Codex vault instruction entry under Changed); `doctor` and `context` do not warn about what the profile leaves out.
- `VAULT_ORCH=off` switches the orchestration layer off for one session without uninstalling anything: the orchestration hooks (`agent-guard`, `budget-guard`, `read-guard`, `context-warn`, `delegation-warn`, `subagent-log`, `permission-request`) become inert, and `context`/`query` skip the `layer: orchestration` notes and stop reporting worker, model and hook drift. `git-guard`, `reinforce-check` and the statusLine keep working. The shared check is `tools/orch_gate.py`; see "Turning the orchestration layer off for one session" in `docs/commands.md`.
- `tools/claude-hooks/orchestration-context.py`, a SessionStart hook (full profile only) that injects the short orchestration rule while orchestration is active.
- Codex follows `VAULT_ORCH=off` too (`$env:VAULT_ORCH = "off"; codex`): the Codex `agent-guard`, `context-warn`, `delegation-warn` and `subagent-log` hooks go inert through `orch_gate.py` (any error keeps them active), `git-guard` stays on. New `tools/codex-hooks/orchestration-context.py`, a SessionStart hook installed by `codex-hooks --install` (documented Codex `hookSpecificOutput.additionalContext`), delivers the orchestration rule from `defaults/config/codex/orchestration-instructions.md` only while orchestration is active. Install commands still use the installed profile only.
- `init --demo` copies `examples/demo-vault/` into the new data repo before the initial commit (never overwriting).
- Folder scope: the orchestration rule and the orchestration hooks now reach only a session that started in a folder the engine recognises (a project root and anything under it, a `machine --map` folder, the data folder, the engine folder, and git worktrees of those). In any other folder the Claude `orchestration-context` hook adds no rule and the 8 orchestration hooks (`agent-guard`, `budget-guard`, `context-warn`, `delegation-warn`, `permission-request`, `read-guard`, `subagent-log`, `orchestration-context`) and their 5 Codex counterparts (`agent-guard`, `context-warn`, `delegation-warn`, `subagent-log`, `orchestration-context`) stay silent, exactly like `VAULT_ORCH=off`. One definition, `orch_gate.in_scope`; `active()` now means profile `full` AND `VAULT_ORCH` not off AND recognised folder. The folder is the one the session started in (Claude: `CLAUDE_PROJECT_DIR`, else the hook input's `cwd`; Codex: the hook input's `cwd`), so a `cd` does not change it. Claude `git-guard` keeps blocking force push and `--no-verify` in every folder; only its sub-agent push, merge and branch-delete ban follows the scope (the Codex `git-guard` has the same ban and the same scope, see the next entry). The status line drops only its `vault` section outside. `docs/commands.md` has the table of what arrives where and the known limits.
- The Codex `git-guard` now bans sub-agent push, merge, `gh pr merge`, branch deletion and `worktree remove` like the Claude one, inside the folder scope only (force push and `--no-verify` stay blocked everywhere). A call is a sub-agent's when its payload has a non-empty `agent_id` or `agent_type` (measured on Codex CLI 0.177.3; role names are never matched), else the rollout's first record (`transcript_path`) decides; an unreadable rollout means the main session. The `hooks.json` entry is unchanged since v0.21.0, so no `/hooks` re-approval is needed for this change.
- The Claude `orchestration-context` hook adds one fixed sentence after the rule: read `<data>/AGENTS.md` first if it is not in context, so the rule never arrives without the vault.
- `doctor` prints an `INFO` when run from a folder the engine does not recognise (with the `machine --project-root` and `machine --map` commands) and one when a project root is the home folder or a drive root; the exit code is unchanged.

### Changed
- `init` on a new data folder without `--profile` now installs the `memory` profile (it used to give `full`) and prints how to turn the orchestration layer on (`init <data> --profile full`); `doctor` under memory names the same command, and `--profile` help says so. An existing vault keeps its profile: a config without `"profile"` still reads as `full`.
- The Codex orchestration rule moved out of the static `developer_instructions` block (`defaults/config/codex/developer-instructions.md` keeps the test-output rule only; the vault pointer moved to the hook too, see the Codex vault instruction entry below) into `defaults/config/codex/orchestration-instructions.md`. Run `update --all` (or `user-config --install` and `codex-hooks --install`, then approve the new hook with `/hooks`) so an existing `config.toml` block is replaced and the hook is installed; a custom `<data>/config/codex/developer-instructions.md` that still holds orchestration text keeps it always on until you move it.
- `models --apply`, `codex-hooks --install --agents-only` and `user-config --install` now refuse a vault whose installed profile is `memory` (one line, exit code 1, nothing written); `--force` overrides. Dry runs and checks are unchanged, and `update` is unaffected: it skips the models and user-config steps under memory and runs the Codex step for the pointer entry only. `docs/commands.md` says how to switch to `full`.
- `queue-runner` and `codex-worker` refuse the same way under the installed `memory` profile (one line, exit code 1, nothing done; `--force` overrides; `--dry-run` and `--print-schedule` are not refused). They are deliberately not tied to `VAULT_ORCH` or the folder scope: those are per-session switches and a scheduled job has no meaningful session folder.
- Default notes no longer mention workers where the memory profile reads them: the worker-specific parts of the `inbox` and `agents-details` notes and the inbox task template moved into `standards/orchestration-details` (new section "Inbox tasks and engine updates"), leaving a neutral pointer.
- With orchestration off (profile `memory` or `VAULT_ORCH=off`), notes marked `layer: orchestration` are skipped wherever they live, and a data-folder note with the same id as a marked default note (for example your own `standards/orchestration`) is skipped too, so `context` output now differs with the switch on and off in vaults that carry their own copies. Previously only the engine's default notes were skipped.
- The orchestration paragraph moved out of the static `templates/AGENTS.md` (template revision 17, also in `AGENTS.memory.md`, so `update` offers the new text). It reaches a full-profile session with orchestration active through the core note `standards/orchestration` and the new SessionStart hook; run `update --all` once per computer to install that hook (`doctor` warns until then).
- `standards/vault-notes.md`: the status and lessons update is delegated to `worker-low` only when the orchestration layer is in use.
- `doctor` under the memory profile prints one `INFO` block listing orchestration pieces of an earlier full install that are still installed (engine hook entries in Claude `settings.json` and Codex `hooks.json`, worker agent files, the `codex-worker` skill, Codex worker files); it never matches your own hooks or agents and never changes the exit code. `init <data> --profile memory` on an existing vault points at it. New "Switching to memory" section in `docs/commands.md`; nothing is uninstalled automatically.
- `docs/agent-setup.md` explains the install profiles where the reader chooses how to install, and "How to undo" now lists every agent, skill, hook entry, statusLine, Codex file, `config.toml` block and routing line the installers write, in an order that removes hook entries before the engine folder.
- Python requirement stated the same everywhere: 3.10+ (CI runs 3.10 and 3.13), 3.11+ only for Codex `config.toml` settings (`tomllib`).
- `doctor` and the `context` update hint tell a worker agent file you edited (kept by `update --all`) from a stale shipped one: stale keeps the `WARN` and `update --all`; edited is an `INFO` naming the file and how to get the shipped version back (delete it and run the update command). The same for Codex worker `.toml` files. Same test as the updater (earlier shipped versions count as stale, anything else as edited).
- `doctor` prints an `INFO` per data-repo note that shadows an engine default note marked `layer: orchestration` (your copy is used, engine updates to it do not reach it) and for an `inbox/_template.md` that differs from the shipped template.
- The Codex `orchestration-context.py` SessionStart hook injects nothing on `resume` when the session's rollout already holds the rule (startup, clear, compact and a resume without the rule still inject; an unreadable rollout injects). No further `/hooks` re-approval is needed for this change on an install that already had the entry: Codex's trust hash covers the `hooks.json` entry (event, matcher, command), not the script's contents. (Coming from v0.21.0 the entry itself is new; see Upgrade notes.)
- `docs/commands.md` lists the known limits of `VAULT_ORCH`: not retroactive for resumed sessions, trimmed any-case value parsing.
- `eval` and `context` are faster with the same results: keyword scoring caches each note's stems, `.graph/embeddings.json` is parsed once per run instead of once per query, and missing embeddings are requested in batches of 64 (with a progress line on stderr for a large rebuild, and the cache saved if a batch fails). On a 274-note vault `eval --no-semantic` went from 88 s to 2 s and a warm `context` from 12 s to 3-4 s.
- The Codex vault instruction ("read `<data>/AGENTS.md` first") no longer sits in the static `developer_instructions` block or in `~/.codex/AGENTS.md`, which Codex reads in every folder. The `orchestration-context.py` SessionStart hook (coming from v0.21.0 this entry is new and needs one `/hooks` approval, see Upgrade notes) gives it when the session's start folder is recognised, in every profile and with `VAULT_ORCH=off`; the orchestration rule stays tied to the full gate. Each text has its own resume marker, so a resume adds only what the rollout lacks. Codex subagents get neither.
- `codex-hooks --install` under the memory profile installs only that one hook entry (no workers; `--agents-only` still refuses), `update` runs the step under memory, and `doctor` under memory checks the entry and does not list it as a leftover.
- `setup --user-level` no longer writes `~/.codex/AGENTS.md` (the Claude `CLAUDE.md` part is unchanged); `docs/agent-setup.md` no longer recommends it for Codex. New `user-config --cleanup-pointer [--install]` and the `update --all` step remove the line an older `setup --user-level` wrote when it matches exactly, and the old pointer line in the engine block of `config.toml`, on every profile. `doctor` warns about a different pointer line in `~/.codex/AGENTS.md` and about a data-repo `developer-instructions.md` that still tells Codex to read `AGENTS.md` (never rewritten).
- When Codex has not approved the vault-pointer hook, `context` prints one line with the fix (`/hooks` inside Codex) and `codex-worker` prints one warning on stderr before running (it does not block), besides `doctor`.

### Fixed
- With the orchestration layer off (`VAULT_ORCH=off` or the memory profile), `reinforce` no longer deletes learned edges that touch the skipped orchestration notes (including your own copy of a default note with the same id). Before, one reinforce in an off session pruned them as "missing" and committed the result; turning the layer back on did not restore them. Only edges to notes that exist nowhere on disk are pruned, and `decay` leaves the skipped edges alone too. If you already ran `reinforce` in an off session, restore the file from git history: `git checkout <commit before the prune> -- .graph/learned/<your computer>.json` in the data repo (find the commit with `git log -- .graph/learned`).
- `lint` and `doctor` no longer warn "learned edge ... missing" for edges to notes the layer switch skips (on any computer's file), and no longer report a note as an orphan only because its links go to skipped notes. Truly missing endpoints still warn.
- `show`, `reinforce`, `mv`, `verify` and `query --seed` no longer call a skipped orchestration note "missing". `show` says the note exists and is skipped because the orchestration layer is off (naming `VAULT_ORCH` or the memory profile); `reinforce --task X <skipped note>` prints one notice, does not count that note, still records the outcome and exits 0.
- `read-guard` in headless Claude Code (`claude -p`): verified that headless PreToolUse stdin carries the same `session_id`/`prompt_id` as interactive, so the budget (deny on the 4th read) works there; the earlier "no denial" came from `VAULT_READ_GUARD=off` being exported into the calling environment. New tests use the captured headless stdin shape (deny on 4th read, new prompt resets, subagent not counted, inherited off switch). `delegation-warn` shares the same id logic and has no headless gap.
- Codex hook approval is now visible: `doctor` reads Codex's `[hooks.state]` trust entries in `config.toml`, recomputes the hash of every engine hook in `hooks.json` and warns (naming the hook and the fix, `/hooks` inside Codex) when a hook has no trust entry or changed since approval, so a new hook such as `orchestration-context.py` no longer stays silently unapproved; `codex-hooks --install` (and `update`) print an approval reminder when they wrote a new or changed hook. Nothing is reported under the memory profile. `test_memory_profile` ignores the channel line (it carries the git branch name).
- A `"profile"` value in `vault.config.json` that is not exactly lowercase `memory` or `full` no longer silently gives the full install: case and surrounding spaces are ignored (`"MEMORY"`, `" memory "`), and any other present value (unknown text, empty, `null`, a number) still means full but `doctor` prints a `WARN` naming it and `init`, `setup`, `claude-hooks --install`, `codex-hooks --install`, `models --apply`, `user-config --install` and `update` print one warning line on stderr. A missing key stays quiet.
- `init <existing data repo> --profile full|memory` now commits the changed `vault.config.json` in the data repo (or prints the command to do it yourself) and prints `profile: <old> -> <new>`, instead of leaving it uncommitted for `doctor` to flag.
- A data-repo `config/codex/developer-instructions.md` that still holds the old orchestration rules kept them in Codex's always-on `developer_instructions` (even with the layer off) and got them a second time from the hook; `doctor` now warns (naming the file and the fix) and `user-config --install` / `update` print the same warning. Your file is never rewritten.
- The hooks' profile reader (`orch_gate.py`) now trims and lowercases `"profile"` like the rest of the engine, so `" MEMORY "` no longer leaves the hooks active while `doctor` and `context` treat the vault as memory.

### Upgrade notes
- A script that runs `init` on a new folder and expects worker agents, delegation rules or orchestration hooks must now pass `--profile full`. Existing vaults are unchanged.
- Run `update --all` once: it replaces the old `developer_instructions` block (the pointer goes, the test-output line stays), removes the engine-written line from `~/.codex/AGENTS.md` and installs the new Codex `orchestration-context` hook entry. Coming from v0.21.0, in either profile, that entry is new: approve it once with `/hooks` inside Codex. Until then Codex starts without the vault instruction and, in the full profile, without the orchestration rule. Under the memory profile the Codex step installs that one entry only.
- No vault data schema change in this release (still schema 1).
- The `AGENTS.md` template is now revision 17 (it was 16 in v0.21.0), also in `AGENTS.memory.md`; `update --all` offers the new text unless your vault copy is customized, and the orchestration paragraph now comes from the core note `standards/orchestration` instead.
- After upgrading, the orchestration hooks and the Claude orchestration rule go silent in folders the engine does not recognise, including folders outside your project roots where they used to run. If a folder should keep the layer, bring it in: `python "$VAULT_ENGINE/tools/graph.py" machine --project-root <folder of projects>` or `machine --map FOLDER=PROJECT`. `doctor` run from that folder prints the commands. The Codex vault instruction now follows the same scope (see the Codex vault instruction entry under Changed).
- The only outward sign of a folder that is not recognised is a status line without the `vault` section.

## [0.21.0] - 2026-12-14

### Added
- `worker-advisor` agent role (Claude subagent only, default model `fable`, effort `medium`, turn cap 30): an independent advisor with a clean context that the orchestrator delegates strategy, direction and review questions to; tools `Read`, `Grep`, `Glob`, `Write`, `WebFetch`, `WebSearch`, writes only into the output folder named in its brief. Configure with `graph.py models --worker-advisor <model>` / `--worker-advisor-effort <level>`. (#199)
- Codex blind viewer: `py -3 tools/codex_worker.py viewer --clip <file>` shows a clip with sound to `gpt-6.3-astra` through `codex exec` (profile `tools/codex-agents/worker-viewer.toml`, isolated from user config and hooks, needs codex-cli >= 0.177.0, no retry or model fallback) and validates the four-section answer; `viewer_input.py` gains `--mode frames|video` and the answer language now defaults to Turkish (`--lang en` for English; headings and the `Audio:` line stay fixed). In `frames` mode the clip is no longer copied next to the frames. (#194)
- `worker-viewer` agent role (Claude subagent only, frames only: audio is not evaluated, `opus`, read-only, `Read` and `Glob` only): a blind first-impression viewer for short clips that answers four free-form questions and never PASS/FAIL, plus `tools/viewer_input.py`, which copies a clip to a neutral path outside any git tree, extracts 1 fps frames and audio, and builds a prompt that is identical whatever the clip's creative description. (#193)
- `verify`: `worker-verify` and `worker-design-verify` reports gain a required `Not proven:` section (at most 3 risks the checks would not catch, or `none` with a reason; it does not change PASS/FAIL). The orchestration standard and the task template now put the acceptance output first in the PR body, then the verifier report, then the decisions line. (#187)
- `stats` ends with a `missed notes` section (`--json` key `missed_notes`) that counts notes the work needed but `context` did not deliver: notes opened after a `context` call that it had not shown (needs transcripts) and notes in `reinforce --task` that the matching `context` event did not deliver. Each miss gets a cause (`omitted`, `not-retrieved`, `scored-unshown`, `unknown`) and a per-project breakdown; `--no-transcripts` leaves the first signal out. Measurement only, nothing is learned from it. (#188)
- `context` folder-to-project map: `project_map` in `vault.config.json` (shared) and `.graph/machine.json` (this computer; wins on conflict) names the project for a folder such as `group/app`, optionally with an `also` project whose entry notes are loaded too. Edit with `machine --map FOLDER=PROJECT [--also P] [--shared]` and `--unmap`; `context --project NAME [--also NAME]` skips the map. `doctor` warns about entries with a missing folder or project. The `context` usage event records `project`, `also` and `project_source`. (#190)
- `doctor` prints an INFO line counting the agent's private memory records (`<claude config dir>/projects/*/memory/*.md` except `MEMORY.md`), the folders holding them and the records with no `[[link]]` to a vault note. (#191)

### Changed
- `archive/` folders are skipped when loading notes (context, search, lint), like `.git` or `tools`. The commit guard still scans them: it reads the staged diff, not the folder list. (#202)
- `context` required set: core notes plus the entry notes (`<name>-status`, `<name>-overview`, notes with `entry: true`) of the active projects only (the detected or `--project` one and its `also`) load outside the budget; entry notes of other projects compete in the normal budget. `lint` warns when one project's entry notes together exceed about 10 KB. The omitted line is shorter: `<!-- omitted over budget: ... -->` names the first 8 ids and `(+N more)`; `usage.log` still has the full list. (#190)
- `AGENTS.md` template (revision 16) and `standards/vault-notes.md`: a correction stays with its task or episode note and becomes a standing rule only if the user says it applies everywhere or it recurs in a different task; a standing rule goes into a vault note, and the agent's private memory keeps at most a one-line pointer to it. (#191, #201)
- Native Codex low/medium workers start with `fork_turns="none"`, self-contained tasks, minimal tools and targeted output around 800 tokens while retaining errors and test summaries. `user-config --install` supplies `tool_output_token_limit = 3000` for Codex when absent; explicit user values are preserved and vault fragments can override the default. The fallback is skipped without `tomllib`. (#198)
- `context` picks task notes to fit the output cap. Since the project map added a second project's entry notes, core plus entry notes took about 23 KB of the 28000-byte cap; the budget still chose about 15000 characters of task notes and the cap then dropped all of them, so only core and entry notes reached the agent. A task note now loads only if it fits both the budget and the bytes left under the cap (core, entry notes, fixed lines and a reserved `omitted over budget` line); one that does not fit goes to that line and later smaller notes still load. The `omitted over output cap` line now appears only when core and entry notes alone overflow. Output that was under the cap is unchanged. A note that does not fit is never cut to fill the room: the `<!-- truncated ... -->` marker is gone, the note goes to the `omitted over budget` line and later notes that fit still load (#189, #192).
- `lint` now warns instead of failing on a learned edge to a missing note, so vault CI no longer breaks after `git rm` of a note or when edges point at notes that are not pushed yet. The warning names the learned file that holds the edge. `reinforce`, `decay` and auto-decay prune this computer's own learned file of such edges and print `pruned N learned edges to missing notes`; other computers' files are never written and are pruned by their own next `reinforce`. (#186)

### Fixed
- `worker-advisor` default effort is now `medium` (was `high`): the Fable model fails at `high` effort. (#200)
- `viewer_input.py` and `codex_worker.py viewer` (issue #195): a clip is never overwritten or deleted in place (reused in `video` mode, refused in `frames` mode), runs on the same clip are serialized by a lock, the input and `--out-root` are checked before anything is written (a refusal leaves nothing behind; symlinked or non-directory targets, a source that changed after hashing, and an `--out-root` that is a file exit 2), and the answer is validated strictly: exactly one `Audio:` line, last, and no empty or `---`-only section (exit 4). (#196, fixes issue #195)
- `codex-hooks --probe-deny` passes `--trust` when the Codex CLI supports it, runs in the resolved long work path (the 8.3 short form is denied by the sandbox), and removes the `[projects.'<dir>']` trust entries it left in `~/.codex/config.toml` (nothing else in that file is touched). (#197)

### Upgrade notes
- Minor release, no vault data schema change (still schema 1). Run `python "$VAULT_ENGINE/tools/graph.py" update --all`; it also refreshes the `AGENTS.md` template (revision 16) unless your vault copy is customized.
- The viewer answer language now defaults to Turkish; pass `--lang en` for English.
- `user-config --install` (and `update --all`) adds `tool_output_token_limit = 3000` to the Codex config when it is absent; an explicit value is kept.
- The Codex viewer (`codex_worker.py viewer`) needs codex-cli >= 0.177.0.
- `context` no longer cuts a note to fit; it never prints `<!-- truncated ... -->` now, a note that does not fit goes to the `omitted over budget` line. The required set is narrower (active projects only), so notes of other projects may now appear in that line instead of the body.
- After upgrading run `codex-hooks --probe-deny`; it should report `enforced` on a Codex CLI that supports `--trust`.

## [0.20.0] - 2026-11-25

### Added
- `worker-design` and `worker-design-verify` agent roles for UI / visual design work (layout, typography, colour, spacing, component look, states, responsive widths), both Claude-only on `opus`: `worker-design` at `high` effort with a turn cap of 60, `worker-design-verify` at `medium` effort with a turn cap of 25 and read-only tools. `models` gains `--worker-design`, `--worker-design-effort`, `--worker-design-verify` and `--worker-design-verify-effort`. `agent-guard` lets both roles run with no model or `opus` and denies any other model; the Codex guard denies both roles. The orchestration defaults send UI / visual design to `worker-design` and its check to `worker-design-verify`; software design (architecture, specs, ADRs) stays with `worker-medium`. The task template gets an optional `## Screenshots` section (one command that writes PNG files) that the design verifier reads with the diff; a missing command or PNG is `FAIL`. The engine takes no screenshots itself. (#179)
- Turkish-aware keyword retrieval: tokens are folded with NFKD, `ı`/`İ` to `i`, casefold and ASCII (`İSTANBUL`, `IŞIK`, `şifre`/`sifre`; `STOPWORDS` in the same form), and `_matches` now compares by a light suffix stripper (Turkish plural/case/possessive endings, softening and vowel-drop undo, guarded English `-s`/`-es`, words under 5 letters untouched) instead of the 4-letter shared-prefix rule. `notlar`/`not`, `kitabı`/`kitap`, `metni`/`metin`, `hooks`/`hook` match; `kara`/`karar`, `codex`/`code`, `veri`/`verify` no longer do, and derivations such as `agentic`/`agent` drop out. Nothing stored changes. The idea is adapted from Avenox Beyin (`beyin_v3.py`, MIT); no code copied.
- Ollama autostart: when `context`, `index` or `eval` find nothing answering at a local `OLLAMA_URL` (connection refused or timed out; not for a missing model or an HTTP error), the engine starts `ollama serve` detached with output discarded (Windows: `DETACHED_PROCESS`, `CREATE_NEW_PROCESS_GROUP`, `CREATE_NO_WINDOW`; POSIX: new session), prints one line to stderr and waits up to `VAULT_OLLAMA_START_TIMEOUT` seconds (default 15) for it to answer. On success the semantic path continues; otherwise the old keyword-only fallback with reason `ollama unreachable`. On by default; `VAULT_OLLAMA_AUTOSTART=0` turns it off. Nothing starts when `ollama` is not on PATH or `VAULT_OLLAMA_URL` is remote. The started process keeps running after the command ends; the engine never stops it. `doctor` reports the setting and whether `ollama` was found. Cold-start time is unmeasured.
- Boundary tests for `queue-runner` (`tests/test_queue_runner_boundaries.py`): real shell acceptance commands, real `git` for `make_worktree` and `create_pr` (bare origin), the schedule line parsed and its `/TR` payload run with Windows (`CommandLineToArgvW`) or POSIX (`sh -c`) rules, and two end-to-end runs with only `claude` and `gh` faked. `claude -p` output is pinned by three recorded real outputs in `tests/fixtures/claude_p/` (regeneration commands in `docs/commands.md`).
- Embedding isolation: when `/api/embed` answers HTTP 400 to the batched request, the query is embedded alone (the semantic path keeps working) and the chunks are bisected to isolate the bad one. A refused chunk, whatever its size, is split in two at whitespace (never truncated; continuation halves repeat the context prefix) and retried recursively down to about 50 characters, then once with control characters and invalid Unicode removed. Only a piece still refused is skipped: `"skipped": [chunk index, ...]` in its `embeddings.json` entry (old caches read without it), an `embed_skipped` usage.log event (note id, chunk number, reason), a stderr warning without text, and a `doctor` WARN per such note. The note stays findable by keyword. Errors other than 400 behave as before.
- `stats --retrieval` breaks the keyword fallbacks down by reason: a `by reason` line and `keyword_fallback.by_reason` in `--json` (`ollama unreachable`, `ollama error, HTTP <code>`, `model missing`, `embedding failed`, deliberate reasons, `unspecified` for events without `fallback_reason`). The log schema is unchanged.
- `context` output is capped at `CONTEXT_OUTPUT_CAP` = 28000 UTF-8 bytes (Claude Code's Bash tool writes output over ~30000 characters to a file and shows the model only a short preview). Over the cap, whole task notes and then project entry notes are dropped, lowest activation first, and one line `<!-- omitted over output cap (N bytes > 28000): id1, id2 -->` plus the `show --body <id>` line names them; dropped notes go to `omitted` in the usage log. Core notes and the fixed lines are never dropped; if they alone exceed the cap, a `WARN: core notes alone exceed output cap` line is added. Output under the cap is unchanged.
- `stats` shows a Claude / Codex `channels:` table (runs, input, cache, output, turns; Codex per profile) and `stats --json` includes `channels`. Codex runs with missing events are counted separately and excluded from token sums.
- `codex-worker` command (`tools/codex_worker.py`): runs one task through `codex exec -s workspace-write` inside a linked git worktree, commits the changes itself with `--commit` (the sandbox cannot write a linked worktree's git dir), then reports changed files and commits from git, token totals, the STATUS block and the acceptance result. `--profile` reads model, effort and rules from the `tools/codex-agents/` TOML; the task's `## Files` section is passed into the prompt. One `codex_exec` usage.log event per run (`agent_type` `codex-worker`; `events_missing` and null tokens when no `turn.completed` was captured, with a warning). It runs through the `codex-worker` skill (`tools/claude-skills/codex-worker/`, installed by `setup` / `update`, checked by `doctor`): the orchestrator starts the wrapper directly in the background, with no relay subagent. The earlier `worker-codex` agent is gone and `setup` removes its leftover file. (#153, #160, #161, #162, #163, #167)
- `eval` command (`tools/eval_retrieval.py`): `graph.py eval --set <file.jsonl> [--no-semantic] [--k 3,5,10] [--split dev|holdout|all] [--json]` replays a labelled query set (`{task, ts, query, relevant, split}` per line) and reports n, recall@k and MRR per mode, keyword-only and semantic side by side (`--no-semantic`: keyword only; with Ollama unavailable the semantic column says so and the command still succeeds). The ranking is the list `context` builds before its token budget (default threshold and depth; budget-omitted notes keep their place), without core notes and without project seeding from the working directory. It writes no usage log event, task id or learned link; only the embeddings cache can be refreshed, as `index` does.
- `stats` reads local Claude Code transcripts (`tools/usage_metrics.py`, reuses `token_stats` discovery) and adds two measurement-only sections: an `opened` column next to `retrieved` and `used` (transcripts that opened the note with `graph.py show --body <id>` or a Read under the vault data root after their first `context` call), and a per-project-slug table of main sessions, sessions with a `context` call and the ratio. Sessions with fewer than 3 assistant turns are skipped (count shown); slugs containing `claude-lab-runs` are listed but left out of the total. `stats --json` now prints the counters and these sections. `stats --no-transcripts` skips the scan (it can take about 40 s on large transcript sets). Only counts and note ids leave the module, never transcript text. No learning or hook change.
- `doctor` checks the Codex CLI: version, login, sandbox and effort settings. (#165)
- `queue-runner` (`tools/queue_runner.py`): nightly runner that turns the oldest `ready` inbox task into a PR with no human prompt: guard (`queue` block in `.graph/machine.json`), claim (status `in-progress`, commit, push), worktree from origin/main, `claude -p`, the runner runs the acceptance command itself; green opens a PR and sets `review`, anything else sets `blocked` with the reason in the task Log. Merge stays with the user. `--print-schedule` prints the scheduler line; `stats` gets a queue section. (#154)
- `verify` command (`tools/verify_task.py`) and the `worker-verify` agent (read-only): mechanical check of a diff and the acceptance output against the task spec (acceptance green, no file from the `Files not to touch` / `Exclude:` lists touched). (#150)
- Task statuses `ready` and `review`, an acceptance lint (`lint` reports an error for a `ready` task with a multi-line acceptance block, which `queue-runner` and `verify` would otherwise cut to the first line) and a ready-to-run spec template with `## Files`. (#149, #162, #172)
- `budget-guard` PreToolUse hook: worker subagents get a warning at 80% of their turn cap and a deny with a hand-back instruction at 100%; `budget_block` events go to `usage.log`. (#156)
- `permission-request` hook: inside a git worktree a subagent's call that matches an allow rule (settings plus optional `permissions.worktree_allow` in `vault.config.json`) is allowed; other subagent requests are denied with a logged reason; the main session still prompts the human. (#151)
- `read-guard` PreToolUse hook: after 3 file-browsing calls per user message (`VAULT_READ_BUDGET`, `VAULT_READ_GUARD=off`) the orchestrator is told to hand the rest to a `worker-low` or `Explore` subagent; the Bash classifier moved to `tools/shell_classify.py`, shared with `delegation-warn`. (#143)

### Fixed
- `codex-worker` on Windows: the npm `codex.cmd` shim ran through `cmd.exe`, which read `> test.log 2>&1` in the worker rules (passed as `-c developer_instructions=...`) as a redirection. Codex's output went to `test.log` in the launch directory and `events.jsonl` stayed empty. The wrapper now resolves the shim (the `.js` entry named in it, `node.exe` next to it or `node` on PATH) and runs `node <codex.js>` directly, so no argument passes through `cmd.exe`. If the shim cannot be resolved the run does not start (exit 2) and the message says to pass a direct executable with `--codex` or `VAULT_CODEX_BIN`. `.py` and `.exe` paths and POSIX are unchanged. `doctor` reports whether a `.cmd` shim resolves (WARN if not).
- `queue-runner`: the acceptance command now reaches the shell as a string. On Windows the one-element list made `cmd.exe` look for a program named after the whole command, so every run ended `blocked` with `acceptance red (exit 1)`.
- `queue-runner`: child processes get no stdin (`claude -p` waited 3 s for piped input); the `.claude/worktrees/` folder is excluded locally so the project's main checkout stays clean; budget-hit results (`error_max_budget_usd`) report their tokens from `modelUsage` because `usage` is all zeros there; `--print-schedule` refuses a schtasks `/TR` value over 261 characters.
- `queue-runner`: `queue.budgets_usd` is optional; when absent the run passes no `--max-budget-usd` and the turn cap plus the account spending limit are the brake. (#184)
- Worker agents: `disallowedTools` specifiers that removed Bash from workers are dropped; `git-guard` blocks push and merge for subagents instead. (#147)
- `explore` effort is no longer written to the model config, where it was never applied. (#159)

### Changed

- `delegation-warn` and `read-guard` no longer count coordination shell commands (git/gh status, task and vault commands) as inline work. (#164)
- `worker-verify` trial: the orchestrator hands the verifier a diffstat and the path of a diff file, and the verifier reads that file once instead of running `git diff` / `git log` / `git show` (it diffs the branch only when the diff file is missing). Orchestration defaults and `docs/agent-setup.md` say the same.
- `update --all` now does everything in one command: besides the engine, hooks, agents and models it applies the user config (`user-config --install`: same code and `.bak-` backups, only for a `~/.codex` / `~/.claude` that exists, never creates one) and replaces a stale or missing vault `AGENTS.md` with the template (diff shown, committed in the data repo); an edited (`customized`) or newer `AGENTS.md` is kept and the reason printed, `--apply-agents` still forces. Plain `update` asks y/N for the user-config step (non-interactive: prints the `update --all` command); `--yes` alone writes nothing. A failing user-config step prints `manual:`, the rest and `doctor` still run, and `update` exits 1. `context` (new version and user-config drift hints) and the `doctor` AGENTS.md and user-config WARN lines name `update --all`; `user-config --install` stays as the settings-only command.
- `reinforce-check` counts a task id only when it comes from this session's own `context` call (the `tool_result` linked by `tool_use_id` to a Bash call containing `graph.py` and `context`). Ids in Read, Grep, Agent or other results no longer trigger the hook. Blocking rules and once-per-id state are unchanged.
- Budget classes (`S`, `M`, `L`, `verify`) are gone: each worker role has one turn cap (`budgets.roles`: `worker-low` 20, `worker-medium` 60, `worker-verify` 25), the token cap is dropped (tokens are still measured) and `maxTurns` stays 1.5 x the cap. The old config shape is still read and `doctor` warns with the new JSON. The task `budget:` field is no longer checked by `lint`; `queue.budgets_usd` and `queue.max_turns` in `.graph/machine.json` are single numbers; `stats` groups subagent budgets by role.
- Orchestration defaults (`defaults/standards/orchestration.md`, `orchestration-details.md`) use two gates (the human approves the spec at the start and the PR at the end, nothing stops in between), send verification to a separate worker-medium with a clean context (PASS or FAIL plus items) and add a progress-reporting rule (task file Log and PR body; the status note only when the work is done). (#146)
- `templates/AGENTS.md` step 3: when the work seems finished and `reinforce` has not run, the agent runs it itself and reports it in one line instead of offering it. (#146)
- Worker agents (`worker-low`, `worker-medium`) get `disallowedTools` for `git push`, `gh pr merge`, `git merge` and branch deletion. (#146)
- `doctor` warns when `permissions.deny` lacks `Bash(gh pr merge:*)` and names the `user-config --install` fix. (#146)
- Codex orchestrator parity (`tools/codex-hooks/`, `tools/codex-agents/`, `tools/codex_hooks.py`, the parity list) is frozen: kept and installable, no further maintenance. Codex runs as a worker. (#146)
- `context-warn` hook warns at the session's first-call size plus a delta (`budgets.context` `warn_delta` 50000, `handoff_delta` 80000; `VAULT_CONTEXT_WARN` is an absolute threshold) and no longer reminds on each prompt. (#148)
- The orchestration standards separate discovery from implementation (Explore first, discovery rule in `orchestration-details`). (#158)
- After switching versions, `update` runs the remaining steps (AGENTS.md, agents, hooks, models, user config) with the newly checked-out engine, so steps added in a new release apply in the same run. It falls back to the old behaviour when the target engine predates this. Effective from upgrades starting at 0.20.0.

### Upgrade notes
- Minor release, no vault data schema change (still schema 1). Run `python "$VAULT_ENGINE/tools/graph.py" update --all`: it refreshes hooks, agents and the `codex-worker` skill, and now also applies the user config and replaces a stale vault `AGENTS.md` (a customized one is kept). Vault copies of `standards/orchestration*.md` are user-owned and are not updated automatically.
- Budget classes are gone. `budgets.roles` in `vault.config.json` is now role -> turn cap (a number); the old shape (`classes`, class names) is still read and `doctor` prints the new JSON. The `budget:` field in task notes is ignored by `lint`.
- `queue.budgets_usd` in `.graph/machine.json` must be one positive number (or absent) and `queue.max_turns` one integer; the old per-class objects make `queue-runner` stop with an error.
- The `worker-codex` agent is removed; use the `codex-worker` skill (`/codex-worker <task>`). `update --all` (or `--agents`) installs the skill and deletes the old agent file after consent.
- Upgrading from 0.19.0 (or older): run `update --all` twice. The first run finishes with the old code and skips the user-config step (`~/.codex/config.toml`, `~/.codex/rules/default.rules`); `doctor` warns until the second run. From 0.20.0 on, one run is enough.
- `lint` now reports an error for a `ready` task with a multi-line acceptance block, and keyword retrieval matching changed (Turkish-aware stemming): results of `context` can differ from 0.19.0.

## [0.19.0] - 2026-10-21

### Added
- `rotate <project>` command (`tools/rotate.py`): keeps `projects/<project>/<project>-status.md` at no more than 5 dated items (top-level `- YYYY-MM-DD ...` bullets with their indented continuation lines) under its "Where we are" section. The oldest surplus items move, oldest first and unchanged, to the end of the "Journal" section of `<project>-history.md`; the history note is created (linked to the status note) when missing. Undated bullets and all other text stay. Idempotent: with 5 items or fewer it prints `nothing to rotate` and writes nothing. `--dry-run` writes nothing; `--no-commit` leaves the two notes uncommitted, otherwise it commits exactly those two (`chore: rotate <project> status note`) and never pushes. When the status note body is still over 5000 chars it prints a hint to move older sections to the history note by hand (#141).
- `status_note` in `vault.config.json` (`recent_heading`, `journal_heading`; defaults "Where we are" and "Journal", matched case-insensitively) names the section headings `rotate` and the `reinforce` warning use (#141).
- `reinforce` prints one `WARN:` line with the exact `rotate` command when the project it runs in (detected from the working directory) has a status note with more than 5 dated items or a body over 5000 chars, and a `WARN:` line for an overview note over 5000 chars (move content by hand). `context` output is unchanged (#141).

### Changed
- `lint` checks project entry notes (`<project>-status`, `<project>-overview`): a body over 5000 chars (`MAX_ENTRY_CHARS`) is an ERROR (exit 1) and names the fix, the `rotate` command for a status note, moving content to `<project>-history` for an overview. #140 introduced this check as a warning; #141 raised it to an error (#140, #141). (#146)
- The default `context` token budget (`DEFAULT_BUDGET`) is 5000 instead of 2000; project status and overview notes still load outside it (#140). (#146)
- `defaults/standards/vault-notes.md` gains a "Project status note" section: purpose, the 5000-char limit, at most 5 dated items, moving older items with `rotate` and not by hand, delegating status and lessons updates to a worker-low subagent, `status_note` headings, "Lesson:" lines in `<project>-lessons.md`, dated claims (#140, #141). (#146)

### Docs
- `docs/commands.md` has a "Status note rotation" section (`rotate`, flags, the `status_note` config, the `lint` error and `reinforce` warning); the Tool list in `vault-notes.md` lists `rotate` (#141).

### Upgrade notes
- Minor release: a new command and a stricter `lint`. A vault whose status or overview note body is over 5000 chars now fails `lint` with an error (exit 1), and so does a vault CI job that runs `lint`. Fix a status note with `python "$VAULT_ENGINE/tools/graph.py" rotate <project>` (try `--dry-run` first): it moves the surplus dated items to the history note and commits both. If the note is still over 5000 chars afterwards (long sections, undated items) or it is an overview note, `rotate` or `lint` says so and the older content must be moved to `<project>-history` by hand.
- If your status notes do not use the headings "Where we are" and "Journal", set `status_note.recent_heading` and `status_note.journal_heading` in `vault.config.json`; otherwise `rotate` stops with an error naming the missing section.
- No hook, agent, template or AGENTS.md change: `python tools/graph.py update` is enough, `--all` is not required. `defaults/standards/vault-notes.md` is a default; a vault copy of `standards/vault-notes.md` is user-owned and is not updated automatically.

## [0.18.1] - 2026-10-21

### Docs
- `defaults/standards/orchestration-details.md` Claude Code section names the denied agent types (`general-purpose`, `fork`, `claude`, `default`) and the read-only built-ins allowed since 0.18.0 (`Explore`, forced to `haiku`; `Plan` and `claude-code-guide`, inherit), with roles and models from `models` in `vault.config.json` (`graph.py models`). The Codex section states that Codex has no read-only built-ins (#137, #138).

### Upgrade notes
- Docs only: no hook, agent, model or AGENTS.md change. `python tools/graph.py update` is enough; `--all` is harmless.

## [0.18.0] - 2026-10-21

### Added
- `delegation-warn` A/B switch `VAULT_DELEGATION_AB=1` (Claude and Codex): the session id picks the `warn` or `silent` arm deterministically; the silent arm counts and logs but never warns. Every `orchestrator_prompt` event now carries `ab_arm`, `engine_version`, `cwd` and, when `VAULT_LAB` is set, `lab`. `stats` reports orchestrator prompts per arm and per engine version (#129).
- `subagent-log` falls back to the agent transcript (last 2 MB, tolerant of bad lines) when the payload has no `last_assistant_message`, and writes `last_message_source` (`payload` | `transcript` | `none`). Claude also counts the length of a `SubagentHandback` report, skips empty records while walking back and writes `last_message_kind` (`handback` | `text` | `none`); the Codex hook gets the same walk-back (#129, #133).
- `delegation-warn` events carry `read_calls`; delegation-only prompts (only Agent/Task calls) are logged at Stop with `spawned` and `coordination_calls` (#131, #135).
- Status line `vault` segment (`tools/claude-hooks/statusline.py`), after the folder segment: `vault ✓ <task id>` once `graph.py context` has run in the session (its `reinforce --task <id>` line found in a tool result of the main transcript; latest id wins), `vault ✗` otherwise; omitted when `transcript_path` is missing; subagent transcripts do not count. The transcript scan cache moved to version 2 (old entries reparse) (#134).

### Changed
- The agent guard is policy-based. Roles come from `model_config` / `vault.config.json` (`models`): `explore` (haiku, low), `plan` and `claude-code-guide` (inherit) are overridable and listed read-only by `graph.py models`. Claude: `Explore` without a model is allowed and gets `model: haiku` through `updatedInput` (another model is denied), `Plan` and `claude-code-guide` pass, `fork`, `general-purpose`, `claude`, `default` stay denied. Codex: roles come from the same config and `default` is denied; Codex has no read-only built-ins. This supersedes the "hooks stay as they are" rule of ADR 0005 (#130). (#146)
- `defaults/standards/orchestration.md` worker line allows the read-only built-ins Explore, Plan and claude-code-guide; the Codex developer instructions note that Codex has none (#130). (#146)
- `delegation-warn` counts only implementation calls (Edit, Write, MultiEdit, NotebookEdit, Bash unless read-only); other tools go to `read_calls`; Agent/Task are exempt. `inline_calls` now means implementation calls. Codex uses the same rule, with a parity test over a shared command table (#131). (#146)
- `reinforce-check` blocks once per task and session (`blocked-no-outcome`) when a finish signal (`git commit`, `git push`, `gh pr create`) follows a `reinforce` call without `--outcome`; without a finish signal it still only warns. Codex stays instruction-only (#129). (#146)

### Fixed
- `delegation-warn` shell classifier: quote-aware splitting (`grep -iE "WARN|FAIL"` is no longer split), more read-only `git` (`stash list|show`, `describe`, `rev-list`, `ls-files`, `worktree list`, ...) and `gh` (`pr checks`, `run list|view`, plain `api`) subcommands, read-only PowerShell cmdlets and `pwsh -Command` unwrapping. Unbalanced quotes and unknown commands count as implementation. Claude and Codex copies are identical (#135).
- Parallel PostToolUse hooks raced on the delegation state file; both hooks now take an exclusive lock with a non-blocking retry of about 2 s and fail open (#135).
- `subagent-log` no longer logs a false `last_message_chars: 0` for workers that report through `SubagentHandback` (#133).

### Docs
- `docs/agent-setup.md` covers the agent-guard policy, `VAULT_DELEGATION_AB`, `VAULT_LAB`, the new event fields, implementation-call counting, per-arm and per-engine `stats` lines, the `blocked-no-outcome` behaviour, handback counting and the status line `vault` segment (#130, #132, #133, #134).
- Verified live on Claude Code 2.1.300 and Codex CLI 0.162.1 (spawn deny enforced non-interactively).

### Upgrade notes
- Run `python tools/graph.py update --all` on every computer: the Claude and Codex hook scripts changed. The Codex `hooks.json` entries are unchanged, so no `/hooks` re-approval should be needed; re-approve if Codex asks. The status line `vault` segment needs no new setting or install step.
- Run `user-config --install` so Codex picks up the new `developer_instructions`.
- Vault copies of `standards/orchestration*.md` are user-owned and not updated automatically: align the worker line with the engine default (read-only Explore, Plan and claude-code-guide allowed).
- The AGENTS.md template is unchanged.

## [0.17.0] - 2026-10-15

### Changed
- Codex workers (`tools/codex-agents/worker-*.toml`) moved to `gpt-6.1-sol`: reasoning `low` for worker-low, `medium` for worker-medium. (#146)
- The rule that a worker must be cheaper than or different from the orchestrator is dropped from the orchestration notes. (#146)
- Codex `agent-guard` allows only `worker-low` and `worker-medium` (other profile files in the agents folder are ignored) and validates any `model` / `reasoning_effort` override against the installed profile. (#146)
- Worker-tier wording: worker-low also covers code lookup (find where X is, read and summarize files); worker-medium covers exploration that needs judgment (audits, comparisons, design). Applies to `orchestration.md` and the Codex developer instructions. (#146)

### Fixed
- `codex-hooks --probe-deny` passes `--dangerously-bypass-hook-trust` after checking `codex exec --help`; if the flag is missing it skips the probe, records `inconclusive` and asks to update Codex. It also reports the tool name the hook saw and prints the tail of the `codex exec` output when the hook does not fire.

### Docs
- `docs/agent-setup.md` describes the Codex agent-guard (allowed agent types, override validation, default worker profiles, `VAULT_AGENT_GUARD=off`).

### Upgrade notes
- Run `python tools/graph.py update --all` (or `update --agents`) on every computer so `~/.codex/agents/worker-*.toml` get the new profiles; unedited older shipped profiles are replaced, edited ones are kept and need a manual edit to `gpt-6.1-sol`. Rerun `codex-hooks --install` (part of `update --all`) for the changed `agent-guard`; re-approve changed hooks with `/hooks` in Codex if it asks. Run `user-config --install` so Codex picks up the new `developer_instructions`.
- Vault copies of `standards/orchestration*.md` are user-owned and not updated automatically, so compare them with the engine defaults. The AGENTS.md template is unchanged.

## [0.16.0] - 2026-10-14

### Changed
- Context-first delegation (`defaults/standards/orchestration.md`): delegating meaningful, independent, parallelizable or context-intensive subtasks is the strong default; no quota, not mandatory. The orchestrator manages (planning, context selection, delegation, coordination, integration, verification) rather than implements: well-bounded implementation, code exploration and test writing suit a worker even when small, related small tasks share one worker, and only a truly trivial one-line or single-step change stays inline. Codex developer instructions, `orchestration-details.md` and the AGENTS.md template (revision 13) follow it. (#146)
- Worker prompts (Claude and Codex, low and medium) ask for a short hand-back: status (SUCCESS/PARTIAL/FAILED), changed files, key decisions, verification evidence and blockers, with no raw logs or transcripts unless asked. (#146)
- Reminder wording of the Claude and Codex `context-warn` and `delegation-warn` hooks matches the orchestrator role (the "small or tightly coupled work may stay inline" wording is gone). Thresholds, tool classification and telemetry are unchanged. (#146)

### Fixed
- Codex `delegation-warn` counts `followup_task` (`collaborationfollowup_task` in the hook payload) as coordination, not inline work. The Codex developer instructions and `orchestration-details.md` list `followup_task` among the coordination tools.

### Upgrade notes
- Run `python tools/graph.py update --all` on every computer to get the changed Claude and Codex worker files and hook scripts. The Codex `hooks.json` entries are unchanged, so no `/hooks` re-approval is needed. Run `user-config --install` (`doctor` reports outdated Codex developer instructions) so Codex picks up the new `developer_instructions`.
- `update` offers the AGENTS.md template revision 13 with a diff for approval; vault copies of `standards/orchestration*.md` are user-owned and not updated automatically, so compare them with the engine defaults.

## [0.15.0] - 2026-10-14

### Fixed
- Codex spawn matcher and agent-guard now match `collaborationspawn_agent`, the name Codex CLI 0.160.0 sends to hooks; the old matcher never matched it, so agent-guard never ran. Verified live: `PreToolUse` deny is enforced for spawns (no child agent starts).
- doctor/update honor a custom `CODEX_HOME`.

### Changed
- Codex `delegation-warn` no longer counts coordination tools (spawn/wait/send_message/interrupt) as inline work; it warns at most once per turn at 8 inline calls (was 4, repeating every 2) and not after a worker was spawned in the turn. The `orchestrator_prompt` usage event adds `coordination_calls`, `spawned` and `tools` (tool names only). (#146)
- Codex developer instructions replace "delegate every request" with inline-vs-delegate rules; risk-based approval is kept. Claude instructions and the core orchestration note are unchanged. (#146)
- Shared orchestration rule (`defaults/standards/orchestration.md`) no longer says "delegate every request": decide per task whether to work inline or delegate (complexity, independence, context, cost); delegation is never required. Within a scope the user explicitly authorized, reversible steps proceed; ask before destructive, irreversible or out-of-scope actions. Codex developer instructions, the AGENTS.md template (revision 11) and the Codex context-warn reminder follow it. (#146)
- Claude hook reminders (delegation-warn, context-warn) are conditional text now; thresholds and logic unchanged. (#146)
- `orchestration-details.md` records version-scoped Codex facts (spawn deny enforced on 0.160.0, not dispatched on 0.159.2; others unverified) and that Codex worker models live in `tools/codex-agents/*.toml`. (#146)
- doctor's Codex hook check says it is a file check only; Codex trust and live firing are not verified. (#146)
- Worker prompts show PowerShell equivalents (`$env:VAULT_ENGINE`, `Get-Content -Tail`). (#146)
- Docs: README.md/README.tr.md are short landing pages; command reference moved to docs/commands.md. (#146)

### Upgrade notes
- After `update --all`, re-approve the changed Codex hooks with `/hooks` in Codex on every computer; until then Codex skips them. If `doctor` reports outdated Codex developer instructions, run `user-config --install`.
- `update` offers the AGENTS.md template revision 11 with a diff for approval; vault copies of `standards/orchestration*.md` are user-owned and not updated automatically, so compare them with the engine defaults.

## [0.14.0] - 2026-10-11

### Added
- `git-guard`, a `PreToolUse` hook for Claude Code (`Bash`) and Codex (shell tools): denies `git push` with a force flag anywhere in the command (`-f`, `--force`, `--force-with-lease`, `+refspec`) and `git commit`/`git push` with `--no-verify` or `commit -n`, including inside `&&`, `;`, `|` chains and `bash -c`. Prefix permission rules miss flags placed at the end. `VAULT_GIT_GUARD=off` disables it. Installed by `claude-hooks --install`, `codex-hooks --install` and `update --all`.
- `doctor` / `update` warn when Claude settings still allow `gh pr merge` or `git merge` (fix: `claude-hooks --fix-permissions --install` moves them to deny / ask) or when Codex rules do not forbid `gh pr merge` and prompt for `git merge` (decision: the user merges PRs, the agent reports and gives the command). The engine ships no permission or rules template itself: those live in the data repo's `config/claude/settings.json` and `config/codex/default.rules`.
- `reinforce-check`, a Claude Code `Stop` hook: when a turn ends with `git commit`, `git push` or `gh pr create` and a `context` task id was never reinforced, it blocks once per id and asks the agent to run `reinforce --task <id>` and mention it in the final report. Installed by `claude-hooks --install` / `update --all`, checked by `doctor`, logs `reinforce_check` events to `usage.log`.
- `show --body` writes a `show` event to `usage.log` (`note`, `task`, `from_omitted`); `task` is the latest `context` event of the same agent and session, empty without a session id. Plain `show` is not logged. `context` events gain `core`, per-note `scores` (`{id: [rank, activation, via, learned_share]}`) and `fallback_reason` (empty when semantic). `reinforce --task X` warns when X matches no `context` event.
- `stats --retrieval [--since D] [--until D] [--json]`: retrieval health from `usage.log` (precision and coverage proxies, reinforced-from-omitted share, `show` pulls, keyword fallback split into deliberate and failure, learned share, closure). Every line reports its n; events without the newer fields are skipped for that metric.
- `reinforce --outcome ok|partial|fail` and `--rework` label a task in the `reinforce` event. `reinforce-check` prints a non-blocking message once per id and session when a task was reinforced without `--outcome`.
- `subagent-log`, a `SubagentStop` hook for Claude Code and Codex: logs `subagent_stop` events (`agent_type`, `agent_id`, `stop_hook_active`, `last_message_chars`; never message text). When the payload has no `agent_type`, Claude falls back to `agentType` in the subagent meta file; a stop with no `agent_type` and no meta file (a Claude Code internal agent) is logged with `"internal": true`.
- `doctor --live` (Claude only): runs a marked probe task through `context`, `show --body`, `reinforce --outcome ok` and `stats --retrieval`, checks the logged fields and the last non-internal `subagent_stop` record, prints one OK/FAIL/WARN line per check and exits 1 on any FAIL. Probe events (`"probe": true`) are ignored by `stats` and feedback metrics; the probe sends no feedback and writes no learned files or commits.

### Fixed
- A learned-links file (or `machine.json`) with git conflict markers, truncated or empty content no longer crashes `context`: that file is skipped with a `WARN` on stderr and a fix hint. A corrupt `.graph/embeddings.json` is moved aside to `embeddings.json.corrupt-<timestamp>` and rebuilt on the next call when Ollama is reachable. State files under `.graph/` are now written atomically (temp file + `os.replace`), and `doctor` warns about state files that do not parse or contain conflict markers.
- The vault CI pin no longer drifts on the dev channel: `doctor` warns when `.github/workflows/vault.yml` pins an older release than the newest tag reachable from the engine checkout (`git describe --tags --abbrev=0`) and prints the `update` fix command; `update` moves such a pin to that tag. A pin on `main` and the stable channel behave as before; no tags or no git: nothing happens.
- `token_stats` cost estimate: prices are keyed by model version, cache writes are split into 5m (1.25x) and 1h (2x) with a `~` flag and warning when the breakdown is missing, cache-read multipliers are per model, and the Haiku 5.5 long-prompt tier applies per request. An unknown model gives no cost (`-`, warning, excluded from totals) instead of a silent $0. JSON adds `cache_write_5m`, `cache_write_1h`, `cache_write_unknown`.

### Changed
- AGENTS.md template (revision 10): when the work seems finished but there was no commit, push or PR, the agent ends its report with one line offering to run `reinforce` and naming the notes it would pass. (#146)
- `delegation-warn` is also registered under `Stop` and flushes the last prompt's `orchestrator_prompt` event; its inline tool counter now matches all tools except `Agent`/`Task` (Codex: all except `exec`, `Agent`, `spawn_agent`). `doctor` checks the new entries. (#146)
- CI: the Windows job runs as 3 shards (`tests/run_shard.py`, weights in `tests/shard_weights.json`), the update tests build their git fixtures once per process, and a concurrency group cancels superseded PR runs. (#146)

### Upgrade notes
- Run `python tools/graph.py update --all` (or `claude-hooks --install` / `codex-hooks --install`) to install the `subagent-log` hook, the `Stop` entry for `delegation-warn` and the new `*` matcher, and to get the AGENTS.md template revision 10 (`update --apply-agents`). Then run any subagent once (records written before the `internal` flag are not reclassified) and `doctor --live` verifies the measurement pipeline.

## [0.13.0] - 2026-10-04

### Added
- `update` works on the dev channel: on `main` with a clean tree it runs `git fetch` and `git pull --ff-only` without asking, then the same steps as the stable channel. On another branch, with local changes or when `main` cannot fast-forward it stops with the exact fix command; it never creates branches, merges or rebases. `update --to <tag>` moves a dev checkout to a release.
- One shared post-update routine for both channels: migrate, setup, the `AGENTS.md` check, Claude subagent files, Codex workers, Claude Code hooks, model settings, Codex hooks (new), then `doctor`.
- `update --all` consents to every user-level write (Claude agents, Claude and Codex hooks, models, Codex workers) without prompts and implies `--yes`; `--codex-hooks` installs the Codex hooks. `--yes` alone still never writes `~/.claude` or `~/.codex`.
- `machine --engine-developer on|off` marks this computer as the engine developer's (key `engine_developer` in the gitignored `.graph/machine.json`).

### Changed
- Every `doctor` WARN now names its fix command (preferably `update --all`) or says `manual:`. On a dev checkout `doctor` warns and prints the command that switches to the latest release, unless the computer is marked as the engine developer's (then INFO). (#146)
- `context` prints one hint for out-of-date Claude Code/Codex hooks, models or workers: ask once, then run `update --all` (any channel). The AGENTS.md template (revision 9) and `defaults/standards/agents-details.md` say never to update the engine by hand. (#146)
- Docs: new installs stay on the stable channel; README, README.tr and the agent setup guide point to the single `update` command. (#146)

### Upgrade notes
- On the dev channel `update` now pulls (it used to do nothing). Run `python tools/graph.py update --apply-agents` once to bring the vault's `AGENTS.md` to template revision 9. Existing installs are not switched to stable automatically.
- Dev channel: the old dev `update` only prints a hint, so run `git -C <engine> pull` once to get the new `update`. After that, `update` pulls by itself.
- Stable channel (from 0.12.0): the old `update` checks out the new tag and runs migrate, setup and doctor from the new checkout, but its hooks, model and worker steps still run the old code. Run `python tools/graph.py update` to reach 0.13.0, then `python tools/graph.py update --all` (or answer y to the prompts) to finish with the new routine, including the Codex hooks and the `AGENTS.md` revision 9 check.

### Fixed
- The engine skips the `.claude` folder when scanning notes, so Claude Code worktrees (`.claude/worktrees/`) no longer duplicate every note or cause "ambiguous" link errors in `lint`.

## [0.12.0] - 2026-10-03

### Added
- `codex-hooks --ack-deny` acknowledges an inconclusive deny probe; the inconclusive result is now recorded so `doctor` does not keep asking.
- `update` refreshes stale Codex worker agent files as well as Claude ones (`--agents` or an interactive yes; edited files are kept). `codex-hooks --agents-only` installs or updates only the workers.
- `lint` warns once per note when it has sentences over 30 words (`MAX_SENTENCE_WORDS` in `graph.py`); task notes (`type: task` or under `inbox/`), code blocks, tables, headings and comments are skipped. Warnings never change the exit code. The `vault-notes` standard gains short-sentence, same-term, active-voice and no-filler rules.

### Changed
- Worker agent rules (Claude and Codex) now allow worker commits, share one test-output rule (redirect to a file, print the exit code, read the tail, grep for FAIL/ERROR) and tell workers to lint vault notes before and after editing. (#146)
- README gains an "Updating another computer" section. (#146)

### Fixed
- Installing Codex hooks updates unedited copies of the worker agent files instead of leaving them stale.
- A configured model without a variant suffix (e.g. `opus`) matches `opus[1m]` in `settings.json`, and `--apply` keeps the existing suffix.

### Upgrade notes
- After updating the engine, run `python tools/graph.py update --agents` to refresh the Claude and Codex worker files. Worker files you edited are kept.

## [0.11.0] - 2026-10-01

### Added
- `codex-hooks --probe-deny` records `codex_deny_tested_version` in `machine.json` only for conclusive results (enforced or not enforced); `doctor` prints an INFO line when the Codex version changed since the last test. (#80, #82)
- `agent-guard` appends an `agent_guard` event (decision, agent type, deny reason; no message text) to `.graph/usage.log` for each spawn evaluation, failing open, so it is visible whether Codex runs the hook. `stats` ignores unknown events. (#84)
- `doctor` warns on Python older than 3.11, which Codex `config.toml` handling in `user-config` needs. (#80)
- The orchestration note is split into a short always-loaded, tool-neutral core note and `orchestration-details` (Claude Code and Codex mapping). Codex developer instructions carry the same rules, and a test keeps the two in sync. (#81)

### Changed
- `user-config --install` adopts identical unmarked workspace files by wrapping them in managed markers (with a backup), so later source changes replace the block. (#80) (#146)
- A temp-directory `CLAUDE_CONFIG_DIR` is no longer recorded in `claude-dirs`; registered Claude directories that no longer exist are skipped, and `doctor` prints one INFO line (`claude-dirs --remove`). (#80) (#146)
- Codex hook matchers cover the real Codex 0.159 tool names (PostToolUse: `exec_command`, `shell_command`, `shell`, `local_shell`; PreToolUse: namespaced `spawn_agent`). Plain `exec` is intentionally not matched to avoid double counting. (#82) (#146)
- Delegating to a single agent also needs approval, as in the core note. (#83) (#146)
- `usage.log` entries older than 90 days are trimmed by `graph.py` (atomic rewrite; hooks never trim). (#85) (#146)

### Fixed
- Codex hook output is ASCII-escaped so it is safe on Windows code page 1252; a regression test runs all hooks with cp1252 output. (#72, #79)
- On Windows `codex-hooks` no longer emits a quoted leading executable; paths with spaces use the 8.3 short path, falling back to quoting. Stale quoted entries and stale `commandWindows` overrides are detected and rewritten by `--install`. (#73, #79)
- `context-warn` and `delegation-warn` skip Codex subagent sessions, detected from the rollout `session_meta` (fail open). (#79)
- Hook tests no longer write into a real vault's `usage.log`: they run with `VAULT_DATA`/`VAULT_HOME` scrubbed. (#85)

### Known limitations
- A live test on Codex CLI 0.159.2 showed the PreToolUse hook is not invoked for `spawn_agent`, so `agent-guard` cannot block spawns in Codex; compliance relies on `developer_instructions`. The worker profile's effort is still applied by Codex.

### Upgrade notes
- Run `git pull` (or `update`), then `python tools/graph.py doctor`. If it reports drift, run `python tools/graph.py user-config --install` and `python tools/graph.py codex-hooks --install` (Codex may ask you to re-trust the hooks).

## [0.10.0] - 2026-09-30

### Added
- `user-config [--check|--install] [--data <vault>]` keeps Codex and Claude user-level configuration in step with templates: engine `defaults/config/<path>`, overridden by vault `<VAULT_DATA>/config/<path>`. Managed blocks (`# vault-engine:begin/end`) are written to Codex `developer_instructions` and `rules/default.rules`; Claude `settings.json` fragments are deep-merged without removing anything. A backup is made before a file's first change and a second run changes nothing. `doctor` and `context` report drift. (#75)
- `config/codex/config.toml` fragments (with `config.windows|linux|darwin.toml` overlays) are upserted into Codex `config.toml`, leaving other text byte-identical and verifying the result by re-parsing; `config/workspace/AGENTS.md` and `CLAUDE.md` are synced as managed blocks in the workspace folder; `*_NATIVE` path placeholders are escaped per target. (#76)
- `codex-hooks --install` also installs the `agent-guard` PreToolUse hook (matcher `^(Agent|spawn_agent)$`), which derives allowed roles, model and effort from the worker profiles and fails open. `doctor` and `context` report installs without it as stale. Codex CLI 0.159.2 was not shown to enforce PreToolUse denials, so the hook takes effect once the CLI honors it. (#74)
- Codex orchestration guidance: plan-and-approve reminders on each prompt while keeping the 150K context warning, delegation warnings repeated at tool calls 4, 6, 8 and later even counts, Codex tool counts logged, and `stats` showing Codex and Claude separately while preserving legacy records. (#71)

### Changed
- The AGENTS template gains orchestration guidance. (#71) (#146)
- `codex-hooks` honors `CODEX_HOME` like the other user-level commands. (#76) (#146)
- Top-level `config/**` in a data repo or `defaults/` is no longer loaded as graph notes. (#75) (#146)

### Fixed
- `user-config` stays importable on Python 3.10 without `tomllib`. (#75)
- The default Codex developer instructions now say to delegate only with `agent_type` worker-low or worker-medium, never default or general-purpose, matching the agent-guard. (#77)

### Known limitations
- Codex UserPromptSubmit/PostToolUse payloads carry no `agent_id`, so subagent calls may count toward the parent turn; the session's final message is not logged. (#71)

### Upgrade notes
- On other computers run `git pull` (or `update`), then `doctor`, then `python tools/graph.py codex-hooks --install` (installs the new agent-guard; Codex may ask you to re-trust the hook) and `python tools/graph.py user-config --install`.
- Hand-written `developer_instructions` text in Codex `config.toml` that duplicates the managed block should be removed manually.
- Vault `config/` templates are opt-in; without them only the engine's generic developer instructions are managed.

## [0.9.0] - 2026-09-30

### Added
- `codex-hooks [--install]` installs the Codex context/delegation hooks and missing worker profiles. Existing hooks are merged and backed up before changes; customized worker TOMLs are kept. `doctor` and `context` report missing/stale hooks and worker profiles and check for explicit, valid top-level Codex model/effort values when `~/.codex` exists. They do not enforce a preferred model because that is user-specific. (#48)
- `reinforce` runs decay automatically after seven days and records the per-machine timestamp in `.graph/last-decay`. (#60)
- `context` reports the retrieval mode and semantic fallback reason; over-budget notes are cut at `##` section boundaries, `show --body` prints the full note, and `stats` reports the keyword-only fallback rate. (#61)
- `delegation-warn` records each orchestrator prompt's inline call count in `usage.log`, and `stats` reports the share exceeding the threshold. The session's final prompt is not logged. (#63)
- `stats --tokens --session <id|current>` reports per-session usage by model, main session and subagents, and individual subagent runs. `current` reads the Claude Code or Codex session ID and otherwise guesses from the most recent session in the working directory. (#66)
- The Claude Code status line shows the session's model shares by tokens (main session + subagents), e.g. `Opus 62%·Sonnet 38%`, parsed incrementally with a cache. (#66)
- `stats --tokens` reports Codex token, call, and estimated API list-price cost shares by model, with linked subagent usage and per-run details. These cost estimates are not Codex subscription charges. (#67)

### Changed
- `stats --tokens` model tables show call, token and cost shares and the main/subagent call split per model; the JSON output gains the matching fields. (#66) (#146)
- For `stats --tokens --session <codex id>`, JSON `totals` now includes the main session and linked subagents; the main session's totals are available in `main_totals`. (#67) (#146)
- Orchestration guidance clarifies when plan approval is needed: splits across two or more agents or ask-first categories require approval; ambiguous scope gets one clarifying question. (#62) (#146)

### Fixed
- Codex cost estimates subtract cached input from the regular input rate; when a model has no listed price, totals and shares are marked partial and use priced models only. (#68)
- Claude Code configuration paths respect `CLAUDE_CONFIG_DIR`, including hooks, models, setup, and statistics. (#49)
- User-level setup honors `CODEX_HOME`, falling back to `~/.codex` when it is unset. (#59)
- `migrate` adds missing `.gitignore` template lines to an existing vault in a separate commit; `doctor` warns about missing lines and tracked files ignored by `.gitignore`. (#65)
- Codex cost estimates clamp regular input to zero when cached input exceeds reported input. (#69)
- Regular input is `max(0, input - cached - cache_write)`: OpenAI documents that input usage includes cache-write tokens and that regular input excludes cached and cache-write tokens ([prompt caching guidance](https://developers.openai.com/api/docs/guides/prompt-caching), [Usage API reference](https://developers.openai.com/api/reference/resources/admin/subresources/organization/subresources/usage/methods/web_search_calls)). (#70)

### Upgrade notes
- If `doctor` reports tracked files that `.gitignore` excludes (for example, `.graph/last-decay` or `.graph/machine.json`), untrack each once with `git rm --cached <file>` and commit. `migrate` does not untrack them because that would delete the files on other computers. (#64)

## [0.8.0] - 2026-09-28

### Added
- Status line gains segments for the active model, thinking effort, current folder and git branch, and an estimated session cost, alongside the existing context usage.
- `claude-hooks` gains a delegation-warn hook that reminds the orchestrator to delegate to a subagent instead of doing the work itself once it has made 4 or more tool calls in a turn.
- `models` command and a single model-selection config: `agent-guard` now derives its allowed models from this config instead of a hard-coded list, and `doctor` warns when Claude Code's settings or worker files deviate from it. Without a `models` config the built-in defaults apply.
- `update --models` step and a context notice for Claude Code hooks or model settings that are stale (installed before a hooks/model change).
- `update --agents` step and a context notice for worker agent definition files (`worker-low.md`, `worker-medium.md`) that are stale.

### Changed
- Worker agent definitions (`worker-low`, `worker-medium`) gain explicit working rules (branch check before editing, commit after each logical step, never pipe test output through `tail`/`head`, commit and report when low on turns). (#146)
- `worker-medium`'s `maxTurns` raised from 60 to 100. (#146)
- The default orchestration standard (`defaults/standards/orchestration.md`) gains rules on waiting for and resuming subagents and on turn limits. (#146)

### Fixed
- Windows: `claude-hooks --install` wrote hook and status line commands with single quotes, which failed to parse in the Windows shell, so the hooks never ran; commands are now quoted so they work on Windows.

### Upgrade notes
- Run `python "$VAULT_ENGINE/tools/graph.py" update --claude-hooks --models --agents` to install or refresh the Claude Code hooks, model settings and worker agent files.
- Windows users who installed the Claude Code hooks before this release had broken (single-quoted) hook commands; the update above fixes them.
- `templates/AGENTS.md` is now template revision 7; translated or otherwise edited copies should be merged by hand, `update --apply-agents` replaces the file outright.
- `agent-guard` behavior is unchanged unless a `models` config has been set.
- No vault data schema change in this release.

## [0.7.0] - 2026-09-28

### Added
- `projects --ask`: a read-only report for the agent listing discovered projects without vault notes, with instructions to ask the user which should get notes (and whether a folder outside the list, such as one that is not a git repo, should be included), then write real overview/status notes by hand. The engine never writes project notes or skeletons.
- `projects --skip NAME...` / `--unskip NAME...`: a per-computer "don't ask" list (`skip_projects` in the gitignored `.graph/machine.json`). Unlike the shared `exclude` patterns in `vault.config.json`, which hide a project on every computer, a skipped project still shows in `projects` (marked skipped) and is only left out of `--missing`, `--ask`, `context` and `doctor` on this computer. `--json` entries gain `"skipped"`.
- `setup` gains a "Projects:" section that runs discovery and prints the next step (`projects --ask`) when projects without notes are found; `--no-projects` skips it.

### Changed
- `context` points at `projects --ask` when the current project has no notes (silent once skipped), and, outside any project, prints one line listing discovered projects without notes, read from the discovery cache only (it never scans). (#146)
- `doctor`'s "projects without notes" warning ignores skipped projects and points at `projects --ask` / `projects --skip <name>`. (#146)
- `templates/AGENTS.md` step 1 adds the project selection rule (template revision 5); the full procedure is in `defaults/standards/agents-details.md` and `docs/agent-setup.md`. (#146)

### Known limitations
- Projects are recognised by folder name: two different projects with the same folder name on two computers share one set of notes.

### Upgrade notes
- `update` runs `setup`, so the new "Projects:" step appears on its own; follow it (run `projects --ask` and answer which projects to add) or skip projects with `projects --skip <name>`.
- Run `python tools/graph.py update --apply-agents` to pick up `AGENTS.md` template revision 5; `doctor` warns while the file is behind. The `context` hint works without it.
- No vault data schema change in this release.

## [0.6.0] - 2026-09-28

### Added
- `update` offers the Claude Code hooks (agent-guard, context-warn, status line) after a successful switch, and when already up to date, if they are missing or point at an old path and this computer has a `~/.claude` folder. An interactive yes or the new `--claude-hooks` flag runs `claude-hooks --install`; `--yes` alone never writes `settings.json` and only prints the command.
- `VAULT_SKIP_DIRS` (comma-separated folder names) adds folders to skip when the engine scans notes, on top of the built-in `.git`, `.obsidian`, `.graph`, `.claude`, `tools` and `__pycache__`.

### Changed
- `templates/AGENTS.md` is ~40% shorter (template revision 4): the Windows variable spelling, the `$VAULT_ENGINE`-empty fallback, the full onboarding procedure and the no-Python fallback moved to a new default note, `defaults/standards/agents-details.md`. All steps and their commands are unchanged. (#146)
- The default `orchestration` note gains the token-economy delegation rules: delegate to a subagent by default, the small-job exception (one short tool call stays with the orchestrator), counting per request rather than per step, and subagents running on a cheaper model than the orchestrator's. (#146)

### Experimental
- `stats --tokens` gains a Codex section (text, and `"codex"` in `--json`): session count, token totals, totals per model and the newest rate limits, read from `~/.codex/sessions` (`--codex-dir`). Read-only, no USD estimate. Codex support is experimental: the output format and fields may change. Known gap: Codex Desktop sessions record only a total, shown under model `unknown`.

### Upgrade notes
- Run `python tools/graph.py update --apply-agents` to pick up the shorter `AGENTS.md` (revision 4); `doctor` warns while the file is behind. A translated copy should keep the template line at the end.
- If the Claude Code hooks are not installed yet, `update` now asks; in a non-interactive session run `python tools/graph.py claude-hooks --install` (or `update --claude-hooks`) and start a new Claude Code session.
- No vault data schema change in this release.

## [0.5.0] - 2026-09-27

### Added
- Worker agent templates (`worker-low`, `worker-medium`) gained token-saving rules: read large files with Grep/targeted Read first, keep test/command output and reports short, and stop to propose a split instead of continuing if a task is too large for one run.
- Worker agents now run with a restricted tool allowlist (`Read, Grep, Glob, Bash, Edit, Write`, plus `WebFetch, WebSearch` for `worker-medium`) and a `maxTurns` cap (40 for `worker-low`, 60 for `worker-medium`); neither can start subagents.
- `stats --tokens [--projects-dir] [--since YYYY-MM-DD] [--top N] [--json]` reports Claude Code transcript token usage: totals by model, main sessions vs subagents, top sessions, sessions over a high peak-context threshold, median first-call context, subagent turn distribution, and a list-price USD estimate. Read-only; prints only numbers and session/agent ids.
- `claude-hooks [--settings PATH] [--install]`: opt-in installer for two hooks. `agent-guard.py` (PreToolUse on `Agent`) denies starting a subagent that is not a `worker-*` type or that requests a model other than `sonnet`/`haiku` (`VAULT_AGENT_GUARD=off` disables it). `context-warn.py` (UserPromptSubmit) warns once context passes a threshold (`VAULT_CONTEXT_WARN`, default 150000) to save state and start a new session or `/compact`, then every +25K after. A status line script prints current context usage. `doctor` warns when the hooks are not installed.

### Upgrade notes
- After updating, run `python tools/graph.py claude-hooks --install` to enable the agent-guard and context-warn hooks and the context status line; `doctor` warns if they are still missing. Start a new Claude Code session afterwards so the updated worker agent definitions (tool allowlist, `maxTurns`) and hooks take effect.

## [0.4.0] - 2026-09-26

### Added
- `machine --project-root` registers this computer's project root in `.graph/machine.json`, replacing the earlier `init --project-root` on a second computer; `init` now refuses to run inside another git repository.
- `init` and `setup` scopes are split: `update` no longer touches shell/env files (equivalent to `setup --yes --no-env`), and `setup` preserves the user's own `worker-*.md` files.
- Guard also catches foreign (non-Turkish) IBAN, phone and SSN-like formats; the keyword fallback used without Ollama loads fewer notes, and an Ollama model hint plus an embedding timeout were added.
- `update.channel()` gains a `"prerelease"` value, backward compatible with the existing stable/dev channels.
- `templates/AGENTS.md` now points at real `defaults/` paths, adds a working note per folder, a `template: N` revision line, and (revision 2) `pull --autostash` plus an end-of-task push step; `update --apply-agents` diffs and applies template changes while keeping the last line of translated/customized copies.
- Windows installation hardening: a learned `VAULT_DATA` fallback with a restart notice, and NUL-stdin handling for `onboard`/`update`/`migrate`.
- Engine commands (`onboard`, `reinforce`, `migrate`, etc.) commit the files they write themselves instead of leaving them staged; a `.gitattributes` (`* text=auto eol=lf`) is added to new and existing vaults to avoid CRLF diffs.

### Fixed
- `migrate` and project-root detection hardened (root detection edge cases, hook Python selection actually finds a working interpreter, `init --force` for a previously initialized folder, the master→main doctor suggestion adapts to the current branch, `update`/`migrate --data`).
- Embedding hang, PowerShell quoting note, additional guard format coverage, and a projects-list cache fix from the Windows installation retest.
- NUL-stdin exit codes for `onboard`/`update`/`migrate` corrected; an existing vault's `AGENTS.md` env-var line can be moved by hand.

### Upgrade notes
- First update from 0.1.0 or 0.2.0 is still manual (see "Updating from 0.1.0 or 0.2.0" in the README); it runs the old updater's one-time `setup --yes`, then `python tools/graph.py migrate --yes`, which records `"schema": 1` and commits once in the data repo, then `doctor`. Push the data repo afterwards. From 0.3.0 on, use `update`.
- If `vault.config.json` still has a computer-specific `project_roots` entry, move it to `.graph/machine.json` on that computer with `machine --project-root <path>` (not `init --project-root`, which no longer exists) and remove it from the shared file. Also make sure every computer sharing the vault, and the data repo's CI pin (`@v0.3.0` or later), are on 0.3.0+ before continuing.
- `update` no longer touches shell/env files; if you relied on it re-running `setup`'s environment step, run `setup --yes` yourself once.
- `setup` now leaves your own `worker-*.md` files alone; the learned machine file name is a neutral `pc-xxxx` instead of the hostname, and existing `pc-<hostname>.json` files can be renamed or left in place.
- If guard now flags previously-accepted foreign IBAN/phone/SSN-like text in existing notes, mask it or add `guard:ignore`.
- `templates/AGENTS.md` in an existing data repo is not updated automatically; run `update --apply-agents` (or diff manually) to pick up the real `defaults/` paths, the `template: N` line, and the `pull --autostash` / end-of-task push steps, keeping the last line of any translated or customized copy.
- No vault data schema change in this release (schema stays as introduced in 0.3.0).

## [0.3.0] - 2026-09-25

### Added
- `update [--check] [--to TAG] [--yes] [--apply-agents]` moves a stable install (engine checked out at a release tag) to another release. It fetches tags, shows the CHANGELOG sections in between, asks for confirmation, checks out the tag, then runs the new version's `migrate`, `setup` and `doctor`. A dirty checkout, and a downgrade below the vault's data schema, are refused. A development checkout (on a branch) is left alone.
- Release check on the stable channel: at most once a day after `reinforce`, the engine reads the newest tag with `git ls-remote` (nothing is sent). `doctor` shows a WARN and `context` one hint line when a newer version exists. Turn it off with `"updates": {"check": false}` in `vault.config.json` or `.graph/machine.json`. `doctor` also shows the channel.
- Vault data schema: `vault.config.json` gets `"schema"` (missing means 1). An engine older than the vault refuses commands that write shared data (learned edges, `mv`, `onboard`, `init`, `feedback set`), while `context` keeps working. This check starts with 0.3.0: 0.1.0 and 0.2.0 write to any vault. `migrate [--yes]` upgrades an older vault and commits only the files it changed.
- On macOS/Linux, `setup` asks and then writes `VAULT_ENGINE`/`VAULT_DATA` into the shell startup file (`~/.zshrc`, `~/.bashrc` or `~/.bash_profile` on macOS, fish config, or `~/.profile`) inside a `# >>> vault-engine >>>` block. `doctor` tells "set there, restart needed" apart from "not set".
- Setup guide: using an existing data repo on a second computer (Step 3b), and an "Updating" section for agents.

### Fixed
- `context` counted core notes and the project's status/overview against the token budget even though it always prints them. In a project with a long status note, no task-relevant note was loaded.
- `init` overwrote an existing `vault.config.json`. It now keeps existing keys.
- Project roots are per computer: they are read from `.graph/machine.json` first, then `vault.config.json`, then the engine's parent folder. `init` no longer writes this computer's absolute path into the shared `vault.config.json`.
- A new data repo starts on branch `main`, the branch its CI watches, with an initial commit when git has an identity. The setup guide asks for the git identity before the GitHub backup, because the push needs a commit.
- The data repo CI (`.github/workflows/vault.yml`) is pinned to the installed engine tag instead of `@main`; `update` moves the pin.
- The `AGENTS.md` template only runs `git pull`/`git push` when the vault has a remote.

### Upgrade notes
- **First update from 0.1.0 or 0.2.0 is manual** (neither has an `update` command; see "Updating from 0.1.0 or 0.2.0" in the README for the full steps). In the engine folder: `git fetch --tags && git checkout v0.3.0`, then `python tools/graph.py migrate --yes` (records `"schema": 1` in `vault.config.json` with one commit in the data repo) and `python tools/graph.py doctor`. Push the data repo afterwards. From 0.3.0 on, use `python tools/graph.py update`.
- Do the same on every computer that shares the vault.
- If `vault.config.json` has `project_roots` with a computer-specific path, move it to `.graph/machine.json` on each computer (same key), and remove it from the shared file.
- If your data repo's `.github/workflows/vault.yml` uses `<owner>/vault-engine@main`, change it to `@v0.3.0`; later updates move it automatically.
- `AGENTS.md` in an existing data repo is not updated automatically. Optionally copy two changes from `templates/AGENTS.md`: step 5 (ask before updating) and the remote check in steps 1 and 4.

## [0.2.0] - 2026-09-25

### Added
- `mv <note> <dest>` moves or renames a note and updates `[[links]]`, `weights` keys and learned edges together (`git mv` inside a repo).

### Fixed
- `context` in a project always loads `<project>-status` and `<project>-overview`, outside the token budget like core notes. The project's other notes are ordered by relevance to the task instead of by name, so a long note no longer pushes the status note out.
- The engine or data folder counts as a project when the data repo has `projects/<folder>/` notes, so people developing the engine get its project context and discovery.
- A session started before `setup` does not see `VAULT_ENGINE`: `doctor` now says so and asks for a restart, `setup` asks to restart open terminals and agents, and the `AGENTS.md` template tells agents how to read the values meanwhile.

### Upgrade notes
- No config or data layout changes.
- `AGENTS.md` in an existing data repo is not updated automatically. Optionally copy the new paragraph about an empty `$VAULT_ENGINE` from `templates/AGENTS.md`.

## [0.1.0] - 2026-09-25

First public release.

### Added
- Weighted note graph: `context` / `query` load the notes relevant to a task (keyword + optional local embeddings via Ollama), `reinforce` / `decay` learn from use, `stats` shows whether agents follow the workflow.
- Engine / data split: notes live in the user's own data repo (`VAULT_DATA`); generic notes ship in `defaults/`, a data note with the same path overrides them.
- Project recognition from the working directory and project discovery (`projects`).
- Setup commands: `init` (new data repo from `templates/`), `setup` (environment variables, Claude Code subagents, routing files), `doctor` (health check), `onboard` (profile from a few questions, for terminals and agents).
- Agent-led installation guide for non-technical users (`docs/agent-setup.md`), Turkish quick start (`README.tr.md`).
- Personal-data guard (`guard`, git hooks) and engine `leakcheck`; both also run on GitHub Actions, the guard as a reusable action for data repos.
- Opt-in feedback (`feedback`, off by default).
- Claude Code subagent definitions (`tools/claude-agents/`); Codex detection.
