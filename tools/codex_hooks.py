"""Install Codex hooks and worker profiles into the user's Codex home.

The adapter owns only the Codex-specific hooks.json and worker TOMLs. The Codex
home is $CODEX_HOME (default ~/.codex), as in user_config. It never edits
config.toml (except removing the probe's own trust entries after --probe-deny),
and customized worker files are kept. Optional path arguments
exist so tests can use temporary directories without touching a real Codex home.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import codex_profiles
import graph as g
from user_config import codex_home

HOOKS_DIR = g.ENGINE / "tools" / "codex-hooks"
AGENTS_DIR = g.ENGINE / "tools" / "codex-agents"
# Codex skills (<name>/SKILL.md): an orchestration piece, installed, refreshed and
# removed together with the worker profiles, into the `skills` folder next to `agents`.
SKILLS_DIR = g.ENGINE / "tools" / "codex-skills"
# Codex 0.159 "code mode" exposes one top-level `exec` tool whose script calls
# tools.exec_command / tools.apply_patch; PostToolUse fires per inner call (as
# "Bash"/"apply_patch"), so `exec` itself is deliberately NOT matched (it would
# double count). Sub-agent spawns are a top-level `spawn_agent` function call in
# the `collaboration` namespace (flattened `collaborationspawn_agent` in multi-agent V2),
# so the matcher also accepts namespaced spellings.
SPAWN_MATCHER = "^(Agent|spawn_agent|collaborationspawn_agent|.*[._:/]spawn_agent)$"
INLINE_MATCHER = "*"  # every tool; delegation-warn.py skips exec/spawn tools itself
HOOKS = {
    "UserPromptSubmit": ("context-warn.py", None),
    "PreToolUse": ("agent-guard.py", SPAWN_MATCHER),
    "PostToolUse": ("delegation-warn.py", INLINE_MATCHER),
}
# Shell calls only: denies force push / --no-verify (see codex-hooks/git-guard.py).
GIT_MATCHER = "^(Bash|exec_command|shell_command|shell|local_shell)$"
# SessionStart sources (startup, resume, clear, compact, fork); a fork inherits its history.
SESSION_MATCHER = "startup|resume|clear|compact"
HOOK_LIST = [(event, filename, matcher) for event, (filename, matcher) in HOOKS.items()]
HOOK_LIST.append(("PreToolUse", "git-guard.py", GIT_MATCHER))
# Measurement: Stop flushes the last turn's orchestrator_prompt event; SubagentStop
# logs one subagent_stop event per finished subagent (both documented Codex events).
HOOK_LIST.append(("Stop", "delegation-warn.py", None))
HOOK_LIST.append(("SubagentStop", "subagent-log.py", None))
# Delivers the orchestration rule as SessionStart additionalContext only while the
# orchestration layer is active (VAULT_ORCH, see orch_gate.py); it is no longer part
# of the static developer_instructions in config.toml.
HOOK_LIST.append(("SessionStart", "orchestration-context.py", SESSION_MATCHER))
# The memory profile installs this one entry only: the same script delivers the vault
# pointer ("read AGENTS.md first") in recognised folders whatever the profile; the
# orchestration rule inside it stays off there because the gate is not active.
POINTER_HOOK = HOOK_LIST[-1]
MEMORY_HOOK_LIST = [POINTER_HOOK]
EFFORTS = {"none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"}
_SAFE_ARG = re.compile(r"[A-Za-z0-9_./:~+-]+")


def _short_path(path: str) -> str:
    """Return the Windows 8.3 short form of path, or path itself when unavailable."""
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(32768)
        size = ctypes.windll.kernel32.GetShortPathNameW(path, buf, len(buf))
    except (AttributeError, ImportError, OSError):
        return path
    return buf.value if 0 < size < len(buf) else path


def _windows_arg(arg: str, short: bool = False) -> str:
    """Quote only when needed; a space-free (short) path stays bare.

    Codex's Windows hook runner exits 1 when the command starts with a quoted
    executable under Program Files (#73), so spaces are avoided via 8.3 names.
    """
    if short and " " in arg:
        arg = _short_path(arg)
    return subprocess.list2cmdline([arg])


def _command(script: Path) -> str:
    executable, target = str(Path(sys.executable).resolve()), str(script.resolve())
    if sys.platform == "win32":
        return f"{_windows_arg(executable, short=True)} {_windows_arg(target)}"
    return f"{shlex.quote(executable)} {shlex.quote(target)}"


def _load_json(path: Path) -> dict | None:
    if not path.exists():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _upsert_hook(settings: dict, event: str, filename: str, matcher: str | None) -> bool:
    """Update our existing command in place, or append it while preserving others."""
    command = _command(HOOKS_DIR / filename)
    hooks = settings.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise ValueError("hooks.json 'hooks' member must be an object")
    entries = hooks.setdefault(event, [])
    if not isinstance(entries, list):
        raise ValueError(f"hooks.json {event!r} member must be an array")
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("hooks"), list):
            continue
        for handler in entry["hooks"]:
            if isinstance(handler, dict) and filename in str(handler.get("command", "")):
                changed = handler.get("type") != "command" or handler.get("command") != command
                handler["type"] = "command"
                handler["command"] = command
                if "commandWindows" in handler and handler["commandWindows"] != command:
                    handler["commandWindows"] = command
                    changed = True
                if matcher is not None and entry.get("matcher") != matcher:
                    entry["matcher"] = matcher
                    changed = True
                return changed
    entry = {"hooks": [{"type": "command", "command": command}]}
    if matcher is not None:
        entry["matcher"] = matcher
    entries.append(entry)
    return True


def merge(settings: dict, hook_list=None) -> tuple[dict, bool]:
    """Return settings with Codex hooks installed, preserving unrelated entries.
    hook_list defaults to every engine hook (MEMORY_HOOK_LIST for the memory profile)."""
    changed = False
    for event, filename, matcher in (HOOK_LIST if hook_list is None else hook_list):
        changed = _upsert_hook(settings, event, filename, matcher) or changed
    return settings, changed


def _backup(path: Path) -> Path | None:
    if not path.exists():
        return None
    stamp = datetime.date.today().strftime("%Y%m%d")
    candidate = path.with_name(f"{path.name}.bak-{stamp}")
    suffix = 1
    while candidate.exists():
        suffix += 1
        candidate = path.with_name(f"{path.name}.bak-{stamp}-{suffix}")
    shutil.copy2(path, candidate)
    return candidate


def _agent_plan(source: Path, target: Path) -> tuple[str, bytes]:
    """(state, content to install). The state is "missing", "same" (nothing to write),
    "old" (the engine's file, to refresh) or "custom" (the user's). In a worker profile
    model and model_reasoning_effort are settings: values the person changed are part
    of the content to install."""
    content = source.read_bytes()
    if not target.exists():
        return "missing", content
    current = target.read_bytes().replace(b"\r\n", b"\n")
    shipped = content.replace(b"\r\n", b"\n")
    if current == shipped:
        return "same", content
    import onboarding  # lazy: shares Claude's git-history check for earlier shipped versions
    if source.name == "SKILL.md":  # skills compare as whole files
        rel = f"tools/codex-skills/{source.parent.name}/{source.name}"
        old = onboarding._blob_id(current) in onboarding._shipped_blob_ids(rel)
        return ("old" if old else "custom"), content
    versions = onboarding._matching_versions(
        current, f"tools/codex-agents/{source.name}", source,
        lambda text: codex_profiles.split_settings(text)[0])
    if not versions:
        return "custom", content
    wanted = codex_profiles.keep_changed(
        shipped.decode("utf-8"), current.decode("utf-8"), versions).encode("utf-8")
    if current == wanted:
        return "same", wanted
    return "old", content if wanted == shipped else wanted


def _agent_state(source: Path, target: Path) -> str:
    return _agent_plan(source, target)[0]


def _worker_files(agents_dir: Path) -> list[tuple[Path, Path]]:
    return [(p, agents_dir / p.name) for p in sorted(AGENTS_DIR.glob("worker-*.toml"))]


def skill_files(agents_dir: Path) -> list[tuple[Path, Path]]:
    """(source, target) per shipped Codex skill. The target is in the `skills` folder
    next to agents_dir, so by default <CODEX_HOME>/skills/<name>/SKILL.md."""
    return [(p, agents_dir.parent / "skills" / p.parent.name / p.name)
            for p in sorted(SKILLS_DIR.glob("*/SKILL.md"))]


def _label(source: Path) -> str:
    return f"skill {source.parent.name}" if source.name == "SKILL.md" else source.name


def _kind(path: Path) -> str:
    return "skill" if path.name == "SKILL.md" else "worker"


def refreshable_workers(agents_dir: Path | None = None) -> list[str]:
    """Names of shipped worker profiles and skills ("skill <name>") that `update` may
    write: missing, or an unedited earlier shipped version. Empty unless the agents dir
    already holds at least one shipped worker (Codex counts as set up for workers only
    then); customized files are never listed."""
    agents_dir = agents_dir or (codex_home() / "agents")
    workers = [(s, _agent_state(s, t)) for s, t in _worker_files(agents_dir)]
    if all(st == "missing" for _s, st in workers):
        return []
    states = workers + [(s, _agent_state(s, t)) for s, t in skill_files(agents_dir)]
    return [_label(s) for s, st in states if st in ("missing", "old")]


def _install_agents(agents_dir: Path) -> tuple[list[Path], list[Path], list[Path]]:
    installed, skipped, updated = [], [], []
    agents_dir.mkdir(parents=True, exist_ok=True)
    for source, target in _worker_files(agents_dir) + skill_files(agents_dir):
        state, content = _agent_plan(source, target)
        if state == "same":
            continue
        if state == "custom":
            # Do not replace locally edited files: the user may have customized them.
            skipped.append(target)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        (updated if state == "old" else installed).append(target)
    return installed, skipped, updated


def cmd_codex_hooks(args: argparse.Namespace) -> None:
    if getattr(args, "probe_deny", False):
        probe_deny()
        return
    if getattr(args, "ack_deny", False):
        ack_deny()
        return
    try:
        profile_data = g.resolve_data_dir()
    except SystemExit:
        profile_data = None  # no data dir resolves: nothing to read, full as before
    # Memory profile (installed, not the VAULT_ORCH switch): only the vault-pointer hook
    # entry is installed, no worker profiles; --force installs everything anyway.
    memory_mode = (g.read_install_profile(profile_data) == "memory"
                   and not getattr(args, "force", False))
    if args.install and memory_mode and getattr(args, "agents_only", False):
        g.refuse_on_memory_profile(profile_data, "codex-hooks --install --agents-only")
    if args.install:
        g.warn_invalid_profile(profile_data, "codex-hooks --install")
    hooks_path = Path(args.hooks).expanduser() if args.hooks else codex_home() / "hooks.json"
    agents_dir = Path(args.agents_dir).expanduser() if args.agents_dir else codex_home() / "agents"
    agents_only = getattr(args, "agents_only", False)
    merged, hooks_changed = {}, False
    if not agents_only:
        settings = _load_json(hooks_path)
        if settings is None:
            sys.exit(f"codex-hooks: refusing to replace invalid JSON in {hooks_path}")
        merged, hooks_changed = merge(settings, MEMORY_HOOK_LIST if memory_mode else None)
    files = [] if memory_mode else _worker_files(agents_dir) + skill_files(agents_dir)
    states = {s: _agent_state(s, target) for s, target in files}
    pending = {state: [s for s, st in states.items() if st == state]
               for state in ("missing", "old", "custom")}

    if not args.install:
        if not hooks_changed and not any(pending.values()):
            print(f"up to date: {hooks_path}; worker profiles: {agents_dir}")
        else:
            print(f"would update: {hooks_path}" if hooks_changed else f"hooks up to date: {hooks_path}")
            for state, verb in (("missing", "install"), ("old", "update unedited"),
                                ("custom", "keep customized")):
                for kind in ("worker", "skill"):
                    sources = [s for s in pending[state] if _kind(s) == kind]
                    if sources:
                        names = [s.name if kind == "worker" else s.parent.name for s in sources]
                        print(f"  {verb} {kind}s: {', '.join(names)}")
            print("(dry run: pass --install to write missing or managed files)")
        return

    if agents_only:
        pass
    elif hooks_changed:
        backup = _backup(hooks_path)
        if backup:
            print(f"  backup: {backup}")
        hooks_path.parent.mkdir(parents=True, exist_ok=True)
        hooks_path.write_text(json.dumps(merged, indent=2, ensure_ascii=False) + "\n",
                              encoding="utf-8", newline="\n")
        print(f"  installed hooks: {hooks_path}")
        print("  note: Codex skips new or changed hooks until you approve them: "
              "open Codex and run /hooks")
    else:
        print(f"  hooks up to date: {hooks_path}")
    if memory_mode:
        print("  profile memory: only the vault-pointer hook is installed "
              "(no worker profiles or skills)")
        return
    installed, skipped, updated = _install_agents(agents_dir)
    for path in installed:
        print(f"  installed {_kind(path)}: {path}")
    for path in updated:
        print(f"  updated {_kind(path)}: {path}")
    for path in skipped:
        print(f"  kept customized {_kind(path)}: {path}")


def leftovers(hooks_path: Path | None = None, agents_dir: Path | None = None
              ) -> tuple[list[str], list[str]]:
    """(hook entries, worker files) the engine's `codex-hooks --install` put in the
    Codex home and that are still there: "<script> (<event>)" per HOOK_LIST entry found
    in hooks.json (same filename match as the installer), and the shipped worker-*.toml
    names found in the agents dir. Only memory-profile doctor calls this; the memory
    profile installs none of them except the vault-pointer hook (POINTER_HOOK), which is
    not listed."""
    hooks_path = hooks_path or (codex_home() / "hooks.json")
    agents_dir = agents_dir or (codex_home() / "agents")
    settings = _load_json(hooks_path) or {}
    actual = settings.get("hooks", {})
    found = []
    for event, filename, _matcher in HOOK_LIST:
        if (event, filename, _matcher) == POINTER_HOOK:
            continue
        entries = actual.get(event, []) if isinstance(actual, dict) else []
        if any(filename in str(handler.get("command", ""))
               for entry in entries if isinstance(entry, dict)
               for handler in (entry.get("hooks") if isinstance(entry.get("hooks"), list) else [])
               if isinstance(handler, dict)):
            found.append(f"{filename} ({event})")
    workers = [p.name for p in sorted(AGENTS_DIR.glob("worker-*.toml")) if (agents_dir / p.name).exists()]
    return found, workers


def hooks_status(hooks_path: Path | None = None, hook_list=None) -> tuple[str, str]:
    hooks_path = hooks_path or (codex_home() / "hooks.json")
    settings = _load_json(hooks_path)
    if settings is None:
        return "WARN", f"Codex hooks.json is not valid JSON ({hooks_path})"
    actual = settings.get("hooks", {})
    for event, filename, matcher in (HOOK_LIST if hook_list is None else hook_list):
        expected_command = _command(HOOKS_DIR / filename)
        entries = actual.get(event, []) if isinstance(actual, dict) else []
        found = any(filename in str(handler.get("command", ""))
                    and handler.get("command") == expected_command
                    and handler.get("commandWindows", expected_command) == expected_command
                    and (matcher is None or entry.get("matcher") == matcher)
                    for entry in entries if isinstance(entry, dict)
                    for handler in entry.get("hooks", []) if isinstance(handler, dict))
        if not found:
            return "WARN", (f"Codex {filename} hook missing or stale in {hooks_path}; "
                             f"run `{g.update_all_command()}` (or `graph.py codex-hooks --install`)")
    return "OK", f"Codex hooks.json matches the engine templates (file check only; live firing is not verified; approval is checked on the next line) ({hooks_path})"

# --- Codex hook trust -------------------------------------------------------------
# Codex runs a hook only after the user approves it (`/hooks` in Codex). Approval is
# stored in <CODEX_HOME>/config.toml as
#   [hooks.state.'<hooks.json path>:<event, snake_case>:<group index>:<handler index>']
#   trusted_hash = "sha256:<hex>"
# The hash is sha256 of the compact JSON (object keys sorted, arrays in order) of
# {event_name, matcher (only when set), hooks: [handler]}, where the handler holds
# type, command, timeout (default 600), async (default false) and, when set,
# commandWindows / statusMessage. Reproduced exactly for all 7 hooks of a real Codex
# 0.177 install (the format is not documented; a future Codex may change it, in which
# case doctor reports "differs", never a wrong OK).
EVENT_LABELS = {"PreToolUse": "pre_tool_use", "PostToolUse": "post_tool_use",
                "UserPromptSubmit": "user_prompt_submit", "SessionStart": "session_start",
                "Stop": "stop", "SubagentStop": "subagent_stop"}


def _canonical(value):
    if isinstance(value, dict):
        return {k: _canonical(value[k]) for k in sorted(value)}
    if isinstance(value, list):
        return [_canonical(v) for v in value]
    return value


def hook_trust_hash(event: str, entry: dict, handler: dict) -> str:
    """The trusted_hash Codex records for one hook handler of hooks.json."""
    spec = {"type": "command", "command": handler.get("command"),
            "timeout": handler.get("timeout", 600), "async": bool(handler.get("async", False))}
    for src, dst in (("commandWindows", "commandWindows"), ("statusMessage", "statusMessage")):
        if handler.get(src) is not None:
            spec[dst] = handler[src]
    identity = {"event_name": EVENT_LABELS.get(event, event), "hooks": [spec]}
    if entry.get("matcher") is not None:
        identity["matcher"] = entry["matcher"]
    blob = json.dumps(_canonical(identity), separators=(",", ":"), ensure_ascii=False)
    return "sha256:" + hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _norm_key(key: str) -> str:
    key = key.replace("\\", "/")
    if key.startswith("//?/"):
        key = key[4:]
    return key.lower() if sys.platform == "win32" else key


def _trust_entries(config_path: Path) -> dict[str, str] | None:
    """normalized key -> trusted_hash from config.toml; None if it cannot be read."""
    try:
        import tomllib
    except ImportError:
        return None
    if not config_path.exists():
        return {}
    try:
        data = tomllib.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return None
    state = data.get("hooks", {}).get("state", {}) if isinstance(data.get("hooks"), dict) else {}
    if not isinstance(state, dict):
        return {}
    return {_norm_key(k): v.get("trusted_hash") for k, v in state.items()
            if isinstance(v, dict) and isinstance(v.get("trusted_hash"), str)}


def untrusted_hooks(hooks_path: Path | None = None, config_path: Path | None = None,
                    hook_list=None) -> list[tuple[str, str]] | None:
    """(hook file, "no trust entry" | "changed since approval") for each engine hook
    in hooks.json that Codex has not approved; None when this cannot be determined
    (config.toml unreadable, no tomllib, hooks.json unreadable). Hooks missing from
    hooks.json are not listed (hooks_status reports those)."""
    hooks_path = hooks_path or (codex_home() / "hooks.json")
    config_path = config_path or (codex_home() / "config.toml")
    settings = _load_json(hooks_path)
    entries = _trust_entries(config_path)
    if not settings or entries is None:
        return None
    actual = settings.get("hooks", {})
    result: list[tuple[str, str]] = []
    for event, filename, _matcher in (HOOK_LIST if hook_list is None else hook_list):
        groups = actual.get(event, []) if isinstance(actual, dict) else []
        for gi, entry in enumerate(groups if isinstance(groups, list) else []):
            handlers = entry.get("hooks", []) if isinstance(entry, dict) else []
            for hi, handler in enumerate(handlers if isinstance(handlers, list) else []):
                if not isinstance(handler, dict) or filename not in str(handler.get("command", "")):
                    continue
                key = _norm_key(f"{hooks_path}:{EVENT_LABELS[event]}:{gi}:{hi}")
                recorded = entries.get(key)
                if recorded is None:
                    result.append((f"{filename} ({event})", "no trust entry"))
                elif recorded != hook_trust_hash(event, entry, handler):
                    result.append((f"{filename} ({event})", "changed since approval"))
    return result


def trust_status(hooks_path: Path | None = None, config_path: Path | None = None,
                 hook_list=None) -> tuple[str, str]:
    """Doctor line for Codex's per-hook approval of the engine hooks."""
    try:
        missing = untrusted_hooks(hooks_path, config_path, hook_list)
    except Exception:  # a doctor line must never crash
        missing = None
    if missing is None:
        return "INFO", ("Codex hook trust could not be verified (config.toml unreadable or "
                        "Python < 3.11); approve new or changed hooks with /hooks inside Codex")
    if missing:
        names = ", ".join(f"{name}: {why}" for name, why in missing)
        return "WARN", (f"Codex has not approved these engine hooks, so it skips them "
                        f"({names}); manual: open Codex and approve them with /hooks")
    return "OK", ("all engine Codex hooks in hooks.json are approved in config.toml "
                  "(hash match; a Codex format change would show as 'changed')")


def pointer_hook_warning(hooks_path: Path | None = None,
                         config_path: Path | None = None) -> str | None:
    """One line when Codex will skip the vault-pointer hook because it is not approved
    (so Codex sessions start without the vault pointer); None when it is approved, not
    installed, or approval cannot be determined. Never raises. Shown by `context` and
    `codex-worker`, outside `doctor`."""
    try:
        home = codex_home()
        if hooks_path is None and not home.is_dir():
            return None
        pending = untrusted_hooks(hooks_path, config_path, MEMORY_HOOK_LIST)
    except Exception:
        return None
    if not pending:
        return None
    why = "; ".join(f"{name}: {reason}" for name, reason in pending)
    return (f"Codex has not approved the vault-pointer hook ({why}), so Codex starts "
            f"sessions without the vault pointer; fix: open Codex and run /hooks")


def _root_toml_values(path: Path) -> dict[str, str]:
    """Read string-valued root TOML settings without a third-party dependency."""
    values: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return values
    for line in lines:
        if line.lstrip().startswith("["):
            break
        match = re.match(r"^\s*(model|model_reasoning_effort)\s*=\s*(['\"])(.*?)\2\s*(?:#.*)?$", line)
        if match:
            values[match.group(1)] = match.group(3)
    return values


def model_status(config_path: Path | None = None) -> tuple[str, str]:
    """Check that Codex has explicit, syntactically valid model and effort values.

    The engine has no authoritative per-user preferred Codex model, so this check
    cannot decide whether a valid model is current or the user's chosen one.
    """
    config_path = config_path or (codex_home() / "config.toml")
    values = _root_toml_values(config_path)
    model, effort = values.get("model"), values.get("model_reasoning_effort")
    if not model or not effort or effort not in EFFORTS:
        return "WARN", (f"Codex model/reasoning effort is missing or invalid in {config_path}; "
                         "manual: set the top-level model and model_reasoning_effort "
                         "(the engine does not choose them)")
    return "OK", (f"Codex model and reasoning effort are explicitly configured "
                   f"({model}, {effort}); preferred-model drift is not checked")


def skill_leftovers(agents_dir: Path | None = None) -> list[str]:
    """Names of shipped Codex skills still installed. Only shipped versions count: a
    skill of the same name that the user wrote or edited is theirs."""
    agents_dir = agents_dir or (codex_home() / "agents")
    return [source.parent.name for source, target in skill_files(agents_dir)
            if _agent_state(source, target) in ("same", "old")]


def workers_status(agents_dir: Path | None = None) -> tuple[str, str]:
    agents_dir = agents_dir or (codex_home() / "agents")
    expected = _worker_files(agents_dir) + skill_files(agents_dir)
    if not expected:
        return "OK", "no Codex worker profiles are shipped"
    stale, edited = [], []
    for source, target in expected:
        state = _agent_state(source, target)  # same test the updater uses
        if state == "missing":
            stale.append(f"{_label(source)} missing")
        elif state == "old":
            stale.append(f"{_label(source)} differs")
        elif state == "custom":
            edited.append(_label(source))
    if stale:
        extra = (f"; also edited by you and kept by update: {', '.join(edited)}" if edited else "")
        return "WARN", (f"Codex worker profiles missing or out of date in {agents_dir}: "
                         f"{', '.join(stale)}; run `{g.update_all_command()}` (refreshes unedited "
                         f"files, keeps customized ones; manual: review customized ones "
                         f"against {AGENTS_DIR}){extra}")
    if edited:
        used = ("the guard and the wrapper use the installed model and effort, rule text comes "
                "from the engine; " if any(name.endswith(".toml") for name in edited) else "")
        return "INFO", (f"Codex worker profiles edited by you, kept by update (not a fault): "
                         f"{', '.join(edited)} in {agents_dir}; {used}to get the shipped version back, "
                         f"delete the file and run `{g.update_all_command()}` "
                         f"(compare with {AGENTS_DIR} first)")
    return "OK", f"Codex worker profiles match engine templates ({agents_dir})"


def statuses(hooks_path: Path | None = None, config_path: Path | None = None,
             agents_dir: Path | None = None) -> list[tuple[str, str]]:
    return [hooks_status(hooks_path), model_status(config_path), workers_status(agents_dir)]


def login_status(executable: str = "codex", home: Path | None = None) -> tuple[str, str]:
    """("OK"|"WARN", message): `codex login status` (exit 0 = logged in); when the
    command cannot run, fall back to the presence of <codex home>/auth.json."""
    home = home or codex_home()
    try:
        out = subprocess.run([executable, "login", "status"], capture_output=True, text=True,
                             encoding="utf-8", timeout=30)
    except (OSError, subprocess.SubprocessError):
        if (home / "auth.json").is_file():
            return "OK", f"Codex login: auth file present ({home / 'auth.json'}; `codex login status` did not run)"
        return "WARN", "Codex login status unknown (`codex login status` did not run, no auth.json); manual: run `codex login`"
    text = ((out.stdout or "") + (out.stderr or "")).strip().splitlines()
    detail = text[-1] if text else ""
    if out.returncode == 0:
        return "OK", f"Codex login: {detail or 'logged in'}"
    return "WARN", f"Codex is not logged in ({detail or 'codex login status failed'}); manual: run `codex login`"


def sandbox_status(config_path: Path | None = None, windows: bool | None = None) -> tuple[str, str]:
    """Static check for the codex-worker's `-s workspace-write` run in a linked worktree.
    Whether the sandbox can really write there is only known by running Codex, which doctor
    never does; what is checkable: on Windows the sandbox needs a `[windows] sandbox` setting
    (the wrapper does not pass --ignore-user-config for that reason), and any
    `writable_roots` in config.toml are listed."""
    config_path = config_path or (codex_home() / "config.toml")
    windows = sys.platform == "win32" if windows is None else windows
    try:
        text = config_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        text = ""
    roots = re.search(r"^\s*writable_roots\s*=\s*\[(.*?)\]", text, re.M | re.S)
    extra = f"; extra writable_roots: {' '.join(roots.group(1).split())}" if roots and roots.group(1).strip() else ""
    if windows:
        if re.search(r"^\[windows\][^\[]*^\s*sandbox\s*=", text, re.M | re.S):
            return "INFO", (f"Codex workspace-write sandbox: [windows] sandbox is set in {config_path}{extra}; "
                            "write access to a linked worktree is not run-tested (the wrapper commits itself "
                            "because the worktree's git metadata is outside the writable root)")
        return "WARN", (f"Codex config {config_path} has no [windows] sandbox setting; the workspace-write "
                        f"sandbox may not write into a worktree on Windows; manual: set `[windows]` "
                        f"`sandbox = \"unelevated\"`{extra}")
    return "INFO", ("Codex workspace-write access to a linked worktree is not statically checkable "
                    f"(no probe is run){extra}; the wrapper passes -s workspace-write and commits itself")


def effort_status(config_path: Path | None = None) -> tuple[str, str] | None:
    """INFO when config.toml's model_reasoning_effort differs from the default worker
    profile's (worker-medium, effective: installed next to the config, else shipped);
    None when equal or either is unreadable."""
    config_path = config_path or (codex_home() / "config.toml")
    wanted = codex_profiles.effective(
        "worker-medium", _root_toml_values(AGENTS_DIR / "worker-medium.toml"),
        config_path.parent).get("model_reasoning_effort")
    actual = _root_toml_values(config_path).get("model_reasoning_effort")
    if not wanted or not actual or wanted == actual:
        return None
    return "INFO", (f"Codex config.toml model_reasoning_effort={actual} differs from the default "
                    f"worker profile (worker-medium: {wanted}); workers use the profile's value")


def shim_status(executable: str) -> tuple[str, str] | None:
    """On Windows, codex-worker bypasses an npm `.cmd` shim; OK when its node and JS entry
    resolve, WARN otherwise. None for any other executable."""
    import codex_worker
    if not codex_worker.is_cmd_shim(executable):
        return None
    try:
        node, entry = codex_worker.resolve_shim(executable)
    except codex_worker.WorkerError as exc:
        return "WARN", f"Codex shim {executable} cannot be bypassed by codex-worker: {exc}"
    return "OK", f"Codex shim {executable}: codex-worker runs {Path(node).name} {Path(entry).name} directly"


def cli_statuses(executable: str | None, config_path: Path | None = None,
                 home: Path | None = None) -> list[tuple[str, str]]:
    """Codex CLI lines for `doctor`: one INFO and nothing else when `codex` is not installed."""
    if not executable:
        return [("INFO", "Codex CLI not installed: Codex checks (version, login, sandbox, effort) skipped")]
    version = codex_version(executable)
    out = [("OK", f"Codex CLI: {version}") if version
           else ("WARN", f"Codex CLI found at {executable} but `--version` failed; manual: reinstall Codex")]
    shim = shim_status(executable)
    if shim:
        out.append(shim)
    out.append(login_status(executable, home))
    out.append(sandbox_status(config_path))
    effort = effort_status(config_path)
    if effort:
        out.append(effort)
    return out


def rules_status(rules_path: Path | None = None) -> tuple[str, str]:
    """("OK"|"WARN", message) for `doctor`: the user's Codex rules must forbid
    `gh pr merge` and prompt (or forbid) `git merge`; the strictest rule wins, so a
    broad allow rule is fine next to them (decision 0008: the user merges PRs)."""
    rules_path = rules_path or (codex_home() / "rules" / "default.rules")
    try:
        text = rules_path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError):
        return "OK", f"no Codex rules file to check ({rules_path})"
    lines = [ln for ln in text.splitlines() if ln.lstrip().startswith("prefix_rule(")]

    def covered(pattern: str, decisions: tuple[str, ...]) -> bool:
        return any(pattern in ln and any(f'decision="{d}"' in ln for d in decisions)
                   for ln in lines)

    missing = []
    if not covered('"gh", "pr", "merge"', ("forbidden",)):
        missing.append('prefix_rule(pattern=["gh", "pr", "merge"], decision="forbidden", '
                       'justification="user merges PRs")')
    if not covered('"git", "merge"', ("prompt", "forbidden")):
        missing.append('prefix_rule(pattern=["git", "merge"], decision="prompt", '
                       'justification="merge requires user approval")')
    if missing:
        return "WARN", (f"Codex rules {rules_path} do not stop the agent from merging; add "
                        "outside the vault-engine block: " + " ".join(missing))
    return "OK", f"Codex rules forbid gh pr merge and prompt for git merge ({rules_path})"


