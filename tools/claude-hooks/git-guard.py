#!/usr/bin/env python3
"""PreToolUse hook for the `Bash` tool: denies a force `git push` and any
`--no-verify` / `git commit -n` bypass of git hooks, wherever the flag sits in
the command (permission prefix rules only match flags placed right after
`git push`). Compound commands (`&&`, `||`, `;`, `|`, newlines, `bash -c "..."`)
are split and every `git` segment is checked.

Denied: `git push` with -f, --force, --force-with-lease[=...], --force-if-includes,
a short-flag cluster holding f (-fu), or a `+refspec`; `git push`/`git commit`
with --no-verify; `git commit` with -n (also inside a cluster such as -an).
Values of -m/-F/-C/-c/... are skipped, so a message text never trips it.

When the hook input carries a non-empty `agent_type` (the call comes from a
subagent), it also denies any `git push`, `git merge`, `gh pr merge`, `git branch`
with -d/-D/--delete and `git worktree remove`; the orchestrator does those.
That ban is an orchestration rule: it applies only when the session started in a
folder the engine recognises (orch_gate.in_scope); the force-push and --no-verify
blocks apply in every folder.

Same JSON contract as agent-guard.py: deny = hookSpecificOutput JSON on stdout,
exit 0. Fails open on any error; `VAULT_GIT_GUARD=off` disables it. The Codex
counterpart (tools/codex-hooks/git-guard.py) reuses `decide()` from this file.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import sys
import socket
from datetime import datetime

OPERATORS = set(";&|()")
WRAPPERS = {"sudo", "env", "command", "exec", "nohup", "time", "nice"}
GIT_VALUE_OPTS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path"}
COMMIT_VALUE_OPTS = {"-m", "-F", "-C", "-c", "-t", "--message", "--file", "--author",
                     "--date", "--template", "--reuse-message", "--reedit-message",
                     "--cleanup", "--fixup", "--squash"}
VALUE_LETTERS = set("mFCct")  # in a short cluster these swallow the rest as their value
FORCE_LONG = ("--force", "--force-with-lease", "--force-if-includes")
HINT = " Ask the user to run it themselves if it is really needed."


def _split(command: str) -> list[list[str]]:
    """Segments (token lists) of a shell command, split on control operators."""
    lex = shlex.shlex(command.replace("\r", "\n").replace("\n", " ; "), posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    lex.commenters = ""
    segments: list[list[str]] = [[]]
    for tok in lex:
        if tok and set(tok) <= OPERATORS:
            segments.append([])
        else:
            segments[-1].append(tok)
    return [s for s in segments if s]


def _basename(tok: str) -> str:
    return tok.replace("\\", "/").rsplit("/", 1)[-1].lower()


def _git_args(tokens: list[str]) -> tuple[str, list[str]] | None:
    """(subcommand, args) if the segment runs git, else None."""
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", tok) or _basename(tok) in WRAPPERS \
                or (tok.startswith("-") and i and _basename(tokens[i - 1]) in WRAPPERS):
            i += 1
            continue
        break
    if i >= len(tokens) or _basename(tokens[i]) not in ("git", "git.exe"):
        return None
    i += 1
    while i < len(tokens) and tokens[i].startswith("-"):
        i += 2 if tokens[i] in GIT_VALUE_OPTS else 1
    if i >= len(tokens):
        return None
    return tokens[i], tokens[i + 1:]


def _gh_args(tokens: list[str]) -> list[str] | None:
    """Args after `gh` if the segment runs the GitHub CLI, else None."""
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", tok) or _basename(tok) in WRAPPERS \
                or (tok.startswith("-") and i and _basename(tokens[i - 1]) in WRAPPERS):
            i += 1
            continue
        break
    if i >= len(tokens) or _basename(tokens[i]) not in ("gh", "gh.exe"):
        return None
    return tokens[i + 1:]


def _subagent_reason(tokens: list[str], agent_type: str) -> str | None:
    """Deny reason when a subagent's segment pushes, merges or deletes branches."""
    reason = (f"git-guard: subagent '{agent_type}' may not push, merge or delete "
              "branches; the orchestrator does that.")
    gh = _gh_args(tokens)
    if gh is not None:
        words = [a for a in gh if not a.startswith("-")]
        return reason if words[:2] == ["pr", "merge"] else None
    found = _git_args(tokens)
    if found is None:
        return None
    sub, args = found
    if sub in ("push", "merge"):
        return reason
    if sub == "branch":
        for arg in args:
            if arg == "--delete" or (re.fullmatch(r"-[A-Za-z]+", arg) and set("dD") & set(arg[1:])):
                return reason
    if sub == "worktree":
        words = [a for a in args if not a.startswith("-")]
        if words[:1] == ["remove"]:
            return reason
    return None


