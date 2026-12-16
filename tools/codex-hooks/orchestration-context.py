#!/usr/bin/env python3
"""SessionStart hook for Codex: injects the orchestration rule as additional developer
context while the orchestration layer is active, and nothing otherwise.

The rule used to be part of the static `developer_instructions` string in
~/.codex/config.toml, which Codex always reads. It lives in
defaults/config/codex/orchestration-instructions.md now (a file at
<VAULT_DATA>/config/codex/orchestration-instructions.md replaces it, like the other
templates under config/); with VAULT_ORCH=off, or a data dir whose profile is
memory, this prints nothing, so a Codex session starts "blank" while the memory
instructions (developer_instructions) stay.

Output shape is the documented Codex one (SessionStart,
hookSpecificOutput.additionalContext; same shape as the UserPromptSubmit hook).
On a resume whose rollout already holds the rule nothing is injected again (every
resume would otherwise add one more copy to the history); startup, clear and compact
always inject (compact rewrote the history), and so does a resume whose history lacks
the rule (the session started with the layer off) or whose rollout cannot be read.
Spawned subagents are skipped (detected from the rollout's first record, like the
other Codex hooks): workers must not be told to delegate. Any error prints nothing
and exits 0; a bug here can never block a session from starting."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ENGINE = Path(__file__).resolve().parent.parent.parent
RULE_REL = "config/codex/orchestration-instructions.md"


def _load_gate():
    import importlib.util
    path = Path(__file__).resolve().parent.parent / "orch_gate.py"
    spec = importlib.util.spec_from_file_location("orch_gate", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _is_subagent_rollout(raw) -> bool:
    if not isinstance(raw, str) or not raw:
        return False
    try:
        with open(raw, encoding="utf-8") as stream:
            first = json.loads(stream.readline(1_048_576))
    except (OSError, UnicodeError, ValueError):
        return False
    meta = first.get("payload") if isinstance(first, dict) else None
    if not isinstance(first, dict) or first.get("type") != "session_meta" or not isinstance(meta, dict):
        return False
    source = meta.get("source")
    return bool(meta.get("parent_thread_id")
                or (isinstance(source, dict) and source.get("subagent")))


SCAN_CHUNK = 1 << 20
SCAN_LIMIT = 64 << 20  # bytes of the rollout looked at; beyond that the rule is injected again


def _history_has_rule(raw, text: str) -> bool:
    """True only when the rollout at `raw` is readable and holds the rule's first line (as
    written to the JSONL, either escape style). Streams the file in chunks up to
    SCAN_LIMIT; any doubt (no path, unreadable, marker not found) is False, so the rule
    is injected rather than lost."""
    if not isinstance(raw, str) or not raw:
        return False
    first = next((l.strip() for l in text.splitlines() if l.strip()), "")
    if not first:
        return False
    markers = {first.encode("utf-8")}
    for ascii_only in (True, False):
        markers.add(json.dumps(first, ensure_ascii=ascii_only)[1:-1].encode("utf-8"))
    keep = max(len(m) for m in markers) - 1
    try:
        with open(raw, "rb") as stream:
            tail, seen = b"", 0
            while seen < SCAN_LIMIT:
                chunk = stream.read(SCAN_CHUNK)
                if not chunk:
                    return False
                seen += len(chunk)
                window = tail + chunk
                if any(m in window for m in markers):
                    return True
                tail = window[-keep:] if keep else b""
    except OSError:
        return False
    return False


def _rule_text(data) -> str:
    """The data repo's copy if there is a non-blank one, else the engine default."""
    candidates = []
    if data:
        candidates.append(Path(data) / RULE_REL)
    candidates.append(ENGINE / "defaults" / RULE_REL)
    for path in candidates:
        try:
            text = path.read_text(encoding="utf-8-sig").replace("\r\n", "\n").strip("\n")
        except (OSError, UnicodeError):
            continue
        if text.strip():
            return text
    return ""


def main() -> None:
    try:
        try:
            payload = json.load(sys.stdin)
        except (OSError, UnicodeError, ValueError):
            payload = {}
        gate = None
        try:
            gate = _load_gate()
            active = bool(gate.active(start=gate.codex_start(payload)))
        except Exception:
            active = True  # fail-safe: a broken gate means the layer is active
        if not active:
            return
        if isinstance(payload, dict) and (
                payload.get("agent_id") or _is_subagent_rollout(payload.get("transcript_path"))):
            return
        try:
            data = gate.data_dir_from_env() if gate else os.environ.get("VAULT_DATA")
        except Exception:
            data = os.environ.get("VAULT_DATA")
        text = _rule_text(data)
    except Exception:
        return
    if not text:
        return
    try:
        if (isinstance(payload, dict) and payload.get("source") == "resume"
                and _history_has_rule(payload.get("transcript_path"), text)):
            return
    except Exception:
        pass  # cannot tell: inject
    print(json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "additionalContext": text,
        },
    }))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
