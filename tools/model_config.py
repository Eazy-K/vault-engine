"""Single source of truth for Claude model ranking (haiku < sonnet < opus) and
for layering the `models` config across the shared `vault.config.json` and a
computer's own `.graph/machine.json` (machine wins per key, like
`project_roots` -- see graph.py's `project_roots`).

Used by `graph.py models`, `doctor`, and (via a relative import guarded with
try/except, since that script runs standalone) `agent-guard.py`. Stdlib only.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

# Known Claude model names, ordered haiku < sonnet < opus. A model not listed
# here is unknown to `rank`.
MODEL_RANK = {"haiku": 0, "sonnet": 1, "opus": 2}

ROLES = ("orchestrator", "worker-low", "worker-medium", "worker-verify",
         "worker-design", "worker-design-verify", "worker-viewer", "worker-advisor")
# Worker roles shared by Claude Code and Codex. The Codex agent-guard
# (tools/codex-hooks/agent-guard.py) reads this tuple, so it must not grow
# Claude-only roles.
WORKER_ROLES = ("worker-low", "worker-medium", "worker-verify")
# Claude-only UI / visual design roles on Opus (no Codex counterpart yet).
DESIGN_WORKER_ROLES = ("worker-design", "worker-design-verify")
# Claude-only read-only blind viewer (first-impression answers for short clips; no PASS/FAIL).
VIEWER_ROLES = ("worker-viewer",)
# Claude-only independent advisor (strategy / direction / review questions); writes only into the
# output folder named in its brief, never edits project files.
ADVISOR_ROLES = ("worker-advisor",)
# Every worker role the Claude Code agent-guard accepts.
CLAUDE_WORKER_ROLES = WORKER_ROLES + DESIGN_WORKER_ROLES + VIEWER_ROLES + ADVISOR_ROLES

# Read-only built-in Claude Code agents the guard lets through, role -> the
# agent name Claude Code uses (matched case-insensitively). They have no
# tools/claude-agents/<role>.md file, so `graph.py models --apply` never
# writes frontmatter for them.
READONLY_AGENT_ROLES = ("explore", "plan", "claude-code-guide")
READONLY_AGENT_NAMES = {"explore": "Explore", "plan": "Plan",
                        "claude-code-guide": "claude-code-guide"}

# Built-in defaults: exactly today's behaviour (before this config existed).
DEFAULT_MODELS = {
    "orchestrator": {"model": "opus", "effort": "medium"},
    "worker-low": {"model": "sonnet", "effort": "low"},
    "worker-medium": {"model": "sonnet", "effort": "medium"},
    "worker-verify": {"model": "sonnet", "effort": "medium"},
    "worker-design": {"model": "opus", "effort": "high"},
    "worker-design-verify": {"model": "opus", "effort": "medium"},
    "worker-viewer": {"model": "opus", "effort": "medium"},
    "worker-advisor": {"model": "fable", "effort": "medium"},
    # model None = inherit from the caller. Effort is not injected for read-only built-in agents;
    # Explore runs at the effort Claude Code gives it (medium, live-checked 2026-11-08).
    "explore": {"model": "haiku", "effort": None},
    "plan": {"model": None, "effort": None},
    "claude-code-guide": {"model": None, "effort": None},
}


_VARIANT_SUFFIX = re.compile(r"\[[^\]]*\]$")


def has_variant(model: str | None) -> bool:
    """True if `model` carries a trailing [variant] suffix, e.g. "opus[1m]"."""
    return isinstance(model, str) and bool(_VARIANT_SUFFIX.search(model.strip()))


def base_model(model: str | None) -> str | None:
    """`model` without a trailing [variant] suffix (e.g. "opus[1m]" -> "opus"),
    stripped and lowercased. None if `model` isn't a string."""
    if not isinstance(model, str):
        return None
    return _VARIANT_SUFFIX.sub("", model.strip()).strip().lower()


def rank(model: str | None) -> int | None:
    """This model's rank (0 = lowest), or None if it isn't a known model.
    A [variant] suffix such as "[1m]" is ignored."""
    base = base_model(model)
    if base is None:
        return None
    return MODEL_RANK.get(base)


def _load_json_dict(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def load_layered(shared_path: Path, machine_path: Path) -> tuple[dict, dict]:
    """(effective, sources).

    effective: role -> {"model": ..., "effort": ...}, starting from
    DEFAULT_MODELS, then overlaid by `shared_path`'s "models" object, then by
    `machine_path`'s "models" object -- machine wins, per key, per role (a
    machine.json that only sets orchestrator.model leaves worker-low as the
    shared config left it).

    sources: role -> {"model": <where that value came from>, "effort": ...},
    one of "default" / "vault.config.json" / "machine.json", for `graph.py
    models` to explain the effective config."""
    effective = {role: dict(values) for role, values in DEFAULT_MODELS.items()}
    sources = {role: {"model": "default", "effort": "default"} for role in DEFAULT_MODELS}
    shared = _load_json_dict(shared_path).get("models")
    machine = _load_json_dict(machine_path).get("models")
    for source_name, raw in (("vault.config.json", shared), ("machine.json", machine)):
        if not isinstance(raw, dict):
            continue
        for role, values in raw.items():
            if role not in effective or not isinstance(values, dict):
                continue
            for key in ("model", "effort"):
                value = values.get(key)
                if isinstance(value, str) and value.strip():
                    effective[role][key] = value.strip()
                    sources[role][key] = source_name
    return effective, sources


def configured_model(role: str, effective: dict | None = None) -> str | None:
    """The model configured for `role` (from `effective`, as returned by
    `load_layered`, else the built-in default). None means "inherit" (only the
    read-only agent roles plan / claude-code-guide by default)."""
    source = effective if effective is not None else DEFAULT_MODELS
    return source[role]["model"]
