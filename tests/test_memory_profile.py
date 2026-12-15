"""Tests for the install profile (`"profile": "memory" | "full"` in vault.config.json).

Everything runs in temp dirs: Path.home, the environment, the registry and git
identity are isolated, and a fake engine folder stands in where a test needs
templates or a demo vault of its own. Standard library `unittest` only.
"""
from __future__ import annotations

import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from argparse import Namespace
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

for _var in ("VAULT_DATA", "VAULT_HOME", "CLAUDE_CONFIG_DIR"):
    os.environ.pop(_var, None)


def _no_registry(*_args):
    raise OSError("tests never read the real registry")


sys.modules["winreg"] = types.SimpleNamespace(HKEY_CURRENT_USER=None, OpenKey=_no_registry)

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = REPO_ROOT / "tools"

_spec = importlib.util.spec_from_file_location("graph", TOOLS_DIR / "graph.py")
graph = importlib.util.module_from_spec(_spec)
sys.modules["graph"] = graph
_spec.loader.exec_module(graph)

sys.path.insert(0, str(TOOLS_DIR))
import claude_hooks  # noqa: E402
import onboarding  # noqa: E402


class _LazyUpdate:
    """`update` imports `schema`, which test_schema.py wants to load first so it binds
    to that file's own graph instance; so import `update` on first use, not here."""

    def __getattr__(self, name):
        import update as real
        return getattr(real, name)


update = _LazyUpdate()

MEMORY_ONLY_ABSENT = ("orchestration-context.py", "read-guard.py", "agent-guard.py", "budget-guard.py", "delegation-warn.py",
                      "context-warn.py", "subagent-log.py", "permission-request.py")


def _git_env(tmp: Path) -> dict:
    cfg = tmp / "gitconfig"
    cfg.write_text("[commit]\n\tgpgsign = false\n[user]\n\tname = Test Runner\n"
                   "\temail = tester@example.com\n", encoding="utf-8", newline="\n")
    return {"GIT_CONFIG_GLOBAL": str(cfg), "GIT_CONFIG_NOSYSTEM": "1"}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        env = mock.patch.dict(os.environ, _git_env(self.tmp), clear=False)
        env.start()
        self.addCleanup(env.stop)
        self.home = self.tmp / "home"
        self.home.mkdir()

    def write_config(self, data: Path, **cfg) -> None:
        data.mkdir(parents=True, exist_ok=True)
        (data / "vault.config.json").write_text(json.dumps(cfg), encoding="utf-8")

    def init(self, target: Path, **kw) -> str:
        base = dict(dir=str(target), feedback=None, feedback_mode=None, project_root=None,
                    yes=True)
        base.update(kw)
        with redirect_stdout(io.StringIO()) as buf:
            onboarding.cmd_init(Namespace(**base))
        return buf.getvalue()


class TestProfileReader(Base):
    def test_absent_unknown_and_broken_mean_full(self):
        data = self.tmp / "d"
        self.assertEqual(graph.read_install_profile(data), "full")
        self.assertEqual(graph.read_install_profile(None), "full")
        self.write_config(data)
        self.assertEqual(graph.read_install_profile(data), "full")
        self.write_config(data, profile="weird")
        self.assertEqual(graph.read_install_profile(data), "full")
        (data / "vault.config.json").write_text("{not json", encoding="utf-8")
        self.assertEqual(graph.read_install_profile(data), "full")
        self.write_config(data, profile="memory")
        self.assertEqual(graph.read_install_profile(data), "memory")