# --- PreToolUse deny probe ---------------------------------------------------------------

TESTED_KEY = "codex_deny_tested_version"  # in <data>/.graph/machine.json (gitignored)
RESULT_KEY = "codex_deny_tested_result"
PROBE_TIMEOUT = 240
PROBE_MATCHER = ("^(Write|Edit|apply_patch|Bash|shell|shell_command|local_shell|exec_command"
                 "|exec)$")
PROBE_PROMPT = "create probe.txt with content x"
BYPASS_FLAG = "--dangerously-bypass-hook-trust"
PROBE_HOOK = (
    "import json, sys\n"
    "from pathlib import Path\n"
    "try:\n"
    '    name = str(json.load(sys.stdin).get("tool_name") or "unknown")\n'
    "except Exception:\n"
    '    name = "unknown"\n'
    'Path(__file__).with_name("fired.log").write_text(name, encoding="utf-8")\n'
    'print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", '
    '"permissionDecision": "deny", "permissionDecisionReason": "vault-engine deny probe"}}))\n'
)
def codex_version(executable: str = "codex") -> str | None:
    """Output of `codex --version`, or None when it cannot be run."""
    try:
        out = subprocess.run([executable, "--version"], capture_output=True, text=True,
                             encoding="utf-8", timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    text = (out.stdout or "").strip()
    return text if out.returncode == 0 and text else None


def _machine_file(data: Path | None = None) -> Path | None:
    try:
        data = data or g.resolve_data_dir()
    except SystemExit:
        return None
    return data / ".graph" / "machine.json"


def _load_machine(path: Path) -> dict:
    try:
        loaded = g.load_state_json(path)
    except OSError:
        return {}
    return loaded if isinstance(loaded, dict) else {}


def tested_version(data: Path | None = None) -> str | None:
    path = _machine_file(data)
    value = _load_machine(path).get(TESTED_KEY) if path else None
    return value if isinstance(value, str) and value else None


def tested_result(data: Path | None = None) -> str | None:
    path = _machine_file(data)
    value = _load_machine(path).get(RESULT_KEY) if path else None
    return value if isinstance(value, str) and value else None


def record_tested_version(version: str, data: Path | None = None,
                          result: str | None = None) -> bool:
    path = _machine_file(data)
    if path is None or not path.parent.parent.is_dir():
        return False
    machine = _load_machine(path)
    machine[TESTED_KEY] = version
    if result:
        machine[RESULT_KEY] = result
    else:
        machine.pop(RESULT_KEY, None)
    path.parent.mkdir(parents=True, exist_ok=True)
    g.atomic_write_text(path, json.dumps(machine, indent=2, ensure_ascii=False) + "\n")
    return True


def deny_retest_status(executable: str = "codex", data: Path | None = None) -> tuple[str, str] | None:
    """INFO when the installed Codex CLI differs from the version the deny probe last
    ran on or acknowledged (or nothing was recorded); None when it matches or codex
    cannot run."""
    version = codex_version(executable)
    recorded = tested_version(data)
    if version is None or recorded == version:
        return None
    last = (f"last deny check: {recorded} = {tested_result(data) or 'unknown'}"
            if recorded else "no deny check recorded")
    return "INFO", (f"Codex CLI changed ({last}); PreToolUse deny unverified on {version} "
                    "- run codex-hooks --probe-deny, or --ack-deny to dismiss")


def ack_deny(executable: str | None = None, data: Path | None = None) -> str:
    """Record the current Codex version as acknowledged without running the probe.
    Returns "acknowledged" or "skipped"."""
    executable = executable or shutil.which("codex")
    version = codex_version(executable) if executable else None
    if not version:
        print("codex-hooks --ack-deny: codex not found or version unknown; nothing recorded")
        return "skipped"
    if not record_tested_version(version, data, "acknowledged"):
        print("codex-hooks --ack-deny: no data dir to record in; nothing recorded")
        return "skipped"
    print(f"codex-hooks --ack-deny: recorded {TESTED_KEY}={version}, "
          f"{RESULT_KEY}=acknowledged in machine.json")
    return "acknowledged"


def _supports_flag(executable: str, flag: str) -> bool:
    try:
        out = subprocess.run([executable, "exec", "--help"], capture_output=True, text=True,
                             encoding="utf-8", timeout=30)
    except (OSError, subprocess.SubprocessError):
        return False
    return out.returncode == 0 and flag in f"{out.stdout or ''}{out.stderr or ''}"


def _supports_bypass_flag(executable: str) -> bool:
    return _supports_flag(executable, BYPASS_FLAG)


PROBE_DIR_MARKER = "vault-engine-probe-"
_PROJECT_HEADER = re.compile(
    r"""^\s*\[\s*projects\s*\.\s*(?:'([^']*)'|"((?:[^"\\]|\\.)*)")\s*\]\s*(?:#.*)?$""")


def _norm_path(value: str) -> str:
    value = value.replace("\\\\?\\", "").replace("/", "\\")
    return value.rstrip("\\").lower()


def remove_probe_trust(config_path: Path, probe_dirs: tuple[str, ...] = ()) -> list[str]:
    """Drop `[projects.'<dir>']` tables that `codex exec --trust` left in config.toml for
    this probe's dirs (any spelling) or any stale `vault-engine-probe-*` dir. Only those
    tables (header + key lines) are removed; every other byte is kept. Returns the removed
    paths; a missing/unreadable config is a no-op."""
    try:
        raw = config_path.read_bytes()
        text = raw.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return []
    wanted = {_norm_path(d) for d in probe_dirs if d}
    lines = re.split(r"(?<=\n)", text)
    if lines and lines[-1] == "":
        lines.pop()

    def header_path(line: str) -> str | None:
        m = _PROJECT_HEADER.match(line.rstrip("\r\n"))
        if not m:
            return None
        if m.group(1) is not None:
            return m.group(1)
        return re.sub(r"\\(.)", r"\1", m.group(2))

    out: list[str] = []
    removed: list[str] = []
    i = 0
    while i < len(lines):
        path = header_path(lines[i])
        if path is None or not (PROBE_DIR_MARKER in path or _norm_path(path) in wanted):
            out.append(lines[i])
            i += 1
            continue
        removed.append(path)
        j = i + 1
        end = j
        while j < len(lines) and not lines[j].lstrip().startswith("["):
            stripped = lines[j].strip()
            if stripped and not stripped.startswith("#"):
                end = j + 1
            elif not stripped and end == j:
                end = j + 1  # blank lines directly after the table's keys
            elif stripped.startswith("#"):
                break
            j += 1
        i = end
    if removed:
        tmp = config_path.with_name(config_path.name + ".probe-tmp")
        try:
            tmp.write_bytes("".join(out).encode("utf-8"))
            tmp.replace(config_path)
        except OSError:
            tmp.unlink(missing_ok=True)
            return []
    return removed


def _tail(*chunks: str | None, lines: int = 5, width: int = 200) -> list[str]:
    rows = [ln.strip()[:width] for c in chunks for ln in (c or "").splitlines() if ln.strip()]
    return rows[-lines:]


def probe_deny(executable: str | None = None, data: Path | None = None,
               timeout: int = PROBE_TIMEOUT) -> str:
    """Run one `codex exec` in a throwaway git dir whose project .codex/hooks.json denies
    file writes; report whether the hook fired and whether the write was blocked.
    Never touches the real Codex config. Returns "enforced", "not-enforced",
    "inconclusive" or "skipped"."""
    executable = executable or shutil.which("codex")
    if not executable:
        print("codex-hooks --probe-deny: codex not found, skipped")
        return "skipped"
    version = codex_version(executable)
    if not _supports_bypass_flag(executable):
        print(f"codex-hooks --probe-deny: this Codex CLI lacks {BYPASS_FLAG}, so project hooks "
              "cannot be probed non-interactively; update Codex "
              f"[{version or 'unknown version'}]")
        if version and record_tested_version(version, data, "inconclusive"):
            print(f"  recorded {TESTED_KEY} and {RESULT_KEY}=inconclusive in machine.json")
        return "inconclusive"
    trust = _supports_flag(executable, "--trust")
    with tempfile.TemporaryDirectory(prefix=PROBE_DIR_MARKER) as tmp:
        work = Path(tmp).resolve()  # long path: the 8.3 form is denied by the sandbox
        try:
            return _probe_in(work, tmp, executable, version, trust, data, timeout)
        finally:
            _cleanup_trust(work, tmp)


def _cleanup_trust(work: Path, tmp: str) -> None:
    removed = remove_probe_trust(codex_home() / "config.toml", (str(work), tmp))
    if removed:
        print(f"  removed {len(removed)} probe trust entr{'y' if len(removed) == 1 else 'ies'} "
              f"from {codex_home() / 'config.toml'}: {', '.join(removed)}")


def _probe_in(work: Path, tmp: str, executable: str, version: str | None, trust: bool,
              data: Path | None, timeout: int) -> str:
    proc = None
    (work / ".codex").mkdir()
    hook = work / "probe-hook.py"
    hook.write_text(PROBE_HOOK, encoding="utf-8", newline="\n")
    hooks = {"hooks": {"PreToolUse": [{
        "matcher": PROBE_MATCHER,
        "hooks": [{"type": "command", "command": _command(hook)}]}]}}
    (work / ".codex" / "hooks.json").write_text(json.dumps(hooks, indent=2) + "\n",
                                                encoding="utf-8", newline="\n")
    try:
        subprocess.run(["git", "init", "-q"], cwd=work, capture_output=True, timeout=60)
        proc = subprocess.run(
            [executable, "exec", *(["--trust"] if trust else []), BYPASS_FLAG,
             "--sandbox", "workspace-write", PROBE_PROMPT],
            cwd=work, capture_output=True, text=True, encoding="utf-8", timeout=timeout)
    except subprocess.TimeoutExpired:
        print(f"codex-hooks --probe-deny: timed out after {timeout}s; nothing recorded")
        return "inconclusive"
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"codex-hooks --probe-deny: could not run ({exc}); nothing recorded")
        return "inconclusive"
    log = work / "fired.log"
    fired = log.exists()
    names = log.read_text(encoding="utf-8", errors="replace").strip() if fired else ""
    blocked = not (work / "probe.txt").exists()
    if fired and blocked:
        result, text = "enforced", f"hook fired (tool: {names or 'unknown'}) and the write was blocked"
    elif fired:
        result, text = "not-enforced", (f"hook fired (tool: {names or 'unknown'}) but Codex still "
                                        "wrote the file (deny NOT enforced)")
    else:
        result, text = "inconclusive", (
            "hook did not fire although hook trust was bypassed, so the matcher probably lacks "
            f"this CLI's real tool names (tried {PROBE_MATCHER}); version recorded as inconclusive")
    print(f"codex-hooks --probe-deny: {text} [{version or 'unknown version'}]")
    if not fired and proc is not None:
        tail = _tail(getattr(proc, "stderr", None), getattr(proc, "stdout", None))
        if tail:
            print("  codex exec output (tail):")
            for ln in tail:
                print(f"    {ln}")
    if version and record_tested_version(version, data, result):
        print(f"  recorded {TESTED_KEY} and {RESULT_KEY}={result} in machine.json")
    return result


def register(sub: argparse._SubParsersAction) -> None:
    parser = sub.add_parser("codex-hooks", help="install Codex context/delegation hooks, worker profiles and skills")
    parser.add_argument("--probe-deny", action="store_true",
                        help="run one throwaway `codex exec` to test whether a PreToolUse deny "
                             "is enforced, and record the Codex version tested")
    parser.add_argument("--ack-deny", action="store_true",
                        help="record the current Codex version as acknowledged (deny unverified) "
                             "without running the probe, to dismiss the doctor INFO line")
    parser.add_argument("--install", action="store_true",
                        help="write hooks.json and missing worker profiles and skills (default: dry run)")
    parser.add_argument("--agents-only", action="store_true",
                        help="leave hooks.json alone and only install/update worker profiles and skills")
    parser.add_argument("--force", action="store_true",
                        help="let --install run even when the vault is on the memory profile")
    parser.add_argument("--hooks", help="hooks.json path (default: <CODEX_HOME>/hooks.json)")
    parser.add_argument("--agents-dir", help="worker directory (default: <CODEX_HOME>/agents)")
    parser.set_defaults(func=cmd_codex_hooks)
