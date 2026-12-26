"""Tests for tools/update.py (self-update the engine checkout via `update`).

Standard library `unittest` only. Every fixture is a real temp git repo (a
bare "origin" with three tagged commits, plus per-test clones); nothing here
touches the network or the real user's engine/environment. Post-checkout
steps (migrate/setup/doctor) are exercised through `update.run_step`, which
tests always mock -- no test ever spawns a real `graph.py` subprocess.
"""
from __future__ import annotations

import atexit
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import types
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta
from io import StringIO
from pathlib import Path
from unittest import mock

for _var in ("VAULT_DATA", "VAULT_HOME", "CLAUDE_CONFIG_DIR"):
    os.environ.pop(_var, None)


# Nor through the Windows registry, where graph finds the VAULT_DATA that setup
# saved for the user: every test sees an empty HKCU\Environment instead.
def _no_registry(*_args):
    raise OSError("tests never read the real registry")


sys.modules["winreg"] = types.SimpleNamespace(HKEY_CURRENT_USER=None, OpenKey=_no_registry)

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = REPO_ROOT / "tools"
GRAPH_PATH = TOOLS_DIR / "graph.py"

_spec = importlib.util.spec_from_file_location("graph", GRAPH_PATH)
graph = importlib.util.module_from_spec(_spec)
sys.modules["graph"] = graph
_spec.loader.exec_module(graph)

sys.path.insert(0, str(TOOLS_DIR))
import update  # noqa: E402  (path must be set up first)
import user_config  # noqa: E402


def _run(cmd: list[str], cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True,
                          encoding="utf-8", check=True)


