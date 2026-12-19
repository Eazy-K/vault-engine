"""`context`: retrieval-mode header and log, budget skipping, load hints."""
from __future__ import annotations

import importlib.util
import os
import shutil
import sys
import tempfile
import types
import unittest
import urllib.error
from argparse import Namespace
from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
from pathlib import Path
from unittest import mock

for _var in ("VAULT_DATA", "VAULT_HOME"):
    os.environ.pop(_var, None)


def _no_registry(*_args):
    raise OSError("tests never read the real registry")


sys.modules["winreg"] = types.SimpleNamespace(HKEY_CURRENT_USER=None, OpenKey=_no_registry)

GRAPH_PATH = Path(__file__).resolve().parent.parent / "tools" / "graph.py"
_spec = importlib.util.spec_from_file_location("graph", GRAPH_PATH)
graph = importlib.util.module_from_spec(_spec)
sys.modules["graph"] = graph
_spec.loader.exec_module(graph)


def section(name: str, size: int = 300) -> str:
    return f"## {name}\n" + ("filler words here.\n" * (size // 19)) + "\n"


class _Ctx(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.engine, self.data = self.tmp / "engine", self.tmp / "data"
        self.engine.mkdir()
        self.data.mkdir()
        self.paths = graph.Paths(self.engine, self.data)

    def note(self, nid: str, body: str) -> None:
        path = self.data / f"{nid}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"# {nid}\n\n{body}\n", encoding="utf-8")

    def run_context(self, **overrides) -> str:
        args = Namespace(text="", seed=[], threshold=graph.DEFAULT_THRESHOLD,
                         depth=graph.DEFAULT_DEPTH, json=False, no_semantic=True,
                         project=None, no_project=True, core=False,
                         budget=graph.DEFAULT_BUDGET, no_log=True)
        for k, v in overrides.items():
            setattr(args, k, v)
        out = StringIO()
        with mock.patch.object(graph, "default_paths", return_value=self.paths), \
             mock.patch("pathlib.Path.home", return_value=self.tmp / "home"), \
             redirect_stdout(out), redirect_stderr(StringIO()):
            graph.cmd_query(args, content=True)
        return out.getvalue()

    def stats(self) -> str:
        out = StringIO()
        with mock.patch.object(graph, "default_paths", return_value=self.paths), \
             redirect_stdout(out):
            graph.cmd_stats(Namespace(no_transcripts=True))
        return out.getvalue()


class TestDirectCodexSkipsOrchestrationNotes(_Ctx):
    """A directly opened Codex session (a free agent) gets no `layer: orchestration` notes in
    the `context` load list; the graph itself is untouched, so show/reinforce still see them."""
    AGENTS = {
        "claude": {"CLAUDECODE": "1"},
        "unknown": {},
        "codex-wrapped": {"CODEX_THREAD_ID": "th", "VAULT_CODEX_DEPTH": "1"},
        "codex-direct": {"CODEX_THREAD_ID": "th"},
    }

    def setUp(self):
        super().setUp()
        self.note("topic/plain", "Plain note about deploys.")
        for nid, core in (("standards/orchestration", True), ("standards/orchestration-details", False)):
            path = self.data / f"{nid}.md"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"---\nlayer: orchestration\n{'core: true' + chr(10) if core else ''}---\n"
                            f"# {nid}\n\nDelegate deploys to workers.\n", encoding="utf-8")

    def in_env(self, agent, fn):
        base = {k: v for k, v in os.environ.items() if k not in (
            "CODEX_THREAD_ID", "CODEX_SESSION_ID", "CLAUDECODE", "CLAUDE_CODE_SESSION_ID",
            "VAULT_CODEX_DEPTH", "VAULT_ORCH")}
        with mock.patch.dict(os.environ, {**base, **self.AGENTS[agent]}, clear=True):
            return fn()

    def context(self, agent, **kw):
        return self.in_env(agent, lambda: self.run_context(text="deploys", seed=["topic/plain", "standards/orchestration-details"],
                                                           core=True, **kw))

    def test_only_direct_codex_loses_the_orchestration_layer_notes(self):
        outs = {a: self.context(a) for a in self.AGENTS}
        for agent in ("claude", "unknown", "codex-wrapped"):
            self.assertIn("<!-- note: standards/orchestration |", outs[agent], agent)
            self.assertIn("<!-- note: standards/orchestration-details |", outs[agent], agent)
            self.assertEqual(outs[agent], outs["claude"], agent)  # byte-identical to Claude
        direct = outs["codex-direct"]
        self.assertNotIn("standards/orchestration", direct)
        self.assertIn("<!-- note: topic/plain |", direct)

    def test_log_records_what_was_loaded(self):
        self.context("codex-direct", no_log=False)
        self.context("codex-wrapped", no_log=False)
        direct, wrapped = graph.read_usage(self.paths)[-2:]
        self.assertNotIn("standards/orchestration", direct["core"] + direct["notes"])
        self.assertNotIn("standards/orchestration", direct["omitted"])
        self.assertIn("standards/orchestration", wrapped["core"])
        self.assertIn("topic/plain", direct["notes"])

    def test_show_and_reinforce_still_resolve_the_notes_in_direct_codex(self):
        def show():
            out = StringIO()
            with mock.patch.object(graph, "default_paths", return_value=self.paths), \
                 mock.patch("pathlib.Path.home", return_value=self.tmp / "home"), \
                 redirect_stdout(out):
                graph.cmd_show(Namespace(note="standards/orchestration", body=True, json=False))
            return out.getvalue()

        def reinforce():
            out = StringIO()
            with mock.patch.object(graph, "default_paths", return_value=self.paths), \
                 mock.patch("pathlib.Path.home", return_value=self.tmp / "home"), \
                 mock.patch.object(graph, "git_commit_learned", create=True), \
                 redirect_stdout(out), redirect_stderr(StringIO()):
                graph.cmd_reinforce(Namespace(notes=["standards/orchestration", "topic/plain"],
                                              task="t9", rate=graph.LEARNING_RATE))
            return out.getvalue()

        self.assertIn("Delegate deploys", self.in_env("codex-direct", show))
        self.assertNotIn("not counted", self.in_env("codex-direct", reinforce))
        event = [e for e in graph.read_usage(self.paths) if e.get("event") == "reinforce"][-1]
        self.assertEqual(sorted(event["notes"]), ["standards/orchestration", "topic/plain"])


class TestRetrievalHeader(_Ctx):
    def setUp(self):
        super().setUp()
        self.note("a", "Alpha note.")

    def test_no_semantic_flag_is_reported(self):
        out = self.run_context(text="alpha")
        self.assertEqual(out.splitlines()[0],
                         "<!-- retrieval: keyword-only (disabled by --no-semantic) -->")

    def test_unreachable_ollama(self):
        with mock.patch.object(graph, "refresh_embeddings",
                               side_effect=urllib.error.URLError("refused")):
            out = self.run_context(text="alpha", no_semantic=False)
        self.assertEqual(out.splitlines()[0],
                         "<!-- retrieval: keyword-only (ollama unreachable) -->")

    def test_missing_model(self):
        with mock.patch.object(graph, "refresh_embeddings",
                               side_effect=ValueError(f"Ollama has no {graph.EMBED_MODEL} model")):
            out = self.run_context(text="alpha", no_semantic=False)
        self.assertIn("keyword-only (model missing)", out.splitlines()[0])

    def test_semantic_mode(self):
        with mock.patch.object(graph, "semantic_scores", return_value={"a": 1.0}):
            out = self.run_context(text="alpha", no_semantic=False)
        self.assertEqual(out.splitlines()[0],
                         f"<!-- retrieval: semantic ({graph.EMBED_MODEL}) + keyword -->")

    def test_mode_is_logged_and_shown_by_stats(self):
        self.run_context(seed=["a"], no_log=False)
        self.assertEqual(graph.read_usage(self.paths)[-1]["retrieval"], "keyword")
        graph.log_usage(self.paths, {"event": "context", "task": "old", "notes": []})
        self.assertIn("keyword-only:        1/1 (100%)", self.stats())

    def test_stats_ignores_logs_without_the_field(self):
        graph.log_usage(self.paths, {"event": "context", "task": "old", "notes": []})
        self.assertNotIn("keyword-only", self.stats())

    def test_orchestrator_prompt_summary(self):
        for n, warned in ((1, False), (2, False), (5, True), (9, True)):
            graph.log_usage(self.paths, {"event": "orchestrator_prompt", "inline_calls": n,
                                         "warned": warned, "threshold": 3})
        self.assertIn("orchestrator prompts: 4 measured, 2 over 3 inline calls (50%), "
                      "median inline calls 3.5", self.stats())

    def test_orchestrator_prompts_are_split_by_agent(self):
        graph.log_usage(self.paths, {"event": "orchestrator_prompt", "agent": "claude",
                                     "inline_calls": 2, "warned": False, "threshold": 3})
        graph.log_usage(self.paths, {"event": "orchestrator_prompt", "agent": "codex",
                                     "inline_calls": 6, "warned": True, "threshold": 4})
        out = self.stats()
        self.assertIn("  claude: 1 measured, 0 over 3 inline calls", out)
        self.assertIn("  codex: 1 measured, 1 over 4 inline calls", out)

    def test_orchestrator_prompts_ab_arm_and_version_split(self):
        for arm, calls, warned, ver in (("warn", 4, True, "0.17.0"), ("warn", 6, True, "0.17.0"),
                                        ("silent", 3, False, "0.18.0")):
            graph.log_usage(self.paths, {"event": "orchestrator_prompt", "ab_arm": arm,
                                         "inline_calls": calls, "warned": warned,
                                         "threshold": 3, "engine_version": ver})
        out = self.stats()
        self.assertIn("  ab_arm warn: 2 measured, mean inline calls 5.0, warned 100%", out)
        self.assertIn("  ab_arm silent: 1 measured, mean inline calls 3.0, warned 0%", out)
        self.assertIn("  engine 0.17.0: 2 measured, mean inline calls 5.0", out)
        self.assertIn("  engine 0.18.0: 1 measured, mean inline calls 3.0", out)

    def test_no_split_lines_without_the_fields(self):
        graph.log_usage(self.paths, {"event": "orchestrator_prompt", "inline_calls": 2,
                                     "warned": False, "threshold": 3})
        out = self.stats()
        self.assertNotIn("ab_arm", out)
        self.assertNotIn("engine ", out)

    def test_legacy_orchestrator_prompt_without_agent_is_unknown(self):
        self.paths.usage_log.parent.mkdir(parents=True, exist_ok=True)
        self.paths.usage_log.write_text(
            '{"event":"orchestrator_prompt","inline_calls":2,'
            '"warned":false,"threshold":4}\n',
            encoding="utf-8",
        )
        self.assertIn("  unknown: 1 measured, 0 over 4 inline calls (0%), "
                      "median inline calls 2", self.stats())

    def test_no_orchestrator_section_without_events(self):
        graph.log_usage(self.paths, {"event": "context", "task": "old", "notes": []})
        self.assertNotIn("orchestrator prompts", self.stats())


class TestContextBudget(_Ctx):
    def test_omitted_notes_get_hint(self):
        self.note("big", section("Big", 600))
        self.note("other", section("Other", 100))
        out = self.run_context(seed=["big", "other"], budget=100)
        self.assertIn("omitted over budget: big", out)
        self.assertNotIn("truncated", out)
        self.assertIn(f'python "{GRAPH_PATH}" show --body <id>', out)

    def test_small_notes_after_an_oversized_note_still_load(self):
        self.note("big", section("Big", 3000))
        self.note("small-a", "alpha body")
        self.note("small-b", "beta body")
        out = self.run_context(seed=["big", "small-a", "small-b"], budget=200)
        self.assertIn("omitted over budget: big", out)
        self.assertNotIn("note: big |", out)
        self.assertIn("note: small-a |", out)
        self.assertIn("note: small-b |", out)

    def test_oversized_first_note_is_skipped_not_truncated(self):
        self.note("big", "intro\n\n" + section("Rules") + section("History", 3000))
        out = self.run_context(seed=["big"], budget=200)
        self.assertNotIn("note: big |", out)
        self.assertNotIn("## Rules", out)
        self.assertNotIn("truncated", out)
        self.assertIn("omitted over budget: big", out)

    def test_no_hint_when_everything_fits(self):
        self.note("a", "short")
        out = self.run_context(seed=["a"])
        self.assertNotIn("load a note", out)


class TestShowBody(_Ctx):
    def test_body_flag_prints_full_text(self):
        self.note("a", "Full text here.\n\n## Sec\nmore")
        out = StringIO()
        with mock.patch.object(graph, "default_paths", return_value=self.paths), \
             redirect_stdout(out):
            graph.cmd_show(Namespace(note="a", body=True))
        self.assertIn("Full text here.", out.getvalue())
        self.assertIn("## Sec", out.getvalue())

    def _show_events(self):
        return [e for e in graph.read_usage(self.paths) if e.get("event") == "show"]

    def _show(self, nid, env):
        with mock.patch.object(graph, "default_paths", return_value=self.paths),              mock.patch.dict(os.environ, env), redirect_stdout(StringIO()):
            graph.cmd_show(Namespace(note=nid, body=True))

    def test_show_body_logs_task_and_from_omitted(self):
        self.note("a", "x")
        self.note("b", "y")
        env = {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "s1"}
        for k in ("CODEX_THREAD_ID", "CODEX_SESSION_ID"):
            os.environ.pop(k, None)
        with mock.patch.dict(os.environ, env):
            graph.log_usage(self.paths, {"event": "context", "task": "t1",
                                         "notes": ["a"], "core": [], "omitted": ["b"]})
        self._show("b", env)
        self._show("a", env)
        ev = self._show_events()
        self.assertEqual([(e["note"], e["task"], e["from_omitted"]) for e in ev],
                         [("b", "t1", True), ("a", "t1", False)])

    def test_show_body_without_session_has_empty_task(self):
        self.note("a", "x")
        env = {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": ""}
        self._show("a", env)
        ev = self._show_events()
        self.assertEqual((ev[0]["task"], ev[0]["from_omitted"]), ("", False))

    def test_context_logs_core_ids_separately(self):
        self.note("c", "core body")
        self.note("a", "x")
        path = self.data / "c.md"
        path.write_text("---\ncore: true\n---\n# c\n\ncore body\n", encoding="utf-8")
        with mock.patch.object(graph, "default_paths", return_value=self.paths):
            self.run_context(seed=["a"], core=True, no_log=False)
        ev = [e for e in graph.read_usage(self.paths) if e.get("event") == "context"]
        self.assertEqual(ev[-1]["core"], ["c"])
        self.assertNotIn("c", ev[-1]["notes"])

    def linked_note(self, nid, target):
        text = "---" + chr(10) + "links: [\"[[" + target + "]]\"]" + chr(10) + "---" + chr(10) + "# " + nid + chr(10) + "alpha" + chr(10)
        (self.data / f"{nid}.md").write_text(text, encoding="utf-8")

    def _ctx_event(self, **kw):
        self.run_context(no_log=False, **kw)
        return [e for e in graph.read_usage(self.paths) if e.get("event") == "context"][-1]

    def test_context_logs_scores_and_fallback_reason(self):
        self.linked_note("a", "b")
        self.note("b", "beta")
        ev = self._ctx_event(seed=["a"])
        self.assertEqual(ev["scores"]["a"][:3], [1, 1.0, None])
        self.assertEqual(ev["scores"]["b"][0], 2)
        self.assertEqual(ev["scores"]["b"][2], "a")
        self.assertEqual(ev["scores"]["b"][3], 0.0)
        self.assertEqual(ev["fallback_reason"], "disabled by --no-semantic")

    def test_learned_share_reflects_learned_edge(self):
        self.linked_note("a", "b")
        self.note("b", "beta")
        g = graph.Graph(self.paths)
        key = graph.pair("a", "b")
        g.add_learned(key, g.base[key])
        g.save_learned()
        ev = self._ctx_event(seed=["a"])
        self.assertAlmostEqual(ev["scores"]["b"][3], 0.5, places=1)

    def test_scores_include_omitted_notes(self):
        self.linked_note("a", "b")
        self.note("b", "beta " + "word " * 500)
        ev = self._ctx_event(seed=["a"], budget=10)
        self.assertIn("b", ev["scores"])
        self.assertTrue(set(ev["omitted"]) <= set(ev["scores"]))

    def test_context_hint_text_is_pinned(self):
        """The `context` hint is the Claude-facing contract: the Codex outcome nudge lives in
        `reinforce`, not here, so this line must not change."""
        self.note("a", "x")
        with mock.patch.dict(os.environ, {"CLAUDECODE": "1"}):
            out = self.run_context(seed=["a"], no_log=False)
        hint = out.strip().splitlines()[-1]
        task = hint.rsplit("--task ", 1)[1].removesuffix(" -->")
        self.assertEqual(hint, (
            "<!-- when done, append the ids of the notes that actually helped (if none did, "
            "append nothing; optionally add --outcome ok|partial|fail, and --rework if the work "
            f"needed a redo): python \"{graph.Path(graph.__file__).resolve()}\" reinforce "
            f"--task {task} -->"))
        self.assertNotIn("Outcome missing", out)

    def test_reinforce_warns_on_unknown_task(self):
        self.note("a", "x")
        graph.log_usage(self.paths, {"event": "context", "task": "known"})
        def run(task):
            err = StringIO()
            args = Namespace(notes=["a"], task=task, rate=0.1)
            with mock.patch.object(graph, "default_paths", return_value=self.paths),                  mock.patch.object(graph, "maybe_auto_decay"),                  redirect_stdout(StringIO()), redirect_stderr(err):
                graph.cmd_reinforce(args)
            return err.getvalue()
        self.assertIn("WARN", run("nope"))
        self.assertNotIn("WARN", run("known"))


if __name__ == "__main__":
    unittest.main()
