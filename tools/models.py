"""`graph.py models`: one source of truth for which Claude Code model each role
(orchestrator, worker-low, worker-medium, worker-verify, worker-design,
worker-design-verify, worker-viewer, worker-advisor) uses, instead of settings.json,
tools/claude-agents/worker-*.md and agent-guard.py each hard-coding their own
(see tools/model_config.py for the ranking and the config layering rules).

Optional extension module: graph.py imports this if present (see EXTENSIONS in
graph.py) and calls register(sub) with its argparse subparsers object.
Stdlib only, like graph.py itself.
"""
from __future__ import annotations

import argparse
import datetime
import json
import re
import sys
from pathlib import Path

import budgets
import claude_dirs
import graph as g
import model_config as mc



def default_settings() -> Path:
    """settings.json in the active Claude config dir ($CLAUDE_CONFIG_DIR or ~/.claude)."""
    return g.claude_config_dir() / "settings.json"


def default_agents_dir() -> Path:
    return g.claude_config_dir() / "agents"


WORKER_ROLES = mc.CLAUDE_WORKER_ROLES
FLAG_TO_ROLE = {"orchestrator": "orchestrator", "worker_low": "worker-low",
                 "worker_medium": "worker-medium", "worker_verify": "worker-verify",
                 "worker_design": "worker-design",
                 "worker_design_verify": "worker-design-verify",
                 "worker_viewer": "worker-viewer",
                 "worker_advisor": "worker-advisor"}


# --- config read/write --------------------------------------------------------

def _load(path: Path) -> dict:
    """Same shape as claude_hooks._load: {} if missing or not a JSON object."""
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8") or "{}")
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_models(path: Path, role_updates: dict[str, dict[str, str]]) -> None:
    """Merge role_updates into the "models" key of the JSON object at `path`,
    leaving every other key (and every other role/field already there) alone."""
    path.parent.mkdir(parents=True, exist_ok=True)
    data = _load(path)
    models = data.get("models")
    models = dict(models) if isinstance(models, dict) else {}
    for role, values in role_updates.items():
        entry = models.get(role)
        entry = dict(entry) if isinstance(entry, dict) else {}
        entry.update(values)
        models[role] = entry
    data["models"] = models
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n",
                     encoding="utf-8", newline="\n")


def _backup(path: Path) -> Path | None:
    """A dated .bak copy of `path` before it is overwritten, or None if there
    was nothing to back up. Collision-safe like claude_hooks' settings backup."""
    if not path.exists():
        return None
    today = datetime.date.today().strftime("%Y%m%d")
    backup = path.with_name(path.name + f".bak-{today}")
    n = 1
    while backup.exists():
        n += 1
        backup = path.with_name(path.name + f".bak-{today}-{n}")
    backup.write_bytes(path.read_bytes())
    return backup


# --- apply: settings.json + worker-*.md frontmatter ---------------------------

def _model_matches(configured: str, existing) -> bool:
    """A configured model without a [variant] suffix ("opus") matches any
    variant of it in settings.json ("opus[1m]"); a configured model with a
    suffix must match exactly (case-insensitive)."""
    if not isinstance(existing, str):
        return False
    if mc.has_variant(configured):
        return existing.strip().lower() == configured.strip().lower()
    return mc.base_model(existing) == mc.base_model(configured)


def settings_matches(effective: dict, settings_path: Path) -> bool:
    """True if settings.json's "model" and "effortLevel" already match the
    configured orchestrator (the fields `--apply` writes). A suffix-less
    configured model also matches a suffixed one ("opus" vs "opus[1m]")."""
    settings = _load(settings_path)
    orch = effective["orchestrator"]
    return (_model_matches(orch["model"], settings.get("model"))
            and settings.get("effortLevel") == orch["effort"])


def _apply_settings(effective: dict, settings_path: Path) -> bool:
    """Write orchestrator model/effort into settings.json's "model"/"effortLevel"
    fields, leaving every other key untouched. Returns True if it wrote anything.

    Note: Claude Code's own `/effort` can additionally save a per-model override
    under "modelSettings.<model-id>.effortLevel" (a specific model id, not the
    "opus"/"sonnet"/"haiku" alias used here); that field takes precedence for
    that model id over the plain "effortLevel" this writes, and this command
    never touches it."""
    if settings_matches(effective, settings_path):
        return False
    settings = _load(settings_path)
    if settings_path.exists():
        _backup(settings_path)
    # Keep an existing variant suffix ("opus[1m]") when the configured model
    # is the same base without one.
    if not _model_matches(effective["orchestrator"]["model"], settings.get("model")):
        settings["model"] = effective["orchestrator"]["model"]
    settings["effortLevel"] = effective["orchestrator"]["effort"]
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.write_text(json.dumps(settings, indent=2, ensure_ascii=False) + "\n",
                              encoding="utf-8", newline="\n")
    return True