def _init_repo(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    _run(["git", "init", "-q"], root)
    _run(["git", "config", "user.email", "tester@example.com"], root)
    _run(["git", "config", "user.name", "Test Runner"], root)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def _commit(root: Path, message: str) -> str:
    _run(["git", "add", "-A"], root)
    _run(["git", "-c", "commit.gpgsign=false", "commit", "-q", "-m", message], root)
    return _run(["git", "rev-parse", "HEAD"], root).stdout.strip()


CHANGELOG_V1 = """# Changelog

## [0.1.0] - 2026-01-01
makeronepointoh
"""

CHANGELOG_V2 = """# Changelog

## [0.2.0] - 2026-02-01
makertwopointoh

### Upgrade notes
read me please

## [0.1.0] - 2026-01-01
makeronepointoh
"""

CHANGELOG_V10 = """# Changelog

## [0.10.0] - 2026-03-01
makertenpointoh

## [0.2.0] - 2026-02-01
makertwopointoh

### Upgrade notes
read me please

## [0.1.0] - 2026-01-01
makeronepointoh
"""


def _build_origin(tmp: Path) -> dict:
    """A bare origin with three tagged commits (v0.1.0, v0.2.0, v0.10.0) and one
    untagged commit on top. Returns {"bare": path, "untagged_sha": sha}."""
    seed = tmp / "seed"
    _init_repo(seed)

    _write(seed / "CHANGELOG.md", CHANGELOG_V1)
    _write(seed / "templates" / "AGENTS.md", "AGENTS v1\ncontent-a\n")
    _write(seed / "tools" / "graph.py", "# stub\n")
    _commit(seed, "v0.1.0")
    _run(["git", "tag", "v0.1.0"], seed)

    _write(seed / "CHANGELOG.md", CHANGELOG_V2)
    _write(seed / "tools" / "schema.py", "SCHEMA_VERSION = 1\n")
    _write(seed / "templates" / "AGENTS.md", "AGENTS v2\ncontent-b\n")
    _commit(seed, "v0.2.0")
    _run(["git", "tag", "v0.2.0"], seed)

    _write(seed / "CHANGELOG.md", CHANGELOG_V10)
    _write(seed / "tools" / "schema.py", "SCHEMA_VERSION = 2\n")
    _write(seed / "templates" / "AGENTS.md", "AGENTS v3\ncontent-c\n")
    _commit(seed, "v0.10.0")
    _run(["git", "tag", "v0.10.0"], seed)

    _write(seed / "NOTES.txt", "untagged bump\n")
    untagged_sha = _commit(seed, "untagged bump")

    bare = tmp / "origin.git"
    _run(["git", "init", "-q", "--bare", str(bare)], tmp)
    _run(["git", "push", "-q", str(bare), "HEAD", "--tags"], seed)
    # HEAD ref name on the bare repo may not be "main" depending on git defaults;
    # give it an explicit branch pointer so clones land on a real branch.
    branch = _run(["git", "branch", "--show-current"], seed).stdout.strip()
    _run(["git", "symbolic-ref", "HEAD", f"refs/heads/{branch}"], bare)
    return {"bare": bare, "untagged_sha": untagged_sha, "branch": branch}


def _clone(bare: Path, dest: Path) -> None:
    _run(["git", "clone", "-q", str(bare), str(dest)], dest.parent)
    _run(["git", "config", "user.email", "tester@example.com"], dest)
    _run(["git", "config", "user.name", "Test Runner"], dest)


_TEMPLATE: dict = {}


def _template() -> dict:
    """Build the origin + engine clone once per process (lazily, because other
    test modules reuse UpdateTestCase); each test gets a cheap file copy.
    About 25 git subprocesses per test is very slow on Windows."""
    if not _TEMPLATE:
        root = Path(tempfile.mkdtemp())
        atexit.register(shutil.rmtree, root, ignore_errors=True)
        origin = _build_origin(root)
        engine = root / "engine"
        _clone(origin["bare"], engine)
        _run(["git", "checkout", "-q", "v0.1.0"], engine)
        _TEMPLATE.update(root=root, branch=origin["branch"], untagged_sha=origin["untagged_sha"])
    return _TEMPLATE


class UpdateTestCase(unittest.TestCase):
    """A fresh origin + a stable-channel engine clone checked out at v0.1.0,
    plus a data dir, per test (copied from the module-level template)."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        template = _template()
        shutil.copytree(template["root"], self.tmp, dirs_exist_ok=True)
        self.origin = {"bare": self.tmp / "origin.git", "untagged_sha": template["untagged_sha"],
                       "branch": template["branch"]}
        self.engine = self.tmp / "engine"
        _run(["git", "remote", "set-url", "origin", str(self.origin["bare"])], self.engine)

        self.data = self.tmp / "data"
        self.data.mkdir()
        self.paths = graph.Paths(self.engine, self.data)

        # Other test modules re-execute graph.py; point update at this module's graph.
        for mod in (update, user_config):
            patch = mock.patch.object(mod, "g", graph)
            patch.start()
            self.addCleanup(patch.stop)

        self._engine_patch = mock.patch.object(graph, "ENGINE", self.engine)
        self._engine_patch.start()
        self.addCleanup(self._engine_patch.stop)
        self._paths_patch = mock.patch.object(graph, "default_paths", return_value=self.paths)
        self._paths_patch.start()
        self.addCleanup(self._paths_patch.stop)
        self._version_patch = mock.patch.object(graph, "__version__", "0.1.0")
        self._version_patch.start()
        self.addCleanup(self._version_patch.stop)

    def head_tag(self) -> str:
        out = _run(["git", "describe", "--tags", "--exact-match"], self.engine)
        return out.stdout.strip()

    def set_version(self, version: str) -> None:
        self._version_patch.stop()
        self._version_patch = mock.patch.object(graph, "__version__", version)
        self._version_patch.start()

    def checkout(self, ref: str) -> None:
        _run(["git", "checkout", "-q", ref], self.engine)

    def set_config(self, updates: dict) -> None:
        cfg = json.loads(self.paths.config_file.read_text(encoding="utf-8")) \
            if self.paths.config_file.exists() else {}
        cfg["updates"] = updates
        self.paths.config_file.write_text(json.dumps(cfg), encoding="utf-8")

    def set_machine(self, updates: dict) -> None:
        path = self.data / ".graph" / "machine.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"updates": updates}), encoding="utf-8")


class TestParseVersion(unittest.TestCase):
    def test_parses_semver(self):
        self.assertEqual(update.parse_version("v0.10.0"), (0, 10, 0))
        self.assertEqual(update.parse_version("0.2.0"), (0, 2, 0))

    def test_ordering(self):
        self.assertGreater(update.parse_version("v0.10.0"), update.parse_version("v0.9.0"))
        self.assertGreater(update.parse_version("v0.2.0"), update.parse_version("v0.1.0"))

    def test_rejects_non_semver(self):
        self.assertIsNone(update.parse_version("v1.2.3-beta"))
        self.assertIsNone(update.parse_version("release"))
        self.assertIsNone(update.parse_version(""))


class TestChannel(UpdateTestCase):
    def test_stable_at_exact_tag(self):
        status, ref = update.channel(self.engine)
        self.assertEqual((status, ref), ("stable", "v0.1.0"))

    def test_dev_on_branch(self):
        self.checkout(self.origin["branch"])
        status, ref = update.channel(self.engine)
        self.assertEqual((status, ref), ("dev", self.origin["branch"]))

    def test_unknown_detached_not_on_tag(self):
        self.checkout(self.origin["untagged_sha"])
        status, ref = update.channel(self.engine)
        self.assertEqual(status, "unknown")
        self.assertIsNone(ref)

    def test_prerelease_detached_at_non_semver_tag(self):
        _run(["git", "tag", "v0.4.0-rc1", self.origin["untagged_sha"]], self.engine)
        self.checkout("v0.4.0-rc1")
        status, ref = update.channel(self.engine)
        self.assertEqual((status, ref), ("prerelease", "v0.4.0-rc1"))

    def test_unknown_not_a_git_repo(self):
        plain = self.tmp / "plain"
        plain.mkdir()
        status, ref = update.channel(plain)
        self.assertEqual(status, "unknown")


class TestRemoteLatest(UpdateTestCase):
    def test_finds_highest_tag(self):
        self.assertEqual(update.remote_latest(self.engine), "v0.10.0")

    def test_none_on_unreachable_remote(self):
        broken = self.tmp / "broken"
        _init_repo(broken)
        _run(["git", "remote", "add", "origin", str(self.tmp / "does-not-exist")], broken)
        self.assertIsNone(update.remote_latest(broken, timeout=5))


class TestSettings(UpdateTestCase):
    def test_default_check_true(self):
        self.assertTrue(update.load_settings(self.paths)["check"])

    def test_config_disables(self):
        self.set_config({"check": False})
        self.assertFalse(update.load_settings(self.paths)["check"])

    def test_machine_override_wins(self):
        self.set_config({"check": True})
        self.set_machine({"check": False})
        self.assertFalse(update.load_settings(self.paths)["check"])


class TestMaybeCheck(UpdateTestCase):
    def test_runs_when_due_and_saves_cache(self):
        with mock.patch("update.remote_latest", return_value="v0.10.0") as m:
            update.maybe_check(self.paths)
        m.assert_called_once()
        cache = update._load_cache(self.engine)
        self.assertEqual(cache["latest"], "v0.10.0")

    def test_throttled_within_24h(self):
        update._save_cache(self.engine, {"latest": "v0.10.0",
                                         "checked": datetime.now().isoformat(timespec="seconds")})
        with mock.patch("update.remote_latest") as m:
            update.maybe_check(self.paths)
        m.assert_not_called()

    def test_runs_again_after_24h(self):
        old = (datetime.now() - timedelta(hours=25)).isoformat(timespec="seconds")
        update._save_cache(self.engine, {"latest": "v0.2.0", "checked": old})
        with mock.patch("update.remote_latest", return_value="v0.10.0") as m:
            update.maybe_check(self.paths)
        m.assert_called_once()

    def test_disabled_by_settings(self):
        self.set_config({"check": False})
        with mock.patch("update.remote_latest") as m:
            update.maybe_check(self.paths)
        m.assert_not_called()

    def test_noop_on_dev_channel(self):
        self.checkout(self.origin["branch"])
        with mock.patch("update.remote_latest") as m:
            update.maybe_check(self.paths)
        m.assert_not_called()

    def test_check_leaves_tracked_files_alone(self):
        # A dirty checkout would make `update` refuse to move later on.
        with mock.patch("update.remote_latest", return_value="v0.10.0"):
            update.maybe_check(self.paths)
        self.assertTrue(update._cache_file(self.engine).exists())
        self.assertIsNone(update._dirty_engine(self.engine))


class TestContextHint(UpdateTestCase):
    def test_present_when_newer_cached(self):
        update._save_cache(self.engine, {"latest": "v0.10.0",
                                         "checked": datetime.now().isoformat(timespec="seconds")})
        hint = update.context_hint(self.paths)
        self.assertIsNotNone(hint)
        self.assertIn("0.10.0", hint)
        self.assertIn("0.1.0", hint)
        self.assertIn("update", hint)

    def test_absent_when_up_to_date(self):
        update._save_cache(self.engine, {"latest": "v0.1.0",
                                         "checked": datetime.now().isoformat(timespec="seconds")})
        self.assertIsNone(update.context_hint(self.paths))

    def test_absent_without_cache(self):
        self.assertIsNone(update.context_hint(self.paths))

    def test_absent_when_disabled(self):
        update._save_cache(self.engine, {"latest": "v0.10.0",
                                         "checked": datetime.now().isoformat(timespec="seconds")})
        self.set_config({"check": False})
        self.assertIsNone(update.context_hint(self.paths))

    def test_absent_on_dev_channel(self):
        update._save_cache(self.engine, {"latest": "v0.10.0",
                                         "checked": datetime.now().isoformat(timespec="seconds")})
        self.checkout(self.origin["branch"])
        self.assertIsNone(update.context_hint(self.paths))


class Args:
    """Minimal stand-in for argparse.Namespace."""

    def __init__(self, **kw):
        self.check = False
        self.to = None
        self.yes = False
        self.apply_agents = False
        self.__dict__.update(kw)


class TestUpdateCheck(UpdateTestCase):
    def test_check_prints_and_changes_nothing(self):
        with redirect_stdout(StringIO()) as buf:
            update.cmd_update(Args(check=True))
        out = buf.getvalue()
        self.assertIn("current: v0.1.0", out)
        self.assertIn("channel: stable", out)
        self.assertIn("v0.10.0", out)
        self.assertEqual(self.head_tag(), "v0.1.0")


class TestUpdateDevAndUnknown(UpdateTestCase):
    def test_dev_channel_on_another_branch_refuses_with_the_fix_command(self):
        self.checkout(self.origin["branch"])  # not named main here
        with mock.patch("update.run_step") as steps, redirect_stdout(StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                update.cmd_update(Args(yes=True))
        self.assertIn("switch main", str(ctx.exception))
        steps.assert_not_called()

    def test_unknown_channel_exits_1(self):
        self.checkout(self.origin["untagged_sha"])
        with redirect_stdout(StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                update.cmd_update(Args(yes=True))
        self.assertTrue(ctx.exception.code)

    def test_prerelease_channel_message_names_the_tag_not_git_checkout(self):
        _run(["git", "tag", "v0.4.0-rc1", self.origin["untagged_sha"]], self.engine)
        self.checkout("v0.4.0-rc1")
        with redirect_stdout(StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                update.cmd_update(Args(yes=True))
        self.assertIn("v0.4.0-rc1", str(ctx.exception))
        self.assertNotIn("not a git checkout", str(ctx.exception))


class TestUpdateDirtyTree(UpdateTestCase):
    def test_refuses_with_dirty_tree(self):
        (self.engine / "CHANGELOG.md").write_text("dirty\n", encoding="utf-8")
        with redirect_stdout(StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                update.cmd_update(Args(yes=True))
        self.assertTrue(ctx.exception.code)
        self.assertEqual(self.head_tag(), "v0.1.0")


class TestUpdateAlreadyCurrent(UpdateTestCase):
    def test_already_up_to_date(self):
        self.checkout("v0.10.0")
        self.set_version("0.10.0")
        with redirect_stdout(StringIO()) as buf:
            update.cmd_update(Args(yes=True))
        self.assertIn("already up to date", buf.getvalue())
        self.assertEqual(self.head_tag(), "v0.10.0")

    def test_already_up_to_date_still_repins_a_hand_upgraded_vault(self):
        # A vault upgraded by hand (git checkout <tag>) kept its old CI pin;
        # doctor points at `update` to fix it, so the no-op path must re-pin.
        self.checkout("v0.10.0")
        self.set_version("0.10.0")
        workflow = self.data / ".github" / "workflows" / "vault.yml"
        _write(workflow, "steps:\n  - uses: example/vault-engine@main\n")
        with redirect_stdout(StringIO()) as buf:
            update.cmd_update(Args(yes=True))
        self.assertIn("already up to date", buf.getvalue())
        self.assertIn("uses: example/vault-engine@v0.10.0", workflow.read_text(encoding="utf-8"))


class TestUpdatePreviewAndNonTty(UpdateTestCase):
    def test_preview_has_only_the_right_sections_and_refuses_non_tty(self):
        with mock.patch("sys.stdin.isatty", return_value=False), redirect_stdout(StringIO()) as buf:
            with self.assertRaises(SystemExit) as ctx:
                update.cmd_update(Args())
        out = buf.getvalue()
        self.assertTrue(ctx.exception.code)
        self.assertIn("makertwopointoh", out)
        self.assertIn("makertenpointoh", out)
        self.assertNotIn("makeronepointoh", out)
        self.assertIn("Upgrade notes", out)
        # no checkout happened
        self.assertEqual(self.head_tag(), "v0.1.0")

    def test_nul_stdin_on_windows_is_not_a_terminal(self):
        # `update < NUL`: isatty() is True for NUL on Windows.
        with mock.patch("sys.stdin.isatty", return_value=True), \
             mock.patch.object(update.g, "_is_windows", return_value=True), \
             mock.patch.object(update.g, "_is_console", return_value=False), \
             mock.patch("builtins.input") as prompt, redirect_stdout(StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                update.cmd_update(Args())
        self.assertIn("--yes", str(ctx.exception.code))
        prompt.assert_not_called()
        self.assertEqual(self.head_tag(), "v0.1.0")

    def test_end_of_input_at_the_prompt_is_not_a_cancel(self):
        # Before: "update: cancelled", exit 0, as if the user had said no.
        with mock.patch.object(update.g, "stdin_is_interactive", return_value=True), \
             mock.patch("builtins.input", side_effect=EOFError), redirect_stdout(StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                update.cmd_update(Args())
        self.assertIn("nothing changed", str(ctx.exception.code))
        self.assertIn("--yes", str(ctx.exception.code))
        self.assertEqual(self.head_tag(), "v0.1.0")


class TestUpdateApply(UpdateTestCase):
    def test_yes_checks_out_and_runs_steps(self):
        fake_ok = subprocess.CompletedProcess(args=[], returncode=0, stdout="ok\n", stderr="")
        with mock.patch("update.run_step", return_value=fake_ok) as m, \
             redirect_stdout(StringIO()) as buf:
            update.cmd_update(Args(to="v0.2.0", yes=True))
        self.assertEqual(self.head_tag(), "v0.2.0")
        calls = [c.args[2] for c in m.call_args_list]
        self.assertIn(["migrate", "--yes"], calls)
        self.assertTrue(any(c[:2] == ["setup", "--yes"] for c in calls))
        self.assertIn(["doctor"], calls)
        self.assertIn("checked out v0.2.0", buf.getvalue())

    def test_setup_never_touches_environment_variables(self):
        # The engine and data folders don't move in an update; shell startup files
        # and setx are only changed when the user runs setup themselves.
        fake_ok = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
        with mock.patch("update.run_step", return_value=fake_ok) as m, \
             redirect_stdout(StringIO()) as buf:
            update.cmd_update(Args(to="v0.2.0", yes=True))
        setup = [c.args[2] for c in m.call_args_list if c.args[2][0] == "setup"]
        self.assertEqual(len(setup), 1)
        self.assertIn("--no-env", setup[0])
        self.assertIn("never shell startup files or environment variables", buf.getvalue())

    def test_step_failure_reports_rollback_hint(self):
        fake_fail = subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr="boom")
        with mock.patch("update.run_step", return_value=fake_fail), \
             redirect_stdout(StringIO()) as buf:
            with self.assertRaises(SystemExit):
                update.cmd_update(Args(to="v0.2.0", yes=True))
        self.assertIn("update --to v0.1.0", buf.getvalue())
        self.assertIn("graph.py", buf.getvalue())


class TestRewriteCiPin(UpdateTestCase):
    def test_rewrites_matching_pin(self):
        workflow = self.data / ".github" / "workflows" / "vault.yml"
        _write(workflow, "steps:\n  - uses: example/vault-engine@v0.1.0\n")
        changed = update._rewrite_ci_pin(self.data, "v0.2.0")
        self.assertTrue(changed)
        self.assertIn("uses: example/vault-engine@v0.2.0", workflow.read_text(encoding="utf-8"))

    def test_noop_when_file_missing(self):
        changed = update._rewrite_ci_pin(self.data, "v0.2.0")
        self.assertFalse(changed)

    def test_noop_when_line_absent(self):
        workflow = self.data / ".github" / "workflows" / "vault.yml"
        _write(workflow, "steps:\n  - uses: actions/checkout@v4\n")
        changed = update._rewrite_ci_pin(self.data, "v0.2.0")
        self.assertFalse(changed)
        self.assertIn("actions/checkout@v4", workflow.read_text(encoding="utf-8"))

    def test_outdated_private_action_comment_is_replaced(self):
        # vault.yml from 0.1.0/0.2.0 still says the engine is a private action.
        workflow = self.data / ".github" / "workflows" / "vault.yml"
        head = "# Guard (personal data / secrets), commit messages and note lint on every push and\n"
        _write(workflow, head + update._OLD_CI_COMMENT + "steps:\n  - uses: example/vault-engine@v0.2.0\n")
        with redirect_stdout(StringIO()) as buf:
            changed = update._rewrite_ci_pin(self.data, "v0.2.0")
        self.assertTrue(changed)
        text = workflow.read_text(encoding="utf-8")
        self.assertNotIn("private action", text)
        self.assertIn(update._NEW_CI_COMMENT, text)
        self.assertIn("uses: example/vault-engine@v0.2.0", text)
        self.assertIn("outdated comment", buf.getvalue())
        template = (REPO_ROOT / "templates" / ".github" / "workflows" / "vault.yml").read_text(encoding="utf-8")
        self.assertIn(update._NEW_CI_COMMENT, template)  # same words a new vault gets

    def test_noop_when_already_pinned(self):
        workflow = self.data / ".github" / "workflows" / "vault.yml"
        _write(workflow, "steps:\n  - uses: example/vault-engine@v0.2.0\n")
        changed = update._rewrite_ci_pin(self.data, "v0.2.0")
        self.assertFalse(changed)

    def test_commits_a_correct_but_uncommitted_pin(self):
        # An older engine's own updater already wrote the right pin (content
        # matches what we'd write) but never committed it -- e.g. because that
        # updater's _rewrite_ci_pin only committed on a text change (task
        # 0014, finding 7). A rerun of update must still commit it.
        _init_repo(self.data)
        _run(["git", "config", "commit.gpgsign", "false"], self.data)
        workflow = self.data / ".github" / "workflows" / "vault.yml"
        _write(workflow, "steps:\n  - uses: example/vault-engine@v0.1.0\n")
        _commit(self.data, "initial")
        _write(workflow, "steps:\n  - uses: example/vault-engine@v0.2.0\n")  # left uncommitted

        changed = update._rewrite_ci_pin(self.data, "v0.2.0")

        self.assertTrue(changed)
        status = _run(["git", "status", "--porcelain"], self.data).stdout.strip()
        self.assertEqual(status, "")
        log = _run(["git", "log", "--format=%s"], self.data).stdout.splitlines()
        self.assertEqual(log[0], "ci: run the vault-engine guard at v0.2.0")

    def test_noop_when_matching_pin_is_clean(self):
        # Same content, but nothing uncommitted: must not create an empty commit.
        _init_repo(self.data)
        _run(["git", "config", "commit.gpgsign", "false"], self.data)
        workflow = self.data / ".github" / "workflows" / "vault.yml"
        _write(workflow, "steps:\n  - uses: example/vault-engine@v0.2.0\n")
        _commit(self.data, "initial")
        before = _run(["git", "rev-parse", "HEAD"], self.data).stdout
        changed = update._rewrite_ci_pin(self.data, "v0.2.0")
        self.assertFalse(changed)
        self.assertEqual(_run(["git", "rev-parse", "HEAD"], self.data).stdout, before)

    def test_pin_rewritten_during_cmd_update(self):
        workflow = self.data / ".github" / "workflows" / "vault.yml"
        _write(workflow, "steps:\n  - uses: example/vault-engine@v0.1.0\n")
        fake_ok = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
        with mock.patch("update.run_step", return_value=fake_ok), \
             redirect_stdout(StringIO()) as buf:
            update.cmd_update(Args(to="v0.2.0", yes=True))
        self.assertIn("uses: example/vault-engine@v0.2.0", workflow.read_text(encoding="utf-8"))
        self.assertIn("updated CI pin", buf.getvalue())


class TestUpdateCommitsVaultFiles(UpdateTestCase):
    """What update writes into a data repo is committed there, file by file,
    and nothing else the user had staged goes into those commits."""

    def setUp(self):
        super().setUp()
        _init_repo(self.data)
        _run(["git", "config", "commit.gpgsign", "false"], self.data)
        _write(self.data / ".github" / "workflows" / "vault.yml",
               "steps:\n  - uses: example/vault-engine@v0.1.0\n")
        _write(self.data / "AGENTS.md", "AGENTS v1\ncontent-a\n")
        _commit(self.data, "initial")
        _write(self.data / "notes" / "mine.md", "# mine\n")
        _run(["git", "add", "notes/mine.md"], self.data)

    def _log(self) -> list[str]:
        return _run(["git", "log", "--format=%s"], self.data).stdout.splitlines()

    def _status(self) -> list[str]:
        return _run(["git", "status", "--porcelain"], self.data).stdout.splitlines()

    def test_upgrade_commits_ci_pin_and_applied_agents_md(self):
        fake_ok = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
        with mock.patch("update.run_step", return_value=fake_ok), \
             redirect_stdout(StringIO()) as buf:
            update.cmd_update(Args(to="v0.2.0", yes=True, apply_agents=True))
        self.assertEqual(self._log(), ["docs: update AGENTS.md to the engine's template",
                                       "ci: run the vault-engine guard at v0.2.0", "initial"])
        self.assertEqual(self._status(), ["A  notes/mine.md"])
        self.assertIn("committed in the data repo: ci: run the vault-engine guard at v0.2.0",
                      buf.getvalue())

    def test_already_up_to_date_repin_is_committed(self):
        self.checkout("v0.10.0")
        self.set_version("0.10.0")
        with redirect_stdout(StringIO()):
            update.cmd_update(Args(yes=True))
        self.assertEqual(self._log()[0], "ci: run the vault-engine guard at v0.10.0")
        self.assertEqual(self._status(), ["A  notes/mine.md"])

    def test_agents_commit_names_the_template_revision(self):
        _write(self.engine / "templates" / "AGENTS.md",
               "AGENTS v9\n<!-- vault-engine AGENTS.md template: 9. Keep this line. -->\n")
        with redirect_stdout(StringIO()):
            update._write_agents(self.engine, self.data)
        self.assertEqual(self._log()[0], "docs: update AGENTS.md to the engine's template (9)")


class TestUpdateDataFlag(UpdateTestCase):
    """--data lets `update` act on a data repo without VAULT_DATA/resolve_data_dir
    (task 0014, finding 8)."""

    def test_data_flag_overrides_the_default_paths(self):
        other = self.tmp / "other-data"
        _init_repo(other)
        _run(["git", "config", "commit.gpgsign", "false"], other)
        _write(other / ".github" / "workflows" / "vault.yml",
               "steps:\n  - uses: example/vault-engine@v0.1.0\n")
        _commit(other, "initial")

        fake_ok = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
        with mock.patch("update.run_step", return_value=fake_ok), redirect_stdout(StringIO()):
            update.cmd_update(Args(to="v0.2.0", yes=True, data=str(other)))

        text = (other / ".github" / "workflows" / "vault.yml").read_text(encoding="utf-8")
        self.assertIn("uses: example/vault-engine@v0.2.0", text)
        # self.data (the mocked default) was never touched.
        self.assertFalse((self.data / ".github").exists())


class TestUpdateDowngradeGuard(UpdateTestCase):
    def test_refused_when_target_schema_below_vault_schema(self):
        self.checkout("v0.10.0")
        self.set_version("0.10.0")
        self.paths.config_file.write_text(json.dumps({"schema": 2}), encoding="utf-8")
        with redirect_stdout(StringIO()) as buf:
            with self.assertRaises(SystemExit) as ctx:
                update.cmd_update(Args(to="v0.1.0", yes=True))
        self.assertIn("refusing", str(ctx.exception.code))
        self.assertEqual(self.head_tag(), "v0.10.0")


class TestUpdateAgentsMd(UpdateTestCase):
    def test_diff_shown_and_not_written_with_yes_alone(self):
        (self.data / "AGENTS.md").write_text("AGENTS v1\ncontent-a\n", encoding="utf-8")
        fake_ok = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
        with mock.patch("update.run_step", return_value=fake_ok), \
             redirect_stdout(StringIO()) as buf:
            update.cmd_update(Args(to="v0.2.0", yes=True))
        out = buf.getvalue()
        self.assertIn("AGENTS.md is behind this engine's template", out)
        self.assertIn("-content-a", out)
        self.assertIn("+content-b", out)
        self.assertIn("rerun with --apply-agents", out)
        self.assertEqual((self.data / "AGENTS.md").read_text(encoding="utf-8"), "AGENTS v1\ncontent-a\n")

    def test_written_with_apply_agents(self):
        (self.data / "AGENTS.md").write_text("AGENTS v1\ncontent-a\n", encoding="utf-8")
        fake_ok = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
        with mock.patch("update.run_step", return_value=fake_ok), \
             redirect_stdout(StringIO()):
            update.cmd_update(Args(to="v0.2.0", yes=True, apply_agents=True))
        self.assertEqual((self.data / "AGENTS.md").read_text(encoding="utf-8"), "AGENTS v2\ncontent-b\n")

    def test_nothing_shown_when_vault_already_matches_the_new_template(self):
        (self.data / "AGENTS.md").write_text("AGENTS v2\ncontent-b\n", encoding="utf-8")
        fake_ok = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
        with mock.patch("update.run_step", return_value=fake_ok), \
             redirect_stdout(StringIO()) as buf:
            update.cmd_update(Args(to="v0.2.0", yes=True))
        self.assertNotIn("AGENTS.md", buf.getvalue())

    def _hand_upgraded(self) -> None:
        # The engine was moved to the newest tag with a plain `git checkout`; the
        # vault still has the AGENTS.md of the release it was created with.
        self.checkout("v0.10.0")
        self.set_version("0.10.0")
        (self.data / "AGENTS.md").write_text("AGENTS v1\ncontent-a\n", encoding="utf-8")

    def test_hand_upgraded_vault_gets_the_diff_when_already_up_to_date(self):
        self._hand_upgraded()
        with redirect_stdout(StringIO()) as buf:
            update.cmd_update(Args(yes=True))
        out = buf.getvalue()
        self.assertIn("already up to date", out)
        self.assertIn("+content-c", out)
        self.assertIn("rerun with --apply-agents", out)
        self.assertEqual((self.data / "AGENTS.md").read_text(encoding="utf-8"), "AGENTS v1\ncontent-a\n")

    def test_apply_agents_works_when_already_up_to_date(self):
        self._hand_upgraded()
        with redirect_stdout(StringIO()) as buf:
            update.cmd_update(Args(apply_agents=True))
        self.assertIn("+content-c", buf.getvalue())
        self.assertEqual((self.data / "AGENTS.md").read_text(encoding="utf-8"), "AGENTS v3\ncontent-c\n")
        self.assertEqual(self.head_tag(), "v0.10.0")

    def test_apply_agents_works_on_the_dev_channel(self):
        _run(["git", "checkout", "-q", "-B", "main", f"origin/{self.origin['branch']}"], self.engine)
        _run(["git", "update-ref", "refs/remotes/origin/main", "HEAD"], self.engine)
        (self.data / "AGENTS.md").write_text("AGENTS v1\ncontent-a\n", encoding="utf-8")
        ok = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
        with mock.patch("update.run_step", return_value=ok), redirect_stdout(StringIO()):
            update.cmd_update(Args(apply_agents=True))
        self.assertEqual((self.data / "AGENTS.md").read_text(encoding="utf-8"), "AGENTS v3\ncontent-c\n")


def _marked(body: str, revision: int) -> str:
    return f"{body}\n<!-- vault-engine AGENTS.md template: {revision}. Keep this line. -->\n"


class TestAgentsMdStatus(unittest.TestCase):
    """Vault AGENTS.md against the engine's template, with the revision line."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.engine = self.tmp / "engine"
        self.data = self.tmp / "data"
        self.data.mkdir()
        _write(self.engine / "templates" / "AGENTS.md", _marked("Run context first.", 3))

    def vault(self, text: str) -> None:
        _write(self.data / "AGENTS.md", text)

    def state(self) -> str:
        return update.agents_md_status(self.engine, self.data)[0]

    def handle(self, **kw) -> str:
        with mock.patch.object(graph, "stdin_is_interactive", return_value=False), \
             redirect_stdout(StringIO()) as buf:
            update._handle_agents_md(self.engine, self.data, Args(**kw))
        return buf.getvalue()

    def test_same_text_is_current(self):
        self.vault(_marked("Run context first.", 3))
        self.assertEqual(self.state(), "current")

    def test_translation_keeping_the_current_line_is_customized_and_quiet(self):
        self.vault(_marked("Önce context çalıştır.", 3))
        self.assertEqual(self.state(), "customized")
        self.assertEqual(self.handle(yes=True), "")

    def test_older_revision_is_stale(self):
        self.vault(_marked("Önce context çalıştır.", 2))
        self.assertEqual(self.state(), "stale")
        out = self.handle(yes=True)
        self.assertIn("template 3, yours: 2", out)
        self.assertIn("rerun with --apply-agents", out)

    def test_no_line_is_stale(self):
        self.vault("An AGENTS.md from before the template line\n")
        self.assertEqual(self.state(), "stale")

    def test_newer_revision_is_never_replaced(self):
        self.vault(_marked("From a newer engine.", 4))
        self.assertEqual(self.state(), "newer")
        out = self.handle(apply_agents=True)
        self.assertIn("not replaced", out)
        self.assertIn("From a newer engine.", (self.data / "AGENTS.md").read_text(encoding="utf-8"))

    def test_missing_and_unknown(self):
        self.assertEqual(self.state(), "missing")
        (self.engine / "templates" / "AGENTS.md").unlink()
        self.assertEqual(self.state(), "unknown")

    def test_apply_agents_replaces_a_customized_copy_after_the_diff(self):
        self.vault(_marked("Önce context çalıştır.", 3))
        out = self.handle(apply_agents=True)
        self.assertIn("+Run context first.", out)
        self.assertEqual(self.state(), "current")

    def test_crlf_checkout_still_counts_as_current(self):
        (self.data / "AGENTS.md").write_bytes(_marked("Run context first.", 3).replace("\n", "\r\n")
                                              .encode("utf-8"))
        self.assertEqual(self.state(), "current")


if __name__ == "__main__":
    unittest.main()


class TestUpdateClaudeHooks(unittest.TestCase):
    """update offers claude-hooks --install; --yes alone never writes settings.json."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.engine = self.tmp / "engine"
        _write(self.engine / "tools" / "claude_hooks.py", "")
        self.home = self.tmp / "home"
        (self.home / ".claude").mkdir(parents=True)
        home = mock.patch.object(update.Path, "home", return_value=self.home)
        home.start()
        self.addCleanup(home.stop)

    def _run(self, missing=True, interactive=False, answer="", **kw):
        dry = subprocess.CompletedProcess(args=[], returncode=0, stderr="",
                                          stdout="would update: x\n" if missing else "up to date: x\n")
        done = subprocess.CompletedProcess(args=[], returncode=0, stdout="  installed: x\n", stderr="")
        with mock.patch("update.run_step", side_effect=[dry, done]) as m, \
             mock.patch.object(update.g, "stdin_is_interactive", return_value=interactive), \
             mock.patch("builtins.input", return_value=answer), redirect_stdout(StringIO()) as buf:
            update._claude_hooks_step(self.engine, self.tmp / "data", Args(**kw))
        return [c.args[2] for c in m.call_args_list], buf.getvalue()

    def test_yes_alone_only_prints_the_command(self):
        calls, out = self._run(yes=True)
        self.assertEqual(calls, [["claude-hooks"]])
        self.assertIn("claude-hooks --install", out)

    def test_interactive_yes_installs(self):
        calls, out = self._run(interactive=True, answer="y")
        self.assertEqual(calls, [["claude-hooks"], ["claude-hooks", "--install"]])
        self.assertIn("new Claude Code session", out)

    def test_interactive_no_does_not_install(self):
        calls, _ = self._run(interactive=True, answer="n")
        self.assertEqual(calls, [["claude-hooks"]])

    def test_flag_installs_without_asking(self):
        calls, _ = self._run(yes=True, claude_hooks=True)
        self.assertEqual(calls[-1], ["claude-hooks", "--install"])

    def test_quiet_when_already_installed(self):
        calls, out = self._run(missing=False, claude_hooks=True)
        self.assertEqual(calls, [["claude-hooks"]])
        self.assertEqual(out, "")

    def test_skipped_without_claude_code_or_command(self):
        shutil.rmtree(self.home / ".claude")
        calls, _ = self._run(claude_hooks=True)
        self.assertEqual(calls, [])
        (self.home / ".claude").mkdir()
        (self.engine / "tools" / "claude_hooks.py").unlink()
        calls, _ = self._run(claude_hooks=True)
        self.assertEqual(calls, [])


class TestUpdateRunsClaudeHooksStep(UpdateTestCase):
    def test_called_after_a_successful_upgrade(self):
        fake_ok = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
        with mock.patch("update.run_step", return_value=fake_ok), \
             mock.patch("update._claude_hooks_step") as step, redirect_stdout(StringIO()):
            update.cmd_update(Args(to="v0.2.0", yes=True))
        step.assert_called_once()

    def test_not_called_when_a_step_fails(self):
        fake_fail = subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr="boom")
        with mock.patch("update.run_step", return_value=fake_fail), \
             mock.patch("update._claude_hooks_step") as step, redirect_stdout(StringIO()):
            with self.assertRaises(SystemExit):
                update.cmd_update(Args(to="v0.2.0", yes=True))
        step.assert_not_called()

    def test_called_when_already_up_to_date(self):
        self.checkout("v0.10.0")
        self.set_version("0.10.0")
        with mock.patch("update._claude_hooks_step") as step, redirect_stdout(StringIO()):
            update.cmd_update(Args(yes=True))
        step.assert_called_once()


class TestUpdateModels(unittest.TestCase):
    """update offers models --apply; --yes alone never writes settings.json or
    the worker-*.md files."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.engine = self.tmp / "engine"
        _write(self.engine / "tools" / "models.py", "")
        self.home = self.tmp / "home"
        (self.home / ".claude").mkdir(parents=True)
        home = mock.patch.object(update.Path, "home", return_value=self.home)
        home.start()
        self.addCleanup(home.stop)

    def _run(self, stale=True, interactive=False, answer="", **kw):
        dry = subprocess.CompletedProcess(
            args=[], returncode=0, stderr="",
            stdout="  ~/.claude/settings.json: OUT OF DATE\n" if stale
                   else "  ~/.claude/settings.json: matches\n")
        done = subprocess.CompletedProcess(args=[], returncode=0, stdout="applied:\n  x\n", stderr="")
        with mock.patch("update.run_step", side_effect=[dry, done]) as m, \
             mock.patch.object(update.g, "stdin_is_interactive", return_value=interactive), \
             mock.patch("builtins.input", return_value=answer), redirect_stdout(StringIO()) as buf:
            update._models_step(self.engine, self.tmp / "data", Args(**kw))
        return [c.args[2] for c in m.call_args_list], buf.getvalue()

    def test_yes_alone_only_prints_the_command(self):
        calls, out = self._run(yes=True)
        self.assertEqual(calls, [["models"]])
        self.assertIn("models --apply", out)

    def test_interactive_yes_applies(self):
        calls, out = self._run(interactive=True, answer="y")
        self.assertEqual(calls, [["models"], ["models", "--apply"]])
        self.assertIn("applied:", out)

    def test_interactive_no_does_not_apply(self):
        calls, _ = self._run(interactive=True, answer="n")
        self.assertEqual(calls, [["models"]])

    def test_flag_applies_without_asking(self):
        calls, _ = self._run(yes=True, models=True)
        self.assertEqual(calls[-1], ["models", "--apply"])

    def test_quiet_when_already_current(self):
        calls, out = self._run(stale=False, models=True)
        self.assertEqual(calls, [["models"]])
        self.assertEqual(out, "")

    def test_skipped_without_claude_code_or_command(self):
        shutil.rmtree(self.home / ".claude")
        calls, _ = self._run(models=True)
        self.assertEqual(calls, [])
        (self.home / ".claude").mkdir()
        (self.engine / "tools" / "models.py").unlink()
        calls, _ = self._run(models=True)
        self.assertEqual(calls, [])


class TestUpdateRunsModelsStep(UpdateTestCase):
    def test_called_after_a_successful_upgrade(self):
        fake_ok = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
        with mock.patch("update.run_step", return_value=fake_ok), \
             mock.patch("update._models_step") as step, redirect_stdout(StringIO()):
            update.cmd_update(Args(to="v0.2.0", yes=True))
        step.assert_called_once()

    def test_not_called_when_a_step_fails(self):
        fake_fail = subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr="boom")
        with mock.patch("update.run_step", return_value=fake_fail), \
             mock.patch("update._models_step") as step, redirect_stdout(StringIO()):
            with self.assertRaises(SystemExit):
                update.cmd_update(Args(to="v0.2.0", yes=True))
        step.assert_not_called()

    def test_called_when_already_up_to_date(self):
        self.checkout("v0.10.0")
        self.set_version("0.10.0")
        with mock.patch("update._models_step") as step, redirect_stdout(StringIO()):
            update.cmd_update(Args(yes=True))
        step.assert_called_once()


