#!/usr/bin/env python3
"""Self-update for the engine checkout: move to a newer (or older) release tag.

Two channels an engine checkout can be on:
  - stable: HEAD is detached exactly at a SemVer tag (the normal way most
    users run the engine, after `git checkout <tag>`).
  - dev: HEAD is on a branch (the developer's own checkout, usually `main`).
`update` only ever acts on the stable channel; on dev it just explains that
`git pull` + `migrate` is the right move, and leaves the checkout untouched.

This module also wires two passive, best-effort pieces into graph.py:
  - `maybe_check`, called at the end of `reinforce`, refreshes a small cache
    of the latest remote tag (throttled to once per day, network only, never
    touches the working tree).
  - `context_hint`, called from `context`, reads that cache (no network) and
    prints a one-line HTML comment when a newer stable release exists, so an
    agent can offer to run `update`.

This module is loaded by tools/graph.py (see EXTENSIONS) if present; it adds
its own `update` subcommand via register(sub) and never edits graph.py.
Standard library only, matching the engine's own constraint.
"""
from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import claude_dirs
import graph as g
import schema as sch

# --- version parsing ---------------------------------------------------------

_VERSION_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")


def parse_version(tag: str) -> tuple[int, int, int] | None:
    """SemVer only: "v0.10.0" or "0.10.0" -> (0, 10, 0). None for anything else
    (pre-release/build suffixes, non-numeric tags), so tags compare as tuples
    and v0.10.0 sorts above v0.9.0."""
    if not tag:
        return None
    m = _VERSION_RE.match(tag.strip())
    if not m:
        return None
    return tuple(int(x) for x in m.groups())  # type: ignore[return-value]


# --- channel detection --------------------------------------------------------

def channel(engine: Path) -> tuple[str, str | None]:
    """("stable", tag) if HEAD is detached exactly at a SemVer tag, ("dev",
    branch) if HEAD is on a branch, ("prerelease", tag) if HEAD is detached
    exactly at a tag that is not `vX.Y.Z` (a pre-release like `v0.4.0-rc1` or
    any other non-SemVer tag), ("unknown", None) otherwise (detached with no
    tag at all, or not a git repo at all). Never raises."""
    try:
        branch = subprocess.run(["git", "symbolic-ref", "-q", "--short", "HEAD"], cwd=engine,
                                capture_output=True, text=True, encoding="utf-8", timeout=10)
    except (OSError, subprocess.SubprocessError):
        return "unknown", None
    if branch.returncode == 0 and branch.stdout.strip():
        return "dev", branch.stdout.strip()
    try:
        tag = subprocess.run(["git", "describe", "--tags", "--exact-match"], cwd=engine,
                             capture_output=True, text=True, encoding="utf-8", timeout=10)
    except (OSError, subprocess.SubprocessError):
        return "unknown", None
    if tag.returncode == 0:
        name = tag.stdout.strip()
        if parse_version(name) is not None:
            return "stable", name
        return "prerelease", name
    return "unknown", None


