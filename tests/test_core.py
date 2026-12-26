"""Tests for the engine/data split in tools/graph.py.

Uses only tempfile-based directories; never touches the real engine's
defaults folder or any user's notes. Run with:
    python -m unittest discover -s tests -v
"""
from __future__ import annotations

import os
import importlib.util
import json
import shutil
import sys
import types
import tempfile
import unittest
from unittest import mock
from argparse import Namespace
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

# Never let a test reach the real user's data repo through the environment
# (a missing patch then fails loudly instead of writing into it).
for _var in ("VAULT_DATA", "VAULT_HOME", "CLAUDE_CONFIG_DIR"):
    os.environ.pop(_var, None)


# Nor through the Windows registry, where graph finds the VAULT_DATA that setup
# saved for the user: every test sees an empty HKCU\Environment instead.
def _no_registry(*_args):
    raise OSError("tests never read the real registry")


sys.modules["winreg"] = types.SimpleNamespace(HKEY_CURRENT_USER=None, OpenKey=_no_registry)
from unittest import mock

GRAPH_PATH = Path(__file__).resolve().parent.parent / "tools" / "graph.py"

# Load graph.py as a standalone module (not a package import) the same way the
# CLI runs it, and register it in sys.modules before exec so @dataclass can
# resolve its own module (needed on newer Pythons).
_spec = importlib.util.spec_from_file_location("graph", GRAPH_PATH)
graph = importlib.util.module_from_spec(_spec)
sys.modules["graph"] = graph
_spec.loader.exec_module(graph)