class TestInitProfile(Base):
    def test_default_init_has_no_memory_profile_and_full_template(self):
        target = self.tmp / "full"
        self.init(target)
        config = json.loads((target / "vault.config.json").read_text(encoding="utf-8"))
        self.assertNotEqual(config.get("profile"), "memory")
        self.assertNotIn("**Orchestration:**", (target / "AGENTS.md").read_text(encoding="utf-8"))  # moved to the SessionStart hook
        self.assertFalse((target / "AGENTS.memory.md").exists())

    def test_init_profile_memory(self):
        target = self.tmp / "mem"
        self.init(target, profile="memory")
        config = json.loads((target / "vault.config.json").read_text(encoding="utf-8"))
        self.assertEqual(config["profile"], "memory")
        text = (target / "AGENTS.md").read_text(encoding="utf-8")
        self.assertNotIn("Orchestration", text)
        self.assertNotIn("worker", text)
        self.assertFalse((target / "AGENTS.memory.md").exists())
        self.assertEqual(update.agents_md_status(graph.ENGINE, target)[0], "current")

    def test_init_profile_full_writes_full(self):
        target = self.tmp / "f2"
        self.init(target, profile="full")
        self.assertEqual(graph.read_install_profile(target), "full")
        self.assertNotIn("**Orchestration:**", (target / "AGENTS.md").read_text(encoding="utf-8"))  # moved to the SessionStart hook

    def test_rerun_without_flag_keeps_memory(self):
        target = self.tmp / "keep"
        self.init(target, profile="memory")
        self.init(target)
        self.assertEqual(graph.read_install_profile(target), "memory")


class TestMemoryTemplate(unittest.TestCase):
    def test_same_revision_and_no_orchestration(self):
        full = (REPO_ROOT / "templates" / "AGENTS.md").read_text(encoding="utf-8")
        mem = (REPO_ROOT / "templates" / "AGENTS.memory.md").read_text(encoding="utf-8")
        self.assertEqual(update._template_revision(full), update._template_revision(mem))
        for word in ("Orchestration", "worker", "orchestration.md", "hooks", "model settings"):
            self.assertNotIn(word, mem)
        for step in ("0. ", "1. ", "2. ", "3. ", "4. ", "5. ", "6. "):
            self.assertIn(step, mem)
        self.assertIn("update --all", mem)


class TestTemplateSelection(Base):
    def test_status_and_write_follow_profile(self):
        data = self.tmp / "data"
        git_cmds = subprocess.run(["git", "init", "-q", str(data)], capture_output=True)
        self.assertEqual(git_cmds.returncode, 0)
        full = (graph.ENGINE / "templates" / "AGENTS.md").read_text(encoding="utf-8")
        mem = (graph.ENGINE / "templates" / "AGENTS.memory.md").read_text(encoding="utf-8")
        self.write_config(data, profile="memory")
        (data / "AGENTS.md").write_text(mem, encoding="utf-8", newline="\n")
        self.assertEqual(update.agents_md_status(graph.ENGINE, data)[0], "current")
        # the full template is a different text with the same revision: customized
        (data / "AGENTS.md").write_text(full, encoding="utf-8", newline="\n")
        self.assertEqual(update.agents_md_status(graph.ENGINE, data)[0], "customized")
        with redirect_stdout(io.StringIO()):
            update._write_agents(graph.ENGINE, data)
        self.assertEqual((data / "AGENTS.md").read_text(encoding="utf-8"), mem)
        # under full the memory text is the odd one out
        self.write_config(data)
        self.assertEqual(update.agents_md_status(graph.ENGINE, data)[0], "customized")
        with redirect_stdout(io.StringIO()):
            update._write_agents(graph.ENGINE, data)
        self.assertEqual((data / "AGENTS.md").read_text(encoding="utf-8"), full)
        self.assertEqual(update.agents_md_status(graph.ENGINE, data)[0], "current")

    def test_missing_memory_template_falls_back_to_full(self):
        engine = self.tmp / "engine"
        (engine / "templates").mkdir(parents=True)
        (engine / "templates" / "AGENTS.md").write_text("x\n", encoding="utf-8")
        data = self.tmp / "data"
        self.write_config(data, profile="memory")
        (data / "AGENTS.md").write_text("x\n", encoding="utf-8")
        self.assertEqual(update.agents_md_status(engine, data)[0], "current")


