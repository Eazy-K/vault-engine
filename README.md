# vault-engine

A second brain for AI coding agents ([Claude Code](https://claude.com/claude-code) and [Codex](https://openai.com/codex)). Your notes form a weighted graph, and the agent loads only the notes that matter for the task at hand.

The engine is public and contains no personal data. Your notes live in a separate **data repository** that you own.

*[Türkçe için README.tr.md](README.tr.md)*

## Try it in 5 minutes (memory only)

Want only the memory, without worker agents? Needs Python 3.10+ (3.11+ only for the Codex `config.toml` settings) and git. The data folder must not be inside another git repo.

```
git clone https://github.com/Eazy-K/vault-engine vault-engine
python vault-engine/tools/graph.py init <data-folder> --demo --yes
```

Your first result needs nothing else. Point `VAULT_DATA` at the data folder for this terminal only (bash: `export VAULT_DATA=<data-folder>`, PowerShell: `$env:VAULT_DATA = "<data-folder>"`) and run a sample query:

```
python vault-engine/tools/graph.py context "jobs run twice after a worker crash"
```

So far everything stays in `<data-folder>` (its own git repo, with a commit guard hook set through that repo's `core.hooksPath`). More sample queries: [examples/README.md](examples/README.md).

To let your agent use the notes in every project, connect it:

```
python vault-engine/tools/graph.py setup --data <data-folder> --yes
python vault-engine/tools/graph.py claude-hooks --install
```

What these change outside the data folder, so you know what is on your machine afterwards:

- `setup` saves two user environment variables, `VAULT_ENGINE` and `VAULT_DATA` (Windows: `setx`; macOS/Linux: a marked `# >>> vault-engine >>>` block in your shell startup file). Open a new terminal afterwards. Undo: delete the two variables (Windows: `reg delete HKCU\Environment /v VAULT_DATA /f`, same for `VAULT_ENGINE`) or delete that block. `--no-env` skips this step.
- `setup` writes a one-line `CLAUDE.md` (`@<data-folder>/AGENTS.md`) into the folder that holds your clone, so agents started in sibling project folders find the notes. It skips that folder if it is itself a git repo or already has a `CLAUDE.md`. Undo: delete the file.
- `claude-hooks --install` is optional. It adds three entries to `settings.json` in your Claude Code config folder (`~/.claude`): a reminder to run `reinforce` at the end of a task, a guard against force push and `--no-verify`, and a status line. Without it the memory loop still works. Undo: remove those entries from the file.
- `codex-hooks --install` is only for Codex users and is optional. It adds one SessionStart entry to `hooks.json` in your Codex config folder (`~/.codex`) that tells Codex to read your notes first; approve it once with `/hooks` inside Codex. Undo: remove that entry.
- No worker agents, skills or orchestration rules are installed and no other file in your home folder is changed.

The onboarding questions (`graph.py onboard`) are optional for the demo; `doctor` only reminds you that the profile is not filled yet. For the full install, see below and [docs/agent-setup.md](docs/agent-setup.md).

## Full install (quick start)

You need an AI coding agent installed and logged in. Paste this to it:

> Install vault-engine for me: read docs/agent-setup.md in https://github.com/Eazy-K/vault-engine and follow it step by step, asking me before each change.

Memory is the default. The orchestration layer (worker agents, delegation rules, hooks) is an optional second step: the agent asks you, and adds `--profile full` to `init` if you say yes. If you use Codex, it also runs `codex-hooks --install`, and you approve that hook once with `/hooks` inside Codex. You can also turn it on later with `python vault-engine/tools/graph.py init <data-folder> --profile full --yes`, then `update --all --apply-agents` (installs the worker agents and hooks and replaces `AGENTS.md`).

The agent checks what is on your computer and asks before installing anything or creating any account. It creates two folders (the engine and your notes), can set up a *private* GitHub backup of your notes, and asks a few short questions about how you like to work: language, level of detail, and when it should double-check with you. It explains each step first. You only answer yes or no.

## How daily use works

You normally type nothing. When you start a task, the agent:

1. pulls the latest notes from your data repo,
2. loads the notes that fit the task (it follows links between notes and learns which links help),
3. does the work and writes down what it learned,
4. marks the notes that were useful, so they rank higher next time,
5. commits and pushes the notes.

Unused links fade slowly, so the graph keeps up with how you work. Your notes are checked before every commit so that secrets and personal data do not leak.

## Updating, and another computer

When a new version exists, the agent tells you once. You approve, and it runs the update, which also migrates your notes, refreshes the agent setup and checks the result. On a second computer, pull your data repo and run the same update there:

```
python <engine>/tools/graph.py update --all
```

On Codex, approve changed hooks again with `/hooks` after an update.

Never update the engine by hand with `git pull`. Details: [Versions and updates](docs/commands.md#versions-and-updates).

## More

- [All commands](docs/commands.md): setup, projects, feedback, CI, versions, troubleshooting.
- [Agent setup guide](docs/agent-setup.md): the steps your agent follows.
- [Contributing](docs/commands.md#contributing-to-the-engine): enable the leak check, add tests.
- [Changelog](CHANGELOG.md).
- License: MIT, see LICENSE.

Codex orchestrator parity (`tools/codex-hooks/`, `tools/codex-agents/`, `tools/codex_hooks.py` and the parity list) is kept and installable and follows the same gate as the Claude hooks (`tools/orch_gate.py`: install profile, `VAULT_ORCH` and the folder scope in `docs/commands.md`, "Which folders get the orchestration layer"); no new Codex-only features since 2026-11-08. Codex runs as a worker under the Claude orchestrator (ADR 0014 in the user's vault).
