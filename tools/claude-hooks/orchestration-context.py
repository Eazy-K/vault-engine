#!/usr/bin/env python3
"""SessionStart hook for Claude Code: injects the short orchestration rule as
additional context while the orchestration layer is active, and nothing otherwise.

The rule used to be a static paragraph in the vault's AGENTS.md, which projects
import into every session. It lives in tools/orch_gate.py now
(ORCHESTRATION_PARAGRAPH) so a session can leave it out: with VAULT_ORCH=off, or
a data dir whose profile is memory, this prints nothing.

Output shape is the one context-warn uses for UserPromptSubmit, with the event
name SessionStart. The rule is followed by one fixed sentence telling the session to
read the vault's AGENTS.md first when it is not in context. Any error prints nothing
and exits 0; a bug here can never block a session from starting."""
from __future__ import annotations

import json
import os
import sys


def _load_gate():
    import importlib.util
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "orch_gate.py")
    spec = importlib.util.spec_from_file_location("orch_gate", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _read_payload() -> dict:
    """The SessionStart JSON on stdin (only its `cwd` is used, as the start-folder
    fallback when CLAUDE_PROJECT_DIR is not set); {} when there is none."""
    try:
        if sys.stdin is None or sys.stdin.isatty():
            return {}
        payload = json.loads(sys.stdin.read() or "{}")
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}


def _vault_sentence(gate) -> str:
    """One fixed sentence: the orchestration rule never arrives without the vault.
    No file scanning; it names the data folder's AGENTS.md when that folder is known."""
    data = gate.data_dir_from_env()
    target = os.path.join(data, "AGENTS.md") if data else "AGENTS.md in the vault data folder"
    return f" If `{target}` is not in your context, read it first."


def main() -> None:
    try:
        payload = _read_payload()
        gate = _load_gate()
        if not gate.active(start=gate.claude_start(payload)):
            return
        text = gate.ORCHESTRATION_PARAGRAPH + _vault_sentence(gate)
    except Exception:
        return  # without the shared text there is nothing to inject
    print(json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "additionalContext": text,
        },
    }))


if __name__ == "__main__":
    main()
