"""`uninstall`: remove what the engine's installers wrote into the user's home.

Default is a dry run that lists every piece it would remove and every piece it keeps,
with the manual step for the latter. `--apply` writes (each edited file is backed up
first, like `user-config --install`). `--orchestration` removes only the orchestration
layer (what `doctor` lists as leftovers under the memory profile); without it the full
install is undone.

A piece is removed only when it is provably the engine's: a hook entry whose command
points at `claude-hooks/<name>.py` / `codex-hooks/<name>.py`, a `statusLine` running the
engine's `statusline.py`, text between the engine's begin/end markers, and worker /
skill files byte-identical to a shipped version (current or earlier). Everything else
(edited files, user hooks, `model`, trust entries, backups, env vars, the engine and
data folders) is never touched, only listed.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

import graph as g
import claude_dirs
import claude_hooks as ch
import codex_hooks as xh
import onboarding
import user_config as uc

# (name, event, scope): scope "orch" = orchestration layer, "memory" = memory layer.
CLAUDE_HOOKS = tuple((n, e, "orch") for n, e, _m in ch.ORCHESTRATION_HOOKS) + (
    ("reinforce-check", "Stop", "memory"), ("git-guard", "PreToolUse", "memory"))
CODEX_HOOKS = tuple((f, e, "memory" if (e, f, m) == xh.POINTER_HOOK else "orch")
                    for e, f, m in xh.HOOK_LIST)


@dataclass
class Plan:
    """What happens to one file: `new` is the replacement bytes, None means delete it."""
    path: Path
    removed: list[str] = field(default_factory=list)
    new: bytes | None = None
    delete: bool = False
    backup: bool = True
    cleanup_dirs: list[Path] = field(default_factory=list)


def _script_re(folder: str, name: str) -> re.Pattern:
    # `claude-hooks/<name>.py` with either slash; also the 8.3 short spelling of the folder.
    stem = re.escape(name if name.endswith(".py") else name + ".py")
    return re.compile(rf"(?:{re.escape(folder)}|{re.escape(folder[:5])}[-\w]*~\d)[/\\]{stem}(?![\w.-])", re.I)


def _json_text(data: dict) -> bytes:
    return (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def _load_object(path: Path) -> tuple[dict | None, str]:
    """(object, "") or (None, reason); a missing file is ({}, "")."""
    if not path.exists():
        return {}, ""
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig") or "{}")
    except (OSError, ValueError) as exc:
        return None, f"cannot read {path} ({exc}); edit it by hand"
    return (value, "") if isinstance(value, dict) else (None, f"{path} is not a JSON object")


def strip_hooks(settings: dict, specs, folder: str, selected: set[str]) -> list[str]:
    """Remove engine hook handlers from settings["hooks"] in place; return
    "<name> (<event>)" per removed piece. Emptied entries, events and the hooks object
    are dropped; user handlers sharing an entry are kept."""
    removed: list[str] = []
    hooks = settings.get("hooks")
    if not isinstance(hooks, dict):
        return removed
    for name, event, scope in specs:
        if scope not in selected:
            continue
        entries = hooks.get(event)
        if not isinstance(entries, list):
            continue
        pattern = _script_re(folder, name)
        hit = False
        for entry in entries:
            handlers = entry.get("hooks") if isinstance(entry, dict) else None
            if not isinstance(handlers, list):
                continue
            kept = [h for h in handlers
                    if not (isinstance(h, dict) and pattern.search(str(h.get("command", ""))))]
            if len(kept) != len(handlers):
                hit = True
                entry["hooks"] = kept
        if hit:
            hooks[event] = [e for e in entries
                            if not (isinstance(e, dict) and e.get("hooks") == [])]
            if not hooks[event]:
                del hooks[event]
            removed.append(f"{name} ({event})")
    if not hooks and removed:
        del settings["hooks"]
    return removed


def plan_claude_settings(claude_dir: Path, selected: set[str], notes: list[str]) -> Plan | None:
    path = claude_dir / "settings.json"
    settings, problem = _load_object(path)
    if settings is None:
        notes.append(problem)
        return None
    removed = strip_hooks(settings, CLAUDE_HOOKS, "claude-hooks", selected)
    line = settings.get("statusLine")
    if "memory" in selected and isinstance(line, dict) and _script_re(
            "claude-hooks", "statusline").search(str(line.get("command", ""))):
        del settings["statusLine"]
        removed.append("statusLine")
    if not removed:
        return None
    if settings.get("model") or settings.get("effortLevel"):
        notes.append(f"`model` / `effortLevel` in {path} (from `models --apply`): "
                     "remove the keys by hand if you want the defaults back")
    return Plan(path, removed, None if not settings else _json_text(settings),
                delete=not settings)


def plan_codex_hooks(home: Path, selected: set[str]) -> Plan | None:
    path = home / "hooks.json"
    settings, problem = _load_object(path)
    if settings is None:
        return Plan(path, [f"ERROR {problem}"], None, backup=False)
    removed = strip_hooks(settings, CODEX_HOOKS, "codex-hooks", selected)
    if not removed:
        return None
    return Plan(path, removed, None if not settings else _json_text(settings),
                delete=not settings)


def unsplice(body: str, begin: str, end: str) -> str | None:
    """Inverse of user_config.splice: body without the marked block (and the blank line
    splice added before it). None when there is no block; ConfigError when unbalanced."""
    lines = body.split("\n")
    begins = [i for i, l in enumerate(lines) if l.strip() == begin]
    ends = [i for i, l in enumerate(lines) if l.strip() == end]
    if not begins and not ends:
        return None
    if len(begins) != 1 or len(ends) != 1 or ends[0] < begins[0]:
        raise uc.ConfigError("unbalanced vault-engine markers; fix them by hand")
    start, stop = begins[0], ends[0]
    rest = lines[:start] + lines[stop + 1:]
    if not any(l.strip() for l in rest[start:]):  # block was last: drop the tail
        rest = rest[:start]
        while rest and not rest[-1].strip():
            rest.pop()
        return "\n".join(rest) + "\n" if rest else ""
    if start and not rest[start - 1].strip() and not rest[start].strip():
        del rest[start]
    return "\n".join(rest)


def _plan_text_file(path: Path, label: str, strip) -> tuple[Plan | None, str]:
    """Plan for removing the marked block from a text file; (None, error) on failure."""
    if not path.is_file():
        return None, ""
    try:
        text, eol, bom = uc._read_target(path)
        new = strip(text)
    except uc.ConfigError as exc:
        return None, f"{label} {path}: {exc}"
    if new is None or new == text:
        return None, ""
    if not new.strip():
        return Plan(path, [label], None, delete=True), ""
    return Plan(path, [label], uc._encode(new, eol, bom)), ""


def remove_instructions(text: str) -> str | None:
    """config.toml text without the engine block inside `developer_instructions`; the
    key goes too when nothing else is in it. Everything else is kept exactly."""
    if uc.tomllib is None:
        raise uc.ConfigError("needs Python 3.11+ (tomllib) to edit config.toml safely")
    try:
        before = uc.tomllib.loads(text)
    except uc.tomllib.TOMLDecodeError as exc:
        raise uc.ConfigError(f"config.toml is not valid TOML: {exc}") from exc
    old = before.get(uc.KEY)
    if not isinstance(old, str):
        return None
    new_value = unsplice(old, uc.BEGIN, uc.END)
    if new_value is None:
        return None
    kind, offset = uc._find_key(text)
    if kind != "key":
        return None
    end = uc._value_end(text, offset)
    expected = dict(before)
    if new_value.strip():
        result = text[:offset] + uc._emit(new_value if new_value.endswith("\n") else new_value + "\n") \
            + text[end:]
        expected[uc.KEY] = new_value if new_value.endswith("\n") else new_value + "\n"
    else:
        line_start = text.rfind("\n", 0, offset) + 1
        line_end = text.find("\n", end)
        line_end = len(text) if line_end < 0 else line_end + 1
        result = text[:line_start] + text[line_end:]
        del expected[uc.KEY]
    try:
        after = uc.tomllib.loads(result)
    except uc.tomllib.TOMLDecodeError as exc:
        raise uc.ConfigError(f"refusing to write invalid TOML: {exc}") from exc
    if after != expected:
        raise uc.ConfigError("config.toml would change beyond developer_instructions; not written")
    return result


def _same_file(dest: Path, source: Path, rel: str) -> bool:
    """Byte-identical (ignoring CRLF) to the shipped file or to an earlier shipped version."""
    try:
        blob = onboarding._blob_id(dest.read_bytes())
        return blob == onboarding._blob_id(source.read_bytes()) \
            or blob in onboarding._shipped_blob_ids(rel)
    except OSError:
        return False


def plan_claude_files(claude_dir: Path, kept: list[str]) -> list[Plan]:
    plans = []
    src_dir = g.ENGINE / "tools" / "claude-agents"
    agents = claude_dir / "agents"
    names = [p.name for p in sorted(src_dir.glob("*.md"))] if src_dir.is_dir() else []
    for name in names + list(onboarding.OBSOLETE_CLAUDE_AGENTS):
        dest = agents / name
        if not dest.is_file():
            continue
        source = src_dir / name
        rel = f"tools/claude-agents/{name}"
        if (source.is_file() and _same_file(dest, source, rel)) or (
                not source.is_file() and onboarding._blob_id(dest.read_bytes())
                in onboarding._shipped_blob_ids(rel)):
            plans.append(Plan(dest, ["worker agent"], None, delete=True, backup=False,
                              cleanup_dirs=[agents]))
        else:
            kept.append(f"{dest}: differs from every shipped version (yours); "
                        "delete it by hand if you no longer want it")
    for src in onboarding._skill_sources():
        dest = claude_dir / "skills" / src.parent.name / "SKILL.md"
        if not dest.is_file():
            continue
        rel = f"tools/claude-skills/{src.parent.name}/SKILL.md"
        if _same_file(dest, src, rel):
            plans.append(Plan(dest, ["skill"], None, delete=True, backup=False,
                              cleanup_dirs=[dest.parent, dest.parent.parent]))
        else:
            kept.append(f"{dest}: edited by you; delete the folder {dest.parent} by hand")
    return plans


def plan_codex_workers(home: Path, kept: list[str]) -> list[Plan]:
    plans = []
    agents = home / "agents"
    files = [(source, agents / source.name, "Codex worker file", [agents])
             for source in sorted(xh.AGENTS_DIR.glob("worker-*.toml"))]
    files += [(source, target, "Codex skill", [target.parent, target.parent.parent])
              for source, target in xh.skill_files(agents)]
    for source, target, label, folders in files:
        state = xh._agent_state(source, target)
        if state in ("same", "old"):
            plans.append(Plan(target, [label], None, delete=True, backup=False,
                              cleanup_dirs=folders))
        elif state == "custom":
            kept.append(f"{target}: edited by you; delete it by hand if you no longer want it")
    return plans


def plan_codex_text(paths: g.Paths | None, home: Path, errors: list[str]) -> list[Plan]:
    plans = []
    for plan, err in (
        _plan_text_file(home / "config.toml", "developer_instructions block", remove_instructions),
        _plan_text_file(home / "rules" / "default.rules", "rules block",
                        lambda t: unsplice(t, uc.BEGIN, uc.END)),
    ):
        if plan:
            plans.append(plan)
        if err:
            errors.append(err)
    return plans


def plan_workspace(paths: g.Paths, errors: list[str]) -> list[Plan]:
    plans = []
    root = paths.data.resolve().parent
    for name in uc.WS_FILES:
        plan, err = _plan_text_file(root / name, f"workspace {name} block",
                                    lambda t: unsplice(t, uc.WS_BEGIN, uc.WS_END))
        if plan:
            plans.append(plan)
        if err:
            errors.append(err)
    return plans


def _manual_notes(paths: g.Paths | None, claude_dirs_: list[Path], home: Path | None) -> list[str]:
    """Things uninstall never touches, listed when they are present."""
    notes = []
    for cdir in claude_dirs_:
        for bak in (sorted(cdir.glob("*.bak*")) + sorted((cdir / "agents").glob("*.bak*"))
                    + sorted((cdir / "skills").glob("*/*.bak*"))):
            notes.append(f"backup file {bak}: delete it by hand when you no longer need it")
        settings, _ = _load_object(cdir / "settings.json")
        src = uc.resolve_source(paths, uc.SETTINGS_SRC) if paths else None
        if settings and src:
            try:
                template = json.loads(src.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                template = {}
            shared = [k for k in template if k in settings and k != "hooks"] \
                if isinstance(template, dict) else []
            if shared:
                notes.append(f"keys merged from the vault's config/claude/settings.json into "
                             f"{cdir / 'settings.json'} ({', '.join(shared)}): remove them by hand")
    if home is not None:
        for bak in sorted(home.rglob("*.bak*")):
            notes.append(f"backup file {bak}: delete it by hand when you no longer need it")
        config = home / "config.toml"
        try:
            text = config.read_text(encoding="utf-8-sig")
        except OSError:
            text = ""
        if re.search(r"^\s*tool_output_token_limit\s*=", text, re.M):
            notes.append(f"`tool_output_token_limit` in {config}: remove the line by hand")
        if re.search(r"^\s*\[hooks\.state", text, re.M):
            notes.append(f"[hooks.state] trust entries in {config}: remove the tables by hand "
                         "(harmless once the hooks are gone)")
    if paths is not None:
        notes += _routing_notes(paths, claude_dirs_)
        notes += _hooks_path_notes(paths)
    notes.append("environment variables (VAULT_DATA, VAULT_ENGINE, CLAUDE_CONFIG_DIR ...): "
                 "remove them from your shell profile or Windows user variables by hand")
    notes.append(f"the engine folder ({g.ENGINE}) and the data folder: delete them by hand "
                 "when you are done")
    notes.append("any hook or agent you added yourself stays where it is")
    return notes


def _routing_notes(paths: g.Paths, claude_dirs_: list[Path]) -> list[str]:
    """CLAUDE.md files holding the `@<data>/AGENTS.md` routing line that `setup` wrote
    (project roots; `setup --user-level` for the Claude config dirs). The marked
    workspace block is removed by uninstall itself; this plain line is not."""
    line = f"@{paths.data.resolve().as_posix()}/AGENTS.md"
    files = [r / "CLAUDE.md" for r in g.project_roots(paths)] + [d / "CLAUDE.md" for d in claude_dirs_]
    notes = []
    for f in dict.fromkeys(files):
        try:
            lines = [l.strip() for l in f.read_text(encoding="utf-8-sig").splitlines()]
        except OSError:
            continue
        if line in lines:
            notes.append(f"routing line `{line}` in {f}: remove it by hand "
                         "(delete the file if nothing else is in it)")
    return notes


def _hooks_path_notes(paths: g.Paths) -> list[str]:
    """The data repo's `core.hooksPath` that `init` pointed at the engine's tools/hooks."""
    try:
        out = subprocess.run(["git", "config", "--local", "core.hooksPath"], cwd=paths.data,
                             capture_output=True, text=True, encoding="utf-8").stdout.strip()
    except OSError:
        return []
    if not out:
        return []
    try:
        same = Path(out).resolve() == (g.ENGINE / "tools" / "hooks").resolve()
    except OSError:
        same = False
    if not same:
        return []
    return [f"core.hooksPath of the data repo points at the engine's tools/hooks: run "
            f"`git -C \"{paths.data}\" config --unset core.hooksPath` before you delete the "
            "engine folder (a missing hooks folder is ignored by git, but the setting is stale)"]


def build(paths: g.Paths | None, selected: set[str]) -> tuple[list[Plan], list[str], list[str]]:
    """(plans, kept notes, errors) for the current machine."""
    plans: list[Plan] = []
    kept: list[str] = []
    errors: list[str] = []
    data = paths.data if paths else None
    dirs = [d for d, _src in claude_dirs.sources(data)]
    for cdir in dirs:
        plan = plan_claude_settings(cdir, selected, kept)
        if plan:
            plans.append(plan)
        plans += plan_claude_files(cdir, kept)
    home = xh.codex_home()
    has_home = home.is_dir()
    if has_home:
        plan = plan_codex_hooks(home, selected)
        if plan:
            plans.append(plan)
        plans += plan_codex_workers(home, kept)
        if "memory" in selected:
            plans += plan_codex_text(paths, home, errors)
    if "memory" in selected and paths is not None:
        plans += plan_workspace(paths, errors)
    for plan in plans:
        for item in plan.removed:
            if item.startswith("ERROR "):
                errors.append(item[6:])
    plans = [p for p in plans if not (p.removed and p.removed[0].startswith("ERROR "))]
    kept += _manual_notes(paths, dirs, home if has_home else None)
    return plans, kept, errors


def apply(plans: list[Plan]) -> list[str]:
    lines = []
    for plan in plans:
        saved = uc.backup(plan.path) if plan.backup else None
        if plan.delete:
            plan.path.unlink()
        else:
            plan.path.write_bytes(plan.new)
        for folder in plan.cleanup_dirs:
            try:
                folder.rmdir()  # only when empty
            except OSError:
                pass
        lines.append(f"removed {', '.join(plan.removed)}: {plan.path}"
                     + (" (file deleted: nothing else was in it)" if plan.delete and plan.backup else "")
                     + (f" (backup: {saved})" if saved else ""))
    return lines


def cmd_uninstall(args: argparse.Namespace) -> None:
    try:
        data = Path(args.data).expanduser().resolve() if args.data else g.resolve_data_dir()
    except SystemExit:
        data = None
    paths = g.Paths(g.ENGINE, data) if data else None
    selected = {"orch"} if args.orchestration else {"orch", "memory"}
    scope = "orchestration layer only" if args.orchestration else "everything the engine installed"
    plans, kept, errors = build(paths, selected)
    verb = "removed" if args.apply else "would remove"
    print(f"uninstall ({scope}){'' if args.apply else ' [dry run]'}")
    if args.apply:
        for line in apply(plans):
            print(line)
    else:
        for plan in plans:
            print(f"{verb} {', '.join(plan.removed)}: {plan.path}")
    if not plans:
        print("nothing to remove")
    if args.orchestration:
        print("kept (memory layer): Claude reinforce-check and git-guard hooks, the statusLine, "
              "the Codex vault-pointer hook, the Codex config blocks and workspace files")
    for line in errors:
        print(f"ERROR {line}")
    print("not touched (do these by hand if you want them gone):")
    for line in kept:
        print(f"  - {line}")
    if not args.apply and plans:
        print("(dry run: pass --apply to write it; edited files are backed up first)")
    sys.exit(1 if errors else 0)


def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("uninstall", help="remove what the engine installed (hooks, worker files, "
                                         "skill, config blocks); dry run by default")
    p.add_argument("--apply", action="store_true",
                   help="write the removal (default: only list); each edited file is backed up")
    p.add_argument("--orchestration", action="store_true",
                   help="remove only the orchestration layer (what doctor lists as leftovers "
                        "under the memory profile) and keep the memory-layer pieces")
    p.add_argument("--data", help="data dir (default: resolve_data_dir())")
    p.set_defaults(func=cmd_uninstall)
