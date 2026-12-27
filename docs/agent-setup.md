# Agent setup guide (for the AI agent doing the install)

You are installing **vault-engine** for a non-technical user who pasted a one-sentence
request into you. They have never used git, YAML, or environment variables — do not
assume any of that knowledge. Follow this guide step by step.

## Ground rules

- **Speak the user's language.** Detect it from their message and reply in that language
  throughout, even though this guide is in English.
- **One plain sentence per step.** Before you run a command, tell the user in one simple
  sentence what it does and why — no jargon (say "a private online backup", not "a
  remote git repository").
- **Ask before you act**, specifically before: installing any software, creating a
  GitHub repository, or changing environment variables. A simple "OK to continue?" is
  enough; wait for a yes.
- **Never invent paths or answers.** If a step below asks something of the user, ask
  them — don't guess personal details (real name, email, etc.) beyond what git itself
  requires, and don't collect anything else.
- If a command fails, show the user the plain-English reason and offer to retry, skip,
  or stop — don't loop silently.

Commands below use `python`. If the user's `python` is Python 2 or missing, use
`python3` on macOS/Linux and `py -3` on Windows (there `python3` may only open the
Microsoft Store).

On Windows, find out which shell your commands run in (Git Bash, PowerShell or cmd):
environment variables and the `reg` command are written differently in each.

| Windows | Git Bash | PowerShell | cmd |
|---|---|---|---|
| Use a variable | `$VAULT_ENGINE` | `$env:VAULT_ENGINE` | `%VAULT_ENGINE%` |
| Read the value `setup` saved for the user | `MSYS_NO_PATHCONV=1 reg query 'HKCU\Environment' /v VAULT_ENGINE` | `reg query HKCU\Environment /v VAULT_ENGINE` | `reg query HKCU\Environment /v VAULT_ENGINE` |

The commands in the steps below work as written in all three.

---

## Step 0 — Check prerequisites

Check for each tool and, only after the user agrees, install what's missing with the
platform's package manager.

| Tool | Check | Windows (winget) | macOS (brew) | Linux (apt) |
|---|---|---|---|---|
| Python 3.10+ (3.11+ only for Codex `config.toml` settings) | `python --version` | `winget install Python.Python.3.12` | `brew install python@3.12` | `sudo apt install python3` |
| git | `git --version` | `winget install Git.Git` | `brew install git` | `sudo apt install git` |

Optional, ask separately (explain each is optional and what it buys the user):

| Tool | Why | Windows | macOS | Linux |
|---|---|---|---|---|
| GitHub CLI `gh` | lets you create a **private** backup repo for their notes | `winget install GitHub.cli` | `brew install gh` | `sudo apt install gh` |
| Ollama | better note search (semantic, not just keyword); explain it downloads a ~1.2 GB model and is entirely optional | `winget install Ollama.Ollama` | `brew install ollama` | see https://ollama.com/download |

If the user wants Ollama, after installing run:
```
ollama pull bge-m3
```

If `python` or `git` is still not found right after a `winget install`, the open terminal
has the old `PATH`: ask the user to restart the terminal and the agent, then continue.

If they skip `gh` or Ollama, say plainly that everything still works — backups just
stay local, and search falls back to keyword matching.

---

## Step 1 — Pick folders

Ask the user where they keep their code/projects (the "projects folder"). Suggest a
sensible default such as `~/Dev` (or `%USERPROFILE%\Dev` on Windows) if they're unsure.

Default locations, inside that folder:
- Engine: `<projects folder>/vault-engine`
- Data (their notes): `<projects folder>/vault`

Confirm both paths with the user before creating anything. The data folder must not be
inside another git repository (for example inside one of their projects): `init` refuses
that, so pick a folder next to it instead.

Also ask: "Have you used vault-engine on another computer, with your notes backed up
on GitHub?" If yes, ask for that backup's address and follow **Step 3b** instead of
Step 3 and Step 5.

---

## Step 2 — Clone the engine

Tell the user this downloads the vault-engine program itself (no personal data in it).

If you already cloned vault-engine somewhere to read this guide: when that copy is exactly
at `<projects folder>/vault-engine`, skip the `git clone` line and run the rest. Otherwise
clone it again to the confirmed path and, after asking the user, delete the first copy.

```
git clone https://github.com/Eazy-K/vault-engine.git "<projects folder>/vault-engine"
cd "<projects folder>/vault-engine"
python -c "import re,subprocess as s; t=[x for x in s.check_output(['git','tag']).decode().split() if re.fullmatch(r'v\d+\.\d+\.\d+', x)]; t.sort(key=lambda x: [int(n) for n in x[1:].split('.')]); print(t[-1] if t else '')"
```

`git describe --tags --abbrev=0` also picks up pre-release tags like `v0.4.0-rc1`, so pick
the tag with this command instead: it prints only `vX.Y.Z` release tags, the highest one,
for example `v0.3.0`. Switch to it:

```
git checkout <the tag it printed>
```

This switches to the latest released version, so the user never gets unfinished work from `main`. New installs are on the stable channel (a release tag); that is the default and what you should leave the user on. If the command above printed nothing, this repo has no release tags yet — tell the user the engine will stay on `main` (the dev channel, which `doctor` warns about until a release exists) and skip the checkout. To update later use `python "<projects folder>/vault-engine/tools/graph.py" update`, which shows what changed and asks before switching to the new version — never `git pull` on this install (HEAD is detached at a tag, not on a branch). See "Updating (later sessions)" below.

---

## Step 3 — Create the data repo

This creates the folder that will hold the user's own notes, as a local git repository.

```
python "<projects folder>/vault-engine/tools/graph.py" init "<projects folder>/vault" --yes
```

**Install profile.** Ask the user whether they want only the memory (notes, `context`,
`reinforce`, the commit guard: no worker agents, no delegation rules) or the full install
(memory plus the orchestration layer: worker agents, the `codex-worker` skill, delegation
rules and their hooks). Memory is the default: `init` without `--profile` on a new data
folder installs it. For the full install, add `--profile full` to the `init` command above;
`setup` and `claude-hooks --install` then install what that profile needs. The profile is
saved as `"profile"` in `vault.config.json` and can be switched later (memory to full:
re-run `init <data> --profile full --yes`, then `update --all --apply-agents` on each computer; see
`--profile` under "Setup" and "Switching to memory" in `docs/commands.md`). An existing
vault keeps its profile.

---

## Step 3b — Use an existing data repo (second computer)

Only if the user already has a data repo from another computer. Tell them this
downloads their own notes from their private backup.

1. Check `gh auth status`; if not logged in, run `gh auth login` and let the user
   complete it (the backup is private, so git needs their login).
2. Clone it and point it at this engine's guard hooks:
   ```
   git clone <backup address> "<projects folder>/vault"
   git -C "<projects folder>/vault" config core.hooksPath "<projects folder>/vault-engine/tools/hooks"
   ```
   Use forward slashes in the `core.hooksPath` value, also on Windows.

Do **not** run `init` on it: it would recreate template files the user deleted on
purpose and rewrite `vault.config.json`, which every computer using this data repo shares.

Each computer uses the folder that holds its engine as its projects folder, which is why
Step 1 puts the engine there. Only if this computer keeps its projects somewhere else, save
that folder for this computer alone (it changes only the gitignored
`<data repo>/.graph/machine.json`):
```
python "<projects folder>/vault-engine/tools/graph.py" machine --data "<projects folder>/vault" --project-root "<their projects folder>"
```

Then do Step 4 (git identity is per computer), skip Step 5 (the backup already exists),
do Step 6, and skip Step 7 unless `doctor` says the profile is still the unfilled
skeleton.

---

## Step 4 — Git identity for the data repo (only if missing)

Check inside the data repo:
```
git -C "<projects folder>/vault" config user.email
git -C "<projects folder>/vault" config user.name
```
If either is empty, ask the user for a name to use for their own notes' commit history
(it never leaves their machine unless they chose the GitHub backup in the next step).
Suggest GitHub's private no-reply email format (`<username>@users.noreply.github.com`) if
they plan to back up to GitHub, otherwise any name/email they're comfortable with. Never
ask for more personal data than git itself needs.
```
git -C "<projects folder>/vault" config user.name "<name>"
git -C "<projects folder>/vault" config user.email "<email>"
```

`init` (Step 3) already tried to make an initial `chore: initialize vault` commit; if it
printed that it couldn't (no git identity yet), make that commit now that identity is set:
```
git -C "<projects folder>/vault" add -A
git -C "<projects folder>/vault" commit -m "chore: initialize vault"
```

---

## Step 5 — Optional private backup on GitHub

Ask: "Do you want your notes backed up privately on GitHub?" Only proceed if yes. This
needs a commit to push, which is why it comes after Step 4.

1. Check `gh` is installed and logged in: `gh auth status`. If not logged in, run
   `gh auth login` and let the user complete it interactively.
2. Create a **private** repo and push the data folder to it. Make it unmistakably clear
   to the user that this repository must stay private (it will hold their notes):
   ```
   gh repo create <name> --private --source "<projects folder>/vault" --push
   ```
3. If there's no GitHub account or the user declines, say clearly: "Your notes will
   stay only on this computer, that's fine." Mention that this also means later steps
   that would `git pull`/`git push` are simply skipped — the vault works fully offline.

---

## Step 6 — Connect the engine (environment variables + agent files)

Explain: this tells your coding agent(s) where the engine and the notes live.

```
python "<projects folder>/vault-engine/tools/graph.py" setup --data "<projects folder>/vault" --yes
```

If the user works with Codex, also run `codex-hooks --install` now. `setup` does not do it. It installs the
`orchestration-context.py` SessionStart hook into `~/.codex/hooks.json`; that hook gives
Codex the "read the vault's `AGENTS.md` first" instruction, and only in a folder the engine
recognises. It works in both profiles: under the `memory` profile it installs that one
entry and no worker profile (the full profile adds the other Codex hooks and the worker
profiles). Then the user approves the new hook once with `/hooks` inside Codex; until then
Codex starts without the instruction (`doctor` warns).
A Codex session the user opens directly is a free agent: under the full profile it gets 
`defaults/config/codex/free-agent-instructions.md` (a file at `<data>/config/codex/free-agent-instructions.md` 
replaces it) instead of the orchestration rule, its delegation reminders stay silent, and `context` leaves 
`layer: orchestration` notes out of its load list. A worker that Claude starts through `codex-worker` 
(`VAULT_CODEX_DEPTH` set) keeps the orchestration behaviour. Do not tell Codex users to run `setup --user-level`: it no longer writes
`~/.codex/AGENTS.md` (a line there would reach every folder). It still adds the routing line
to `~/.claude/CLAUDE.md` for Claude Code, if the user wants Claude to find the vault in every
folder. `update --all` removes the line an older `--user-level` wrote into
`~/.codex/AGENTS.md` when it matches exactly; a different line is left alone and `doctor` warns.

Codex orchestrator parity (`tools/codex-hooks/`, `tools/codex-agents/`, `tools/codex_hooks.py` and the parity list) is kept and installable and follows the same gate as the Claude hooks (`tools/orch_gate.py`: install profile, `VAULT_ORCH` and the folder scope in `docs/commands.md`, "Which folders get the orchestration layer"); no new Codex-only features since 2026-11-08. Codex started by `codex-worker` runs as a worker under the Claude orchestrator; a session the user opens directly is a free agent, and Claude and Codex can call each other as peers through the `codex` and `claude` skills.

`--yes` means `setup` asks nothing itself, so ask the user before this step (it changes
environment variables). On Windows it saves them with `setx`, which only takes effect in a
**new terminal window** — mention this to the user. On macOS/Linux it writes
`VAULT_ENGINE`/`VAULT_DATA` into the shell startup file it detects (`~/.zshrc`,
`~/.bashrc`/`~/.bash_profile` on macOS, the fish config, or `~/.profile`), inside a clearly
marked `# >>> vault-engine >>>` block.

It also gives this computer a neutral name such as `pc-3f9a` for its file of learned links
(`.graph/learned/<name>.json`, committed with the notes), instead of the computer's own
name. Existing files in `~/.claude/agents/` (or `$CLAUDE_CONFIG_DIR/agents/`; every registered Claude config dir, see `claude-dirs`) with the user's own content are kept and
listed as `skipped`; tell the user if that happens.
Either way, tell the user to restart their open terminal(s) and any coding agent
(Claude Code, Codex) after the install — they only see the new values after that restart.

That includes you: this session keeps running without `VAULT_ENGINE`/`VAULT_DATA`. Finish
the install without restarting; the next steps pass `--data` and use full paths for that
reason.

---

## Step 7 — Get to know the user (onboarding conversation)

This fills in a short profile so the agent adapts to how the user likes to work. Ask a
few questions at a time, in the user's language, offering sensible defaults so they can
just say "that's fine."

1. Get the questions as structured data:
   ```
   python "<projects folder>/vault-engine/tools/graph.py" onboard --questions
   ```
   This prints JSON with question ids: `chat_language`, `notes_language`,
   `code_language`, `detail` (short/balanced/detailed), `explain_level`
   (beginner/intermediate/expert), `ask_before` (multiple choice: architecture,
   new-dependencies, deleting, paid-or-external-services, pushing-or-publishing),
   `extra` (free text, optional).
2. Ask the user each question conversationally (translate into their language; a couple
   at a time, not all at once), propose a default, accept their answer or the default.
3. Write the answers as JSON (UTF-8; a BOM is fine) to a **temporary file outside any
   repo**, e.g. your own scratch/temp directory, not inside the engine or data folder.
4. Save the profile:
   ```
   python "<projects folder>/vault-engine/tools/graph.py" onboard --answers "<temp file path>" --data "<projects folder>/vault"
   ```
5. Delete the temporary file afterward.
6. `onboard` commits the profile notes it wrote (`chore: fill in profile`). If it printed
   `not committed`, run the commit line it shows. If Step 5 set up a backup, push it:
   ```
   git -C "<projects folder>/vault" push
   ```
   `git -C "<projects folder>/vault" status` should now print `nothing to commit, working
   tree clean`.

Don't run `onboard` without `--questions` or `--answers`: it only asks its questions in a
terminal where a person types the answers, and otherwise stops without writing anything.

---

## Step 8 — Health check

```
python "<projects folder>/vault-engine/tools/graph.py" doctor --data "<projects folder>/vault"
```
Each line is `OK`, `WARN`, `FAIL`, or `INFO`. Fix what you reasonably can (e.g. rerun a
skipped step), explain anything you can't fix (e.g. "Ollama not running" is fine to
leave — see Troubleshooting), and don't treat `INFO`/optional `WARN`s as failures.
In this session, `WARN` lines saying `VAULT_ENGINE`/`VAULT_DATA` are set but not in this
process (or not set) are expected: they go away once the terminal and agent restart.