class TestInitDemo(Base):
    def fake_engine(self, with_demo: bool) -> Path:
        engine = self.tmp / "engine"
        shutil.copytree(REPO_ROOT / "templates", engine / "templates")
        if with_demo:
            demo = engine / "examples" / "demo-vault"
            (demo / "projects" / "demo").mkdir(parents=True)
            (demo / "projects" / "demo" / "demo-status.md").write_text("demo status\n",
                                                                       encoding="utf-8")
            (demo / "AGENTS.md").write_text("demo must not overwrite\n", encoding="utf-8")
        return engine

    def test_demo_copies_without_overwriting_before_the_commit(self):
        engine = self.fake_engine(True)
        target = self.tmp / "vault"
        with mock.patch.object(onboarding.g, "ENGINE", engine):
            self.init(target, demo=True)
        self.assertEqual((target / "projects" / "demo" / "demo-status.md").read_text(
            encoding="utf-8"), "demo status\n")
        self.assertNotEqual((target / "AGENTS.md").read_text(encoding="utf-8"),
                            "demo must not overwrite\n")
        tracked = subprocess.run(["git", "ls-files"], cwd=target, capture_output=True,
                                 text=True).stdout
        self.assertIn("projects/demo/demo-status.md", tracked)

    def test_missing_demo_folder_warns_and_continues(self):
        engine = self.fake_engine(False)
        target = self.tmp / "vault2"
        with mock.patch.object(onboarding.g, "ENGINE", engine):
            out = self.init(target, demo=True)
        self.assertIn("warning: --demo", out)
        self.assertTrue((target / "vault.config.json").exists())

    def test_no_demo_flag_copies_nothing(self):
        engine = self.fake_engine(True)
        target = self.tmp / "vault3"
        with mock.patch.object(onboarding.g, "ENGINE", engine):
            self.init(target)
        self.assertFalse((target / "projects" / "demo").exists())


class TestSetupMemory(Base):
    def setup_run(self, data: Path) -> str:
        args = Namespace(data=str(data), user_level=False, no_env=True, no_machine=True,
                         no_agents=False, no_routing=True, no_projects=True, yes=True)
        with mock.patch("pathlib.Path.home", return_value=self.home), \
             redirect_stdout(io.StringIO()) as buf:
            onboarding.cmd_setup(args)
        return buf.getvalue()

    def test_memory_installs_no_agents_or_skills(self):
        data = self.tmp / "data"
        self.write_config(data, profile="memory")
        out = self.setup_run(data)
        self.assertIn("profile memory", out)
        self.assertFalse((self.home / ".claude" / "agents").exists())
        self.assertFalse((self.home / ".claude" / "skills").exists())

    def test_full_still_installs_agents(self):
        data = self.tmp / "data"
        self.write_config(data)
        self.setup_run(data)
        self.assertTrue(any((self.home / ".claude" / "agents").glob("worker-*.md")))


class TestUpdateMemory(Base):
    def run_post(self, data: Path, moved: bool, **kw):
        calls, steps = [], []
        ok = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")

        def fake_run_step(engine, d, cmd):
            calls.append(cmd)
            return ok

        names = ("_agents_step", "_claude_hooks_step", "_models_step", "_codex_hooks_step",
                 "_user_config_step")
        patches = [mock.patch(f"update.{n}",
                              side_effect=lambda *a, _n=n, **k: steps.append(_n) or True)
                   for n in names]
        patches.append(mock.patch("update._handle_agents_md"))
        patches.append(mock.patch("update.run_step", side_effect=fake_run_step))
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        args = Namespace(yes=True, apply_agents=False, all=True, **kw)
        with redirect_stdout(io.StringIO()) as buf:
            result = update._post_update(graph.ENGINE, data, args, moved=moved, migrate=False)
        return result, calls, steps, buf.getvalue()

    def test_memory_skips_orchestration_steps_and_setup_gets_no_agents(self):
        data = self.tmp / "data"
        self.write_config(data, profile="memory")
        result, calls, steps, out = self.run_post(data, moved=True)
        self.assertTrue(result)
        self.assertEqual(steps, ["_claude_hooks_step"])
        self.assertIn("profile memory: skipping", out)
        setup = [c for c in calls if c[0] == "setup"][0]
        self.assertIn("--no-agents", setup)

    def test_full_runs_every_step(self):
        data = self.tmp / "data"
        self.write_config(data)
        result, calls, steps, out = self.run_post(data, moved=True)
        self.assertEqual(steps, ["_agents_step", "_claude_hooks_step", "_models_step",
                                 "_codex_hooks_step", "_user_config_step"])
        setup = [c for c in calls if c[0] == "setup"][0]
        self.assertNotIn("--no-agents", setup)
        self.assertNotIn("profile memory", out)


