"""Is the orchestration layer active for this session? Stdlib only, no imports
from the rest of the engine, so the standalone hook scripts can load it by path
(tools/claude-hooks/*.py load it the way agent-guard loads model_config) and
graph.py can import it, and so there is one definition of the switch.

Active = the install profile of the data dir (VAULT_DATA, else VAULT_HOME) is
"full" AND the environment variable VAULT_ORCH is not off (off/0/false/no, any
case) AND the folder the session started in is recognised (`in_scope`: a project
root or anything under it, a `machine --map` folder, the data folder, the engine
folder, or a git worktree of those). Everything that can go wrong (no data dir, unreadable config, a corrupt machine.json) counts as
"full" and "not off": orchestration stays active, which is how things behaved
before the switch existed. Cost: a few small JSON reads, no git subprocess, no import of graph.py.

The pure project-folder helpers (project_roots, project_map, longest_prefix_match,
worktree_main_repo ...) live here too; graph.py takes them from this module so
there is one definition. They read machine.json through `state_loader`, which is
silent here and which graph.py replaces with its warning loader.

ORCHESTRATION_PARAGRAPH is the short orchestration rule. It used to be a static
paragraph in AGENTS.md; the SessionStart hook orchestration-context.py injects it
instead, only while orchestration is active."""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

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


def data_dir() -> str | None:
    """Data folder as the hooks see it: the process environment, else the value saved for
    the Windows user. None when neither exists."""
    return data_dir_from_env() or saved_data_dir()


def saved_data_dir() -> str | None:
    """VAULT_DATA (or VAULT_HOME) as saved for the Windows user (what `setx` wrote), or
    None; always None off Windows. Read-only; the same lookup as graph.saved_data_dir for
    processes, like a Codex started from the Start menu, that never saw the variable."""
    try:
        import winreg
    except ImportError:
        return None
    for name in ("VAULT_DATA", "VAULT_HOME"):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
                value, kind = winreg.QueryValueEx(key, name)
        except OSError:
            continue
        value = str(value)
        if kind == getattr(winreg, "REG_EXPAND_SZ", 2):
            value = os.path.expandvars(value)
        if value:
            return os.path.expanduser(value)
    return None


def effective_profile(data) -> str:
    """The profile this session behaves as: "memory" if the install profile is
    memory or VAULT_ORCH is off, else "full"."""
    return "memory" if env_off() else read_profile(data)


# --- project folders (moved from graph.py; duck-typed `paths` has .data, .engine,
# .config_file) -------------------------------------------------------------------

ENGINE = Path(__file__).resolve().parent.parent


def _silent_loader(path, expect: type = dict):
    """Parsed JSON of a state file, or an empty `expect()` on any problem. No output."""
    try:
        text = Path(path).read_text(encoding="utf-8")
        data = json.loads(text) if text.strip() else expect()
    except (OSError, ValueError):
        return expect()
    return data if isinstance(data, expect) else expect()


# graph.py sets this to its own load_state_json (same contract, WARN on stderr for
# a broken file); standalone hooks keep the silent one.
state_loader = _silent_loader


def as_list(value) -> list:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


class GatePaths:
    """The three locations the helpers need, for callers without graph.Paths."""

    def __init__(self, engine, data):
        self.engine = Path(engine)
        self.data = Path(data)

    @property
    def config_file(self) -> Path:
        return self.data / "vault.config.json"


def project_roots(paths) -> list[Path]:
    """Folders whose immediate subfolders are projects. Precedence: the
    per-computer override in <data>/.graph/machine.json (each computer using a
    shared vault has its own paths), then vault.config.json in the data folder
    (kept for backward compatibility -- older vaults set it there), then the
    engine's own parent folder (the common "sibling projects" layout).

    Roots that do not exist on this computer are skipped: an older vault may
    carry another computer's absolute path in the shared config, and that must
    not hide this computer's projects. A source whose roots are all missing
    falls through to the next one."""
    for source in (paths.data / ".graph" / "machine.json", paths.config_file):
        raw = state_loader(source)
        if not raw:
            continue
        roots = raw.get("project_roots") if isinstance(raw, dict) else None
        existing = [p for p in (_as_root(r) for r in as_list(roots)) if p is not None]
        if existing:
            return existing
    return [paths.engine.resolve().parent]


