"""`codex-worker`: run one task through Codex (`codex exec`) inside an assigned git worktree.

Run directly by the orchestrator (codex-worker skill). Builds a prompt (fixed worker rules + the task body +
extra instructions), runs `codex exec -s workspace-write --json` with the prompt on
stdin, then reports from git and from the JSONL events (not from Codex's own claims):
changed files, token usage, acceptance result. Pure stdlib; never uses
`danger-full-access`."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

import graph as g
import viewer_input

PROFILES = ("worker-low", "worker-medium")
DEFAULT_PROFILE = "worker-medium"
PROFILE_DIR = Path(__file__).resolve().parent / "codex-agents"
DEFAULT_TIMEOUT = 1800
DEFAULT_BASE = "origin/main"
CONFIG_TRIMS = ("ignore-user-config", "blank-instructions", "none")
# ~/.codex/config.toml injects the vault AGENTS.md through developer_instructions on every
# run. Every run passes the profile's own developer_instructions, which replaces the
# injected text. `ignore-user-config` additionally drops the user config: cheapest, but it
# also drops the `[windows] sandbox` setting and leaves the workspace-write sandbox unable
# to write on Windows. `blank-instructions` (the default) and `none` add no trim flag now
# that the profile text is always passed; both names are kept for compatibility (measured
# numbers in docs/agent-setup.md).
DEFAULT_CONFIG_TRIM = "blank-instructions"
SECTIONS = ("Changed files", "Decisions", "Evidence", "Blockers")

RULES = """\
You are a worker running one task inside a git worktree. Rules:
- Work only inside {worktree}. Never write outside it.
- The branch is {branch}. Do not create or switch branches. {commit_rule}
- Never push, merge, rebase or delete branches.
- Run the acceptance command before finishing and quote its exit code and summary line.{acceptance}
- End your final message with exactly this block (one section each, dash bullets):
STATUS: SUCCESS|PARTIAL|FAILED
Changed files:
Decisions:
Evidence:
Blockers:
"""


class WorkerError(Exception):
    """Argument / worktree problem (exit code 2)."""


def _git(wt: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(wt), *args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace")


def _real(path: str) -> str:
    return os.path.normcase(os.path.realpath(path))


def check_worktree(wt: Path, allow_main: bool) -> str:
    """Return the current branch; raise WorkerError unless `wt` is a linked worktree on a non-main branch."""
    if not wt.is_dir():
        raise WorkerError(f"worktree not found: {wt}")
    if _git(wt, "rev-parse", "--show-toplevel").returncode != 0:
        raise WorkerError(f"not a git repository: {wt}")
    git_dir = _git(wt, "rev-parse", "--absolute-git-dir").stdout.strip()
    common = _git(wt, "rev-parse", "--path-format=absolute", "--git-common-dir").stdout.strip()
    linked = (wt / ".git").is_file() or (bool(common) and _real(git_dir) != _real(common))
    if not linked:
        raise WorkerError(f"{wt} is a main checkout, not a linked git worktree (refusing)")
    branch = _git(wt, "branch", "--show-current").stdout.strip()
    if not branch:
        raise WorkerError("detached HEAD in the worktree")
    if branch in ("main", "master") and not allow_main:
        raise WorkerError(f"worktree is on {branch}; pass --allow-main to override")
    return branch


def _read(path: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise WorkerError(f"cannot read {path}: {exc}")


def load_task(ref: str) -> tuple[str, str]:
    """(task id, task body) from a task file path or a vault note id."""
    path = Path(ref)
    if path.is_file():
        _, body = g.parse_frontmatter(_read(ref))
        return path.stem, body
    try:
        graph = g.Graph()
    except SystemExit as exc:
        raise WorkerError(f"cannot open the vault graph: {exc}")
    nid, error = graph.resolve(ref)
    if error:
        raise WorkerError(graph.not_found(ref, error))
    return nid, graph.notes[nid].body


NO_COMMIT = "Do not commit; leave your changes in the working tree, the orchestrator's wrapper commits them."
WRAPPER_COMMITS = "Do not commit; the wrapper commits your changes after the run."


def _parse_profile(text: str) -> dict:
    try:
        import tomllib
    except ImportError:  # Python 3.10: minimal parser for the keys the profiles use
        tomllib = None
    if tomllib:
        try:
            return tomllib.loads(text)
        except tomllib.TOMLDecodeError as exc:
            raise ValueError(str(exc))
    out: dict = {}
    for m in re.finditer(r'^(model|model_reasoning_effort)\s*=\s*"([^"\n]*)"\s*$', text, re.M):
        out[m.group(1)] = m.group(2)
    m = re.search(r'^developer_instructions\s*=\s*"""(.*?)"""', text, re.M | re.S)
    if m:
        body = m.group(1)
        out["developer_instructions"] = body[1:] if body.startswith("\n") else body
    return out


def load_profile(name: str) -> dict:
    """model, effort and developer_instructions from tools/codex-agents/<name>.toml."""
    path = PROFILE_DIR / f"{name}.toml"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise WorkerError(f"cannot read profile {name}: {exc}")
    try:
        data = _parse_profile(text)
    except ValueError as exc:
        raise WorkerError(f"invalid profile {name}: {exc}")
    return {"name": name, "model": data.get("model"), "effort": data.get("model_reasoning_effort"),
            "instructions": data.get("developer_instructions", "")}


def build_prompt(worktree: str, branch: str, body: str, acceptance: str | None,
                 instructions: str = "", commit: bool = False) -> str:
    acc = f"\n  Acceptance command: {acceptance}" if acceptance and acceptance != "human" else ""
    parts = [RULES.format(worktree=worktree, branch=branch, acceptance=acc,
                                commit_rule=WRAPPER_COMMITS if commit else NO_COMMIT).rstrip()]
    files = g.task_files_section(body)
    if files:
        parts.append("## Files to work on\n\n" + files.strip())
    parts.append("## Task\n\n" + body.strip())
    if instructions.strip():
        parts.append("## Extra instructions\n\n" + instructions.strip())
    return "\n\n".join(parts) + "\n"


def trim_flags(trim: str) -> list[str]:
    return ["--ignore-user-config"] if trim == "ignore-user-config" else []


SHIM_HINT = "pass a direct executable with --codex or VAULT_CODEX_BIN"
_SHIM_JS_RE = re.compile(r'"%dp0%[\\/]+([^"%\r\n]+?\.m?c?js)"', re.I)


def is_cmd_shim(path: str) -> bool:
    return path.lower().endswith((".cmd", ".bat"))


def resolve_shim(shim: str, which=None) -> list[str]:
    """[node, <entry .js>] that an npm `.cmd` shim runs. Raises WorkerError when it cannot be
    resolved. Pure apart from reading the shim text and checking files next to it."""
    path = Path(shim)
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise WorkerError(f"cannot read the Codex shim {shim}: {exc}; {SHIM_HINT}")
    base = path.parent
    entry = None
    m = _SHIM_JS_RE.search(text)
    if m:
        entry = base / m.group(1).replace("\\", "/")
    if entry is None or not entry.is_file():
        fallback = base / "node_modules" / "@openai" / "codex" / "bin" / "codex.js"
        entry = fallback if fallback.is_file() else None
    if entry is None:
        raise WorkerError(f"cannot find the JavaScript entry of the Codex shim {shim}; {SHIM_HINT}")
    local_node = base / "node.exe"
    node = str(local_node) if local_node.is_file() else (which or shutil.which)("node")
    if not node:
        raise WorkerError(f"cannot find node for the Codex shim {shim}; {SHIM_HINT}")
    return [node, str(entry)]


def codex_exe(codex: str) -> list[str]:
    """The command prefix that runs `codex` (a .py file runs with the current Python; an npm
    `.cmd` shim on Windows is resolved to node + its entry script)."""
    if codex.lower().endswith(".py"):
        return [sys.executable, codex]
    found = shutil.which(codex) or codex
    # cmd.exe would run a .cmd shim and treat > & | % in the arguments as shell syntax
    return resolve_shim(found) if os.name == "nt" and is_cmd_shim(found) else [found]


def codex_argv(codex: str, worktree: str, last: str, trim: str, model: str, effort: str,
               instructions: str = "") -> list[str]:
    exe = codex_exe(codex)
    return [*exe, "exec", "-C", worktree, "-s", "workspace-write", "--json", "-o", last,
            *trim_flags(trim), "-c", "developer_instructions=" + json.dumps(instructions),
            "-m", model, "-c", f'model_reasoning_effort="{effort}"', "-"]


def parse_events(text: str) -> dict:
    """thread id, turn count and summed token usage from codex JSONL events."""
    out = {"thread_id": None, "turns": 0, "input": 0, "cached": 0, "output": 0, "reasoning": 0}
    for line in text.splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if not isinstance(ev, dict):
            continue
        if ev.get("type") == "thread.started" and out["thread_id"] is None:
            out["thread_id"] = ev.get("thread_id")
        elif ev.get("type") == "turn.completed":
            out["turns"] += 1
            usage = ev.get("usage") or {}
            for key, field in (("input", "input_tokens"), ("cached", "cached_input_tokens"),
                               ("output", "output_tokens"), ("reasoning", "reasoning_output_tokens")):
                val = usage.get(field)
                if isinstance(val, int):
                    out[key] += val
    return out


def parse_status(text: str) -> tuple[str | None, dict[str, list[str]]]:
    """The last STATUS block of Codex's final message: (status or None, sections)."""
    matches = list(re.finditer(r"^\W*STATUS:\s*(SUCCESS|PARTIAL|FAILED)\b", text, re.M | re.I))
    sections: dict[str, list[str]] = {s: [] for s in SECTIONS}
    if not matches:
        return None, sections
    m = matches[-1]
    current = None
    for line in text[m.end():].splitlines():
        head = re.match(r"^\W*(Changed files|Decisions|Evidence|Blockers)\s*:\s*(.*)$", line, re.I)
        if head:
            current = next(s for s in SECTIONS if s.lower() == head.group(1).lower())
            rest = head.group(2).strip()
            if rest:
                sections[current].append(rest.lstrip("-* ").strip())
        elif current and line.strip():
            sections[current].append(line.strip().lstrip("-* ").strip())
    return m.group(1).upper(), sections