class TestClaudeHooksMemory(Base):
    def install(self, settings: Path, data: Path | None, **kw) -> str:
        args = Namespace(install=True, fix_permissions=False, settings=str(settings),
                         data=str(data) if data else None, **kw)
        with redirect_stdout(io.StringIO()) as buf:
            claude_hooks.cmd_claude_hooks(args)
        return buf.getvalue()

    def commands(self, settings: Path) -> str:
        return json.dumps(json.loads(settings.read_text(encoding="utf-8")))

    def test_merge_subset(self):
        settings, changed = claude_hooks.merge({}, claude_hooks.MEMORY_HOOKS)
        self.assertTrue(changed)
        self.assertEqual(sorted(settings["hooks"]), ["PreToolUse", "Stop"])
        self.assertEqual(len(settings["hooks"]["PreToolUse"]), 1)
        self.assertEqual(settings["hooks"]["PreToolUse"][0]["matcher"], "Bash")
        self.assertIn("statusLine", settings)
        again, changed = claude_hooks.merge(settings, claude_hooks.MEMORY_HOOKS)
        self.assertFalse(changed)

    def test_merge_keeps_foreign_statusline(self):
        settings, _ = claude_hooks.merge({"statusLine": {"type": "command", "command": "mine"}},
                                         claude_hooks.MEMORY_HOOKS)
        self.assertEqual(settings["statusLine"]["command"], "mine")

    def test_install_under_memory_profile(self):
        data = self.tmp / "data"
        self.write_config(data, profile="memory")
        settings = self.tmp / "settings.json"
        out = self.install(settings, data)
        text = self.commands(settings)
        for marker in MEMORY_ONLY_ABSENT:
            self.assertNotIn(marker, text)
            self.assertNotIn(marker, out)
        self.assertIn("reinforce-check.py", text)
        self.assertIn("git-guard.py", text)

    def test_profile_comes_from_resolved_data_dir(self):
        data = self.tmp / "data"
        self.write_config(data, profile="memory")
        settings = self.tmp / "settings.json"
        args = Namespace(install=True, fix_permissions=False, settings=str(settings), data=None)
        with mock.patch.dict(os.environ, {"VAULT_DATA": str(data)}), \
             redirect_stdout(io.StringIO()):
            claude_hooks.cmd_claude_hooks(args)
        self.assertNotIn("agent-guard.py", self.commands(settings))

    def test_install_under_full_profile_installs_everything(self):
        data = self.tmp / "data"
        self.write_config(data)
        settings = self.tmp / "settings.json"
        self.install(settings, data)
        text = self.commands(settings)
        for marker in MEMORY_ONLY_ABSENT:
            self.assertIn(marker, text)

    def test_status_follows_subset(self):
        settings = self.tmp / "settings.json"
        self.assertEqual(claude_hooks.status(settings, profile="memory")[0], "WARN")
        data = self.tmp / "data"
        self.write_config(data, profile="memory")
        self.install(settings, data)
        self.assertEqual(claude_hooks.status(settings, profile="memory")[0], "OK")
        # the full-profile status still wants agent-guard
        self.assertEqual(claude_hooks.status(settings)[0], "WARN")


