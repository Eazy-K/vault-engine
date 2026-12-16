"""Is the orchestration layer active for this session? Stdlib only, no imports
from the rest of the engine, so the standalone hook scripts can load it by path
(tools/claude-hooks/*.py load it the way agent-guard loads model_config) and
graph.py can import it, and so there is one definition of the switch.

Active = the install profile of the data dir (VAULT_DATA, else VAULT_HOME) is
"full" AND the environment variable VAULT_ORCH is not off (off/0/false/no, any
case). Everything that can go wrong (no data dir, unreadable config) counts as
"full" and "not off": orchestration stays active, which is how things behaved
before the switch existed. Cost: one small JSON read, nothing else.

ORCHESTRATION_PARAGRAPH is the short orchestration rule. It used to be a static
paragraph in AGENTS.md; the SessionStart hook orchestration-context.py injects it
instead, only while orchestration is active."""
from __future__ import annotations

import json
import os

INSTALL_PROFILES = ("memory", "full")
OFF_VALUES = ("off", "0", "false", "no")

ORCHESTRATION_PARAGRAPH = (
    "**Orchestration:** Within a scope the user has explicitly authorized, reversible "
    "steps proceed without asking again; ask before destructive, irreversible or "
    "out-of-scope actions, and ask one clarifying question if the scope is ambiguous. "
    "Delegate implementation, code exploration, test writing and other meaningful or "
    "context-intensive subtasks to worker subagents by default; only a truly trivial "
    "one-line or single-step change stays inline. Follow "
    "`$VAULT_ENGINE/defaults/standards/orchestration.md`."
)


def read_profile(data) -> str:
    """"memory" or "full" from `profile` in <data>/vault.config.json; anything
    absent, unreadable or unknown is "full". Never raises."""
    if not data:
        return "full"
    try:
        with open(os.path.join(os.fspath(data), "vault.config.json"), "r", encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return "full"
    value = raw.get("profile") if isinstance(raw, dict) else None
    # same normalisation as graph.read_install_profile: " MEMORY " is memory
    value = value.strip().lower() if isinstance(value, str) else None
    return value if value in INSTALL_PROFILES else "full"


def env_off() -> bool:
    return os.environ.get("VAULT_ORCH", "").strip().lower() in OFF_VALUES


def data_dir_from_env() -> str | None:
    raw = os.environ.get("VAULT_DATA") or os.environ.get("VAULT_HOME")
    return os.path.expanduser(raw) if raw else None


def effective_profile(data) -> str:
    """The profile this session behaves as: "memory" if the install profile is
    memory or VAULT_ORCH is off, else "full"."""
    return "memory" if env_off() else read_profile(data)


def active(data=None) -> bool:
    """True if orchestration is active; `data` defaults to the env data dir."""
    try:
        if data is None:
            data = data_dir_from_env()
        return effective_profile(data) == "full"
    except Exception:
        return True