def _as_root(value) -> Path | None:
    """A configured project root as a resolved path, or None if it is not a
    usable folder on this computer."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        path = Path(value).expanduser().resolve()
    except (OSError, RuntimeError, ValueError):
        return None
    return path if path.is_dir() else None


def longest_prefix_match(cwd: str, folders, normcase, sep: str) -> str | None:
    """The entry of `folders` that is `cwd` or an ancestor of it, longest one wins.
    Pure on strings: `normcase`/`sep` come from the caller (os.path.normcase and
    os.sep), so case-insensitive (ntpath) and case-sensitive (posixpath) matching
    can both be tested on any OS."""
    target = normcase(cwd).rstrip(sep) or sep
    best, best_len = None, -1
    for folder in folders:
        norm = normcase(folder).rstrip(sep) or sep
        if target == norm or target.startswith(norm.rstrip(sep) + sep):
            if len(norm) > best_len:
                best, best_len = folder, len(norm)
    return best


def _valid_project_name(value) -> bool:
    return (isinstance(value, str) and bool(value.strip()) and value == value.strip()
            and not any(c in value for c in "/\\") and value not in (".", ".."))


def parse_map_value(value) -> tuple[str, list[str]] | None:
    """(project, also) from a project_map value, or None if malformed. At most one
    `also` is kept (the first valid one, never the project itself)."""
    if isinstance(value, str):
        return (value, []) if _valid_project_name(value) else None
    if isinstance(value, dict) and _valid_project_name(value.get("project")):
        also = [a for a in as_list(value.get("also"))
                if _valid_project_name(a) and a != value["project"]]
        return value["project"], also[:1]
    return None


def project_map(paths) -> dict[str, tuple[str, list[str]]]:
    """Mapped folders on this computer: {absolute folder: (project, also)}. Sources:
    vault.config.json (keys relative to a project root) and <data>/.graph/machine.json
    (relative or absolute keys); machine.json wins when both name the same folder.
    Malformed entries are ignored."""
    roots = project_roots(paths)
    merged: dict[str, tuple[str, str, list[str]]] = {}  # normcase -> (folder, project, also)
    for source in (paths.config_file, paths.data / ".graph" / "machine.json"):
        raw = state_loader(source).get("project_map")
        if not isinstance(raw, dict):
            continue
        for key, value in raw.items():
            parsed = parse_map_value(value)
            if parsed is None or not isinstance(key, str) or not key.strip():
                continue
            if os.path.isabs(key):
                candidates = [Path(key)]
            else:
                candidates = [root / key for root in roots]
            for folder in candidates:
                try:
                    resolved = str(folder.resolve())
                except (OSError, RuntimeError, ValueError):
                    continue
                merged[os.path.normcase(resolved)] = (resolved, *parsed)
    return {folder: (project, also) for folder, project, also in merged.values()}


def worktree_main_repo(cwd: Path) -> Path | None:
    """The main repo folder when `cwd` is inside a linked git worktree: walk up to the
    first `.git` that is a file and read its `gitdir:` line (<main>/.git/worktrees/<name>).
    Reads files only, no git subprocess."""
    for folder in (cwd, *cwd.parents):
        dotgit = folder / ".git"
        try:
            if dotgit.is_dir():
                return None
            if not dotgit.is_file():
                continue
            lines = dotgit.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return None
        match = re.match(r"\s*gitdir:\s*(.+?)\s*$", lines[0] if lines else "")
        if not match:
            return None
        gitdir = Path(match.group(1))
        if not gitdir.is_absolute():
            gitdir = folder / gitdir
        try:
            gitdir = gitdir.resolve()
        except (OSError, RuntimeError, ValueError):
            return None
        if gitdir.parent.name == "worktrees" and gitdir.parent.parent.name == ".git":
            return gitdir.parent.parent.parent
        return None
    return None


# --- folder scope ------------------------------------------------------------------

_EXTENDED_PREFIX = re.compile(r"^[\\/]{2}\?[\\/](UNC[\\/])?", re.I)
_MSYS_DRIVE = re.compile(r"^/(?:cygdrive/)?([A-Za-z])(?=/|$)")


def clean_path_text(raw: str, nt: bool | None = None) -> str:
    r"""Windows spellings of one folder as a plain drive path: strips a `\\?\` (or
    `//?/`) prefix (`\\?\UNC\srv\share` becomes `\\srv\share`) and turns the msys
    form `/c/Dev/x` (also `/cygdrive/c/...`) into `C:/Dev/x`. On other systems the
    text is returned unchanged. Pure on strings; `nt` defaults to os.name == "nt"."""
    if nt is None:
        nt = os.name == "nt"
    text = raw.strip()
    if not nt:
        return text
    match = _EXTENDED_PREFIX.match(text)
    if match:
        text = ("\\\\" if match.group(1) else "") + text[match.end():]
    match = _MSYS_DRIVE.match(text)
    if match:
        text = f"{match.group(1).upper()}:" + (text[match.end():] or "/")
    return text


def normalize_folder(raw) -> Path:
    r"""One canonical Path for a folder given in any spelling: letter case and
    separators do not matter (compare with os.path.normcase), a trailing separator,
    `\\?\` prefix and msys form are removed, and realpath-style resolution folds
    junctions, symlinks and subst/mapped drives into the real folder. Raises on
    empty input."""
    text = clean_path_text(os.fspath(raw))
    if not text or "\0" in text:
        raise ValueError("not a folder path")
    return Path(os.path.realpath(text))


def _inside(folder: Path, parents) -> bool:
    return longest_prefix_match(str(folder), [str(p) for p in parents],
                                os.path.normcase, os.sep) is not None


def _state_broken(path) -> bool:
    """True when the file exists but is not a readable JSON object (an empty file is
    fine). A missing file is normal and is not broken."""
    try:
        if not os.path.exists(path):
            return False
        text = Path(path).read_text(encoding="utf-8")
        return bool(text.strip()) and not isinstance(json.loads(text), dict)
    except (OSError, ValueError):
        return True


def in_scope(start, data=None, engine=None) -> bool:
    """True when the folder a session started in is recognised: a project root
    itself or anything under it, a folder mapped with `machine --map`, the data
    folder, the engine folder, or a git worktree of any of these (a worktree is
    resolved to its main repo). An unrelated folder is False. An unresolvable or
    empty folder, an unresolvable data folder (the user's roots and map cannot be
    known), an unreadable or corrupt machine.json / vault.config.json, or any error,
    is True (fail open, like `active`)."""
    try:
        if start is None or not os.fspath(start).strip():
            return True
        folder = normalize_folder(start)
        if data is None:
            data = data_dir_from_env()
        if not data:
            return True
        engine_dir = Path(os.path.realpath(engine or ENGINE))
        known = [engine_dir]
        known.append(Path(os.path.realpath(os.path.expanduser(os.fspath(data)))))
        paths = GatePaths(engine_dir, known[-1])
        if _state_broken(paths.data / ".graph" / "machine.json") or _state_broken(paths.config_file):
            return True
        known.extend(project_roots(paths))
        known.extend(Path(f) for f in project_map(paths))
        candidates = [folder]
        main = worktree_main_repo(folder)
        if main is not None:
            candidates.append(Path(os.path.realpath(main)))
        return any(_inside(c, known) for c in candidates)
    except Exception:
        return True


# --- where the session started ---------------------------------------------------

def _text(value) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def claude_start(payload=None) -> str | None:
    """Claude hooks: CLAUDE_PROJECT_DIR (the folder the session started in; it stays
    put after `cd`), else the stdin `cwd`, else the process cwd. The env var wins
    whenever it is set because stdin `cwd` drifts after a `cd`."""
    env = _text(os.environ.get("CLAUDE_PROJECT_DIR"))
    if env:
        return env
    cwd = _text(payload.get("cwd")) if isinstance(payload, dict) else None
    return cwd or _getcwd()


def statusline_start(payload=None) -> str | None:
    """Claude statusline: stdin `workspace.project_dir`, or None when absent (callers
    then treat the folder as unresolvable, which `in_scope` counts as inside)."""
    workspace = payload.get("workspace") if isinstance(payload, dict) else None
    return _text(workspace.get("project_dir")) if isinstance(workspace, dict) else None


def codex_start(payload=None) -> str | None:
    """Codex hooks: stdin `cwd` (the session's working folder), else the process cwd."""
    cwd = _text(payload.get("cwd")) if isinstance(payload, dict) else None
    return cwd or _getcwd()


def _getcwd() -> str | None:
    try:
        return os.getcwd()
    except OSError:
        return None


def active(data=None, start=None) -> bool:
    """True if orchestration is active here: profile full, VAULT_ORCH not off, and
    the session's start folder in scope. `data` defaults to the env data dir; `start`
    defaults to `claude_start()` (CLAUDE_PROJECT_DIR, else the process cwd), so hooks
    that read stdin should pass `claude_start(payload)` or `codex_start(payload)`."""
    try:
        if data is None:
            data = data_dir_from_env()
        if effective_profile(data) != "full":
            return False
        if start is None:
            start = claude_start()
        return in_scope(start, data)
    except Exception:
        return True


# --- Codex session measurement (logging only, never gates anything) -----------------

CODEX_DEPTH_ENV = "VAULT_CODEX_DEPTH"


def codex_mode() -> str:
    """"wrapped" when VAULT_CODEX_DEPTH parses as an integer >= 1 (set by the codex-worker
    wrapper for the Codex child it starts), otherwise "direct"."""
    try:
        return "wrapped" if int(os.environ.get(CODEX_DEPTH_ENV, "").strip()) >= 1 else "direct"
    except ValueError:
        return "direct"


def codex_subagent(payload=None) -> bool:
    """True when a Codex hook payload comes from a spawned subagent: a non-empty
    `agent_id` / `agent_type`; keys present but empty mean the main session; with neither
    key the rollout's first record decides (context-warn._is_subagent_rollout). Fails
    open to False."""
    try:
        if not isinstance(payload, dict):
            return False
        if any(_text(payload.get(k)) for k in ("agent_id", "agent_type")):
            return True
        if "agent_id" in payload or "agent_type" in payload:
            return False
        import importlib.util
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "codex-hooks",
                            "context-warn.py")
        spec = importlib.util.spec_from_file_location("vault_context_warn", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return bool(module._is_subagent_rollout(payload.get("transcript_path")))
    except Exception:
        return False


def codex_log_fields(payload=None) -> dict:
    """The two measurement fields Codex hook records share."""
    return {"codex_mode": codex_mode(), "subagent": codex_subagent(payload)}
