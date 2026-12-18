"""Folder -> project mapping (`project_map`), `also`, `entry: true`, the required set
limited to active projects, the short omitted line, `machine --map` and the doctor check.

Example names only (group/app, demo, other): nothing here belongs to a real computer."""
from __future__ import annotations

import importlib.util
import io
import json
import ntpath
import os
import posixpath
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from argparse import Namespace
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

for _var in ("VAULT_DATA", "VAULT_HOME", "CLAUDE_CONFIG_DIR", "VAULT_MACHINE"):
    os.environ.pop(_var, None)


def _no_registry(*_args):
    raise OSError("tests never read the real registry")


sys.modules["winreg"] = types.SimpleNamespace(HKEY_CURRENT_USER=None, OpenKey=_no_registry)

REPO_ROOT = Path(__file__).resolve().parent.parent
GRAPH_PATH = REPO_ROOT / "tools" / "graph.py"
_spec = importlib.util.spec_from_file_location("graph", GRAPH_PATH)
graph = importlib.util.module_from_spec(_spec)
sys.modules["graph"] = graph
_spec.loader.exec_module(graph)
sys.path.insert(0, str(REPO_ROOT / "tools"))
import onboarding  # noqa: E402


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def note_text(title: str, body: str = "text", front: str = "") -> str:
    return f"---\n{front}---\n# {title}\n\n{body}\n"


