"""Branch guard for the data repo, the `context` action line and `stats --since`.

- `commit_own_files` skips (files stay written) when the data repo's main checkout is
  not on its default branch; `context` warns without spawning git; `doctor` says
  whether the branch is merged.
- `context` prints a plain ACTION REQUIRED line just before the reinforce hint for projects without notes.
- `stats` closure ratio honors --since/--until.

Temp folders and temp git repos only.
"""
from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from argparse import Namespace
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))  # tests/ for bare sibling imports
import _isolation  # noqa: F401  (scrubs VAULT_DATA and friends)

sys.modules.setdefault("winreg", types.SimpleNamespace(
    HKEY_CURRENT_USER=None, OpenKey=lambda *a: (_ for _ in ()).throw(OSError("no registry"))))

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = REPO_ROOT / "tools"
sys.path.insert(0, str(TOOLS_DIR))
_spec = importlib.util.spec_from_file_location("graph_branch_guard", TOOLS_DIR / "graph.py")
graph = importlib.util.module_from_spec(_spec)
sys.modules["graph_branch_guard"] = graph
_spec.loader.exec_module(graph)
_ob_spec = importlib.util.spec_from_file_location("onboarding_branch_guard",
                                                  TOOLS_DIR / "onboarding.py")
onboarding = importlib.util.module_from_spec(_ob_spec)
_ob_spec.loader.exec_module(onboarding)
GRAPH_PATH = TOOLS_DIR / "graph.py"


def git(args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True,
                          encoding="utf-8", check=True)


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def make_repo(root: Path, branch: str = "main") -> None:
    root.mkdir(parents=True, exist_ok=True)
    git(["init", "-q", "-b", branch], root)
    for key, value in (("user.email", "tester@example.com"), ("user.name", "Test Runner"),
                       ("commit.gpgsign", "false"), ("core.autocrlf", "false")):
        git(["config", key, value], root)
    write(root / "README.md", "vault\n")
    git(["add", "-A"], root)
    git(["commit", "-q", "-m", "initial"], root)


class RepoCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.data = self.tmp / "data"
        make_repo(self.data)

    def head(self) -> str:
        return git(["rev-parse", "HEAD"], self.data).stdout.strip()


