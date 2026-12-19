#!/usr/bin/env python3
"""Add an orchestration reminder and warn at high context usage.

Current UserPromptSubmit payloads do not include agent_id, so subagent
sessions are detected from the rollout's first record (session_meta with a
subagent source or parent_thread_id) and skipped; whether Codex fires global
hooks for subagents at all is unverified live.
"""

from __future__ import annotations

from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile

THRESHOLD = 150_000
MAX_THRESHOLD_OVERRIDE = 1_000_000
GROWTH_STEP = 10_000
ORCHESTRATION_REMINDER = (
    "Orchestration: delegate implementation, code exploration and test writing to "
    "workers (worker-low/worker-medium) by default, related small steps in one "
    "worker; only a truly trivial one-line or single-step change stays inline; "
    "within an authorized scope reversible steps proceed; ask before destructive, "
    "irreversible or out-of-scope actions."
)


def _direct_session() -> bool:
    """True for a directly opened Codex session (a free agent: no delegation reminder).
    Wrapped sessions (VAULT_CODEX_DEPTH >= 1) and any problem count as not direct."""
    try:
        import importlib.util
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "orch_gate.py")
        spec = importlib.util.spec_from_file_location("orch_gate", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.codex_mode() == "direct"
    except Exception:
        return False


def _emit(warning: str | None = None) -> None:
    direct = _direct_session()
    if direct and not warning:
        return  # nothing to say: print nothing, like the other silent paths
    lines = [] if direct else [ORCHESTRATION_REMINDER]
    if warning:
        lines.append(warning)
    output = {"hookSpecificOutput": {
        "hookEventName": "UserPromptSubmit",
        "additionalContext": "\n".join(lines),
    }}
    if warning:
        output["systemMessage"] = warning
    # Codex hooks communicate as JSON; escaping non-ASCII keeps the line
    # writable even when Windows gives a subprocess a legacy console encoding.
    print(json.dumps(output))


def _threshold() -> int:
    """Read a one-process test override; invalid values keep the production default."""
    raw = os.environ.get("CODEX_CONTEXT_WARN_THRESHOLD")
    if raw is None:
        return THRESHOLD
    value = raw.strip()
    if not value or not value.isascii() or not value.isdigit() or len(value) > 7:
        return THRESHOLD
    parsed = int(value)
    if not 1 <= parsed <= MAX_THRESHOLD_OVERRIDE:
        return THRESHOLD
    return parsed


def _is_subagent_rollout(raw: object) -> bool:
    """True when the rollout's first record (session_meta) marks a spawned subagent.

    Fails open: a missing or unreadable transcript is treated as the main session.
    """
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


def _rollout_path(payload: dict) -> Path | None:
    raw = payload.get("transcript_path")
    if isinstance(raw, str) and raw:
        path = Path(raw)
        if path.is_file():
            return path

    session_id = payload.get("session_id")
    if not isinstance(session_id, str) or not session_id:
        return None
    root = Path.home() / ".codex" / "sessions"
    try:
        return next(root.rglob(f"rollout-*-{session_id}.jsonl"), None)
    except (OSError, ValueError):
        return None


def _latest_context(path: Path) -> tuple[int, int | None] | None:
    latest = None
    try:
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                if '"token_count"' not in line:
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                payload = event.get("payload")
                if not isinstance(payload, dict) or payload.get("type") != "token_count":
                    continue
                info = payload.get("info")
                if not isinstance(info, dict):
                    continue
                usage = info.get("last_token_usage")
                if not isinstance(usage, dict):
                    continue
                tokens = usage.get("input_tokens")
                if type(tokens) is not int or tokens < 0:
                    continue
                window = info.get("model_context_window")
                window = window if type(window) is int and window > 0 else None
                latest = tokens, window
    except (OSError, UnicodeError):
        return None
    return latest


def _state_path(payload: dict, rollout: Path) -> Path:
    key = payload.get("session_id") or str(rollout)
    digest = hashlib.sha256(str(key).encode("utf-8")).hexdigest()[:24]
    base = Path(os.environ.get("CODEX_CONTEXT_WARN_STATE_DIR") or tempfile.gettempdir())
    return base / f"codex-context-warn-{digest}.json"


def _last_warning(path: Path) -> int:
    try:
        value = json.loads(path.read_text(encoding="utf-8")).get("last_warned", 0)
        return value if type(value) is int and value >= 0 else 0
    except (OSError, ValueError, AttributeError):
        return 0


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


def _log(payload: dict, tokens: int | None, threshold: int, warned: bool, subagent: bool) -> None:
    """Append one `context_warn` measurement to the vault usage log (never trims, fails open)."""
    try:
        raw = os.environ.get("VAULT_DATA") or os.environ.get("VAULT_HOME")
        if not raw:
            return
        data_dir = Path(raw).expanduser()
        if not data_dir.is_dir():
            return
        import importlib.util
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "orch_gate.py")
        spec = importlib.util.spec_from_file_location("orch_gate", path)
        gate = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gate)
        event = {"ts": datetime.now().isoformat(timespec="seconds"), "agent": "codex",
                 "session": str(payload.get("session_id") or ""), "event": "context_warn",
                 "codex_mode": gate.codex_mode(), "subagent": subagent,
                 "context_tokens": tokens, "threshold": threshold, "warned": warned}
        graph_dir = data_dir / ".graph"
        graph_dir.mkdir(exist_ok=True)
        with (graph_dir / "usage.log").open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(event, ensure_ascii=False) + "\n")
    except Exception:
        pass


def main() -> None:
    try:
        payload = json.load(sys.stdin)
    except (OSError, ValueError):
        return
    if not _orchestration_active(payload):
        return
    # Codex payloads currently carry no agent_id; subagents are detected via the rollout session_meta.
    if not isinstance(payload, dict):
        return
    threshold = _threshold()
    if payload.get("agent_id"):
        _log(payload, None, threshold, False, True)
        return
    rollout = _rollout_path(payload)
    if rollout is not None and _is_subagent_rollout(str(rollout)):
        _log(payload, None, threshold, False, True)
        return
    if rollout is None:
        _log(payload, None, threshold, False, False)
        _emit()
        return
    context = _latest_context(rollout)
    if context is None:
        _log(payload, None, threshold, False, False)
        _emit()
        return
    tokens, window = context
    state = _state_path(payload, rollout)
    if tokens < threshold:
        try:
            state.unlink(missing_ok=True)
        except OSError:
            pass
        _log(payload, tokens, threshold, False, False)
        _emit()
        return
    last_warned = _last_warning(state)
    if tokens - last_warned < GROWTH_STEP:
        _log(payload, tokens, threshold, False, False)
        _emit()
        return
    _log(payload, tokens, threshold, True, False)
    detail = f"{tokens:,} token"
    if window:
        detail += f" / {window:,} ({tokens / window:.0%})"
    message = f"[context-warn] Codex bağlamı yaklaşık {detail}. Uygun iş sınırında /compact veya yeni oturum düşün."
    _emit(message)
    try:
        state.write_text(json.dumps({"last_warned": tokens}), encoding="utf-8")
    except OSError:
        pass


if __name__ == "__main__":
    main()