---

## Step 8b — Project selection

Step 6's `setup` already ran project discovery and, if it found sibling projects without vault
notes, printed a "next step" line. If it did (or `doctor` warned `projects without notes`), run:
```
python "<projects folder>/vault-engine/tools/graph.py" projects --ask
```
This only reports candidates (name, README line, languages, last commit) plus instructions; it
never writes notes itself. Then:
1. Ask the user which of the listed projects should get vault notes, and whether there is a
   project folder not in the list (not a git repo, or kept elsewhere) they want included too.
2. For each project the user picks: read its README, top-level folder layout, and manifest files
   (`package.json`, `pyproject.toml`, ...), plus recent commit metadata only — metadata, never
   the code itself.
3. Write real `projects/<name>/<name>-overview.md` and `projects/<name>/<name>-status.md` notes
   (no skeleton/placeholder notes), run
   `python "<projects folder>/vault-engine/tools/graph.py" lint`, and commit.
4. For the rest, run `projects --skip <name> [<name> ...]` so this computer stops asking about
   them (`projects --unskip <name>` undoes that later).

If nothing was found, `projects --ask` prints a short "nothing to ask" line instead — nothing
else to do here.

---

## Step 9 — Summary for the user

End with a short, plain-language summary covering:
- What was installed and where (engine folder, data folder).
- Whether a private GitHub backup was set up, and its name.
- How to use it: "Just keep working with your coding agent as usual — it will
  automatically load your relevant notes for each task."