class _Vault(unittest.TestCase):
    """tmp/dev holds the engine, the data repo and the projects (the default root)."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.dev = self.tmp / "dev"
        self.engine, self.data = self.dev / "vault-engine", self.dev / "vault-data"
        for d in (self.engine, self.data):
            d.mkdir(parents=True)
        self.paths = graph.Paths(self.engine, self.data)

    def shared_map(self, mapping: dict) -> None:
        write(self.data / "vault.config.json", json.dumps({"project_map": mapping}))

    def machine_map(self, mapping: dict, **extra) -> None:
        write(self.data / ".graph" / "machine.json",
              json.dumps({"project_map": mapping, **extra}))

    def note(self, nid: str, body: str = "text", front: str = "") -> None:
        write(self.data / f"{nid}.md", note_text(nid, body, front))

    def context(self, cwd: Path | None = None, **overrides) -> str:
        args = Namespace(text="", seed=[], threshold=graph.DEFAULT_THRESHOLD,
                         depth=graph.DEFAULT_DEPTH, json=False, no_semantic=True,
                         project=None, no_project=False, core=False,
                         budget=1_000_000, no_log=True)
        for key, value in overrides.items():
            setattr(args, key, value)
        out = io.StringIO()
        with mock.patch.object(graph, "default_paths", return_value=self.paths), \
             mock.patch("pathlib.Path.cwd", return_value=cwd or self.dev), \
             mock.patch("pathlib.Path.home", return_value=self.tmp / "home"), \
             redirect_stdout(out), redirect_stderr(io.StringIO()):
            graph.cmd_query(args, content=True)
        return out.getvalue()

    def last_event(self) -> dict:
        lines = (self.data / ".graph" / "usage.log").read_text(encoding="utf-8").splitlines()
        return [json.loads(x) for x in lines if '"event": "context"' in x][-1]


class TestPrefixHelper(unittest.TestCase):
    def test_longest_folder_wins(self):
        folders = ["/dev/group", "/dev/group/app"]
        self.assertEqual(graph.longest_prefix_match(
            "/dev/group/app/src", folders, posixpath.normcase, "/"), "/dev/group/app")
        self.assertEqual(graph.longest_prefix_match(
            "/dev/group/other", folders, posixpath.normcase, "/"), "/dev/group")

    def test_equal_folder_matches_but_sibling_with_same_prefix_does_not(self):
        self.assertEqual(graph.longest_prefix_match(
            "/dev/group/app", ["/dev/group/app"], posixpath.normcase, "/"), "/dev/group/app")
        self.assertIsNone(graph.longest_prefix_match(
            "/dev/group/application", ["/dev/group/app"], posixpath.normcase, "/"))

    def test_windows_paths_ignore_case_and_slash_style(self):
        self.assertEqual(graph.longest_prefix_match(
            "C:\\Dev\\Group\\APP\\src", ["c:/dev/group/app", "c:/dev"], ntpath.normcase, "\\"),
            "c:/dev/group/app")

    def test_posix_paths_are_case_sensitive(self):
        self.assertIsNone(graph.longest_prefix_match(
            "/dev/Group/app", ["/dev/group"], posixpath.normcase, "/"))


class TestResolve(_Vault):
    def test_nested_folder_maps_before_the_first_folder_rule(self):
        (self.dev / "group" / "app" / "src").mkdir(parents=True)
        self.assertEqual(graph.resolve_project(self.dev / "group" / "app" / "src", self.paths),
                         ("group", [], "root"))
        self.shared_map({"group/app": "demo"})
        self.assertEqual(graph.resolve_project(self.dev / "group" / "app" / "src", self.paths),
                         ("demo", [], "map"))
        self.assertEqual(graph.detect_project(self.dev / "group" / "app", self.paths), "demo")
        # a sibling folder is still the old first-folder rule
        (self.dev / "group" / "lib").mkdir()
        self.assertEqual(graph.resolve_project(self.dev / "group" / "lib", self.paths),
                         ("group", [], "root"))

    def test_longest_mapped_folder_wins(self):
        (self.dev / "group" / "app").mkdir(parents=True)
        self.shared_map({"group": "other", "group/app": "demo"})
        self.assertEqual(graph.detect_project(self.dev / "group" / "app", self.paths), "demo")
        self.assertEqual(graph.detect_project(self.dev / "group", self.paths), "other")

    def test_machine_json_overrides_shared_config_for_the_same_folder(self):
        (self.dev / "group" / "app").mkdir(parents=True)
        self.shared_map({"group/app": "demo"})
        self.machine_map({"group/app": {"project": "other", "also": ["demo", "third"]}})
        self.assertEqual(graph.resolve_project(self.dev / "group" / "app", self.paths),
                         ("other", ["demo"], "map"))

    def test_machine_json_accepts_an_absolute_folder(self):
        outside = self.tmp / "elsewhere" / "app"
        outside.mkdir(parents=True)
        self.machine_map({str(outside): "demo"})
        self.assertEqual(graph.resolve_project(outside, self.paths), ("demo", [], "map"))

    def test_malformed_entries_are_ignored(self):
        (self.dev / "group" / "app").mkdir(parents=True)
        self.shared_map({"group/app": {"also": ["demo"]}, "group": 7, "": "demo",
                         "x": "a/b"})
        self.assertEqual(graph.resolve_project(self.dev / "group" / "app", self.paths),
                         ("group", [], "root"))

    def test_engine_folder_is_still_excluded_first(self):
        self.shared_map({"vault-engine": "demo"})
        self.assertEqual(graph.resolve_project(self.engine, self.paths), (None, [], "none"))

    def test_nothing_matches(self):
        self.assertEqual(graph.resolve_project(self.tmp, self.paths), (None, [], "none"))


class TestWorktree(_Vault):
    def setUp(self):
        super().setUp()
        self.main = self.dev / "main-repo"
        self.gitdir = self.main / ".git" / "worktrees" / "wt"
        self.gitdir.mkdir(parents=True)
        self.wt = self.tmp / "elsewhere" / "wt"
        (self.wt / "src").mkdir(parents=True)
        fail = mock.patch("subprocess.run", side_effect=AssertionError("no subprocess"))
        fail.start()
        self.addCleanup(fail.stop)
        for name in ("Popen", "check_output"):
            patcher = mock.patch.object(subprocess, name,
                                        side_effect=AssertionError("no subprocess"))
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_worktree_resolves_through_the_main_repo(self):
        write(self.wt / ".git", f"gitdir: {self.gitdir}\n")
        self.assertEqual(graph.resolve_project(self.wt / "src", self.paths),
                         ("main-repo", [], "root"))

    def test_relative_gitdir_resolves_against_the_folder_with_the_file(self):
        rel = os.path.relpath(self.gitdir, self.wt)
        write(self.wt / ".git", f"gitdir: {rel}\n")
        self.assertEqual(graph.detect_project(self.wt, self.paths), "main-repo")

    def test_main_repo_map_applies_to_its_worktrees(self):
        write(self.wt / ".git", f"gitdir: {self.gitdir}\n")
        self.shared_map({"main-repo": {"project": "demo", "also": ["other"]}})
        self.assertEqual(graph.resolve_project(self.wt, self.paths), ("demo", ["other"], "map"))

    def test_a_submodule_style_gitdir_or_a_git_folder_is_not_a_worktree(self):
        write(self.wt / ".git", f"gitdir: {self.main / '.git' / 'modules' / 'x'}\n")
        self.assertIsNone(graph.detect_project(self.wt, self.paths))
        shutil.rmtree(self.wt)
        (self.wt / ".git").mkdir(parents=True)
        self.assertIsNone(graph.detect_project(self.wt, self.paths))


class TestEntryHelper(unittest.TestCase):
    def test_one_helper_decides(self):
        self.assertEqual(graph.project_entry("projects/demo/demo-status"), "demo")
        self.assertEqual(graph.project_entry("projects/demo/demo-overview"), "demo")
        self.assertIsNone(graph.project_entry("projects/other/demo-status"))
        self.assertIsNone(graph.project_entry("notes/demo-status"))
        self.assertIsNone(graph.project_entry("projects/demo/guide"))
        self.assertEqual(graph.project_entry("projects/demo/guide", {"entry": True}), "demo")
        self.assertIsNone(graph.project_entry("projects/demo/guide", {"entry": "no"}))
        self.assertIsNone(graph.project_entry("guide", {"entry": True}))
        self.assertTrue(graph.is_project_entry("projects/demo/guide", {"entry": True}))

    def test_frontmatter_boolean_is_parsed(self):
        meta, _ = graph.parse_frontmatter("---\nentry: true\n---\n# x\n")
        self.assertEqual(graph.project_entry("projects/demo/x", meta), "demo")


class TestLint(_Vault):
    def lint(self) -> str:
        out = io.StringIO()
        with redirect_stdout(out), self.assertRaises(SystemExit):
            graph.cmd_lint(None, self.paths)
        return out.getvalue()

    def test_entry_true_note_is_held_to_max_entry_chars(self):
        self.note("projects/demo/guide", "word " * 1500, "entry: true\n")
        self.note("projects/demo/long-history", "word " * 1500)
        out = self.lint()
        self.assertIn("ERROR  projects/demo/guide: project entry note has", out)
        self.assertNotIn("long-history: project entry note", out)

    def test_entry_notes_over_ten_kilobytes_together_warn(self):
        for nid in ("demo-status", "demo-overview", "guide"):
            front = "entry: true\n" if nid == "guide" else ""
            self.note(f"projects/demo/{nid}", "ö" * 1800, front)
        out = self.lint()
        self.assertNotIn("ERROR", out)
        self.assertIn(f"WARN   projects/demo: entry notes total", out)
        self.assertIn("bytes", out)

    def test_small_entry_notes_do_not_warn(self):
        self.note("projects/demo/demo-status", "small")
        self.assertNotIn("entry notes total", self.lint())


class TestContext(_Vault):
    def test_also_seeds_only_the_entry_notes_of_the_other_project(self):
        self.note("projects/demo/demo-status")
        self.note("projects/demo/demo-extra")
        self.note("projects/other/other-status")
        self.note("projects/other/guide", front="entry: true\n")
        self.note("projects/other/other-misc")
        out = self.context(project="demo", also="other", json=True)
        activation = {r["id"]: r["activation"] for r in json.loads(out)}
        for nid in ("projects/other/other-status", "projects/other/guide",
                    "projects/demo/demo-status"):
            self.assertEqual(activation[nid], 1.0, nid)
        self.assertIn("projects/demo/demo-extra", activation)
        self.assertNotIn("projects/other/other-misc", activation)

    def test_map_supplies_the_also_project_and_the_flag_skips_the_map(self):
        (self.dev / "group" / "app").mkdir(parents=True)
        self.shared_map({"group/app": {"project": "demo", "also": ["other"]}})
        self.note("projects/demo/demo-status")
        self.note("projects/other/other-status")
        out = self.context(cwd=self.dev / "group" / "app")
        self.assertIn("projects/other/other-status", out)
        out = self.context(cwd=self.dev / "group" / "app", project="demo")
        self.assertNotIn("projects/other/other-status", out)
        self.assertIn("projects/demo/demo-status", out)

    def test_required_set_is_limited_to_the_active_projects(self):
        self.note("projects/demo/demo-status", "d" * 300)
        self.note("projects/other/other-status", "o" * 2000)
        tight = dict(seed=["projects/other/other-status"], budget=100)
        out = self.context(project="demo", **tight)
        self.assertIn("projects/demo/demo-status", out)
        self.assertNotIn("<!-- note: projects/other/other-status", out)
        self.assertRegex(out, r"omitted over budget: projects/other/other-status -->")
        out = self.context(project="other", **tight)
        self.assertIn("<!-- note: projects/other/other-status", out)
        out = self.context(project="demo", also="other", **tight)
        self.assertIn("<!-- note: projects/other/other-status", out)
        out = self.context(no_project=True, **tight)
        self.assertNotIn("<!-- note: projects/demo/demo-status", out)
        self.assertNotIn("<!-- note: projects/other/other-status", out)

    def test_entry_true_note_is_required_for_its_project(self):
        self.note("projects/demo/guide", "g" * 2000, "entry: true\n")
        self.note("projects/demo/plain", "p" * 2000)
        out = self.context(project="demo", budget=100)
        self.assertIn("<!-- note: projects/demo/guide", out)
        self.assertNotIn("<!-- note: projects/demo/plain", out)

    def omitted_line(self, count: int) -> str:
        ids = [f"t{i:02d}" for i in range(count)]
        for nid in ids:
            self.note(nid, "x" * 3000)
        out = self.context(seed=ids, budget=100, no_project=True)
        lines = [x for x in out.splitlines() if x.startswith("<!-- omitted over budget")]
        self.assertEqual(len(lines), 1)
        return lines[0]

    def test_omitted_line_names_eight_and_counts_the_rest(self):
        line = self.omitted_line(10)
        self.assertEqual(line, "<!-- omitted over budget: t00, t01, t02, t03, t04, t05, "
                               "t06, t07 (+2 more) -->")

    def test_omitted_line_has_no_suffix_at_eight_or_fewer(self):
        self.assertEqual(self.omitted_line(8), "<!-- omitted over budget: t00, t01, t02, "
                                               "t03, t04, t05, t06, t07 -->")

    def test_usage_log_still_has_the_full_omitted_list_and_the_cap_line_is_unchanged(self):
        ids = [f"t{i:02d}" for i in range(10)]
        for nid in ids:
            self.note(nid, "x" * 3000)
        out = self.context(seed=ids, budget=100, no_project=True, no_log=False)
        self.assertEqual(self.last_event()["omitted"], ids)
        self.assertNotIn("omitted over output cap", out)
        self.assertIn("(+2 more)", out)

    def test_no_notes_warning_mentions_machine_map(self):
        out = self.context(project="demo")
        self.assertIn("ACTION REQUIRED: demo has no vault notes", out)
        self.assertIn("projects --ask", out)
        self.assertIn("machine --map <folder>=demo", out)


class TestLog(_Vault):
    def test_event_records_project_also_and_source_but_never_a_path(self):
        (self.dev / "group" / "app").mkdir(parents=True)
        self.shared_map({"group/app": {"project": "demo", "also": ["other"]}})
        self.note("projects/demo/demo-status")
        self.note("core-a", front="core: true\n")  # context logs only when something loads
        cases = [
            (dict(cwd=self.dev / "group" / "app"), ("demo", ["other"], "map")),
            (dict(cwd=self.dev / "plain" / "x"), ("plain", [], "root")),
            (dict(project="demo", also="other"), ("demo", ["other"], "flag")),
            (dict(no_project=True), (None, [], "none")),
            (dict(cwd=self.tmp), (None, [], "none")),
        ]
        for kwargs, expected in cases:
            self.context(no_log=False, **kwargs)
            event = self.last_event()
            self.assertEqual((event["project"], event["also"], event["project_source"]),
                             expected, kwargs)
        log = (self.data / ".graph" / "usage.log").read_text(encoding="utf-8")
        self.assertNotIn(str(self.tmp), log)
        self.assertNotIn(self.tmp.name, log)


class TestMachineMap(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.root = self.tmp / "code"
        (self.root / "group" / "app").mkdir(parents=True)
        self.outside = self.tmp / "elsewhere"
        self.outside.mkdir()
        self.data = self.tmp / "example-vault"
        self.data.mkdir()
        write(self.data / "AGENTS.md", "root\n")
        write(self.data / "vault.config.json", json.dumps({"keep": 1}))
        write(self.data / ".graph" / "machine.json", json.dumps(
            {"project_roots": [str(self.root)], "machine": "laptop"}))
        os.environ.pop("VAULT_MACHINE", None)

    def run_machine(self, **kw) -> str:
        args = dict(data=str(self.data), project_root=None, name=None)
        args.update(kw)
        out = io.StringIO()
        with redirect_stdout(out):
            onboarding.cmd_machine(Namespace(**args))
        return out.getvalue()

    def machine(self) -> dict:
        return json.loads((self.data / ".graph" / "machine.json").read_text(encoding="utf-8"))

    def shared(self) -> dict:
        return json.loads((self.data / "vault.config.json").read_text(encoding="utf-8"))

    def test_map_and_unmap_round_trip_in_machine_json(self):
        out = self.run_machine(map=[f"{self.root / 'group' / 'app'}=demo"])
        self.assertEqual(self.machine()["project_map"], {"group/app": "demo"})
        self.assertEqual(self.machine()["machine"], "laptop")
        self.assertEqual(self.shared(), {"keep": 1})
        self.assertIn("group/app -> demo", out)
        paths = graph.Paths(graph.ENGINE, self.data)
        self.assertEqual(graph.detect_project(self.root / "group" / "app", paths), "demo")
        out = self.run_machine(unmap=[str(self.root / "group" / "app")])
        self.assertNotIn("project_map", self.machine())
        self.assertEqual(self.machine()["project_roots"], [str(self.root)])
        self.assertEqual(graph.detect_project(self.root / "group" / "app", paths), "group")
        self.assertIn("(empty)", out)

    def test_also_makes_a_dict_value(self):
        self.run_machine(map=[f"{self.root / 'group' / 'app'}=demo"], also="other")
        self.assertEqual(self.machine()["project_map"],
                         {"group/app": {"project": "demo", "also": ["other"]}})
        self.assertIn("also other", self.run_machine())

    def test_shared_writes_vault_config_and_keeps_its_other_keys(self):
        self.run_machine(map=[f"{self.root / 'group' / 'app'}=demo"], shared=True)
        self.assertEqual(self.shared(), {"keep": 1, "project_map": {"group/app": "demo"}})
        self.assertNotIn("project_map", self.machine())
        self.run_machine(unmap=["group/app"], shared=True)
        self.assertEqual(self.shared(), {"keep": 1})

    def test_shared_outside_every_root_is_an_error_and_machine_keeps_an_absolute_key(self):
        with self.assertRaises(SystemExit), redirect_stdout(io.StringIO()):
            self.run_machine(map=[f"{self.outside}=demo"], shared=True)
        self.assertEqual(self.shared(), {"keep": 1})
        self.run_machine(map=[f"{self.outside}=demo"])
        self.assertEqual(self.machine()["project_map"], {str(self.outside): "demo"})

    def test_bad_specs_are_rejected(self):
        for spec in ("no-equals", f"{self.root}=a/b", "=demo"):
            with self.assertRaises(SystemExit), redirect_stdout(io.StringIO()):
                self.run_machine(map=[spec])
        with self.assertRaises(SystemExit), redirect_stdout(io.StringIO()):
            self.run_machine(also="other")

    def test_no_arguments_prints_the_current_map(self):
        self.run_machine(map=[f"{self.root / 'group' / 'app'}=demo"])
        self.assertIn("group/app -> demo  [.graph/machine.json]", self.run_machine())

    def test_argparse_accepts_the_new_flags(self):
        import argparse
        parser = argparse.ArgumentParser()
        onboarding.register(parser.add_subparsers(dest="command"))
        args = parser.parse_args(["machine", "--map", "a=demo", "--map", "b=other",
                                  "--also", "x", "--shared", "--unmap", "c"])
        self.assertEqual((args.map, args.unmap, args.also, args.shared),
                         (["a=demo", "b=other"], ["c"], "x", True))


class TestDoctorMap(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.root = self.tmp / "code"
        (self.root / "group" / "app").mkdir(parents=True)
        self.data = self.tmp / "example-data"
        write(self.data / "AGENTS.md", "root\n")
        write(self.data / "projects" / "demo" / "demo-status.md", note_text("demo status"))
        write(self.data / ".graph" / "machine.json", json.dumps({
            "project_roots": [str(self.root)],
            "project_map": {"group/app": {"project": "demo", "also": ["other"]},
                            "group/gone": "demo", "group/app/two": "ghost"}}))
        (self.root / "group" / "app" / "two").mkdir()

    def doctor(self) -> str:
        env = {"VAULT_ENGINE": str(graph.ENGINE), "VAULT_DATA": str(self.data),
               "PATH": os.environ.get("PATH", "")}
        with mock.patch.dict(os.environ, env, clear=True), \
             mock.patch("pathlib.Path.home", return_value=self.home), \
             mock.patch("onboarding.urllib.request.urlopen", side_effect=OSError("no ollama")), \
             redirect_stdout(io.StringIO()) as buf:
            with self.assertRaises(SystemExit):
                onboarding.cmd_doctor(Namespace())
        return buf.getvalue()

    def test_missing_folder_and_missing_project_are_flagged(self):
        out = self.doctor()
        self.assertIn("WARN project_map entry group/gone in .graph/machine.json: folder not "
                      "found", out)
        self.assertIn("project other has no notes under projects/other/", out)
        self.assertIn("project ghost has no notes under projects/ghost/", out)
        self.assertIn("machine --unmap group/gone", out)
        self.assertNotIn("entry group/app in .graph/machine.json: folder not found", out)
        self.assertNotIn("ACTION REQUIRED: demo has no vault notes", out)


if __name__ == "__main__":
    unittest.main()