class TestDoctorMemory(Base):
    def doctor(self, data: Path) -> str:
        env = {"VAULT_ENGINE": str(graph.ENGINE), "VAULT_DATA": str(data),
               "PATH": os.environ.get("PATH", "")}
        with mock.patch.dict(os.environ, env, clear=True), \
             mock.patch("pathlib.Path.home", return_value=self.home), \
             mock.patch("onboarding.urllib.request.urlopen", side_effect=OSError("no ollama")), \
             redirect_stdout(io.StringIO()) as buf:
            with self.assertRaises(SystemExit):
                onboarding.cmd_doctor(Namespace())
        return buf.getvalue()

    def make_data(self) -> Path:
        data = self.tmp / "data"
        self.init(data, profile="memory")
        return data

    def test_no_orchestration_warnings(self):
        data = self.make_data()
        (self.home / ".claude").mkdir()
        (self.home / ".codex").mkdir()
        out = self.doctor(data)
        self.assertIn("install profile: memory", out)
        # the channel line carries the git branch name, which may contain any word
        checked = "\n".join(line for line in out.splitlines() if " channel: " not in line)
        for word in ("agent-guard", "read-guard", "budget-guard", "delegation-warn",
                     "context-warn", "subagent-log", "permission-request", "claude-agents",
                     "claude-skills", "Codex worker", "Codex hooks.json", "Codex model",
                     "Codex has not approved", "hook trust"):
            self.assertNotIn(word, checked)
        # the memory hooks are still checked
        self.assertIn("WARN reinforce-check hook not installed", out)
        self.assertIn("WARN git-guard hook not installed", out)

    def test_installed_memory_hooks_are_ok(self):
        data = self.make_data()
        settings = self.home / ".claude" / "settings.json"
        settings.parent.mkdir()
        args = Namespace(install=True, fix_permissions=False, settings=str(settings),
                         data=str(data))
        with redirect_stdout(io.StringIO()):
            claude_hooks.cmd_claude_hooks(args)
        out = self.doctor(data)
        self.assertIn("OK   reinforce-check hook installed", out)
        self.assertIn("OK   git-guard hook installed", out)
        self.assertNotIn("WARN reinforce", out)

    def test_full_profile_still_warns(self):
        data = self.tmp / "data"
        self.init(data)
        (self.home / ".claude").mkdir()
        self.assertIn("agent-guard", self.doctor(data))


class TestContextStaleCheck(Base):
    """`context` must not suggest `update --all` over parts the memory profile omits."""

    def hint(self, data: Path) -> str:
        paths = graph.Paths(graph.ENGINE, data)
        claude = self.home / ".claude"
        claude.mkdir(exist_ok=True)
        args = Namespace(text="", seed=[], threshold=graph.DEFAULT_THRESHOLD,
                         depth=graph.DEFAULT_DEPTH, json=False, no_semantic=True,
                         project=None, no_project=True, core=False, budget=2000, no_log=False)
        out = io.StringIO()
        with mock.patch("pathlib.Path.home", return_value=self.home), \
             mock.patch.object(graph, "default_paths", return_value=paths), \
             mock.patch.object(update, "context_hint", return_value=""), \
             redirect_stdout(out), mock.patch("sys.stderr", io.StringIO()):
            graph.cmd_query(args, content=True)
        return out.getvalue()

    def test_memory_hooks_installed_means_no_out_of_date_hint(self):
        data = self.tmp / "data"
        self.init(data, profile="memory")
        settings = self.home / ".claude" / "settings.json"
        settings.parent.mkdir()
        with redirect_stdout(io.StringIO()):
            claude_hooks.cmd_claude_hooks(Namespace(install=True, fix_permissions=False,
                                                    settings=str(settings), data=str(data)))
        self.assertNotIn("out of date on this computer", self.hint(data))

    def test_memory_without_hooks_hints_update_all(self):
        data = self.tmp / "data"
        self.init(data, profile="memory")
        self.assertIn("out of date on this computer", self.hint(data))