- How to add notes: the agent writes notes as it learns (for example under
  `<data folder>/projects/<project>/` once there is something to keep); the user can edit
  `<data folder>/profile/` by hand anytime.
- How to undo, if they ever want to (give them these steps, don't run them now). First
  list what would go: `python "$VAULT_ENGINE/tools/graph.py" uninstall` (a dry run: it names every
  piece it would remove and every piece it will not touch). Then, with the user's OK,
  `python "$VAULT_ENGINE/tools/graph.py" uninstall --apply` removes everything the engine
  installed, in the right order, backing up each edited file first (`*.bak-<date>`); run it
  while the engine folder still exists. It removes only what is provably the engine's: hook
  entries pointing at `claude-hooks/<name>.py` / `codex-hooks/<name>.py`, the `statusLine` if
  it runs the engine's `statusline.py`, the marked blocks in Codex `config.toml`,
  `rules/default.rules` and the workspace `AGENTS.md`/`CLAUDE.md`, and worker agent, skill and
  Codex worker files that are identical to a shipped version (in worker files, a change to
  only the model, effort or turn cap settings does not count). With `--orchestration` it
  removes only the orchestration layer (what `doctor` lists as leftovers under the memory
  profile) and keeps the memory-layer pieces. A second run changes nothing. It never removes
  a worker file with edited instructions, `model`/`effortLevel` from `models --apply`, keys merged from the
  vault's `config/claude/settings.json`, `tool_output_token_limit`, the Codex `[hooks.state]`
  trust entries, `*.bak` files, the `@…/AGENTS.md` routing line in a `CLAUDE.md` (step 4), the
  data repo's `core.hooksPath` that points at the engine's `tools/hooks`, environment
  variables, the engine and data folders or any hook or agent the user added; it lists them
  (the routing line and `core.hooksPath` only when it finds them), prints an `ERROR` line and
  exits with code 1 for a file it could not read or edit safely (for example `config.toml` on
  Python 3.10), and the numbered steps
  below are how to remove them by hand (they also work without the command; do them in this
  order, so no hook is left pointing at a deleted engine folder). The lists below
  are what `setup`, `claude-hooks --install`, `codex-hooks --install`, `user-config --install`
  and `models --apply` install. Under the
  memory profile only the parts marked (memory) exist; the rest were never installed, or are
  leftovers of an earlier full install (`doctor` lists those).
  This undo may leave empty `agents/` and `skills/`
  folders and an empty `config.toml` when done by hand; they are harmless and can be deleted.
  1. Remove the hook entries first. In `settings.json` of every Claude config dir
     (`~/.claude`, `$CLAUDE_CONFIG_DIR`; `claude-dirs` lists them), delete each hook whose
     `command` contains `claude-hooks/` followed by one of: `reinforce-check.py`
     (memory), `git-guard.py` (memory), `agent-guard.py`, `read-guard.py`, `budget-guard.py`,
     `context-warn.py`, `delegation-warn.py` (two entries: PostToolUse and Stop),
     `subagent-log.py`, `permission-request.py`, `orchestration-context.py`; and the
     `statusLine` object if its command contains `statusline.py` (memory). Keep the user's own
     hooks. `claude-hooks --install` writes these commands with forward slashes on every OS
     (`C:/…/tools/claude-hooks/git-guard.py` on Windows). `models --apply` also set `model` and
     `effortLevel` there: leave them if the user likes that model. In `~/.codex/hooks.json`
     (`$CODEX_HOME`) delete the hooks whose command contains `codex-hooks` followed by a slash
     or a backslash and then one of: `context-warn.py`, `agent-guard.py`, `delegation-warn.py`
     (PostToolUse and Stop), `git-guard.py`, `subagent-log.py`, `orchestration-context.py` (7
     entries in a full install). `codex-hooks --install` writes the path in the OS style:
     on Windows with backslashes (`…\tools\codex-hooks\git-guard.py`, shown doubled, `\\`, inside
     the JSON file), so a search for `tools/codex-hooks/` would find nothing there. When that
     leaves `hooks.json` as `{"hooks": {}}`, delete the file. The installers kept dated backups
     next to those files (`settings.json.bak-<date>`, `hooks.json.bak-<date>`); restoring one
     also works.
  2. Delete the engine's worker files. In every Claude config dir: the agent files
     `agents/worker-advisor.md`, `worker-design.md`, `worker-design-verify.md`,
     `worker-low.md`, `worker-medium.md`, `worker-verify.md`, `worker-viewer.md` (and an old
     `worker-codex.md`), and the skill folders `skills/codex-worker/` and `skills/codex/`; rename a
     `worker-*.md.bak` or `SKILL.md.bak` back if `setup` made one. In `~/.codex/agents/`:
     `worker-low.toml`, `worker-medium.toml`, `worker-viewer.toml`; in `~/.codex/`: the skill
     folder `skills/claude/`. (Full install only.)
  3. If `user-config --install` (or `update --all`) was run, undo what it wrote. In
     `~/.codex/config.toml` (the user's own file: never delete it): the block between
     `# vault-engine:begin` and `# vault-engine:end` inside `developer_instructions`; if only
     that block was inside, delete the whole `developer_instructions` entry, otherwise an empty
     `developer_instructions = '''...'''` wrapper stays (harmless, untidy). Also delete the
     line `tool_output_token_limit = 3000` when the user never set that value themselves, and
     any other key the vault's own `config/codex/config.toml` fragment put there (only if the
     vault has one). The `trusted_hash` entries Codex recorded when the user approved hooks
     (under `[hooks.state…]`) are Codex's own and may stay. In `~/.codex/rules/default.rules`
     (only if the vault ships `config/codex/default.rules`): delete the same marked block, and
     the file if nothing else is in it. In the data folder's parent folder, `AGENTS.md` and
     `CLAUDE.md` (only if the vault ships `config/workspace/` templates): delete the block from
     `<!-- vault-engine:begin -->` to `<!-- vault-engine:end -->`, and the file if nothing else
     is in it. In each Claude `settings.json` (only if the vault ships `config/claude/settings.json`):
     the keys of that file were merged into the user's own; remove them by hand. The `*.bak`
     copies made before each write are the files as they were before.
  4. Remove the routing lines. Delete `<projects folder>/CLAUDE.md` if it only has the
     `@…/AGENTS.md` line Step 6 wrote; otherwise remove just that line. With `--user-level`:
     remove the vault line (`@…/AGENTS.md`) from `CLAUDE.md` in every Claude config dir and the
     line "Context and rules are in …/AGENTS.md" an older engine wrote into `~/.codex/AGENTS.md`; delete either file if
     it is then empty (the engine creates it when it is missing).
  5. Remove the environment variables. Windows:
     `reg delete HKCU\Environment /v VAULT_ENGINE /f` and the same with `VAULT_DATA`
     (in Git Bash: `MSYS_NO_PATHCONV=1 reg delete 'HKCU\Environment' /v VAULT_ENGINE /f`);
     `setx VAULT_ENGINE ""` does not remove it. macOS/Linux: delete the
     `# >>> vault-engine >>>` … `# <<< vault-engine <<<` block from the shell startup file
     Step 6 named.
  6. In the data repo run `git config --unset core.hooksPath` (`init` pointed it at the
     engine's `tools/hooks`). Only now delete the engine folder and the data folder (their
     notes are not recoverable unless backed up).
  7. Optionally delete the GitHub backup with `gh repo delete <name>`.

---

## Updating (later sessions)

When `context` output includes the update line, or `doctor` shows a `WARN` about a
newer version, ask the user once, in plain language ("A new version of vault-engine is
available, want me to check what changed?"). If they agree:

1. Run `python "<projects folder>/vault-engine/tools/graph.py" update --check` to see
   what's new, and summarize the changelog for the user in their own language.
2. Only after the user agrees to proceed, run `update --all` to actually switch versions
   (`update --yes` does the same but leaves `~/.claude` and `~/.codex` alone). It then runs
   the new version's `migrate`, `setup` (never environment variables or shell startup
   files), the `AGENTS.md` check, Claude subagent files, Codex workers, Claude Code hooks,
   model settings, Codex hooks, the user config, the removal of the old Codex pointer line
   and finally `doctor`, and lists every change (under the `memory` profile the agents,
   models and user-config steps are skipped and the Codex step installs only the vault-pointer
   hook). The same
   single command works on the dev channel (engine on `main`): with a clean tree it
   fast-forwards from origin first; on another branch, with local changes or a diverged
   `main` it stops and prints the exact fix command. Never update the engine by hand
   (`git pull`/`merge`/`checkout`, ad-hoc branches).
3. If the update shows a diff for `AGENTS.md` (or `doctor` warns that it is behind the
   template), explain in plain language what changed. `update --all` replaces a stale or
   missing file with the template and commits it in the data repo; an `AGENTS.md` the user
   translated or edited is kept (the update says so), and only `update --apply-agents`
   replaces it (it works even when the engine is already up to date). If the user's
   `AGENTS.md` is translated or edited, offer to carry the changes into their version
   instead, keeping the template's last line (`vault-engine AGENTS.md template: N`) so
   later updates know it is current.
   `update` commits each file it writes in the data repo (the CI pin in
   `.github/workflows/vault.yml`, `AGENTS.md`), like `migrate`; it never pushes. If the
   data repo has a backup, push it afterward (`git -C "<projects folder>/vault" push`).
   A `doctor` `WARN` about uncommitted vault-engine files names what is left to commit.
4. If a command refuses to run because the vault's data schema is newer than this
   computer's engine, run `update` on this computer too.
5. If `context` output includes a line about Claude Code hooks, model settings or
   subagent files being out of date on this computer (only shown when `~/.claude`
   exists), ask the user once, then run the `update` command it gives (`update --all`,
   which installs/syncs the Claude and Codex hooks, model settings and agent/worker files
   without further prompting; `update` alone offers each interactively instead). Codex
   worker profiles (`<CODEX_HOME>/agents/worker-*.toml`) that are missing or an unedited
   older version are refreshed (a changed `model` or `model_reasoning_effort` is kept),
   edited ones are kept, and the Codex hooks
   (`hooks.json`, backed up first) are installed when `~/.codex` exists. Every `doctor`
   `WARN` names its fix command (preferably `update --all`) or says `manual:`.
   With the `codex` CLI installed, `doctor` also reports the Codex version, login
   (`codex login status`), a static workspace-write sandbox note (the `[windows]
   sandbox` setting; it never runs Codex), the worker profiles, the `codex-worker`
   skill and the git-guard hook, and an `INFO` when `config.toml`'s
   `model_reasoning_effort` differs from `worker-medium`'s. Without the CLI it prints
   one `INFO` line and skips the CLI checks.
   `doctor` also prints one `INFO` line counting Claude's private memory records
   (`projects/*/memory/` in the Claude config dir): records, project folders and records
   with no `[[note]]` link to a vault note. It only counts and never affects the exit code.

Only 0.3.0 and later check for new versions and have `update`. On 0.1.0 and 0.2.0 you
get no update line, and `update` fails with `invalid choice: 'update'`; use the next
section instead.

### Updating from 0.1.0 or 0.2.0 (no `update` command)

Check the version first: `python "<projects folder>/vault-engine/tools/graph.py" --version`.
If it says 0.1.0 or 0.2.0, update by hand once; from then on `update` works. These steps
do what `update` does. Ask the user before step 4, like for any update. The copy of this
guide inside an 0.1.0/0.2.0 engine folder doesn't have this section yet; read it on
GitHub, or with `git -C "<projects folder>/vault-engine" show origin/main:docs/agent-setup.md`
after step 2.

1. Make sure the engine folder has no local changes: `git -C "<projects folder>/vault-engine" status --porcelain`
   must print nothing. If it does, show the user and stop.
2. Download the release list and find the newest release:
   ```
   git -C "<projects folder>/vault-engine" fetch --tags origin
   git -C "<projects folder>/vault-engine" tag --list "v*" --sort=-v:refname
   ```
   The first line is the newest release (for example `v0.4.0`).
3. Read what changed: `git -C "<projects folder>/vault-engine" show <new tag>:CHANGELOG.md`.
   Summarize every section newer than the current version for the user, above all the
   **Upgrade notes**, and ask whether to proceed.
4. Switch to it: `git -C "<projects folder>/vault-engine" checkout <new tag>`
   (a "detached HEAD" message is expected).
5. Run the new version's upgrade steps, in this order:
   ```
   python "<projects folder>/vault-engine/tools/graph.py" migrate --yes
   python "<projects folder>/vault-engine/tools/graph.py" setup --data "<projects folder>/vault" --yes
   python "<projects folder>/vault-engine/tools/graph.py" doctor
   ```
   `migrate` updates the data repo's settings and makes one commit there with only its
   own changes (it never pushes). `setup` is the same as in Step 6. On macOS/Linux it now also writes the environment
   variables into the shell startup file.
6. Go through the `WARN` lines `doctor` prints; each one names its fix. For example, if
   it says the vault CI runs the engine at `@main` or an older tag, run
   `python "<projects folder>/vault-engine/tools/graph.py" update`: it says "already up to
   date" and re-pins the CI. If `doctor` has no such line but
   `<projects folder>/vault/.github/workflows/vault.yml` still says `vault-engine@main`,
   change that to `vault-engine@<new tag>` by hand.
7. Apply the rest of the Upgrade notes you read in step 3. If `doctor` says `AGENTS.md`
   is behind the template, run `python "<projects folder>/vault-engine/tools/graph.py" update --all`
   after the user agrees (see "Updating" above, step 3). Commit what changed in the data repo, and push it if it has a backup
   (`git -C "<projects folder>/vault" push`).
8. Do the same on every other computer that uses this data repo. Engines before 0.3.0
   don't know the vault's data schema, so they never refuse to write to a vault that a
   newer engine has upgraded. Until every computer is on 0.3.0 or later, don't install a
   release whose Upgrade notes say it raises the data schema.

   If `doctor`'s `master`/`main` WARN (step 6) already ran on one computer, GitHub still
   has `main` as an ordinary branch, not the repository's default, and `master` still
   exists there — set `main` as the default branch once (GitHub: Settings > Branches, or
   `gh repo edit --default-branch main`) and delete `master` (`git push origin --delete
   master`), so pull requests and clones stop defaulting to it. On the next computer,
   `git branch -m master main` followed by a plain push would be rejected (the first
   computer already pushed `main`): pull it first, `git pull --rebase origin main`, then
   push, or just follow the exact command `doctor` prints there, which includes the pull
   when it can tell `main` already exists on the remote.
9. On another computer, `git pull` in the data repo, then `update --all`: it also merges
   the Codex/Claude user-level config from the vault's `config/` templates into the
   `~/.codex` and `~/.claude` that exist (it never creates them), backing up every file it
   changes and never removing the user's own entries; a second run changes nothing. No
   separate `user-config --install` is needed (that command stays available for the
   settings alone, and `user-config` alone compares without writing). `doctor` and
   `context` warn when it is needed and name `update --all`. The full sequence is in
   docs/commands.md, "Updating another computer". Supported files under `<data>/config/` (each is
   optional; the engine ships a default only for `codex/developer-instructions.md`):

   ```text
   config/
     codex/developer-instructions.md   block in developer_instructions of config.toml
     codex/orchestration-instructions.md  not merged; read by the Codex SessionStart hook
                                       while orchestration is active (VAULT_ORCH)
     codex/free-agent-instructions.md  same, but for a directly opened Codex session (no
                                       VAULT_CODEX_DEPTH); replaces the orchestration text there
     codex/default.rules               marked block in rules/default.rules
     codex/config.toml                 TOML keys/tables upserted into config.toml
     codex/config.windows.toml         same, applied only on Windows (.linux, .darwin too)
     claude/settings.json              deep-merged into settings.json
     workspace/AGENTS.md               block in {WORKSPACE}/AGENTS.md (parent of the data repo)
     workspace/CLAUDE.md               block in {WORKSPACE}/CLAUDE.md
   ```

   `codex/config.toml` is a fragment such as `sandbox_mode = "workspace-write"`,
   `[sandbox_workspace_write]`, `[projects.'{VAULT_DATA}'] trust_level = "trusted"`,
   `[tui] status_line = [...]`: each key is set to the fragment's value, nothing else in
   `config.toml` is deleted or reformatted, and an existing equivalent path key (other
   slash style, or other case on Windows) is reused instead of duplicated. Only strings,
   numbers, booleans and arrays of them are supported; anything else is reported as an
   error and nothing is written. Workspace files use `<!-- vault-engine:begin -->` /
   `<!-- vault-engine:end -->` markers; an existing file that already holds exactly the
   expanded content is reported as unmanaged drift; `--install` wraps it in the markers (with a backup) so later source changes replace the block. Placeholders: `{VAULT_DATA}`,
   `{VAULT_ENGINE}`, `{WORKSPACE}` (forward slashes) and `{VAULT_DATA_NATIVE}`,
   `{VAULT_ENGINE_NATIVE}`, `{WORKSPACE_NATIVE}` (OS separators, e.g. for Codex rules
   that must match both spellings); values are escaped for the target format.

---

## Optional — block expensive subagents, warn on context size (Claude Code)

Only if the user works in Claude Code. This installs the hooks and the status line listed below into Claude Code's
`settings.json`; under the `memory` profile only `reinforce-check`, `git-guard` and the status
line. Nothing is written until `--install` is passed.

```
python "<projects folder>/vault-engine/tools/graph.py" claude-hooks
```
prints what it would change (dry run). After the user agrees:
```
python "<projects folder>/vault-engine/tools/graph.py" claude-hooks --install
```
This backs up any existing `settings.json` first (`.bak-YYYYMMDD`) and merges in:
- a `PreToolUse` hook for the `Agent` tool, policy-based on the shared `models` config
  (`tools/model_config.py`). Allowed: `worker-low` / `worker-medium` / `worker-verify` / `worker-design` /
  `worker-design-verify` / `worker-viewer` / `worker-advisor` (a model override must equal the configured one: `sonnet` by
  default, `opus` for the design roles and the viewer, `fable` for the advisor) and the read-only built-in
  agents `Explore`, `Plan` and `claude-code-guide` (matched case-insensitively; they
  cannot edit files). `Explore` runs on `haiku`: when the call names no model the hook
  injects it (`updatedInput`); a different model is denied. `Plan` and
  `claude-code-guide` inherit the caller's model unless you configure one. Override
  under `vault.config.json` -> `models` -> `explore` / `plan` / `claude-code-guide` ->
  `model` (e.g. `{"models": {"explore": {"model": "sonnet"}}}`); `graph.py models`
  lists them read-only. Still denied: `fork`, `general-purpose`, `claude`, `default`
  and any other type (they inherit the expensive orchestrator model and can edit).
  See `python tools/graph.py models` below to change which model each role
  uses. Set `VAULT_AGENT_GUARD=off` in the environment to disable it without
  uninstalling it.
- a `UserPromptSubmit` hook (`context-warn.py`) that records the size of the
  session's first assistant call as a baseline, warns the model at baseline + 50K
  tokens (delegate to subagents, keep tool output short) and sends a second message at
  baseline + 80K. That one is information, not a stop signal: the model finishes the
  request, and compacting or opening a new session stays the user's choice. Both deltas can be
  set with `budgets.context` (`{"warn_delta": 50000, "handoff_delta": 80000}`) in
  `vault.config.json`; invalid values fall back to the defaults. `VAULT_CONTEXT_WARN`
  is an absolute override: a valid integer replaces baseline + warn_delta (the handoff
  level then sits that value + (handoff_delta - warn_delta)). It re-warns only after
  a further ~25K tokens of growth, but moving from warn to handoff always emits once.
  Each warning is also logged to `.graph/usage.log` (event `context_warn`). Nothing
  is printed under the threshold, and the hook never blocks the prompt.
- a `PostToolUse` hook (`delegation-warn.py`, matcher `*`) that
  counts implementation calls made directly by the orchestrator (not inside a subagent) for the
  current user message and, once that count exceeds 8, adds a short one-time warning
  suggesting the rest of the work be delegated to a worker. Implementation calls are
  `Edit`, `Write`, `MultiEdit`, `NotebookEdit` and `Bash` unless the command is read-only or
  verification (reads, greps, `git log`/`status`/`diff`, test runs, read-only `graph.py`
  subcommands). Everything else (`Read`, `Grep`, `Glob`, `WebFetch`, MCP tools, ...) is tallied
  as `read_calls` and never warns; `Agent`/`Task` are exempt. On Codex, `apply_patch` and
  other write tools count, plus shell tools whose command is not verification (same threshold).
  The counter resets on every new user message. It never blocks a tool call, only adds
  context for the model. `VAULT_DELEGATION_AB=1|on|true` turns on an A/B split: the session
  id deterministically picks arm `warn` or `silent`; the silent arm counts and logs the same
  event but never shows the reminder. Unset means arm `off`. `VAULT_LAB=<name>` adds a `lab`
  field with that value to every event (for lab runs). Events also carry `ab_arm`,
  `engine_version` and `cwd`.
  The same script is registered under `Stop` (Codex: `Stop` too) to flush the last
  prompt's `orchestrator_prompt` event to `.graph/usage.log`.
- a `SubagentStop` hook (`subagent-log.py`, Claude and Codex) that appends one
  `subagent_stop` event (agent type, agent id, length of the final message) to
  `.graph/usage.log`. Worker subagents return their report through a `SubagentHandback`
  tool call, so the hook counts that report's length (`last_message_kind: "handback"`;
  `last_message_source` stays payload | transcript | none). In Claude it also logs the
  worker turn caps (`tools/budgets.py`): for a role with a cap in `budgets.roles` of
  `vault.config.json` it counts `turns` (distinct `message.id` among the assistant records;
  one API reply is written as several records sharing an id, a record without id counts
  as one turn) and `tokens` (input + cache creation + cache read of the last assistant
  usage) from the transcript, logs `turns`, `max_turns`, `tokens` and `budget_hit`
  (`none` | `warn` | `block`), and prints only a `systemMessage` at 80% and at 100% of
  the turn cap. Tokens are measured only, never capped. Block is logged but not enforced at SubagentStop (the worker
  has already handed back); the mid-run gate is the PreToolUse hook `budget-guard.py`. Config shape:
  `"budgets": {"roles": {"worker-low": 20, "worker-medium": 60, "worker-verify": 25, "worker-design": 60, "worker-design-verify": 25, "worker-viewer": 12, "worker-advisor": 30}, "context": {"warn_delta": 50000, "handoff_delta": 80000}}`;
  missing or invalid values fall back per role to those numbers. The old shape
  (`budgets.classes` with `max_turns`/`max_tokens`, and `budgets.roles` mapping a role to a
  class name) is still read (role to class to `max_turns`, `max_tokens` ignored) and
  `doctor` warns with the new JSON to write instead. The
  per-computer `queue` block in `.graph/machine.json` (API machines only) holds the optional single dollar
  ceiling `budgets_usd` that `queue-runner` reads (absent: no dollar flag; the turn cap and the account spending limit are the brake) (see `docs/commands.md`). Roles without a cap get no budget fields. `stats` summarizes the
  per-role p50/p90 turns and tokens and the warn/hit counts under "subagent budgets".
  It never blocks and fails open.