def _check_segment(tokens: list[str], agent_type: str | None = None) -> str | None:
    for tok in tokens[1:]:  # bash -c "git push -f", sh -lc '...'
        if " " in tok and ("git" in tok or "gh" in tok):
            reason = decide(tok, agent_type)
            if reason:
                return reason
    if agent_type:
        reason = _subagent_reason(tokens, agent_type)
        if reason:
            return reason
    found = _git_args(tokens)
    if found is None:
        return None
    sub, args = found
    if sub not in ("push", "commit"):
        return None
    skip = False
    for arg in args:
        if skip:
            skip = False
            continue
        if arg == "--no-verify":
            return f"git-guard: `git {sub} --no-verify` skips the git hooks.{HINT}"
        if sub == "commit":
            if arg in COMMIT_VALUE_OPTS:
                skip = True
            elif re.fullmatch(r"-[A-Za-z]+", arg):
                for pos, letter in enumerate(arg[1:], 1):
                    if letter == "n":
                        return f"git-guard: `git commit -n` skips the git hooks.{HINT}"
                    if letter in VALUE_LETTERS:
                        skip = pos == len(arg) - 1  # value is the next token
                        break
            continue
        # push
        if arg in ("--repo", "-o", "--push-option", "--receive-pack", "--exec"):
            skip = True
        elif arg.split("=", 1)[0] in FORCE_LONG:
            return f"git-guard: force push is not allowed.{HINT}"
        elif re.fullmatch(r"-[A-Za-z]+", arg) and "f" in arg[1:]:
            return f"git-guard: force push is not allowed.{HINT}"
        elif (arg.startswith("+") or ":+" in arg) and len(arg) > 1:
            return f"git-guard: `+refspec` is a force push, not allowed.{HINT}"
    return None


def decide(command: str, agent_type: str | None = None) -> str | None:
    """A deny reason for a shell command string, or None to let it through.

    A non-empty agent_type (the call comes from a subagent) also denies push,
    merge and branch deletion."""
    agent_type = agent_type if isinstance(agent_type, str) and agent_type else None
    if not isinstance(command, str) or ("git" not in command and not (agent_type and "gh" in command)):
        return None
    try:
        segments = _split(command)
    except ValueError:  # unbalanced quotes: plain split per operator
        segments = [s.split() for s in re.split(r"[;&|\n]+", command)]
    for tokens in segments:
        reason = _check_segment(tokens, agent_type)
        if reason:
            return reason
    return None


def command_of(payload: object, tool_names: tuple[str, ...]) -> str | None:
    """The shell command of a PreToolUse payload for one of tool_names, else None."""
    if not isinstance(payload, dict) or payload.get("tool_name") not in tool_names:
        return None
    args = payload.get("tool_input")
    if not isinstance(args, dict):
        return None
    cmd = args.get("command", args.get("cmd"))
    if isinstance(cmd, list):
        cmd = shlex.join(str(c) for c in cmd)
    return cmd if isinstance(cmd, str) else None


def deny_json(reason: str) -> str:
    return json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": reason,
    }})


def log_block(event_name: str, payload: dict, agent: str = "claude", **fields) -> None:
    """Append a denial measurement; logging can never affect the guard decision."""
    try:
        raw = os.environ.get("VAULT_DATA") or os.environ.get("VAULT_HOME")
        if not raw or not os.path.isdir(os.path.expanduser(raw)):
            return
        graph_dir = os.path.join(os.path.expanduser(raw), ".graph")
        os.makedirs(graph_dir, exist_ok=True)
        sanitize = lambda value: re.sub(r"[^a-z0-9-]+", "-", str(value).lower()).strip("-")
        machine = sanitize(os.environ.get("VAULT_MACHINE") or "")
        if not machine:
            try:
                with open(os.path.join(graph_dir, "machine.json"), encoding="utf-8") as stream:
                    saved = json.load(stream).get("machine")
                machine = sanitize(saved) if isinstance(saved, str) else ""
            except (OSError, ValueError, AttributeError):
                pass
        machine = machine or sanitize(socket.gethostname()) or "unknown"
        event = {"ts": datetime.now().isoformat(timespec="seconds"), "agent": agent,
                 "session": str(payload.get("session_id") or ""), "machine": machine,
                 "event": event_name, **fields}
        with open(os.path.join(graph_dir, "usage.log"), "a", encoding="utf-8",
                  newline="\n") as stream:
            stream.write(json.dumps(event, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _subagent_ban_applies(payload: dict) -> bool:
    """The sub-agent push/merge/branch-delete ban is an orchestration rule, so it only
    applies in a session that started in a folder the engine recognises (see
    tools/orch_gate.py in_scope). Force push and --no-verify blocks do not depend on
    this. Any problem counts as in scope, i.e. the ban stays."""
    try:
        import importlib.util
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "orch_gate.py")
        spec = importlib.util.spec_from_file_location("orch_gate", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return bool(module.in_scope(module.claude_start(payload), module.data_dir()))
    except Exception:
        return True


def main() -> None:
    try:
        if os.environ.get("VAULT_GIT_GUARD") == "off":
            return
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        command = command_of(payload, ("Bash",))
        agent_type = payload.get("agent_type") if isinstance(payload, dict) else None
        if agent_type and command and not _subagent_ban_applies(payload):
            agent_type = None  # outside the engine's folders only the force/--no-verify blocks stay
        reason = decide(command, agent_type) if command else None
        if reason:
            print(deny_json(reason))
            log_block("git_block", payload, reason=reason[:200])
    except Exception:
        return


if __name__ == "__main__":
    main()
