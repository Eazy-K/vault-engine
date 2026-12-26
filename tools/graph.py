#!/usr/bin/env python3
"""Weighted knowledge-graph retrieval for the vault.

Notes are nodes and wikilinks are weighted, undirected edges. A query activates
seed notes by semantic similarity (local multilingual embeddings via Ollama)
blended with keyword match, activation spreads along edges (max-product), and
every note at or above the threshold is returned. Notes used together can be
reinforced (Hebbian learning); learned deltas live in .graph/learned.json so the
notes themselves stay untouched. Without Ollama it falls back to keywords only.

Standard library only, so any agent can run it with a stock Python.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import math
import operator
import os
import re
import secrets
import shutil
import socket
import statistics
import subprocess
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import lru_cache
from itertools import combinations
from pathlib import Path

# Sibling feature modules are imported by bare name inside functions; make that work
# however this file was loaded (script, import, or by file location). Appended, not
# inserted, so nothing already importable is shadowed.
_TOOLS_DIR = str(Path(__file__).resolve().parent)
if _TOOLS_DIR not in sys.path:
    sys.path.append(_TOOLS_DIR)


def _load_orch_gate():
    """tools/orch_gate.py (the shared orchestration switch), loaded by path so this
    works however graph.py itself was loaded (script, import, or by file location)."""
    existing = sys.modules.get("orch_gate")
    if existing is not None:
        return existing
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "orch_gate", Path(__file__).resolve().with_name("orch_gate.py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules["orch_gate"] = module
    spec.loader.exec_module(module)
    return module


orch_gate = _load_orch_gate()

# Single source of the release version (SemVer; see CHANGELOG.md).
__version__ = "0.22.0"

# This repo is the user-independent engine; notes live in a separate data
# folder (see resolve_data_dir). ENGINE never changes; DATA is resolved lazily
# so importing this module needs no environment at all (tests rely on that).
ENGINE = Path(__file__).resolve().parent.parent


def claude_config_dir() -> Path:
    """Where Claude Code keeps its config: $CLAUDE_CONFIG_DIR when set (Claude
    Code reads it too), else ~/.claude. Resolved at call time, never cached."""
    env = os.environ.get("CLAUDE_CONFIG_DIR", "").strip()
    return Path(env).expanduser() if env else Path.home() / ".claude"


def _is_windows() -> bool:
    # A function, not a bare os.name check, so tests can pretend to be Windows
    # without patching os.name (which breaks pathlib on other systems).
    return os.name == "nt"


def user_env_var(name: str) -> str | None:
    """The value saved for the user in HKCU\\Environment (what `setx` wrote), or
    None; always None off Windows. Read-only. Processes started before `setx`,
    such as the terminal or agent that ran setup, don't have it in os.environ."""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            value, kind = winreg.QueryValueEx(key, name)
    except (ImportError, OSError):
        return None
    value = str(value)
    if kind == getattr(winreg, "REG_EXPAND_SZ", 2):  # e.g. %USERPROFILE%\vault
        value = os.path.expandvars(value)
    return value or None  # `setx NAME ""` leaves an empty value behind


def saved_data_dir() -> str | None:
    """VAULT_DATA (or the older VAULT_HOME) as saved for the Windows user."""
    return user_env_var("VAULT_DATA") or user_env_var("VAULT_HOME")


_warned_saved_data = False


def resolve_data_dir() -> Path:
    """Locate the notes folder. VAULT_DATA is the current name; VAULT_HOME is
    kept for backward compatibility with setups that predate the split. On
    Windows a value that setup saved with `setx` is used (with a note) until the
    terminal and agent are restarted and see it themselves."""
    global _warned_saved_data
    raw = os.environ.get("VAULT_DATA") or os.environ.get("VAULT_HOME")
    if not raw:
        raw = saved_data_dir()
        if raw and not _warned_saved_data:
            _warned_saved_data = True
            print(f"note: VAULT_DATA is not set in this process; using the value saved for "
                  f"your user ({raw}). Restart the terminal and the agent to load it.",
                  file=sys.stderr)
    if not raw:
        sys.exit(_missing_data_message())
    return Path(raw).expanduser().resolve()


def _missing_data_message() -> str:
    if _is_windows():
        # No `export` here: the agent may be in cmd, PowerShell or Git Bash.
        return ("VAULT_DATA is not set. Save your notes folder for your user with\n"
                f"  python \"{ENGINE / 'tools' / 'graph.py'}\" setup --data \"<notes folder>\"\n"
                "then restart the terminal and the agent. Until then, setup, onboard "
                "and doctor take --data \"<notes folder>\".")
    return ("VAULT_DATA is not set. Point it at your notes folder, e.g.\n"
            "  export VAULT_DATA=/path/to/your/vault-data\n"
            "(VAULT_HOME also works, for setups from before the engine/data split.)")


def stdin_is_interactive() -> bool:
    """True if a person can answer prompts on stdin. On Windows, isatty() is also
    True for the NUL device (`< NUL` in cmd, `< /dev/null` in Git Bash), which
    agents often attach to commands, so a real console is required there too."""
    try:
        if not sys.stdin.isatty():
            return False
    except (AttributeError, ValueError, OSError):  # no stdin, or it is closed
        return False
    return _is_console(sys.stdin) if _is_windows() else True


def _is_console(stream) -> bool:
    """Windows: True if `stream` is a console (GetConsoleMode accepts it); NUL,
    files and pipes are not. If this can't be checked, trust isatty(): every
    prompt still stops cleanly on end of input."""
    try:
        import ctypes
        import msvcrt
        handle = msvcrt.get_osfhandle(stream.fileno())
        mode = ctypes.c_uint32()
        return bool(ctypes.windll.kernel32.GetConsoleMode(ctypes.c_void_p(handle),
                                                          ctypes.byref(mode)))
    except (ImportError, AttributeError, OSError, ValueError):
        return True


@dataclass
class Paths:
    """Every on-disk location the engine touches, rooted at engine + data."""

    engine: Path
    data: Path

    @property
    def defaults_dir(self) -> Path:
        return self.engine / "defaults"

    @property
    def learned_dir(self) -> Path:
        # One file per machine so two machines never edit the same file (no
        # merge conflicts); effective learned weights are the sum over all files.
        return self.data / ".graph" / "learned"

    @property
    def embed_cache(self) -> Path:
        return self.data / ".graph" / "embeddings.json"  # derived, not committed

    @property
    def usage_log(self) -> Path:
        return self.data / ".graph" / "usage.log"  # local JSON lines, not committed

    @property
    def decay_stamp(self) -> Path:
        return self.data / ".graph" / "last-decay"  # per machine, not committed

    @property
    def config_file(self) -> Path:
        return self.data / "vault.config.json"


def default_paths() -> Paths:
    return Paths(ENGINE, resolve_data_dir())


INSTALL_PROFILES = ("memory", "full")