- a `PreToolUse` hook (`git-guard.py`, matcher `Bash`; Codex: shell tools) that denies
  `git push` with a force flag anywhere in the command (`-f`, `--force`,
  `--force-with-lease`, `+refspec`) and `git commit`/`git push` with `--no-verify` or
  `commit -n`, also inside `&&`, `;`, `|` chains. For subagent calls (Claude: hook input has
  `agent_type`; Codex: a non-empty `agent_id` or `agent_type`, else the rollout's first record
  marks a spawned sub-agent) it also denies `git push`, `git merge`, `gh pr merge`, branch deletion
  and `git worktree remove`. Fails open; `VAULT_GIT_GUARD=off`
  disables it. Merging is the user's job: keep `gh pr merge` in the Claude
  `permissions.deny` list (`git merge` in `ask`) and `forbidden` / `prompt` in the Codex
  rules; `doctor` warns otherwise and `claude-hooks --fix-permissions --install` repairs
  the Claude side. The engine ships no such templates; they come from the data repo's
  `config/claude/settings.json` and `config/codex/default.rules`.
- a `PermissionRequest` hook (`permission-request.py`; Claude only, Codex has no such
  hook) so a background subagent, which cannot answer a prompt, gets a policy answer
  instead of a silent auto-deny. In a git worktree (the nearest `.git` is a file, or
  `git rev-parse` shows a different common dir) a call matching an allow rule is
  allowed. Rules are the union of `permissions.allow` (user `settings.json`, plus
  `.claude/settings.json` / `settings.local.json` under the cwd, the worktree root and
  the main checkout) and the optional `permissions.worktree_allow` list in the data
  repo's `vault.config.json` (same syntax; extends the policy without touching
  settings). Any other request from a subagent (`agent_type` set), or any request from
  a subagent outside a worktree, is denied with a message telling it to report a
  blocker. A main-session request that does not qualify gets no decision, so you are
  prompted as usual (in short: inside a worktree an unmatched subagent request is denied
  and logged `permission_deny`, an unmatched main-session request is logged
  `permission_prompt`). Events in `.graph/usage.log`: `permission_allow` (with `rule`),
  `permission_deny`, `permission_prompt` (no decision), each with `tool`, `summary`
  (first 120 chars, secrets masked), `agent_type` and `worktree`; check that it fired
  with `grep permission_ .graph/usage.log`. Supported rules: `Tool`, `Bash(exact)`,
  `Bash(prefix:*)`, `Bash(a * b)`, `Read/Edit/Write/Glob/Grep(glob)`,
  `WebFetch(domain:host)`, `mcp__server[__tool]`; every `&&`/`||`/`;`/`|`/`&`/newline part of a
  shell command must match (redirects such as `2>&1` do not split) and commands with
  `$(`, `${`, `<(`, `>(` or backticks never match. Fails open (silent exit 0);
  `VAULT_PERMISSION_HOOK=off` disables it.
