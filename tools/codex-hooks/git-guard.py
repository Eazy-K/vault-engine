#!/usr/bin/env python3
"""PreToolUse guard for Codex shell calls: denies a force `git push` and any
`--no-verify` / `git commit -n` bypass. Same rules as the Claude hook; the logic
lives in tools/claude-hooks/git-guard.py (`decide`) and is loaded from there.

A sub-agent also may not push, merge, `gh pr merge`, delete a branch or remove a worktree
(same ban as Claude, same folder scope: only in a folder the engine recognises). A call
comes from a sub-agent when the payload has a non-empty `agent_id` or `agent_type` (measured
on Codex CLI 0.177.3: a sub-agent's payload has both, the main session's neither; role names
are never matched). When both keys are absent the rollout's first record (`transcript_path`,
session_meta with a subagent source or parent_thread_id) decides; an unreadable rollout means
the main session. Force push and `--no-verify` are blocked everywhere.

Fails open (no output, exit 0) on any error; `VAULT_GIT_GUARD=off` disables it.
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path

SHELL_TOOLS = ("Bash", "shell", "shell_command", "local_shell", "exec_command")
SHARED = Path(__file__).resolve().parent.parent / "claude-hooks" / "git-guard.py"


def _shared():
    spec = importlib.util.spec_from_file_location("vault_git_guard", SHARED)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _field(payload: dict, key: str) -> str | None:
    value = payload.get(key)
    return value if isinstance(value, str) and value.strip() else None


def subagent_label(payload: dict) -> str | None:
    """A label for the sub-agent making this call, or None for the main session."""
    agent_id, agent_type = _field(payload, "agent_id"), _field(payload, "agent_type")
    if agent_id or agent_type:
        return agent_type or "sub-agent"
    if "agent_id" in payload or "agent_type" in payload:
        return None  # keys present but empty: the main session
    try:  # neither key: the rollout's first record (logic shared with context-warn.py)
        warn = _load(Path(__file__).resolve().parent / "context-warn.py", "vault_context_warn")
        return "sub-agent" if warn._is_subagent_rollout(payload.get("transcript_path")) else None
    except Exception:
        return None


def ban_applies(payload: dict) -> bool:
    """The ban is an orchestration rule: it follows the folder scope. Any problem keeps it."""
    try:
        gate = _load(Path(__file__).resolve().parent.parent / "orch_gate.py", "orch_gate")
        return bool(gate.in_scope(gate.codex_start(payload), gate.data_dir()))
    except Exception:
        return True


def main() -> None:
    try:
        if os.environ.get("VAULT_GIT_GUARD") == "off":
            return
        shared = _shared()
        payload = json.load(sys.stdin)
        command = shared.command_of(payload, SHELL_TOOLS)
        agent = subagent_label(payload) if command else None
        subagent = bool(agent)  # measured before the folder scope may clear `agent`
        if agent and not ban_applies(payload):
            agent = None  # outside the engine's folders only force push / --no-verify stay blocked
        reason = shared.decide(command, agent) if command else None
        if reason:
            print(shared.deny_json(reason))
            extra: dict = {}
            try:  # the deny is already printed; a failed mode lookup must not lose the record
                extra["codex_mode"] = _load(Path(__file__).resolve().parent.parent / "orch_gate.py",
                                            "orch_gate").codex_mode()
            except Exception:
                pass
            shared.log_block("git_block", payload, agent="codex", reason=reason[:200],
                             subagent=subagent, **extra)
    except Exception:
        return


if __name__ == "__main__":
    main()