def _profile_value(data: Path | None) -> tuple[bool, object]:
    """(present, raw value) of `profile` in <data>/vault.config.json; (False, None) when
    the file, the key or valid JSON is missing. Never raises."""
    if data is None:
        return False, None
    try:
        raw = json.loads((Path(data) / "vault.config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False, None
    if not isinstance(raw, dict) or "profile" not in raw:
        return False, None
    return True, raw["profile"]


def read_install_profile(data: Path | None) -> str:
    """Install profile of a data dir: "memory" (graph, context, reinforce, notes
    only) or "full" (also the orchestration layer). Read from `profile` in
    vault.config.json, ignoring case and surrounding whitespace ("MEMORY" and
    " memory " are memory). An absent or unreadable file or key means "full", so
    existing vaults behave as before; so does any other value, but
    `invalid_profile_message` reports that. Never raises."""
    present, value = _profile_value(data)
    if isinstance(value, str) and value.strip().lower() in INSTALL_PROFILES:
        return value.strip().lower()
    return "full"


def invalid_profile_message(data: Path | None) -> str | None:
    """A sentence about a `profile` value that is present but not "memory" or "full"
    (unknown text, empty string, null, a number...), or None when the key is absent
    or valid. Such a value still means the full install."""
    present, value = _profile_value(data)
    if not present or (isinstance(value, str) and value.strip().lower() in INSTALL_PROFILES):
        return None
    return (f'"profile" is {json.dumps(value, ensure_ascii=False)} in '
            f'{Path(data) / "vault.config.json"}; the valid values are "memory" and "full"; '
            "treating it as full")


def warn_invalid_profile(data: Path | None, command: str) -> None:
    """One warning line on stderr when the profile value is invalid (see above)."""
    message = invalid_profile_message(data)
    if message:
        print(f"{command}: warning: {message}", file=sys.stderr)


def warn_invalid_profile_resolved(command: str) -> None:
    """warn_invalid_profile for the resolved data dir; silent if none resolves."""
    try:
        warn_invalid_profile(resolve_data_dir(), command)
    except SystemExit:
        pass


def runtime_profile(data: Path | None) -> str:
    """The profile this session behaves as: the install profile, but "memory" while
    VAULT_ORCH is off (orchestration layer switched off for one session)."""
    return "memory" if orch_gate.env_off() else read_install_profile(data)


def install_profile_or_full() -> str:
    """read_install_profile for the resolved data dir; "full" if none resolves."""
    try:
        return read_install_profile(resolve_data_dir())
    except SystemExit:
        return "full"


def refuse_on_memory_profile(data: Path | None, command: str, force: bool = False) -> None:
    """Exit non-zero with a one-line message when `command` would install orchestration
    parts into a vault whose INSTALLED profile (not the VAULT_ORCH switch) is memory.
    `force` skips the check. Dry runs and checks that write nothing do not call this."""
    warn_invalid_profile(data, command)
    if force or read_install_profile(data) != "memory":
        return
    sys.exit(f"{command}: this vault is on the memory profile (no orchestration layer); "
             'set "profile": "full" in vault.config.json (or run `init <data> --profile full`) '
             "to switch, or pass --force to install anyway")


OLLAMA_URL = os.environ.get("VAULT_OLLAMA_URL", "http://127.0.0.1:11434")
try:
    OLLAMA_START_TIMEOUT = float(os.environ.get("VAULT_OLLAMA_START_TIMEOUT", "15"))
except ValueError:
    OLLAMA_START_TIMEOUT = 15.0  # seconds to wait for a freshly started Ollama to answer
EMBED_MODEL = os.environ.get("VAULT_EMBED_MODEL", "bge-m3")
KEEP_ALIVE = "30m"
EMBED_TIMEOUT = 120  # first call may load the model from disk
PROBE_TIMEOUT = 3  # "is anything answering at OLLAMA_URL" before that long wait (Windows
# takes ~2 s to report a refused localhost connection)
SKIP_DIRS = {".git", ".obsidian", ".graph", ".claude", "tools", "__pycache__", "archive"}
SKIP_ROOT_FILES = {"AGENTS.md", "CLAUDE.md", "README.md"}


def skip_dirs() -> set[str]:
    extra = os.environ.get("VAULT_SKIP_DIRS", "")
    names = {name.strip() for name in extra.split(",") if name.strip()}
    return SKIP_DIRS | names


DEFAULT_LINK_WEIGHT = 0.7  # frontmatter link without an explicit weight
BODY_LINK_WEIGHT = 0.5  # wikilink written in the note body
LEARNING_RATE = 0.1
DECAY_RATE = 0.05
USAGE_LOG_KEEP_DAYS = 90  # usage.log entries older than this are trimmed (at most once a day)
DECAY_INTERVAL_DAYS = 7  # `reinforce` decays on its own once more days than this have passed
DEFAULT_THRESHOLD = 0.6  # 0.5 let two-hop neighbours of every seed in
DEFAULT_DEPTH = 3
SEED_RATIO = 0.3  # notes scoring below this share of the best match are not seeds
PROJECT_SEED = 0.8  # base score of project notes besides <project>-status/-overview (those get 1.0)
SEMANTIC_WEIGHT = 0.5  # share of the seed score from embeddings; rest is curated keywords
KEYWORD_WEIGHT = 3.0  # a query word among a note's curated keywords
# Without embeddings, body words are the only recall for text outside keywords,
# but common words ("add", "fix", "new") are in most bodies. At half weight, and
# scored against at least one keyword match, a note needs four body hits (and no
# keyword hit) to reach the threshold instead of one.
FALLBACK_BODY_WEIGHT = 0.5
# Raw cosine scores sit close together, so they are sharpened relative to the
# best match: exp((cos - best) / T). A gap of T drops a note to ~0.37.
SEMANTIC_TEMPERATURE = 0.03
# Below this best-chunk cosine nothing in the vault is about the query (bge-m3,
# tuned on small samples: relevant >= 0.50, unrelated ~0.36).
SEMANTIC_FLOOR = 0.42
CONTEXT_OUTPUT_CAP = 28000  # UTF-8 bytes of total `context` output; Claude Code's Bash tool spills ~30K to a file
DEFAULT_BUDGET = 5000  # tokens of note content printed by `context` (entry notes load outside it)
CHARS_PER_TOKEN = 3  # conservative estimate for Turkish text
MIN_LEARNED = 0.005
MAX_CORE_LINES = 15  # non-empty body lines
MAX_ENTRY_CHARS = 5000  # project status/overview notes load outside the budget on every context call
MAX_ENTRY_TOTAL_BYTES = 10_000  # one project's entry notes together (UTF-8 bytes of the bodies)
OMITTED_LISTED = 8  # ids named in the "omitted over budget" line; the rest is a count
MAX_STATUS_ITEMS = 5  # dated items under the status note's recent section; `rotate` moves the rest
MAX_SENTENCE_WORDS = 30  # `lint` warns above this (one warning per note; task notes skipped)
TASK_STATUSES = ("open", "ready", "in-progress", "review", "blocked", "done")
EXTENSIONS = ("onboarding", "discovery", "feedback", "move", "rotate", "eval_retrieval", "schema", "update",
              "claude_dirs", "claude_hooks", "codex_hooks", "models", "user_config", "verify_task",
              "codex_worker", "queue_runner", "uninstall", "decision_memory", "decision_shadow")


# --- state-file integrity -------------------------------------------------------
# Shared state under <data>/.graph/ (learned links, machine.json, embeddings cache)
# can end up with git conflict markers or half-written content. Readers skip such a
# file with a WARN on stderr instead of crashing; writers replace atomically.

CONFLICT_MARKER_RE = re.compile(r"^(<<<<<<<|=======|>>>>>>>)", re.MULTILINE)
_WARNED_STATE: set[str] = set()


def atomic_write_text(path: Path, text: str) -> None:
    """Write `text` to `path` via a temp file in the same folder + os.replace, so a
    crash or a concurrent reader never sees a partial file."""
    path = Path(path)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8", newline="\n")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def state_json_problem(path: Path, expect: type = dict) -> str | None:
    """Why `path` is not usable state, or None if it is missing, empty or valid JSON
    of type `expect`. Looks for git conflict markers first."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as exc:
        return f"cannot be read ({exc.__class__.__name__})"
    if CONFLICT_MARKER_RE.search(text):
        return "contains git conflict markers"
    if not text.strip():
        return None
    try:
        data = json.loads(text)
    except ValueError as exc:
        return f"is not valid JSON ({exc})"
    if not isinstance(data, expect):
        return f"is not a JSON {expect.__name__}"
    return None


def state_fix_hint(path: Path) -> str:
    path = Path(path)
    if path.suffix == ".json" and path.parent.name == "learned":
        return (f"resolve the conflict by hand or restore it with "
                f'git -C "{path.parent.parent.parent}" checkout -- ".graph/learned/{path.name}"; '
                "this machine's file is rewritten by the next reinforce")
    if path.name == "embeddings.json":
        return "it is rebuilt automatically when Ollama is reachable"
    return f'fix or delete "{path}" (setup / machine --name write it again)'


def warn_state_file(path: Path, problem: str) -> None:
    key = f"{path}|{problem}"
    if key in _WARNED_STATE:
        return
    _WARNED_STATE.add(key)
    print(f"WARN: {path} {problem}; skipping it. Fix: {state_fix_hint(path)}", file=sys.stderr)


def load_state_json(path: Path, expect: type = dict):
    """Parsed JSON of a state file, or an empty `expect()` if it is missing, empty or
    unusable (the latter with a WARN on stderr). Never raises."""
    problem = state_json_problem(path, expect)
    if problem:
        if not problem.startswith("cannot be read"):
            warn_state_file(path, problem)
        return expect()
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return expect()
    return json.loads(text) if text.strip() else expect()


def sanitize_machine_name(raw: str) -> str:
    """The form a machine name takes in .graph/learned/<name>.json ("" if nothing is left)."""
    return re.sub(r"[^a-z0-9-]+", "-", str(raw).lower()).strip("-")


def machine_name(paths: Paths | None = None) -> str:
    """This computer's name in the committed .graph/learned/<name>.json. A hostname
    can reveal an employer or a person, so an explicitly chosen name wins: the
    VAULT_MACHINE environment variable, then "machine" in this computer's
    gitignored <data>/.graph/machine.json (written by `setup` or `machine --name`),
    then the hostname."""
    raw = os.environ.get("VAULT_MACHINE") or ""
    if not sanitize_machine_name(raw) and paths is not None:
        saved = load_state_json(paths.data / ".graph" / "machine.json")
        name = saved.get("machine")
        raw = name if isinstance(name, str) else ""
    if not sanitize_machine_name(raw):
        raw = socket.gethostname()
    return sanitize_machine_name(raw) or "unknown"


def detect_agent() -> tuple[str, str | None]:
    # Codex first: an agent started from another agent inherits the parent's
    # variables (Codex launched from Claude Code still sees CLAUDECODE), and the
    # innermost agent is the one running this command. Codex sets
    # CODEX_THREAD_ID / CODEX_SESSION_ID for its commands (checked with v0.157).
    if os.environ.get("CODEX_THREAD_ID") or os.environ.get("CODEX_SESSION_ID"):
        return "codex", os.environ.get("CODEX_SESSION_ID") or os.environ.get("CODEX_THREAD_ID")
    if os.environ.get("CLAUDECODE"):
        return "claude-code", os.environ.get("CLAUDE_CODE_SESSION_ID")
    return "unknown", None

WIKILINK = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|[^\]]*)?\]\]")
CODE = re.compile(r"```.*?```|`[^`\n]*`", re.S)
TOKEN = re.compile(r"\w+", re.UNICODE)
STOPWORDS = {
    "ve", "ile", "için", "bir", "bu", "şu", "da", "de", "mi", "ne", "nasıl",
    "the", "and", "for", "to", "of", "a", "an", "in", "on", "how", "what",
}


# --- frontmatter -------------------------------------------------------------

def _split_inline(s: str) -> list[str]:
    parts, buf, quote = [], "", None
    for ch in s:
        if quote:
            buf += ch
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
            buf += ch
        elif ch == ",":
            parts.append(buf)
            buf = ""
        else:
            buf += ch
    if buf.strip():
        parts.append(buf)
    return parts


def _scalar(raw: str):
    s = raw.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'":
        return s[1:-1]
    if s.startswith("[[") and s.endswith("]]"):
        return s
    if s.startswith("[") and s.endswith("]"):
        inner = s[1:-1].strip()
        return [_scalar(p) for p in _split_inline(inner)] if inner else []
    low = s.lower()
    if low in ("true", "yes"):
        return True
    if low in ("false", "no"):
        return False
    for cast in (int, float):
        try:
            return cast(s)
        except ValueError:
            pass
    return s


def parse_frontmatter(text: str) -> tuple[dict, str]:
    """Parse the YAML subset Obsidian writes: scalars, lists, one-level maps."""
    text = text.replace("\r\n", "\n")
    if not text.startswith("---\n"):
        return {}, text
    end = text.find("\n---", 3)
    if end == -1:
        return {}, text
    data: dict = {}
    key = None
    for line in text[4:end].split("\n"):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line[0] not in " \t":
            k, _, v = line.partition(":")
            key = k.strip()
            data[key] = _scalar(v) if v.strip() else None
            continue
        if key is None:
            continue
        item = line.strip()
        if item == "-" or item.startswith("- "):
            if not isinstance(data[key], list):
                data[key] = []
            data[key].append(_scalar(item[1:]))
        elif ":" in item:
            if not isinstance(data[key], dict):
                data[key] = {}
            k, _, v = item.partition(":")
            data[key][str(_scalar(k))] = _scalar(v)
    body = text[end + 4:].lstrip("\n")
    return data, body


# --- notes and graph ---------------------------------------------------------

_as_list = orch_gate.as_list


def normalize_token(text: str) -> str:
    """Fold a word to one comparable form: İSTANBUL/istanbul, IŞIK/ışık/isik, şifre/sifre."""
    text = text.replace("İ", "i").replace("I", "i").replace("ı", "i")
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    return text.casefold()


def tokenize(text: str) -> list[str]:
    return [normalize_token(t) for t in TOKEN.findall(text)]


# Query words are normalized before the stopword filter, so the set uses the same form.
STOPWORDS = {normalize_token(w) for w in STOPWORDS}


@dataclass
class Note:
    id: str
    path: Path
    title: str
    meta: dict
    body: str
    keywords: set[str] = field(default_factory=set)
    id_tokens: set[str] = field(default_factory=set)
    body_tokens: set[str] = field(default_factory=set)
    source: str = "data"  # "default" (shipped with the engine) or "data" (the user's own)

    @property
    def core(self) -> bool:
        return self.meta.get("core") is True

    def declared_links(self) -> dict[str, float]:
        """Link targets as written, mapped to their base weight."""
        weights = self.meta.get("weights")
        weights = weights if isinstance(weights, dict) else {}
        out: dict[str, float] = {}
        for item in _as_list(self.meta.get("links")):
            for target in WIKILINK.findall(str(item)):
                target = target.strip()
                try:
                    out[target] = float(weights.get(target, DEFAULT_LINK_WEIGHT))
                except (TypeError, ValueError):
                    out[target] = DEFAULT_LINK_WEIGHT
        for target in WIKILINK.findall(CODE.sub("", self.body)):
            out.setdefault(target.strip(), BODY_LINK_WEIGHT)
        return out


ORCHESTRATION_LAYER = "orchestration"  # frontmatter `layer:` value of notes only the full profile loads


def _load_notes_from(root: Path, source: str, skip_layer: str | None = None,
                     skipped_ids: set[str] | None = None,
                     skip_ids: set[str] | frozenset[str] = frozenset(),
                     skipped_notes: dict[str, Note] | None = None) -> dict[str, Note]:
    """Notes under root. A note whose frontmatter has `layer: <skip_layer>`, or whose
    id is in skip_ids, is left out (its id goes into skipped_ids when given, and a
    bare Note with its links into skipped_notes). Left out is not missing: it exists."""
    notes: dict[str, Note] = {}
    if not root.is_dir():
        return notes
    skipped = skip_dirs()
    for path in sorted(root.rglob("*.md")):
        rel = path.relative_to(root)
        if any(part in skipped for part in rel.parts[:-1]):
            continue
        if len(rel.parts) == 1 and rel.name in SKIP_ROOT_FILES:
            continue
        if len(rel.parts) > 1 and rel.parts[0] == "config":
            continue  # config templates for `user-config`, not notes
        if rel.name.startswith("_"):
            continue
        meta, body = parse_frontmatter(path.read_text(encoding="utf-8"))
        if skip_layer and (meta.get("layer") == skip_layer
                           or rel.with_suffix("").as_posix() in skip_ids):
            sid = rel.with_suffix("").as_posix()
            if skipped_ids is not None:
                skipped_ids.add(sid)
            if skipped_notes is not None:
                skipped_notes[sid] = Note(id=sid, path=path, title=sid, meta=meta,
                                          body=body, source=source)
            continue
        heading = re.search(r"^#\s+(.+)$", body, re.M)
        note = Note(
            id=rel.with_suffix("").as_posix(),
            path=path,
            title=heading.group(1).strip() if heading else rel.stem,
            meta=meta,
            body=body,
            source=source,
        )
        words = [note.title] + [str(v) for v in _as_list(meta.get("keywords"))]
        words += [str(v) for v in _as_list(meta.get("tags"))]
        note.keywords = set(tokenize(" ".join(words)))
        note.id_tokens = set(tokenize(note.id.replace("/", " ").replace("-", " ")))
        note.body_tokens = set(tokenize(body))
        notes[note.id] = note
    return notes


def load_notes(data: Path, defaults: Path | None = None, profile: str = "full",
               skipped_ids: set[str] | None = None,
               skipped_notes: dict[str, Note] | None = None) -> dict[str, Note]:
    """Defaults (shipped generic notes) first, then data notes of the same id
    override them, so a user can customise or replace any default note. Under the
    memory profile, notes marked `layer: orchestration` are not loaded, wherever they
    live; a data note with the id of such a default note counts as marked too. Those
    notes are layer-skipped, not missing: their ids go into skipped_ids."""
    skip = ORCHESTRATION_LAYER if profile == "memory" else None
    own_skipped: set[str] = set()
    notes = (_load_notes_from(defaults, "default", skip, own_skipped,
                              skipped_notes=skipped_notes)
             if defaults is not None else {})
    notes.update(_load_notes_from(data, "data", skip, own_skipped, frozenset(own_skipped),
                                  skipped_notes))
    if skipped_ids is not None:
        skipped_ids.update(own_skipped)
    return notes


def pair(a: str, b: str) -> tuple[str, str]:
    return (a, b) if a <= b else (b, a)


class Graph:
    def __init__(self, paths: Paths | None = None):
        self.paths = paths or default_paths()
        # Notes that exist on disk but are left out because the orchestration layer is
        # off (VAULT_ORCH=off or the memory profile): skipped, never "missing".
        self.skipped_ids: set[str] = set()
        self.skipped_notes: dict[str, Note] = {}
        self.notes = load_notes(self.paths.data, self.paths.defaults_dir,
                                runtime_profile(self.paths.data), self.skipped_ids,
                                self.skipped_notes)
        self.skipped_neighbours: set[str] = set()  # loaded notes with an edge to a skipped one
        self.problems: list[str] = []
        self.base: dict[tuple[str, str], float] = {}
        self.learned: dict[tuple[str, str], float] = {}
        by_name: dict[str, list[str]] = {}
        for nid in self.notes:
            by_name.setdefault(nid.rsplit("/", 1)[-1].casefold(), []).append(nid)
        self._by_name = by_name

        for note in self.notes.values():
            for target, weight in note.declared_links().items():
                resolved, error = self.resolve(target)
                if error:
                    if error == "missing" and self._is_skipped(target):
                        self.skipped_neighbours.add(note.id)
                        continue  # points at a note the install profile leaves out
                    self.problems.append(f"{note.id}: [[{target}]] {error}")
                    continue
                if resolved == note.id:
                    continue
                key = pair(note.id, resolved)
                self.base[key] = max(self.base.get(key, 0.0), _clamp(weight))

        self.machine = machine_name(self.paths)
        self.own_learned: dict[tuple[str, str], float] = {}  # this machine's file only
        self.learned_files: dict[tuple[str, str], list[str]] = {}  # edge -> files holding it
        learned_dir = self.paths.learned_dir
        for path in sorted(learned_dir.glob("*.json")) if learned_dir.exists() else []:
            problem = state_json_problem(path)
            entries: dict[tuple[str, str], float] = {}
            if not problem:
                try:
                    raw = json.loads(path.read_text(encoding="utf-8") or "{}")
                    for k, v in raw.items():
                        a, _, b = k.partition("|")
                        entries[pair(a, b)] = entries.get(pair(a, b), 0.0) + float(v)
                except (OSError, ValueError, TypeError, AttributeError) as exc:
                    problem, entries = f"has unusable content ({exc.__class__.__name__})", {}
            if problem:
                warn_state_file(path, problem)
                continue  # skip only this machine's file
            for key, v in entries.items():
                self.learned[key] = self.learned.get(key, 0.0) + v
                self.learned_files.setdefault(key, []).append(path.name)
                if path.stem == self.machine:
                    self.own_learned[key] = v

        for note in self.skipped_notes.values():  # links from a skipped note into loaded ones
            for target in note.declared_links():
                resolved, error = self.resolve(target)
                if not error:
                    self.skipped_neighbours.add(resolved)
        for a, b in self.learned:
            if a in self.notes and b in self.skipped_ids:
                self.skipped_neighbours.add(a)
            elif b in self.notes and a in self.skipped_ids:
                self.skipped_neighbours.add(b)

        self.adjacency: dict[str, dict[str, float]] = {nid: {} for nid in self.notes}
        for a, b in set(self.base) | set(self.learned):
            if a in self.notes and b in self.notes:
                w = self.weight(a, b)
                self.adjacency[a][b] = w
                self.adjacency[b][a] = w

    def _is_skipped(self, target: str) -> bool:
        t = target.strip().removesuffix(".md").strip("/").casefold()
        return any(sid.casefold() == t or sid.rsplit("/", 1)[-1].casefold() == t
                   for sid in self.skipped_ids)

    def layer_off_cause(self) -> str:
        return "VAULT_ORCH=off" if orch_gate.env_off() else "the memory profile"

    def skipped_message(self, target: str) -> str:
        return (f"[[{target}]] exists but is skipped: the orchestration layer is off in this "
                f"session ({self.layer_off_cause()})")

    def not_found(self, target: str, error: str) -> str:
        """Exit text for a target that did not resolve."""
        if error == "missing" and self._is_skipped(target):
            return self.skipped_message(target)
        return f"[[{target}]] {error}"

    def resolve(self, target: str) -> tuple[str | None, str | None]:
        t = target.strip().removesuffix(".md").strip("/")
        if t in self.notes:
            return t, None
        if "/" in t:
            matches = [i for i in self.notes if i.endswith("/" + t)]
        else:
            matches = self._by_name.get(t.casefold(), [])
        if len(matches) == 1:
            return matches[0], None
        return None, "ambiguous" if matches else "missing"

    def weight(self, a: str, b: str) -> float:
        key = pair(a, b)
        return _clamp(self.base.get(key, 0.0) + self.learned.get(key, 0.0))

    def add_learned(self, key: tuple[str, str], delta: float) -> None:
        self.own_learned[key] = self.own_learned.get(key, 0.0) + delta
        self.learned[key] = self.learned.get(key, 0.0) + delta

    def prune_learned(self) -> int:
        """Drop this machine's learned edges to notes that exist nowhere on disk.
        An endpoint that is only layer-skipped (orchestration layer off) is kept."""
        def exists(nid: str) -> bool:
            return nid in self.notes or nid in self.skipped_ids
        gone = [k for k in self.own_learned if not exists(k[0]) or not exists(k[1])]
        for key in gone:
            del self.own_learned[key]
            self.learned.pop(key, None)
        return len(gone)

    def save_learned(self) -> None:
        _require_writable(self.paths)
        pruned = self.prune_learned()
        if pruned:
            print(f"pruned {pruned} learned edges to missing notes")
        learned_dir = self.paths.learned_dir
        learned_dir.mkdir(parents=True, exist_ok=True)
        data = {f"{a}|{b}": round(v, 4) for (a, b), v in sorted(self.own_learned.items())}
        atomic_write_text(learned_dir / f"{self.machine}.json",
                          json.dumps(data, indent=2, ensure_ascii=False) + "\n")

    def commit_learned(self, message: str) -> None:
        """Commit this computer's learned file if it has uncommitted changes
        (also ones an earlier run could not commit). Only that file: learned
        links reach other computers with the next push, even for someone who
        never commits a note."""
        path = self.paths.learned_dir / f"{self.machine}.json"
        try:
            rel = path.relative_to(self.paths.data).as_posix()
        except ValueError:
            return
        report_commit(self.paths.data, [rel], commit_own_files(self.paths.data, [rel], message))


def _clamp(w: float) -> float:
    return max(0.0, min(1.0, w))


def _require_writable(paths: "Paths") -> None:
    """Guard shared by every command that writes shared data into the vault.
    A no-op when tools/schema.py is not loaded, so graph.py keeps working
    without it (see EXTENSIONS)."""
    schema = sys.modules.get("schema")
    if schema is not None:
        schema.require_writable(paths)


# --- committing the engine's own files -----------------------------------------
# Commands that write shared files into the data repo commit exactly those files,
# so the next task's `git pull --rebase` never stops on changes the engine made.

# Files (and folders) in the data repo that engine commands write. `doctor` warns
# when any of them has uncommitted changes.
ENGINE_FILES = ("vault.config.json", "AGENTS.md", "CLAUDE.md", ".gitignore", ".gitattributes",
                ".github/workflows/vault.yml", ".graph/learned", "profile/language.md",
                "profile/working-style.md")


def _git_in(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True,
                          encoding="utf-8")


def git_status(repo: Path, pathspecs: tuple[str, ...] | list[str] = ()) -> list[str] | None:
    """Paths with uncommitted changes (staged, unstaged or untracked) under
    `pathspecs` (the whole repo if empty), or None if `repo` is not a git repo."""
    try:
        out = _git_in(repo, "status", "--porcelain=v1", "-z", "--untracked-files=all",
                      "--", *pathspecs)
    except OSError:
        return None
    if out.returncode != 0:
        return None
    entries, paths = out.stdout.split("\0"), []
    i = 0
    while i < len(entries):
        entry = entries[i]
        i += 1
        if len(entry) < 4:
            continue
        paths.append(entry[3:])
        if entry[0] in "RC":
            i += 1  # a rename's or copy's original path follows
    return paths


def _repo_busy(repo: Path) -> bool:
    """A merge, rebase or cherry-pick is in progress (a commit now would land in it)."""
    for name in ("MERGE_HEAD", "rebase-merge", "rebase-apply", "CHERRY_PICK_HEAD", "REVERT_HEAD"):
        out = _git_in(repo, "rev-parse", "--git-path", name)
        if out.returncode == 0 and (repo / out.stdout.strip()).exists():
            return True
    return False


def _read_ref_file(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def _ref_exists(git_dir: Path, ref: str) -> bool:
    """A branch ref (refs/heads/x, refs/remotes/origin/x) exists, loose or packed. No git call."""
    if (git_dir / ref).is_file():
        return True
    packed = _read_ref_file(git_dir / "packed-refs")
    return any(line.split(" ", 1)[-1] == ref for line in packed.splitlines()
               if line and line[0] not in "#^")


def checkout_branch_state(repo: Path) -> tuple[str, str] | None:
    """(current, default) of the data repo's main checkout, read from the `.git` folder
    without running git (`context` must not spawn processes). `current` is the branch
    name, or "" for a detached HEAD. None means: no guard applies. That is a data folder
    that is not a git repo checkout, a linked worktree (`.git` is a file: a deliberate
    branch checkout), an unborn HEAD, or no default branch can be told (no `origin/HEAD`
    and no `main`). The default is `origin/HEAD` when the clone has it, else `main`."""
    git_dir = repo / ".git"
    if not git_dir.is_dir():
        return None
    head = _read_ref_file(git_dir / "HEAD")
    if head.startswith("ref:"):
        ref = head[4:].strip()
        current = ref[len("refs/heads/"):] if ref.startswith("refs/heads/") else ref
        if not _ref_exists(git_dir, ref):
            return None  # no commits yet
    elif re.fullmatch(r"[0-9a-f]{40,64}", head):
        current = ""
    else:
        return None
    origin_head = _read_ref_file(git_dir / "refs" / "remotes" / "origin" / "HEAD")
    prefix = "ref: refs/remotes/origin/"
    if origin_head.startswith(prefix) and origin_head[len(prefix):]:
        default = origin_head[len(prefix):]
    elif _ref_exists(git_dir, "refs/heads/main") or _ref_exists(git_dir, "refs/remotes/origin/main"):
        default = "main"
    else:
        return None
    return current, default


def branch_warning(repo: Path) -> str | None:
    """One warning line when the data repo's main checkout is not on its default branch
    (names both branches and the fix), else None. Reads files only."""
    state = checkout_branch_state(repo)
    if state is None or state[0] == state[1]:
        return None
    current, default = state
    where = f"branch '{current}'" if current else "a detached HEAD"
    return (f"the data repo is on {where}, not on its default branch '{default}': engine "
            f"commits would land there. Switch back: git -C \"{repo}\" switch {default} "
            f"&& git -C \"{repo}\" pull")


def commit_own_files(repo: Path, files: list[str], message: str) -> tuple[str, str]:
    """Commit exactly `files` (paths relative to `repo`) with `git commit --only`,
    so whatever else is staged stays staged and out of the commit. The commit
    goes through the repo's hooks (the guard) like any other; nothing is pushed.

    Returns (status, detail):
      - ("committed", message);
      - ("unchanged", "") -- those files have nothing to commit;
      - ("skipped", reason) -- not a git repo, no commits yet, a merge/rebase in
        progress, or the main checkout is not on its default branch (a linked
        worktree is exempt); the files stay as written and the next command that
        commits them finds them still changed;
      - ("failed", git's error) -- the files stay as written."""
    try:
        if _git_in(repo, "rev-parse", "--git-dir").returncode != 0:
            return "skipped", "the data folder is not a git repo"
    except OSError:
        return "skipped", "git is not available"
    if _git_in(repo, "rev-parse", "--verify", "-q", "HEAD").returncode != 0:
        return "skipped", "the data repo has no commits yet"
    changed = git_status(repo, files)
    if not changed:
        return "unchanged", ""
    if _repo_busy(repo):
        return "skipped", "a merge or rebase is in progress in the data repo"
    warning = branch_warning(repo)
    if warning:
        return "skipped", warning
    staged_before = set(_git_in(repo, "diff", "--cached", "--name-only", "--", *changed)
                        .stdout.splitlines())
    add = _git_in(repo, "add", "--", *changed)
    if add.returncode != 0:
        return "failed", f"git add failed: {_one_line(add.stderr or add.stdout)}"
    done = _git_in(repo, "commit", "-q", "--only", "-m", message, "--", *changed)
    if done.returncode != 0:
        # Leave the index as it was found: unstage only what this call staged.
        fresh = [f for f in changed if f not in staged_before]
        if fresh:
            _git_in(repo, "reset", "-q", "HEAD", "--", *fresh)
        return "failed", f"git commit failed: {_commit_reason(done.stderr or done.stdout)}"
    return "committed", message


def _one_line(text: str) -> str:
    for line in (text or "").splitlines():
        line = line.strip()
        if line and not line.startswith("hint:"):
            return line[:200]
    return "no details from git"


def _commit_reason(text: str) -> str:
    low = (text or "").lower()
    if "tell me who you are" in low or "empty ident" in low or "unable to auto-detect" in low:
        return "git has no user.name / user.email set"
    return _one_line(text)


def report_commit(repo: Path, files: list[str], outcome: tuple[str, str],
                  indent: str = "") -> None:
    """One line about what commit_own_files did, with the manual fix if it did not commit."""
    status, detail = outcome
    if status == "committed":
        print(f"{indent}committed in the data repo: {detail}")
    elif status == "skipped" and "its default branch" in detail:
        print(f"{indent}WARNING: not committed: {detail}. The files stay written; the next "
              f"command commits them once the checkout is back on that branch.")
    elif "no commits yet" in detail:
        print(f"{indent}not committed ({detail}); make the first commit with everything: "
              f"git -C \"{repo}\" add -A && git -C \"{repo}\" commit -m \"chore: initialize vault\"")
    elif status in ("skipped", "failed") and "not a git repo" not in detail:
        names = " ".join(files)
        print(f"{indent}not committed ({detail}); commit it yourself: "
              f"git -C \"{repo}\" add -- {names} && git -C \"{repo}\" commit -m \"<message>\" -- {names}")


# --- retrieval ---------------------------------------------------------------

# Light suffix stripper. The idea (NFKD folding, gated suffix table, softening and vowel-drop
# undo) is adapted from Avenox Beyin (template/.claude/scripts/beyin_v3.py, MIT); no code copied.
# Works on normalized (ASCII) tokens. Each entry is (suffix, minimum stem length kept).
_TR_SUFFIXES = sorted(
    [
        ("imiz", 3), ("umuz", 3), ("leri", 3), ("lari", 3), ("nin", 3), ("nun", 3),
        ("lar", 3), ("ler", 3), ("dan", 3), ("den", 3), ("tan", 3), ("ten", 3),
        ("yi", 4), ("yu", 4), ("ya", 4), ("ye", 4), ("da", 4), ("de", 4),
        ("ta", 4), ("te", 4), ("si", 4), ("su", 4),
        ("i", 4), ("u", 4), ("a", 4), ("e", 4),
    ],
    key=lambda x: -len(x[0]),
)
_SOFTENED = {"b": "p", "d": "t", "g": "k"}  # kitab(i) -> kitap; c is already folded from ç
_VOWEL_DROP = {  # metn(i) -> metin
    "metn": "metin", "sehr": "sehir", "fikr": "fikir", "ism": "isim",
    "omr": "omur", "akl": "akil", "burn": "burun", "ogl": "ogul",
}


@lru_cache(maxsize=65536)
def stem_token(w: str) -> str:
    """Strip plural/case/possessive endings from a normalized token (words under 5 letters stay)."""
    turkish = False
    while len(w) >= 5:
        if w.endswith("s") and not w.endswith(("ss", "us", "is")):
            # guarded English plural: status/class stay, boxes -> box, cases -> case
            if w.endswith("es") and w[:-2].endswith(("ss", "x", "z", "ch", "sh", "us")):
                w = w[:-2]
            else:
                w = w[:-1]
            continue
        for suf, keep in _TR_SUFFIXES:
            if w.endswith(suf) and len(w) - len(suf) >= keep:
                w = w[: -len(suf)]
                turkish = True
                break
        else:
            break
    if turkish:
        w = _VOWEL_DROP.get(w) or (w[:-1] + _SOFTENED[w[-1]] if w[-1] in _SOFTENED else w)
    return w


def _matches(q: str, t: str) -> bool:
    return q == t or stem_token(q) == stem_token(t)


def _stems_of(note: Note, name: str) -> frozenset:
    """Stems of one token set of `note`, computed once. Rebuilt if the set is replaced
    or its size changes."""
    toks = getattr(note, name)
    per_note = note.__dict__.setdefault("_stem_cache", {})
    hit = per_note.get(name)
    if hit is None or hit[0] is not toks or hit[1] != len(toks):
        hit = (toks, len(toks), frozenset(stem_token(t) for t in toks))
        per_note[name] = hit
    return hit[2]


def score(note: Note, query_tokens: list[str], body_weight: float = 1.0) -> float:
    # _matches(q, t) is q == t or stem(q) == stem(t); stem(q) == stem(t) for t == q
    # already, so "q in tokens or stem(q) in stems" is the same test.
    fields = [(KEYWORD_WEIGHT, note.keywords, _stems_of(note, "keywords")),
              (2.0, note.id_tokens, _stems_of(note, "id_tokens"))]
    if body_weight:
        fields.append((body_weight, note.body_tokens, _stems_of(note, "body_tokens")))
    total = 0.0
    for q in query_tokens:
        sq = stem_token(q)
        total += max((w for w, toks, stems in fields if q in toks or sq in stems), default=0.0)
    return total


def ollama_models(timeout: float = PROBE_TIMEOUT) -> list[str]:
    """Names of the models pulled into Ollama. Raises OSError (URLError included)
    or ValueError when nothing usable answers at OLLAMA_URL."""
    with urllib.request.urlopen(f"{OLLAMA_URL}/api/tags", timeout=timeout) as resp:
        data = json.load(resp)
    if not isinstance(data, dict) or not isinstance(data.get("models", []), list):
        raise ValueError("unexpected /api/tags response")
    return [m.get("name", "") for m in data.get("models", []) if isinstance(m, dict)]


def has_embed_model(names: list[str]) -> bool:
    # `ollama pull bge-m3` lists as bge-m3:latest; a tagged EMBED_MODEL must match exactly.
    wanted = {EMBED_MODEL} if ":" in EMBED_MODEL else {EMBED_MODEL, f"{EMBED_MODEL}:latest"}
    return any(name in wanted for name in names)


def update_all_command() -> str:
    """The single command that updates the engine (any channel), everything that
    depends on it and, with --all, the user-level files; hints and doctor print it."""
    return f'python "{ENGINE / "tools" / "graph.py"}" update --all'


def pull_hint() -> str:
    return f"run: ollama pull {EMBED_MODEL}"


def embed_error(exc: Exception) -> str:
    """What went wrong with an embedding call, with the fix when it is known."""
    if isinstance(exc, urllib.error.HTTPError) and exc.code == 404:
        try:
            detail = exc.read().decode("utf-8", "replace")
        except (OSError, ValueError):
            detail = ""
        if "model" in detail.lower() or not detail:
            return f"Ollama has no {EMBED_MODEL} model; {pull_hint()}"
        # An Ollama without /api/embed (before 0.3) answers 404 for the route itself.
        return f"{exc}; is Ollama up to date and {EMBED_MODEL} pulled? {pull_hint()}"
    if isinstance(exc, TimeoutError) or "timed out" in str(exc):
        return f"no answer from Ollama at {OLLAMA_URL} ({exc})"
    return str(exc)


def _ollama_is_local() -> bool:
    host = (urllib.parse.urlparse(OLLAMA_URL).hostname or "").lower()
    return host in ("127.0.0.1", "localhost")


def autostart_enabled() -> bool:
    """On by default; VAULT_OLLAMA_AUTOSTART=0 turns it off. Read per call (not at
    import) so a test run can switch it off after the modules are loaded."""
    return os.environ.get("VAULT_OLLAMA_AUTOSTART", "1").strip().lower() not in (
        "0", "false", "no", "off")


def start_ollama() -> bool:
    """Start `ollama serve` detached and wait up to OLLAMA_START_TIMEOUT for it to
    answer. Does nothing (False) when autostart is off, `ollama` is not on PATH or
    OLLAMA_URL is not local. The process outlives this one; it is never stopped."""
    if not autostart_enabled() or not _ollama_is_local():
        return False
    exe = shutil.which("ollama")
    if not exe:
        return False
    kwargs: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
                    "stderr": subprocess.DEVNULL}
    if sys.platform == "win32":
        kwargs["creationflags"] = (subprocess.DETACHED_PROCESS
                                   | subprocess.CREATE_NEW_PROCESS_GROUP
                                   | subprocess.CREATE_NO_WINDOW)
    else:
        kwargs["start_new_session"] = True
    try:
        subprocess.Popen([exe, "serve"], **kwargs)
    except OSError:
        return False
    print(f"vault: Ollama was not running; started `ollama serve` "
          f"(waiting up to {OLLAMA_START_TIMEOUT:g}s; disable: VAULT_OLLAMA_AUTOSTART=0)",
          file=sys.stderr)
    deadline = time.monotonic() + OLLAMA_START_TIMEOUT
    while time.monotonic() < deadline:
        time.sleep(0.5)
        try:
            ollama_models(timeout=1)
            return True
        except urllib.error.HTTPError:
            return True  # it answers, just not with a models list
        except (OSError, ValueError):
            pass
    return False


def _probe_ollama() -> None:
    """Fail in seconds when nothing answers at OLLAMA_URL, or when EMBED_MODEL was
    never pulled, instead of spending EMBED_TIMEOUT (sized for loading the model)
    on a dead server, a hung /api/embed, or a model that was never going to load."""
    try:
        try:
            names = ollama_models(timeout=PROBE_TIMEOUT)
        except urllib.error.HTTPError:
            return  # it answered, just not with a models list; /api/embed tells what is missing
        except ValueError:
            return  # unexpected /api/tags shape; let /api/embed speak for itself
        except OSError:
            # Nothing answered (refused or timed out): try starting it once, then re-ask.
            if not start_ollama():
                raise
            names = ollama_models(timeout=PROBE_TIMEOUT)
    except urllib.error.HTTPError:
        return
    except ValueError:
        return
    if not has_embed_model(names):
        raise ValueError(f"Ollama has no {EMBED_MODEL} model; {pull_hint()}")


def _embed(texts: list[str]) -> list[list[float]]:
    _probe_ollama()
    body = json.dumps({"model": EMBED_MODEL, "input": texts, "keep_alive": KEEP_ALIVE})
    req = urllib.request.Request(f"{OLLAMA_URL}/api/embed", data=body.encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=EMBED_TIMEOUT) as resp:
        vectors = json.load(resp)["embeddings"]
    out = []
    for v in vectors:
        norm = math.sqrt(sum(x * x for x in v)) or 1.0
        out.append([round(x / norm, 5) for x in v])
    return out


def chunks(note: Note) -> list[str]:
    """One chunk per bullet, table row or paragraph line, prefixed with its context.

    Embedding a whole note blurs mixed topics together; small chunks keep each
    statement distinct and the note scores by its best chunk.
    """
    # Keywords are left to the keyword matcher: as a bag of words they embed loosely
    # and match unrelated queries.
    out = []
    section = ""
    header: list[str] = []  # column names of the current table
    body = re.sub(r"```.*?```", "", note.body, flags=re.S).replace("`", "").replace("**", "")
    lines = [line.strip() for line in body.split("\n")]
    for i, line in enumerate(lines):
        if not line or re.fullmatch(r"[|\-:\s]+", line):
            continue
        if line.startswith("#"):
            section = line.lstrip("#").strip()
            continue
        if line.startswith("|"):
            cells = [c.strip() for c in line.strip("|").split("|")]
            is_header = i + 1 < len(lines) and re.fullmatch(r"\|?[\s:|-]+\|?", lines[i + 1] or "x")
            if is_header:
                header = cells
                continue
            # Pair cells with column names so a bare row like "Backend | Java" keeps its meaning.
            text = "; ".join(f"{h}: {c}" if h else c for h, c in zip(header + [""] * len(cells), cells))
        else:
            header = []
            text = re.sub(r"^[-*]\s+|^\d+\.\s+", "", line)
        context = note.title if section in ("", note.title) else f"{note.title} / {section}"
        out.append(f"{context}: {text}")
    return out or [note.title]


# Smallest piece a refused chunk is split into: the text after its context prefix.
# A chunk is already one line; a line longer than this is still split on whitespace.
EMBED_SPLIT_FLOOR = 50


def _split_chunk(text: str) -> tuple[str, str] | None:
    """Two halves of a chunk, cut at whitespace nearest the middle (a line break first),
    or None at the floor. Nothing is dropped: the halves' bodies join back to the
    original body, and the second half repeats the context prefix (text up to the
    first ": ") so it still says what it is about."""
    cut = text.find(": ")
    prefix = text[:cut + 2] if cut >= 0 else ""
    body = text[len(prefix):]
    if len(body) <= EMBED_SPLIT_FLOOR:
        return None
    mid = len(body) // 2
    spots = [m.start() for m in re.finditer(r"\n", body)] or \
            [m.start() for m in re.finditer(r"\s", body)]
    spots = [i for i in spots if 0 < i < len(body)]
    i = min(spots, key=lambda k: abs(k - mid)) if spots else mid
    return prefix + body[:i], prefix + body[i:]


def _sanitize_embed_text(text: str) -> str:
    """Drop control characters (keeping tab and line breaks) and characters that are not
    valid Unicode text (lone surrogates, noncharacters, U+FFFE/U+FFFF). Nothing else."""
    out = []
    for ch in text:
        cp = ord(ch)
        if 0xD800 <= cp <= 0xDFFF or cp & 0xFFFE == 0xFFFE or 0xFDD0 <= cp <= 0xFDEF:
            continue
        if cp < 0x20 and ch not in "\t\n\r" or 0x7F <= cp <= 0x9F:
            continue
        out.append(ch)
    return "".join(out)


def _embed_isolated(texts: list[str], known_bad: bool = False) -> list[tuple[list[list[float]], bool]]:
    """Embed `texts` after a batch request got HTTP 400. Per text: (vectors, lost).
    A refused batch is bisected; a refused single text is split in two and each half
    retried the same way (recursively, never truncated); at the floor it is retried
    once with sanitised text. Only then is it given up: lost=True for that piece.
    Errors other than HTTP 400 propagate, so the caller falls back as before."""
    if not texts:
        return []
    if not known_bad:  # the caller may already have seen this exact request refused
        try:
            return [([v], False) for v in _embed(texts)]
        except urllib.error.HTTPError as exc:
            if exc.code != 400:
                raise
    if len(texts) > 1:
        mid = len(texts) // 2
        return _embed_isolated(texts[:mid]) + _embed_isolated(texts[mid:])
    text = texts[0]
    halves = _split_chunk(text)
    if halves:
        parts = [h for h in halves if h.split(": ", 1)[-1].strip()]
        results = _embed_isolated(parts)
        return [([v for vs, _ in results for v in vs], any(lost for _, lost in results))]
    clean = _sanitize_embed_text(text)
    if clean != text and clean.strip():
        try:
            return [(_embed([clean]), False)]
        except urllib.error.HTTPError as exc:
            if exc.code != 400:
                raise
    return [([], True)]


def _note_skipped(graph: "Graph", nid: str, index: int) -> None:
    """Record a chunk Ollama refused even at the floor: a stderr warning with the note id
    and chunk number only (never its text) and a `embed_skipped` usage.log event."""
    print(f"warning: chunk {index} of note {nid} could not be embedded (HTTP 400); "
          "the note stays findable by keyword", file=sys.stderr)
    log_usage(graph.paths, {"event": "embed_skipped", "note": nid, "chunk": index,
                            "reason": "ollama error, HTTP 400"})


def quarantine_embeddings(embed_cache: Path, problem: str) -> Path | None:
    """Move a corrupt embeddings cache aside (embeddings.json.corrupt-<timestamp>) so
    the next successful embed call rebuilds it; keyword retrieval covers the gap."""
    target = embed_cache.with_name(f"{embed_cache.name}.corrupt-{datetime.now():%Y%m%d-%H%M%S}")
    try:
        os.replace(embed_cache, target)
    except OSError:
        target = None
    print(f"WARN: {embed_cache} {problem}; "
          + (f"moved to {target.name}" if target else "could not move it aside")
          + ", rebuilding when Ollama is reachable (keyword search until then)", file=sys.stderr)
    return target


EMBED_BATCH = 64  # chunks per /api/embed request: a cold cache is thousands of chunks
# When a dict, refresh_embeddings keeps the parsed cache in it between calls (eval sets
# this so a 140 MB embeddings.json is read once per run). None: parse on every call.
EMBED_MEMO: dict | None = None


def _read_embeddings(path: Path) -> tuple[dict, str | None]:
    """(parsed cache, None) or ({}, why it is unusable): one read and one parse, with the
    same verdicts as state_json_problem(path) followed by load_state_json(path)."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}, None
    except (OSError, UnicodeDecodeError) as exc:
        return {}, f"cannot be read ({exc.__class__.__name__})"
    if CONFLICT_MARKER_RE.search(text):
        return {}, "contains git conflict markers"
    if not text.strip():
        return {}, None
    try:
        data = json.loads(text)
    except ValueError as exc:
        return {}, f"is not valid JSON ({exc})"
    if not isinstance(data, dict):
        return {}, "is not a JSON dict"
    return data, None


def _stat_key(path: Path):
    try:
        st = Path(path).stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


def refresh_embeddings(graph: Graph, query: str | None = None) -> tuple[dict, list | None]:
    """Embed changed notes (and the query), EMBED_BATCH chunks per request. Returns
    (cache, query vector)."""
    embed_cache = graph.paths.embed_cache
    cache = {"model": EMBED_MODEL, "notes": {}}
    memo = EMBED_MEMO
    key = _stat_key(embed_cache)
    if memo is not None and key is not None and memo.get("path") == str(embed_cache) \
            and memo.get("key") == key:
        loaded, problem = memo["cache"], None
    else:
        loaded, problem = _read_embeddings(embed_cache)
    if memo is not None:
        memo.clear()  # set again only once the file on disk matches the dict
    if not problem and loaded.get("model") == EMBED_MODEL \
            and not isinstance(loaded.get("notes"), dict):
        problem = "has no usable \"notes\" table"
    if problem:
        quarantine_embeddings(embed_cache, problem)
    elif loaded.get("model") == EMBED_MODEL:
        cache = loaded
    notes = cache["notes"]
    stale, texts = [], []  # texts: every non-blank chunk of the stale notes, in order
    for nid, note in graph.notes.items():
        parts = chunks(note)
        digest = hashlib.sha1("\n".join(parts).encode("utf-8")).hexdigest()
        if notes.get(nid, {}).get("hash") != digest:
            stale.append((nid, digest, parts))
            texts.extend(p for p in parts if p.strip())  # a blank chunk is never sent
    removed = [nid for nid in notes if nid not in graph.notes]
    per_text: list = []  # per_text[i]: ([vectors], lost) for texts[i]
    qvec = None
    state = {"si": 0, "pos": 0}

    def finalize() -> None:
        """Store every stale note whose chunks are all embedded by now."""
        while state["si"] < len(stale):
            nid, digest, parts = stale[state["si"]]
            need = sum(1 for p in parts if p.strip())
            if state["pos"] + need > len(per_text):
                return
            entry_vectors, skipped = [], []
            for i, part in enumerate(parts):
                if not part.strip():
                    continue
                found, lost = per_text[state["pos"]]
                state["pos"] += 1
                entry_vectors.extend(found)
                if lost:
                    skipped.append(i)
                    _note_skipped(graph, nid, i)
            notes[nid] = {"hash": digest, "vectors": entry_vectors}
            if skipped:
                notes[nid]["skipped"] = skipped
            state["si"] += 1

    def save() -> None:
        embed_cache.parent.mkdir(exist_ok=True)
        atomic_write_text(embed_cache, json.dumps(cache))

    try:
        batches = [texts[i:i + EMBED_BATCH] for i in range(0, len(texts), EMBED_BATCH)]
        for n, batch in enumerate(batches, 1):
            with_query = bool(query) and n == len(batches)
            try:
                vectors = _embed(batch + ([query] if with_query else []))
                per_text.extend(([v], False) for v in vectors[:len(batch)])
                if with_query:
                    qvec = vectors[len(batch)]
            except urllib.error.HTTPError as exc:
                if exc.code != 400:
                    raise
                # One bad input fails the whole request: embed the query alone (the
                # semantic path must survive), then bisect the batch to isolate what
                # Ollama refuses. With the query in the refused request the chunks
                # alone may be fine.
                if with_query:
                    qvec = _embed([query])[0]
                per_text.extend(_embed_isolated(batch, known_bad=not with_query))
            finalize()
            if len(batches) > 4 and (n % 10 == 0 or n == len(batches)):  # a cold cache only
                print(f"embedding: {min(n * EMBED_BATCH, len(texts))}/{len(texts)} chunks",
                      file=sys.stderr)
        if not batches and query:
            qvec = _embed([query])[0]
    except BaseException:
        # Interrupted or failed part-way: keep the notes already embedded.
        finalize()
        if state["si"]:
            try:
                save()
            except OSError:
                pass
        raise
    finalize()
    for nid in removed:
        del notes[nid]
    if stale or removed:
        save()
    if memo is not None:
        memo.update(path=str(embed_cache), key=_stat_key(embed_cache), cache=cache)
    return cache, qvec


# How the last seed() call retrieved: read by `context` for its header line and log.
RETRIEVAL: dict = {"mode": "keyword", "reason": "not run"}


def keyword_reason(exc: Exception, message: str) -> str:
    """Short label for why embeddings were unavailable, as far as it can be told.
    `message` is embed_error(exc), passed in because it reads the HTTP body once."""
    if "Ollama has no" in message and "model" in message:
        return "model missing"
    if isinstance(exc, urllib.error.HTTPError):
        return f"ollama error, HTTP {exc.code}"
    if isinstance(exc, (urllib.error.URLError, TimeoutError)) or "timed out" in str(exc):
        return "ollama unreachable"
    return "embedding failed"


def retrieval_header() -> str:
    if RETRIEVAL["mode"] == "semantic":
        return f"<!-- retrieval: semantic ({EMBED_MODEL}) + keyword -->"
    return f"<!-- retrieval: keyword-only ({RETRIEVAL['reason']}) -->"


def semantic_scores(graph: Graph, text: str) -> dict[str, float] | None:
    """Sharpened cosine similarity per note, or None when Ollama is unavailable."""
    try:
        cache, qvec = refresh_embeddings(graph, text)
    except (urllib.error.URLError, OSError, KeyError, ValueError) as exc:
        message = embed_error(exc)
        RETRIEVAL.update(mode="keyword", reason=keyword_reason(exc, message))
        print(f"warning: semantic search unavailable ({message}); keyword match only",
              file=sys.stderr)
        return None
    # A note whose chunks were all refused has no vector: it scores lowest here and
    # stays findable by keyword.
    cosines = {nid: max((sum(map(operator.mul, qvec, v))
                         for v in cache["notes"][nid]["vectors"]), default=-1.0)
               for nid in graph.notes}
    best = max(cosines.values(), default=0.0)
    if best < SEMANTIC_FLOOR:
        return {}
    return {nid: math.exp((c - best) / SEMANTIC_TEMPERATURE) for nid, c in cosines.items()}


def seed(graph: Graph, text: str, explicit: list[str], semantic: bool = True,
         project_notes: list[str] = ()) -> dict[str, float]:
    seeds: dict[str, float] = {}
    for target in explicit:
        nid, error = graph.resolve(target)
        if error:
            sys.exit("seed " + graph.not_found(target, error))
        seeds[nid] = 1.0
    query = [t for t in tokenize(text) if len(t) >= 3 and t not in STOPWORDS]
    if not semantic:
        RETRIEVAL.update(mode="keyword", reason="disabled by --no-semantic")
    elif not text.strip():
        RETRIEVAL.update(mode="keyword", reason="no query text")
    sem = semantic_scores(graph, text) if semantic and text.strip() else None
    if sem is not None:
        RETRIEVAL.update(mode="semantic", reason="")
    lexical: dict[str, float] = {}
    if query:
        # Embeddings already cover note bodies; body keyword hits (e.g. "git" in
        # "git reposu") only add noise then, so they are a fallback-only signal.
        body_weight = 0.0 if sem is not None else FALLBACK_BODY_WEIGHT
        scores = {nid: score(n, query, body_weight) for nid, n in graph.notes.items()}
        best = max(scores.values(), default=0.0)
        if sem is None:
            # Relative to the best match alone, a lone body hit would score 1.0
            # whenever nothing better exists, as in a new vault.
            best = max(best, KEYWORD_WEIGHT)
        if best > 0:
            lexical = {nid: s / best for nid, s in scores.items()}
    if sem:
        combined = {nid: SEMANTIC_WEIGHT * sem[nid] + (1 - SEMANTIC_WEIGHT) * lexical.get(nid, 0.0)
                    for nid in graph.notes}
        best = max(combined.values())
        combined = {nid: s / best for nid, s in combined.items()}
    else:
        combined = lexical
    for nid, s in combined.items():
        if s >= SEED_RATIO:
            seeds[nid] = max(seeds.get(nid, 0.0), s)
    # Every project note is seeded, but the budget may not fit them all: status and
    # overview come first, the rest in order of relevance to the task.
    for nid in project_notes:
        if is_project_entry(nid, graph.notes[nid].meta if nid in graph.notes else None):
            project_score = 1.0
        else:
            project_score = PROJECT_SEED + (0.99 - PROJECT_SEED) * combined.get(nid, 0.0)
        seeds[nid] = max(seeds.get(nid, 0.0), project_score)
    return seeds


def spread(graph: Graph, seeds: dict[str, float], threshold: float, depth: int):
    activation = dict(seeds)
    via: dict[str, str | None] = {nid: None for nid in seeds}
    frontier = [nid for nid, a in seeds.items() if a >= threshold]
    for _ in range(depth):
        nxt = []
        for nid in frontier:
            for other, w in graph.adjacency[nid].items():
                a = activation[nid] * w
                if a >= threshold and a > activation.get(other, 0.0):
                    activation[other] = a
                    via[other] = nid
                    nxt.append(other)
        if not nxt:
            break
        frontier = nxt
    return activation, via


def retrieve(graph: Graph, text: str, seeds: list[str], threshold: float, depth: int,
             include_core: bool = True, semantic: bool = True,
             project_notes: list[str] = ()) -> list[dict]:
    activation, via = spread(graph, seed(graph, text, seeds, semantic, project_notes),
                             threshold, depth)
    results = {
        nid: {"id": nid, "activation": round(a, 3), "via": via[nid], "core": False}
        for nid, a in activation.items() if a >= threshold
    }
    if include_core:
        for nid, note in graph.notes.items():
            if note.core:
                results[nid] = {"id": nid, "activation": 1.0, "via": None, "core": True}
    # Finished tasks stay in the graph as history but are no longer loaded as context;
    # what they taught belongs in the project's status/notes.
    for nid in [n for n in results if is_done_task(graph.notes[n])]:
        del results[nid]
    return sorted(results.values(), key=lambda r: (not r["core"], -r["activation"], r["id"]))


def learned_share(graph: Graph, nid: str, via: str | None) -> float:
    """Share of the edge that activated `nid` (the via -> nid edge) that is learned.
    Spreading uses weight = clamp(base + learned) per edge, so the exact split of
    an activation is only known for that single edge: this is positive learned
    weight / (base + positive learned weight), 0.0 for seeds and core notes (no
    edge) and for edges without learned weight. A proxy for multi-hop paths: only
    the last hop is looked at."""
    if not via:
        return 0.0
    key = pair(via, nid)
    learned = max(graph.learned.get(key, 0.0), 0.0)
    total = max(graph.base.get(key, 0.0), 0.0) + learned
    return round(learned / total, 2) if total > 0 else 0.0


def project_entry(nid: str, meta: dict | None = None) -> str | None:
    """The project a note is an entry note of, or None. The one place that decides it:
    projects/<name>/<name>-status and -overview, and any note under projects/<name>/
    whose frontmatter says `entry: true`. `context` loads the entry notes of the
    active projects like core notes, outside the budget."""
    parts = nid.split("/")
    if len(parts) < 3 or parts[0] != "projects":
        return None
    if len(parts) == 3 and parts[2] in (f"{parts[1]}-status", f"{parts[1]}-overview"):
        return parts[1]
    if isinstance(meta, dict) and meta.get("entry") is True:
        return parts[1]
    return None


def is_project_entry(nid: str, meta: dict | None = None) -> bool:
    return project_entry(nid, meta) is not None


def status_note_config(paths: Paths) -> dict:
    """Section headings of the project status and history notes: English defaults,
    overridden by vault.config.json under "status_note" (recent_heading, journal_heading)."""
    out = {"recent_heading": "Where we are", "journal_heading": "Journal"}
    raw = load_state_json(paths.config_file).get("status_note")
    if isinstance(raw, dict):
        for key in out:
            if isinstance(raw.get(key), str) and raw[key].strip():
                out[key] = raw[key].strip()
    return out


DATED_ITEM = re.compile(r"^- (\d{4}-\d{2}-\d{2})")


def section_span(lines: list[str], heading: str) -> tuple[int, int] | None:
    """(start, end) line indexes of the body of `## <heading>` (case-insensitive,
    trimmed): after the heading line, up to the next `## ` heading or the end."""
    want = heading.strip().casefold()
    for i, line in enumerate(lines):
        if line.startswith("## ") and line[3:].strip().casefold() == want:
            end = next((j for j in range(i + 1, len(lines)) if lines[j].startswith("## ")),
                       len(lines))
            return i + 1, end
    return None


def dated_items(section_text: str) -> list[tuple[str, str]]:
    """Top-level `- YYYY-MM-DD ...` bullets of a section with their indented
    continuation lines, as (date, text); text has no trailing newline."""
    return [(d, "\n".join(ls)) for d, _, ls in dated_item_lines(section_text.split("\n"))]


def dated_item_lines(lines: list[str]) -> list[tuple[str, int, list[str]]]:
    """(date, index of the first line, the item's lines) for each dated item in `lines`."""
    items: list[tuple[str, int, list[str]]] = []
    current: list[str] | None = None
    for i, line in enumerate(lines):
        match = DATED_ITEM.match(line)
        if match:
            current = [line]
            items.append((match.group(1), i, current))
        elif current is not None and line[:1] in (" ", "\t") and line.strip():
            current.append(line)
        else:
            current = None
    return items


def status_note_id(project: str) -> str:
    return f"projects/{project}/{project}-status"


def status_note_warning(paths: Paths, project: str) -> list[str]:
    """Lines `reinforce` prints when the project's entry notes outgrew their limits."""
    command = f'python "{Path(__file__).resolve()}" rotate {project}'
    out: list[str] = []
    status = paths.data / (status_note_id(project) + ".md")
    if status.is_file():
        try:
            _, body = parse_frontmatter(status.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError):
            body = ""
        heading = status_note_config(paths)["recent_heading"]
        lines = body.split("\n")
        span = section_span(lines, heading)
        count = len(dated_items("\n".join(lines[span[0]:span[1]]))) if span else 0
        facts = []
        if count > MAX_STATUS_ITEMS:
            facts.append(f'{count} dated items under "{heading}" (max {MAX_STATUS_ITEMS})')
        if len(body) > MAX_ENTRY_CHARS:
            facts.append(f"{len(body)} chars (max {MAX_ENTRY_CHARS})")
        if facts:
            out.append(f"WARN: {status_note_id(project)} has {' and '.join(facts)}; "
                       f"run: {command}")
    overview = paths.data / f"projects/{project}/{project}-overview.md"
    if overview.is_file():
        try:
            _, body = parse_frontmatter(overview.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError):
            body = ""
        if len(body) > MAX_ENTRY_CHARS:
            out.append(f"WARN: projects/{project}/{project}-overview has {len(body)} chars "
                       f"(max {MAX_ENTRY_CHARS}); move older content to {project}-history by hand")
    return out


def is_done_task(note: Note) -> bool:
    return note.meta.get("type") == "task" and note.meta.get("status") == "done"


def task_acceptance_lines(body: str) -> list[str]:
    """All non-blank lines of the fenced block under `## Acceptance` (or `## Kabul`)."""
    out: list[str] = []
    in_section = in_fence = False
    for line in body.splitlines():
        if re.match(r"^##\s", line) and not in_fence:
            in_section = bool(re.match(r"^##\s+(Acceptance|Kabul)\s*$", line, re.I))
            continue
        if not in_section:
            continue
        if line.strip().startswith("```"):
            if in_fence:
                if out:
                    break
                in_fence = False
            else:
                in_fence = True
            continue
        if in_fence and line.strip():
            out.append(line.strip())
    return out


MULTILINE_ACCEPTANCE_HINT = "join the commands with && on one line"


def task_acceptance_command(body: str) -> str | None:
    """First non-blank line of the fenced block under `## Acceptance` (or `## Kabul`).

    Returns None when there is no such heading or no non-blank line in a fenced
    block. A block holding the bare word `human` returns "human". Callers that run
    the command must first refuse blocks where `task_acceptance_lines` has more
    than one line (see `task_acceptance_multiline`).
    """
    lines = task_acceptance_lines(body)
    if not lines:
        return None
    return "human" if lines[0].lower() == "human" else lines[0]


def task_acceptance_multiline(body: str) -> bool:
    """True when the acceptance block has more than one non-blank line."""
    return len(task_acceptance_lines(body)) > 1


def task_files_section(body: str) -> str | None:
    """Text under `## Files` (or `## Dosyalar`), without HTML comments and bare `-` lines.

    Returns None when there is no such heading or nothing left after cleaning.
    """
    lines: list[str] = []
    in_section = in_fence = False
    for line in body.splitlines():
        if line.strip().startswith("```"):
            in_fence = not in_fence
        elif re.match(r"^##\s", line) and not in_fence:
            in_section = bool(re.match(r"^##\s+(Files|Dosyalar)\s*$", line, re.I))
            continue
        if in_section:
            lines.append(line)
    text = re.sub(r"<!--.*?-->", "", "\n".join(lines), flags=re.S)
    kept = [ln.rstrip() for ln in text.splitlines() if ln.strip() not in ("", "-", "*")]
    label = re.compile(r"^\s*(?:[-*]\s+)?do not touch\s*:\s*$", re.I)

    def indent(ln: str) -> int:
        return len(ln) - len(ln.lstrip())

    out = []
    for i, ln in enumerate(kept):
        if label.match(ln):
            nxt = kept[i + 1] if i + 1 < len(kept) else None
            if nxt is None or indent(nxt) <= indent(ln):
                continue
        out.append(ln)
    return "\n".join(out) if out else None


# --- project detection --------------------------------------------------------

# The pure folder helpers live in orch_gate (one definition, shared with the hooks'
# folder-scope gate). Their state-file reads use graph's warning loader.
orch_gate.state_loader = lambda path, expect=dict: load_state_json(path, expect)
project_roots = orch_gate.project_roots
_as_root = orch_gate._as_root
longest_prefix_match = orch_gate.longest_prefix_match
_valid_project_name = orch_gate._valid_project_name
parse_map_value = orch_gate.parse_map_value
project_map = orch_gate.project_map
worktree_main_repo = orch_gate.worktree_main_repo


def has_project_notes(paths: Paths, name: str) -> bool:
    """True when the data folder holds notes under projects/<name>/."""
    notes_root = paths.data / "projects" / name
    return notes_root.is_dir() and any(notes_root.rglob("*.md"))


def resolve_project(cwd: Path, paths: Paths, _worktree: bool = True
                    ) -> tuple[str | None, list[str], str]:
    """(project, also, source) for `cwd`; source is "map", "root" or "none".

    Order: a path inside the engine or the data folder is not a project, even if it
    also happens to sit under a configured root, unless projects/<folder>/ notes
    exist (then the user develops that folder and it counts as one); then
    project_map (longest matching folder); then the first folder under a project
    root; then, for a linked git worktree, the same detection for its main repo."""
    cwd = cwd.resolve()
    for excluded in (paths.engine.resolve(), paths.data.resolve()):
        if cwd == excluded or excluded in cwd.parents:
            if has_project_notes(paths, excluded.name):
                return excluded.name, [], "root"
            return None, [], "none"
    mapped = project_map(paths)
    hit = longest_prefix_match(str(cwd), mapped, os.path.normcase, os.sep)
    if hit is not None:
        project, also = mapped[hit]
        return project, list(also), "map"
    for root in project_roots(paths):
        if root in cwd.parents:
            return cwd.relative_to(root).parts[0], [], "root"
    if _worktree:
        main = worktree_main_repo(cwd)
        if main is not None and main != cwd:
            return resolve_project(main, paths, _worktree=False)
    return None, [], "none"


def detect_project(cwd: Path, paths: Paths) -> str | None:
    """The project name for `cwd`, or None outside any project (see resolve_project)."""
    return resolve_project(cwd, paths)[0]


# --- personal data guard -----------------------------------------------------
# KVKK personal data and secrets must never reach a vault repository.
# Checksums (TCKN, IBAN, Luhn) keep random digit runs from raising false alarms.
# Phone numbers and SSNs have no checksum: only the formats listed next to their
# patterns are caught, with the separators people write them with.
# Real people's names cannot be caught reliably by pattern; that part relies on
# masking by the agent (defaults/standards/data-policy.md, the data-policy note).

GUARD_IGNORE = "guard:ignore"


def data_policy_hint() -> str:
    """Where the data rules are, for block messages: the engine's default note
    (the data repo has no standards/ folder unless the user adds one)."""
    return f"the data-policy note, {(ENGINE / 'defaults' / 'standards' / 'data-policy.md').as_posix()}"


EMAIL_ALLOW = re.compile(
    r"@(?:example\.(?:com|org|net)|anthropic\.com|users\.noreply\.github\.com)$", re.I)


def _tckn_ok(s: str) -> bool:
    d = [int(c) for c in s]
    return (d[0] != 0 and d[9] == (sum(d[0:9:2]) * 7 - sum(d[1:8:2])) % 10
            and d[10] == sum(d[:10]) % 10)


# IBAN length per country (SWIFT IBAN registry); an unknown country code or a
# wrong length is not an IBAN, whatever the checksum says.
IBAN_LENGTHS = {
    "AD": 24, "AE": 23, "AL": 28, "AT": 20, "AZ": 28, "BA": 20, "BE": 16, "BG": 22, "BH": 22,
    "BI": 27, "BR": 29, "BY": 28, "CH": 21, "CR": 22, "CY": 28, "CZ": 24, "DE": 22, "DJ": 27,
    "DK": 18, "DO": 28, "EE": 20, "EG": 29, "ES": 24, "FI": 18, "FK": 18, "FO": 18, "FR": 27,
    "GB": 22, "GE": 22, "GI": 23, "GL": 18, "GR": 27, "GT": 28, "HR": 21, "HU": 28, "IE": 22,
    "IL": 23, "IQ": 23, "IS": 26, "IT": 27, "JO": 30, "KW": 30, "KZ": 20, "LB": 28, "LC": 32,
    "LI": 21, "LT": 20, "LU": 20, "LV": 21, "LY": 25, "MC": 27, "MD": 24, "ME": 22, "MK": 19,
    "MN": 20, "MR": 27, "MT": 31, "MU": 30, "NI": 28, "NL": 18, "NO": 15, "OM": 23, "PK": 24,
    "PL": 28, "PS": 29, "PT": 25, "QA": 29, "RO": 24, "RS": 22, "RU": 33, "SA": 24, "SC": 31,
    "SD": 18, "SE": 24, "SI": 19, "SK": 24, "SM": 27, "SO": 23, "ST": 25, "SV": 28, "TL": 23,
    "TN": 24, "TR": 26, "UA": 29, "VA": 22, "VG": 24, "XK": 20, "YE": 30,
}


def _iban_ok(s: str) -> bool:
    length = IBAN_LENGTHS.get(s[:2].upper(), 0)
    # Groups may be separated by spaces or hyphens (or not at all); a trailing
    # group after a grouped IBAN joins the match, so drop groups from the end
    # until what is left fits the country's IBAN length.
    groups = re.split(r"[ -]+", s.upper())
    while len(groups) > 1 and len("".join(groups)) > length:
        groups.pop()
    s = "".join(groups)
    if not length or len(s) != length:
        return False
    return int("".join(str(int(c, 36)) for c in s[4:] + s[:4])) % 97 == 1


def _intl_phone_ok(s: str) -> bool:
    # Unbroken +digits is also how signed numbers are written, so it needs the
    # 10+ digits of a real E.164 number; with separators 8 are enough.
    digits = sum(c.isdigit() for c in s)
    return digits >= (8 if re.search(r"[ ()-]", s) else 10)


def _ssn_ok(s: str) -> bool:
    # Never issued: area 000, 666 or 900-999, group 00, serial 0000.
    area, group, serial = s.split("-")
    return area not in ("000", "666") and area[0] != "9" and group != "00" and serial != "0000"


def _luhn_ok(s: str) -> bool:
    digits = [int(c) for c in re.sub(r"\D", "", s)][::-1]
    total = sum(d if i % 2 == 0 else (d * 2 - 9 if d * 2 > 9 else d * 2)
                for i, d in enumerate(digits))
    return total % 10 == 0


GUARD_PATTERNS = [
    ("TCKN", re.compile(r"(?<!\d)[1-9]\d{10}(?!\d)"), _tckn_ok),
    # Any country: printed in groups of four (space- or hyphen-separated) or
    # unbroken, upper or lower case; length and mod-97 decide, not the casing.
    ("IBAN", re.compile(r"\b(?i:[a-z]{2}\d{2}(?:[ -]?[a-z0-9]{4}){2,7}(?:[ -]?[a-z0-9]{1,3})?)\b"),
     _iban_ok),
    ("card number", re.compile(r"(?<![\d.])\d(?:[ -]?\d){12,18}(?![\d.])"), _luhn_ok),
    # Turkish national formats: 0NNN NNN NN NN, (0NNN) NNN NN NN, 5NN NNN NN NN,
    # also written with dots as the separator (0NNN.NNN.NN.NN).
    ("phone", re.compile(r"(?<![\d+])(?:\+90|0)[ .-]?\(?[2-5]\d{2}\)?[ .-]?\d{3}[ .-]?\d{2}[ .-]?\d{2}(?!\d)"), None),
    ("phone", re.compile(r"(?<!\d)5\d{2}[ .-]\d{3}[ .-]\d{2}[ .-]\d{2}(?!\d)"), None),
    # International (E.164) with a leading +: up to 15 digits, spaces, dashes or
    # parentheses between them. +90 is left to the Turkish patterns above.
    ("phone", re.compile(r"(?<![\w+.])\+(?!90)[1-9](?:[ ()-]{0,2}\d){7,14}(?!\w|[.,]\d)"), _intl_phone_ok),
    # US/Canada: (NNN) NNN-NNNN, NNN-NNN-NNNN, 1-NNN-NNN-NNNN, NNN.NNN.NNNN (separators required).
    ("phone", re.compile(r"(?<![\w.+-])(?:1[ .-])?(?:\([2-9]\d{2}\) ?|[2-9]\d{2}([.-]))"
                         r"[2-9]\d{2}(?(1)\1|[.-])\d{4}(?![\w-]|\.\d)"), None),
    # UK: 0NN NNNN NNNN, 07NNN NNNNNN (with the spaces, as they are written),
    # and the mobile form also unspaced (07NNNNNNNNN, 11 digits total).
    ("phone", re.compile(r"(?<![\d+])0(?:\d{2} \d{4} \d{4}|7\d{3} \d{6}|7\d{9})(?!\w)"), None),
    # US Social Security number, dashed form only (a bare 9-digit run is too common).
    ("SSN", re.compile(r"(?<![\w-])\d{3}-\d{2}-\d{4}(?![\w-])"), _ssn_ok),
    # The last label must contain a letter, so `python@3.12` is not an address.
    ("email", re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[A-Za-z][\w-]*"), lambda m: not EMAIL_ALLOW.search(m)),
    ("private key", re.compile(r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY-----"), None),
    ("token", re.compile(r"\b(?:AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{36,}|github_pat_\w{22,}"
                         r"|sk-(?:ant-)?[A-Za-z0-9_-]{20,}|xox[abprs]-[A-Za-z0-9-]{10,})"), None),
    ("credential in URL", re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s/:@]+:[^\s/@]+@"), None),
    ("password", re.compile(r"(?i)\b(?:password|passwd|pwd|parola|şifre)\s*[:=]\s*(?![<*{$]|x{3})\S{4,}"), None),
]


def scan_line(line: str) -> list[str]:
    if GUARD_IGNORE in line:
        return []
    found = []  # one entry per kind: several phone patterns may match the same number
    for label, pattern, valid in GUARD_PATTERNS:
        if label not in found and any(valid is None or valid(m.group(0))
                                      for m in pattern.finditer(line)):
            found.append(label)
    return found


def _repo_root() -> Path:
    """Git top-level of the current working directory, so guard/leakcheck work on
    whichever repo (engine or a data repo) they are invoked from."""
    out = subprocess.run(["git", "rev-parse", "--show-toplevel"],
                          capture_output=True, text=True, encoding="utf-8", check=True).stdout
    return Path(out.strip())


def _git_dir(root: Path) -> Path:
    """Real .git directory for root, resolved via git so a worktree's shared
    common dir (where .git/info lives) is found rather than its private one."""
    out = subprocess.run(["git", "rev-parse", "--git-common-dir"], cwd=root,
                          capture_output=True, text=True, encoding="utf-8", check=True).stdout.strip()
    p = Path(out)
    return p if p.is_absolute() else root / p


def _staged_lines(root: Path) -> list[tuple[str, int, str]]:
    """Added lines of the staged diff as (path, line number, text)."""
    diff = subprocess.run(
        ["git", "diff", "--cached", "-U0", "--no-color", "--diff-filter=ACMR"],
        cwd=root, capture_output=True, text=True, encoding="utf-8", check=True).stdout
    out, path, lineno = [], "", 0
    for line in diff.splitlines():
        if line.startswith("+++ "):
            path = line[6:] if line.startswith("+++ b/") else ""
        elif line.startswith("@@"):
            lineno = int(re.search(r"\+(\d+)", line).group(1))
        elif line.startswith("+") and path:
            out.append((path, lineno, line[1:]))
            lineno += 1
    return out


def cmd_guard(args) -> None:
    root = _repo_root()
    if args.staged:
        lines = _staged_lines(root)
    elif args.message_file:
        text = Path(args.message_file).read_text(encoding="utf-8", errors="replace")
        lines = [("commit message", i, l) for i, l in enumerate(text.splitlines(), 1)
                 if not l.startswith("#")]
    else:
        paths = args.paths or subprocess.run(
            ["git", "ls-files"], cwd=root, capture_output=True, text=True,
            encoding="utf-8", check=True).stdout.splitlines()
        lines = []
        for p in paths:
            full = Path(p) if Path(p).is_absolute() else root / p
            try:
                text = full.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            lines += [(p, i, l) for i, l in enumerate(text.splitlines(), 1)]
    # Report only where and what kind: echoing the value would leak it into logs.
    findings = [(p, n, label) for p, n, text in lines for label in scan_line(text)]
    for p, n, label in findings:
        print(f"{p}:{n}: possible {label}")
    if findings:
        sys.exit(f"blocked: {len(findings)} possible personal data / secret match(es). Mask them "
                 f"(see {data_policy_hint()}) or, if a false alarm, add '{GUARD_IGNORE}' to the line.")
    print("guard: clean")


# --- engine leak check ---------------------------------------------------------
# The ENGINE repo (this one) must never contain a user's content or identity;
# that belongs in per-user DATA repos. leakcheck runs the guard patterns above
# plus path- and identity-based checks scoped to whichever repo it runs in.

CONTENT_TOP_DIRS = {"profile", "projects", "notes", "inbox", "decisions", ".graph"}
CONTENT_TOP_FILES = {"vault.config.json"}
# Example/scaffold content shipped by the engine lives under these, not the repo top level.
CONTENT_EXEMPT_PREFIXES = ("defaults/", "templates/")


def _is_user_content_path(p: str) -> bool:
    """True for a path that is user content and must not live in the engine repo."""
    norm = p.replace("\\", "/")
    if norm.startswith(CONTENT_EXEMPT_PREFIXES):
        return False
    first, sep, rest = norm.partition("/")
    if sep and first in CONTENT_TOP_DIRS:
        return True
    return not sep and norm in CONTENT_TOP_FILES


def _origin_owner(root: Path) -> str | None:
    """Owner of the GitHub `origin` remote (https or ssh form), if any."""
    url = subprocess.run(["git", "remote", "get-url", "origin"], cwd=root, capture_output=True,
                         text=True, encoding="utf-8").stdout.strip()
    m = re.search(r"github\.com[:/]+([^/]+)/", url)
    return m.group(1) if m else None


def _leak_terms(root: Path) -> list[tuple[str, str]]:
    """(term, kind) pairs that would identify the user: home path, git identity,
    and an optional local (never committed) denylist."""
    terms: list[tuple[str, str]] = []
    home = str(Path.home())
    for variant in {home, home.replace("\\", "/"), home.replace("/", "\\")}:
        if len(variant) >= 4:
            terms.append((variant, "home path"))
    owner = _origin_owner(root)
    for key in ("user.name", "user.email"):
        val = subprocess.run(["git", "config", key], cwd=root, capture_output=True,
                              text=True, encoding="utf-8").stdout.strip()
        # A maintainer's handle that equals the repo owner is already public in
        # every clone URL; flagging it would block each README link.
        if key == "user.name" and owner and val.casefold() == owner.casefold():
            continue
        if len(val) >= 4:
            terms.append((val, "git identity"))
    try:
        deny = (_git_dir(root) / "info" / "vault-denylist").read_text(encoding="utf-8")
    except OSError:
        deny = ""
    for line in deny.splitlines():
        line = line.strip()
        if line and not line.startswith("#") and len(line) >= 4:
            terms.append((line, "denylist term"))
    return terms


def _scan_leak(line: str, terms: list[tuple[str, str]]) -> list[str]:
    if GUARD_IGNORE in line:
        return []
    found = scan_line(line)
    low = line.lower()
    found += [kind for term, kind in terms if term.lower() in low]
    return found


def cmd_leakcheck(args) -> None:
    root = _repo_root()
    terms = _leak_terms(root)
    findings: list[tuple[str, int, str]] = []
    if args.message_file:
        text = Path(args.message_file).read_text(encoding="utf-8", errors="replace")
        lines = [("commit message", i, l) for i, l in enumerate(text.splitlines(), 1)
                 if not l.startswith("#")]
    elif args.staged:
        paths = subprocess.run(
            ["git", "diff", "--cached", "--name-only", "--diff-filter=ACMR"],
            cwd=root, capture_output=True, text=True, encoding="utf-8", check=True).stdout.splitlines()
        findings += [(p, 0, "user content path") for p in paths if _is_user_content_path(p)]
        lines = _staged_lines(root)
    else:
        paths = args.paths or subprocess.run(
            ["git", "ls-files"], cwd=root, capture_output=True, text=True,
            encoding="utf-8", check=True).stdout.splitlines()
        findings += [(p, 0, "user content path") for p in paths if _is_user_content_path(p)]
        lines = []
        for p in paths:
            full = Path(p) if Path(p).is_absolute() else root / p
            try:
                text = full.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            lines += [(p, i, l) for i, l in enumerate(text.splitlines(), 1)]
    # Report only where and what kind: echoing the value would leak it into logs.
    findings += [(p, n, label) for p, n, text in lines for label in _scan_leak(text, terms)]
    for p, n, label in findings:
        print(f"{p}:{n}: possible {label}" if n else f"{p}: {label}")
    if findings:
        sys.exit(f"blocked: {len(findings)} leak risk(s). The engine repo must not contain user content "
                 f"(it belongs in a data repo) or secrets (defaults/standards/data-policy.md); add "
                 f"'{GUARD_IGNORE}' to a line if it's a false alarm.")
    print("leakcheck: clean")


# --- usage log ---------------------------------------------------------------

# Set only while `doctor --live` runs its probe task in this process: every usage.log
# event written meanwhile carries "probe": true and readers skip those by default.
PROBE: dict = {"on": False, "task": ""}


def log_usage(paths: Paths, event: dict) -> None:
    # Telemetry must never break retrieval, so write errors are ignored.
    agent, session = detect_agent()
    event = {"ts": datetime.now().isoformat(timespec="seconds"), "agent": agent,
             "session": session, "machine": machine_name(paths), **event}
    if agent == "codex":
        event["codex_mode"] = orch_gate.codex_mode()
    if PROBE["on"]:
        event["probe"] = True
    try:
        usage_log = paths.usage_log
        usage_log.parent.mkdir(exist_ok=True)
        with usage_log.open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(event, ensure_ascii=False) + "\n")
        trim_usage_log(paths)
    except OSError:
        pass


def _usage_ts(line: str) -> datetime | None:
    """Local naive timestamp of a usage.log line, None if it has no parsable ts."""
    try:
        ts = datetime.fromisoformat(str(json.loads(line)["ts"]))
    except (ValueError, KeyError, TypeError):
        return None
    return ts.astimezone().replace(tzinfo=None) if ts.tzinfo is not None else ts


def trim_usage_log(paths: Paths, now: datetime | None = None) -> int:
    """Drop usage.log lines older than USAGE_LOG_KEEP_DAYS; return how many were
    removed. Cheap trigger: the file is append-only, so only its first dated line
    (read within the first 50 lines) is checked, and the rewrite happens only when
    that one is past the cutoff -- in practice about once a day. Lines whose ts
    can't be parsed are kept. The rewrite is atomic (temp file + os.replace) and
    any OSError is swallowed. Only graph.py trims, never the hooks."""
    cutoff = (now or datetime.now()) - timedelta(days=USAGE_LOG_KEEP_DAYS)
    try:
        usage_log = paths.usage_log
        with usage_log.open(encoding="utf-8") as f:
            for _, line in zip(range(50), f):
                ts = _usage_ts(line)
                if ts is not None:
                    break
            else:
                return 0
            if ts >= cutoff:
                return 0
        kept, dropped = [], 0
        for line in usage_log.read_text(encoding="utf-8").splitlines(keepends=True):
            ts = _usage_ts(line)
            if ts is not None and ts < cutoff:
                dropped += 1
            else:
                kept.append(line)
        atomic_write_text(usage_log, "".join(kept))
        return dropped
    except (OSError, ValueError):
        return 0


def read_usage(paths: Paths, include_probe: bool = False) -> list[dict]:
    """usage.log events; the `doctor --live` probe events are left out unless asked for."""
    usage_log = paths.usage_log
    if not usage_log.exists():
        return []
    events = []
    for line in usage_log.read_text(encoding="utf-8").splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if include_probe or not (isinstance(event, dict) and event.get("probe")):
            events.append(event)
    return events


# --- commands ----------------------------------------------------------------

def output_size(text: str) -> int:
    """UTF-8 bytes `print(text)` adds to the output."""
    return len(text.encode("utf-8")) + 1


def output_room(required_texts, fixed_lines, optional_ids, cap=None) -> int:
    """Bytes left under the output cap for task notes: the cap minus the core and
    entry note blocks, the fixed lines and the longest "omitted over budget" line the
    optional ids could produce. Never negative."""
    cap = CONTEXT_OUTPUT_CAP if cap is None else cap
    longest = sorted(optional_ids, key=lambda i: -len(i.encode("utf-8")))[:OMITTED_LISTED]
    omitted_line = (f"<!-- omitted over budget: {', '.join(longest)}"
                    f" (+{len(optional_ids)} more) -->")
    spent = (sum(output_size(t) for t in required_texts)
             + sum(output_size(x) for x in fixed_lines) + output_size(omitted_line))
    return max(cap - spent, 0)


def apply_output_cap(blocks, pre, mid, load_line, load_shown, post, cap=None):
    """Drop whole note blocks until the total output fits `cap` UTF-8 bytes.

    Order: task notes, then project entry notes, lowest activation first in each
    group. Core notes and the fixed lines (`pre`, `mid`, `post`, load hint) are never
    dropped. Returns (kept, removed, omitted_line, warn_line)."""
    cap = CONTEXT_OUTPUT_CAP if cap is None else cap

    size = output_size
    fixed = sum(size(x) for x in pre + mid + post)
    if load_shown:
        fixed += size(load_line)
    total = fixed + sum(size(b["text"]) for b in blocks)
    if total <= cap:
        return blocks, [], "", ""
    order = {"task": 0, "entry": 1}
    candidates = sorted((b for b in blocks if b["kind"] in order),
                        key=lambda b: (order[b["kind"]], b["activation"], -blocks.index(b)))
    removed = []
    drop_ids = set()

    def cap_line() -> str:
        return (f"<!-- omitted over output cap ({total_before} bytes > {cap}): "
                f"{', '.join(b['id'] for b in removed)} -->")

    total_before = total
    for b in candidates:
        removed.append(b)
        drop_ids.add(b["id"])
        kept = [x for x in blocks if x["id"] not in drop_ids]
        total = (fixed + sum(size(x["text"]) for x in kept) + size(cap_line())
                 + (0 if load_shown else size(load_line)))
        if total <= cap:
            break
    kept = [x for x in blocks if x["id"] not in drop_ids]
    warn = ""
    if total > cap:
        warn = (f"<!-- WARN: core notes alone exceed output cap ({total} bytes > {cap}); "
                f"shorten core notes -->")
    return kept, removed, (cap_line() if removed else ""), warn


def cmd_query(args, content: bool) -> None:
    paths = default_paths()
    graph = Graph(paths)
    also: list[str] = []
    if args.project:  # an explicit project: the map is not consulted
        project, project_source = args.project, "flag"
    elif args.no_project:
        project, project_source = None, "none"
    else:
        project, also, project_source = resolve_project(Path.cwd(), paths)
    if project and getattr(args, "also", None):
        also = [args.also]
    also = [a for a in also if a != project]
    project_seeds = (sorted(nid for nid in graph.notes if nid.startswith(f"projects/{project}/"))
                     if project else [])
    # The other project contributes its entry notes only, never the rest of its notes.
    also_seeds = sorted(nid for nid, n in graph.notes.items()
                        if project_entry(nid, n.meta) in also and nid not in project_seeds)
    active = ({project} | set(also)) if project else set()
    results = retrieve(graph, args.text, args.seed, args.threshold, args.depth,
                       include_core=content or args.core, semantic=not args.no_semantic,
                       project_notes=project_seeds + also_seeds)
    if content and detect_agent()[0] == "codex" and orch_gate.codex_mode() == "direct":
        # A directly opened Codex session is a free agent: the load list leaves out the
        # notes marked `layer: orchestration`. Only this list; the graph itself is
        # untouched, so show, reinforce, lint and query still see those notes.
        results = [r for r in results
                   if graph.notes[r["id"]].meta.get("layer") != ORCHESTRATION_LAYER]
    if args.json:
        print(json.dumps(results, indent=2, ensure_ascii=False))
        return
    pre: list[str] = []
    action: list[str] = []  # plain lines printed just before the `reinforce` hint (warning first)
    if content:
        pre.append(retrieval_header())
        discovery = sys.modules.get("discovery")
        graph_cmd = f'python "{Path(__file__).resolve()}"'
        if project:
            skipped = discovery is not None and project in discovery.skip_list(paths)
            if not project_seeds and not skipped:
                action.append(f"ACTION REQUIRED: {project} has no vault notes. Ask the user "
                              f"whether to add it: {graph_cmd} projects --ask (to stop: "
                              f"{graph_cmd} projects --skip {project}; if this folder belongs "
                              f"to another project, map it with `machine --map <folder>={project}`)")
        elif discovery is not None:
            # Cache-only: `context` must never scan or shell out to git on every prompt.
            skip = set(discovery.skip_list(paths))
            missing = [p["name"] for p in discovery.cached_only(paths)
                      if p["name"] not in skip and not has_project_notes(paths, p["name"])]
            if missing:
                action.append(f"ACTION REQUIRED: {len(missing)} discovered projects have no vault "
                              f"notes ({', '.join(missing)}). Ask the user which to add: "
                              f"{graph_cmd} projects --ask (to stop: {graph_cmd} projects "
                              f"--skip <project>)")
        # Reads .git/HEAD only: `context` never spawns git.
        branch_warn = branch_warning(paths.data)
        if branch_warn:
            action.insert(0, f"WARNING: {branch_warn}")
    if not results:
        for line in pre:
            print(line)
        print("No notes above threshold.")
        for line in action:
            print(line)
        return
    if not content:
        for r in results:
            origin = "core" if r["core"] else (f"via {r['via']}" if r["via"] else "seed")
            print(f"{r['activation']:.3f}  {r['id']}  ({origin})")
        return
    # Core notes and the project's status/overview always go in and do not count
    # against the budget, so all of it is left for task-relevant notes. Those follow
    # in activation order. A note that does not fit is skipped (listed as omitted)
    # and later notes that do fit still load; no note is cut to fill the budget.
    load_line = f"<!-- load a note: python \"{Path(__file__).resolve()}\" show --body <id> -->"
    post: list[str] = []
    task = ""
    if not args.no_log:
        task = ("probe-" if PROBE["on"] else "") + secrets.token_hex(3)
        shadow = sys.modules.get("decision_shadow")
        if shadow is not None and not PROBE["on"]:
            hint = shadow.context_hint(paths, task, graph_cmd)
            if hint:
                post.append(hint)
        update = sys.modules.get("update")
        if update is not None:
            hint = update.context_hint(paths)
            if hint:
                post.append(hint)
        # Cheap (no subprocess: just the status() helpers already used by doctor)
        # and never allowed to fail context itself.
        try:
            claude_hooks = sys.modules.get("claude_hooks")
            codex_hooks = sys.modules.get("codex_hooks")
            models = sys.modules.get("models")
            onboarding = sys.modules.get("onboarding")
            claude_dirs = sys.modules.get("claude_dirs")
            stale_agents = False
            memory_only = runtime_profile(paths.data) == "memory"
            if claude_hooks is not None or models is not None:
                dirs = claude_dirs.registered(paths.data) if claude_dirs is not None else [
                    claude_config_dir()]
                for claude_dir in [d for d in dirs if d.is_dir()]:
                    settings = claude_dir / "settings.json"
                    if claude_hooks is None:
                        stale = False
                    elif memory_only:
                        stale = claude_hooks.status(settings, profile="memory")[0] != "OK"
                    else:
                        stale = claude_hooks.status(settings)[0] != "OK"
                    if not memory_only:
                        if not stale and models is not None:
                            result = models.status(paths.data, settings, claude_dir / "agents")
                            stale = result is not None and result[0] != "OK"
                        if not stale and onboarding is not None:
                            stale = bool(getattr(onboarding, "refreshable_claude_agents",
                                                     onboarding.stale_claude_agents)(
                                             claude_dir / "agents", paths.data)
                                         or getattr(onboarding, "stale_claude_skills", lambda d: [])(claude_dir))
                    if stale:
                        stale_agents = True
                        break
            codex_home = codex_hooks.codex_home() if codex_hooks is not None and not memory_only else None
            if codex_home is not None and codex_home.is_dir():
                checks = codex_hooks.statuses()
                # The model/effort line cannot be fixed by the engine; only hooks and
                # workers count as something `update` repairs.
                # (an INFO worker line = files the user edited; update keeps them)
                if any(level in ("WARN", "FAIL") for level, _message in
                       (checks[0], checks[-1])):
                    stale_agents = True
            if stale_agents:
                post.append(f"<!-- Claude Code/Codex hooks, model or worker settings are out of "
                      f"date on this computer: ask the user once, then run "
                      f"{update_all_command()} (works on every channel) -->")
            if codex_hooks is not None:
                unapproved = codex_hooks.pointer_hook_warning()
                if unapproved:
                    post.append(f"<!-- {unapproved} -->")
            user_config = sys.modules.get("user_config")
            if user_config is not None and not memory_only and user_config.has_drift(paths):
                post.append(f"<!-- User-level Codex/Claude config differs from the vault templates: "
                      f"ask the user once, then run {update_all_command()} -->")
        except Exception:
            pass
        # The warning and action lines go just before the hint: the hint stays the last line.
        post.extend(action)
        action = []
        # Absolute and quoted so the hint works when pasted from any cwd, not just this repo's.
        # The command ends the line and runs as shown, so an agent that copies it
        # literally when no note helped still closes the task.
        post.append(f"<!-- when done, append the ids of the notes that actually helped (if none "
              f"did, append nothing; optionally add --outcome ok|partial|fail, and --rework "
              f"if the work needed a redo): python \"{Path(__file__).resolve()}\" reinforce "
              f"--task {task} -->")
    post.extend(action)  # only with --no-log (no hint): the action lines end the output
    # The task notes also have to fit what the output cap leaves after the core and
    # entry notes and the fixed lines; otherwise the budget picks notes that the cap
    # then drops whole, and only core and entry notes reach the agent. So a task note
    # loads only if it fits both the budget (characters) and that room (bytes); one
    # that does not is skipped like any over-budget note and smaller ones still load.
    budget = args.budget * CHARS_PER_TOKEN
    used, omitted, loaded, core_loaded = 0, [], [], []
    blocks = []  # printed note blocks: {"id", "text", "kind": core|entry|task, "activation"}
    # Compact per-note data for the usage log: {id: [rank, activation, via, learned_share]}
    scores = {r["id"]: [rank, round(r["activation"], 3), r["via"],
                        learned_share(graph, r["id"], r["via"])]
              for rank, r in enumerate(results, 1)}
    prepared = []
    for r in results:
        note = graph.notes[r["id"]]
        origin = "core" if r["core"] else (f"via {r['via']}" if r["via"] else "seed")
        header = f"<!-- note: {note.id} | activation: {r['activation']:.3f} | {origin} -->\n"
        body = note.body.rstrip()
        required = r["core"] or (r["via"] is None
                                 and project_entry(note.id, note.meta) in active)
        prepared.append((r, note, header, body, required))
    optional_ids = [note.id for _r, note, _h, _b, required in prepared if not required]
    room = output_room([header + body + "\n" for _r, _n, header, body, required in prepared
                        if required], pre + post + [load_line], optional_ids)
    used_bytes = 0
    for r, note, header, body, required in prepared:
        if not required:
            cost = output_size(header + body + "\n")
            if used + len(header) + len(body) > budget or used_bytes + cost > room:
                omitted.append(note.id)
                continue
            used += len(header) + len(body)
            used_bytes += cost
        if r["core"]:
            core_loaded.append(note.id)
        else:
            loaded.append(note.id)
        blocks.append({"id": note.id, "text": header + body + "\n", "activation": r["activation"],
                       "kind": "core" if r["core"] else ("entry" if required else "task")})
    mid = []
    if omitted:
        more = len(omitted) - OMITTED_LISTED
        mid.append(f"<!-- omitted over budget: {', '.join(omitted[:OMITTED_LISTED])}"
                   f"{f' (+{more} more)' if more > 0 else ''} -->")
    kept, cap_removed, cap_line, warn_line = apply_output_cap(
        blocks, pre, mid, load_line, bool(omitted), post)
    removed_ids = [b["id"] for b in cap_removed]
    if removed_ids:
        omitted.extend(removed_ids)
        loaded = [nid for nid in loaded if nid not in removed_ids]
    for line in pre:
        print(line)
    for b in kept:
        print(b["text"])
    for line in mid:
        print(line)
    if cap_line:
        print(cap_line)
    if omitted:
        print(load_line)
    for line in post:
        print(line)
    if warn_line:
        print(warn_line)
    if not args.no_log:
        log_usage(paths, {"event": "context", "task": task, "query": args.text,
                          "notes": loaded, "core": core_loaded, "omitted": omitted,
                          "retrieval": RETRIEVAL["mode"],
                          "fallback_reason": (RETRIEVAL["reason"]
                                              if RETRIEVAL["mode"] != "semantic" else ""),
                          "scores": scores, "project": project, "also": also,
                          "project_source": project_source})


def cmd_index(_args) -> None:
    graph = Graph()
    try:
        cache, _ = refresh_embeddings(graph)
    except (urllib.error.URLError, OSError, KeyError, ValueError) as exc:
        sys.exit(f"embedding failed: {embed_error(exc)}")
    count = sum(len(n["vectors"]) for n in cache["notes"].values())
    print(f"{len(cache['notes'])} notes, {count} chunks embedded with {EMBED_MODEL}")


# Accepted in place of an empty note list, unless a note has that name.
NO_NOTES_WORDS = {"none"}
OUTCOMES = ("ok", "partial", "fail")


def cmd_reinforce(args) -> None:
    paths = default_paths()
    graph = Graph(paths)
    ids = []
    for target in args.notes:
        nid, error = graph.resolve(target)
        if error and target.strip().casefold() in NO_NOTES_WORDS:
            continue  # `reinforce --task X none`: an agent saying no note helped
        if error == "missing" and graph._is_skipped(target):
            print(f"[[{target}]] belongs to the orchestration layer, which is off in this "
                  f"session ({graph.layer_off_cause()}); not counted")
            continue
        if error:
            sys.exit(f"[[{target}]] {error}")
        if nid not in ids:
            ids.append(nid)
    if not ids and not args.task:
        sys.exit("reinforce needs notes, or --task to record that none were useful")
    # Fewer than two notes strengthens nothing but still closes the task in the
    # usage log: "only one note / no note helped" is a useful signal too.
    if args.task and not any(e.get("event") == "context" and e.get("task") == args.task
                             for e in read_usage(paths, include_probe=True)):
        print(f"WARN: task {args.task} not found in any context event of usage.log",
              file=sys.stderr)
    event = {"event": "reinforce", "task": args.task, "notes": ids}
    outcome = getattr(args, "outcome", None)
    if outcome:
        event["outcome"] = outcome
    if getattr(args, "rework", False):
        event["rework"] = True
    is_codex = detect_agent()[0] == "codex" and not PROBE["on"]
    # Codex completion call: it already reinforced this task with the same notes but no
    # outcome, and this call only adds the outcome -- the edges were strengthened once.
    completion = bool(is_codex and outcome and args.task and any(
        e.get("event") == "reinforce" and e.get("task") == args.task and not e.get("outcome")
        and set(e.get("notes") or []) == set(ids) for e in read_usage(paths)))
    log_usage(paths, event)
    if completion:
        print(f"outcome {outcome} recorded for task {args.task}; edges were already strengthened")
        return
    if PROBE["on"]:
        # doctor --live: only the marked log line. No feedback send, update check, decay
        # stamp/decay, learned-file write or commit.
        print("probe: outcome recorded; nothing else touched")
        return
    # A task just ended: the opt-in feedback module may send (throttled, never raises).
    feedback = sys.modules.get("feedback")
    if feedback is not None:
        feedback.maybe_auto_send(paths)
    update = sys.modules.get("update")
    if update is not None:
        update.maybe_check(paths)
    # Before the new edges are added, so this task's reinforcement is not decayed.
    maybe_auto_decay(graph)
    if len(ids) < 2:
        print(f"recorded {len(ids)} used note(s); no edge to strengthen")
    else:
        _require_writable(paths)  # before printing changes that would not be saved
        for a, b in combinations(ids, 2):
            before = graph.weight(a, b)
            graph.add_learned(pair(a, b), args.rate * (1.0 - before))
            print(f"{a} <-> {b}: {before:.3f} -> {graph.weight(a, b):.3f}")
        graph.save_learned()
    # Committed here rather than left for the agent's note commit (AGENTS.md step
    # 4): most tasks write no note, and the file would stay uncommitted for good.
    graph.commit_learned("chore: update learned links")
    project = detect_project(Path.cwd(), paths)
    if project:
        for line in status_note_warning(paths, project):
            print(line)
    if is_codex and not outcome:
        # Codex agents tend to leave --outcome out; one extra line asks for the rerun.
        # The rerun writes the outcome record but does not strengthen the edges again.
        note_args = "".join(f" {i}" for i in ids) if ids else " none"
        task_arg = f" --task {args.task}" if args.task else ""
        print(f"Outcome missing: rerun with --outcome ok|partial|fail: python \"{Path(__file__).resolve()}\" "
              f"reinforce{task_arg}{note_args} --outcome ok")


DELIBERATE_FALLBACKS = {"disabled by --no-semantic", "no query text"}


def _in_range(event: dict, since: str | None, until: str | None) -> bool:
    if not since and not until:
        return True
    day = str(event.get("ts") or "")[:10]
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        return False
    return not ((since and day < since) or (until and day > until))


def _merged_reinforces(events: list) -> list[tuple[int, dict]]:
    """(index of the task's LAST record in `events`, merged record) per logical reinforce,
    ordered by that index. See merged_reinforces."""
    recs = [(i, e) for i, e in enumerate(events)
            if isinstance(e, dict) and e.get("event") == "reinforce"]
    by_task: dict[str, list[tuple[int, dict]]] = {}
    for i, e in recs:
        if e.get("task"):
            by_task.setdefault(e["task"], []).append((i, e))
    out: list[tuple[int, dict]] = []
    for i, e in recs:
        task = e.get("task")
        if not task:
            out.append((i, dict(e)))
            continue
        group = by_task[task]
        if group[-1][0] != i:
            continue
        merged = dict(e)
        notes = [n for _, r in group for n in (r.get("notes") or [])]
        merged["notes"] = list(dict.fromkeys(notes))
        if not merged.get("outcome"):
            earlier = [r["outcome"] for _, r in group if r.get("outcome")]
            if earlier:
                merged["outcome"] = earlier[-1]
        if not merged.get("rework") and any(r.get("rework") for _, r in group):
            merged["rework"] = True
        out.append((i, merged))
    return out


def merged_reinforces(events: list) -> list[dict]:
    """One logical `reinforce` per task from a usage.log (a Codex rerun that adds the
    outcome must not count twice). Fields come from the task's LAST record; `notes` is
    the order-preserving union over all its records; an outcome (or rework flag) recorded
    earlier survives a later record that lacks it. Records without a task are all kept.
    Returns new dicts, ordered by the position of the last record; inputs are not mutated."""
    return [m for _, m in _merged_reinforces(events)]


def retrieval_stats(events: list[dict], since: str | None = None,
                    until: str | None = None) -> dict:
    """Retrieval health proxies from usage.log events. Each metric skips events that lack
    the fields it needs and reports its own sample size `n`; nothing here raises on old logs."""
    events = [e for e in events if isinstance(e, dict) and _in_range(e, since, until)]
    contexts = {}
    for e in events:
        if e.get("event") == "context" and e.get("task"):
            contexts.setdefault(e["task"], e)
    all_ctx = [e for e in events if e.get("event") == "context"]
    reinforces = merged_reinforces(events)
    reinforced: dict[str, set] = {}
    for e in reinforces:
        if e.get("task"):
            reinforced[e["task"]] = set(e.get("notes") or [])

    def ratio(num, den):
        return round(num / den, 3) if den else None

    prec, hit, loaded_sum = [], 0, 0
    cov, cov_hit, cov_sum = [], 0, 0
    om_hit, om_den, ranks = 0, 0, []
    for task, ctx in contexts.items():
        if task not in reinforced or "notes" not in ctx:
            continue
        loaded, used = set(ctx["notes"]), reinforced[task]
        if loaded:
            prec.append(len(used & loaded) / len(loaded))
            hit += len(used & loaded)
            loaded_sum += len(loaded)
        if "core" not in ctx:
            continue
        wanted = used - set(ctx["core"])
        omitted = list(ctx.get("omitted") or [])
        if wanted:
            cov.append(len(wanted & loaded) / len(wanted))
            cov_hit += len(wanted & loaded)
            cov_sum += len(wanted)
        om_den += len(wanted)
        for nid in wanted & set(omitted):
            om_hit += 1
            score = (ctx.get("scores") or {}).get(nid)
            ranks.append(score[0] if score else omitted.index(nid) + 1)

    shows = [e for e in events if e.get("event") == "show" and "from_omitted" in e]
    shown_closed = [e for e in shows if e.get("task") in reinforced]
    shown_used = sum(1 for e in shown_closed if e.get("note") in reinforced[e["task"]])

    modes = [c for c in all_ctx if "retrieval" in c]
    keyword = [c for c in modes if c["retrieval"] != "semantic"]
    deliberate = sum(1 for c in keyword if c.get("fallback_reason") in DELIBERATE_FALLBACKS)
    unspecified = sum(1 for c in keyword if not c.get("fallback_reason"))
    by_reason: dict[str, int] = {}
    for c in keyword:
        label = str(c.get("fallback_reason") or "unspecified")
        by_reason[label] = by_reason.get(label, 0) + 1

    shares = [sc[3] for c in all_ctx if c.get("scores")
              for nid in c.get("notes") or [] if isinstance(sc := c["scores"].get(nid), list)
              and len(sc) > 3 and isinstance(sc[3], (int, float))]
    scored = sum(1 for c in all_ctx if c.get("scores"))

    closed = sum(1 for c in all_ctx if c.get("task") in reinforced)
    return {
        "precision": {"n": len(prec), "macro": ratio(sum(prec), len(prec)),
                      "micro": ratio(hit, loaded_sum)},
        "coverage": {"n": len(cov), "macro": ratio(sum(cov), len(cov)),
                     "micro": ratio(cov_hit, cov_sum)},
        "reinforced_from_omitted": {"n": om_den, "count": om_hit, "share": ratio(om_hit, om_den),
                                    "median_rank": statistics.median(ranks) if ranks else None},
        "show": {"n": len(shows), "from_omitted": ratio(sum(1 for e in shows if e["from_omitted"]),
                                                       len(shows)),
                 "later_reinforced": ratio(shown_used, len(shown_closed)),
                 "closed_n": len(shown_closed)},
        "keyword_fallback": {"n": len(modes), "count": len(keyword), "rate": ratio(len(keyword), len(modes)),
                             "deliberate": deliberate, "unspecified": unspecified,
                             "failure": len(keyword) - deliberate - unspecified,
                             "by_reason": dict(sorted(by_reason.items(), key=lambda kv: (-kv[1], kv[0])))},
        "learning": {"n": scored, "notes": len(shares),
                     "mean_learned_share": ratio(sum(shares), len(shares))},
        "closure": {"contexts": len(all_ctx), "closed": closed, "rate": ratio(closed, len(all_ctx)),
                    "reinforces": len(reinforces),
                    "empty_reinforces": sum(1 for e in reinforces if not e.get("notes"))},
    }


def format_retrieval_stats(r: dict) -> str:
    def pct(v):
        return "-" if v is None else f"{v:.0%}"

    p, c, o, s = r["precision"], r["coverage"], r["reinforced_from_omitted"], r["show"]
    k, lrn, cl = r["keyword_fallback"], r["learning"], r["closure"]
    rank = "-" if o["median_rank"] is None else f"{o['median_rank']:g}"
    return "\n".join([
        f"precision proxy:    macro {pct(p['macro'])}, micro {pct(p['micro'])} (n={p['n']} tasks)",
        f"coverage proxy:     macro {pct(c['macro'])}, micro {pct(c['micro'])} (n={c['n']} tasks)",
        f"reinforced from omitted: {pct(o['share'])} ({o['count']}/{o['n']} notes), "
        f"median omitted rank {rank}",
        f"show pulls:         {s['n']}, from omitted {pct(s['from_omitted'])}, "
        f"later reinforced {pct(s['later_reinforced'])} (n={s['closed_n']})",
        f"keyword fallback:   {k['count']}/{k['n']} ({pct(k['rate'])}), deliberate {k['deliberate']}, "
        f"failure {k['failure']}, unspecified {k['unspecified']}",
        "  by reason:        " + (", ".join(f"{name} {n}" for name, n in k["by_reason"].items())
                                  or "-"),
        f"learned share:      mean {pct(lrn['mean_learned_share'])} of {lrn['notes']} loaded notes "
        f"({lrn['n']} contexts with scores)",
        f"closure:            {cl['closed']}/{cl['contexts']} contexts reinforced ({pct(cl['rate'])}), "
        f"{cl['empty_reinforces']}/{cl['reinforces']} reinforces empty",
    ])


def subagent_budget_stats(events: list[dict]) -> dict:
    """Per role (`agent_type`), from `subagent_stop` events that carry budget fields
    (`turns`, or the older `budget_class`): {role: {n, turns_p50, turns_p90, tokens_p50, tokens_p90, warn, hit}}.
    n and the percentiles are per event; warn/hit are per worker (highest level wins)."""
    by_class: dict[str, list[dict]] = {}
    for e in events:
        if (e.get("event") == "subagent_stop" and e.get("agent_type")
                and (isinstance(e.get("turns"), int) or e.get("budget_class"))):
            by_class.setdefault(str(e["agent_type"]), []).append(e)
    result = {}
    if not by_class:
        return result
    import token_stats
    for name in sorted(by_class):
        mine = by_class[name]
        turns = [int(e["turns"]) for e in mine if isinstance(e.get("turns"), int)]
        tokens = [int(e["tokens"]) for e in mine if isinstance(e.get("tokens"), int)]
        # warn/hit count workers, not events: a worker resumed after a block logs a
        # second stop. Identity: agent_id, else session+agent_type, else the event itself.
        levels: dict = {}
        for i, e in enumerate(mine):
            if e.get("agent_id"):
                key = ("id", str(e["agent_id"]))
            elif e.get("session") and e.get("agent_type"):
                key = ("sa", str(e["session"]), str(e["agent_type"]))
            else:
                key = ("ev", i)
            rank = {"block": 2, "warn": 1}.get(e.get("budget_hit"), 0)
            if rank > {"block": 2, "warn": 1}.get(levels.get(key), 0):
                levels[key] = e["budget_hit"]
            else:
                levels.setdefault(key, None)
        result[name] = {
            "n": len(mine),
            "turns_p50": token_stats.percentile(turns, 0.5),
            "turns_p90": token_stats.percentile(turns, 0.9),
            "tokens_p50": token_stats.percentile(tokens, 0.5),
            "tokens_p90": token_stats.percentile(tokens, 0.9),
            "warn": sum(1 for lvl in levels.values() if lvl == "warn"),
            "hit": sum(1 for lvl in levels.values() if lvl == "block"),
        }
    return result


def queue_run_stats(events: list[dict]) -> dict:
    """From `queue_run` events (written by `queue-runner`): {runs, outcomes: {outcome: n},
    ran, usd_total, usd_mean, duration_mean_s, turns_mean}. `ran` counts runs that reached
    the claude step (outcome pr, or blocked with a task); the means are over those only."""
    runs = [e for e in events if e.get("event") == "queue_run"]
    if not runs:
        return {}
    outcomes = Counter(str(e.get("outcome") or "unknown") for e in runs)
    ran = [e for e in runs if e.get("outcome") in ("pr", "blocked") and e.get("task")]

    def mean(key):
        vals = [float(e[key]) for e in ran if isinstance(e.get(key), (int, float))]
        return sum(vals) / len(vals) if vals else 0.0

    total = sum(float(e["usd"]) for e in ran if isinstance(e.get("usd"), (int, float)))
    return {"runs": len(runs), "outcomes": dict(sorted(outcomes.items())), "ran": len(ran),
            "usd_total": total, "usd_mean": total / len(ran) if ran else 0.0,
            "duration_mean_s": mean("duration_s"), "turns_mean": mean("turns")}


def channel_stats(events: list[dict]) -> dict:
    """Two-channel view from usage.log. `codex`: `codex_exec` events (written by
    codex_worker); runs with `events_missing` or a null token field are unknown, so they
    are counted in `runs_missing_events` and left out of the token sums, turns and
    the token fields of `by_profile`. `claude`: `subagent_stop` events by Claude agents
    (turns, total tokens; usage.log does not hold Claude's input/cache/output split, so
    those are null)."""
    keys = ("input_tokens", "cached_input_tokens", "output_tokens")
    execs = [e for e in events if e.get("event") == "codex_exec"]

    def known(e):
        return not e.get("events_missing") and all(isinstance(e.get(k), int) for k in keys)

    def tally(group):
        ok = [e for e in group if known(e)]
        return {"runs": len(group), "runs_missing_events": len(group) - len(ok),
                "input": sum(e["input_tokens"] for e in ok),
                "cached": sum(e["cached_input_tokens"] for e in ok),
                "output": sum(e["output_tokens"] for e in ok),
                "reasoning": sum(e["reasoning_output_tokens"] for e in ok
                                 if isinstance(e.get("reasoning_output_tokens"), int)),
                "turns": sum(e["turns"] for e in ok if isinstance(e.get("turns"), int))}

    codex = tally(execs)
    codex["by_profile"] = {p: tally([e for e in execs if str(e.get("profile")) == p])
                           for p in sorted({str(e.get("profile")) for e in execs})}
    stops = [e for e in events if e.get("event") == "subagent_stop" and not e.get("internal")
             and not e.get("probe") and e.get("agent") != "codex"]
    claude = {"runs": len(stops), "input": None, "cached": None, "output": None,
              "tokens": sum(e["tokens"] for e in stops if isinstance(e.get("tokens"), int)),
              "turns": sum(e["turns"] for e in stops if isinstance(e.get("turns"), int))}
    return {"claude": claude, "codex": codex}


def format_channel_stats(ch: dict) -> list[str]:
    def n(v):
        return "-" if v is None else f"{v:,}"
    c, x = ch["claude"], ch["codex"]
    lines = ["channels:               claude        codex",
             f"  runs            {n(c['runs']):>12} {n(x['runs']):>12}",
             f"  input           {n(c['input']):>12} {n(x['input']):>12}",
             f"  cache           {n(c['cached']):>12} {n(x['cached']):>12}",
             f"  output          {n(c['output']):>12} {n(x['output']):>12}",
             f"  turns           {n(c['turns']):>12} {n(x['turns']):>12}",
             f"  claude total tokens (subagent_stop): {c['tokens']:,}"]
    if x["runs_missing_events"]:
        lines.append(f"  codex runs with missing events: {x['runs_missing_events']} "
                     "(excluded from sums)")
    for prof, t in x["by_profile"].items():
        lines.append(f"  codex {prof}: {t['runs']} runs, in {t['input']:,}, "
                     f"cache {t['cached']:,}, out {t['output']:,}, turns {t['turns']:,}")
    return lines


DECLARED_BUCKETS = (("core", "core"), ("loaded", "loaded"), ("opened", "opened"),
                    ("no_open_record", "no open record"),
                    ("not_a_candidate", "not a candidate"))


def declared_breakdown(events: list[dict], since: str | None = None,
                       until: str | None = None) -> dict:
    """Where the notes declared by `reinforce` came from. Each declared note of a
    reinforce event inside the window lands in one bucket, first match wins: core
    (context `core`), loaded (context `notes`), opened (context `omitted` plus a `show`
    event for it), no_open_record (`omitted`, no such show), not_a_candidate (in none).

    Joins use only fields already logged. A reinforce is joined to the last `context`
    event with the same `task` that precedes it in the log (list order). A `show` event
    carries the `task` of its session's latest context call (see cmd_show), so it counts
    as an open when its task and note match and it sits between that context and the
    reinforce in list order. Reinforces without a task or without a preceding context
    (also one whose context is outside the log) are `unjoined` and left out of the
    percentages. Carry-over from an earlier context call of the same task is not
    separated: only the last one is consulted. A task with several reinforce records is
    one logical reinforce: the union of their notes, evaluated once at its last record
    (position and --since/--until date)."""
    counts = {key: 0 for key, _ in DECLARED_BUCKETS}
    unjoined = 0
    merged_at = dict(_merged_reinforces(events))
    last_ctx: dict[str, int] = {}
    for i, e in enumerate(events):
        if not isinstance(e, dict):
            continue
        if e.get("event") == "context" and e.get("task"):
            last_ctx[e["task"]] = i
            continue
        if i not in merged_at or not _in_range(e, since, until):
            continue
        notes = merged_at[i]["notes"]
        task = e.get("task")
        ci = last_ctx.get(task) if task else None
        if ci is None:
            unjoined += len(notes)
            continue
        ctx = events[ci]
        core, loaded = set(ctx.get("core") or []), set(ctx.get("notes") or [])
        omitted = set(ctx.get("omitted") or [])
        opened = {x.get("note") for x in events[ci + 1:i]
                  if isinstance(x, dict) and x.get("event") == "show"
                  and x.get("task") == task}
        for nid in notes:
            if nid in core:
                counts["core"] += 1
            elif nid in loaded:
                counts["loaded"] += 1
            elif nid in omitted:
                counts["opened" if nid in opened else "no_open_record"] += 1
            else:
                counts["not_a_candidate"] += 1
    total = sum(counts.values())
    return {"total": total, "unjoined": unjoined, **counts,
            "percent": {k: (round(100 * v / total, 1) if total else None)
                        for k, v in counts.items()}}


def format_declared_breakdown(b: dict) -> str:
    if not b["total"] and not b["unjoined"]:
        return ""
    parts = ", ".join(f"{label} {b[key]} ({b['percent'][key]:.0f}%)"
                      for key, label in DECLARED_BUCKETS if b["total"])
    line = f"declared notes:      {b['total']}" + (f" = {parts}" if parts else "")
    if b["unjoined"]:
        line += f"; unjoined {b['unjoined']}"
    return line


def cmd_stats(args) -> None:
    if getattr(args, "tokens", False):
        import token_stats
        from datetime import date
        projects_dir = (Path(args.projects_dir).expanduser() if getattr(args, "projects_dir", None)
                        else claude_config_dir() / "projects")
        codex_dir = Path(args.codex_dir).expanduser()
        since = date.fromisoformat(args.since) if args.since else None
        if getattr(args, "session", None):
            if since:
                print("note: --since is ignored with --session", file=sys.stderr)
            try:
                print(token_stats.run_session(projects_dir, codex_dir, args.session,
                                               as_json=args.json))
            except token_stats.SessionNotFound as exc:
                sys.exit(f"error: {exc}")
            return
        print(token_stats.run(projects_dir, since=since, top=args.top, as_json=args.json,
                               codex_dir=codex_dir))
        return
    if getattr(args, "retrieval", False):
        result = retrieval_stats(read_usage(default_paths()), args.since, args.until)
        print(json.dumps(result, indent=2) if args.json else format_retrieval_stats(result))
        return
    events = read_usage(default_paths())
    contexts = [e for e in events if e.get("event") == "context"]
    reinforces = merged_reinforces(events)
    # The closure block honors --since/--until: it counts the context calls inside the
    # window; a call is closed when its task has a reinforce event at any time (a
    # reinforce after the window still closes it). The blocks below use all events.
    closed = {e["task"] for e in reinforces if e.get("task")}
    window = [c for c in contexts if _in_range(c, getattr(args, "since", None), getattr(args, "until", None))]
    done = sum(1 for c in window if c.get("task") in closed)
    rate = f"{done / len(window):.0%}" if window else "-"
    transcripts = None
    if not getattr(args, "no_transcripts", False):
        import usage_metrics
        projects_dir = (Path(args.projects_dir).expanduser() if getattr(args, "projects_dir", None)
                        else claude_config_dir() / "projects")
        transcripts = usage_metrics.collect(projects_dir, default_paths().data,
                                            with_sequences=True)
    import missed_notes
    sequences = transcripts.pop("sequences") if transcripts else None
    try:  # opened files that are not notes (inbox scratch, configs) are not misses
        known_ids = set(Graph().notes)
    except Exception:
        known_ids = None
    missed = missed_notes.compute(events, sequences, known_ids)
    declared = declared_breakdown(events, getattr(args, "since", None),
                                  getattr(args, "until", None))
    if getattr(args, "json", False):
        used_json = Counter(n for e in reinforces for n in e.get("notes", []))
        retrieved_json = Counter(n for c in contexts for n in c.get("notes", []))
        print(json.dumps({"context_calls": len(window), "closed_by_reinforce": done,
                          "retrieved": dict(retrieved_json), "used": dict(used_json),
                          "subagent_budgets": subagent_budget_stats(events),
                          "queue_runs": queue_run_stats(events),
                          "channels": channel_stats(events),
                          "transcripts": transcripts,
                          "declared_notes": declared,
                          "missed_notes": missed}, indent=2))
        return
    print(f"context calls:       {len(window)}")
    print(f"closed by reinforce: {done} ({rate})")
    # Per agent: tools without hooks (e.g. Codex) must comply from instructions alone.
    for agent in sorted({c.get("agent", "unknown") for c in window}):
        mine = [c for c in window if c.get("agent", "unknown") == agent]
        ok = sum(1 for c in mine if c.get("task") in closed)
        print(f"  {agent:<18} {ok}/{len(mine)} ({ok / len(mine):.0%})")
    modes = [c["retrieval"] for c in contexts if "retrieval" in c]  # old events lack it
    if modes:
        fallback = sum(1 for m in modes if m == "keyword")
        print(f"keyword-only:        {fallback}/{len(modes)} ({fallback / len(modes):.0%})")
    prompts = [e for e in events if e.get("event") == "orchestrator_prompt"]
    if prompts:  # written by the delegation-warn hook; absent in older logs
        over = sum(1 for e in prompts if e.get("warned"))
        calls = sorted(int(e.get("inline_calls") or 0) for e in prompts)
        limit = prompts[-1].get("threshold")
        what = f"over {limit} inline calls" if limit is not None else "over the threshold"
        print(f"orchestrator prompts: {len(prompts)} measured, {over} {what} "
              f"({over / len(prompts):.0%}), median inline calls {statistics.median(calls):g}")
        for agent in sorted({str(e.get("agent") or "unknown") for e in prompts}):
            mine = [e for e in prompts if str(e.get("agent") or "unknown") == agent]
            mine_over = sum(1 for e in mine if e.get("warned"))
            mine_calls = sorted(int(e.get("inline_calls") or 0) for e in mine)
            mine_limit = mine[-1].get("threshold")
            mine_what = (f"over {mine_limit} inline calls" if mine_limit is not None
                         else "over the threshold")
            print(f"  {agent}: {len(mine)} measured, {mine_over} {mine_what} "
                  f"({mine_over / len(mine):.0%}), median inline calls "
                  f"{statistics.median(mine_calls):g}")
        def _mean_calls(group):
            return statistics.fmean(int(e.get("inline_calls") or 0) for e in group)
        for arm in ("warn", "silent"):  # delegation A/B split; absent in older logs
            mine = [e for e in prompts if e.get("ab_arm") == arm]
            if mine:
                warned = sum(1 for e in mine if e.get("warned"))
                print(f"  ab_arm {arm}: {len(mine)} measured, mean inline calls "
                      f"{_mean_calls(mine):.1f}, warned {warned / len(mine):.0%}")
        for version in sorted({str(e["engine_version"]) for e in prompts
                               if e.get("engine_version")}):
            mine = [e for e in prompts if str(e.get("engine_version")) == version]
            print(f"  engine {version}: {len(mine)} measured, mean inline calls "
                  f"{_mean_calls(mine):.1f}")
    budgets_by_role = subagent_budget_stats(events)
    if budgets_by_role:  # written by the subagent-log hook; absent in older logs
        print("subagent budgets:")
        for name, s in budgets_by_role.items():
            print(f"  {name}: n={s['n']}, turns p50/p90 {s['turns_p50']:g}/{s['turns_p90']:g}, "
                  f"tokens p50/p90 {s['tokens_p50']:.0f}/{s['tokens_p90']:.0f}, "
                  f"warn {s['warn']}, hit {s['hit']}")
    print("\n".join(format_channel_stats(channel_stats(events))))
    queue = queue_run_stats(events)
    if queue:  # written by `queue-runner`
        print("queue runs:")
        print("  " + ", ".join(f"{k} {v}" for k, v in queue["outcomes"].items())
              + f" ({queue['runs']} runs)")
        if queue["ran"]:
            print(f"  per task that ran ({queue['ran']}): ${queue['usd_mean']:.2f} mean, "
                  f"${queue['usd_total']:.2f} total, {queue['duration_mean_s']:.0f}s mean, "
                  f"{queue['turns_mean']:.0f} turns mean")
    print(f"reinforce w/o task:  {sum(1 for e in reinforces if not e.get('task'))}")
    print(f"no useful notes:     {sum(1 for e in reinforces if not e.get('notes'))}")
    if format_declared_breakdown(declared):
        print(format_declared_breakdown(declared))
    # Retrieved-but-never-used notes point at retrieval noise.
    retrieved = Counter(n for c in contexts for n in c.get("notes", []))
    used = Counter(n for e in reinforces for n in e.get("notes", []))
    opened = (transcripts or {}).get("opened", {})
    if retrieved or opened:
        head = "\nnote                              retrieved  used"
        print(head + ("  opened" if transcripts else ""))
        ids = sorted(set(retrieved) | set(opened),
                     key=lambda n: (-retrieved.get(n, 0), -opened.get(n, 0), n))
        for nid in ids:
            tail = f"{opened.get(nid, 0):>8}" if transcripts else ""
            print(f"{nid:<34}{retrieved.get(nid, 0):>9}{used.get(nid, 0):>6}{tail}")
        if transcripts:
            print("opened = transcripts (sessions/subagent runs) that opened the note via "
                  "show --body or Read after a context call")
    if transcripts:
        print(usage_metrics.format_sessions(transcripts))
    print(missed_notes.format_missed(missed))


def apply_decay(graph: "Graph", rate: float) -> tuple[int, int]:
    """Weaken this machine's learned edges by `rate`, drop the ones that fall below
    MIN_LEARNED and restart the auto-decay interval. Returns (edges before, dropped)."""
    kept = {}
    for key, delta in graph.own_learned.items():
        if key[0] in graph.skipped_ids or key[1] in graph.skipped_ids:
            kept[key] = delta  # layer off: not weakened or dropped, they are not in play
            continue
        delta *= 1.0 - rate
        if abs(delta) >= MIN_LEARNED:
            kept[key] = delta
    total, dropped = len(graph.own_learned), len(graph.own_learned) - len(kept)
    graph.own_learned = kept
    graph.save_learned()
    write_decay_stamp(graph.paths)
    return total, dropped


def write_decay_stamp(paths: "Paths", now: datetime | None = None) -> None:
    stamp = paths.decay_stamp
    stamp.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(stamp, (now or datetime.now()).isoformat(timespec="seconds") + "\n")


def read_decay_stamp(paths: "Paths") -> datetime | None:
    try:
        return datetime.fromisoformat(paths.decay_stamp.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def maybe_auto_decay(graph: "Graph", now: datetime | None = None) -> bool:
    """Run decay when more than DECAY_INTERVAL_DAYS have passed since this machine's
    last one. With no timestamp yet (first run, e.g. after an upgrade) only record
    now: no surprise decay. The caller commits the file change together with the
    reinforcement. Returns True if decay ran."""
    now = now or datetime.now()
    last = read_decay_stamp(graph.paths)
    if last is None:
        write_decay_stamp(graph.paths, now)
        return False
    if (now - last).total_seconds() <= DECAY_INTERVAL_DAYS * 86400:
        return False
    try:
        _require_writable(graph.paths)
    except SystemExit:
        return False  # engine older than the vault's schema: leave shared data alone
    total, dropped = apply_decay(graph, DECAY_RATE)
    print(f"auto-decay: weakened {total} learned edges on {graph.machine}, dropped {dropped}"
          f" (last decay {last:%Y-%m-%d})")
    return True


def cmd_decay(args) -> None:
    # Each machine decays only its own file, so decay never causes merge conflicts.
    graph = Graph()
    _require_writable(graph.paths)
    total, dropped = apply_decay(graph, args.rate)
    print(f"decayed {total} learned edges on {graph.machine}, dropped {dropped}")
    graph.commit_learned("chore: decay learned links")


def cmd_tasks(args) -> None:
    graph = Graph()
    rows = []
    for nid, note in graph.notes.items():
        if note.meta.get("type") != "task":
            continue
        status, project = str(note.meta.get("status")), str(note.meta.get("project"))
        if (args.status and status != args.status) or (args.project and project != args.project):
            continue
        rows.append((project, TASK_STATUSES.index(status) if status in TASK_STATUSES else 9,
                     status, nid, note.title))
    if not rows:
        print("No tasks.")
    for project, _, status, nid, title in sorted(rows):
        print(f"{status:<12} {nid}  {title}")


def log_show(paths: Paths, nid: str) -> None:
    """Log a `show --body` load (plain `show` only inspects edges and is not logged).

    The task is the id of the latest `context` event with the same agent and a
    non-empty session id; without a session id it stays empty rather than guessed.
    `from_omitted` is whether the note was in that context's `omitted` list."""
    agent, session = detect_agent()
    task, from_omitted = "", False
    if PROBE["on"]:  # the probe's own context event, whatever agent/session runs it
        agent, session = None, PROBE["task"]
    if session:
        for e in reversed(read_usage(paths, include_probe=True)):
            if (e.get("event") == "context"
                    and ((e.get("task") == session) if PROBE["on"]
                         else (e.get("agent") == agent and e.get("session") == session))):
                task = e.get("task") or ""
                from_omitted = nid in (e.get("omitted") or [])
                break
    log_usage(paths, {"event": "show", "note": nid, "task": task,
                      "from_omitted": from_omitted})


def cmd_show(args) -> None:
    graph = Graph()
    nid, error = graph.resolve(args.note)
    if error:
        sys.exit(graph.not_found(args.note, error))
    note = graph.notes[nid]
    if args.body:
        print(note.body.rstrip())
        log_show(default_paths(), nid)
        return
    print(f"{nid}  ({note.title}){'  [core]' if note.core else ''}")
    for other, w in sorted(graph.adjacency[nid].items(), key=lambda kv: -kv[1]):
        key = pair(nid, other)
        print(f"  {w:.3f}  {other}  (base {graph.base.get(key, 0.0):.3f}, "
              f"learned {graph.learned.get(key, 0.0):+.3f})")


LIVE_PROBE_QUERY = "doctor live probe"


def _probe_events(paths: Paths, kind: str, task: str | None = None) -> list[dict]:
    return [e for e in read_usage(paths, include_probe=True)
            if e.get("probe") and e.get("event") == kind
            and (task is None or e.get("task") == task)]


def live_checks(paths: Paths | None = None) -> list[tuple[str, str]]:
    """`doctor --live`: run a probe task through the real context / show --body /
    reinforce / stats --retrieval code paths and check what they logged, then check the
    last SubagentStop record. Returns [(OK|FAIL|WARN, message)]. Every usage.log line the
    probe writes carries "probe": true (readers skip them); reinforce returns before any
    feedback send, update check, decay or commit, and the probe passes no note ids."""
    from contextlib import redirect_stdout
    from io import StringIO
    paths = paths or default_paths()
    checks: list[tuple[str, str]] = []

    def check(ok: bool, field: str, why_ok: str, why_fail: str) -> None:
        checks.append(("OK" if ok else "FAIL", f"{field}: {why_ok if ok else why_fail}"))

    def run(func, ns: argparse.Namespace) -> tuple[bool, str]:
        buf = StringIO()
        try:
            with redirect_stdout(buf):
                func(ns)
        except SystemExit as exc:
            if exc.code not in (None, 0):
                return False, str(exc.code)
        except Exception as exc:  # a probe must report, not crash doctor
            return False, f"{type(exc).__name__}: {exc}"
        return True, buf.getvalue()

    PROBE["on"], PROBE["task"] = True, ""
    try:
        # 1. context (keyword match: no embedding cache writes, no Ollama wait)
        ok, out = run(lambda a: cmd_query(a, content=True), argparse.Namespace(
            text=LIVE_PROBE_QUERY, seed=[], threshold=DEFAULT_THRESHOLD, depth=DEFAULT_DEPTH,
            json=False, no_semantic=True, project=None, no_project=True, core=False,
            budget=DEFAULT_BUDGET, no_log=False))
        ctxs = _probe_events(paths, "context")
        ctx = ctxs[-1] if ctxs else None
        if not ok or ctx is None:
            why = out if not ok else "no context event logged (empty vault, or no note to load)"
            for field in ("core", "scores", "fallback_reason"):
                checks.append(("FAIL", f"context {field}: {why}"))
            note, task = None, ""
        else:
            task = ctx["task"]
            PROBE["task"] = task
            for field in ("core", "scores", "fallback_reason"):
                check(field in ctx, f"context {field}", "logged", "missing from the context event")
            note = next(iter(ctx.get("core") or ctx.get("notes") or list(ctx.get("scores") or {})),
                        None)
        # 2. show --body
        shown = None
        if note is None:
            checks.append(("FAIL", "show task: no note in the context output to load"))
            checks.append(("FAIL", "show from_omitted: no note in the context output to load"))
        else:
            ok, out = run(cmd_show, argparse.Namespace(note=note, body=True))
            shown = (_probe_events(paths, "show", task) or [None])[-1] if ok else None
            why = out if not ok else "no show event logged"
            check(shown is not None and shown.get("task") == task, "show task",
                  "logged with the probe task id", why if shown is None else
                  f"logged task {shown.get('task')!r}, expected {task!r}")
            check(shown is not None and "from_omitted" in shown, "show from_omitted",
                  "logged", why if shown is None else "missing from the show event")
        # 3. reinforce --task <id> --outcome ok, no notes
        if not task:
            checks.append(("FAIL", "reinforce outcome: no probe task to close"))
        else:
            ok, out = run(cmd_reinforce, argparse.Namespace(
                notes=[], task=task, rate=LEARNING_RATE, outcome="ok", rework=False))
            rein = (_probe_events(paths, "reinforce", task) or [None])[-1] if ok else None
            check(rein is not None and rein.get("outcome") == "ok", "reinforce outcome",
                  "logged without note ids", out if not ok else "outcome missing from the event")
    finally:
        PROBE["on"], PROBE["task"] = False, ""

    # 4. stats --retrieval must run and ignore the probe events
    ok, out = run(cmd_stats, argparse.Namespace(
        tokens=False, retrieval=True, json=True, since=None, until=None))
    expected = sum(1 for e in read_usage(paths) if e.get("event") == "context")
    try:
        got = json.loads(out)["closure"]["contexts"] if ok else None
    except (ValueError, KeyError, TypeError):
        got = None
    check(ok and got == expected, "stats --retrieval",
          f"runs, probe events excluded ({got} contexts)",
          out if not ok else f"reported {got} contexts, expected {expected} without the probe")

    # 5. SubagentStop hook: the last non-internal record needs a non-empty agent_type.
    # Internal Claude Code agents (no meta file) are logged with "internal": true and
    # skipped. Old records without the flag are not guessed at (their meta file path is
    # not in the log), so one fresh subagent run is needed after upgrading.
    stops = [e for e in read_usage(paths) if e.get("event") == "subagent_stop"
             and not e.get("internal")]
    if not stops:
        checks.append(("WARN", "subagent_stop agent_type: no non-internal subagent_stop record "
                               "in usage.log yet; run any subagent once, then rerun doctor --live"))
    else:
        agent_type = stops[-1].get("agent_type")
        check(isinstance(agent_type, str) and bool(agent_type), "subagent_stop agent_type",
              f"last record has agent_type {agent_type!r}",
              "last subagent_stop record has no agent_type (hook payload and meta-file "
              "fallback gave none)")
    return checks


def sentence_lengths(body: str) -> list[int]:
    """Word count of each sentence in a note body (prose only).

    Skips fenced code, table rows, headings and HTML comments. A [[link]], an
    inline code span and a URL each count as one word. Every line, and every
    `. ! ?` followed by whitespace, ends a sentence."""
    body = re.sub(r"<!--.*?-->", "", body, flags=re.S)
    counts: list[int] = []
    fence = False
    for raw in body.splitlines():
        line = raw.strip()
        if line.startswith(("```", "~~~")):
            fence = not fence
            continue
        if fence or not line or line.startswith(("|", "#")):
            continue
        line = re.sub(r"^(?:[-*+]|\d+[.)])\s+", "", line)
        line = re.sub(r"\[\[[^\]]*\]\]|`[^`]*`|https?://\S+", " X ", line)
        line = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"", line)
        for sentence in re.split(r"[.!?]+(?:\s+|$)", line):
            n = len(sentence.split())
            if n:
                counts.append(n)
    return counts


def cmd_lint(_args, paths: Paths | None = None) -> None:
    graph = Graph(paths)
    errors = list(graph.problems)
    warnings_early: list[str] = []
    for a, b in graph.learned:
        for nid in (a, b):
            if nid not in graph.notes and nid not in graph.skipped_ids:
                files = ", ".join(graph.learned_files.get((a, b), []))
                warnings_early.append(f"learned edge {a}|{b}: {nid} missing (ignored; in {files}, "
                                      "pruned by that computer's next reinforce)")
    warnings = warnings_early + [f"{nid}: orphan (no edges)" for nid, adj in graph.adjacency.items()
                if not adj and not graph.notes[nid].core
                and nid not in graph.skipped_neighbours]
    warnings += [f"{nid}: no frontmatter" for nid, n in graph.notes.items() if not n.meta]
    for nid, note in graph.notes.items():
        if note.meta.get("type") != "task":
            continue
        if note.meta.get("status") not in TASK_STATUSES:
            errors.append(f"{nid}: task status must be one of {', '.join(TASK_STATUSES)}")
        if not note.meta.get("project"):
            errors.append(f"{nid}: task has no project")
        if note.meta.get("status") == "ready":
            if task_acceptance_command(note.body) is None:
                errors.append(f"{nid}: ready task needs an acceptance command (## Acceptance block)")
            elif task_acceptance_multiline(note.body):
                errors.append(f"{nid}: ready task acceptance block must be one line; "
                              f"{MULTILINE_ACCEPTANCE_HINT}")
    # Core notes ride along with every context call, so their size is a fixed cost.
    for nid, note in graph.notes.items():
        lines = [line for line in note.body.splitlines() if line.strip()]
        if note.core and len(lines) > MAX_CORE_LINES:
            warnings.append(f"{nid}: core note has {len(lines)} lines (max {MAX_CORE_LINES})")
    entry_bytes: dict[str, int] = {}
    for nid, note in graph.notes.items():
        project = project_entry(nid, note.meta)
        if project is None:
            continue
        entry_bytes[project] = entry_bytes.get(project, 0) + len(note.body.encode("utf-8"))
        if len(note.body) > MAX_ENTRY_CHARS:
            parts = nid.split("/")
            fix = (f'run: python "{Path(__file__).resolve()}" rotate {parts[1]}'
                   if parts[2].endswith("-status")
                   else f"move older content to {parts[1]}-history")
            errors.append(f"{nid}: project entry note has {len(note.body)} chars "
                          f"(max {MAX_ENTRY_CHARS}); {fix}")
    for project, size in sorted(entry_bytes.items()):
        if size > MAX_ENTRY_TOTAL_BYTES:
            warnings.append(f"projects/{project}: entry notes total {size} bytes "
                            f"(about {MAX_ENTRY_TOTAL_BYTES} is the most a task should start "
                            f"with); shorten them or drop `entry: true` from some")
    for nid, note in graph.notes.items():
        if note.meta.get("type") == "task" or nid.startswith("inbox/"):
            continue  # task notes are working logs, not search content
        long = [n for n in sentence_lengths(note.body) if n > MAX_SENTENCE_WORDS]
        if long:
            warnings.append(f"{nid}: {len(long)} sentence(s) over {MAX_SENTENCE_WORDS} words "
                            f"(longest {max(long)})")
    for line in errors:
        print(f"ERROR  {line}")
    for line in warnings:
        print(f"WARN   {line}")
    edges = len({k for k in set(graph.base) | set(graph.learned)})
    print(f"{len(graph.notes)} notes, {edges} edges, {len(errors)} errors, {len(warnings)} warnings")
    sys.exit(1 if errors else 0)


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--version", action="version", version=f"vault-engine {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    for name, help_text in (("query", "list notes activated by a query"),
                            ("context", "print core notes + activated notes for an agent")):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("text", nargs="?", default="")
        p.add_argument("--seed", action="append", default=[], help="note to activate at 1.0")
        p.add_argument("--threshold", type=float, default=DEFAULT_THRESHOLD)
        p.add_argument("--depth", type=int, default=DEFAULT_DEPTH)
        p.add_argument("--json", action="store_true")
        p.add_argument("--no-semantic", action="store_true", help="keyword match only")
        p.add_argument("--project", help="seed projects/<name>/* notes (default: detect from cwd)")
        p.add_argument("--no-project", action="store_true", help="disable project detection")
        p.add_argument("--also", help="with --project: also seed this project's entry notes "
                                      "(status, overview, entry: true)")
        if name == "query":
            p.add_argument("--core", action="store_true", help="include core notes")
        else:
            p.add_argument("--budget", type=int, default=DEFAULT_BUDGET,
                           help="max tokens of note content (core notes always included)")
            p.add_argument("--no-log", action="store_true", help="skip the usage log")

    p = sub.add_parser("reinforce", help="strengthen edges between notes used together")
    p.add_argument("notes", nargs="*")
    p.add_argument("--task", help="task id printed by `context`")
    p.add_argument("--rate", type=float, default=LEARNING_RATE)
    p.add_argument("--outcome", choices=OUTCOMES,
                   help="how the task went: ok, partial or fail (logged, optional)")
    p.add_argument("--rework", action="store_true",
                   help="the work needed a redo or correction (logged, optional)")

    p = sub.add_parser("decay", help="weaken all learned edges")
    p.add_argument("--rate", type=float, default=DECAY_RATE)

    p = sub.add_parser("show", help="show a note's edges (--body: its full text)")
    p.add_argument("note")
    p.add_argument("--body", action="store_true", help="print the note's full text instead")

    sub.add_parser("lint", help="check broken links, orphans and learned state")
    sub.add_parser("index", help="embed changed notes ahead of time")
    p = sub.add_parser("stats", help="how often context calls are closed by reinforce")
    p.add_argument("--tokens", action="store_true",
                   help="read-only token usage report over local Claude Code transcripts")
    p.add_argument("--no-transcripts", action="store_true",
                   help="plain stats: skip the transcript scan (opened column, "
                        "sessions-with-context table)")
    p.add_argument("--projects-dir", default=None,
                   help="transcripts root (default: <Claude config dir>/projects, i.e. "
                        "$CLAUDE_CONFIG_DIR or ~/.claude)")
    p.add_argument("--codex-dir", default=str(Path("~/.codex/sessions").expanduser()),
                   help="Codex rollout sessions root, experimental (default: ~/.codex/sessions)")
    p.add_argument("--since", help="only count events on/after this date (YYYY-MM-DD): the context "
                   "calls / closed by reinforce lines, --retrieval and --tokens")
    p.add_argument("--retrieval", action="store_true",
                   help="retrieval health from usage.log (precision/coverage proxies, "
                        "fallbacks, show pulls); honors --since/--until")
    p.add_argument("--until", help="only events on/before this date (YYYY-MM-DD): the context "
                   "calls / closed by reinforce lines and --retrieval (not --tokens)")
    p.add_argument("--top", type=int, default=5, help="how many top sessions to list")
    p.add_argument("--session", metavar="ID|current",
                   help="with --tokens: report one Claude/Codex session ('current' = from "
                        "CLAUDE_CODE_SESSION_ID / CODEX_SESSION_ID, else the newest transcript "
                        "of this directory); --since is ignored")
    p.add_argument("--json", action="store_true", help="machine-readable output")

    p = sub.add_parser("tasks", help="list inbox tasks")
    p.add_argument("--status", choices=TASK_STATUSES)
    p.add_argument("--project")

    p = sub.add_parser("guard", help="block personal data (KVKK) and secrets")
    p.add_argument("paths", nargs="*", help="files to scan (default: all tracked files)")
    p.add_argument("--staged", action="store_true", help="scan added lines of the staged diff")
    p.add_argument("--message-file", help="scan a commit message file")

    p = sub.add_parser("leakcheck", help="block user content and secrets from leaking into the engine repo")
    p.add_argument("paths", nargs="*", help="files to scan (default: all tracked files)")
    p.add_argument("--staged", action="store_true", help="scan the staged diff and staged paths")
    p.add_argument("--message-file", help="scan a commit message file")

    # Feature modules next to this file add their own subcommands via register(sub)
    # and set_defaults(func=...). Aliasing keeps `import graph` in them from loading
    # a second copy of this module when it runs as a script.
    sys.modules.setdefault("graph", sys.modules[__name__])
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    for name in EXTENSIONS:
        try:
            module = importlib.import_module(name)
        except ModuleNotFoundError as exc:
            if exc.name != name:
                raise
            continue
        module.register(sub)

    args = parser.parse_args()
    # Remember the Claude config dir this command runs with (see claude_dirs.py).
    dirs_module = sys.modules.get("claude_dirs")
    if dirs_module is not None and os.environ.get("CLAUDE_CONFIG_DIR", "").strip():
        dirs_module.record_env()
    if getattr(args, "func", None):
        args.func(args)
    elif args.command in ("query", "context"):
        cmd_query(args, content=args.command == "context")
    else:
        {"reinforce": cmd_reinforce, "decay": cmd_decay, "show": cmd_show,
         "lint": cmd_lint, "index": cmd_index, "stats": cmd_stats,
         "tasks": cmd_tasks, "guard": cmd_guard,
         "leakcheck": cmd_leakcheck}[args.command](args)


if __name__ == "__main__":
    main()