class TestOrchestrationLayer(Base):
    """Default notes marked `layer: orchestration` are left out under memory."""

    def graph_for(self, profile):
        data = self.tmp / ("d-" + (profile or "none"))
        if profile:
            self.write_config(data, profile=profile)
        else:
            data.mkdir()
        (data / "notes").mkdir()
        (data / "notes" / "mine.md").write_text(
            "---\nkeywords: [mine]\nlinks:\n  - \"[[orchestration]]\"\n---\n# Mine\nText.\n",
            encoding="utf-8")
        return graph.Graph(graph.Paths(REPO_ROOT, data))

    def test_shipped_orchestration_notes_are_marked(self):
        for name in ("orchestration", "orchestration-details"):
            text = (REPO_ROOT / "defaults" / "standards" / f"{name}.md").read_text(encoding="utf-8")
            self.assertIn("layer: orchestration", text)

    def test_memory_drops_them_and_core(self):
        g = self.graph_for("memory")
        self.assertNotIn("standards/orchestration", g.notes)
        self.assertNotIn("standards/orchestration-details", g.notes)
        self.assertIn("standards/data-policy", g.notes)
        core = [n for n, note in g.notes.items() if note.core]
        self.assertEqual(core, ["standards/data-policy"])

    def test_memory_has_no_broken_link_problems(self):
        g = self.graph_for("memory")  # notes/mine.md links to the left-out note
        self.assertEqual(g.problems, [])

    def test_full_and_absent_profile_keep_them(self):
        for profile in ("full", None):
            g = self.graph_for(profile)
            self.assertIn("standards/orchestration", g.notes)
            self.assertTrue(g.notes["standards/orchestration"].core)
            self.assertEqual(g.problems, [])

    def user_notes_graph(self, profile, orch=None):
        data = self.tmp / ("u-" + (profile or "none") + (orch or ""))
        if profile:
            self.write_config(data, profile=profile)
        (data / "standards").mkdir(parents=True)
        (data / "notes").mkdir()
        # the user's own copy of a default orchestration note, without the marker
        (data / "standards" / "orchestration.md").write_text(
            "---\nkeywords: [delegate]\n---\n# My orchestration\nText.\n", encoding="utf-8")
        (data / "notes" / "my-delegation.md").write_text(
            "---\nlayer: orchestration\nkeywords: [delegate]\n---\n# My delegation\nText.\n",
            encoding="utf-8")
        (data / "notes" / "linker.md").write_text(
            "# Linker\n[[standards/orchestration]] and [[my-delegation]].\n", encoding="utf-8")
        saved = os.environ.pop("VAULT_ORCH", None)
        if orch:
            os.environ["VAULT_ORCH"] = orch
        try:
            return graph.Graph(graph.Paths(REPO_ROOT, data))
        finally:
            os.environ.pop("VAULT_ORCH", None)
            if saved is not None:
                os.environ["VAULT_ORCH"] = saved

    def test_user_overrides_and_marked_notes_skipped_when_off(self):
        for profile, orch in (("memory", None), ("full", "off"), (None, "off")):
            g = self.user_notes_graph(profile, orch)
            for nid in ("standards/orchestration", "notes/my-delegation"):
                self.assertNotIn(nid, g.notes, (profile, orch))
            self.assertIn("notes/linker", g.notes)
            self.assertEqual(g.problems, [], (profile, orch))

    def test_user_overrides_and_marked_notes_load_when_active(self):
        for profile in ("full", None):
            g = self.user_notes_graph(profile)
            self.assertEqual(g.notes["standards/orchestration"].title, "My orchestration")
            self.assertIn("notes/my-delegation", g.notes)
            self.assertEqual(g.problems, [])

    def test_missing_link_still_reported_under_memory(self):
        g = self.graph_for("memory")
        (g.paths.data / "notes" / "bad.md").write_text("# Bad\n[[nonexistent]]\n", encoding="utf-8")
        g2 = graph.Graph(g.paths)
        self.assertEqual(len(g2.problems), 1)


if __name__ == "__main__":
    unittest.main()


