"""Onboarding: scaffold a new data repo, wire it to this engine, and check the
setup's health.

Optional extension module: graph.py imports this if present (see EXTENSIONS
in graph.py) and calls register(sub) with its argparse subparsers object.
Stdlib only, like graph.py itself.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from contextlib import redirect_stdout
from pathlib import Path

import claude_dirs
import graph as g

FEEDBACK_LEVELS = ("off", "metrics", "reports")
FEEDBACK_MODES = ("auto", "ask")

# Shown to the user when asking interactively; one line per level.
FEEDBACK_EXPLAIN = {
    "off": "off: nothing is sent",
    "metrics": "metrics: only anonymous counters are sent",
    "reports": "reports: counters + filtered template friction reports are sent",
}

SKELETON_MARKER = "<!-- vault:skeleton -->"


# --- shared helpers ------------------------------------------------------------

def _ask(prompt: str, default: str, strict: bool = False) -> str:
    """Prompt with a shown default; EOF (non-interactive stdin) falls back to it,
    or, with strict=True, is raised so the caller can stop without writing."""
    try:
        raw = input(f"{prompt} [{default}]: ").strip()
    except EOFError:
        if strict:
            raise
        return default
    return raw or default


def _ask_yn(prompt: str, default: bool) -> bool:
    shown = "Y/n" if default else "y/N"
    try:
        raw = input(f"{prompt} [{shown}]: ").strip().lower()
    except EOFError:
        return default
    if not raw:
        return default
    return raw.startswith("y") or raw.startswith("e")


def _is_interactive(args: argparse.Namespace) -> bool:
    return not args.yes and g.stdin_is_interactive()


def _is_git_repo(path: Path) -> bool:
    try:
        out = subprocess.run(["git", "rev-parse", "--git-dir"], cwd=path,
                              capture_output=True, text=True, encoding="utf-8")
    except OSError:
        return False
    return out.returncode == 0


def _enclosing_repo(path: Path) -> Path | None:
    """Top level of the git work tree that holds `path`, or would hold it once
    created (its nearest existing parent is checked then); None outside git.
    Unlike _is_git_repo, this tells a repo's own folder apart from a subfolder."""
    probe = path
    while not probe.exists():
        if probe.parent == probe:
            return None
        probe = probe.parent
    if not probe.is_dir():
        return None
    try:
        out = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=probe,
                              capture_output=True, text=True, encoding="utf-8")
    except OSError:
        return None
    top = out.stdout.strip()
    return Path(top) if out.returncode == 0 and top else None


def _append_if_missing(path: Path, line: str) -> None:
    """Append `line` to `path` unless already present; never rewrites existing content."""
    path.parent.mkdir(parents=True, exist_ok=True)
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    if line in text:
        print(f"  ok: {path} already has the line")
        return
    with path.open("a", encoding="utf-8", newline="\n") as f:
        if text and not text.endswith("\n"):
            f.write("\n")
        f.write(line + "\n")
    print(f"  appended: {path}")


# --- init ------------------------------------------------------------------------

MEMORY_AGENTS_TEMPLATE = "AGENTS.memory.md"


def _copy_templates(target: Path, profile: str = "full") -> tuple[list[str], list[str]]:
    """Copy templates/ into target, never overwriting. Returns (copied, skipped).
    Profile "memory" takes templates/AGENTS.memory.md as AGENTS.md (no orchestration
    paragraph); the memory template is never copied under its own name."""
    templates = g.ENGINE / "templates"
    memory_agents = templates / MEMORY_AGENTS_TEMPLATE
    use_memory = profile == "memory" and memory_agents.exists()
    copied, skipped = [], []
    for src in sorted(templates.rglob("*")):
        if src.is_dir():
            continue
        rel = src.relative_to(templates)
        if rel.as_posix() == MEMORY_AGENTS_TEMPLATE:
            continue
        if use_memory and rel.as_posix() == "AGENTS.md":
            src = memory_agents
        dest = target / rel
        if dest.exists():
            skipped.append(str(rel))
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
        text = _read_text(dest)
        if ENGINE_REPO_PLACEHOLDER in text:
            _fill_engine_repo(dest)
        if ENGINE_REF_PLACEHOLDER in _read_text(dest):
            _fill_engine_ref(dest)
        copied.append(str(rel))
    return copied, skipped


ENGINE_REPO_PLACEHOLDER = "{{ENGINE_REPO}}"
ENGINE_REF_PLACEHOLDER = "{{ENGINE_REF}}"


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return ""


def _fill_engine_repo(path: Path) -> None:
    """Templates (the CI workflow) name the engine repo; it is derived from this
    engine's own remote so every user's data repo points at their engine."""
    try:
        import feedback  # same tools/ folder; owns the remote parsing
        repo = feedback._derive_repo()
    except Exception:
        repo = None
    if repo:
        text = _read_text(path).replace(ENGINE_REPO_PLACEHOLDER, repo)
        path.write_text(text, encoding="utf-8", newline="\n")
    else:
        print(f"  note: set the engine repo (owner/name) in {path.name}: no GitHub remote found")


def _engine_ref() -> str:
    """Ref to pin the data repo's CI workflow to: the installed engine's release
    tag when this checkout is on the stable channel, else `main` (dev/unknown
    channel, or update.py unavailable). Guarded import so onboarding.py never
    hard-depends on update.py."""
    update = sys.modules.get("update")
    if update is None:
        try:
            import update as update_mod
        except Exception:
            return "main"
        update = update_mod
    try:
        status, ref = update.channel(g.ENGINE)
    except Exception:
        return "main"
    return ref if status == "stable" and ref else "main"


def _fill_engine_ref(path: Path) -> None:
    """Templates (the CI workflow) pin the engine action to a ref; fill it with
    the installed engine's release tag (or `main` off the stable channel)."""
    text = _read_text(path).replace(ENGINE_REF_PLACEHOLDER, _engine_ref())
    path.write_text(text, encoding="utf-8", newline="\n")


def _copy_demo_vault(target: Path) -> tuple[list[str], list[str]]:
    """Copy <engine>/examples/demo-vault/ into target, never overwriting. Returns
    (copied, skipped); both empty (and a one-line warning) if the folder is missing."""
    demo = g.ENGINE / "examples" / "demo-vault"
    if not demo.is_dir():
        print(f"  warning: --demo: {demo} not found in this engine; no demo notes copied")
        return [], []
    copied, skipped = [], []
    for src in sorted(demo.rglob("*")):
        if src.is_dir():
            continue
        rel = src.relative_to(demo)
        dest = target / rel
        if dest.exists():
            skipped.append(rel.as_posix())
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
        copied.append(rel.as_posix())
    return copied, skipped


def _load_existing_config(path: Path) -> dict:
    """The JSON object at `path`, or {} if missing/unreadable -- never raises,
    so init can always fall back to writing a fresh one. Works for both
    vault.config.json and machine.json (same small-JSON-object shape)."""
    if not path.exists():
        return {}
    try:
        data = g.load_state_json(path)
    except OSError:
        return {}
    return data if isinstance(data, dict) else {}