class TestCommitOnBranches(RepoCase):
    def test_skipped_with_one_warning_on_a_feature_branch(self):
        git(["checkout", "-q", "-b", "feature/old"], self.data)
        write(self.data / "vault.config.json", "{}\n")
        before = self.head()
        outcome = graph.commit_own_files(self.data, ["vault.config.json"], "chore: x")
        self.assertEqual(outcome[0], "skipped")
        self.assertEqual(self.head(), before)
        self.assertTrue((self.data / "vault.config.json").exists())
        out = StringIO()
        with redirect_stdout(out):
            graph.report_commit(self.data, ["vault.config.json"], outcome)
        text = out.getvalue()
        self.assertEqual(len(text.strip().splitlines()), 1)
        for needle in ("feature/old", "'main'", "switch main", "pull"):
            self.assertIn(needle, text)

    def test_files_are_committed_after_switching_back(self):
        git(["checkout", "-q", "-b", "feature/old"], self.data)
        write(self.data / "vault.config.json", "{}\n")
        self.assertEqual(graph.commit_own_files(self.data, ["vault.config.json"], "chore: x")[0],
                         "skipped")
        git(["checkout", "-q", "main"], self.data)
        self.assertEqual(graph.commit_own_files(self.data, ["vault.config.json"], "chore: x"),
                         ("committed", "chore: x"))

    def test_nothing_to_commit_stays_unchanged_on_a_feature_branch(self):
        git(["checkout", "-q", "-b", "feature/old"], self.data)
        self.assertEqual(graph.commit_own_files(self.data, ["README.md"], "chore: x"),
                         ("unchanged", ""))

    def test_commits_on_the_default_branch_without_a_remote(self):
        write(self.data / "vault.config.json", "{}\n")
        self.assertEqual(git(["remote"], self.data).stdout.strip(), "")
        self.assertEqual(graph.commit_own_files(self.data, ["vault.config.json"], "chore: x")[0],
                         "committed")

    def test_detached_head_is_skipped(self):
        git(["checkout", "-q", "--detach"], self.data)
        write(self.data / "vault.config.json", "{}\n")
        status, detail = graph.commit_own_files(self.data, ["vault.config.json"], "chore: x")
        self.assertEqual(status, "skipped")
        self.assertIn("detached HEAD", detail)

    def test_linked_worktree_commits_as_before(self):
        work = self.tmp / "wt"
        git(["worktree", "add", "-q", "-b", "side", str(work)], self.data)
        self.assertTrue((work / ".git").is_file())
        write(work / "vault.config.json", "{}\n")
        self.assertEqual(graph.commit_own_files(work, ["vault.config.json"], "chore: x")[0],
                         "committed")

    def test_origin_head_names_the_default_branch(self):
        # A clone whose default is `develop`: being on main is then off-default.
        remote = self.tmp / "remote.git"
        git(["init", "-q", "--bare", "-b", "develop", str(remote)], self.tmp)
        git(["checkout", "-q", "-b", "develop"], self.data)
        git(["remote", "add", "origin", str(remote)], self.data)
        git(["push", "-q", "origin", "develop"], self.data)
        git(["remote", "set-head", "origin", "develop"], self.data)
        self.assertEqual(graph.checkout_branch_state(self.data), ("develop", "develop"))
        git(["checkout", "-q", "main"], self.data)
        self.assertEqual(graph.checkout_branch_state(self.data), ("main", "develop"))

    def test_not_a_git_repo_behaves_as_before(self):
        plain = self.tmp / "plain"
        write(plain / "a.json", "{}\n")
        self.assertIsNone(graph.checkout_branch_state(plain))
        status, detail = graph.commit_own_files(plain, ["a.json"], "chore: x")
        self.assertEqual((status, "not a git repo" in detail), ("skipped", True))

    def test_master_only_repo_without_a_remote_is_not_guarded(self):
        old = self.tmp / "old"
        make_repo(old, branch="master")
        self.assertIsNone(graph.checkout_branch_state(old))


class TestContextBranchWarning(RepoCase):
    def run_context(self, no_log=True):
        engine = self.tmp / "engine"
        engine.mkdir(exist_ok=True)
        paths = graph.Paths(engine, self.data)
        args = Namespace(text="", seed=[], threshold=graph.DEFAULT_THRESHOLD,
                         depth=graph.DEFAULT_DEPTH, json=False, no_semantic=True,
                         project=None, no_project=True, core=False,
                         budget=graph.DEFAULT_BUDGET, no_log=no_log)
        out = StringIO()
        with mock.patch.object(graph, "default_paths", return_value=paths), \
             mock.patch("pathlib.Path.home", return_value=self.tmp / "home"), \
             redirect_stdout(out):
            graph.cmd_query(args, content=True)
        return out.getvalue()

    def test_warns_without_spawning_any_process(self):
        git(["checkout", "-q", "-b", "feature/old"], self.data)
        with mock.patch("subprocess.run", side_effect=AssertionError("spawned git")), \
             mock.patch("subprocess.Popen", side_effect=AssertionError("spawned git")):
            out = self.run_context()
        self.assertIn("WARNING: the data repo is on branch 'feature/old'", out)
        self.assertIn("'main'", out)
        self.assertIn("switch main", out)

    def test_silent_on_the_default_branch(self):
        self.assertNotIn("WARNING", self.run_context())