class TestDirectInstallCommands(Base):
    """`models --apply`, `codex-hooks --install` and `user-config --install` refuse a
    memory vault unless --force is given; dry runs and the full profile are unchanged.
    Each runs as a subprocess with HOME, CODEX_HOME and CLAUDE_CONFIG_DIR in the temp dir."""

    def setUp(self):
        super().setUp()
        self.codex = self.home / ".codex"
        self.claude = self.home / ".claude"
        self.claude.mkdir()
        self.codex.mkdir()
        self.env = dict(os.environ)
        for var in ("VAULT_ORCH", "VAULT_HOME"):
            self.env.pop(var, None)
        self.env.update({"HOME": str(self.home), "USERPROFILE": str(self.home),
                         "CODEX_HOME": str(self.codex), "CLAUDE_CONFIG_DIR": str(self.claude)})

    def run_cmd(self, data: Path, *args: str):
        env = dict(self.env, VAULT_DATA=str(data))
        return subprocess.run([sys.executable, str(TOOLS_DIR / "graph.py"), *args], env=env,
                              capture_output=True, text=True, encoding="utf-8", timeout=120)

    def data(self, profile: str) -> Path:
        data = self.tmp / f"data-{profile}"
        self.write_config(data, profile=profile)
        return data

    def commands(self):
        settings = self.tmp / "settings.json"
        agents = self.tmp / "claude-agents"
        hooks = self.tmp / "hooks.json"
        cagents = self.tmp / "codex-agents"
        return {
            "models": (["models", "--apply", "--settings", str(settings), "--agents-dir", str(agents)],
                       [settings]),
            "codex-hooks": (["codex-hooks", "--install", "--hooks", str(hooks),
                             "--agents-dir", str(cagents)], [hooks, cagents]),
            "codex-hooks-agents-only": (["codex-hooks", "--install", "--agents-only",
                                         "--hooks", str(hooks), "--agents-dir", str(cagents)],
                                        [cagents]),
            "user-config": (["user-config", "--install", "--data", "DATA"], [self.codex / "config.toml"]),
        }

    def invoke(self, data: Path, name: str, extra=()):
        args, written = self.commands()[name]
        args = [str(data) if a == "DATA" else a for a in args] + list(extra)
        return self.run_cmd(data, *args), written

    def test_refuses_under_memory(self):
        data = self.data("memory")
        for name in self.commands():
            with self.subTest(name):
                res, written = self.invoke(data, name)
                self.assertNotEqual(res.returncode, 0)
                self.assertIn("memory profile", res.stderr + res.stdout)
                self.assertIn("vault.config.json", res.stderr + res.stdout)
                self.assertEqual(len((res.stderr + res.stdout).strip().splitlines()), 1)
                self.assertFalse(any(p.exists() for p in written))

    def test_force_installs_under_memory(self):
        data = self.data("memory")
        for name in self.commands():
            with self.subTest(name):
                res, written = self.invoke(data, name, ["--force"])
                self.assertNotIn("memory profile", res.stderr + res.stdout)
                if name == "user-config" and sys.version_info < (3, 11):
                    continue  # no tomllib: the command declines to edit config.toml
                self.assertTrue(any(p.exists() for p in written), res.stdout + res.stderr)

    def test_unchanged_under_full(self):
        data = self.data("full")
        for name in self.commands():
            with self.subTest(name):
                res, written = self.invoke(data, name)
                self.assertNotIn("memory profile", res.stderr + res.stdout)
                if name == "user-config" and sys.version_info < (3, 11):
                    continue  # no tomllib: the command declines to edit config.toml
                self.assertTrue(any(p.exists() for p in written), res.stdout + res.stderr)

    def test_dry_runs_work_under_memory(self):
        data = self.data("memory")
        res = self.run_cmd(data, "codex-hooks", "--hooks", str(self.tmp / "h.json"),
                           "--agents-dir", str(self.tmp / "a"))
        self.assertEqual(res.returncode, 0, res.stderr)
        res = self.run_cmd(data, "models", "--settings", str(self.tmp / "s.json"),
                           "--agents-dir", str(self.tmp / "ag"))
        self.assertEqual(res.returncode, 0, res.stderr)
        res = self.run_cmd(data, "user-config", "--data", str(data))
        self.assertNotIn("memory profile", res.stderr + res.stdout)