- a `PreToolUse` hook (`read-guard.py`, matcher `Read|Grep|Glob|Bash`; Claude only, Codex
  has no read-blocking mechanism and no counterpart) that gives the orchestrator a read
  budget per user message: the first 3 file-reading calls pass (the `Read`, `Grep` and
  `Glob` tools, and `Bash` commands that only browse files such as `cat`, `sed`, `head`,
  `tail`, `grep`, `rg`, `find`, `ls`, `Get-Content`, `Select-String`), the 4th and later
  are denied with a reason telling it to bundle the remaining reads into one `worker-low`
  (or read-only `Explore`) subagent. Verification (`git`, `gh`, `pytest`, `graph.py ...`)
  and writes never count, and calls from inside a subagent (stdin `agent_id`) are never
  counted or denied. `VAULT_READ_BUDGET=<n>` changes the budget, `VAULT_READ_GUARD=off`
  disables the hook. The count lives per session and `prompt_id` in
  the system temp dir (like `delegation-warn.py`); a new user message resets it. Every error path is a silent
  exit 0. The Bash classifier is shared with `delegation-warn.py` (`tools/shell_classify.py`).
- a `PreToolUse` hook (`budget-guard.py`, matcher `*`; Claude only, Codex workers are
  capped by the `codex-worker` wrapper) that gates worker subagents mid-run. It acts only
  when the stdin payload has an `agent_id` (a tool call inside a subagent; the main session
  is never touched) and its `agent_type` has a turn cap (`budgets.roles`). It never
  denies `SubagentHandback`. The subagent transcript is `agent_transcript_path` if present,
  else `transcript_path` when it already lies under `subagents/`, else
  `<transcript_path without extension>/subagents/agent-<agent_id>.jsonl`; turns and tokens
  use the same `budgets.transcript_usage` rule as `subagent-log.py`. At >=80% of the role's
  turn cap it allows the call once per agent with an `additionalContext`
  warning (marker file `<data>/.graph/budget-warn/<agent_id>`, ignored by git via the
  template `.gitignore`; without a data dir it warns on every call). At >=100% it denies
  the call (`permissionDecision: deny`) on every call, with a reason telling the worker to
  deliver a short `blocked` report through `SubagentHandback` (BLOCKED, what is done, what
  remains, where the WIP is), and appends one `budget_block` event per agent (`agent_type`,
  `agent_id`, `max_turns`, `turns`, `tokens`, `tool_name`; marker
  `<agent_id>.block`) to `.graph/usage.log`. Fails open: bad stdin, a missing transcript or a
  failed import print nothing and exit 0.