class TestDoctorBranchCheck(RepoCase):
    def with_origin(self):
        remote = self.tmp / "remote.git"
        git(["init", "-q", "--bare", "-b", "main", str(remote)], self.tmp)
        git(["remote", "add", "origin", str(remote)], self.data)
        git(["push", "-q", "origin", "main"], self.data)
        git(["fetch", "-q", "origin"], self.data)

    def test_default_branch_is_silent(self):
        self.assertEqual(onboarding._branch_checks(self.data), [])

    def test_merged_branch_suggests_switching_back(self):
        self.with_origin()
        git(["checkout", "-q", "-b", "feature/old"], self.data)
        ((level, msg),) = onboarding._branch_checks(self.data)
        self.assertEqual(level, "WARN")
        self.assertIn("already merged into origin/main", msg)
        self.assertIn("switch main", msg)

    def test_unmerged_branch_says_so(self):
        self.with_origin()
        git(["checkout", "-q", "-b", "feature/work"], self.data)
        write(self.data / "x.md", "x\n")
        git(["add", "-A"], self.data)
        git(["commit", "-q", "-m", "work"], self.data)
        ((_level, msg),) = onboarding._branch_checks(self.data)
        self.assertIn("NOT merged into origin/main (1 commit(s)", msg)

    def test_no_remote_cannot_tell(self):
        git(["checkout", "-q", "-b", "feature/old"], self.data)
        ((_level, msg),) = onboarding._branch_checks(self.data)
        self.assertIn("Cannot tell whether it is merged", msg)


