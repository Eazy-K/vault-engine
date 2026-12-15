# vault-engine

A second brain for AI coding agents ([Claude Code](https://claude.com/claude-code) and [Codex](https://openai.com/codex)). Your notes form a weighted graph, and the agent loads only the notes that matter for the task at hand.

The engine is public and contains no personal data. Your notes live in a separate **data repository** that you own.

*[Türkçe için README.tr.md](README.tr.md)*

## Try it in 5 minutes (memory only)

Want only the memory, without worker agents? Needs Python 3.11+ and git.

1. Clone the repo: `git clone https://github.com/Eazy-K/vault-engine vault-engine`
2. Create a data folder with sample notes: `python vault-engine/tools/graph.py init <data-folder> --profile memory --demo --yes`
3. Wire it to your agent: `python vault-engine/tools/graph.py setup --data <data-folder> --yes`

Then open your agent in a project folder and ask it something, or run a sample query yourself, for example `python vault-engine/tools/graph.py context "jobs run twice after a worker crash"` (with `VAULT_DATA` set to the data folder). Sample queries: [examples/README.md](examples/README.md).

The data folder must not be inside another git repo. The memory profile installs no worker agents and no orchestration rules, only the reinforce-check and git-guard hooks. For the full install, see below and [docs/agent-setup.md](docs/agent-setup.md).

## Full install (quick start)

You need an AI coding agent installed and logged in. Paste this to it:

> Install vault-engine for me: read docs/agent-setup.md in https://github.com/Eazy-K/vault-engine and follow it step by step, asking me before each change.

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

Codex orchestrator parity (`tools/codex-hooks/`, `tools/codex-agents/`, `tools/codex_hooks.py` and the parity list) is frozen since 2026-11-08: kept and installable, no further maintenance. Codex runs as a worker under the Claude orchestrator (ADR 0014 in the user's vault).