def latest_reachable_tag(engine: Path) -> str | None:
    """The newest SemVer release tag reachable from HEAD (`git describe --tags
    --abbrev=0`), or None without git, tags or a repo. Never raises."""
    try:
        out = subprocess.run(["git", "describe", "--tags", "--abbrev=0", "--match", "v[0-9]*"],
                             cwd=engine, capture_output=True, text=True, encoding="utf-8",
                             timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    tag = out.stdout.strip() if out.returncode == 0 else ""
    return tag if parse_version(tag) is not None else None


# --- settings ------------------------------------------------------------

DEFAULT_SETTINGS = {"check": True}


def _load_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8") or "{}")
    except (OSError, ValueError):
        return {}


def _machine_file(paths: "g.Paths") -> Path:
    return paths.data / ".graph" / "machine.json"


DEVELOPER_KEY = "engine_developer"


def is_engine_developer(data: Path) -> bool:
    """True if this computer is marked as the engine developer's machine
    (`machine --engine-developer on`, stored in the gitignored .graph/machine.json).
    Only doctor reads it: the dev channel is expected there and not warned about."""
    return _load_json(data / ".graph" / "machine.json").get(DEVELOPER_KEY) is True


def load_settings(paths: "g.Paths") -> dict:
    """Effective update-check settings: vault.config.json, then the per-machine
    override on top (machine values win, key by key). Default check=True."""
    merged = dict(DEFAULT_SETTINGS)
    config = _load_json(paths.config_file).get("updates")
    if isinstance(config, dict):
        merged.update({k: v for k, v in config.items() if v is not None})
    machine = _load_json(_machine_file(paths)).get("updates")
    if isinstance(machine, dict):
        merged.update({k: v for k, v in machine.items() if v is not None})
    return merged


def _due(last: str | None, now: datetime, days: float = 0, hours: float = 0) -> bool:
    if not last:
        return True
    try:
        last_dt = datetime.fromisoformat(last)
    except ValueError:
        return True
    return (now - last_dt).total_seconds() >= days * 86400 + hours * 3600


# --- remote check + cache -----------------------------------------------------
# The cache lives in the ENGINE folder (not the data repo): it describes this
# checkout, not the vault, and every checkout of the engine is its own working
# tree, so a per-engine, gitignored cache is the right scope.

def _cache_dir(engine: Path) -> Path:
    return engine / ".cache"


def _cache_file(engine: Path) -> Path:
    return _cache_dir(engine) / "update-check.json"


def _load_cache(engine: Path) -> dict:
    return _load_json(_cache_file(engine))


def _save_cache(engine: Path, data: dict) -> None:
    # .cache/ is in the engine's own .gitignore; editing that tracked file here
    # would leave a dirty checkout that `update` then refuses to move.
    try:
        _cache_dir(engine).mkdir(parents=True, exist_ok=True)
        _cache_file(engine).write_text(json.dumps(data, indent=2, ensure_ascii=False),
                                       encoding="utf-8", newline="\n")
    except OSError:
        pass


def remote_latest(engine: Path, timeout: int = 5) -> str | None:
    """Highest SemVer tag on `origin`, read with `ls-remote` (no fetch, never
    touches the working tree). None on any error/timeout/no tags."""
    try:
        out = subprocess.run(["git", "ls-remote", "--tags", "--refs", "origin"], cwd=engine,
                             capture_output=True, text=True, encoding="utf-8", timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    best: tuple[int, int, int] | None = None
    best_tag: str | None = None
    for line in out.stdout.splitlines():
        _, _, ref = line.partition("refs/tags/")
        tag = ref.strip()
        v = parse_version(tag)
        if v is None:
            continue
        if best is None or v > best:
            best, best_tag = v, tag
    return best_tag


def record_check(engine: Path) -> str | None:
    """Fresh remote check regardless of the throttle; updates the cache on
    success. Never raises; None means the check failed."""
    latest = remote_latest(engine)
    if latest is not None:
        _save_cache(engine, {"latest": latest, "checked": datetime.now().isoformat(timespec="seconds")})
    return latest


def maybe_check(paths: "g.Paths") -> None:
    """Called by the orchestrator at the end of `reinforce`. Only on the stable
    channel, only if settings allow, at most once per 24h. Never raises, prints
    nothing (the result surfaces later via context_hint / doctor)."""
    try:
        settings = load_settings(paths)
        if not settings.get("check", True):
            return
        status, _ref = channel(g.ENGINE)
        if status != "stable":
            return
        cache = _load_cache(g.ENGINE)
        if not _due(cache.get("checked"), datetime.now(), hours=24):
            return
        record_check(g.ENGINE)
    except Exception:
        pass


def context_hint(paths: "g.Paths") -> str | None:
    """Cache-only (no network): a one-line hint for `context` when a newer
    stable release is cached and settings allow checks. None otherwise."""
    try:
        settings = load_settings(paths)
        if not settings.get("check", True):
            return None
        status, _ref = channel(g.ENGINE)
        if status != "stable":
            return None
        latest = _load_cache(g.ENGINE).get("latest")
        if not latest:
            return None
        latest_v = parse_version(latest)
        current_v = parse_version(g.__version__)
        if latest_v is None or current_v is None or latest_v <= current_v:
            return None
        latest_str = ".".join(str(n) for n in latest_v)
        return (f"<!-- vault-engine {latest_str} is available (this computer has "
                f"{g.__version__}): ask the user once whether to run "
                f"`{update_all_command(g.ENGINE)}` (updates the engine, user config and "
                f"AGENTS.md in one go) -->")
    except Exception:
        return None


# --- update command: local git plumbing --------------------------------------

def _dirty_engine(engine: Path) -> str | None:
    """git status --porcelain, ignoring the gitignored .cache/ dir. None if clean."""
    try:
        out = subprocess.run(["git", "status", "--porcelain"], cwd=engine,
                             capture_output=True, text=True, encoding="utf-8", timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    lines = [l for l in out.stdout.splitlines() if l.strip() and ".cache/" not in l]
    return "\n".join(lines) if lines else None


def _local_tags(engine: Path) -> list[str]:
    try:
        out = subprocess.run(["git", "tag"], cwd=engine, capture_output=True, text=True,
                             encoding="utf-8", timeout=10)
    except (OSError, subprocess.SubprocessError):
        return []
    if out.returncode != 0:
        return []
    return [t.strip() for t in out.stdout.splitlines() if t.strip()]


def _highest_tag(tags: list[str]) -> str | None:
    versioned = [(v, t) for t in tags if (v := parse_version(t)) is not None]
    if not versioned:
        return None
    return max(versioned, key=lambda vt: vt[0])[1]


def _tag_exists(engine: Path, tag: str) -> bool:
    try:
        out = subprocess.run(["git", "rev-parse", "--verify", "--quiet", f"{tag}^{{commit}}"],
                             cwd=engine, capture_output=True, text=True, encoding="utf-8", timeout=10)
    except (OSError, subprocess.SubprocessError):
        return False
    return out.returncode == 0


def _read_changelog(engine: Path, ref: str) -> str:
    try:
        out = subprocess.run(["git", "show", f"{ref}:CHANGELOG.md"], cwd=engine,
                             capture_output=True, text=True, encoding="utf-8", timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ""
    return out.stdout if out.returncode == 0 else ""


_SECTION_RE = re.compile(r"^## \[(\d+\.\d+\.\d+)\][^\n]*$", re.M)


def _changelog_sections(text: str, low: tuple[int, int, int], high: tuple[int, int, int]) -> str:
    """Every section with low < version <= high, in the order they appear."""
    matches = list(_SECTION_RE.finditer(text))
    parts = []
    for i, m in enumerate(matches):
        v = parse_version(m.group(1))
        if v is None or not (low < v <= high):
            continue
        start = m.start()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        parts.append(text[start:end].rstrip())
    return "\n\n".join(parts)


def _engine_has_schema(engine: Path, ref: str) -> bool:
    try:
        out = subprocess.run(["git", "show", f"{ref}:tools/schema.py"], cwd=engine,
                             capture_output=True, text=True, encoding="utf-8", timeout=10)
    except (OSError, subprocess.SubprocessError):
        return False
    return out.returncode == 0


def run_step(engine: Path, data: Path, cmd_args: list[str]) -> subprocess.CompletedProcess:
    """Runs a graph.py subcommand of the (already checked-out) NEW engine, with
    VAULT_DATA pointed at the vault. Factored out so tests can mock it without
    ever running a real subprocess."""
    env = dict(os.environ)
    env["VAULT_DATA"] = str(data)
    return subprocess.run([sys.executable, str(engine / "tools" / "graph.py"), *cmd_args],
                          cwd=engine, env=env, capture_output=True, text=True, encoding="utf-8")


def _engine_supports_post_only(engine: Path) -> bool:
    """True when the checked-out engine's update.py knows --post-only (read from
    disk, no trial run). Older engines get the in-process fallback."""
    try:
        text = (engine / "tools" / "update.py").read_text(encoding="utf-8")
    except OSError:
        return False
    return "--post-only" in text


def run_post_update_exec(engine: Path, data: Path, cmd_args: list[str]) -> int:
    """Runs `graph.py update --post-only ...` of the NEW engine with stdio
    attached (live output, prompts work). Returns the exit code. Factored out
    so tests can mock it without spawning a real engine."""
    env = dict(os.environ)
    env["VAULT_DATA"] = str(data)
    return subprocess.run([sys.executable, str(engine / "tools" / "graph.py"), *cmd_args],
                          cwd=engine, env=env).returncode


def _post_update_args(args, data: Path, *, migrate: bool, rollback: str) -> list[str]:
    out = ["update", "--post-only", "--data", str(data)]
    for flag in ("yes", "apply_agents", "claude_hooks", "codex_hooks", "all", "models", "agents"):
        if getattr(args, flag, False):
            out.append("--" + flag.replace("_", "-"))
    if not migrate:
        out.append("--post-no-migrate")
    if rollback:
        out += ["--post-rollback", rollback]
    return out


def _finish_moved(engine: Path, data: Path, args, *, migrate: bool, rollback: str) -> bool:
    """After the engine moved: run the rest of `update` with the NEW engine so
    steps added in the new release apply in this run; in-process fallback when
    the target engine predates --post-only."""
    if _engine_supports_post_only(engine):
        print("continuing with the new engine (update --post-only)", flush=True)
        code = run_post_update_exec(engine, data,
                                    _post_update_args(args, data, migrate=migrate, rollback=rollback))
        return code == 0
    print("the target engine predates --post-only; finishing with the current engine")
    return _post_update(engine, data, args, moved=True, migrate=migrate, rollback=rollback)


def _print_step_output(result: subprocess.CompletedProcess) -> None:
    if result.stdout:
        print(result.stdout, end="" if result.stdout.endswith("\n") else "\n")
    if result.returncode != 0 and result.stderr:
        print(result.stderr, end="" if result.stderr.endswith("\n") else "\n")


def _rollback_hint(previous_ref: str | None, branch: bool = False) -> str:
    graph_py = Path(__file__).resolve().parent / "graph.py"
    if previous_ref and not branch:
        return f"go back with: python \"{graph_py}\" update --to {previous_ref} --yes"
    if previous_ref:
        return f"go back with: git -C \"{graph_py.parent.parent}\" switch {previous_ref}"
    return "go back with a manual `git checkout` to the previous tag"


def update_all_command(engine: Path | None = None) -> str:
    """The one command that brings everything on this computer up to date and
    consents to the user-level writes (shared by hints, doctor and docs)."""
    if engine is None:
        return g.update_all_command()
    return f'python "{engine / "tools" / "graph.py"}" update --all'


def _consent(args, flag: str) -> bool:
    """True when the step's own flag or --all says yes. --yes alone never does:
    ~/.claude and ~/.codex belong to the user."""
    return bool(getattr(args, flag, False) or getattr(args, "all", False))


def _resolve_data(args) -> Path | None:
    try:
        return _data_paths(args).data
    except SystemExit:
        if getattr(args, "apply_agents", False):
            raise
        return None


def _post_update(engine: Path, data: Path, args, *, moved: bool, migrate: bool = True,
                 rollback: str = "") -> bool:
    """The shared tail of `update`, identical for the stable and the dev channel.
    Order: migrate and setup (only when the engine moved), AGENTS.md, Claude
    subagent files, Codex workers, Claude hooks, models, Codex hooks, user
    config, doctor. Returns False if migrate/setup/doctor or the user-config
    step failed (the caller exits 1; doctor still runs after a user-config failure)."""
    if moved and migrate and (engine / "tools" / "schema.py").exists():
        print("running: migrate --yes")
        result = run_step(engine, data, ["migrate", "--yes"])
        _print_step_output(result)
        if result.returncode != 0:
            print(f"update: migrate failed ({rollback})")
            return False
    memory_only = g.read_install_profile(data) == "memory"
    if moved:
        # --no-env: the engine and data folders did not move, and shell startup
        # files or setx are never changed without the user running setup themselves.
        print("running: setup --yes --no-env")
        setup_args = ["setup", "--yes", "--no-env", "--data", str(data)]
        if memory_only:
            setup_args.insert(3, "--no-agents")
        result = run_step(engine, data, setup_args)
        _print_step_output(result)
        if result.returncode != 0:
            print(f"update: setup failed ({rollback})")
            return False
    _handle_agents_md(engine, data, args)
    config_ok = True
    if memory_only:
        print("profile memory: skipping the agents, models and user-config steps "
              "(orchestration layer not installed); Codex gets only the vault-pointer hook")
        _claude_hooks_step(engine, data, args)
        _codex_hooks_step(engine, data, args)
    else:
        _agents_step(engine, data, args)
        _claude_hooks_step(engine, data, args)
        _models_step(engine, data, args)
        _codex_hooks_step(engine, data, args)
        config_ok = _user_config_step(engine, data, args)
    _codex_pointer_cleanup_step(engine, data, args)
    print("running: doctor")
    result = run_step(engine, data, ["doctor"])
    _print_step_output(result)
    if result.returncode != 0:
        print(f"update: doctor reported problems ({rollback})")
        return False
    if not config_ok:
        print("update: the user-config step failed (see manual: above)")
    return config_ok


def _claude_in_use(data: Path) -> bool:
    """True if any registered Claude Code config dir (see claude_dirs.py) exists."""
    return any(d.is_dir() for d in claude_dirs.registered(data))


# --- update command: Claude Code hooks ------------------------------------------

def _claude_hooks_step(engine: Path, data: Path, args) -> None:
    """Offers the engine's Claude Code hooks (agent-guard, context-warn, status
    line) when they are missing or point at an old path. ~/.claude/settings.json
    (or $CLAUDE_CONFIG_DIR/settings.json) belongs to the user, so --yes alone never writes it: an interactive yes or
    --claude-hooks does. Skipped when the engine has no claude-hooks command or
    this computer has no ~/.claude (or $CLAUDE_CONFIG_DIR) folder (Claude Code not used here)."""
    if not (engine / "tools" / "claude_hooks.py").exists() or not _claude_in_use(data):
        return
    result = run_step(engine, data, ["claude-hooks"])
    for line in result.stdout.splitlines():
        if line.startswith("WARN "):  # e.g. settings still allow `gh pr merge`
            print(line)
    if result.returncode != 0 or "would update" not in result.stdout:
        return
    print("\nClaude Code hooks (" + ("reinforce-check, git-guard, status line"
          if g.read_install_profile(data) == "memory"
          else "the orchestration hooks, reinforce-check, git-guard, status line") + ") are missing or out of date:")
    _print_step_output(result)
    install = _consent(args, "claude_hooks")
    if not install and not args.yes and g.stdin_is_interactive():
        try:
            answer = input("Install them into Claude Code's settings.json? [y/N]: ").strip().lower()
        except EOFError:
            answer = ""
        install = answer.startswith("y")
    if not install:
        print("install them later with: python tools/graph.py claude-hooks --install "
              f"(or rerun update with --claude-hooks; everything at once: {update_all_command(engine)})")
        return
    result = run_step(engine, data, ["claude-hooks", "--install"])
    _print_step_output(result)
    if result.returncode == 0:
        print("start a new Claude Code session so the hooks take effect")


# --- update command: Claude Code model settings ---------------------------------

def _models_step(engine: Path, data: Path, args) -> None:
    """Offers to sync Claude Code's settings.json model/effortLevel and the
    worker-*.md frontmatter with the engine's model config (`models`, see
    tools/models.py). settings.json belongs to the user, so --yes alone never
    writes it: an interactive yes or --models does. Skipped when the engine has
    no models command or this computer has no ~/.claude (or $CLAUDE_CONFIG_DIR) folder (Claude Code not
    used here)."""
    if not (engine / "tools" / "models.py").exists() or not _claude_in_use(data):
        return
    result = run_step(engine, data, ["models"])
    if result.returncode != 0 or "OUT OF DATE" not in result.stdout:
        return
    print("\nClaude Code model settings (settings.json, worker agent files) are out of date:")
    _print_step_output(result)
    apply_models = _consent(args, "models")
    if not apply_models and not args.yes and g.stdin_is_interactive():
        try:
            answer = input("Sync settings.json and worker agent files with this model "
                           "config? [y/N]: ").strip().lower()
        except EOFError:
            answer = ""
        apply_models = answer.startswith("y")
    if not apply_models:
        print("sync them later with: python tools/graph.py models --apply "
              f"(or rerun update with --models; everything at once: {update_all_command(engine)})")
        return
    result = run_step(engine, data, ["models", "--apply"])
    _print_step_output(result)


# --- update command: Claude Code subagent files -----------------------------

def _agents_step(engine: Path, data: Path, args) -> None:
    """Refresh step for the worker files of both agents: Claude Code's, then Codex's."""
    _claude_agents_step(engine, data, args)
    _codex_agents_step(engine, data, args)


def _claude_agents_step(engine: Path, data: Path, args) -> None:
    """Offers to refresh ~/.claude/agents/worker-*.md (or under $CLAUDE_CONFIG_DIR; and the other shipped
    subagent files) that differ from the engine's current versions (see
    onboarding.stale_claude_agents / onboarding._setup_agents). ~/.claude
    belongs to the user, so --yes alone never writes it: an interactive yes or
    --agents does. Skipped when the engine ships no agent files, this computer
    has no ~/.claude (or $CLAUDE_CONFIG_DIR) folder, or the onboarding module is unavailable."""
    src_dir = engine / "tools" / "claude-agents"
    skills_dir = engine / "tools" / "claude-skills"
    if not (src_dir.is_dir() or skills_dir.is_dir()) or not _claude_in_use(data):
        return
    onboarding = sys.modules.get("onboarding")
    if onboarding is None:
        return
    dirs = [d for d in claude_dirs.registered(data) if d.is_dir()]
    stale = sorted({name for d in dirs for name in onboarding.stale_claude_agents(d / "agents", data)}
                   if src_dir.is_dir() else set())
    skills = getattr(onboarding, "stale_claude_skills", None)
    if skills is not None and skills_dir.is_dir():
        stale += sorted({f"skill {name}" for d in dirs for name in skills(d)})
    obsolete = getattr(onboarding, "OBSOLETE_CLAUDE_AGENTS", ())
    stale += sorted({n for d in dirs for n in obsolete if (d / "agents" / n).exists()})
    if not stale:
        return
    print(f"\nClaude Code subagent files are missing or out of date: {', '.join(stale)}")
    refresh = _consent(args, "agents")
    if not refresh and not args.yes and g.stdin_is_interactive():
        try:
            answer = input("Refresh them from the engine's current versions? [y/N]: ").strip().lower()
        except EOFError:
            answer = ""
        refresh = answer.startswith("y")
    if not refresh:
        print("refresh them later with: python tools/graph.py setup --no-env --no-routing "
              "--no-machine --no-projects (or rerun update with --agents)")
        return
    result = run_step(engine, data, ["setup", "--yes", "--no-env", "--no-routing",
                                     "--no-machine", "--no-projects", "--data", str(data)])
    _print_step_output(result)


def _codex_agents_step(engine: Path, data: Path, args) -> None:
    """Offers to refresh <CODEX_HOME>/agents/worker-*.toml and the Codex skills that are
    missing or an unedited earlier shipped version (see codex_hooks.refreshable_workers).
    Customized files are kept. Same consent rules as the Claude files: --yes alone
    never writes; an interactive yes or --agents does. Only runs when the Codex
    agents dir already holds a shipped worker, and only writes worker and skill files
    (never hooks.json: that stays with `codex-hooks --install`)."""
    codex_hooks = sys.modules.get("codex_hooks")
    if codex_hooks is None or not (engine / "tools" / "codex-agents").is_dir():
        return
    stale = codex_hooks.refreshable_workers()
    if not stale:
        return
    print(f"\nCodex worker or skill files are missing or out of date: {', '.join(stale)}")
    refresh = _consent(args, "agents")
    if not refresh and not args.yes and g.stdin_is_interactive():
        try:
            answer = input("Refresh them from the engine's current versions? [y/N]: ").strip().lower()
        except EOFError:
            answer = ""
        refresh = answer.startswith("y")
    if not refresh:
        print("refresh them later with: python tools/graph.py codex-hooks --install --agents-only "
              f"(or rerun update with --agents; everything at once: {update_all_command(engine)})")
        return
    result = run_step(engine, data, ["codex-hooks", "--install", "--agents-only"])
    _print_step_output(result)


def _codex_hooks_step(engine: Path, data: Path, args) -> None:
    """Offers to install the engine's Codex hooks into <CODEX_HOME>/hooks.json
    (codex-hooks --install, backed up by the installer; also adds missing worker
    profiles). ~/.codex belongs to the user, so --yes alone never writes it: an
    interactive yes, --codex-hooks or --all does. Skipped when there is no Codex
    config folder here (Codex not used) or the engine has no codex-hooks command."""
    codex_hooks = sys.modules.get("codex_hooks")
    if codex_hooks is None or not (engine / "tools" / "codex_hooks.py").exists()             or not codex_hooks.codex_home().is_dir():
        return
    result = run_step(engine, data, ["codex-hooks"])
    if result.returncode != 0 or "would update:" not in result.stdout:
        return
    print("\nCodex hooks are missing or out of date:")
    _print_step_output(result)
    install = _consent(args, "codex_hooks")
    if not install and not args.yes and g.stdin_is_interactive():
        try:
            answer = input("Install them into Codex's hooks.json? [y/N]: ").strip().lower()
        except EOFError:
            answer = ""
        install = answer.startswith("y")
    if not install:
        print("install them later with: python tools/graph.py codex-hooks --install "
              f"(or rerun update with --codex-hooks; everything at once: {update_all_command(engine)})")
        return
    result = run_step(engine, data, ["codex-hooks", "--install"])
    _print_step_output(result)


def _user_config_step(engine: Path, data: Path, args) -> bool:
    """Applies the user-config templates (what `user-config --install` does: same
    planning, same `.bak-` backups) to the Codex/Claude config that exists on
    this computer; a missing ~/.codex or ~/.claude is never created. ~/.codex and
    ~/.claude belong to the user, so only --all writes; an interactive yes also
    does for plain `update`; --yes alone or a non-interactive run prints the
    command and skips. Returns False when the step failed (the caller still
    runs doctor, then exits 1); a skip is not a failure."""
    command = update_all_command(engine)
    user_config = sys.modules.get("user_config")
    if user_config is None:
        if getattr(args, "all", False):
            print("user config: not applied, the user_config module is unavailable; "
                  f"manual: update the engine checkout, then run {command}")
            return False
        return True
    try:
        items = user_config.evaluate(g.Paths(engine, data), only_existing_homes=True)
    except Exception as exc:
        print(f"user config: could not be checked ({exc}); manual: fix the error above, "
              f"then run {command}")
        return False
    errors = [i for i in items if i.status == "error"]
    drift = [i for i in items if i.status == "drift"]
    ok = True
    for item in errors:
        print(f"user config: {item.name}: {item.message}")
    if errors:
        print("user config: manual: fix the problem(s) above (for example install Python 3.11+ "
              f"for config.toml), then run {command}")
        ok = False
    if not drift:
        return ok
    print("\nUser-level Codex/Claude config differs from the vault templates:")
    for item in drift:
        print(f"  {item.name}: {item.target}" + (f" ({item.message})" if item.message else ""))
    install = bool(getattr(args, "all", False))
    if not install and not args.yes and g.stdin_is_interactive():
        try:
            answer = input("Apply them (each changed file is backed up first)? [y/N]: ").strip().lower()
        except EOFError:
            answer = ""
        install = answer.startswith("y")
    if not install:
        print(f"apply them later with: {command}")
        return ok
    try:
        done = user_config.install(drift)
        for item, saved in done:
            print(f"updated {item.name}: {item.target}" + (f" (backup: {saved})" if saved else ""))
        user_config.warn_if_legacy_rules(g.Paths(engine, data), [i.name for i, _ in done])
    except Exception as exc:
        print(f"user config: writing failed ({exc}); manual: fix the error, then run {command}")
        return False
    return ok


def _codex_pointer_cleanup_step(engine: Path, data: Path, args) -> None:
    """Removes the old always-on Codex vault pointer (the line `setup --user-level` wrote
    into <CODEX_HOME>/AGENTS.md when it matches exactly, and the old line in the engine
    block of config.toml), on every profile; the vault pointer comes from the SessionStart
    hook now. ~/.codex belongs to the user, so only --all writes. Nothing else is touched.
    Skipped without a Codex folder or when the engine lacks the command."""
    codex_hooks = sys.modules.get("codex_hooks")
    if codex_hooks is None or not codex_hooks.codex_home().is_dir():
        return
    result = run_step(engine, data, ["user-config", "--cleanup-pointer"])
    pending = [l for l in result.stdout.splitlines() if l.startswith("would ")]
    if result.returncode != 0 or not pending:
        return
    print("\nOld Codex vault pointer (it now comes from the SessionStart hook):")
    for line in pending:
        print(f"  {line}")
    if not getattr(args, "all", False):
        print(f"remove it with: {update_all_command(engine)}")
        return
    done = run_step(engine, data, ["user-config", "--cleanup-pointer", "--install"])
    _print_step_output(done)


# --- update command: CI pin ---------------------------------------------------

CI_WORKFLOW = ".github/workflows/vault.yml"
_CI_PIN_RE = re.compile(r"(uses:\s*[\w.\-]+/vault-engine)@([^\s]+)")

# The header comment that 0.1.0 and 0.2.0 shipped in vault.yml; the engine has
# been public since, so it is replaced along with the pin.
_OLD_CI_COMMENT = ("# PR, so commits made from the cloud or a phone are checked too. The engine is a\n"
                   "# private action: in the engine repo, Settings > Actions > Access must allow\n"
                   "# repositories of the same owner.\n")
_NEW_CI_COMMENT = ("# PR, so commits made from the cloud or a phone are checked too. The engine is\n"
                   "# public, so this works as-is. If you instead use a private fork of the engine,\n"
                   "# do this once: in that repo, Settings > Actions > General > Access must allow\n"
                   "# repositories of the same owner.\n")


def _pin_is_dirty(data: Path) -> bool:
    """True if CI_WORKFLOW has uncommitted changes (staged, unstaged or
    untracked) in the data repo."""
    try:
        out = subprocess.run(["git", "status", "--porcelain", "--untracked-files=all", "--",
                              CI_WORKFLOW], cwd=data, capture_output=True, text=True,
                             encoding="utf-8")
    except (OSError, subprocess.SubprocessError):
        return False
    return out.returncode == 0 and bool(out.stdout.strip())


def _pinned_ref(data: Path) -> str | None:
    """The ref the data repo's CI workflow pins the engine to, or None."""
    try:
        m = _CI_PIN_RE.search((data / CI_WORKFLOW).read_text(encoding="utf-8"))
    except OSError:
        return None
    return m.group(2) if m else None


def _rewrite_ci_pin(data: Path, new_ref: str) -> bool:
    """Move the data repo's CI pin (`uses: <owner>/vault-engine@<ref>` in
    <data>/.github/workflows/vault.yml) to the newly installed engine ref, so the
    guard workflow always matches the engine version in use. No-op if the
    workflow file is missing or doesn't have that line. Returns True if the file
    was changed; the change is committed on its own (pushing is left to the user)."""
    path = data / CI_WORKFLOW
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8")
    new_text = text.replace(_OLD_CI_COMMENT, _NEW_CI_COMMENT)
    m = _CI_PIN_RE.search(new_text)
    repin = bool(m) and m.group(2) != new_ref
    if repin:
        new_text = new_text[:m.start(2)] + new_ref + new_text[m.end(2):]
    if new_text == text:
        # The file's content is already what we'd write (e.g. an older engine's
        # updater wrote the correct pin without committing it). Commit it now
        # if it's still uncommitted, so a rerun of `update` doesn't leave the
        # working tree dirty forever.
        if m and not repin and _pin_is_dirty(data):
            _commit_in_vault(data, [CI_WORKFLOW], f"ci: run the vault-engine guard at {new_ref}")
            return True
        return False
    path.write_text(new_text, encoding="utf-8", newline="\n")
    if repin:
        print(f"updated CI pin in {path}: @{m.group(2)} -> @{new_ref}")
        message = f"ci: run the vault-engine guard at {new_ref}"
    else:
        print(f"updated the outdated comment in {path}")
        message = "ci: update the vault-engine workflow comment"
    _commit_in_vault(data, [CI_WORKFLOW], message)
    return True


def _commit_in_vault(data: Path, files: list[str], message: str) -> None:
    """Commit what update just wrote into the data repo (only those files),
    so the next task's `git pull --rebase` finds a clean tree; pushing stays
    with the user or their agent."""
    outcome = g.commit_own_files(data, files, message)
    g.report_commit(data, files, outcome)
    if outcome[0] == "committed":
        print("  push it if the data repo has a remote (git push)")


# --- update command: AGENTS.md ------------------------------------------------
# The template ends with a revision line (TEMPLATE_MARKER_RE). A vault's AGENTS.md
# that keeps that line after being translated or edited counts as based on that
# revision, so only a newer template brings up a diff; a file without the line
# is compared by content alone.

TEMPLATE_MARKER_RE = re.compile(r"<!--\s*vault-engine AGENTS\.md template:\s*(\d+)\b")


def _template_revision(text: str) -> int | None:
    m = TEMPLATE_MARKER_RE.search(text)
    return int(m.group(1)) if m else None


def _read_optional(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def agents_template_path(engine: Path, data: Path) -> Path:
    """The AGENTS.md template for the data dir's install profile: templates/AGENTS.md
    (full) or templates/AGENTS.memory.md (memory, no orchestration). Falls back to
    the full template if the engine ships no memory one."""
    if g.read_install_profile(data) == "memory":
        memory = engine / "templates" / "AGENTS.memory.md"
        if memory.exists():
            return memory
    return engine / "templates" / "AGENTS.md"


def agents_md_status(engine: Path, data: Path) -> tuple[str, str]:
    """How <data>/AGENTS.md relates to the engine's templates/AGENTS.md, as
    (state, message). States:
      - "current": same text as the template;
      - "customized": different text (translated or edited) but it keeps the
        marker line of the template's current revision;
      - "stale": behind the template (older or no marker, or different text
        when the template has no marker);
      - "newer": follows a newer template revision than this engine has;
      - "missing": the vault has no AGENTS.md;
      - "unknown": the engine has no template to compare with.
    Shared by `update` and `doctor`; never raises."""
    template_path = agents_template_path(engine, data)
    template = _read_optional(template_path)
    if template is None:
        return "unknown", f"the engine has no templates/{template_path.name}"
    current = _read_optional(data / "AGENTS.md")
    if current is None:
        return "missing", f"{data / 'AGENTS.md'} does not exist"
    if current == template:
        return "current", "AGENTS.md matches this engine's template"
    t_rev, d_rev = _template_revision(template), _template_revision(current)
    if t_rev is not None and d_rev is not None:
        if d_rev == t_rev:
            return "customized", ("AGENTS.md is edited or translated, based on the current "
                                  f"template ({t_rev})")
        if d_rev > t_rev:
            return "newer", (f"AGENTS.md follows template {d_rev}, newer than this engine's ({t_rev}): "
                             "another computer runs a newer engine")
    yours = f"yours: {d_rev}" if d_rev is not None else "yours has no template line"
    theirs = f"template {t_rev}, " if t_rev is not None else ""
    return "stale", f"AGENTS.md is behind this engine's template ({theirs}{yours})"


def _agents_diff(engine: Path, data: Path) -> str | None:
    template = agents_template_path(engine, data)
    target = data / "AGENTS.md"
    t_text = _read_optional(template) or ""
    d_text = _read_optional(target) or ""
    if t_text == d_text:
        return None
    diff = difflib.unified_diff(d_text.splitlines(keepends=True), t_text.splitlines(keepends=True),
                                fromfile=str(target), tofile=str(template))
    return "".join(diff)


def _write_agents(engine: Path, data: Path) -> None:
    template_text = agents_template_path(engine, data).read_text(encoding="utf-8")
    (data / "AGENTS.md").write_text(template_text, encoding="utf-8", newline="\n")
    print(f"wrote {data / 'AGENTS.md'}")
    revision = _template_revision(template_text)
    _commit_in_vault(data, ["AGENTS.md"], "docs: update AGENTS.md to the engine's template"
                     + (f" ({revision})" if revision is not None else ""))


def _handle_agents_md(engine: Path, data: Path, args) -> None:
    """Compares the vault's AGENTS.md with the engine's template (whatever the
    engine moved from). Without --apply-agents a diff is shown only when the file
    is behind the template, so a translated file that keeps the marker line stays
    quiet; --apply-agents replaces any file that differs, after showing the diff.
    --all replaces a `stale` or `missing` file the same way; an edited
    (`customized`) or `newer` one is kept and the reason printed."""
    state, message = agents_md_status(engine, data)
    apply = bool(getattr(args, "apply_agents", False))
    everything = bool(getattr(args, "all", False))
    if state in ("current", "unknown"):
        if apply:
            print(message if state == "unknown" else "AGENTS.md already matches the template")
        return
    if state == "newer":
        print(message + ("; not replaced" if apply or everything else ""))
        return
    if state == "customized" and not apply:
        if everything:
            print(f"{message}; kept as is because it is your edited or translated copy "
                  "(the vault history has the earlier text). "
                  "update --apply-agents replaces it with the template")
        return
    print(f"\n{message}. Diff from it to the template:\n")
    print(_agents_diff(engine, data))
    if apply or (everything and state in ("stale", "missing")):
        _write_agents(engine, data)
        return
    if not args.yes and g.stdin_is_interactive():
        try:
            answer = input("Replace AGENTS.md with the template? [y/N]: ").strip().lower()
        except EOFError:
            answer = ""
        if answer.startswith("y"):
            _write_agents(engine, data)
            return
    print("review the diff above; rerun with --apply-agents to replace "
          "(a translated copy should keep the template line at the end)")


def _data_paths(args) -> "g.Paths":
    if getattr(args, "data", None):
        return g.Paths(g.ENGINE, Path(args.data).expanduser().resolve())
    return g.default_paths()


def _agents_md_step(engine: Path, args) -> None:
    """The AGENTS.md check on paths where the engine did not move (already up to
    date, dev or unknown channel): a hand-upgraded vault still gets the diff, and
    --apply-agents works there too."""
    try:
        data = _data_paths(args).data
    except SystemExit:
        if args.apply_agents:
            raise
        return
    _handle_agents_md(engine, data, args)


# --- update command ------------------------------------------------------------

def cmd_update(args) -> None:
    engine = g.ENGINE
    if getattr(args, "all", False):
        args.yes = True
    if not getattr(args, "check", False):
        try:
            g.warn_invalid_profile(_data_paths(args).data, "update")
        except SystemExit:
            pass  # no data dir: the steps below say so themselves
    if getattr(args, "post_only", False):
        data = _data_paths(args).data
        if not _post_update(engine, data, args, moved=True,
                            migrate=not getattr(args, "post_no_migrate", False),
                            rollback=getattr(args, "post_rollback", "") or ""):
            sys.exit(1)
        return
    current_v = parse_version(g.__version__)
    status, ref = channel(engine)

    if args.check:
        latest = remote_latest(engine)
        print(f"current: v{g.__version__}")
        print(f"channel: {status}" + (f" ({ref})" if ref else ""))
        print(f"latest:  {latest or 'unknown (could not reach origin)'}")
        return

    if status == "dev" and not args.to:
        _update_dev(engine, ref, args)
        return
    if status == "prerelease":
        if args.apply_agents:
            _agents_md_step(engine, args)
        sys.exit(f"update: this checkout is detached at {ref}, which is not a release tag "
                 "(vX.Y.Z); update this manually to a release tag (git checkout <vX.Y.Z>).")
    if status not in ("stable", "dev"):  # dev only reaches here with --to
        if args.apply_agents:
            _agents_md_step(engine, args)
        sys.exit("update: not at a release tag and not on a branch (not a git checkout of "
                 "the engine, or detached at an untagged commit); update this manually "
                 "(git clone / re-download).")

    dirty = _dirty_engine(engine)
    if dirty:
        sys.exit("update: the engine checkout has local changes; commit, stash or discard "
                 f"them first:\n{dirty}")

    fetch = subprocess.run(["git", "fetch", "--tags", "--quiet", "origin"], cwd=engine,
                           capture_output=True, text=True, encoding="utf-8")
    if fetch.returncode != 0:
        sys.exit(f"update: git fetch failed:\n{fetch.stderr.strip()}")

    target = args.to or _highest_tag(_local_tags(engine))
    if not target:
        sys.exit("update: no version tags found")
    if not _tag_exists(engine, target):
        sys.exit(f"update: unknown tag {target}")
    target_v = parse_version(target)
    if target_v is None:
        sys.exit(f"update: {target} is not a recognizable version tag (expected vX.Y.Z)")

    if target == ref or target_v == current_v:
        print(f"already up to date (v{g.__version__})")
        # A vault upgraded by hand (before `update` existed) still pins its CI
        # to an old ref; bring it in line here too, as doctor suggests.
        try:
            _rewrite_ci_pin(_data_paths(args).data, ref or target)
        except SystemExit:
            pass
        data = _resolve_data(args)
        if data is not None:
            if not _post_update(engine, data, args, moved=False, rollback=_rollback_hint(ref)):
                sys.exit(1)
        return

    is_upgrade = current_v is not None and target_v > current_v
    print(f"{'upgrade' if is_upgrade else 'downgrade'}: v{g.__version__} -> {target}")
    if is_upgrade:
        changelog = _changelog_sections(_read_changelog(engine, target), current_v or (0, 0, 0), target_v)
        if changelog:
            print(changelog)
            if "Upgrade notes" in changelog:
                print("\nNOTE: read the 'Upgrade notes' section(s) above before proceeding.")
        else:
            print("(no CHANGELOG.md sections found for this range)")
    else:
        print("this is a downgrade.")

    paths = _data_paths(args)
    if not is_upgrade:
        target_schema = sch.schema_of_engine_ref(engine, target)
        vault_schema = sch.read_schema(paths)
        if target_schema is not None and target_schema < vault_schema:
            sys.exit(f"update: refusing -- this vault was migrated to schema {vault_schema}, "
                     f"but {target} only supports schema {target_schema}; downgrading would "
                     "corrupt it. Update the engine on this computer instead.")

    print("after switching: migrate (one commit in the data repo), setup (only the engine's "
          "own subagent files in ~/.claude/agents (or $CLAUDE_CONFIG_DIR/agents) and missing routing files, never shell "
          "startup files or environment variables) and doctor; each change is listed.")
    if not args.yes:
        if g.stdin_is_interactive():
            try:
                answer = input(f"Proceed with the {'upgrade' if is_upgrade else 'downgrade'} "
                               f"to {target}? [y/N]: ").strip().lower()
            except EOFError:
                print()
                sys.exit("update: no answer (input ended), nothing changed; "
                         "rerun with --yes to apply.")
            if not answer.startswith("y"):
                print("update: cancelled")
                return
        else:
            sys.exit("update: rerun with --yes to apply (non-interactive session).")

    checkout = subprocess.run(["git", "checkout", "--quiet", target], cwd=engine,
                              capture_output=True, text=True, encoding="utf-8")
    if checkout.returncode != 0:
        sys.exit(f"update: git checkout failed:\n{checkout.stderr.strip()}")
    print(f"checked out {target}")
    _rewrite_ci_pin(paths.data, target)

    ok = _finish_moved(engine, paths.data, args, migrate=is_upgrade,
                       rollback=_rollback_hint(ref, branch=status == "dev"))
    if not ok:
        sys.exit(1)


def _git(engine: Path, *cmd: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *cmd], cwd=engine, capture_output=True, text=True,
                          encoding="utf-8", timeout=120)


def _short_head(engine: Path) -> str:
    out = _git(engine, "rev-parse", "--short", "HEAD")
    return out.stdout.strip() if out.returncode == 0 else "?"


def _update_dev(engine: Path, branch: str, args) -> None:
    """Dev channel (HEAD on a branch): fast-forward `main` from origin, then run
    the same post-update routine as stable. Never creates branches, merges or
    rebases; every refusal prints the exact command that fixes it."""
    q = f'git -C "{engine}"'
    if branch != "main":
        sys.exit(f"update: the engine checkout is on branch {branch}, not main; nothing changed. "
                 f"Switch with: {q} switch main   (manage other branches yourself), then rerun "
                 "update. To follow the latest release instead: rerun with --to <vX.Y.Z tag>.")
    dirty = _dirty_engine(engine)
    if dirty:
        sys.exit("update: the engine checkout has local changes; nothing changed. Commit or "
                 f"stash them first (for example: {q} stash), then rerun update:\n{dirty}")
    fetch = _git(engine, "fetch", "--tags", "--quiet", "origin")
    if fetch.returncode != 0:
        sys.exit(f"update: git fetch failed (is origin reachable?):\n{fetch.stderr.strip()}")
    before = _short_head(engine)
    remote = _git(engine, "rev-parse", "--verify", "--quiet", "origin/main^{commit}")
    if remote.returncode != 0:
        sys.exit("update: origin/main not found; nothing changed. Check the remote with: "
                 f"{q} remote -v")
    moved = False
    if _git(engine, "merge-base", "--is-ancestor", "origin/main", "HEAD").returncode == 0:
        print(f"already up to date (main at {before})")
    elif _git(engine, "merge-base", "--is-ancestor", "HEAD", "origin/main").returncode != 0:
        sys.exit("update: local main and origin/main have diverged (local commits that are "
                 "not on origin); nothing changed. Update never merges or rebases for you. "
                 f"Rebase your commits with: {q} rebase origin/main   "
                 f"(or, to drop them: {q} reset --hard origin/main)")
    else:
        pull = _git(engine, "pull", "--ff-only", "--quiet", "origin", "main")
        if pull.returncode != 0:
            sys.exit(f"update: git pull --ff-only failed; nothing changed:\n{pull.stderr.strip()}")
        moved = True
        print(f"pulled main: {before} -> {_short_head(engine)}")
    paths = _data_paths(args)
    # A pin on an older release moves to the newest release tag reachable here
    # (a pin on `main` stays); no tag or no git: nothing to do.
    tag = latest_reachable_tag(engine)
    if tag:
        pin = _pinned_ref(paths.data)
        pin_v = parse_version(pin) if pin else None
        if pin_v is not None and pin_v < parse_version(tag):
            _rewrite_ci_pin(paths.data, tag)
    rollback = f"go back with: {q} reset --hard {before}" if moved else ""
    if moved:
        ok = _finish_moved(engine, paths.data, args, migrate=True, rollback=rollback)
    else:
        ok = _post_update(engine, paths.data, args, moved=False, rollback=rollback)
    if not ok:
        sys.exit(1)


def register(sub) -> None:
    """Called by graph.py's extension mechanism (see EXTENSIONS)."""
    p = sub.add_parser("update", help="update the engine (stable: release tag; dev: fast-forward main) "
                                      "and everything that depends on it, then run doctor")
    p.add_argument("--check", action="store_true", help="print current/channel/latest and exit")
    p.add_argument("--to", help="target tag (default: highest local tag after fetch)")
    p.add_argument("--data", help="data dir (default: resolve_data_dir())")
    p.add_argument("--yes", action="store_true", help="apply without an interactive confirmation")
    p.add_argument("--apply-agents", action="store_true",
                   help="replace the data repo's AGENTS.md with the engine's template after "
                        "showing the diff; also works when the engine is already up to date")
    p.add_argument("--claude-hooks", action="store_true",
                   help="install the Claude Code hooks (claude-hooks --install) without asking "
                        "if they are missing; --yes alone only prints the command")
    p.add_argument("--codex-hooks", action="store_true",
                   help="install the Codex hooks (codex-hooks --install) without asking if "
                        "they are missing; --yes alone only prints the command")
    p.add_argument("--all", action="store_true",
                   help="bring everything on this computer up to date without prompts: Claude agents, "
                        "Claude and Codex hooks, models, Codex workers, user config "
                        "(user-config --install, existing ~/.claude and ~/.codex only) and a "
                        "stale or missing vault AGENTS.md (an edited one is kept; implies --yes)")
    p.add_argument("--models", action="store_true",
                   help="sync Claude Code's model settings (models --apply) without asking "
                        "if they are out of date; --yes alone only prints the command")
    p.add_argument("--agents", action="store_true",
                   help="refresh ~/.claude/agents/ (or $CLAUDE_CONFIG_DIR/agents/)*.md and, if Codex worker "
                        "files are already installed, <CODEX_HOME>/agents/worker-*.toml from the "
                        "engine's shipped versions (edited files are kept) without asking if they are out of date; --yes alone only prints "
                        "the command")
    # Internal: the old engine re-runs the tail of `update` with the new one.
    p.add_argument("--post-only", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("--post-no-migrate", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("--post-rollback", default="", help=argparse.SUPPRESS)
    p.set_defaults(func=cmd_update)