def write(path: Path, text: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def note(title: str, body: str = "", core: bool = False, extra: str = "") -> str:
    fm = "---\n"
    if core:
        fm += "core: true\n"
    fm += extra
    fm += "---\n"
    return f"{fm}# {title}\n{body}\n"


class TestSiblingModuleImport(unittest.TestCase):
    def test_file_loaded_graph_can_import_siblings(self):
        import subprocess
        code = (
            "import sys, importlib.util\n"
            "p = sys.argv[1]\n"
            "sys.path[:] = [x for x in sys.path if x and 'tools' not in x]\n"
            "spec = importlib.util.spec_from_file_location('graph', p)\n"
            "m = importlib.util.module_from_spec(spec)\n"
            "sys.modules['graph'] = m\n"
            "spec.loader.exec_module(m)\n"
            "import missed_notes\n"
        )
        r = subprocess.run([sys.executable, "-c", code, str(GRAPH_PATH)],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)


class TestDataDirResolution(unittest.TestCase):
    def test_vault_data_wins_over_vault_home(self):
        with mock.patch.dict("os.environ", {"VAULT_DATA": "/data/a", "VAULT_HOME": "/data/b"},
                             clear=True):
            self.assertEqual(graph.resolve_data_dir(), Path("/data/a").expanduser().resolve())

    def test_vault_home_fallback(self):
        with mock.patch.dict("os.environ", {"VAULT_HOME": "/data/b"}, clear=True):
            self.assertEqual(graph.resolve_data_dir(), Path("/data/b").expanduser().resolve())

    def test_missing_env_exits(self):
        with mock.patch.dict("os.environ", {}, clear=True):
            with self.assertRaises(SystemExit):
                graph.resolve_data_dir()

    def test_import_does_not_require_env(self):
        # The module was already imported above with no env vars guaranteed set;
        # reaching this line at all proves import time did not resolve VAULT_DATA.
        self.assertTrue(hasattr(graph, "ENGINE"))

    def _saved(self, values: dict):
        return mock.patch.object(graph, "user_env_var", side_effect=lambda name: values.get(name))

    def test_falls_back_to_value_saved_for_the_user_with_a_note(self):
        # Windows: setx saved VAULT_DATA, but the agent that ran setup started
        # before that and still has no VAULT_DATA in its environment.
        with mock.patch.dict("os.environ", {}, clear=True), \
             self._saved({"VAULT_DATA": "/saved/data"}), \
             mock.patch.object(graph, "_warned_saved_data", False), \
             mock.patch("sys.stderr", new_callable=StringIO) as err:
            self.assertEqual(graph.resolve_data_dir(), Path("/saved/data").expanduser().resolve())
            graph.resolve_data_dir()
        self.assertIn("Restart the terminal and the agent", err.getvalue())
        self.assertEqual(err.getvalue().count("note:"), 1)  # once per process

    def test_saved_vault_home_is_used_too(self):
        with mock.patch.dict("os.environ", {}, clear=True), \
             self._saved({"VAULT_HOME": "/saved/home"}), \
             mock.patch("sys.stderr", new_callable=StringIO):
            self.assertEqual(graph.resolve_data_dir(), Path("/saved/home").expanduser().resolve())

    def test_environment_wins_over_saved_value(self):
        with mock.patch.dict("os.environ", {"VAULT_DATA": "/data/a"}, clear=True), \
             self._saved({"VAULT_DATA": "/saved/data"}), \
             mock.patch("sys.stderr", new_callable=StringIO) as err:
            self.assertEqual(graph.resolve_data_dir(), Path("/data/a").expanduser().resolve())
        self.assertEqual(err.getvalue(), "")

    def test_missing_on_windows_suggests_setup_not_export(self):
        with mock.patch.dict("os.environ", {}, clear=True), self._saved({}), \
             mock.patch.object(graph, "_is_windows", return_value=True):
            with self.assertRaises(SystemExit) as ctx:
                graph.resolve_data_dir()
        message = str(ctx.exception.code)
        self.assertIn("setup --data", message)
        self.assertIn("restart the terminal and the agent", message)
        self.assertNotIn("export", message)
        self.assertNotIn("VAULT_HOME", message)


class _FakeKey:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _fake_winreg(values: dict):
    """A stand-in for winreg holding `values` in HKCU\\Environment."""
    def query(_key, name):
        if name not in values:
            raise FileNotFoundError(name)
        return values[name], 1

    return types.SimpleNamespace(HKEY_CURRENT_USER=object(),
                                 OpenKey=lambda *_a: _FakeKey(), QueryValueEx=query)


class TestUserEnvVar(unittest.TestCase):
    def test_reads_hkcu_environment(self):
        with mock.patch.dict(sys.modules, {"winreg": _fake_winreg({"VAULT_DATA": r"C:\notes"})}):
            self.assertEqual(graph.user_env_var("VAULT_DATA"), r"C:\notes")
            self.assertIsNone(graph.user_env_var("VAULT_ENGINE"))

    def test_empty_value_counts_as_unset(self):
        # `setx VAULT_DATA ""` leaves an empty value instead of deleting it.
        with mock.patch.dict(sys.modules, {"winreg": _fake_winreg({"VAULT_DATA": ""})}):
            self.assertIsNone(graph.user_env_var("VAULT_DATA"))

    def test_expandable_value_is_expanded(self):
        fake = _fake_winreg({})
        fake.QueryValueEx = lambda _key, _name: ("%EXAMPLE_ROOT%/notes", 2)  # REG_EXPAND_SZ
        # os.path.expandvars only knows %VAR% on Windows; fake it everywhere.
        with mock.patch.dict(sys.modules, {"winreg": fake}), \
             mock.patch("os.path.expandvars",
                        side_effect=lambda v: v.replace("%EXAMPLE_ROOT%", "/example")):
            self.assertEqual(graph.user_env_var("VAULT_DATA"), "/example/notes")

    def test_none_without_winreg(self):
        with mock.patch.dict(sys.modules, {"winreg": None}):  # import raises ImportError
            self.assertIsNone(graph.user_env_var("VAULT_DATA"))


class _Stdin:
    def __init__(self, tty):
        self._tty = tty

    def isatty(self):
        if isinstance(self._tty, Exception):
            raise self._tty
        return self._tty


class TestStdinIsInteractive(unittest.TestCase):
    def _check(self, tty, windows=False, console=True) -> bool:
        with mock.patch("sys.stdin", _Stdin(tty)), \
             mock.patch.object(graph, "_is_windows", return_value=windows), \
             mock.patch.object(graph, "_is_console", return_value=console):
            return graph.stdin_is_interactive()

    def test_not_a_tty(self):
        self.assertFalse(self._check(False))

    def test_tty_off_windows(self):
        self.assertTrue(self._check(True))

    def test_closed_stdin(self):
        self.assertFalse(self._check(ValueError("I/O operation on closed file")))

    def test_windows_needs_a_real_console(self):
        # NUL claims to be a tty on Windows; only a console handle counts.
        self.assertFalse(self._check(True, windows=True, console=False))
        self.assertTrue(self._check(True, windows=True, console=True))

    @unittest.skipUnless(os.name == "nt", "the NUL device quirk is Windows-only")
    def test_nul_device_is_a_tty_but_not_a_console(self):
        with open(os.devnull, encoding="utf-8") as nul:
            self.assertTrue(nul.isatty())  # the quirk this guards against
            self.assertFalse(graph._is_console(nul))


class TestDefaultsOverlay(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.engine = self.tmp / "engine"
        self.data = self.tmp / "data"
        write(self.engine / "defaults" / "standards" / "shared.md",
              note("Shared Default", "default body", core=True))
        write(self.engine / "defaults" / "standards" / "override-me.md",
              note("Override Me (default)", "default version"))
        write(self.data / "standards" / "override-me.md",
              note("Override Me (data)", "data version"))
        write(self.data / "standards" / "data-only.md", note("Data Only", "only in data"))

    def test_default_only_note_is_flagged_default(self):
        notes = graph.load_notes(self.data, self.engine / "defaults")
        self.assertEqual(notes["standards/shared"].source, "default")

    def test_data_overrides_default_by_id(self):
        notes = graph.load_notes(self.data, self.engine / "defaults")
        overridden = notes["standards/override-me"]
        self.assertEqual(overridden.source, "data")
        self.assertIn("data version", overridden.body)

    def test_data_only_note_is_flagged_data(self):
        notes = graph.load_notes(self.data, self.engine / "defaults")
        self.assertEqual(notes["standards/data-only"].source, "data")

    def test_missing_defaults_folder_is_fine(self):
        notes = graph.load_notes(self.data, self.engine / "no-such-defaults")
        self.assertIn("standards/data-only", notes)

    def test_defaults_none_skips_overlay_entirely(self):
        notes = graph.load_notes(self.data)
        self.assertNotIn("standards/shared", notes)
        self.assertIn("standards/data-only", notes)


class TestPathsUnderData(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.engine = self.tmp / "engine"
        self.data = self.tmp / "data"
        write(self.data / "standards" / "a.md", note("A", "hello", core=True))
        self.paths = graph.Paths(self.engine, self.data)

    def test_learned_embed_usage_under_data_not_engine(self):
        self.assertEqual(self.paths.learned_dir, self.data / ".graph" / "learned")
        self.assertEqual(self.paths.embed_cache, self.data / ".graph" / "embeddings.json")
        self.assertEqual(self.paths.usage_log, self.data / ".graph" / "usage.log")

    def test_graph_accepts_explicit_paths_and_saves_learned_under_data(self):
        g = graph.Graph(self.paths)
        g.add_learned(("x", "y"), 0.2)
        g.save_learned()
        files = list((self.data / ".graph" / "learned").glob("*.json"))
        self.assertEqual(len(files), 1)
        self.assertFalse((self.engine / ".graph").exists())

    def test_log_and_read_usage_under_data(self):
        graph.log_usage(self.paths, {"event": "context", "task": "abc123"})
        events = graph.read_usage(self.paths)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["task"], "abc123")
        self.assertFalse((self.engine / ".graph").exists())


class TestUsageCodexMode(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        (self.tmp / "data").mkdir()
        self.paths = graph.Paths(self.tmp / "engine", self.tmp / "data")

    def _logged(self, env):
        base = {k: v for k, v in os.environ.items() if k not in (
            "CODEX_THREAD_ID", "CODEX_SESSION_ID", "CLAUDECODE", "CLAUDE_CODE_SESSION_ID",
            "VAULT_CODEX_DEPTH")}
        with mock.patch.dict(os.environ, {**base, **env}, clear=True):
            graph.log_usage(self.paths, {"event": "context", "task": "t"})
        return graph.read_usage(self.paths)[-1]

    def test_codex_record_says_direct_or_wrapped(self):
        codex = {"CODEX_THREAD_ID": "th"}
        self.assertEqual(self._logged(codex)["codex_mode"], "direct")
        for depth, mode in (("1", "wrapped"), ("3", "wrapped"), ("0", "direct"), ("", "direct"),
                            ("abc", "direct"), ("-1", "direct")):
            with self.subTest(depth=depth):
                self.assertEqual(self._logged({**codex, "VAULT_CODEX_DEPTH": depth})["codex_mode"], mode)

    def test_other_agents_get_no_codex_mode_key(self):
        for env in ({"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "s"}, {},
                    {"CLAUDECODE": "1", "VAULT_CODEX_DEPTH": "1"}):
            with self.subTest(env=env):
                self.assertNotIn("codex_mode", self._logged(env))


class TestMergedReinforcePerTask(unittest.TestCase):
    CTX = {"event": "context", "task": "a", "notes": ["x", "y"], "core": [], "omitted": []}

    def test_helper_merges_per_task_and_keeps_all_taskless(self):
        events = [{"event": "reinforce", "task": "a", "notes": ["x", "y"]},
                  {"event": "context", "task": "a"},
                  {"event": "reinforce", "task": "b", "notes": []},
                  {"event": "reinforce", "task": "a", "notes": ["y", "z"], "outcome": "ok"},
                  {"event": "reinforce", "task": None, "notes": []},
                  {"event": "reinforce", "notes": ["z"]}]
        got = graph.merged_reinforces(events)
        self.assertEqual([(e.get("task"), e.get("outcome")) for e in got],
                         [("b", None), ("a", "ok"), (None, None), (None, None)])
        self.assertEqual(got[1]["notes"], ["x", "y", "z"])

    def test_outcome_comes_from_the_last_record_and_earlier_one_survives(self):
        last_wins = graph.merged_reinforces([
            {"event": "reinforce", "task": "a", "notes": ["x"], "outcome": "ok"},
            {"event": "reinforce", "task": "a", "notes": ["x"], "outcome": "fail", "ts": "2"}])
        self.assertEqual((last_wins[0]["outcome"], last_wins[0]["ts"]), ("fail", "2"))
        kept = graph.merged_reinforces([
            {"event": "reinforce", "task": "a", "notes": ["x"], "outcome": "partial", "rework": True},
            {"event": "reinforce", "task": "a", "notes": ["y"]}])
        self.assertEqual((kept[0]["outcome"], kept[0]["rework"], kept[0]["notes"]),
                         ("partial", True, ["x", "y"]))

    def test_inputs_are_not_mutated(self):
        events = [{"event": "reinforce", "task": "a", "notes": ["x"]},
                  {"event": "reinforce", "task": "a", "notes": ["y"]}]
        snapshot = json.loads(json.dumps(events))
        graph.merged_reinforces(events)
        self.assertEqual(events, snapshot)

    def test_stats_counts_a_rerun_once(self):
        first = {"event": "reinforce", "task": "a", "notes": ["x", "y"]}
        events = [self.CTX, first, dict(first, outcome="ok")]
        stats = graph.retrieval_stats(events)
        self.assertEqual(stats["closure"]["reinforces"], 1)
        self.assertEqual(stats["closure"]["closed"], 1)
        declared = graph.declared_breakdown(events)
        self.assertEqual(declared["total"], 2)
        self.assertEqual(declared["loaded"], 2)

    def test_two_records_with_different_notes_count_their_union_once(self):
        events = [self.CTX, {"event": "reinforce", "task": "a", "notes": ["x"]},
                  {"event": "reinforce", "task": "a", "notes": ["y"], "outcome": "fail"}]
        declared = graph.declared_breakdown(events)
        self.assertEqual((declared["total"], declared["loaded"]), (2, 2))

    def test_retrieval_stats_equal_the_union_result(self):
        split = [self.CTX, {"event": "reinforce", "task": "a", "notes": ["x"]},
                 {"event": "reinforce", "task": "a", "notes": ["y"], "outcome": "ok"}]
        union = [self.CTX, {"event": "reinforce", "task": "a", "notes": ["x", "y"],
                            "outcome": "ok"}]
        self.assertEqual(graph.retrieval_stats(split), graph.retrieval_stats(union))
        self.assertEqual(graph.retrieval_stats(split)["precision"]["micro"], 1.0)

    def test_declared_breakdown_joins_at_the_last_record_and_filters_on_it(self):
        ctx = {"event": "context", "task": "a", "notes": [], "core": [], "omitted": ["x", "y"]}
        events = [ctx,
                  {"event": "reinforce", "task": "a", "notes": ["x"], "ts": "2026-01-01T00:00:00"},
                  {"event": "show", "task": "a", "note": "y"},
                  {"event": "reinforce", "task": "a", "notes": ["y"], "ts": "2026-02-01T00:00:00"}]
        both = graph.declared_breakdown(events)
        self.assertEqual((both["opened"], both["no_open_record"]), (1, 1))
        self.assertEqual(graph.declared_breakdown(events, since="2026-02-01")["total"], 2)
        self.assertEqual(graph.declared_breakdown(events, until="2026-01-15")["total"], 0)


class TestDetectProject(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.dev = self.tmp / "dev"  # default project_roots = [engine.parent] = dev
        self.engine = self.dev / "vault-engine"
        self.data = self.dev / "vault-data"
        for d in (self.dev, self.engine, self.data):
            d.mkdir(parents=True, exist_ok=True)
        self.paths = graph.Paths(self.engine, self.data)

    def test_inside_project_root(self):
        example = self.dev / "example-project" / "src"
        example.mkdir(parents=True)
        self.assertEqual(graph.detect_project(example, self.paths), "example-project")

    def test_outside_any_root(self):
        outside = self.tmp / "elsewhere"
        outside.mkdir()
        self.assertIsNone(graph.detect_project(outside, self.paths))

    def test_inside_engine_excluded(self):
        inner = self.engine / "tools"
        inner.mkdir()
        self.assertIsNone(graph.detect_project(inner, self.paths))

    def test_inside_data_excluded(self):
        inner = self.data / "standards"
        inner.mkdir()
        self.assertIsNone(graph.detect_project(inner, self.paths))

    def test_engine_with_notes_is_a_project(self):
        inner = self.engine / "tools"
        inner.mkdir()
        write(self.data / "projects" / "vault-engine" / "vault-engine-status.md", "# status\n")
        self.assertEqual(graph.detect_project(inner, self.paths), "vault-engine")
        self.assertEqual(graph.detect_project(self.engine, self.paths), "vault-engine")

    def test_config_overrides_default_root(self):
        other_root = self.tmp / "other-root"
        (other_root / "example-project").mkdir(parents=True)
        write(self.paths.config_file,
              json.dumps({"project_roots": [str(other_root)]}))
        self.assertEqual(
            graph.detect_project(other_root / "example-project", self.paths),
            "example-project")
        # The old default root no longer counts once configured explicitly.
        default_root_child = self.dev / "example-project"
        default_root_child.mkdir(exist_ok=True)
        self.assertIsNone(graph.detect_project(default_root_child, self.paths))


class TestProjectSeedingAndHint(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.dev = self.tmp / "dev"
        self.engine = self.dev / "vault-engine"
        self.data = self.dev / "vault-data"
        self.project_dir = self.dev / "example-project"
        for d in (self.engine, self.data, self.project_dir):
            d.mkdir(parents=True, exist_ok=True)
        self.paths = graph.Paths(self.engine, self.data)

    def _run_context(self, **overrides):
        args = Namespace(text="", seed=[], threshold=graph.DEFAULT_THRESHOLD,
                         depth=graph.DEFAULT_DEPTH, json=False, no_semantic=True,
                         project=None, no_project=False, core=False,
                         budget=graph.DEFAULT_BUDGET, no_log=True)
        for k, v in overrides.items():
            setattr(args, k, v)
        out = StringIO()
        with mock.patch.object(graph, "default_paths", return_value=self.paths), \
             mock.patch("pathlib.Path.cwd", return_value=self.project_dir), \
             mock.patch("pathlib.Path.home", return_value=self.tmp / "home"), \
             redirect_stdout(out):
            graph.cmd_query(args, content=True)
        return out.getvalue()

    def test_no_notes_prints_hint(self):
        output = self._run_context()
        self.assertIn("ACTION REQUIRED: example-project has no vault notes", output)
        self.assertIn("projects --ask", output)
        self.assertIn("projects --skip example-project", output)
        self.assertIn("machine --map <folder>=example-project", output)

    def test_project_note_is_seeded_and_no_hint(self):
        write(self.data / "projects" / "example-project" / "example-project-overview.md",
              note("Example Project Overview", "some project content", core=False))
        output = self._run_context()
        self.assertNotIn("has no vault notes", output)
        self.assertIn("projects/example-project/example-project-overview", output)

    def test_status_and_overview_load_before_larger_project_notes(self):
        folder = self.data / "projects" / "example-project"
        write(folder / "example-project-aaa-research.md", note("Research", "filler " * 6000))
        write(folder / "example-project-overview.md", note("Overview", "what it is"))
        write(folder / "example-project-status.md", note("Status", "where we are"))
        output = self._run_context()
        self.assertIn("note: projects/example-project/example-project-status", output)
        self.assertIn("note: projects/example-project/example-project-overview", output)
        # It does not fit the budget, so it is omitted whole, never truncated.
        self.assertNotIn("note: projects/example-project/example-project-aaa-research |", output)
        self.assertIn("omitted over budget: projects/example-project/example-project-aaa-research",
                      output)
        self.assertNotIn("truncated", output)

    def test_required_note_loads_after_an_omitted_note(self):
        # Both notes are seeded at the same activation and sort before the entry
        # notes. The first fills the budget, the second no longer fits and is
        # omitted; the entry notes that follow must still load.
        write(self.data / "notes" / "a-first.md", note("First", "alpha " * 100))
        write(self.data / "notes" / "b-second.md", note("Second", "beta " * 100))
        folder = self.data / "projects" / "example-project"
        write(folder / "example-project-overview.md", note("Overview", "what it is"))
        write(folder / "example-project-status.md", note("Status", "where we are"))
        output = self._run_context(seed=["notes/a-first", "notes/b-second"], budget=100)
        self.assertRegex(output, r"omitted over budget: [^>]*notes/")
        self.assertIn("where we are", output)
        self.assertIn("what it is", output)

    def test_large_status_and_overview_leave_the_budget_to_task_notes(self):
        folder = self.data / "projects" / "example-project"
        write(folder / "example-project-overview.md", note("Overview", "what it is\n" * 600))
        write(folder / "example-project-status.md", note("Status", "where we are\n" * 600))
        write(folder / "example-project-design.md", note("Design", "how it works"))
        output = self._run_context()
        self.assertIn("note: projects/example-project/example-project-design", output)
        self.assertNotIn("omitted over budget", output)

    def test_large_core_notes_leave_the_budget_to_task_notes(self):
        write(self.data / "standards" / "big-core.md", note("Core", "rule\n" * 2000, core=True))
        write(self.data / "projects" / "example-project" / "example-project-design.md",
              note("Design", "how it works"))
        output = self._run_context()
        self.assertIn("note: projects/example-project/example-project-design", output)
        self.assertNotIn("omitted over budget", output)

    def test_status_and_overview_bypass_the_budget(self):
        folder = self.data / "projects" / "example-project"
        write(self.data / "standards" / "big-core.md", note("Core", "rule " * 2000, core=True))
        write(folder / "example-project-overview.md", note("Overview", "what it is"))
        write(folder / "example-project-status.md", note("Status", "where we are"))
        output = self._run_context()
        self.assertIn("note: projects/example-project/example-project-status", output)
        self.assertIn("note: projects/example-project/example-project-overview", output)

    def test_other_projects_entry_notes_stay_in_budget(self):
        self.assertFalse(graph.is_project_entry("projects/other/example-project-status"))
        self.assertFalse(graph.is_project_entry("notes/example-status"))
        self.assertTrue(graph.is_project_entry("projects/example-project/example-project-status"))

    def test_task_relevance_orders_other_project_notes(self):
        folder = self.data / "projects" / "example-project"
        write(folder / "example-project-aaa.md", note("Aaa", "unrelated"))
        write(folder / "example-project-zzz.md", note("Zzz", "release checklist"))
        output = self._run_context(text="release checklist")
        self.assertLess(output.index("example-project-zzz"), output.index("example-project-aaa"))

    def test_no_project_flag_disables_detection(self):
        output = self._run_context(no_project=True)
        self.assertNotIn("has no vault notes", output)

    def test_reinforce_hint_has_quoted_absolute_graph_path(self):
        write(self.data / "standards" / "a.md", note("A", "hello", core=True))
        output = self._run_context(no_project=True, no_log=False)
        expected = f'"{GRAPH_PATH}"'
        self.assertIn(expected, output)
        self.assertIn("reinforce --task", output)
        self.assertIn("--outcome ok|partial|fail", output)

    def _run_context_with_modules(self, claude_hooks=None, models=None, onboarding=None,
                                  codex_hooks=None,
                                  **overrides):
        """Same as _run_context, but with fake claude_hooks/models/onboarding
        modules installed in sys.modules for the duration of the call (restored
        after, and with the real "onboarding" always removed even when not
        given a fake, since another test module may have imported it for
        real), so the notice's own logic is exercised without ever touching a
        real ~/.claude folder."""
        write(self.data / "standards" / "a.md", note("A", "hello", core=True))
        names = ("claude_dirs", "claude_hooks", "codex_hooks", "models", "onboarding")
        saved = {name: sys.modules.get(name) for name in names}
        for name, module in (("claude_dirs", None), ("claude_hooks", claude_hooks),
                             ("codex_hooks", codex_hooks),
                             ("models", models),
                             ("onboarding", onboarding)):
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module
        env = {"CLAUDE_CONFIG_DIR": str(getattr(self, "_claude_dir",
                                                self.tmp / "no-such-home" / ".claude"))}
        try:
            with mock.patch.dict(os.environ, env):
                return self._run_context(no_project=True, no_log=False, **overrides)
        finally:
            for name, module in saved.items():
                if module is None:
                    sys.modules.pop(name, None)
                else:
                    sys.modules[name] = module

    def test_stale_claude_hooks_prints_notice(self):
        claude_dir = self.tmp / "claude-home" / ".claude"
        claude_dir.mkdir(parents=True)
        self._claude_dir = claude_dir
        fake_hooks = types.SimpleNamespace(
            status=lambda settings_path=None: ("WARN", "agent-guard hook not installed"))
        output = self._run_context_with_modules(claude_hooks=fake_hooks)
        self.assertIn("hooks, model or worker settings are out of date on this computer", output)
        self.assertIn("update --all", output)

    def test_stale_models_prints_notice(self):
        claude_dir = self.tmp / "claude-home" / ".claude"
        claude_dir.mkdir(parents=True)
        self._claude_dir = claude_dir
        fake_models = types.SimpleNamespace(
            status=lambda data_dir, settings_path=None, agents_dir=None: ("WARN", "model config out of date"))
        output = self._run_context_with_modules(models=fake_models)
        self.assertIn("hooks, model or worker settings are out of date on this computer", output)

    def test_stale_claude_agents_prints_notice(self):
        claude_dir = self.tmp / "claude-home" / ".claude"
        claude_dir.mkdir(parents=True)
        self._claude_dir = claude_dir
        fake_hooks = types.SimpleNamespace(
            status=lambda settings_path=None: ("OK", "agent-guard hook installed"))
        fake_onboarding = types.SimpleNamespace(
            stale_claude_agents=lambda dest_dir, data_dir=None: ["worker-low.md"])
        output = self._run_context_with_modules(claude_hooks=fake_hooks, onboarding=fake_onboarding)
        self.assertIn("hooks, model or worker settings are out of date on this computer", output)
        self.assertIn("update --all", output)

    def _agents_dir_with(self, content: str) -> Path:
        claude_dir = self.tmp / "claude-home" / ".claude"
        (claude_dir / "agents").mkdir(parents=True)
        (claude_dir / "agents" / "worker-low.md").write_text(content, encoding="utf-8")
        self._claude_dir = claude_dir
        return claude_dir / "agents"

    def _context_with_real_agent_checks(self, agents_dir: Path, shipped: set) -> str:
        import onboarding as real
        fake_hooks = types.SimpleNamespace(
            status=lambda settings_path=None: ("OK", "agent-guard hook installed"))
        fake_onboarding = types.SimpleNamespace(
            stale_claude_agents=lambda d, data_dir=None: ["worker-low.md"],
            edited_claude_agents=real.edited_claude_agents,
            refreshable_claude_agents=lambda d, data_dir=None: [
                n for n in ["worker-low.md"]
                if n not in real.edited_claude_agents(d)])
        with mock.patch.object(real, "_shipped_blob_ids", return_value=shipped):
            return self._run_context_with_modules(claude_hooks=fake_hooks,
                                                  onboarding=fake_onboarding)

    def test_edited_worker_file_does_not_trigger_the_update_hint(self):
        agents = self._agents_dir_with("my own worker\n")
        output = self._context_with_real_agent_checks(agents, shipped=set())
        self.assertNotIn("out of date on this computer", output)

    def test_stale_shipped_worker_file_still_triggers_the_update_hint(self):
        import onboarding as real
        agents = self._agents_dir_with("an earlier shipped worker\n")
        old = real._blob_id((agents / "worker-low.md").read_bytes())
        output = self._context_with_real_agent_checks(agents, shipped={old})
        self.assertIn("out of date on this computer", output)
        self.assertIn("update --all", output)

    def test_hint_is_the_single_update_command_on_every_channel(self):
        claude_dir = self.tmp / "claude-home" / ".claude"
        claude_dir.mkdir(parents=True)
        self._claude_dir = claude_dir
        fake_hooks = types.SimpleNamespace(
            status=lambda settings_path=None: ("WARN", "agent-guard hook not installed"))
        outputs = []
        update_mod = sys.modules.get("update")
        for channel in (("dev", "main"), ("stable", "v0.1.0")):
            with mock.patch.object(update_mod, "channel", return_value=channel)                     if update_mod is not None else mock.patch("os.getcwd"):
                outputs.append(self._run_context_with_modules(claude_hooks=fake_hooks))
        for output in outputs:
            hint = [l for l in output.splitlines() if "out of date on this computer" in l]
            self.assertEqual(len(hint), 1, output)
            self.assertIn("update --all", hint[0])
            for stale in ("--claude-hooks", "--models", "codex-hooks --install"):
                self.assertNotIn(stale, hint[0])
        hints = [[l for l in o.splitlines() if "out of date on this computer" in l][0]
                 for o in outputs]
        self.assertEqual(hints[0], hints[1])

    def test_up_to_date_is_quiet(self):
        claude_dir = self.tmp / "claude-home" / ".claude"
        claude_dir.mkdir(parents=True)
        self._claude_dir = claude_dir
        fake_hooks = types.SimpleNamespace(
            status=lambda settings_path=None: ("OK", "agent-guard hook installed"))
        fake_models = types.SimpleNamespace(
            status=lambda data_dir, settings_path=None, agents_dir=None: ("OK", "model config matches"))
        output = self._run_context_with_modules(claude_hooks=fake_hooks, models=fake_models)
        self.assertNotIn("out of date on this computer", output)

    def test_no_claude_dir_is_quiet(self):
        fake_hooks = types.SimpleNamespace(
            status=lambda settings_path=None: ("WARN", "agent-guard hook not installed"))
        output = self._run_context_with_modules(claude_hooks=fake_hooks)
        self.assertNotIn("out of date on this computer", output)

    def test_neither_module_loaded_is_quiet(self):
        output = self._run_context_with_modules()
        self.assertNotIn("out of date on this computer", output)

    def test_stale_codex_settings_prints_notice(self):
        codex_home = self.tmp / "home" / ".codex"
        codex_home.mkdir(parents=True)
        fake_codex = types.SimpleNamespace(
            statuses=lambda: [("WARN", "hooks missing")], codex_home=lambda: codex_home)
        output = self._run_context_with_modules(codex_hooks=fake_codex)
        self.assertIn("hooks, model or worker settings are out of date on this computer", output)
        self.assertIn("update --all", output)


class TestDetectAgent(unittest.TestCase):
    def test_codex_wins_over_inherited_claude_code(self):
        env = {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "outer",
               "CODEX_THREAD_ID": "thread-1", "CODEX_SESSION_ID": "inner"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(graph.detect_agent(), ("codex", "inner"))

    def test_claude_code(self):
        with mock.patch.dict(os.environ, {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "s"}, clear=True):
            self.assertEqual(graph.detect_agent(), ("claude-code", "s"))

    def test_codex_install_variables_alone_are_not_codex(self):
        # Set by the npm launcher; not proof that Codex is running this command.
        with mock.patch.dict(os.environ, {"CODEX_MANAGED_BY_NPM": "1"}, clear=True):
            self.assertEqual(graph.detect_agent(), ("unknown", None))


if __name__ == "__main__":
    unittest.main()