_FRONTMATTER_KEY = re.compile(r"^(model|effort|maxTurns):\s*(.*)$")


def _wanted_max_turns(role: str, data_dir) -> str | None:
    """The role's agent-file maxTurns as a string: budgets.agent_max_turns (1.5x margin)
    of its turn cap (budgets.roles via vault.config.json, fallbacks without
    it), or None if the role has no turn cap."""
    cap = budgets.role_turn_cap(budgets.load_budgets(data_dir), role)
    return str(budgets.agent_max_turns(cap)) if cap else None


def _frontmatter_bounds(text: str) -> tuple[int, int] | None:
    """(start, end) line indices of the frontmatter body (between the two "---"
    delimiter lines), or None if `text` has no frontmatter block."""
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].rstrip("\n") != "---":
        return None
    for i in range(1, len(lines)):
        if lines[i].rstrip("\n") == "---":
            return 1, i
    return None


def worker_frontmatter(text: str) -> dict[str, str]:
    """The "model" and "effort" values currently in a worker-*.md's frontmatter
    (whichever of the two are present)."""
    bounds = _frontmatter_bounds(text)
    if bounds is None:
        return {}
    start, end = bounds
    found = {}
    for line in text.splitlines(keepends=True)[start:end]:
        m = _FRONTMATTER_KEY.match(line.rstrip("\n"))
        if m:
            found[m.group(1)] = m.group(2).strip()
    return found


def worker_md_matches(effective: dict, role: str, agents_dir: Path,
                      data_dir: Path | None = None) -> bool:
    """True if <agents_dir>/<role>.md's frontmatter already has this role's
    configured model, effort and budget-class maxTurns (from `data_dir`'s
    vault.config.json budgets, fallbacks without it). False (not an error) if
    the file is missing."""
    path = agents_dir / f"{role}.md"
    if not path.exists():
        return False
    found = worker_frontmatter(path.read_text(encoding="utf-8"))
    wanted = effective[role]
    turns = _wanted_max_turns(role, data_dir)
    return (found.get("model") == wanted["model"] and found.get("effort") == wanted["effort"]
            and (turns is None or found.get("maxTurns") == turns))


def _apply_worker_md(effective: dict, role: str, agents_dir: Path,
                     data_dir: Path | None = None) -> bool:
    """Set model:/effort:/maxTurns: in <agents_dir>/<role>.md's frontmatter to this
    role's configured values (maxTurns from its turn cap), adding any key if
    missing, touching nothing else in the file. Returns True if it wrote anything;
    False (not an error) if the file doesn't exist or has no frontmatter block."""
    path = agents_dir / f"{role}.md"
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8")
    if _frontmatter_bounds(text) is None:
        return False
    if worker_md_matches(effective, role, agents_dir, data_dir):
        return False
    new_text = render_worker_md(text, _worker_settings(effective, role, data_dir))
    _backup(path)
    path.write_text(new_text, encoding="utf-8", newline="\n")
    return True


def _worker_settings(effective: dict, role: str, data_dir) -> dict[str, str]:
    """The frontmatter settings keys the config wants for `role`."""
    wanted = {"model": effective[role]["model"], "effort": effective[role]["effort"]}
    turns = _wanted_max_turns(role, data_dir)
    if turns is not None:
        wanted["maxTurns"] = turns
    return wanted


def render_worker_md(text: str, wanted: dict[str, str]) -> str:
    """`text` with the frontmatter keys in `wanted` set to those values, adding any
    that is missing. Unchanged when there is no frontmatter block."""
    bounds = _frontmatter_bounds(text)
    if bounds is None:
        return text
    start, end = bounds
    lines = text.splitlines(keepends=True)
    seen: set[str] = set()
    new_body = []
    for line in lines[start:end]:
        m = _FRONTMATTER_KEY.match(line.rstrip("\n"))
        if m and m.group(1) in wanted:
            new_body.append(f"{m.group(1)}: {wanted[m.group(1)]}\n")
            seen.add(m.group(1))
        else:
            new_body.append(line)
    for key in wanted:
        if key not in seen:
            new_body.append(f"{key}: {wanted[key]}\n")
    return "".join(lines[:start] + new_body + lines[end:])