class TestUpdateAgents(unittest.TestCase):
    """update offers to refresh ~/.claude/agents/*.md from the engine's shipped
    versions (via onboarding.stale_claude_agents / the `setup` command's agent
    step); --yes alone never writes them."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.engine = self.tmp / "engine"
        _write(self.engine / "tools" / "claude-agents" / "worker-low.md", "content")
        self.home = self.tmp / "home"
        (self.home / ".claude").mkdir(parents=True)
        home = mock.patch.object(update.Path, "home", return_value=self.home)
        home.start()
        self.addCleanup(home.stop)

    def _run(self, stale=("worker-low.md",), interactive=False, answer="", **kw):
        fake_onboarding = types.SimpleNamespace(stale_claude_agents=lambda dest_dir, data_dir=None: list(stale))
        done = subprocess.CompletedProcess(args=[], returncode=0, stdout="  updated: x\n", stderr="")
        with mock.patch.dict(sys.modules, {"onboarding": fake_onboarding}), \
             mock.patch("update.run_step", return_value=done) as m, \
             mock.patch.object(update.g, "stdin_is_interactive", return_value=interactive), \
             mock.patch("builtins.input", return_value=answer), redirect_stdout(StringIO()) as buf:
            update._agents_step(self.engine, self.tmp / "data", Args(**kw))
        return [c.args[2] for c in m.call_args_list], buf.getvalue()

    def test_yes_alone_only_prints_the_command(self):
        calls, out = self._run(yes=True)
        self.assertEqual(calls, [])
        self.assertIn("worker-low.md", out)
        self.assertIn("rerun update with --agents", out)

    def test_interactive_yes_refreshes(self):
        calls, out = self._run(interactive=True, answer="y")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], "setup")
        self.assertIn("--no-routing", calls[0])
        self.assertIn("updated: x", out)

    def test_interactive_no_does_not_refresh(self):
        calls, _ = self._run(interactive=True, answer="n")
        self.assertEqual(calls, [])

    def test_flag_refreshes_without_asking(self):
        calls, _ = self._run(yes=True, agents=True)
        self.assertEqual(len(calls), 1)

    def test_new_design_agent_files_are_offered(self):
        calls, out = self._run(stale=("worker-design-verify.md", "worker-design.md"), yes=True)
        self.assertEqual(calls, [])
        self.assertIn("worker-design.md", out)
        self.assertIn("worker-design-verify.md", out)
        calls, _ = self._run(stale=("worker-design.md",), yes=True, agents=True)
        self.assertEqual(len(calls), 1)

    def test_quiet_when_already_current(self):
        calls, out = self._run(stale=(), agents=True)
        self.assertEqual(calls, [])
        self.assertEqual(out, "")

    def test_skipped_without_claude_code_or_shipped_agent_files(self):
        shutil.rmtree(self.home / ".claude")
        calls, _ = self._run(agents=True)
        self.assertEqual(calls, [])
        (self.home / ".claude").mkdir()
        shutil.rmtree(self.engine / "tools" / "claude-agents")
        calls, _ = self._run(agents=True)
        self.assertEqual(calls, [])

    def test_skipped_when_onboarding_module_unavailable(self):
        with mock.patch.dict(sys.modules, {"onboarding": None}), \
             mock.patch("update.run_step") as m, redirect_stdout(StringIO()):
            update._agents_step(self.engine, self.tmp / "data", Args(yes=True, agents=True))
        m.assert_not_called()


class TestUpdateCodexAgents(unittest.TestCase):
    """update also refreshes <CODEX_HOME>/agents/worker-*.toml that are missing or
    an unedited earlier version, with the same consent rules as the Claude files."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.engine = self.tmp / "engine"
        _write(self.engine / "tools" / "codex-agents" / "worker-low.toml", "content")

    def _run(self, stale=("worker-low.toml",), interactive=False, answer="", **kw):
        fake = types.SimpleNamespace(refreshable_workers=lambda: list(stale))
        done = subprocess.CompletedProcess(args=[], returncode=0, stdout="  updated worker: x\n", stderr="")
        with mock.patch.dict(sys.modules, {"codex_hooks": fake}),              mock.patch("update.run_step", return_value=done) as m,              mock.patch.object(update.g, "stdin_is_interactive", return_value=interactive),              mock.patch("builtins.input", return_value=answer), redirect_stdout(StringIO()) as buf:
            update._codex_agents_step(self.engine, self.tmp / "data", Args(**kw))
        return [c.args[2] for c in m.call_args_list], buf.getvalue()

    def test_yes_alone_only_prints_the_command(self):
        calls, out = self._run(yes=True)
        self.assertEqual(calls, [])
        self.assertIn("worker-low.toml", out)
        self.assertIn("rerun update with --agents", out)

    def test_interactive_yes_refreshes_workers_only(self):
        calls, out = self._run(interactive=True, answer="y")
        self.assertEqual(calls, [["codex-hooks", "--install", "--agents-only"]])
        self.assertIn("updated worker: x", out)

    def test_interactive_no_does_not_refresh(self):
        calls, _ = self._run(interactive=True, answer="n")
        self.assertEqual(calls, [])

    def test_flag_refreshes_without_asking(self):
        calls, _ = self._run(yes=True, agents=True)
        self.assertEqual(len(calls), 1)

    def test_quiet_when_nothing_to_refresh(self):
        calls, out = self._run(stale=(), agents=True)
        self.assertEqual(calls, [])
        self.assertEqual(out, "")

    def test_skipped_without_shipped_codex_agents_or_module(self):
        shutil.rmtree(self.engine / "tools" / "codex-agents")
        calls, _ = self._run(agents=True)
        self.assertEqual(calls, [])
        _write(self.engine / "tools" / "codex-agents" / "worker-low.toml", "content")
        with mock.patch.dict(sys.modules, {"codex_hooks": None}),              mock.patch("update.run_step") as m, redirect_stdout(StringIO()):
            update._codex_agents_step(self.engine, self.tmp / "data", Args(yes=True, agents=True))
        m.assert_not_called()

    def test_agents_step_runs_both(self):
        with mock.patch("update._claude_agents_step") as c,              mock.patch("update._codex_agents_step") as x:
            update._agents_step(self.engine, self.tmp / "data", Args(yes=True))
        c.assert_called_once()
        x.assert_called_once()


class TestUpdateRunsAgentsStep(UpdateTestCase):
    def test_called_after_a_successful_upgrade(self):
        fake_ok = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
        with mock.patch("update.run_step", return_value=fake_ok), \
             mock.patch("update._agents_step") as step, redirect_stdout(StringIO()):
            update.cmd_update(Args(to="v0.2.0", yes=True))
        step.assert_called_once()

    def test_not_called_when_a_step_fails(self):
        fake_fail = subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr="boom")
        with mock.patch("update.run_step", return_value=fake_fail), \
             mock.patch("update._agents_step") as step, redirect_stdout(StringIO()):
            with self.assertRaises(SystemExit):
                update.cmd_update(Args(to="v0.2.0", yes=True))
        step.assert_not_called()

    def test_called_when_already_up_to_date(self):
        self.checkout("v0.10.0")
        self.set_version("0.10.0")
        with mock.patch("update._agents_step") as step, redirect_stdout(StringIO()):
            update.cmd_update(Args(yes=True))
        step.assert_called_once()