class TestActionLine(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.engine = self.tmp / "dev" / "vault-engine"
        self.data = self.tmp / "dev" / "vault-data"
        self.project_dir = self.tmp / "dev" / "example-project"
        for d in (self.engine, self.data, self.project_dir):
            d.mkdir(parents=True, exist_ok=True)
        self.paths = graph.Paths(self.engine, self.data)
        write(self.data / "standards" / "a.md",
              "---\ntitle: A\ncore: true\n---\nSome rule about rules.\n")
        self.discovery = importlib.import_module("discovery")

    def context(self, cwd: Path, **kw):
        args = Namespace(text="", seed=[], threshold=graph.DEFAULT_THRESHOLD,
                         depth=graph.DEFAULT_DEPTH, json=False, no_semantic=True,
                         project=None, no_project=False, core=False,
                         budget=graph.DEFAULT_BUDGET, no_log=False)
        for k, v in kw.items():
            setattr(args, k, v)
        out = StringIO()
        with mock.patch.object(graph, "default_paths", return_value=self.paths), \
             mock.patch("pathlib.Path.cwd", return_value=cwd), \
             mock.patch("pathlib.Path.home", return_value=self.tmp / "home"), \
             redirect_stdout(out):
            graph.cmd_query(args, content=True)
        return out.getvalue()

    def action_line(self, out):
        lines = out.rstrip("\n").splitlines()
        self.assertTrue(lines[-1].startswith("<!-- when done"), lines[-1])
        return lines[-2]

    def test_single_project_line_precedes_hint_plain_and_skippable(self):
        out = self.context(self.project_dir)
        lines = [None, self.action_line(out)]
        self.assertTrue(lines[-1].startswith("ACTION REQUIRED: example-project has no vault notes."))
        self.assertIn(f'python "{GRAPH_PATH}" projects --ask', lines[-1])
        self.assertIn("projects --skip example-project", lines[-1])
        self.assertFalse(lines[-1].startswith("<!--"))
        self.assertGreater(out.index("reinforce"), out.index("ACTION REQUIRED"))
        self.discovery.set_skip_list(self.paths, ["example-project"])
        self.assertNotIn("ACTION REQUIRED", self.context(self.project_dir))

    def test_parent_folder_line_precedes_hint_plain_and_skippable(self):
        other = self.tmp / "dev" / "other-project"
        other.mkdir()
        make_repo(other)
        self.discovery.load_cached(self.paths, refresh=True)
        out = self.context(self.tmp)
        lines = [None, self.action_line(out)]
        self.assertTrue(lines[-1].startswith("ACTION REQUIRED: 1 discovered projects have no "
                                             "vault notes (other-project)."))
        self.assertIn("projects --ask", lines[-1])
        self.assertGreater(out.index("reinforce"), out.index("ACTION REQUIRED"))
        self.discovery.set_skip_list(self.paths, ["other-project"])
        self.assertNotIn("ACTION REQUIRED", self.context(self.tmp))

    def test_hint_is_last_line_with_warning_and_action_line(self):
        make_repo(self.data)
        git(["checkout", "-q", "-b", "feature/old"], self.data)
        out = self.context(self.project_dir)
        lines = out.rstrip("\n").splitlines()
        self.assertTrue(lines[-1].startswith("<!-- when done"), lines[-1])
        self.assertTrue(lines[-2].startswith("ACTION REQUIRED"), lines[-2])
        self.assertTrue(lines[-3].startswith("WARNING: the data repo is on branch"), lines[-3])

    def test_line_survives_when_no_notes_match(self):
        (self.data / "standards" / "a.md").unlink()
        out = self.context(self.project_dir, no_log=True)
        self.assertEqual(out.rstrip("\n").splitlines()[-1][:15], "ACTION REQUIRED")


class TestStatsWindow(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.paths = graph.Paths(self.tmp / "engine", self.tmp / "data")
        log = self.paths.data / ".graph" / "usage.log"
        log.parent.mkdir(parents=True)
        events = [
            {"ts": "2026-01-05T10:00:00", "event": "context", "task": "old1", "agent": "claude"},
            {"ts": "2026-01-06T10:00:00", "event": "reinforce", "task": "old1", "notes": []},
            {"ts": "2026-02-10T10:00:00", "event": "context", "task": "new1", "agent": "claude"},
            {"ts": "2026-02-10T11:00:00", "event": "reinforce", "task": "new1", "notes": []},
            {"ts": "2026-02-11T10:00:00", "event": "context", "task": "new2", "agent": "codex"},
            {"ts": "2026-03-01T10:00:00", "event": "context", "task": "late", "agent": "claude"},
            # closed after the window it was opened in
            {"ts": "2026-03-05T10:00:00", "event": "reinforce", "task": "late", "notes": []},
        ]
        log.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")

    def stats(self, **kw) -> str:
        args = Namespace(no_transcripts=True, tokens=False, retrieval=False, json=False,
                         since=None, until=None)
        for k, v in kw.items():
            setattr(args, k, v)
        out = StringIO()
        with mock.patch.object(graph, "default_paths", return_value=self.paths), \
             redirect_stdout(out):
            graph.cmd_stats(args)
        return out.getvalue()

    def test_without_window_counts_everything(self):
        out = self.stats()
        self.assertIn("context calls:       4", out)
        self.assertIn("closed by reinforce: 3 (75%)", out)

    def test_since_drops_older_calls(self):
        out = self.stats(since="2026-02-01")
        self.assertIn("context calls:       3", out)
        self.assertIn("closed by reinforce: 2 (67%)", out)
        self.assertIn("claude", out)

    def test_until_and_since_with_a_later_reinforce_closing_the_call(self):
        out = self.stats(since="2026-02-01", until="2026-03-01")
        self.assertIn("context calls:       3", out)
        self.assertIn("closed by reinforce: 2 (67%)", out)
        out = self.stats(since="2026-03-01")
        self.assertIn("context calls:       1", out)
        self.assertIn("closed by reinforce: 1 (100%)", out)  # the reinforce is after the window

    def test_per_agent_lines_follow_the_window(self):
        out = self.stats(since="2026-02-11", until="2026-02-28")
        self.assertIn("context calls:       1", out)
        self.assertIn("codex", out)
        self.assertNotIn("claude              ", out)

    def test_json_follows_the_window(self):
        data = json.loads(self.stats(since="2026-02-01", json=True))
        self.assertEqual((data["context_calls"], data["closed_by_reinforce"]), (3, 2))


if __name__ == "__main__":
    unittest.main()