- a `Stop` hook (`reinforce-check.py`) that, when the turn just ended ran `git commit`,
  `git push` or `gh pr create` and a `context` call in the session printed a task id
  that has no `reinforce --task <id>` yet, blocks the stop once per id and asks the
  agent to run `reinforce` (naming the notes that helped) and mention it in its final
  report. It never blocks twice for the same id, skips subagents, fails open, and logs
  one `reinforce_check` line per decision to `.graph/usage.log`. When the task was
  reinforced but without `--outcome ok|partial|fail`, it only prints a one-time
  non-blocking reminder (a `systemMessage`) per id; it never blocks for that.
- a `statusLine` command (`statusline.py`) that shows the model and effort, the current
  folder with its git branch, a vault segment (`vault ✓ <task id>` once `graph.py
  context` was run in the session, detected from the main transcript, and `vault ✗`
  otherwise), context usage, and session cost, e.g. `Opus 5.5·med │
  vault-engine (main) │ vault ✓ 39252e │ ctx 44K/200K 22% │ $1.42` (segments with missing data are
  omitted; effort comes from Claude Code's input if available, otherwise from
  `settings.json`'s `modelSettings.<model>.effortLevel` or `effortLevel`) --
  **only if `settings.json` has no `statusLine` configured yet**; an existing one is
  left untouched (the installer prints a note when this happens).

None of these touch any other hook or setting already there. `doctor` warns if one of the
hooks the installed profile needs is not installed (under `memory`, only the three above;
the orchestration hooks are not expected there).

Codex counterpart (`python tools/graph.py codex-hooks --install`, also done by `update --all`):
the Codex `PreToolUse` `agent-guard` denies spawning a subagent unless `agent_type` is
`worker-low` or `worker-medium` (Codex's built-in `default` agent is denied explicitly; there
are no read-only Explore/Plan/haiku roles in Codex), and a `model` / `reasoning_effort` override must equal the
installed profile in `~/.codex/agents/worker-*.toml` (`CODEX_HOME` aware; a missing or invalid
file or key falls back to the shipped `tools/codex-agents/` value). The shipped profiles use `gpt-6.1-sol`
with reasoning `low` (worker-low) and `medium` (worker-medium). `models` does not manage
Codex workers; edit those TOMLs instead (edited copies are kept on update). `VAULT_AGENT_GUARD=off`
disables this guard too.

Note: a `disallowedTools` entry with a specifier (e.g. `Bash(git push *)`) removes the whole
tool from a subagent, so `worker-low` / `worker-medium` do not use it; the push/merge bans for
workers are enforced by `git-guard.py` instead.

### worker-verify (Claude Code)

`tools/claude-agents/worker-verify.md` is a Sonnet (medium effort) verifier with a clean
context. Tools: `Read`, `Grep`, `Glob`, `Bash`; `maxTurns` 38 (turn cap 25 x 1.5); it never edits files,
commits or runs git write commands. The orchestrator starts it with the `Agent` tool
(`subagent_type: worker-verify`) after a writing worker reports, and gives it the task
file path, the `git diff --stat` output, the path of a diff file (the branch only when no diff
file exists) and the acceptance-command output file. With a diff file it does not run
`git diff`, `git log` or `git show`. It answers
`PASS` or `FAIL` on the first line, then one `- ok:` / `- fail:` bullet per checklist item
(acceptance green, no excluded file touched, scope complete, tests cover the change,
the worker's evidence is real). For the mechanical part it can run
`python tools/graph.py verify --task <id|path> --diff <file> --acceptance-output <file>`
(see `docs/commands.md`). A `FAIL` list goes to a new writing worker; after two rounds
the task is `blocked`. Its model is configured like the other workers (`models
--worker-verify <model>` / `--worker-verify-effort <level>`).

### worker-design and worker-design-verify (Claude Code)

Two Opus roles for UI / visual design work (layout, styling, page or component
appearance). Software design (architecture, specs, ADRs) stays with `worker-medium`.
The orchestrator routes to them automatically when the task is UI/visual and states
the choice in its report.

- `tools/claude-agents/worker-design.md` writes: Opus, high effort, the `worker-medium`
  tools and rules plus design rules; `maxTurns` 90 (turn cap 60 x 1.5). It runs the task's
  `## Screenshots` command before reporting and lists the PNG paths.
- `tools/claude-agents/worker-design-verify.md` verifies: Opus, medium effort, the
  `worker-verify` tools (read-only plus the acceptance command); `maxTurns` 38 (turn cap
  25 x 1.5). Input: task file, diff, acceptance output and the screenshot folder. It
  answers in the `worker-verify` format and reads every PNG; a missing screenshot
  command or PNG is `FAIL` (missing input).

Their models are set with `models --worker-design <model>` / `--worker-design-effort <level>`
and `--worker-design-verify <model>` / `--worker-design-verify-effort <level>`. Both roles
are Claude-only: Codex has no counterpart yet (a `worker-design` Codex profile waits on the
visual-output experiment), so the Codex guard still allows only `worker-low` and `worker-medium`.

### worker-viewer (Claude Code)

`tools/claude-agents/worker-viewer.md` is a blind, read-only first-impression viewer for
short video clips: Opus, medium effort, tools `Read` and `Glob` only, `maxTurns` 18 (turn
cap 12 x 1.5). It gets a folder of frames (one per second, `t0007.png` = second 7) and
optionally an audio file (it cannot hear it, so audio is not evaluated: frames only), and answers four free-form sections (what happened, what I felt,
what I expected next, distraction) plus an `Audio:` line. It never returns PASS/FAIL, has
no spec, diff or checklist, and is picked only when the orchestrator is told to (never on its
own). Build its input with `py -3 tools/viewer_input.py --clip <file> [--lang tr|en]
[--mode frames|video] [--forbid TOKEN ...]`: in the default `frames` mode it extracts the frames
(and `audio.wav` when there is an audio stream) with ffmpeg under a neutral path outside any git
work tree (no copy of the clip) and prints a fixed prompt that is identical for every clip (a
`--brief` is accepted and discarded so the viewer is never primed). The answer language defaults
to Turkish (`--lang en` for English); the four headings and the `Audio:` line stay fixed. Set its
model with `models --worker-viewer <model>` / `--worker-viewer-effort <level>`. As a subagent it
is Claude-only: the Codex guard does not allow it. The sound-aware viewer is the Codex one below.

### worker-advisor (Claude Code)

`tools/claude-agents/worker-advisor.md` is an independent advisor with a clean context (default model
`fable`, effort `medium`, turn cap 30) for strategy, direction and review questions that the orchestrator
delegates explicitly. It challenges the brief, and may write deliverables only into the output folder named in
its brief (tools: `Read`, `Grep`, `Glob`, `Write`, `WebFetch`, `WebSearch`; no `Edit`, no `Bash`). Change its model with
`models --worker-advisor <model>` / `--worker-advisor-effort <level>`. Claude-only: the Codex guard does not allow it.

### Codex viewer (`codex_worker.py viewer`)

`py -3 "$VAULT_ENGINE/tools/codex_worker.py" viewer --clip <file> [--lang tr|en] [--out-root DIR]
[--forbid TOKEN ...]` shows one clip, with sound, to `gpt-6.3-astra` (medium) through `codex exec`
and prints its four answers and the token usage. `viewer_input.py --mode video` copies only the
clip (no frames, no audio file) to a neutral folder; the clip goes in with `-i` after the prompt
(`-i` takes several values and would swallow a later prompt), stdin closed, read-only sandbox. The
profile is `tools/codex-agents/worker-viewer.toml`, with model and effort taken from the installed
`<CODEX_HOME>/agents/worker-viewer.toml` when set (`model_config.WORKER_ROLES` is unchanged;
`codex-hooks --install` copies the file to `~/.codex/agents` like the other `worker-*.toml`, but the
Codex agent-guard only allows the configured worker roles, so spawning it as a subagent is denied).
Needs codex-cli >= 0.177.0 (0.167.0 rejects the model and drops the audio): older versions fail
with a clear error and no call is made. Isolation flags: `--ignore-user-config --ignore-rules
--ephemeral` and `--disable` for hooks, shell_tool, unified_exec, multi_agent, goals,
image_generation, plugins, memories, tool_suggest and sleep_tool. Measured with codex-cli 0.177.3:
no `hook:` output, the trivial run costs about 13.6k input tokens (about 100k with the user config)
and the video tool (`video_understanding`, an app connector, so `apps` stays enabled) is still
listed. Not removed by any flag found: the `exec` code-mode tool, `apply_patch`, web and the
sub-agent tools; the profile rules and the read-only sandbox are the remaining guard. The answer is
checked (first line not PASS/FAIL, the four headings, last line `Audio: ...`); any failure prints
the reason and exits non-zero (3 codex/version/timeout, 4 invalid output). It never retries and
never switches model. Cost grows with clip length (8 s: about 226k input tokens); re-check the
isolation flags after every codex update.

### codex-worker skill (Claude Code)

`tools/claude-skills/codex-worker/SKILL.md` is a Claude Code skill (loaded on `/codex-worker <task>` or "have Codex do it")
that tells the orchestrator how to run one task through Codex. There is no relay subagent: the orchestrator opens the
worktree and branch itself and runs `python tools/graph.py codex-worker --task <path> --worktree <path> --commit`
(see `docs/commands.md`) directly in the background (Bash `run_in_background`), reads the report, then runs
`worker-verify` on the diff. The full procedure is in the `orchestration-details` standard note. `update --all` (or `setup`)
copies the skill to `~/.claude/skills/codex-worker/` (or under `$CLAUDE_CONFIG_DIR`) and removes the obsolete relay agent file
from `agents/`; `doctor` reports a missing or outdated skill. Codex runs with `-s workspace-write` (never
`danger-full-access`). Smoke test on
codex-cli 0.167.0 (Windows, trivial prompt, input tokens): `--ignore-user-config` 18040
(but the sandbox then cannot write files), `-c developer_instructions=""` 20352 (the old default, measured before the profile text was passed instead of the empty string),
no trim 42862. Codex cannot commit in a linked worktree (its repository metadata folder is outside the writable
root), so the wrapper's `--commit` makes the WIP commit after the run. The wrapper takes model and effort from the installed
`<CODEX_HOME>/agents/<profile>.toml` (per key; else from the shipped file) and the worker rules always from the shipped
`tools/codex-agents/<profile>.toml` (`--profile worker-low|worker-medium`, default `worker-medium`); `--model` / `--effort` override
the profile, and the shipped profile's `developer_instructions` are passed with `-c developer_instructions=<TOML string>` on every run
(replacing the vault rules that `~/.codex/config.toml` would inject). The wrapper's own prompt keeps only run-specific lines
(worktree, branch, commit rule, acceptance command, STATUS block), and the profile text says those wrapper rules win. Each run
appends one `codex_exec` event (token totals, turns, exit code, `profile`, `agent_type: codex-worker`) to `usage.log`, so Codex usage
survives the handback. The verifier stays `worker-verify`.

### Peer skills (`codex` for Claude Code, `claude` for Codex)

`tools/claude-skills/codex/SKILL.md` and `tools/codex-skills/claude/SKILL.md` let either agent work with the other as a peer
in four styles (partner, debate, independent eye, free run); they are not for code tasks with an acceptance command, which go
through `codex-worker`. `update --all` (or `setup`) copies `codex` to `~/.claude/skills/codex/`; if a skill of that name that
was never shipped is already there (your own, or edited), it is copied to `SKILL.md.bak` before it is overwritten.
`codex-hooks --install` (and `update --all`) copies `claude` to `<CODEX_HOME>/skills/claude/`, next to the worker profiles:
an edited copy is kept, `doctor` reports a missing or outdated one, and the memory profile does not install it.

Which model each role (orchestrator, worker-low, worker-medium, worker-verify, worker-design,
worker-design-verify, worker-viewer, worker-advisor) uses is one config, not eight: `python tools/graph.py models` shows it (plus whether `settings.json` and
`~/.claude/agents/worker-*.md` already match it); `--orchestrator <model> --effort
<level>`, `--worker-low <model>` / `--worker-low-effort <level>`, `--worker-medium
<model>` / `--worker-medium-effort <level>`, `--worker-verify <model>` /
`--worker-verify-effort <level>`, `--worker-design <model>` / `--worker-design-effort
<level>`, `--worker-design-verify <model>` / `--worker-design-verify-effort <level>`, `--worker-viewer <model>` / `--worker-viewer-effort <level>`, `--worker-advisor <model>` / `--worker-advisor-effort <level>` change it, shared across every computer
using the vault by default (`<data repo>/vault.config.json`) or `--this-computer` for
just this one (`<data repo>/.graph/machine.json`); `--apply` (backing up each file
first) writes the result into `settings.json`'s `model`/`effortLevel` fields and the
worker files' `model:`/`effort:`/`maxTurns:` frontmatter (`maxTurns` is 1.5 x the
role's turn cap from `budgets.roles`, rounded up, so the budget hooks run before Claude Code stops the subagent silently at `maxTurns`; see the `subagent-log` hook), so the agent-guard hook above, the
worker agents, and Claude Code's own model picker all agree. Each worker uses its
configured model, and a model override on a spawn must match it. `doctor` warns if `settings.json` or the worker files drift from this
config (skipped silently if `settings.json` doesn't exist yet).

---

## Troubleshooting

- **`python` / `python3` not found**: the user needs to install Python (step 0) and
  possibly restart their terminal.
- **Windows: env vars don't seem set after `setup`**: `setx` only applies to *new*
  terminals — close and reopen, or restart the coding agent. Until then, engine commands
  that need the data repo use the `VAULT_DATA` saved for the user (and print a note), and
  you can read both saved values with the `reg query` line from the table at the top of
  this guide. In PowerShell, `$VAULT_ENGINE` is always empty: use `$env:VAULT_ENGINE`.
- **`onboard` says "not an interactive terminal"** (or `update`/`migrate` say to rerun
  with `--yes`): the command had no terminal to ask in — normal for an agent, also when
  its input is `NUL` or `/dev/null`. Nothing was written. Use `onboard --questions` /
  `--answers` (Step 7), or ask the user, then rerun `update`/`migrate` with `--yes`.
- **`onboard --answers` says "already filled, skipped"**: the profile notes were filled
  before (by hand or an earlier run) and were kept. Rerun with `--force` to replace them.
- **Codex on Windows can't run commands**: Codex's sandbox may need
  `sandbox_mode = "danger-full-access"` in `~/.codex/config.toml` to execute the
  commands in this guide. Explain the trade-off plainly — this gives Codex
  unrestricted access to run commands on the machine — and only change it if the user
  agrees; otherwise offer to run the commands yourself if you're not Codex, or ask the
  user to run them manually.
- **Ollama not running / unreachable**: not a problem. If `ollama` is on PATH and the URL is local, the engine starts `ollama serve` itself on the next `context` (detached, one stderr line, waits up to 15 s); `VAULT_OLLAMA_AUTOSTART=0` turns that off, and `doctor` reports the setting. Otherwise: `doctor` will warn, but the
  engine falls back to keyword-only search; tell the user it's optional and they can
  start Ollama (or install it) anytime later.
- **`doctor` warns "N chunk(s) could not be embedded"**: Ollama refused part of that
  note (HTTP 400) even after the chunk was split down to about 50 characters and retried
  once with control characters removed. The note is still found by keyword and no text was
  cut; only the refused piece has no vector. The note id and chunk number are in
  `.graph/usage.log` (`embed_skipped` events), never the text. Usually the text holds odd
  characters; fix them in the note and run `index`.
- **`git pull` says you are not on a branch**: stable installs are checked out at a
  release tag (detached HEAD) on purpose; use `update` instead of `git pull` (on 0.1.0
  or 0.2.0, see "Updating from 0.1.0 or 0.2.0").
- **`doctor` warns that the engine is on the dev channel**: a clone that skipped the
  release-tag checkout. Run the command in the warning (`update --to <latest tag> --yes`)
  to move to the latest release; on the engine developer's own computer run
  `python "<projects folder>/vault-engine/tools/graph.py" machine --engine-developer on`
  instead. Existing installs are never switched automatically.
- **`invalid choice: 'update'` (or `'migrate'`)**: the engine is 0.1.0 or 0.2.0, which
  have neither command. Follow "Updating from 0.1.0 or 0.2.0" above.
