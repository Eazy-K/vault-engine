#!/usr/bin/env python3
"""SubagentStop hook for Codex: logs one `subagent_stop` event per finished subagent
to `<data>/.graph/usage.log` (same file and fields as the Claude hook; only written
if VAULT_DATA/VAULT_HOME points at an existing directory).

Documented Codex SubagentStop fields (https://learn.chatgpt.com/docs/hooks):
turn_id, agent_id, agent_type, agent_transcript_path, stop_hook_active,
last_assistant_message. Logged: agent_type, agent_id, stop_hook_active and the
length of last_assistant_message (not its text); when it is empty, the last assistant
transcript record that has text (empty ones are skipped, like the Claude hook). No status/outcome field is
documented, so none is logged.

Codex requires JSON on stdout for SubagentStop, so this prints `{}` and exits 0.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime

_TAIL_BYTES = 2 * 1024 * 1024


def _text_len(content) -> int:
    if isinstance(content, str):
        return len(content)
    total = 0
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict) and isinstance(block.get("text"), str):
                total += len(block["text"])
    return total


def _assistant_chars(rec) -> int | None:
    """Text length of an assistant record, or None if `rec` is not one.

    Shapes: Claude `{"type":"assistant","message":{"content":...}}`
    Codex rollout (best effort, shape not documented in this repo):
    `{"type":"response_item","payload":{"type":"message","role":"assistant","content":[{"type":"output_text","text":...}]}}`
    and `{"type":"event_msg","payload":{"type":"agent_message","message":...}}`."""
    if not isinstance(rec, dict):
        return None
    if rec.get("type") == "assistant":
        msg = rec.get("message")
        return _text_len(msg.get("content")) if isinstance(msg, dict) else 0  # 0: skipped by the scan
    pl = rec.get("payload")
    if isinstance(pl, dict):
        if rec.get("type") == "response_item" and pl.get("type") == "message" \
                and pl.get("role") == "assistant":
            return _text_len(pl.get("content"))
        if rec.get("type") == "event_msg" and pl.get("type") == "agent_message" \
                and isinstance(pl.get("message"), str):
            return len(pl["message"])
    return None


def transcript_last_chars(payload: dict) -> int | None:
    """Length of the text of the last assistant entry in the transcript JSONL (reads
    at most the last ~2 MB); None if no readable file or no assistant entry."""
    try:
        path = payload.get("agent_transcript_path") or payload.get("transcript_path")
        if not path or not os.path.isfile(str(path)):
            return None
        with open(str(path), "rb") as f:
            size = f.seek(0, os.SEEK_END)
            f.seek(max(0, size - _TAIL_BYTES))
            data = f.read()
        lines = data.split(b"\n")
        if size > _TAIL_BYTES:
            lines = lines[1:]  # first line is probably cut mid-record
        for raw in reversed(lines):
            try:
                found = _assistant_chars(json.loads(raw.decode("utf-8", "replace")))
            except Exception:
                continue
            if found:  # skip assistant records without text, walk back to an earlier one
                return found
    except Exception:
        pass
    return None


def last_message(payload: dict) -> tuple[int, str]:
    last = payload.get("last_assistant_message")
    if isinstance(last, str) and last:
        return len(last), "payload"
    chars = transcript_last_chars(payload)
    if chars is not None:
        return chars, "transcript"
    return 0, "none"



def _gate_fields(payload) -> dict:
    """codex_mode and subagent for the log record (tools/orch_gate.py); {} on any problem,
    so logging can never affect the hook."""
    try:
        import importlib.util
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "orch_gate.py")
        spec = importlib.util.spec_from_file_location("orch_gate", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.codex_log_fields(payload)
    except Exception:
        return {}


def log_event(payload: dict) -> None:
    if not payload:
        return
    try:
        raw = os.environ.get("VAULT_DATA") or os.environ.get("VAULT_HOME")
        if not raw:
            return
        data_dir = os.path.expanduser(raw)
        if not os.path.isdir(data_dir):
            return
        graph_dir = os.path.join(data_dir, ".graph")
        os.makedirs(graph_dir, exist_ok=True)
        event = {"ts": datetime.now().isoformat(timespec="seconds"), "agent": "codex",
                 "session": str(payload.get("session_id") or ""), "event": "subagent_stop"}
        for key in ("agent_type", "agent_id"):
            if payload.get(key):
                event[key] = str(payload[key])
        if "stop_hook_active" in payload:
            event["stop_hook_active"] = bool(payload["stop_hook_active"])
        event["last_message_chars"], event["last_message_source"] = last_message(payload)
        event.update(_gate_fields(payload))
        with open(os.path.join(graph_dir, "usage.log"), "a", encoding="utf-8",
                  newline="\n") as f:
            f.write(json.dumps(event, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _orchestration_active(payload=None) -> bool:
    """False when the orchestration layer is off for this session (VAULT_ORCH=off, the
    data dir's profile is memory, or the session started in a folder the engine does
    not recognise): this hook then does nothing. Shares the check in
    tools/orch_gate.py; any problem means active, i.e. the hook runs as before."""
    try:
        import importlib.util
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "orch_gate.py")
        spec = importlib.util.spec_from_file_location("orch_gate", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return bool(module.active(start=module.codex_start(payload)))
    except Exception:
        return True


def main() -> None:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        payload = None
    if not _orchestration_active(payload):
        print("{}")  # Codex wants JSON on stdout for SubagentStop
        return
    if isinstance(payload, dict):
        log_event(payload)
    print("{}")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
