#!/usr/bin/env python3
"""SessionStart hook for Codex: injects two independent texts as additional developer
context. (1) The vault pointer ("read <data>/AGENTS.md first"), whenever the session's
start folder is recognised (orch_gate.in_scope), whatever the profile and VAULT_ORCH;
an unrecognised folder gets nothing, and scope that cannot be determined counts as
recognised (fail open, like the gate). (2) The orchestration rule, only while the
orchestration layer is active (orch_gate.active). Each text has its own resume marker.
Under VAULT_ORCH=off or the memory profile only the pointer arrives.

The rule used to be part of the static `developer_instructions` string in
~/.codex/config.toml, which Codex always reads. It lives in
defaults/config/codex/orchestration-instructions.md now (a file at
<VAULT_DATA>/config/codex/orchestration-instructions.md replaces it, like the other
templates under config/). A directly opened session (VAULT_CODEX_DEPTH unset, so not
started by the codex-worker wrapper) is a free agent and gets
defaults/config/codex/free-agent-instructions.md instead (same override rule); with VAULT_ORCH=off, or a data dir whose profile is
memory, the rule is not printed, so a Codex session starts without it.

Output shape is the documented Codex one (SessionStart,
hookSpecificOutput.additionalContext; same shape as the UserPromptSubmit hook).
On a resume whose rollout already holds a piece that piece is not injected again (every
resume would otherwise add one more copy to the history); startup, clear and compact
always inject (compact rewrote the history), and so does a resume whose history lacks
it (the session started with the layer off) or whose rollout cannot be read.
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
# a directly opened session (no VAULT_CODEX_DEPTH marker from the codex-worker wrapper)
# is a free agent and gets this text instead of the orchestration rule
FREE_RULE_REL = "config/codex/free-agent-instructions.md"
# the line the static developer_instructions block used to carry in every folder
POINTER_TEMPLATE = "Vault: read {data}/AGENTS.md first and follow it."


def _load_gate():
    import importlib.util
    path = Path(__file__).resolve().parent.parent / "orch_gate.py"
    spec = importlib.util.spec_from_file_location("orch_gate", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _data_dir(gate):
    """VAULT_DATA / VAULT_HOME from the process environment, else the value saved for the
    Windows user (like graph.resolve_data_dir), so a Codex started without the variable
    still finds the vault. None when neither exists."""
    for finder in (getattr(gate, "data_dir_from_env", None), getattr(gate, "saved_data_dir", None)):
        try:
            value = finder() if finder else None
        except Exception:
            value = None
        if value:
            return value
    return os.environ.get("VAULT_DATA") or os.environ.get("VAULT_HOME") or None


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


def _rule_text(data, rel: str = RULE_REL) -> str:
    """The data repo's copy if there is a non-blank one, else the engine default."""
    candidates = []
    if data:
        candidates.append(Path(data) / rel)
    candidates.append(ENGINE / "defaults" / rel)
    for path in candidates:
        try:
            text = path.read_text(encoding="utf-8-sig").replace("\r\n", "\n").strip("\n")
        except (OSError, UnicodeError):
            continue
        if text.strip():
            return text
    return ""


def _pointer_text(data) -> str:
    """The vault pointer (what the static developer_instructions block used to say).
    Empty when there is no data folder to point at."""
    if not data:
        return ""
    try:
        folder = Path(data).expanduser().resolve().as_posix()
    except (OSError, ValueError):
        return ""
    return POINTER_TEMPLATE.format(data=folder)


def main() -> None:
    try:
        try:
            payload = json.load(sys.stdin)
        except (OSError, UnicodeError, ValueError):
            payload = {}
        gate = None
        scope, active = True, True  # fail-safe: a broken gate means recognised and active
        try:
            gate = _load_gate()
            start = gate.codex_start(payload)
            data = _data_dir(gate)
            scope = bool(gate.in_scope(start, data))
            active = bool(gate.active(data=data, start=start))
        except Exception:
            pass
        if not scope and not active:
            return
        if isinstance(payload, dict) and (
                payload.get("agent_id") or _is_subagent_rollout(payload.get("transcript_path"))):
            return
        data = _data_dir(gate)
        # two independent conditions: the pointer follows the folder only (any profile,
        # VAULT_ORCH included), the rule follows the whole orchestration gate
        pieces = []
        if scope or active:
            pieces.append(_pointer_text(data))
        if active:
            direct = False
            try:
                direct = gate.codex_mode() == "direct"
            except Exception:
                pass  # unknown: keep today's orchestration rule
            pieces.append(_rule_text(data, FREE_RULE_REL if direct else RULE_REL))
        pieces = [p for p in pieces if p]
    except Exception:
        return
    resume = isinstance(payload, dict) and payload.get("source") == "resume"
    kept = []
    for piece in pieces:
        try:
            if resume and _history_has_rule(payload.get("transcript_path"), piece):
                continue  # this piece is already in the rollout
        except Exception:
            pass  # cannot tell: inject
        kept.append(piece)
    if not kept:
        return
    print(json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "additionalContext": "\n\n".join(kept),
        },
    }))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