def wanted_worker_md(text: str, role: str, data_dir: Path | None) -> str:
    """The shipped agent file `text` as it should be installed: its settings keys set
    to the effective config of `data_dir` (built-in defaults when None)."""
    if role not in WORKER_ROLES:
        return text
    effective, _ = (mc.load_layered(data_dir / "vault.config.json",
                                    data_dir / ".graph" / "machine.json")
                    if data_dir else (mc.DEFAULT_MODELS, None))
    return render_worker_md(text, _worker_settings(effective, role, data_dir))


def worker_instructions(text: str) -> str:
    """`text` (LF line endings) without its frontmatter settings keys: what two
    versions of an agent file must share to differ only in settings."""
    bounds = _frontmatter_bounds(text)
    if bounds is None:
        return text
    start, end = bounds
    lines = text.splitlines(keepends=True)
    body = [l for l in lines[start:end] if not _FRONTMATTER_KEY.match(l.rstrip("\n"))]
    return "".join(lines[:start] + body + lines[end:])


def apply_config(effective: dict, settings_path: Path, agents_dir: Path,
                 data_dir: Path | None = None) -> list[str]:
    """Write `effective` into settings.json and the worker-*.md frontmatter
    files (maxTurns from the role turn caps in `data_dir`). Returns the list of
    paths actually changed."""
    changed = []
    if _apply_settings(effective, settings_path):
        changed.append(str(settings_path))
    for role in WORKER_ROLES:
        if _apply_worker_md(effective, role, agents_dir, data_dir):
            changed.append(str(agents_dir / f"{role}.md"))
    return changed


# --- doctor ---------------------------------------------------------------

def status(data_dir: Path, settings_path: Path | None = None,
           agents_dir: Path | None = None) -> tuple[str, str] | None:
    """("OK"|"WARN", message) for `doctor`: whether settings.json and the
    worker-*.md agent files match the configured model selection. None (skip
    silently) if settings.json doesn't exist yet -- nothing to compare."""
    settings_path = settings_path or default_settings()
    agents_dir = agents_dir or default_agents_dir()
    if not settings_path.exists():
        return None
    effective, _ = mc.load_layered(data_dir / "vault.config.json",
                                    data_dir / ".graph" / "machine.json")
    stale = []
    if not settings_matches(effective, settings_path):
        stale.append(settings_path.name)
    for role in WORKER_ROLES:
        if not worker_md_matches(effective, role, agents_dir, data_dir):
            stale.append(f"{role}.md")
    if stale:
        return "WARN", (f"model config out of date in {', '.join(stale)}: run "
                         f"`{g.update_all_command()}` (or `graph.py models --apply`) to sync")
    return "OK", "model config matches settings.json and worker agent files"


# --- command ----------------------------------------------------------------

def cmd_models(args: argparse.Namespace) -> None:
    data_dir = Path(args.data).expanduser().resolve() if args.data else g.resolve_data_dir()
    shared_path = data_dir / "vault.config.json"
    machine_path = data_dir / ".graph" / "machine.json"
    role_updates: dict[str, dict[str, str]] = {}
    if args.apply:
        g.refuse_on_memory_profile(data_dir, "models --apply", getattr(args, "force", False))

    def set_value(role: str, field: str, value: str | None) -> None:
        if value is None:
            return
        role_updates.setdefault(role, {})[field] = value

    set_value("orchestrator", "model", args.orchestrator)
    set_value("orchestrator", "effort", args.effort)
    set_value("worker-low", "model", args.worker_low)
    set_value("worker-low", "effort", args.worker_low_effort)
    set_value("worker-medium", "model", args.worker_medium)
    set_value("worker-medium", "effort", args.worker_medium_effort)
    set_value("worker-verify", "model", args.worker_verify)
    set_value("worker-verify", "effort", args.worker_verify_effort)
    set_value("worker-design", "model", args.worker_design)
    set_value("worker-design", "effort", args.worker_design_effort)
    set_value("worker-design-verify", "model", args.worker_design_verify)
    set_value("worker-design-verify", "effort", args.worker_design_verify_effort)
    set_value("worker-viewer", "model", args.worker_viewer)
    set_value("worker-viewer", "effort", args.worker_viewer_effort)
    set_value("worker-advisor", "model", args.worker_advisor)
    set_value("worker-advisor", "effort", args.worker_advisor_effort)

    if role_updates:
        target = machine_path if args.this_computer else shared_path
        _write_models(target, role_updates)
        print(f"  wrote: {target} ({', '.join(sorted(role_updates))})")

    effective, sources = mc.load_layered(shared_path, machine_path)

    print("effective model config:")
    for role in mc.ROLES:
        model, effort = effective[role]["model"], effective[role]["effort"]
        model_src, effort_src = sources[role]["model"], sources[role]["effort"]
        print(f"  {role}: model={model} ({model_src})  effort={effort} ({effort_src})")
    print("read-only built-in agents (allowed by agent-guard; override under "
          "models.<role> in vault.config.json):")
    for role in mc.READONLY_AGENT_ROLES:
        model = effective[role]["model"] or "inherit"
        print(f"  {role} ({mc.READONLY_AGENT_NAMES[role]}): model={model} "
              f"({sources[role]['model']})")

    if args.settings or args.agents_dir:
        pairs = [(Path(args.settings).expanduser() if args.settings else default_settings(),
                  Path(args.agents_dir).expanduser() if args.agents_dir else default_agents_dir())]
    else:
        pairs = [(d / "settings.json", d / "agents")
                 for d in claude_dirs.targets(prompt=args.apply)]
    for settings_path, agents_dir in pairs:
        _report_and_apply(args, effective, settings_path, agents_dir, data_dir)