def run_acceptance(command: str | None, wt: Path) -> dict:
    if not command or command == "human":
        return {"command": command, "ran": False, "exit": None, "summary": "none (human or no command)"}
    proc = subprocess.run(command, shell=True, cwd=str(wt), capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    lines = [ln.strip() for ln in (proc.stdout + "\n" + proc.stderr).splitlines() if ln.strip()]
    return {"command": command, "ran": True, "exit": proc.returncode, "summary": lines[-1] if lines else ""}


def git_info(wt: Path, base: str) -> dict:
    def lines(cp):
        return [ln for ln in cp.stdout.splitlines() if ln.strip()]
    return {"status": lines(_git(wt, "status", "--short")),
            "log": lines(_git(wt, "log", "--oneline", f"{base}..HEAD")),
            "diff_stat": lines(_git(wt, "diff", "--stat", f"{base}...HEAD")),
            "files": lines(_git(wt, "diff", "--name-only", f"{base}...HEAD"))}


def wip_commit(wt: Path, message: str) -> str:
    """Commit everything in the worktree; returns a short hash, 'none (clean)' or 'failed: <reason>'."""
    if not _git(wt, "status", "--porcelain").stdout.strip():
        return "none (clean)"
    add = _git(wt, "add", "-A")
    if add.returncode == 0:
        com = _git(wt, "commit", "-q", "-m", message)
        if com.returncode == 0:
            return _git(wt, "rev-parse", "--short", "HEAD").stdout.strip() or "unknown"
        add = com
    err = (add.stderr or add.stdout).strip().splitlines()
    return "failed: " + (err[0] if err else f"git exit {add.returncode}")


def _kill(proc: subprocess.Popen) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
    proc.kill()


CODEX_DEPTH_ENV = "VAULT_CODEX_DEPTH"


def child_env() -> dict:
    """Environment for the Codex child: a copy of ours with the wrapper depth counter
    raised by one (missing or invalid parent value counts as 0). Hooks read it to tell
    a wrapped worker from a directly opened Codex session."""
    env = dict(os.environ)
    try:
        depth = int(env.get(CODEX_DEPTH_ENV, "0"))
    except ValueError:
        depth = 0
    env[CODEX_DEPTH_ENV] = str(depth + 1)
    return env


def run_codex(argv: list[str], prompt: str, out: Path, timeout: int) -> tuple[int | None, bool]:
    """Run codex; returns (exit code, timed_out). Raises FileNotFoundError if codex is missing."""
    with open(out / "events.jsonl", "wb") as so, open(out / "stderr.txt", "wb") as se:
        proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=so, stderr=se, env=child_env())
        try:
            proc.communicate(prompt.encode("utf-8"), timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill(proc)
            proc.communicate()
            return None, True
    return proc.returncode, False


def render(r: dict) -> str:
    acc, m, sec = r["acceptance"], r["metrics"], r["codex"]

    def bullets(items):
        return "\n".join(f"- {i}" for i in items) if items else "- none"
    changed = r["git"]["files"] or r["git"]["status"]
    acc_line = (f"- `{acc['command']}`: exit {acc['exit']}, {acc['summary']}" if acc["ran"]
                else f"- {acc['summary']}")
    return "\n".join([
        f"# Codex worker report: {r['task']}", "", f"Status: {r['status']}",
        f"Profile: {r['profile']} ({r['model']}, {r['effort']})", "",
        "## Changed files (from git)", bullets(changed), "",
        "Commits:", bullets(r["git"]["log"]), "",
        "## Codex decisions", bullets(sec["Decisions"]), "",
        "## Codex evidence", bullets(sec["Evidence"]), "",
        "## Codex blockers", bullets(r["blockers"]), "",
        "## Acceptance", acc_line, "",
        *([f"WIP commit: {r['wip_commit']}", ""] if r.get("wip_commit") else []),
        "## Metrics",
        f"- duration: {m['duration_s']} s, turns: {m['turns']}",
        (f"- tokens: UNKNOWN (events stream empty or without turn.completed)" if m.get("events_missing")
         else f"- tokens: in {m['input']}, cached {m['cached']}, out {m['output']}, reasoning {m['reasoning']}"),
        "", f"Codex thread id: {r['thread_id']}", f"Out dir: {r['out']}", ""])


def _append_usage(paths, event: dict) -> None:
    paths.usage_log.parent.mkdir(exist_ok=True)
    with paths.usage_log.open("a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(event, ensure_ascii=False) + "\n")


def log_codex_exec(wt: Path, events: dict, codex_rc, profile: str | None = None,
                   task: str | None = None, duration_s: float | None = None,
                   thread_id: str | None = None) -> None:
    """Append one `codex_exec` event to the vault's usage.log so Codex token totals
    survive the handback (the relay's own transcript has no Codex usage).

    Written directly, not via g.log_usage, so agent is "claude" (the caller) and
    session is omitted unless the environment names one. exit_code is the codex
    process's own return code; None when the run timed out (the wrapper killed it).
    Does nothing if the vault data dir is unknown or missing. Fails open: any error,
    including SystemExit from the data-dir lookup, is swallowed.

    task, duration_s and thread_id are optional measurement fields, written only when given."""
    try:
        paths = g.default_paths()
        if not paths.data.is_dir():
            return
        event = {"ts": datetime.now().isoformat(timespec="seconds"), "event": "codex_exec",
                 "agent": "claude", "agent_type": "codex-worker"}
        agent, session = g.detect_agent()
        if agent != "unknown" and session:
            event["session"] = session
        missing = events["turns"] == 0  # no turn.completed: zeros would be indistinguishable from real
        tok = (lambda v: None if missing else v)
        event.update({"machine": g.machine_name(paths), "cwd": str(wt),
                      "input_tokens": tok(events["input"]), "cached_input_tokens": tok(events["cached"]),
                      "output_tokens": tok(events["output"]),
                      "reasoning_output_tokens": tok(events["reasoning"]),
                      "turns": events["turns"], "exit_code": codex_rc, "profile": profile})
        if missing:
            event["events_missing"] = True
        for key, val in (("task", task), ("duration_s", duration_s), ("thread_id", thread_id)):
            if val is not None:
                event[key] = val
        _append_usage(paths, event)
    except (Exception, SystemExit):
        pass


def log_codex_acceptance(wt: Path, task: str | None, thread_id: str | None, acceptance: dict,
                         status: str | None = None) -> None:
    """Append a `codex_acceptance` event (its own event name, so codex_exec readers do not
    double count). Same identity fields as the codex_exec record; fails open."""
    try:
        paths = g.default_paths()
        if not paths.data.is_dir():
            return
        event = {"ts": datetime.now().isoformat(timespec="seconds"), "event": "codex_acceptance",
                 "agent": "claude", "agent_type": "codex-worker"}
        agent, session = g.detect_agent()
        if agent != "unknown" and session:
            event["session"] = session
        event.update({"machine": g.machine_name(paths), "task": task, "thread_id": thread_id,
                      "ran": bool(acceptance.get("ran")), "exit_code": acceptance.get("exit"),
                      "status": status})
        if acceptance.get("command"):
            event["command"] = acceptance["command"]
        _append_usage(paths, event)
    except (Exception, SystemExit):
        pass


def _pointer_hook_warning() -> str | None:
    """Why Codex would start without the vault pointer (hook not approved); never blocks."""
    try:
        import codex_hooks
        return codex_hooks.pointer_hook_warning()
    except Exception:
        return None


def _run(args) -> dict | None:
    if bool(args.task) == bool(args.prompt_file):
        raise WorkerError("give exactly one of --task or --prompt-file")
    wt = Path(args.worktree).expanduser().resolve()
    branch = check_worktree(wt, args.allow_main)
    if args.task:
        task_id, body = load_task(args.task)
        if g.task_acceptance_multiline(body) and not args.acceptance:
            raise WorkerError(f"task {task_id}: acceptance block has more than one line; "
                              f"{g.MULTILINE_ACCEPTANCE_HINT}")
        acceptance = g.task_acceptance_command(body)
    else:
        task_id, body, acceptance = Path(args.prompt_file).stem, _read(args.prompt_file), None
    if args.acceptance:
        acceptance = args.acceptance
    extra = _read(args.instructions) if args.instructions else ""
    prof = load_profile(args.profile)
    model = args.model or prof["model"]
    effort = args.effort or prof["effort"]
    if not model or not effort:
        raise WorkerError(f"profile {args.profile} has no model / model_reasoning_effort; pass --model / --effort")
    prompt = build_prompt(str(wt), branch, body, acceptance, extra, bool(args.commit))
    out = Path(args.out) if args.out else (Path(tempfile.gettempdir()) / "vault-codex-worker" /
                                           f"{task_id}-{datetime.now():%Y%m%d-%H%M%S}")
    last = out / "last.md"
    argv = codex_argv(args.codex, str(wt), str(last), args.config_trim, model, effort,
                      prof["instructions"])
    if args.dry_run:
        print(f"Profile: {prof['name']}\nModel: {model}\nEffort: {effort}")
        print("Developer instructions:\n" + prof["instructions"] + "\n")
        print("Command:\n" + " ".join(f'"{a}"' if " " in a else a for a in argv) + " < prompt.md\n")
        print("Prompt:\n" + prompt)
        return None
    unapproved = _pointer_hook_warning()
    if unapproved:
        print(f"codex-worker: WARNING: {unapproved}", file=sys.stderr)
    out.mkdir(parents=True, exist_ok=True)
    (out / "prompt.md").write_text(prompt, encoding="utf-8", newline="\n")
    start = time.time()
    blockers: list[str] = []
    exit_code = 0
    try:
        rc, timed_out = run_codex(argv, prompt, out, args.timeout)
    except FileNotFoundError:
        print(f"codex-worker: codex executable not found: {args.codex}", file=sys.stderr)
        sys.exit(3)
    duration = round(time.time() - start, 1)
    events = parse_events((out / "events.jsonl").read_text(encoding="utf-8", errors="replace"))
    # Early record, before the (untimed) acceptance command can hang or fail.
    log_codex_exec(wt, events, None if timed_out else rc, args.profile, task=task_id,
                   duration_s=duration, thread_id=events["thread_id"])
    events_missing = events["turns"] == 0
    if events_missing:
        warn = (f"no turn.completed in {out / 'events.jsonl'}: token usage unknown (not zero); "
                "Codex may have redirected its JSONL stdout elsewhere")
        print(f"codex-worker: WARNING: {warn}", file=sys.stderr)
        blockers.append(warn)
    final = last.read_text(encoding="utf-8", errors="replace") if last.is_file() else ""
    status, sections = parse_status(final)
    if timed_out:
        status, exit_code = "FAILED", 3
        blockers.append("timeout")
    elif status is None:
        status = "PARTIAL"
        blockers.append("no STATUS block")
    if rc not in (0, None):
        blockers.append(f"codex exited with code {rc}")
    blockers.extend(b for b in sections["Blockers"] if b.lower() != "none")
    wip = None
    if args.commit:
        wip = wip_commit(wt, args.commit_message or f"wip(codex): {task_id if args.task else 'prompt'}")
        if wip.startswith("failed"):
            blockers.append(f"WIP commit {wip}")
    git = git_info(wt, args.base)  # after the commit, so changed files / log include it
    accept = run_acceptance(acceptance, wt)
    log_codex_acceptance(wt, task_id, events["thread_id"], accept, status)
    report = {"task": task_id, "status": status, "exit": exit_code, "worktree": str(wt),
              "branch": branch, "git": git, "codex": sections,
              "blockers": blockers, "wip_commit": wip, "acceptance": accept,
              "thread_id": events["thread_id"],
              "metrics": {"duration_s": duration, "turns": events["turns"], "input": events["input"],
                          "cached": events["cached"], "output": events["output"],
                          "reasoning": events["reasoning"],
                          "events_missing": events_missing},
              "profile": args.profile, "model": model, "effort": effort,
              "config_trim": args.config_trim, "out": str(out)}
    (out / "report.md").write_text(render(report), encoding="utf-8", newline="\n")
    return report


def cmd_codex_worker(args) -> None:
    if not args.dry_run:
        try:
            data = g.resolve_data_dir()
        except SystemExit:
            data = None  # no data dir resolves: nothing to read, full as before
        g.refuse_on_memory_profile(data, "codex-worker", getattr(args, "force", False))
    try:
        report = _run(args)
    except WorkerError as exc:
        print(f"codex-worker: {exc}", file=sys.stderr)
        sys.exit(2)
    if report is None:
        return
    print(json.dumps(report, indent=2) if args.json else render(report))
    sys.exit(report["exit"])


# ---------------------------------------------------------------------------------------------
# Blind viewer: `codex_worker.py viewer --clip X` (no task file, worktree, commit or diff)
# ---------------------------------------------------------------------------------------------
VIEWER_PROFILE = "worker-viewer"
MIN_VIEWER_VERSION = (0, 177, 0)  # 0.167.0 rejected the model and dropped the audio
VIEWER_TIMEOUT = 900
VIEWER_OUT_NAME = "viewer_out.txt"
VIEWER_HEADINGS = ("1. What happened", "2. What I felt", "3. What I expected next", "4. Distraction")
# Measured with codex-cli 0.177.3 (docs/agent-setup.md): these keep auth and the video tool (an
# app connector, so `apps` stays on) but drop user hooks, ~/.codex/config.toml, execpolicy rules,
# session files and the shell / goal / image / plugin / memory tools. `exec` (code mode),
# apply_patch, web and the sub-agent tools are NOT removed by any flag found; the profile's rules
# and the read-only sandbox are the remaining guard.
VIEWER_ISOLATION = ("--ignore-user-config", "--ignore-rules", "--ephemeral")
VIEWER_DISABLED_FEATURES = ("hooks", "shell_tool", "unified_exec", "multi_agent", "goals",
                            "image_generation", "plugins", "memories", "tool_suggest", "sleep_tool")


def parse_codex_version(text: str) -> tuple[int, int, int] | None:
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", text or "")
    return (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None


def viewer_version_error(version_text: str) -> str | None:
    """None when the version is new enough for the viewer, else the reason."""
    ver = parse_codex_version(version_text)
    need = ".".join(map(str, MIN_VIEWER_VERSION))
    if ver is None:
        return f"cannot read the codex version from {version_text.strip()!r}; the viewer needs codex-cli >= {need}"
    if ver < MIN_VIEWER_VERSION:
        return (f"codex-cli {'.'.join(map(str, ver))} is too old: the viewer needs >= {need} "
                "(older versions reject the model and drop the audio)")
    return None


def build_viewer_argv(exe: list[str], clip_dir: str, out_file: str, prompt: str, clip: str,
                      model: str, effort: str, instructions: str = "") -> list[str]:
    """The full `codex exec` command of the viewer (pure). The prompt MUST precede `-i`: `-i`
    takes several values and would swallow a later positional prompt. Nothing in it depends on
    anything but the arguments, so two runs for the same clip are byte-identical."""
    return [*exe, "exec", "--cd", clip_dir, "--skip-git-repo-check", "--sandbox", "read-only",
            *VIEWER_ISOLATION,
            *[a for f in VIEWER_DISABLED_FEATURES for a in ("--disable", f)],
            "-m", model, "-c", f"model_reasoning_effort={effort}",
            "-c", "developer_instructions=" + json.dumps(instructions),
            "--json", "-o", out_file, prompt, "-i", clip]


AUDIO_LINE_RE = re.compile(r"^Audio: (evaluated|not evaluated \u2014 \S.*)$")


def check_viewer_output(text: str) -> list[str]:
    """Problems with a viewer answer (pure); empty when valid: the first line is not PASS/FAIL,
    the four headings each appear exactly once, in order, each with non-empty content, and the
    last non-empty line is exactly `Audio: evaluated` or `Audio: not evaluated \u2014 <reason>`."""
    def plain(line: str) -> str:
        return line.strip().lstrip("#*_`> ").strip()
    lines = [ln for ln in (text or "").splitlines() if ln.strip()]
    if not lines:
        return ["empty answer"]
    problems = []
    if re.match(r"^\W*(PASS|FAIL)\b", lines[0], re.I):
        problems.append("the first line is a PASS/FAIL verdict")
    plains = [plain(ln) for ln in lines]
    last = plains[-1].rstrip("*_` ").strip()
    if not AUDIO_LINE_RE.match(last):
        problems.append("the last line must be 'Audio: evaluated' or "
                        "'Audio: not evaluated \u2014 <reason>'")
    if sum(p.startswith("Audio:") for p in plains) != 1:
        problems.append("exactly one 'Audio:' line is required")
    body = [p for p in plains if not p.startswith("Audio:")]
    positions = []
    for heading in VIEWER_HEADINGS:
        found = [k for k, p in enumerate(body) if p.startswith(heading)]
        if not found:
            problems.append(f"missing heading: {heading}")
        elif len(found) > 1:
            problems.append(f"heading appears more than once: {heading}")
        positions.append(found[0] if found else None)
    present = [k for k in positions if k is not None]
    if present != sorted(present):
        problems.append("the headings are not in order")
    elif len(present) == len(VIEWER_HEADINGS):
        for n, heading in enumerate(VIEWER_HEADINGS):
            end = positions[n + 1] if n + 1 < len(positions) else len(body)
            content = " ".join([body[positions[n]][len(heading):], *body[positions[n] + 1:end]])
            if not re.search(r"\w", content):  # empty, or only separators such as `---`
                problems.append(f"empty section: {heading}")
    return problems


def codex_version_text(exe: list[str]) -> str:
    cp = subprocess.run([*exe, "--version"], capture_output=True, text=True, encoding="utf-8",
                        errors="replace", stdin=subprocess.DEVNULL, timeout=60)
    return (cp.stdout + cp.stderr).strip()


def exec_viewer(argv: list[str], timeout: int) -> tuple[int | None, str, str, bool]:
    """Run codex with stdin closed; (exit code, stdout, stderr, timed_out)."""
    proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, env=child_env())
    try:
        so, se = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill(proc)
        so, se = proc.communicate()
        return None, so.decode("utf-8", "replace"), se.decode("utf-8", "replace"), True
    return proc.returncode, so.decode("utf-8", "replace"), se.decode("utf-8", "replace"), False


clip_lock = viewer_input.clip_lock  # one lock for every writer of clip_<digest>


def run_viewer(args) -> int:
    """Blind-viewer flow. Returns the exit code: 0 ok, 2 bad input, 3 codex/version failure,
    4 invalid viewer output. Never retries and never switches model."""
    prof = load_profile(args.profile)
    if not prof["model"] or not prof["effort"]:
        raise WorkerError(f"profile {args.profile} has no model / model_reasoning_effort")
    exe = codex_exe(args.codex)
    try:
        vtext = codex_version_text(exe)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"viewer: cannot run {args.codex} --version: {exc}", file=sys.stderr)
        return 3
    err = viewer_version_error(vtext)
    if err:
        print(f"viewer: {err}", file=sys.stderr)
        return 3
    try:
        digest = viewer_input.clip_digest(Path(args.clip))
    except (ValueError, OSError) as exc:
        print(f"viewer: {exc}", file=sys.stderr)
        return 2
    try:  # refuse before anything is created: no out_root, no lock file for a bad run
        viewer_input.check_target(Path(args.clip), Path(args.out_root), args.forbid, "video")
    except (ValueError, OSError) as exc:
        print(f"viewer: {exc}", file=sys.stderr)
        return 2
    with clip_lock(Path(args.out_root).resolve(), digest) as state:
        rc = _run_viewer_locked(args, viewer_input, prof, exe, digest)
        state["refused"] = rc == 2
        return rc


def _run_viewer_locked(args, viewer_input, prof, exe, digest) -> int:
    """From input preparation to the validated reply, under the per-clip lock."""
    try:
        prep = viewer_input.prepare(Path(args.clip), Path(args.out_root), args.brief, args.lang,
                                    args.forbid, mode="video", locked_digest=digest)
    except (ValueError, OSError) as exc:
        print(f"viewer: {exc}", file=sys.stderr)
        return 2
    out_file = prep["dir"] / VIEWER_OUT_NAME
    argv = build_viewer_argv(exe, str(prep["dir"]), str(out_file), prep["prompt"], str(prep["clip"]),
                             prof["model"], prof["effort"], prof["instructions"])
    if args.dry_run:  # runs nothing and leaves an existing report alone
        print(" ".join(f'"{a}"' if " " in a or "\n" in a else a for a in argv))
        return 0
    if out_file.exists():
        out_file.unlink()
    start = time.time()
    rc, stdout, stderr, timed_out = exec_viewer(argv, args.timeout)
    events = parse_events(stdout)
    log_codex_exec(prep["dir"], events, None if timed_out else rc, args.profile,
                   duration_s=round(time.time() - start, 1), thread_id=events["thread_id"])
    usage = (f"tokens: in {events['input']}, cached {events['cached']}, out {events['output']}, "
             f"reasoning {events['reasoning']}" if events["turns"] else "tokens: UNKNOWN")
    if timed_out:
        print(f"viewer: FAILED: codex timed out after {args.timeout} s ({usage})", file=sys.stderr)
        return 3
    if rc != 0:
        tail = " | ".join(ln.strip() for ln in stderr.splitlines() if ln.strip())[-400:]
        print(f"viewer: FAILED: codex exited with code {rc}: {tail} ({usage})", file=sys.stderr)
        return 3
    text = out_file.read_text(encoding="utf-8", errors="replace") if out_file.is_file() else ""
    problems = check_viewer_output(text)
    if problems:
        print("viewer: invalid viewer output: " + "; ".join(problems) + f" ({usage})", file=sys.stderr)
        if text.strip():
            print("--- raw answer ---\n" + text.strip(), file=sys.stderr)
        return 4
    print(text.strip() + "\n")
    print(f"viewer: {prof['model']} ({prof['effort']}); {usage}; out {out_file}")
    return 0


def register_viewer(sub) -> None:
    p = sub.add_parser("viewer", help="blind viewer: one clip with sound through Codex, four free-form answers")
    p.add_argument("--clip", required=True, type=Path)
    p.add_argument("--lang", choices=("tr", "en"), default="tr",
                   help="answer language (default tr); headings and the Audio: line stay fixed")
    p.add_argument("--brief", default=None, help="accepted and ignored (the viewer is never primed)")
    p.add_argument("--out-root", type=Path, default=Path(tempfile.gettempdir()) / "viewer-input")
    p.add_argument("--forbid", nargs="*", default=[], metavar="TOKEN",
                   help="refuse if the working path contains any of these tokens")
    p.add_argument("--profile", choices=(VIEWER_PROFILE,), default=VIEWER_PROFILE)
    p.add_argument("--timeout", type=int, default=VIEWER_TIMEOUT, help=f"seconds (default {VIEWER_TIMEOUT})")
    p.add_argument("--codex", default=os.environ.get("VAULT_CODEX_BIN", "codex"),
                   help="codex executable (env VAULT_CODEX_BIN)")
    p.add_argument("--dry-run", action="store_true", help="prepare the input, print the command, run nothing")
    p.set_defaults(func=cmd_viewer)


def cmd_viewer(args) -> None:
    try:
        sys.exit(run_viewer(args))
    except WorkerError as exc:
        print(f"viewer: {exc}", file=sys.stderr)
        sys.exit(2)


def main(argv=None) -> None:
    import argparse
    ap = argparse.ArgumentParser(description="Codex helpers (blind viewer).")
    register_viewer(ap.add_subparsers(dest="command", required=True))
    args = ap.parse_args(argv)
    args.func(args)


def register(sub) -> None:
    p = sub.add_parser("codex-worker", help="run one task through Codex (codex exec) inside a git "
                                            "worktree and report from git (codex-worker skill)")
    p.add_argument("--task", help="task note id or path to a task file")
    p.add_argument("--prompt-file", help="file with a raw prompt (smoke tests)")
    p.add_argument("--worktree", required=True, help="the linked git worktree Codex works in")
    p.add_argument("--out", help="output dir (default: <tmp>/vault-codex-worker/<task>-<time>)")
    p.add_argument("--profile", choices=PROFILES, default=DEFAULT_PROFILE,
                   help=f"tools/codex-agents/<profile>.toml: model, effort and rules (default {DEFAULT_PROFILE})")
    p.add_argument("--model", help="Codex model (default: the profile's model)")
    p.add_argument("--effort", help="reasoning effort (default: the profile's model_reasoning_effort)")
    p.add_argument("--instructions", help="file with extra text appended to the prompt")
    p.add_argument("--acceptance", help="acceptance command (overrides the task file's)")
    p.add_argument("--base", default=DEFAULT_BASE, help=f"ref for the diff summary (default {DEFAULT_BASE})")
    p.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT, help="seconds (default 1800)")
    p.add_argument("--config-trim", choices=CONFIG_TRIMS, default=DEFAULT_CONFIG_TRIM,
                   help="the profile's developer_instructions always replace the injected ones; "
                        "ignore-user-config also drops ~/.codex/config.toml (breaks the Windows "
                        "sandbox); blank-instructions and none add no flag")
    p.add_argument("--commit", action="store_true",
                   help="after the run, commit uncommitted worktree changes (git add -A) as a WIP commit")
    p.add_argument("--commit-message", help="WIP commit message (default: wip(codex): <task id or 'prompt'>)")
    p.add_argument("--allow-main", action="store_true", help="allow a worktree on main/master")
    p.add_argument("--dry-run", action="store_true", help="print the command and prompt, run nothing")
    p.add_argument("--json", action="store_true", help="machine-readable report")
    p.add_argument("--force", action="store_true",
                   help="let a real run go ahead even when the vault is on the memory profile")
    p.add_argument("--codex", default=os.environ.get("VAULT_CODEX_BIN", "codex"),
                   help="codex executable (a .py file runs with the current Python; env VAULT_CODEX_BIN)")
    p.set_defaults(func=cmd_codex_worker)


if __name__ == "__main__":
    main()