def _write_machine_json(target: Path, updates: dict) -> Path:
    """Merge `updates` into <target>/.graph/machine.json: gitignored and
    per-computer, unlike vault.config.json which every computer shares."""
    path = target / ".graph" / "machine.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    data = _load_existing_config(path)
    data.update(updates)
    g.atomic_write_text(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    return path


def _has_commits(repo: Path) -> bool:
    out = subprocess.run(["git", "rev-parse", "--verify", "-q", "HEAD"], cwd=repo,
                          capture_output=True, text=True, encoding="utf-8")
    return out.returncode == 0


def _has_git_identity(repo: Path) -> bool:
    """True if `git commit` would resolve an author here (local, global or
    system config all count -- only `git config <key>` without --local sees
    all of them)."""
    for key in ("user.email", "user.name"):
        out = subprocess.run(["git", "config", key], cwd=repo,
                              capture_output=True, text=True, encoding="utf-8")
        if out.returncode != 0 or not out.stdout.strip():
            return False
    return True


def _initial_commit(target: Path) -> None:
    """Commit everything for a brand-new vault, if git has an identity to
    commit with. core.hooksPath (set just before this runs) points at the
    engine's guard hook, which the commit goes through like any other."""
    if not _has_git_identity(target):
        print("  git: no user.name/user.email configured; set them in this data repo "
              "and commit yourself, e.g.:")
        print(f'    git -C "{target}" add -A')
        print(f'    git -C "{target}" commit -m "chore: initialize vault"')
        return
    subprocess.run(["git", "add", "-A"], cwd=target, check=True, capture_output=True)
    commit = subprocess.run(["git", "commit", "-m", "chore: initialize vault"], cwd=target,
                             capture_output=True, text=True, encoding="utf-8")
    if commit.returncode == 0:
        print("  git: initial commit created (chore: initialize vault)")
    else:
        print("  git: initial commit failed:")
        print(f"    {commit.stderr.strip()}")
        print("  hint: fix the issue above, then `git add -A && git commit` yourself")


def cmd_init(args: argparse.Namespace) -> None:
    target = Path(args.dir).expanduser().resolve()
    if target == g.ENGINE.resolve() or g.ENGINE.resolve() in target.parents:
        sys.exit(f"refusing to create a data repo inside the engine ({g.ENGINE})")
    enclosing = _enclosing_repo(target)
    is_own_root = target.is_dir() and enclosing is not None and _same_path(str(enclosing), str(target))
    if enclosing is not None and not is_own_root:
        # Its hooks setting and commits would land in that other repo (e.g. turning off husky).
        sys.exit(f"refusing to create a data repo inside another git repo ({enclosing}): "
                 "init would change that repo's settings. Pick a folder outside it, "
                 "for example next to it (or run `git init` in the folder first to make it "
                 "a repo of its own).")

    config_path = target / "vault.config.json"
    existing = _load_existing_config(config_path)
    if existing:
        # Only a vault that already has a config can conflict with a newer
        # engine's layout; a brand-new one has nothing to protect yet.
        g._require_writable(g.Paths(g.ENGINE, target))
    elif is_own_root and _has_commits(target) and not getattr(args, "force", False):
        # target is a git repo's own root (not a subfolder of one), already has
        # commits, and has no vault.config.json/AGENTS.md of its own: it looks
        # like someone's code repo, not a fresh or existing data repo. Writing
        # templates and core.hooksPath into it (e.g. overriding an existing
        # husky setup) would be a surprising side effect.
        sys.exit(f"refusing to write vault-engine files into {target}: it is a git repo with "
                 "commits and is not already a data repo (no vault.config.json). Pass --force "
                 "if you really want to turn it into one, or pick an empty folder.")

    if not getattr(args, "profile", None):
        g.warn_invalid_profile(target, "init")  # --profile rewrites the value below
    old_profile = g.read_install_profile(target)
    # A new vault (no vault.config.json and no AGENTS.md yet) installs the memory profile
    # unless --profile says otherwise; an existing vault keeps what it has.
    is_new = not config_path.is_file() and not (target / "AGENTS.md").is_file()
    defaulted_to_memory = not getattr(args, "profile", None) and is_new
    if defaulted_to_memory:
        args.profile = "memory"
    profile = getattr(args, "profile", None) or old_profile
    target.mkdir(parents=True, exist_ok=True)
    copied, skipped = _copy_templates(target, profile)
    for rel in copied:
        print(f"  created: {rel}")
    for rel in skipped:
        print(f"  skipped (already exists): {rel}")
    if existing and copied:
        print("  note: this data repo already existed; the files marked created came back from "
              "the templates. Delete them again if you had removed them on purpose. To set only "
              "this computer's settings, use `machine` instead of `init`.")

    if getattr(args, "demo", False):
        demo_copied, demo_skipped = _copy_demo_vault(target)
        for rel in demo_copied:
            print(f"  demo: {rel}")
        for rel in demo_skipped:
            print(f"  demo skipped (already exists): {rel}")

    repo_existed = enclosing is not None
    if not repo_existed:
        subprocess.run(["git", "init"], cwd=target, check=True, capture_output=True)
        # CI only runs on main; `git init` alone may default to master depending
        # on the local git/global config, so pin it explicitly. Works on every
        # git version, unlike `git init -b main` (added in 2.28).
        subprocess.run(["git", "symbolic-ref", "HEAD", "refs/heads/main"], cwd=target,
                        check=True, capture_output=True)
        print("  git repo initialised (branch: main)")
    # Never touch a repo that already had commits before this run.
    had_commits = _has_commits(target) if repo_existed else False
    hooks_path = (g.ENGINE / "tools" / "hooks").as_posix()
    previous_hooks = subprocess.run(["git", "config", "--local", "core.hooksPath"], cwd=target,
                                    capture_output=True, text=True, encoding="utf-8").stdout.strip()
    subprocess.run(["git", "config", "core.hooksPath", hooks_path], cwd=target,
                    check=True, capture_output=True)
    was = (f" (was {previous_hooks})"
           if previous_hooks and not _same_path(previous_hooks, hooks_path) else "")
    print(f"  core.hooksPath = {hooks_path}{was}")

    interactive = _is_interactive(args)
    existing_feedback = existing.get("feedback") if isinstance(existing.get("feedback"), dict) else {}

    # project_roots is per-computer, never written into the shared vault.config.json
    # (every computer using this vault reads that file). An explicit flag, or an
    # interactive answer that differs from the default, is saved to this computer's
    # machine.json instead. No flag / no explicit answer -> nothing is written, and
    # graph.project_roots() falls back to the engine's own parent folder (or, for an
    # already-configured vault, to whatever vault.config.json still has, kept only
    # for backward compatibility).
    machine_roots = None
    if args.project_root:
        machine_roots = args.project_root
    elif not existing:
        default = str(g.ENGINE.parent)
        if interactive:
            raw = _ask("Project root folder (comma-separated for multiple paths)", default)
            answered = [p.strip() for p in raw.split(",") if p.strip()]
            if answered and answered != [default]:
                machine_roots = answered
    if machine_roots:
        machine_path = _write_machine_json(target, {"project_roots": machine_roots})
        print(f"  wrote: {machine_path.relative_to(target).as_posix()} "
              "(project roots are per computer, not shared via git)")
        if existing:
            print("  hint: `machine --project-root <path>` changes only this file")

    feedback_level = args.feedback
    if not feedback_level:
        if "level" in existing_feedback:
            feedback_level = existing_feedback["level"]
        elif interactive:
            for line in FEEDBACK_EXPLAIN.values():
                print(f"  {line}")
            feedback_level = _ask("Feedback level (off/metrics/reports)", "off")
        else:
            feedback_level = "off"  # opt-in only
    if feedback_level not in FEEDBACK_LEVELS:
        sys.exit(f"invalid feedback level: {feedback_level}")

    feedback_mode = args.feedback_mode
    if not feedback_mode:
        if "mode" in existing_feedback:
            feedback_mode = existing_feedback["mode"]
        elif interactive:
            feedback_mode = _ask("Feedback mode (auto/ask)", "ask")
        else:
            feedback_mode = "ask"
    if feedback_mode not in FEEDBACK_MODES:
        sys.exit(f"invalid feedback mode: {feedback_mode}")

    # config = dict(existing) carries forward any project_roots an older engine
    # version wrote there; init itself never adds or overwrites that key.
    config = dict(existing)
    config["feedback"] = {"level": feedback_level, "mode": feedback_mode}
    if getattr(args, "profile", None):
        config["profile"] = args.profile
    if "schema" not in config:
        schema = sys.modules.get("schema")
        config["schema"] = schema.SCHEMA_VERSION if schema is not None else 1
    config_file = target / "vault.config.json"
    config_file.write_text(json.dumps(config, indent=2, ensure_ascii=False) + "\n",
                            encoding="utf-8", newline="\n")
    print(f"  wrote: {config_file.relative_to(target).as_posix()}")
    profile_changed = bool(getattr(args, "profile", None)) and existing.get("profile") != args.profile
    if profile_changed and existing:
        print(f"  profile: {old_profile} -> {args.profile}")
        if args.profile == "memory" and old_profile != "memory":
            print("  note: nothing is uninstalled; worker agents, the codex-worker skill and "
                  "orchestration hooks already installed stay until you remove them. "
                  f"`{_graph_cmd('doctor')}` lists them and how to remove them.")

    if not had_commits:
        _initial_commit(target)
    elif profile_changed:
        # vault.config.json is shared by every computer using this vault: commit it like
        # the other engine writes, so doctor does not report it as uncommitted.
        outcome = g.commit_own_files(target, ["vault.config.json"],
                                     f"chore: set install profile to {args.profile}")
        g.report_commit(target, ["vault.config.json"], outcome, indent="  ")

    graph_py = g.ENGINE / "tools" / "graph.py"
    print("\nNext steps:")
    print(f"  1. python \"{graph_py}\" setup --data \"{target}\"")
    if profile == "memory":
        print("     (profile memory: no worker agents, delegation rules or style hooks; "
              f"`python \"{graph_py}\" claude-hooks --install` adds the memory hooks)")
        print("     The orchestration layer (worker agents, delegation rules, hooks) is not "
              "installed. To turn it on later:")
        print(f"       python \"{graph_py}\" init \"{target}\" --profile full --yes")
        print(f"       then python \"{graph_py}\" update --all --apply-agents "
              "(installs agents and hooks and replaces AGENTS.md).")
    print("  2. fill in your profile with a few questions:")
    print(f"     agent: python \"{graph_py}\" onboard --questions, ask the user, then")
    print(f"            python \"{graph_py}\" onboard --answers <answers.json> --data \"{target}\"")
    print(f"     terminal: python \"{graph_py}\" onboard --data \"{target}\"")


# --- setup -----------------------------------------------------------------------

def _set_user_env_var(name: str, value: str) -> None:
    """Persist a user-level env var on Windows. Isolated so tests can mock it
    without ever touching the real environment."""
    subprocess.run(["setx", name, value], check=True, capture_output=True)


def _user_env_var(name: str) -> str | None:
    """The value persisted for the user on Windows (what setx wrote). Processes
    started before setx, such as an open terminal or agent, don't see it."""
    if not _is_windows():
        return None
    return g.user_env_var(name)


def _same_path(a: str, b: str) -> bool:
    try:
        return Path(a).expanduser().resolve() == Path(b).expanduser().resolve()
    except OSError:
        return False


def _is_windows() -> bool:
    # A function, not a bare os.name check, so tests can pretend to be Windows
    # without patching os.name (which breaks pathlib on other systems).
    return os.name == "nt"


# Marks the block this tool owns inside a shell rc file, so a rerun replaces
# it in place instead of appending duplicates.
RC_BLOCK_START = "# >>> vault-engine >>>"
RC_BLOCK_END = "# <<< vault-engine <<<"


def _shell_name() -> str:
    """Basename of the user's login shell, e.g. 'zsh', 'bash', 'fish'."""
    return Path(os.environ.get("SHELL", "")).name


def _rc_file_for_shell(shell: str, platform: str, home: Path) -> Path:
    """Pure so it's unit-testable without touching the real home or $SHELL."""
    if shell == "zsh":
        return home / ".zshrc"
    if shell == "bash":
        return home / (".bash_profile" if platform == "darwin" else ".bashrc")
    if shell == "fish":
        return home / ".config" / "fish" / "config.fish"
    return home / ".profile"  # unknown/plain sh: the most portable fallback


def _fish_quote(value: str) -> str:
    # fish single quotes only recognise \\ and \' as escapes; shlex.quote's
    # POSIX-style '\'' trick isn't valid fish syntax.
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def _render_rc_block(pairs: list[tuple[str, str]], shell: str) -> str:
    """The delimited block written into the rc file, newline-terminated."""
    lines = [RC_BLOCK_START]
    for name, value in pairs:
        if shell == "fish":
            lines.append(f"set -gx {name} {_fish_quote(value)}")
        else:
            lines.append(f"export {name}={shlex.quote(value)}")
    lines.append(RC_BLOCK_END)
    return "\n".join(lines) + "\n"


def _upsert_block(text: str, block: str) -> str:
    """Replace an existing vault-engine block in `text`, or append `block` if
    there isn't one. Pure text-in, text-out so it's easy to unit test."""
    start = text.find(RC_BLOCK_START)
    if start != -1:
        end = text.find(RC_BLOCK_END, start)
        if end != -1:
            end += len(RC_BLOCK_END)
            if text[end:end + 1] == "\n":
                end += 1
            return text[:start] + block + text[end:]
    if text and not text.endswith("\n"):
        text += "\n"
    if text:
        text += "\n"
    return text + block


def _rc_block_present(path: Path, name: str) -> bool:
    """True if `path` has a vault-engine block that mentions `name` (used by
    doctor to tell 'set in the rc file but not in this process' from unset)."""
    if not path.exists():
        return False
    text = _read_text(path)
    start = text.find(RC_BLOCK_START)
    if start == -1:
        return False
    end = text.find(RC_BLOCK_END, start)
    return end != -1 and name in text[start:end]


def _write_rc_block(path: Path, pairs: list[tuple[str, str]], shell: str) -> bool:
    """Write/replace the vault-engine block in `path`. Returns True if the
    file's content changed (False when a rerun found nothing to update)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    new_text = _upsert_block(text, _render_rc_block(pairs, shell))
    if new_text == text:
        return False
    path.write_text(new_text, encoding="utf-8", newline="\n")
    return True


def _setup_env(data: Path, interactive: bool, assume_yes: bool = False) -> None:
    pairs = [("VAULT_ENGINE", str(g.ENGINE)), ("VAULT_DATA", str(data))]
    pending = [(n, v) for n, v in pairs if not (os.environ.get(n) and _same_path(os.environ[n], v))]
    for name, value in pairs:
        if (name, value) not in pending:
            print(f"  ok: {name} already set")
    if _is_windows():
        # A rerun in the same session: setx already saved it, only this process
        # (started before) can't see it yet.
        still_pending = []
        for name, value in pending:
            saved = _user_env_var(name)
            if saved and _same_path(saved, value):
                print(f"  ok: {name} already saved for your user "
                      "(restart terminals and agents to load it)")
            else:
                still_pending.append((name, value))
        pending = still_pending
    if not pending:
        return
    if _is_windows():
        do_it = True
        if interactive:
            do_it = _ask_yn("Set environment variables (persisted via setx)?", True)
        if do_it:
            for name, value in pending:
                _set_user_env_var(name, value)
                print(f"  set (setx): {name}={value}")
            print("  Restart open terminals and agents (Claude Code, Codex): "
                  "they only see the new values after a restart.")
        else:
            for name, value in pending:
                print(f"  export {name}={value}")
    else:
        rc_path = _rc_file_for_shell(_shell_name(), sys.platform, Path.home())
        is_tty = g.stdin_is_interactive()
        if is_tty and not assume_yes:
            do_it = _ask_yn(f"Write these to {rc_path}?", True)
        else:
            do_it = assume_yes or is_tty
        if do_it:
            changed = _write_rc_block(rc_path, pairs, _shell_name())
            if changed:
                print(f"  written: {rc_path}")
                print("  Restart open terminals and agents (Claude Code, Codex): "
                      "they only see the new values after a restart.")
            else:
                print(f"  ok: {rc_path} already set")
        else:
            print("  Add the following lines to your shell rc file:")
            for name, value in pending:
                print(f"    export {name}={value}")


def _blob_id(content: bytes) -> str:
    """The id git gives a file with this content (LF line endings, as stored)."""
    content = content.replace(b"\r\n", b"\n")
    return hashlib.sha1(b"blob %d\0" % len(content) + content).hexdigest()


def _shipped_blob_ids(rel: str) -> set[str]:
    """Ids of every version of the engine file `rel` in this checkout's history.
    Empty when the engine is not a git checkout (then nothing counts as ours)."""
    try:
        out = subprocess.run(["git", "log", "--root", "--format=", "--raw", "--no-abbrev", "--", rel],
                              cwd=g.ENGINE, capture_output=True, text=True, encoding="utf-8")
    except OSError:
        return set()
    ids = set()
    for line in out.stdout.splitlines() if out.returncode == 0 else []:
        fields = line.split()
        if line.startswith(":") and len(fields) >= 4:
            ids.update(f for f in fields[2:4] if f.strip("0"))
    return ids


def _backup_path(path: Path) -> Path:
    backup = path.with_name(path.name + ".bak")
    n = 1
    while backup.exists():
        n += 1
        backup = path.with_name(f"{path.name}.bak{n}")
    return backup


def _blob_contents(ids: set[str]) -> list[bytes]:
    """The contents of these git blobs (unknown ids are skipped), in one git call."""
    if not ids:
        return []
    try:
        out = subprocess.run(["git", "cat-file", "--batch"], cwd=g.ENGINE, capture_output=True,
                             input="".join(f"{i}\n" for i in sorted(ids)).encode("ascii"))
    except OSError:
        return []
    data, pos, found = out.stdout if out.returncode == 0 else b"", 0, []
    while (end := data.find(b"\n", pos)) >= 0:
        fields, pos = data[pos:end].split(), end + 1
        if len(fields) == 3:  # "<id> blob <size>"; a missing id has two fields
            size = int(fields[2])
            found.append(data[pos:pos + size])
            pos += size + 1
    return found


def _matching_versions(current: bytes, rel: str, source: Path, instructions) -> list[str]:
    """The shipped versions of the engine file `rel` whose instructions(text) equal
    those of the installed content `current` (only `current` itself when it is one of
    them byte for byte, LF endings). Empty: the file is the user's own or edited, or
    there is no history to tell."""
    current = current.replace(b"\r\n", b"\n")
    shipped = _lf_bytes(source) if source.is_file() else None
    try:
        mine = current.decode("utf-8")
    except UnicodeDecodeError:
        return []
    if current == shipped:
        return [mine]
    ids = _shipped_blob_ids(rel)
    if _blob_id(current) in ids:
        return [mine]
    versions = _blob_contents(ids) + ([] if shipped is None else [shipped])
    wanted = instructions(mine)
    texts = [v.replace(b"\r\n", b"\n").decode("utf-8", "replace") for v in versions]
    return [t for t in texts if instructions(t) == wanted]


def claude_agent_versions(content: bytes, name: str) -> list[str]:
    """_matching_versions for an installed agent file: model, effort and maxTurns are
    settings, not instructions. Non-empty means the file is the engine's."""
    import models
    return _matching_versions(content, f"tools/claude-agents/{name}",
                              g.ENGINE / "tools" / "claude-agents" / name,
                              models.worker_instructions)


def _data_dir_or_none(data_dir: Path | None) -> Path | None:
    if data_dir is not None:
        return data_dir
    try:
        return g.resolve_data_dir()
    except SystemExit:
        return None


def _wanted_claude_agent(src: Path, data_dir: Path | None) -> str:
    """What the agent file `src` should look like once installed."""
    import models
    return models.wanted_worker_md(src.read_text(encoding="utf-8"), src.stem, data_dir)


def stale_claude_agents(dest_dir: Path | None = None, data_dir: Path | None = None) -> list[str]:
    """Names of tools/claude-agents/*.md files that are missing from dest_dir (default
    <Claude config dir>/agents) or differ from the shipped file with the configured
    model, effort and turn cap of `data_dir`, sorted. Empty if every file matches, or
    the engine ships none. Cheap: no subprocess, just reads a handful of small files."""
    src_dir = g.ENGINE / "tools" / "claude-agents"
    dest_dir = dest_dir or g.claude_config_dir() / "agents"
    data_dir = _data_dir_or_none(data_dir)
    stale = []
    for src in sorted(src_dir.glob("*.md")) if src_dir.is_dir() else []:
        dest = dest_dir / src.name
        if not dest.exists() or dest.read_text(encoding="utf-8") != _wanted_claude_agent(src, data_dir):
            stale.append(src.name)
    return stale


def edited_claude_agents(dest_dir: Path | None = None, data_dir: Path | None = None) -> list[str]:
    """The subset of stale_claude_agents() that the user edited: the file exists and its
    instructions match no shipped version (the test _setup_agents_in uses).
    `update --all` keeps these, so they are not "out of date" in a way it can fix."""
    dest_dir = dest_dir or g.claude_config_dir() / "agents"
    return [name for name in stale_claude_agents(dest_dir, data_dir)
            if (dest_dir / name).is_file()
            and not claude_agent_versions((dest_dir / name).read_bytes(), name)]


def refreshable_claude_agents(dest_dir: Path | None = None,
                              data_dir: Path | None = None) -> list[str]:
    """stale_claude_agents() without the edited files: what `update --all` can fix."""
    edited = set(edited_claude_agents(dest_dir, data_dir))
    return [n for n in stale_claude_agents(dest_dir, data_dir) if n not in edited]


OBSOLETE_CLAUDE_AGENTS = ("worker-" "codex.md",)  # shipped earlier, no longer in tools/claude-agents/


def _skill_sources() -> list[Path]:
    src_dir = g.ENGINE / "tools" / "claude-skills"
    return sorted(src_dir.glob("*/SKILL.md")) if src_dir.is_dir() else []


def _lf_bytes(path: Path) -> bytes:
    return path.read_bytes().replace(b"\r\n", b"\n")


def stale_claude_skills(claude_dir: Path | None = None) -> list[str]:
    """Names of tools/claude-skills/<name>/ skills whose SKILL.md differs from (or is
    missing in) <claude_dir>/skills/<name>/ (default: the Claude config dir), sorted."""
    claude_dir = claude_dir or g.claude_config_dir()
    stale = []
    for src in _skill_sources():
        dest = claude_dir / "skills" / src.parent.name / "SKILL.md"
        if not dest.exists() or _lf_bytes(dest) != _lf_bytes(src):
            stale.append(src.parent.name)
    return stale


def _setup_skills_in(claude_dir: Path) -> None:
    """Copy tools/claude-skills/<name>/SKILL.md to <claude_dir>/skills/<name>/ (the
    engine owns these skill names; the file is overwritten when it differs). A file that
    was never shipped (the user's own skill of that name, or edited) is copied to a
    .bak first."""
    stale = stale_claude_skills(claude_dir)
    for src in _skill_sources():
        dest = claude_dir / "skills" / src.parent.name / "SKILL.md"
        if src.parent.name not in stale:
            print(f"  unchanged: {dest}")
            continue
        existed = dest.exists()
        if existed and _blob_id(dest.read_bytes()) not in _shipped_blob_ids(
                f"tools/claude-skills/{src.parent.name}/SKILL.md"):
            backup = _backup_path(dest)
            shutil.copy2(dest, backup)
            print(f"  backup (your own or edited skill): {backup}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(_lf_bytes(src))
        print(f"  {'updated' if existed else 'copied'}: {dest}")


def _remove_obsolete_agents_in(dest_dir: Path) -> None:
    """Delete agent files the engine used to ship and no longer does. A file that
    is not a shipped version (edited) is kept as a .bak copy instead of lost."""
    for name in OBSOLETE_CLAUDE_AGENTS:
        dest = dest_dir / name
        if not dest.is_file():
            continue
        if _blob_id(dest.read_bytes()) in _shipped_blob_ids(f"tools/claude-agents/{name}"):
            dest.unlink()
            print(f"  removed (no longer shipped): {dest}")
        else:
            backup = _backup_path(dest)
            dest.rename(backup)
            print(f"  removed (no longer shipped; your edited version kept as {backup})")


def _setup_agents(interactive: bool = False, data_dir: Path | None = None) -> None:
    """Copy the engine's subagent files into agents/ of every registered Claude
    config dir (~/.claude, $CLAUDE_CONFIG_DIR, see claude_dirs.py). A file there that
    is neither the engine's current version nor an earlier one is the user's own
    (or edited): it is only replaced after a yes in a terminal, with a backup."""
    src_dir = g.ENGINE / "tools" / "claude-agents"
    for claude_dir in claude_dirs.targets(prompt=interactive):
        if src_dir.is_dir():
            _setup_agents_in(src_dir, claude_dir / "agents", interactive, data_dir)
            _remove_obsolete_agents_in(claude_dir / "agents")
        _setup_skills_in(claude_dir)


def _setup_agents_in(src_dir: Path, dest_dir: Path, interactive: bool,
                     data_dir: Path | None = None) -> None:
    dest_dir.mkdir(parents=True, exist_ok=True)
    data_dir = _data_dir_or_none(data_dir)
    for src in sorted(src_dir.glob("*.md")):
        dest = dest_dir / src.name
        content = _wanted_claude_agent(src, data_dir)
        if not dest.exists():
            dest.write_text(content, encoding="utf-8", newline="\n")
            print(f"  copied: {dest}")
            continue
        current = dest.read_bytes()
        if current.replace(b"\r\n", b"\n") == content.encode("utf-8"):
            print(f"  unchanged: {dest}")
            continue
        versions = claude_agent_versions(current, src.name)
        if versions:
            _keep_hand_set_model(dest, src.stem, content, versions)
            dest.write_text(content, encoding="utf-8", newline="\n")
            print(f"  updated: {dest}")
            continue
        if interactive and _ask_yn(f"{dest} differs from the engine's version (your own or "
                                   "edited). Replace it? A copy is kept", False):
            backup = _backup_path(dest)
            shutil.copy2(dest, backup)
            dest.write_text(content, encoding="utf-8", newline="\n")
            print(f"  replaced: {dest} (your version: {backup})")
            continue
        print(f"  skipped (your own or edited version, kept): {dest}")
        print("    to install the engine's version, run setup in a terminal (it asks and keeps "
              "a copy), or rename that file and rerun setup")


def _keep_hand_set_model(dest: Path, role: str, content: str, versions: list[str]) -> None:
    """Before a refresh: a model or effort set by hand in the installed file (neither
    the configured nor a shipped value) would be lost, so keep a copy and say how to
    make the choice permanent."""
    import models
    have = models.worker_frontmatter(dest.read_text(encoding="utf-8"))
    want = models.worker_frontmatter(content)
    shipped = [models.worker_frontmatter(v) for v in versions]
    lost = [k for k in ("model", "effort")
            if k in have and k in want and have[k] != want[k]
            and all(s.get(k) != have[k] for s in shipped)]
    if not lost:
        return
    backup = _backup_path(dest)
    shutil.copy2(dest, backup)
    changes = ", ".join(f"{k} {have[k]} -> {want[k]}" for k in lost)
    flags = " ".join(f"--{role}{'-effort' if k == 'effort' else ''} {have[k]}" for k in lost)
    print(f"  note: {dest}: {changes} (your value is not in the config; copy: {backup}). To keep "
          f"it: graph.py models {flags} [--this-computer] --apply")


MACHINE_NAME_EXPLAIN = ("Learned links are saved per computer in .graph/learned/<name>.json, "
                        "which is committed and pushed with your notes. Pick a neutral name "
                        "(not your name or employer), e.g. laptop or pc-2.")


def _neutral_machine_name() -> str:
    return "pc-" + secrets.token_hex(2)


def _is_data_repo(data: Path) -> bool:
    return (data / "vault.config.json").exists() or (data / "AGENTS.md").exists()


def _machine_json(data: Path) -> dict:
    return _load_existing_config(data / ".graph" / "machine.json")


# --- project_map (folder -> project) -------------------------------------------------

def _map_file(data: Path, shared: bool) -> Path:
    return data / "vault.config.json" if shared else data / ".graph" / "machine.json"


def _map_entries(data: Path) -> list[tuple[str, str, object]]:
    """(source label, key, raw value) of every project_map entry, shared file first."""
    out = []
    for label, shared in (("shared", True), (".graph/machine.json", False)):
        raw = _load_existing_config(_map_file(data, shared)).get("project_map")
        if isinstance(raw, dict):
            out += [(label, str(key), value) for key, value in raw.items()]
    return out


def _map_folders(paths: "g.Paths", key: str) -> list[Path]:
    """Folders a project_map key names on this computer (relative keys: one per root)."""
    if os.path.isabs(key):
        return [Path(key)]
    return [root / key for root in g.project_roots(paths)]


def _map_key(paths: "g.Paths", raw: str, shared: bool) -> str:
    """The key stored for a folder: relative to the project root it sits under (POSIX),
    else the absolute path (machine.json only)."""
    folder = Path(raw).expanduser().resolve()
    for root in g.project_roots(paths):
        if root in folder.parents:
            return folder.relative_to(root).as_posix()
    if shared:
        sys.exit(f"machine: {folder} is not under a project root, so it cannot go into the "
                 "shared vault.config.json (it would be a path of this computer); drop "
                 "--shared to keep it in this computer's machine.json")
    return str(folder)


def _set_project_map(data: Path, shared: bool, mapping: dict) -> Path:
    """Write `project_map` into vault.config.json or machine.json, keeping every other
    key; an empty map removes the key."""
    path = _map_file(data, shared)
    path.parent.mkdir(parents=True, exist_ok=True)
    config = _load_existing_config(path)
    if mapping:
        config["project_map"] = mapping
    else:
        config.pop("project_map", None)
    g.atomic_write_text(path, json.dumps(config, indent=2, ensure_ascii=False) + "\n")
    return path


def _learned_file(data: Path, name: str) -> Path:
    return g.Paths(g.ENGINE, data).learned_dir / f"{name}.json"


def _rename_hint(data: Path, old: str, new: str) -> None:
    """Existing learned files are never renamed automatically (another computer
    may push to the same name); say how to carry one over."""
    if old != new and _learned_file(data, old).exists():
        print(f"  note: .graph/learned/{old}.json keeps its name and still counts. To keep "
              f"adding to it, rename it: git -C \"{data}\" mv .graph/learned/{old}.json "
              f".graph/learned/{new}.json (then commit)")


def _setup_machine(data: Path, interactive: bool) -> None:
    """Give this computer a name for its learned-links file, stored in the
    gitignored .graph/machine.json, so the hostname stays out of the vault. A
    computer that already has a learned file under its hostname keeps it."""
    if not _is_data_repo(data):
        print(f"  skipped (not a data repo): {data}")
        return
    env_name = g.sanitize_machine_name(os.environ.get("VAULT_MACHINE", ""))
    if env_name:
        print(f"  ok: {env_name} (from VAULT_MACHINE)")
        return
    saved = _machine_json(data).get("machine")
    if isinstance(saved, str) and g.sanitize_machine_name(saved):
        print(f"  ok: {g.sanitize_machine_name(saved)} (.graph/machine.json)")
        return
    host = g.machine_name()  # no VAULT_MACHINE, no saved name: the hostname
    host_used = _learned_file(data, host).exists()
    default = host if host_used else _neutral_machine_name()
    name = default
    if interactive:
        print(f"  {MACHINE_NAME_EXPLAIN}")
        raw = _ask("Name for this computer", default)
        answer = g.sanitize_machine_name(raw)
        if answer and not g.scan_line(raw):
            name = answer
        else:
            print(f"  using {default}: the answer was empty or looked like personal data")
    if name == host and host_used:
        print(f"  kept: .graph/learned/{host}.json (named after this computer's hostname). "
              "For a neutral name: machine --name <name>")
        return
    _write_machine_json(data, {"machine": name})
    print(f"  wrote: .graph/machine.json (machine name {name}, "
          f"learned links go to .graph/learned/{name}.json)")
    _rename_hint(data, host, name)


def _routing_line(data: Path) -> str:
    return f"@{data.as_posix()}/AGENTS.md"


def _routes_to(claude_md: Path, data: Path) -> bool:
    """True if any @import in claude_md resolves to <data>/AGENTS.md; a relative
    import such as `@vault/AGENTS.md` written by hand counts as well."""
    target = (data / "AGENTS.md").resolve()
    for raw in claude_md.read_text(encoding="utf-8").splitlines():
        raw = raw.strip()
        if raw.startswith("@"):
            ref = Path(raw[1:]).expanduser()
            if (ref if ref.is_absolute() else claude_md.parent / ref).resolve() == target:
                return True
    return False


def _setup_routing(data: Path) -> None:
    paths = g.Paths(g.ENGINE, data)
    line = _routing_line(data)
    for root in g.project_roots(paths):
        if not root.is_dir():
            print(f"  skipped (missing): {root}")
            continue
        if _is_git_repo(root):
            print(f"  skipped (inside a git repo): {root}")
            continue
        claude_md = root / "CLAUDE.md"
        if claude_md.exists():
            if _routes_to(claude_md, data):
                print(f"  ok: {claude_md} already routes here")
            else:
                print(f"  skipped (exists, no routing line): {claude_md}")
            continue
        claude_md.write_text(line + "\n", encoding="utf-8", newline="\n")
        print(f"  written: {claude_md}")


def _setup_user_level(data: Path) -> None:
    line = _routing_line(data)
    for claude_dir in claude_dirs.targets():
        _append_if_missing(claude_dir / "CLAUDE.md", line)
    # Codex gets the vault pointer from its SessionStart hook (codex-hooks --install), in
    # recognised folders only; a line in ~/.codex/AGENTS.md would reach every folder.
    print("  note: nothing is written for Codex; its vault pointer comes from the "
          "SessionStart hook (`codex-hooks --install`, or `update --all`)")


def cmd_setup(args: argparse.Namespace) -> None:
    data = Path(args.data).expanduser().resolve() if args.data else g.resolve_data_dir()
    interactive = _is_interactive(args)
    g.warn_invalid_profile(data, "setup")
    no_agents = args.no_agents
    if not no_agents and g.read_install_profile(data) == "memory":
        no_agents = True
        print("profile memory: skipping worker agents and skills")

    if not args.no_env:
        print("Environment variables:")
        _setup_env(data, interactive, args.yes)
    if not getattr(args, "no_machine", False):
        print("Machine name:")
        _setup_machine(data, interactive)
    if not no_agents:
        print("Claude Code subagents:")
        _setup_agents(interactive, data)
    if not args.no_routing:
        print("Project root routing:")
        _setup_routing(data)
    if args.user_level:
        print("User-level routing:")
        _setup_user_level(data)
    if not getattr(args, "no_projects", False):
        print("Projects:")
        _setup_projects(data)


def _setup_projects(data: Path) -> None:
    """Point at the next step (asking the user which discovered projects get
    notes) instead of doing it here: setup must stay non-interactive and this
    engine never writes project notes itself (see tools/discovery.py)."""
    discovery = sys.modules.get("discovery")
    if discovery is None:
        print("  skipped (discovery module unavailable)")
        return
    try:
        paths = g.Paths(g.ENGINE, data)
        projects = discovery.load_cached(paths, refresh=True)
        skip = set(discovery.skip_list(paths))
        missing = [p["name"] for p in projects if not p["has_notes"] and p["name"] not in skip]
    except Exception as exc:  # discovery problems must not fail setup
        print(f"  note: project discovery failed ({exc})")
        return
    if missing:
        print(f"  next step: ask the user which projects to add: python "
              f"\"{g.ENGINE / 'tools' / 'graph.py'}\" projects --ask ({', '.join(missing)})")
    else:
        print("  ok: every discovered project has notes")


# --- machine -----------------------------------------------------------------------
# This computer's own settings for a shared data repo, e.g. on a second computer
# after cloning it: writes only the gitignored .graph/machine.json.

def cmd_machine(args: argparse.Namespace) -> None:
    data = Path(args.data).expanduser().resolve() if args.data else g.resolve_data_dir()
    if not _is_data_repo(data):
        sys.exit(f"machine: {data} is not a data repo (no vault.config.json or AGENTS.md)")
    paths = g.Paths(g.ENGINE, data)
    before = g.machine_name(paths)

    updates: dict = {}
    if args.project_root:
        roots = []
        for raw in args.project_root:
            root = Path(raw).expanduser().resolve()
            if not root.is_dir():
                print(f"  note: {root} is not a folder on this computer; it is ignored until it is")
            roots.append(str(root))
        updates["project_roots"] = roots
    if args.name is not None:
        name = g.sanitize_machine_name(args.name)
        if not name:
            sys.exit("machine: --name needs letters or digits")
        if g.scan_line(args.name):
            sys.exit("machine: that name looks like personal data; pick a neutral one "
                     "such as laptop or pc-2")
        updates["machine"] = name
    if getattr(args, "engine_developer", None) is not None:
        updates["engine_developer"] = getattr(args, "engine_developer") == "on"

    shared = bool(getattr(args, "shared", False))
    map_specs = getattr(args, "map", None) or []
    unmap_specs = getattr(args, "unmap", None) or []
    also = getattr(args, "also", None)
    if (shared or also) and not (map_specs or unmap_specs):
        sys.exit("machine: --shared and --also go with --map (or --unmap)")
    if also is not None and not (map_specs and g._valid_project_name(also)):
        sys.exit("machine: --also needs --map and a project name")
    if map_specs or unmap_specs:
        existing = _load_existing_config(_map_file(data, shared)).get("project_map")
        mapping = dict(existing) if isinstance(existing, dict) else {}
        for spec in map_specs:
            folder, _, project = spec.rpartition("=")
            if not folder.strip() or not g._valid_project_name(project):
                sys.exit(f"machine: --map expects FOLDER=PROJECT (a project name, no slashes), "
                         f"got {spec!r}")
            key = _map_key(paths, folder.strip(), shared)
            mapping[key] = {"project": project, "also": [also]} if also else project
            if not Path(folder.strip()).expanduser().is_dir():
                print(f"  note: {folder.strip()} is not a folder on this computer yet")
            print(f"  mapped: {key} -> {project}" + (f" (also {also})" if also else ""))
        for raw in unmap_specs:
            keys = {raw.strip(), raw.strip().replace("\\", "/").strip("/")}
            try:
                keys.add(_map_key(paths, raw.strip(), shared))
            except SystemExit:
                pass
            removed = [k for k in keys if mapping.pop(k, None) is not None]
            print(f"  unmapped: {raw}" if removed else
                  f"  note: no map entry for {raw} in {_map_file(data, shared).name}")
        written = _set_project_map(data, shared, mapping)
        print(f"  wrote: {written.relative_to(data).as_posix()} (project_map); "
              "nothing else was changed")

    if updates:
        _write_machine_json(data, updates)
        print(f"  wrote: .graph/machine.json ({', '.join(updates)}); nothing else was changed")
        if "machine" in updates and g.sanitize_machine_name(os.environ.get("VAULT_MACHINE", "")):
            print("  note: VAULT_MACHINE is set and wins over this name")
        if "project_roots" in updates:
            print("  note: this replaces the saved project root list on this computer (not "
                  "merged with the previous one); run `setup --data <this data repo>` to add "
                  "CLAUDE.md routing for any new root")
        _rename_hint(data, before, g.machine_name(paths))

    saved = _machine_json(data)
    source = ("VAULT_MACHINE" if g.sanitize_machine_name(os.environ.get("VAULT_MACHINE", ""))
              else ".graph/machine.json" if isinstance(saved.get("machine"), str)
              and g.sanitize_machine_name(saved["machine"]) else "hostname")
    print(f"machine name: {g.machine_name(paths)} ({source})")
    print("project roots: " + ", ".join(str(r) for r in g.project_roots(paths)))
    print("engine developer machine: " + ("yes" if saved.get("engine_developer") is True else "no"))
    entries = _map_entries(data)
    print("project map: " + ("" if entries else "(empty)"))
    for label, key, value in entries:
        parsed = g.parse_map_value(value)
        shown = (f"{parsed[0]}" + (f" (also {parsed[1][0]})" if parsed[1] else "")
                 if parsed else "(malformed, ignored)")
        print(f"  {key} -> {shown}  [{label}]")


# --- doctor ------------------------------------------------------------------------

def _lint_summary(data: Path) -> tuple[bool, str]:
    """Run cmd_lint's checks without letting its sys.exit escape. Returns (ok, summary)."""
    buf = io.StringIO()
    ok = True
    try:
        with redirect_stdout(buf):
            g.cmd_lint(argparse.Namespace(), g.Paths(g.ENGINE, data))
    except SystemExit as exc:
        ok = not exc.code
    lines = [l for l in buf.getvalue().splitlines() if l.strip()]
    summary = lines[-1] if lines else "no output"
    return ok, summary


AGENT_TOOLS = (("claude", "Claude Code"), ("codex", "Codex"))


def _which(tool: str) -> str | None:
    # Wrapped so tests can control what is "installed".
    return shutil.which(tool)


_CI_PIN_RE = re.compile(r"uses:\s*[\w.\-]+/vault-engine@(\S+)")
_CI_PUSH_BRANCHES_RE = re.compile(r"^\s*push:[ \t]*\n\s*branches:\s*\[([^\]]*)\]", re.M)


def _has_remote(data: Path) -> bool:
    try:
        out = subprocess.run(["git", "remote"], cwd=data, capture_output=True, text=True,
                              encoding="utf-8")
    except OSError:
        return False
    return out.returncode == 0 and bool(out.stdout.strip())


def _local_ref_exists(data: Path, ref: str) -> bool:
    """True if `ref` is known locally (e.g. refs/remotes/origin/main from an
    earlier fetch); never fetches, so this stays a fast, offline check."""
    try:
        out = subprocess.run(["git", "rev-parse", "--verify", "--quiet", ref], cwd=data,
                              capture_output=True, text=True, encoding="utf-8")
    except OSError:
        return False
    return out.returncode == 0


def _version_tuple(ref: str) -> tuple[int, int, int] | None:
    m = re.fullmatch(r"v(\d+)\.(\d+)\.(\d+)", ref)
    return tuple(int(x) for x in m.groups()) if m else None  # type: ignore[return-value]


def _vault_ci_checks(data: Path, channel: str, engine_ref: str | None) -> list[tuple[str, str]]:
    """Problems an older vault's CI workflow carries over: the engine pin lags
    behind a stable install, the data repo is on the legacy `master` branch
    while CI is configured for `main`, or `init` never found a GitHub remote to
    fill the engine repo placeholder in. Feature branches are intentionally
    ignored: pull requests can still run the workflow, and renaming/deleting
    them is not an appropriate doctor suggestion."""
    text = _read_text(data / ".github" / "workflows" / "vault.yml")
    if not text:
        return []
    found: list[tuple[str, str]] = []
    if ENGINE_REPO_PLACEHOLDER in text:
        found.append(("WARN", f"vault CI workflow still has the {ENGINE_REPO_PLACEHOLDER} "
                              "placeholder (no GitHub remote found when init ran): edit "
                              ".github/workflows/vault.yml and set `uses:` to "
                              "<owner>/vault-engine@<ref> by hand, then commit and push"))
    pin = _CI_PIN_RE.search(text)
    stale = False
    if channel == "stable":
        stale = bool(engine_ref and pin and pin.group(1) != engine_ref)
    elif channel == "dev" and engine_ref and pin:
        # Dev: the reference is the newest release tag reachable from HEAD; only
        # a pin on an older release counts (`main` is a deliberate dev pin).
        have, want = _version_tuple(pin.group(1)), _version_tuple(engine_ref)
        stale = have is not None and want is not None and have < want
    if stale:
        found.append(("WARN", f"vault CI runs the engine at @{pin.group(1)}, this engine is "
                              f"{engine_ref}: run {_graph_cmd('update')} (re-pins it and commits "
                              ".github/workflows/vault.yml), then push"))
    push = _CI_PUSH_BRANCHES_RE.search(text)
    branches = [b.strip().strip("'\"") for b in push.group(1).split(",")] if push else []
    try:
        out = subprocess.run(["git", "symbolic-ref", "-q", "--short", "HEAD"], cwd=data,
                              capture_output=True, text=True, encoding="utf-8")
        branch = out.stdout.strip() if out.returncode == 0 else ""
    except OSError:
        branch = ""
    if branch == "master" and branches and branch not in branches:
        target = "main" if "main" in branches else branches[0]
        if not _has_remote(data):
            # No remote to push to yet (or to run CI at all): renaming the
            # branch is all that applies here.
            found.append(("WARN", f"vault CI runs on pushes to {', '.join(branches)}, but the "
                                  f"data repo is on {branch}, so CI would never run once a "
                                  f"remote is added: git branch -m {branch} {target}"))
        else:
            pull = (f" && git pull --rebase origin {target}"
                    if _local_ref_exists(data, f"refs/remotes/origin/{target}") else "")
            found.append(("WARN", f"vault CI runs on pushes to {', '.join(branches)}, but the "
                                  f"data repo is on {branch}, so CI never runs: git branch -m "
                                  f"{branch} {target}{pull} && git push -u origin {target}; then "
                                  f"set {target} as the GitHub default branch and delete "
                                  f"{branch} (Settings > Branches, or `gh repo edit "
                                  f"--default-branch {target}` and `git push origin --delete "
                                  f"{branch}`)"))
    return found


def _uncommitted_checks(data: Path) -> list[tuple[str, str]]:
    """Files engine commands write (g.ENGINE_FILES) that are not committed, and
    how many other changes are pending. Each engine command commits its own
    files; what is left here came from an older engine, a failed commit (no git
    identity, the guard) or a hand edit."""
    changed = g.git_status(data)
    if changed is None:
        return []  # not a git repo: the core.hooksPath check already fails
    if not changed:
        return [("OK", "data repo: nothing uncommitted")]
    has_head = subprocess.run(["git", "rev-parse", "--verify", "-q", "HEAD"], cwd=data,
                              capture_output=True, text=True, encoding="utf-8").returncode == 0
    if not has_head:
        return [("WARN", f"data repo has no commits yet: git -C \"{data}\" add -A && "
                         f"git -C \"{data}\" commit -m \"chore: initialize vault\"")]
    owned = g.git_status(data, g.ENGINE_FILES) or []
    found: list[tuple[str, str]] = []
    if owned:
        names = " ".join(owned)
        found.append(("WARN", f"uncommitted vault-engine files in the data repo: {', '.join(owned)}: "
                              f"git -C \"{data}\" add -- {names} && git -C \"{data}\" commit "
                              f"-m \"chore: save vault-engine files\" -- {names}, then push"))
    others = len(changed) - len(owned)
    if others:
        found.append(("INFO", f"{others} other uncommitted change(s) in the data repo "
                              f"(git -C \"{data}\" status)"))
    return found


def _branch_checks(data: Path) -> list[tuple[str, str]]:
    """WARN when the data repo's main checkout is not on its default branch: engine
    commits are skipped there (`commit_own_files`). Says whether the branch is already
    merged (no commits outside origin/<default>), in which case switching back is safe."""
    state = g.checkout_branch_state(data)
    if state is None:
        return []
    current, default = state
    if current == default:
        return []
    warning = g.branch_warning(data) or ""
    where = f"branch '{current}'" if current else "a detached HEAD"
    if _local_ref_exists(data, f"refs/remotes/origin/{default}"):
        try:
            out = subprocess.run(["git", "rev-list", "--count", f"origin/{default}..HEAD"],
                                 cwd=data, capture_output=True, text=True, encoding="utf-8")
        except OSError:
            out = None
        if out is not None and out.returncode == 0 and out.stdout.strip() == "0":
            warning += (f". {where.capitalize()} is already merged into origin/{default} "
                        f"(no commits outside it): switch back, nothing is lost")
        elif out is not None and out.returncode == 0:
            warning += (f". {where.capitalize()} is NOT merged into origin/{default} "
                        f"({out.stdout.strip()} commit(s) outside it): merge or push it first, "
                        f"or keep working there on purpose")
    else:
        warning += f". Cannot tell whether it is merged: no origin/{default} here"
    return [("WARN", warning)]


def _gitignore_checks(data: Path) -> list[tuple[str, str]]:
    """Template .gitignore lines the vault lacks, and files git tracks although
    .gitignore now ignores them (a later ignore rule never untracks a file)."""
    found: list[tuple[str, str]] = []
    schema = sys.modules.get("schema")
    if schema is not None:
        missing = schema.missing_gitignore_lines(g.Paths(g.ENGINE, data))
        if missing:
            found.append(("WARN", f".gitignore lacks {len(missing)} line(s) of the engine "
                                  f"template ({', '.join(missing)}): run "
                                  "`python \"$VAULT_ENGINE/tools/graph.py\" migrate`"))
    try:
        out = subprocess.run(["git", "ls-files", "-ci", "--exclude-standard", "-z"], cwd=data,
                             capture_output=True, text=True, encoding="utf-8")
    except OSError:
        return found
    tracked = [f for f in out.stdout.split("\0") if f] if out.returncode == 0 else []
    if tracked:
        shown = ", ".join(tracked[:10]) + (f" and {len(tracked) - 10} more" if len(tracked) > 10 else "")
        found.append(("WARN", f"tracked by git although ignored: {shown}: untrack with "
                              f"`git -C \"{data}\" rm --cached <file>` and commit"))
    return found


def _doctor_data_dir(data_arg: str | None,
                     rc_path: Path) -> tuple[Path | None, list[tuple[str, str]]]:
    """The data dir doctor checks and the VAULT_DATA lines to report. --data wins;
    otherwise VAULT_DATA/VAULT_HOME, then (Windows) the value setx saved for the
    user, which a terminal or agent started before setup can't see yet."""
    data = Path(data_arg).expanduser().resolve() if data_arg else None
    raw = os.environ.get("VAULT_DATA") or os.environ.get("VAULT_HOME")
    if raw:
        if data is not None and not _same_path(raw, str(data)):
            return data, [("WARN", f"VAULT_DATA={raw} != --data {data}")]
        return data or Path(raw).expanduser().resolve(), []
    saved = _user_env_var("VAULT_DATA") or _user_env_var("VAULT_HOME")
    if saved:
        return data or Path(saved).expanduser().resolve(), [
            ("WARN", "VAULT_DATA is set for the user but not in this process: "
                     "manual: restart the terminal and the agent")]
    if not _is_windows() and _rc_block_present(rc_path, "VAULT_DATA"):
        msg = (f"VAULT_DATA is set in {rc_path} but not in this process: "
               "manual: restart the terminal and the agent")
        return data, [("WARN", msg) if data else ("FAIL", msg + " (or pass --data)")]
    if data is not None:
        return data, [("WARN", "VAULT_DATA not set: run setup --data")]
    return None, [("FAIL", "VAULT_DATA (or VAULT_HOME) not set: run setup --data, "
                           "or pass --data to doctor")]


# Every doctor WARN names the command that fixes it (preferably `update --all`) or
# says "manual:" when the engine cannot fix it; check() enforces this.
FIX_MARKERS = ("graph.py", "git ", "git -C", "manual:")


def has_fix(msg: str) -> bool:
    return any(marker in msg for marker in FIX_MARKERS)


def _graph_cmd(command: str) -> str:
    return f'python "{g.ENGINE / "tools" / "graph.py"}" {command}'


def state_file_problems(paths: "g.Paths") -> list[tuple[Path, str]]:
    """Shared state files under .graph/ that do not parse or hold git conflict markers."""
    graph_dir = paths.data / ".graph"
    candidates = sorted(paths.learned_dir.glob("*.json")) if paths.learned_dir.exists() else []
    candidates += [graph_dir / "machine.json", paths.embed_cache, paths.config_file]
    found = []
    for path in candidates:
        problem = g.state_json_problem(path)
        if problem:
            found.append((path, problem))
    return found


def agent_memory_counts(claude_dir: Path, note_ids: set[str]) -> tuple[int, int, int]:
    """Count Claude's private memory records under `<claude_dir>/projects/*/memory/`:
    (records, project folders with a memory dir, records with no `[[name]]` link to a
    vault note). `MEMORY.md` is the index, not a record. A link counts when its name
    equals a note id or a note's last path part, ignoring case, `|alias` and `#heading`.
    The engine only counts; it never changes a record."""
    names = {n.casefold() for n in note_ids} | {n.rsplit("/", 1)[-1].casefold() for n in note_ids}
    records = folders = unlinked = 0
    for memory in sorted((claude_dir / "projects").glob("*/memory")):
        if not memory.is_dir():
            continue
        folders += 1
        for record in sorted(memory.glob("*.md")):
            if record.name == "MEMORY.md" or not record.is_file():
                continue
            records += 1
            try:
                text = record.read_text(encoding="utf-8", errors="replace")
            except OSError:
                text = ""
            targets = (m.split("|")[0].split("#")[0].strip().casefold()
                       for m in re.findall(r"\[\[([^\]\n]+)\]\]", text))
            if not any(t in names for t in targets):
                unlinked += 1
    return records, folders, unlinked


def _memory_leftovers(data: Path | None, claude_hooks, codex_hooks) -> list[str]:
    """One line per kind of orchestration piece the engine installs that is still on this
    computer. Only pieces the engine itself installs match: its hook scripts by name, the
    shipped worker agent files and skill by name. Never user hooks or user agents."""
    lines = []
    src_dir = g.ENGINE / "tools" / "claude-agents"
    shipped = [p.name for p in sorted(src_dir.glob("*.md"))] if src_dir.is_dir() else []
    for claude_dir, _source in claude_dirs.sources(data):
        if claude_hooks is not None:
            hooks = claude_hooks.orchestration_leftovers(claude_dir / "settings.json")
            if hooks:
                lines.append(f"Claude hooks in {claude_dir / 'settings.json'}: {', '.join(hooks)}")
        agents = [n for n in shipped if (claude_dir / "agents" / n).is_file()]
        if agents:
            lines.append(f"Claude worker agents in {claude_dir / 'agents'}: {', '.join(agents)}")
        # Only shipped versions count: a skill of the same name the user wrote is theirs.
        skills = [src.parent.name for src in _skill_sources()
                  if (dest := claude_dir / "skills" / src.parent.name / "SKILL.md").is_file()
                  and (_lf_bytes(dest) == _lf_bytes(src) or _blob_id(dest.read_bytes())
                       in _shipped_blob_ids(f"tools/claude-skills/{src.parent.name}/SKILL.md"))]
        if skills:
            lines.append(f"Claude skill in {claude_dir / 'skills'}: {', '.join(skills)}")
    if codex_hooks is not None and codex_hooks.codex_home().is_dir():
        home = codex_hooks.codex_home()
        hooks, workers = codex_hooks.leftovers(home / "hooks.json", home / "agents")
        if hooks:
            lines.append(f"Codex hooks in {home / 'hooks.json'}: {', '.join(hooks)}")
        if workers:
            lines.append(f"Codex worker files in {home / 'agents'}: {', '.join(workers)}")
        skills = codex_hooks.skill_leftovers(home / "agents")
        if skills:
            lines.append(f"Codex skill in {home / 'skills'}: {', '.join(skills)}")
    return lines


def _shadowed_defaults(data: Path) -> list[str]:
    """INFO lines for the vault's own copies of engine default notes marked
    `layer: orchestration` (same id: the vault's copy wins and engine updates to the
    default never reach it), and for an inbox/_template.md that differs from the shipped
    one. An override is a legitimate choice, so these are never warnings."""
    lines = []
    defaults = g.ENGINE / "defaults"
    for src in sorted(defaults.rglob("*.md")) if defaults.is_dir() else []:
        rel = src.relative_to(defaults)
        if rel.parts[0] == "config" or rel.name.startswith("_") or len(rel.parts) == 1:
            continue
        try:
            meta, _body = g.parse_frontmatter(src.read_text(encoding="utf-8"))
        except (OSError, UnicodeError):
            continue
        own = data / rel
        if meta.get("layer") == g.ORCHESTRATION_LAYER and own.is_file():
            lines.append(f"{rel.with_suffix('').as_posix()}: this vault's own copy ({own}) is "
                         f"used instead of the engine's default; engine updates to that note do "
                         f"not reach it (compare with {src} if you want them)")
    shipped = g.ENGINE / "templates" / "inbox" / "_template.md"
    own = data / "inbox" / "_template.md"
    try:
        if own.is_file() and shipped.is_file() and (
                own.read_bytes().replace(b"\r\n", b"\n") != shipped.read_bytes().replace(b"\r\n", b"\n")):
            lines.append(f"inbox/_template.md: this vault's copy ({own}) differs from the shipped "
                         f"template ({shipped}); it is copied once and never refreshed, so "
                         f"template changes in the engine do not reach it")
    except OSError:
        pass
    return lines


def _folder_scope_infos(paths) -> list[str]:
    """INFO lines about the folder-scope gate (orch_gate.in_scope), never WARN or FAIL:
    one when doctor runs from a folder the engine does not recognise, one when a project
    root is the home folder or a drive root (then every folder counts as recognised)."""
    out: list[str] = []
    try:
        here = Path.cwd()
        if not g.orch_gate.in_scope(here, paths.data, g.ENGINE):
            root_cmd = _graph_cmd(f'machine --project-root "{here}"')
            map_cmd = _graph_cmd(f'machine --map "{here}=PROJECT"')
            out.append(
                f"this folder ({here}) is not a recognised project folder: orchestration hooks, "
                "the orchestration rule and the statusline vault section stay quiet in sessions "
                f"started here; bring it in with {root_cmd} (a folder of projects) or "
                f"{map_cmd} (one folder, one project)")
    except Exception:
        pass
    try:
        home = g.orch_gate.normalize_folder(Path.home())
        for root in g.project_roots(paths):
            resolved = g.orch_gate.normalize_folder(root)
            if resolved == home or resolved.parent == resolved:
                kind = "the home folder" if resolved == home else "a drive root"
                out.append(
                    f"project root {root} is {kind}, so every folder counts as a recognised "
                    "project folder and the folder-scope gate never silences anything; "
                    f"narrow it with {_graph_cmd('machine --project-root <folder of projects>')}")
                break
    except Exception:
        pass
    return out


def cmd_doctor(args: argparse.Namespace) -> None:
    if getattr(args, "live", False):
        # Only the live pipeline checks (probe task + SubagentStop record), nothing else.
        data = _doctor_data_dir(getattr(args, "data", None),
                                _rc_file_for_shell(_shell_name(), sys.platform, Path.home()))[0]
        if data is None:
            sys.exit("FAIL data: no data folder found; set VAULT_DATA or pass --data")
        os.environ["VAULT_DATA"] = str(data)
        live = g.live_checks(g.Paths(g.ENGINE, data))
        for status, msg in live:
            print(f"{status:<4} {msg}")
        sys.exit(1 if any(status == "FAIL" for status, _ in live) else 0)
    checks: list[tuple[str, str]] = []

    def check(status: str, msg: str) -> None:
        if status == "WARN" and not has_fix(msg):
            msg += "; manual: no automatic fix, see docs/agent-setup.md"
        checks.append((status, msg))

    rc_path = _rc_file_for_shell(_shell_name(), sys.platform, Path.home())
    data, data_checks = _doctor_data_dir(getattr(args, "data", None), rc_path)

    check("OK", f"vault-engine {g.__version__}")

    update = sys.modules.get("update")
    status, ref = "unknown", None
    if update is not None:
        status, ref = update.channel(g.ENGINE)
        if status == "stable":
            check("OK", f"channel: stable ({ref})")
        elif status == "dev":
            if data is not None and update.is_engine_developer(data):
                check("INFO", f"channel: dev ({ref}), engine developer machine "
                              f"(machine --engine-developer off to undo): update with "
                              f"{_graph_cmd('update --all')}")
            else:
                tag = update._highest_tag(update._local_tags(g.ENGINE)) or "<latest vX.Y.Z tag>"
                check("WARN", f"channel: dev ({ref}): this computer follows the development "
                              "branch, not a release; switch to the latest stable release with "
                              f"{_graph_cmd(f'update --to {tag} --yes')} (if this is the engine "
                              f"developer's machine: {_graph_cmd('machine --engine-developer on')})")
        elif status == "prerelease":
            check("INFO", f"channel: prerelease ({ref}): not a release tag; "
                          "update manually to a vX.Y.Z tag")
        else:
            check("INFO", "channel: unknown (not at a release tag and not on a branch)")
        if status == "stable":
            settings = (update.load_settings(g.Paths(g.ENGINE, data))
                        if data is not None else dict(update.DEFAULT_SETTINGS))
            if settings.get("check", True):
                latest = update.record_check(g.ENGINE)
                if latest is None:
                    check("INFO", "could not check for updates")
                else:
                    current_v = update.parse_version(g.__version__)
                    latest_v = update.parse_version(latest)
                    if latest_v and current_v and latest_v > current_v:
                        check("WARN", f"vault-engine {'.'.join(str(n) for n in latest_v)} "
                                      f"available (current {g.__version__}): run "
                                      f"{_graph_cmd('update --all')}")
                    else:
                        check("OK", "up to date")

    if sys.version_info >= (3, 10):
        check("OK", f"Python {sys.version.split()[0]}")
    else:
        check("FAIL", f"Python {sys.version.split()[0]} < 3.10")

    # Which agent CLIs can follow AGENTS.md here; Ollama only adds semantic search.
    found = {tool: _which(tool) for tool, _ in AGENT_TOOLS}
    for tool, label in AGENT_TOOLS:
        check("OK" if found[tool] else "INFO", f"{label}: {'found' if found[tool] else 'not found'}")
    if not any(found.values()):
        check("WARN", "no supported agent CLI found (claude, codex)")
    if not _which("ollama"):
        check("INFO", "ollama CLI not found (keyword-only search unless Ollama runs elsewhere)")

    raw_engine = os.environ.get("VAULT_ENGINE")
    if not raw_engine and _user_env_var("VAULT_ENGINE"):
        check("WARN", "VAULT_ENGINE is set for the user but not in this process: "
                      "manual: restart the terminal and the agent")
    elif not raw_engine and not _is_windows() and _rc_block_present(rc_path, "VAULT_ENGINE"):
        check("WARN", f"VAULT_ENGINE is set in {rc_path} but not in this process: "
                      "manual: restart the terminal and the agent")
    elif not raw_engine:
        check("WARN", "VAULT_ENGINE not set")
    elif not _same_path(raw_engine, str(g.ENGINE)):
        check("WARN", f"VAULT_ENGINE={raw_engine} != {g.ENGINE}")
    else:
        check("OK", "VAULT_ENGINE matches this engine")

    for data_status, msg in data_checks:
        check(data_status, msg)

    if data is not None:
        if (data / "AGENTS.md").exists():
            check("OK", f"data dir has AGENTS.md ({data})")
        else:
            check("FAIL", f"data dir has no AGENTS.md ({data})")
        if update is not None:
            agents_state, agents_msg = update.agents_md_status(g.ENGINE, data)
            if agents_state in ("current", "customized"):
                check("OK", agents_msg)
            elif agents_state == "stale":
                check("WARN", f"{agents_msg}: run {_graph_cmd('update --all')} "
                              "(shows the diff and replaces the file)")
            elif agents_state == "newer":
                check("INFO", agents_msg)

        try:
            out = subprocess.run(["git", "config", "core.hooksPath"], cwd=data,
                                  capture_output=True, text=True, encoding="utf-8").stdout.strip()
        except OSError:
            out = ""
        expected = (g.ENGINE / "tools" / "hooks").as_posix()
        if out and _same_path(out, str(g.ENGINE / "tools" / "hooks")):
            check("OK", "core.hooksPath points at this engine's hooks")
        else:
            check("FAIL", f"core.hooksPath={out or '(unset)'}, expected {expected}")

    if data is not None:
        profile_dir = data / "profile"
        unfilled = [p.name for p in sorted(profile_dir.glob("*.md"))
                    if SKELETON_MARKER in _read_text(p)] if profile_dir.is_dir() else []
        if unfilled:
            check("WARN", "profile not filled yet: run "
                          f"`{_graph_cmd('onboard --questions')}`, ask the user, then "
                          f"`{_graph_cmd('onboard --answers <file>')}` (or `onboard` in a terminal)")

    if data is not None:
        try:
            import budgets as _budgets
            if _budgets.old_shape_in_config(data):
                new = json.dumps({"budgets": {"roles": _budgets.load_budgets(data)["roles"]}})
                check("WARN", "vault.config.json uses the old budgets shape (classes S/M/L/verify "
                              "with max_tokens); it still works for now. manual: rewrite `budgets.roles` as "
                              f"one turn cap per role (keep `budgets.context`): {new}")
        except Exception:  # must not hide the other checks
            pass

    claude_hooks = sys.modules.get("claude_hooks")
    models = sys.modules.get("models")
    user_config = sys.modules.get("user_config")
    memory_only = g.read_install_profile(data) == "memory"
    bad_profile = g.invalid_profile_message(data)
    if bad_profile:
        check("WARN", f"{bad_profile}; manual: set it to \"memory\" or \"full\" "
                      f"(or run {_graph_cmd('init <data> --profile memory|full')})")
    if memory_only:
        check("INFO", "install profile: memory (worker agents, models and orchestration "
                      "hooks are intentionally not installed; Codex gets only the "
                      "vault-pointer hook; to enable the rest: "
                      f"{_graph_cmd('init <data> --profile full')}, then "
                      f"{_graph_cmd('update --all --apply-agents')})")
    require_merge_deny = False
    if not memory_only and claude_hooks is not None and user_config is not None and data is not None:
        template = user_config.resolve_source(g.Paths(g.ENGINE, data), user_config.SETTINGS_SRC)
        require_merge_deny = template is not None and claude_hooks.has_merge_deny(template)
    for claude_dir, source in claude_dirs.sources(data):
        settings = claude_dir / "settings.json"
        check("OK", f"Claude config dir: {claude_dir} ({source})")
        if memory_only:
            if claude_hooks is not None:
                check(*claude_hooks.reinforce_check_status(settings))
                check(*claude_hooks.git_guard_status(settings))
                check(*claude_hooks.merge_permission_status(settings))
            continue
        stale = stale_claude_agents(claude_dir / "agents", data)
        edited = edited_claude_agents(claude_dir / "agents", data) if stale else []
        stale = [n for n in stale if n not in edited]
        if stale:
            check("WARN", f"claude-agents out of date in {claude_dir / 'agents'}: "
                          f"{', '.join(stale)}; run {_graph_cmd('update --all')}")
        if edited:
            check("INFO", f"claude-agents edited by you, kept by update (not a fault): "
                          f"{', '.join(edited)} in {claude_dir / 'agents'}; to get the shipped "
                          f"version back, delete the file and run {_graph_cmd('update --all')} "
                          f"(compare with {g.ENGINE / 'tools' / 'claude-agents'} first)")
        if not stale and not edited:
            check("OK", f"claude-agents up to date in {claude_dir / 'agents'}")
        if _skill_sources():
            stale_skills = stale_claude_skills(claude_dir)
            if stale_skills:
                check("WARN", f"claude-skills missing or out of date in {claude_dir / 'skills'}: "
                              f"{', '.join(stale_skills)}; run {_graph_cmd('update --all')}")
            else:
                check("OK", f"claude-skills up to date in {claude_dir / 'skills'}")
        obsolete = [n for n in OBSOLETE_CLAUDE_AGENTS if (claude_dir / "agents" / n).exists()]
        if obsolete:
            check("WARN", f"obsolete claude-agents in {claude_dir / 'agents'}: "
                          f"{', '.join(obsolete)}; run {_graph_cmd('update --all')}")
        if claude_hooks is not None:
            check(*claude_hooks.status(settings))
            check(*claude_hooks.context_warn_status(settings))
            check(*claude_hooks.delegation_warn_status(settings))
            check(*claude_hooks.reinforce_check_status(settings))
            check(*claude_hooks.subagent_log_status(settings))
            check(*claude_hooks.permission_request_status(settings))
            check(*claude_hooks.orch_context_status(settings))
            check(*claude_hooks.git_guard_status(settings))
            check(*claude_hooks.read_guard_status(settings))
            check(*claude_hooks.budget_guard_status(settings))
            check(*claude_hooks.merge_permission_status(settings))
            if require_merge_deny:
                check(*claude_hooks.deny_permission_status(settings))
        if models is not None and data is not None:
            result = models.status(data, settings, claude_dir / "agents")
            if result is not None:
                check(*result)
    if memory_only:
        leftover_lines = _memory_leftovers(data, claude_hooks, sys.modules.get("codex_hooks"))
        if leftover_lines:
            check("INFO", "orchestration pieces from an earlier full install are still installed "
                          "(profile memory): the rules are inactive, but nothing removes these "
                          "files and hook entries, and the hooks may still run:\n      "
                          + "\n      ".join(leftover_lines)
                          + "\n      remove them by hand: see \"Switching to memory\" in "
                            "docs/commands.md and \"How to undo\" in docs/agent-setup.md")
    gone = claude_dirs.missing(data)
    if gone:
        graph_py = g.ENGINE / "tools" / "graph.py"
        check("INFO", f"registered Claude config dirs no longer exist (skipped): "
                      f"{', '.join(str(d) for d in gone)}; remove with `python \"{graph_py}\" "
                      "claude-dirs --remove <path>`")
    unconfirmed = claude_dirs.candidates(data)
    if unconfirmed:
        graph_py = g.ENGINE / "tools" / "graph.py"
        check("WARN", f"unconfirmed Claude config dirs: {', '.join(str(c) for c in unconfirmed)} "
                      f"(ask the user: `claude-dirs --ask`; `python \"{graph_py}\" claude-dirs "
                      "--add <path>` to include one)")

    try:
        note_ids = set(g.load_notes(data, g.Paths(g.ENGINE, data).defaults_dir)) if data else set()
        records, folders, unlinked = agent_memory_counts(g.claude_config_dir(), note_ids)
        check("INFO", f"agent memory: {records} records in {folders} project folders, "
                      f"{unlinked} without a link to a vault note")
    except Exception:  # an unreadable folder must not hide the other checks
        pass

    if memory_only:
        # the memory profile installs one Codex hook entry: the vault pointer
        codex_hooks = sys.modules.get("codex_hooks")
        if codex_hooks is not None and codex_hooks.codex_home().is_dir():
            hooks_result = codex_hooks.hooks_status(hook_list=codex_hooks.MEMORY_HOOK_LIST)
            check(*hooks_result)
            if hooks_result[0] == "OK":  # nothing to trust until the entry is installed
                check(*codex_hooks.trust_status(hook_list=codex_hooks.MEMORY_HOOK_LIST))
        if user_config is not None and data is not None:
            try:
                for result in user_config.pointer_statuses(g.Paths(g.ENGINE, data)):
                    check(*result)
            except Exception as exc:  # must not hide the other checks
                check("WARN", f"vault pointer check failed ({exc}); manual: fix the error, "
                              "then rerun doctor")
    if not memory_only:
        codex_hooks = sys.modules.get("codex_hooks")
        codex_home = codex_hooks.codex_home() if codex_hooks is not None else None
        if codex_home is not None and codex_home.is_dir():
            for result in codex_hooks.statuses():
                check(*result)
            check(*codex_hooks.trust_status())
            check(*codex_hooks.rules_status())

        if codex_hooks is not None:
            for result in codex_hooks.cli_statuses(found.get("codex")):
                check(*result)

        if codex_hooks is not None and found.get("codex"):
            try:
                retest = codex_hooks.deny_retest_status(found["codex"], data)
            except Exception:  # must not hide the other checks
                retest = None
            if retest:
                check(*retest)

        if sys.version_info < (3, 11):
            check("WARN", f"Python {sys.version.split()[0]}: Codex config.toml user-config items "
                          "need Python 3.11+ (tomllib); manual: install Python 3.11 or newer")

        if user_config is not None and data is not None:
            try:
                for result in user_config.statuses(g.Paths(g.ENGINE, data)):
                    check(*result)
            except Exception as exc:  # must not hide the other checks
                check("WARN", f"user-config check failed ({exc}); manual: fix the error, "
                              "then rerun doctor")

    if data is not None:
        for line in ([] if g.read_install_profile(data) == "memory" else _shadowed_defaults(data)):
            check("INFO", line)
        paths = g.Paths(g.ENGINE, data)
        for root in g.project_roots(paths):
            claude_md = root / "CLAUDE.md"
            if claude_md.exists() and _routes_to(claude_md, data):
                check("OK", f"routing present for {root}")
            else:
                setup_cmd = _graph_cmd(f'setup --data "{data}"')
                check("WARN", f"routing missing for {root}: run "
                              f"{setup_cmd} (writes {claude_md} if it doesn't "
                              "exist yet, or add the routing line to it by hand)")
        for line in _folder_scope_infos(paths):
            check("INFO", line)

    if g.autostart_enabled():
        found = "found" if _which("ollama") else "not found on PATH, so it cannot be started"
        check("INFO", f"Ollama autostart on (VAULT_OLLAMA_AUTOSTART=0 disables): `ollama` {found}; "
                      f"starts only for a local URL, waits up to {g.OLLAMA_START_TIMEOUT:g}s")
    else:
        check("INFO", "Ollama autostart off (VAULT_OLLAMA_AUTOSTART=0); start Ollama yourself")
    try:
        models = g.ollama_models()
    except (urllib.error.URLError, OSError, ValueError) as exc:
        check("WARN", f"Ollama unreachable at {g.OLLAMA_URL} ({exc}); keyword-only fallback; "
                          "manual: start Ollama (autostart only covers a local URL with ollama on PATH)")
    else:
        if g.has_embed_model(models):
            check("OK", f"Ollama reachable at {g.OLLAMA_URL}, {g.EMBED_MODEL} pulled")
        else:
            check("WARN", f"Ollama reachable at {g.OLLAMA_URL} but {g.EMBED_MODEL} is not pulled; "
                          f"keyword-only fallback; manual: {g.pull_hint()}")

    if data is not None:
        # Chunks Ollama refused even after splitting (see refresh_embeddings): the note
        # stays findable by keyword, but part of it has no vector.
        cached = g.load_state_json(g.Paths(g.ENGINE, data).embed_cache)
        cached_notes = cached.get("notes") if isinstance(cached, dict) else None
        for nid, entry in sorted((cached_notes or {}).items()):
            skipped = entry.get("skipped") if isinstance(entry, dict) else None
            if isinstance(skipped, list) and skipped:
                check("WARN", f"{nid}: {len(skipped)} chunk(s) could not be embedded, "
                              "the note is found by keyword; manual: edit the note's text "
                              "and run index, or leave it")

    discovery = sys.modules.get("discovery")
    if data is not None and discovery is not None:
        # Cache only: doctor should stay fast, `projects --refresh` rescans.
        try:
            missing = discovery.missing_projects(g.Paths(g.ENGINE, data))
        except Exception as exc:  # discovery problems must not hide the other checks
            check("WARN", f"project discovery failed ({exc})")
        else:
            if missing:
                check("WARN", f"projects without notes: {', '.join(missing)} (ask the user: "
                              f"`{_graph_cmd('projects --ask')}`; "
                              f"`{_graph_cmd('projects --skip <name>')}` to stop asking)")
            else:
                check("OK", "every discovered project has notes")

    if data is not None:
        for path, problem in state_file_problems(g.Paths(g.ENGINE, data)):
            check("WARN", f"state file {path} {problem}: {g.state_fix_hint(path)}")

    if data is not None:
        ok, summary = _lint_summary(data)
        check("OK" if ok else "FAIL", f"note lint: {summary}")

    schema = sys.modules.get("schema")
    if data is not None and schema is not None:
        schema_paths = g.Paths(g.ENGINE, data)
        data_schema = schema.read_schema(schema_paths)
        if data_schema == schema.SCHEMA_VERSION and not schema.has_schema_field(schema_paths):
            check("WARN", f"vault schema {data_schema} (implicit, not recorded in "
                          f"vault.config.json): run {_graph_cmd('migrate')}")
        elif data_schema == schema.SCHEMA_VERSION:
            check("OK", f"vault schema {data_schema}")
        elif data_schema > schema.SCHEMA_VERSION:
            check("FAIL", f"vault schema {data_schema} is newer than this engine "
                          f"({schema.SCHEMA_VERSION}): run {_graph_cmd('update --all')} on this computer")
        else:
            check("WARN", f"vault schema {data_schema} is older than this engine "
                          f"({schema.SCHEMA_VERSION}): run {_graph_cmd('migrate')}")
        shared_roots = schema.shared_project_roots(schema_paths)
        if shared_roots and all(Path(r).expanduser().is_dir() for r in shared_roots):
            check("WARN", "vault.config.json sets project_roots, a per-computer path, in the "
                          f"shared config: run {_graph_cmd('migrate')} (moves it to "
                          ".graph/machine.json)")
        elif shared_roots:
            check("WARN", "vault.config.json sets project_roots that do not exist on this "
                          "computer (ignored here): manual: run migrate on the computer they belong to")

    if data is not None:
        map_paths = g.Paths(g.ENGINE, data)
        for label, key, value in _map_entries(data):
            parsed = g.parse_map_value(value)
            where = "vault.config.json" if label == "shared" else ".graph/machine.json"
            unmap = _graph_cmd(f"machine --unmap {key}" + (" --shared" if label == "shared" else ""))
            if parsed is None:
                check("WARN", f"project_map entry {key} in {where} is malformed (ignored): "
                              f"fix it by hand or remove it with {unmap}")
                continue
            if isinstance(value, dict) and len([a for a in g._as_list(value.get("also"))]) > 1:
                check("WARN", f"project_map entry {key} in {where} lists more than one also "
                              f"(only the first is used): edit {where}")
            if not any(f.is_dir() for f in _map_folders(map_paths, key)):
                check("WARN", f"project_map entry {key} in {where}: folder not found on this "
                              f"computer: remove it with {unmap}")
            for name in (parsed[0], *parsed[1]):
                if not g.has_project_notes(map_paths, name):
                    check("WARN", f"project_map entry {key} in {where}: project {name} has no "
                                  f"notes under projects/{name}/: add them (see "
                                  f"{_graph_cmd('projects --ask')}) or remove the entry with {unmap}")

    if data is not None:
        ci_ref = ref
        if status == "dev":
            try:
                import update as update_mod
                ci_ref = update_mod.latest_reachable_tag(g.ENGINE)
            except Exception:
                ci_ref = None
        for ci_status, msg in _vault_ci_checks(data, status, ci_ref):
            check(ci_status, msg)
        for git_status, msg in _uncommitted_checks(data):
            check(git_status, msg)
        for branch_status, msg in _branch_checks(data):
            check(branch_status, msg)
        for ignore_status, msg in _gitignore_checks(data):
            check(ignore_status, msg)

    for status, msg in checks:
        print(f"{status:<4} {msg}")
    sys.exit(1 if any(status == "FAIL" for status, _ in checks) else 0)


# --- onboard -----------------------------------------------------------------------
# Fills profile/language.md and profile/working-style.md from a few questions, so
# people who never write YAML/Markdown still get a filled profile. Works both from
# a terminal (interactive prompts) and through an agent (--questions / --answers),
# since most users will go through the latter, conversationally.

ASK_BEFORE_OPTIONS = ["architecture", "new-dependencies", "deleting",
                      "paid-or-external-services", "pushing-or-publishing"]

# Module level so docs and tests can rely on the exact question set.
QUESTIONS: list[dict] = [
    {"id": "chat_language", "kind": "text", "default": "English",
     "question": "What language should the agent talk to you in?"},
    {"id": "notes_language", "kind": "text", "default": None, "default_note": "same as chat_language",
     "question": "What language should notes and docs be written in?"},
    {"id": "code_language", "kind": "text", "default": "English",
     "question": "What language should code, identifiers and commit messages use?"},
    {"id": "detail", "kind": "choice", "options": ["short", "balanced", "detailed"], "default": "balanced",
     "question": "How much detail do you want in answers?"},
    {"id": "explain_level", "kind": "choice",
     "options": ["beginner", "intermediate", "expert"], "default": "intermediate",
     "question": "How much should the agent explain technical terms?"},
    {"id": "ask_before", "kind": "multi", "options": list(ASK_BEFORE_OPTIONS), "default": list(ASK_BEFORE_OPTIONS),
     "question": "Before which kinds of actions should the agent ask first?"},
    {"id": "extra", "kind": "text", "default": "",
     "question": "Anything else the agent should know? (optional, max 5 lines)"},
]

_QUESTIONS_BY_ID = {q["id"]: q for q in QUESTIONS}


class AnswersError(Exception):
    """An answers JSON file failed validation."""


def _trim_single_line(value: str, max_len: int = 200) -> str:
    text = str(value).replace("\r\n", "\n")
    line = text.splitlines()[0] if text.splitlines() else ""
    return line.strip()[:max_len]


def _trim_multiline(value: str, max_lines: int = 5, max_len: int = 200) -> list[str]:
    text = str(value).replace("\r\n", "\n")
    lines = [l.strip()[:max_len] for l in text.splitlines() if l.strip()]
    return lines[:max_lines]


def _validate_choice(qid: str, value, options: list[str], default: str) -> str:
    if value is None or value == "":
        return default
    if not isinstance(value, str) or value not in options:
        raise AnswersError(f"invalid choice for {qid}: {value!r} (expected one of {', '.join(options)})")
    return value


def _validate_multi(qid: str, value, options: list[str], default: list[str]) -> list[str]:
    if value is None:
        return list(default)
    if isinstance(value, str):
        value = [v.strip() for v in value.split(",") if v.strip()]
    if not isinstance(value, list):
        raise AnswersError(f"invalid value for {qid}: expected a list")
    bad = [v for v in value if v not in options]
    if bad:
        raise AnswersError(f"invalid choice(s) for {qid}: {', '.join(bad)} (expected one of {', '.join(options)})")
    return list(value)


def resolve_answers(raw: dict) -> dict:
    """Validate a raw answers dict (from JSON or interactive prompts), fill in
    defaults for missing keys, and trim text. Raises AnswersError on bad choices."""
    raw = raw or {}
    out: dict = {}
    out["chat_language"] = _trim_single_line(raw.get("chat_language") or "English") or "English"
    out["notes_language"] = _trim_single_line(raw.get("notes_language") or out["chat_language"]) \
        or out["chat_language"]
    out["code_language"] = _trim_single_line(raw.get("code_language") or "English") or "English"
    out["detail"] = _validate_choice("detail", raw.get("detail"), _QUESTIONS_BY_ID["detail"]["options"],
                                      _QUESTIONS_BY_ID["detail"]["default"])
    out["explain_level"] = _validate_choice(
        "explain_level", raw.get("explain_level"), _QUESTIONS_BY_ID["explain_level"]["options"],
        _QUESTIONS_BY_ID["explain_level"]["default"])
    out["ask_before"] = _validate_multi("ask_before", raw.get("ask_before"), ASK_BEFORE_OPTIONS,
                                         ASK_BEFORE_OPTIONS)
    out["extra"] = _trim_multiline(raw.get("extra") or "")
    return out


def _scan_answers(answers: dict) -> list[str]:
    """Runs every answer text through the personal-data/secret guard. Callers must
    report only the returned kinds, never the offending value."""
    texts = [answers["chat_language"], answers["notes_language"], answers["code_language"]]
    texts += answers["extra"]
    findings: list[str] = []
    for text in texts:
        findings += g.scan_line(text)
    return findings


_DETAIL_TEXT = {
    "short": "Keep answers short.",
    "balanced": "Keep answers balanced: not too short, not too long.",
    "detailed": "Give detailed, thorough answers.",
}
_EXPLAIN_TEXT = {
    "beginner": "Explain technical terms simply; the user is a beginner.",
    "intermediate": "Explain unusual technical terms briefly; the user has intermediate experience.",
    "expert": "Skip basic explanations; the user is an expert.",
}


def _build_rules(answers: dict) -> tuple[list[str], list[str]]:
    """Turns validated answers into short bullet rules for each profile note.
    Returns (language_note_rules, working_style_rules)."""
    lang_rules = [
        f"Talk in {answers['chat_language']}.",
        f"Write notes and docs in {answers['notes_language']}.",
        f"Write code, identifiers and commit messages in {answers['code_language']}.",
    ]

    style_rules = [_DETAIL_TEXT[answers["detail"]], _EXPLAIN_TEXT[answers["explain_level"]]]
    if answers["ask_before"]:
        readable = ", ".join(a.replace("-", " ") for a in answers["ask_before"])
        style_rules.append(f"Ask before: {readable}.")
    style_rules += answers["extra"]
    return lang_rules, style_rules


def _note_text(title: str, keywords: list[str], rules: list[str]) -> str:
    kw = ", ".join(keywords)
    lines = ["---", "core: true", f"keywords: [{kw}]", "links: []", "weights: {}", "---", "", f"# {title}", ""]
    lines += [f"- {rule}" for rule in rules]
    return "\n".join(lines) + "\n"


def _write_profile_note(data: Path, rel: str, title: str, keywords: list[str], rules: list[str],
                         force: bool) -> str:
    path = data / "profile" / rel
    if path.exists() and SKELETON_MARKER not in _read_text(path) and not force:
        return "already filled, skipped"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_note_text(title, keywords, rules), encoding="utf-8", newline="\n")
    return "written"


def _run_onboard(data: Path, raw: dict, force: bool) -> None:
    try:
        answers = resolve_answers(raw)
    except AnswersError as exc:
        sys.exit(f"invalid answers: {exc}")

    findings = _scan_answers(answers)
    if findings:
        kinds = ", ".join(sorted(set(findings)))
        sys.exit(f"refused: an answer looks like personal data / a secret ({kinds}). "
                 f"Rephrase it (see {g.data_policy_hint()}) and try again.")

    lang_rules, style_rules = _build_rules(answers)
    status_lang = _write_profile_note(
        data, "language.md", "Language Preference",
        ["dil", "language", "türkçe", "ingilizce", "english"], lang_rules, force)
    status_style = _write_profile_note(
        data, "working-style.md", "Working Style",
        ["çalışma tarzı", "working style", "tercih", "preference", "iletişim", "communication"],
        style_rules, force)
    print(f"  profile/language.md: {status_lang}")
    print(f"  profile/working-style.md: {status_style}")
    if any(status != "written" for status in (status_lang, status_style)):
        print("  Filled notes were kept; rerun with --force to replace them with these answers.")
    written = [f"profile/{name}" for name, status in (("language.md", status_lang),
                                                      ("working-style.md", status_style))
               if status == "written"]
    if written:
        # Committed at once, so the next task's `git pull --rebase` has a clean tree.
        g.report_commit(data, written, g.commit_own_files(data, written, "chore: fill in profile"),
                        indent="  ")


def _default_for(qid: str, raw: dict) -> object:
    if qid == "notes_language":
        return raw.get("chat_language") or _QUESTIONS_BY_ID["chat_language"]["default"]
    return _QUESTIONS_BY_ID[qid]["default"]


def _ask_question(q: dict, default) -> object:
    if q["kind"] == "choice":
        prompt = f"{q['question']} ({'/'.join(q['options'])})"
        while True:
            raw = _ask(prompt, str(default), strict=True)
            if raw in q["options"]:
                return raw
            print(f"  invalid choice: {raw!r}; options: {', '.join(q['options'])}")
    if q["kind"] == "multi":
        prompt = f"{q['question']} ({', '.join(q['options'])}; comma-separated)"
        default_str = ",".join(default)
        while True:
            raw = _ask(prompt, default_str, strict=True)
            items = [x.strip() for x in raw.split(",") if x.strip()]
            bad = [i for i in items if i not in q["options"]]
            if not bad:
                return items
            print(f"  invalid option(s): {', '.join(bad)}; options: {', '.join(q['options'])}")
    return _ask(q["question"], str(default), strict=True)


ONBOARD_AGENT_HINT = ("Get the questions with `onboard --questions`, ask the user, then run "
                      "`onboard --answers <file>` with the answers as JSON.")


def _load_answers(path: Path) -> dict:
    """The answers JSON object. utf-8-sig: PowerShell 5.1's
    `Set-Content -Encoding UTF8` starts the file with a BOM."""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        sys.exit(f"onboard: cannot read the answers file {path}: {exc.strerror or exc}")
    except UnicodeDecodeError:
        sys.exit(f"onboard: the answers file {path} is not UTF-8 text; save it as UTF-8")
    try:
        raw = json.loads(text)
    except ValueError as exc:
        sys.exit(f"onboard: the answers file {path} is not valid JSON ({exc}); "
                 "see `onboard --questions` for the expected keys")
    if not isinstance(raw, dict):
        sys.exit(f"onboard: the answers file {path} must hold one JSON object "
                 '({"chat_language": "...", ...})')
    return raw


def cmd_onboard(args: argparse.Namespace) -> None:
    if args.questions:
        print(json.dumps(QUESTIONS, indent=2, ensure_ascii=False))
        return

    if not args.answers and not g.stdin_is_interactive():
        sys.exit("onboard: not an interactive terminal, nothing written. " + ONBOARD_AGENT_HINT)

    data = Path(args.data).expanduser().resolve() if args.data else g.resolve_data_dir()
    g._require_writable(g.Paths(g.ENGINE, data))

    if args.answers:
        _run_onboard(data, _load_answers(Path(args.answers)), args.force)
        return

    raw: dict = {}
    try:
        for q in QUESTIONS:
            raw[q["id"]] = _ask_question(q, _default_for(q["id"], raw))
    except EOFError:
        # Input ended (e.g. stdin is NUL): stop before writing anything, so the
        # skeleton stays and a later `--answers` run still fills the profile.
        print()
        sys.exit("onboard: input ended before every question was answered; nothing written. "
                 + ONBOARD_AGENT_HINT)
    _run_onboard(data, raw, args.force)


# --- registration ------------------------------------------------------------------

def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("init", help="create a new data repo from templates")
    p.add_argument("dir")
    p.add_argument("--feedback", choices=FEEDBACK_LEVELS)
    p.add_argument("--feedback-mode", choices=FEEDBACK_MODES)
    p.add_argument("--project-root", action="append", help="repeatable")
    p.add_argument("--yes", action="store_true", help="never prompt, use defaults")
    p.add_argument("--profile", choices=g.INSTALL_PROFILES,
                   help="memory: graph, context, reinforce and notes only (no worker agents, "
                        "delegation rules or style hooks); full: everything. Default for a new "
                        "data folder: memory. An existing vault keeps its profile")
    p.add_argument("--demo", action="store_true",
                   help="also copy the engine's examples/demo-vault/ notes into the data repo")
    p.add_argument("--force", action="store_true",
                   help="write into a git repo that already has commits and is not a data repo")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("setup", help="wire env vars, agents and routing to this engine")
    p.add_argument("--data", help="data dir (default: resolve_data_dir())")
    p.add_argument("--user-level", action="store_true", help="also wire ~/.claude (or $CLAUDE_CONFIG_DIR); Codex needs nothing here")
    p.add_argument("--no-env", action="store_true")
    p.add_argument("--no-agents", action="store_true")
    p.add_argument("--no-routing", action="store_true")
    p.add_argument("--no-machine", action="store_true", help="don't name this computer")
    p.add_argument("--no-projects", action="store_true", help="skip the project discovery check")
    p.add_argument("--yes", action="store_true", help="never prompt, use defaults")
    p.set_defaults(func=cmd_setup)

    p = sub.add_parser("machine", help="show or set this computer's own settings "
                                       "(.graph/machine.json only)")
    p.add_argument("--data", help="data dir (default: resolve_data_dir())")
    p.add_argument("--project-root", action="append",
                   help="this computer's project folder (repeatable, replaces the saved list)")
    p.add_argument("--name", help="this computer's name for .graph/learned/<name>.json")
    p.add_argument("--engine-developer", choices=("on", "off"),
                   help="mark this computer as the engine developer's (doctor then accepts the "
                        "dev channel instead of warning about it)")
    p.add_argument("--map", action="append", metavar="FOLDER=PROJECT",
                   help="map a folder to a project (repeatable); saved relative to the "
                        "project root it is under, else as an absolute path")
    p.add_argument("--unmap", action="append", metavar="FOLDER",
                   help="remove the map entry for a folder (repeatable)")
    p.add_argument("--also", metavar="PROJECT",
                   help="with --map: a second project whose entry notes the folder also loads")
    p.add_argument("--shared", action="store_true",
                   help="with --map/--unmap: use the shared vault.config.json instead of "
                        "this computer's machine.json")
    p.set_defaults(func=cmd_machine)

    p = sub.add_parser("doctor", help="check the onboarding setup, one line per check")
    p.add_argument("--data", help="data dir (default: resolve_data_dir())")
    p.add_argument("--live", action="store_true",
                   help="instead of the setup checks, run a marked probe task through context / "
                        "show --body / reinforce / stats --retrieval and check the SubagentStop "
                        "log record (Claude only)")
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("onboard", help="fill in profile/ from a few questions")
    p.add_argument("--questions", action="store_true", help="print the questions as JSON")
    p.add_argument("--answers", help="JSON file with answers")
    p.add_argument("--data", help="data dir (default: resolve_data_dir())")
    p.add_argument("--force", action="store_true", help="overwrite even if already filled")
    p.set_defaults(func=cmd_onboard)