def _report_and_apply(args: argparse.Namespace, effective: dict, settings_path: Path,
                      agents_dir: Path, data_dir: Path | None = None) -> None:
    if settings_path.exists():
        note = "matches" if settings_matches(effective, settings_path) else "OUT OF DATE"
        print(f"  {settings_path}: {note}")
    else:
        print(f"  {settings_path}: not found")

    for role in WORKER_ROLES:
        path = agents_dir / f"{role}.md"
        if path.exists():
            note = "matches" if worker_md_matches(effective, role, agents_dir, data_dir) else "OUT OF DATE"
            print(f"  {path}: {note}")
        else:
            print(f"  {path}: not found")

    if args.apply:
        changed = apply_config(effective, settings_path, agents_dir, data_dir)
        if changed:
            print("applied:")
            for path in changed:
                print(f"  {path}")
        else:
            print("applied: nothing to change")


def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("models", help="show or set which Claude Code model each role "
                                       "(orchestrator, worker-low, worker-medium, worker-verify, "
                                       "worker-design, worker-design-verify, worker-viewer, worker-advisor) uses")
    p.add_argument("--orchestrator", help="set the orchestrator model (e.g. opus, sonnet)")
    p.add_argument("--effort", help="set the orchestrator's effort (e.g. low, medium, high)")
    p.add_argument("--worker-low", help="set the worker-low model")
    p.add_argument("--worker-low-effort", help="set the worker-low effort")
    p.add_argument("--worker-medium", help="set the worker-medium model")
    p.add_argument("--worker-medium-effort", help="set the worker-medium effort")
    p.add_argument("--worker-verify", help="set the worker-verify model")
    p.add_argument("--worker-verify-effort", help="set the worker-verify effort")
    p.add_argument("--worker-design", help="set the worker-design model (UI / visual design)")
    p.add_argument("--worker-design-effort", help="set the worker-design effort")
    p.add_argument("--worker-design-verify", help="set the worker-design-verify model")
    p.add_argument("--worker-design-verify-effort", help="set the worker-design-verify effort")
    p.add_argument("--worker-viewer", help="set the worker-viewer model (blind clip viewer)")
    p.add_argument("--worker-viewer-effort", help="set the worker-viewer effort")
    p.add_argument("--worker-advisor", help="set the worker-advisor model (independent advisor, default fable)")
    p.add_argument("--worker-advisor-effort", help="set the worker-advisor effort")
    p.add_argument("--this-computer", action="store_true",
                    help="write to this computer's .graph/machine.json instead of the "
                         "shared vault.config.json")
    p.add_argument("--apply", action="store_true",
                    help="also write the effective config into settings.json's "
                         "model/effortLevel and the worker-*.md frontmatter "
                         "(backs up each file first)")
    p.add_argument("--force", action="store_true",
                   help="let --apply run even when the vault is on the memory profile")
    p.add_argument("--data", help="data dir (default: resolve_data_dir())")
    p.add_argument("--settings", help="settings.json path (default: every registered Claude "
                                       "config dir, see `claude-dirs`; ~/.claude or "
                                       "$CLAUDE_CONFIG_DIR)")
    p.add_argument("--agents-dir", help="Claude Code agents dir (default: agents/ in every "
                                         "registered Claude config dir)")
    p.set_defaults(func=cmd_models)
