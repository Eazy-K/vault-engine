"""`uninstall` tests. Everything lives in a temp HOME / CODEX_HOME / CLAUDE_CONFIG_DIR."""
from __future__ import annotations

import importlib.util
import io
import json
import os
import sys
import tempfile
import types
import unittest
from argparse import Namespace
from contextlib import redirect_stdout
from pathlib import Path

for _var in ("VAULT_DATA", "VAULT_HOME", "CLAUDE_CONFIG_DIR", "CODEX_HOME"):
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
import claude_hooks as ch  # noqa: E402
import codex_hooks as xh  # noqa: E402
import onboarding  # noqa: E402
import uninstall as un  # noqa: E402
import user_config as uc  # noqa: E402

USER_CMD = "python C:/mine/my-hook.py"


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.home, self.codex, self.claude = root / "home", root / "codex", root / "claude"
        self.data = root / "ws" / "vault"
        for d in (self.home, self.codex, self.claude, self.data):
            d.mkdir(parents=True)
        env = {"HOME": str(self.home), "USERPROFILE": str(self.home),
               "CODEX_HOME": str(self.codex), "CLAUDE_CONFIG_DIR": str(self.claude)}
        old = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        self.addCleanup(self._restore, old)
        self.settings = self.claude / "settings.json"
        self.hooks = self.codex / "hooks.json"

    @staticmethod
    def _restore(old):
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def run_cmd(self, apply=False, orchestration=False, expect_code=0):
        out = io.StringIO()
        with redirect_stdout(out):
            try:
                un.cmd_uninstall(Namespace(apply=apply, orchestration=orchestration,
                                           data=str(self.data)))
            except SystemExit as exc:
                self.assertEqual(exc.code, expect_code)
            else:
                self.fail("cmd_uninstall must end with sys.exit")
        return out.getvalue()

    def write_json(self, path, value):
        path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8", newline="\n")

    def read_json(self, path):
        return json.loads(path.read_text(encoding="utf-8"))

    def install_claude(self, extra=None):
        settings = extra or {}
        ch.merge(settings)
        self.write_json(self.settings, settings)

    def install_codex(self):
        settings, _ = xh.merge({})
        self.write_json(self.hooks, settings)

    def commands(self, path):
        text = path.read_text(encoding="utf-8") if path.exists() else ""
        return text


class ClaudeSettings(Base):
    def test_dry_run_writes_nothing(self):
        self.install_claude()
        before = self.settings.read_bytes()
        out = self.run_cmd()
        self.assertEqual(self.settings.read_bytes(), before)
        self.assertEqual([p.name for p in self.claude.iterdir()], ["settings.json"])
        self.assertIn("would remove", out)
        self.assertIn("not touched", out)
        self.assertIn("dry run", out)

    def test_full_undo_removes_everything_and_backs_up(self):
        self.install_claude()
        self.run_cmd(apply=True)
        self.assertFalse(self.settings.exists())  # nothing but engine entries was in it
        self.assertTrue(list(self.claude.glob("settings.json.bak-*")))

    def test_orchestration_keeps_memory_layer(self):
        self.install_claude()
        out = self.run_cmd(apply=True, orchestration=True)
        left = self.settings.read_text(encoding="utf-8")
        for name in ("reinforce-check.py", "git-guard.py", "statusline.py"):
            self.assertIn(name, left)
        for name in ("agent-guard.py", "read-guard.py", "context-warn.py", "delegation-warn.py",
                     "subagent-log.py", "permission-request.py", "orchestration-context.py"):
            self.assertNotIn(name, left)
        self.assertIn("kept (memory layer)", out)
        self.assertEqual(ch.orchestration_leftovers(self.settings), [])

    def test_user_hooks_and_settings_survive(self):
        user = {"type": "command", "command": USER_CMD}
        self.install_claude({"theme": "dark", "hooks": {
            "PreToolUse": [{"matcher": "Bash", "hooks": [user]}],
            "Notification": [{"hooks": [user]}]}})
        # a user handler sharing an entry with an engine one
        data = self.read_json(self.settings)
        data["hooks"]["Stop"][0]["hooks"].append(user)
        self.write_json(self.settings, data)
        self.run_cmd(apply=True)
        after = self.read_json(self.settings)
        self.assertEqual(after["theme"], "dark")
        self.assertNotIn("statusLine", after)
        self.assertEqual(after["hooks"]["Notification"], [{"hooks": [user]}])
        self.assertEqual(after["hooks"]["PreToolUse"], [{"matcher": "Bash", "hooks": [user]}])
        self.assertEqual(after["hooks"]["Stop"], [{"hooks": [user]}])
        self.assertEqual(set(after["hooks"]), {"PreToolUse", "Notification", "Stop"})

    def test_foreign_statusline_and_same_named_hook_kept(self):
        self.write_json(self.settings, {
            "statusLine": {"type": "command", "command": "python C:/mine/line.py"},
            "hooks": {"PreToolUse": [{"hooks": [
                {"type": "command", "command": "python C:/mine/git-guard.py"}]}]}})
        before = self.settings.read_bytes()
        out = self.run_cmd(apply=True)
        self.assertEqual(self.settings.read_bytes(), before)
        self.assertIn("nothing to remove", out)

    def test_idempotent(self):
        self.install_claude({"theme": "dark"})
        self.run_cmd(apply=True)
        snapshot = {p.name: p.read_bytes() for p in self.claude.iterdir()}
        out = self.run_cmd(apply=True)
        self.assertEqual({p.name: p.read_bytes() for p in self.claude.iterdir()}, snapshot)
        self.assertIn("nothing to remove", out)

    def test_model_listed_not_removed(self):
        self.install_claude({"model": "opus", "effortLevel": "high"})
        out = self.run_cmd(apply=True)
        after = self.read_json(self.settings)
        self.assertEqual((after["model"], after["effortLevel"]), ("opus", "high"))
        self.assertIn("`model` / `effortLevel`", out)

    def test_invalid_json_is_left_alone(self):
        self.settings.write_text("{not json", encoding="utf-8")
        out = self.run_cmd(apply=True)
        self.assertEqual(self.settings.read_text(encoding="utf-8"), "{not json")
        self.assertIn("cannot read", out)


class ExitCodeAndManualNotes(Base):
    def test_exit_code_1_when_an_error_line_is_printed(self):
        (self.codex / "config.toml").write_text(
            f"developer_instructions = \'\'\'\n{uc.BEGIN}\nx\n{uc.END}\n\'\'\'\n", encoding="utf-8", newline="\n")
        old = uc.tomllib
        uc.tomllib = None
        self.addCleanup(setattr, uc, "tomllib", old)
        for apply in (False, True):
            out = self.run_cmd(apply=apply, expect_code=1)
            self.assertIn("ERROR ", out)

    def test_exit_code_0_without_errors(self):
        self.assertNotIn("ERROR ", self.run_cmd())

    def test_routing_line_in_claude_md_is_listed_not_removed(self):
        line = f"@{self.data.resolve().as_posix()}/AGENTS.md"
        claude_md = self.claude / "CLAUDE.md"
        claude_md.write_text(line + "\n", encoding="utf-8", newline="\n")
        out = self.run_cmd(apply=True)
        self.assertEqual(claude_md.read_text(encoding="utf-8"), line + "\n")
        self.assertIn(f"routing line `{line}` in {claude_md}", out)

    def test_data_repo_hooks_path_is_listed(self):
        import subprocess
        subprocess.run(["git", "init", "-q"], cwd=self.data, check=True)
        self.assertNotIn("core.hooksPath", self.run_cmd())
        hooks = (graph.ENGINE / "tools" / "hooks").as_posix()
        subprocess.run(["git", "config", "core.hooksPath", hooks], cwd=self.data, check=True)
        out = self.run_cmd(apply=True)
        self.assertIn("core.hooksPath of the data repo", out)
        subprocess.run(["git", "config", "core.hooksPath", "elsewhere"], cwd=self.data, check=True)
        self.assertNotIn("core.hooksPath of the data repo", self.run_cmd())


class Files(Base):
    def _agents(self):
        agents = self.claude / "agents"
        agents.mkdir()
        for src in (TOOLS_DIR / "claude-agents").glob("*.md"):
            (agents / src.name).write_bytes(src.read_bytes())
        skill = self.claude / "skills" / "codex-worker"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_bytes((TOOLS_DIR / "claude-skills" / "codex-worker" / "SKILL.md").read_bytes())
        return agents, skill

    def test_identical_agents_and_skill_removed_edited_kept(self):
        agents, skill = self._agents()
        edited = agents / "worker-low.md"
        edited.write_text(edited.read_text(encoding="utf-8") + "\nmy rule\n", encoding="utf-8")
        mine = agents / "my-own.md"
        mine.write_text("mine", encoding="utf-8")
        out = self.run_cmd(apply=True, orchestration=True)
        self.assertEqual(sorted(p.name for p in agents.iterdir()), ["my-own.md", "worker-low.md"])
        self.assertFalse(skill.exists())
        self.assertFalse((self.claude / "skills").exists())
        self.assertIn("worker-low.md", out)
        self.assertIn("differs from every shipped version", out)

    def test_empty_agents_dir_removed(self):
        agents, _ = self._agents()
        self.run_cmd(apply=True, orchestration=True)
        self.assertFalse(agents.exists())

    def test_codex_hooks_and_workers(self):
        self.install_codex()
        agents = self.codex / "agents"
        agents.mkdir()
        for src in xh.AGENTS_DIR.glob("worker-*.toml"):
            (agents / src.name).write_bytes(src.read_bytes())
        edited = agents / "worker-low.toml"
        edited.write_text(edited.read_text(encoding="utf-8") + "# mine\n", encoding="utf-8")
        self.run_cmd(apply=True, orchestration=True)
        left = self.hooks.read_text(encoding="utf-8")
        self.assertIn("orchestration-context.py", left)  # the pointer hook is memory layer
        for name in ("agent-guard.py", "context-warn.py", "delegation-warn.py",
                     "git-guard.py", "subagent-log.py"):
            self.assertNotIn(name, left)
        self.assertEqual([p.name for p in agents.iterdir()], ["worker-low.toml"])
        self.assertEqual(xh.leftovers(self.hooks, agents)[0], [])
        self.run_cmd(apply=True)  # full undo takes the pointer entry, the file goes
        self.assertFalse(self.hooks.exists())
        self.assertTrue(list(self.codex.glob("hooks.json.bak-*")))

    def test_codex_blocks_removed_user_text_kept(self):
        instr = f"{uc.BEGIN}\nrule one\n{uc.END}"
        (self.codex / "config.toml").write_text(
            f'model = "x"\n\ndeveloper_instructions = \'\'\'\nmy own\n\n{instr}\n\'\'\'\n'
            "tool_output_token_limit = 3000\n\n[hooks.state]\na = 1\n", encoding="utf-8", newline="\n")
        (self.codex / "rules").mkdir()
        rules = self.codex / "rules" / "default.rules"
        rules.write_text(f'prefix_rule(pattern=["a"])\n\n{uc.BEGIN}\nx\n{uc.END}\n', encoding="utf-8", newline="\n")
        out = self.run_cmd(apply=True, expect_code=1 if uc.tomllib is None else 0)
        toml = (self.codex / "config.toml").read_text(encoding="utf-8")
        self.assertEqual(rules.read_text(encoding="utf-8"), 'prefix_rule(pattern=["a"])\n')
        if uc.tomllib is None:  # Python 3.10: config.toml is declined, not edited
            self.assertIn(uc.BEGIN, toml)
            self.assertIn("tomllib", out)
            return
        self.assertNotIn("vault-engine", toml)
        self.assertIn("my own", toml)
        self.assertIn("tool_output_token_limit = 3000", toml)
        self.assertIn("[hooks.state]", toml)
        self.assertEqual(rules.read_text(encoding="utf-8"), 'prefix_rule(pattern=["a"])\n')
        self.assertIn("tool_output_token_limit", out)
        self.assertIn("[hooks.state]", out)
        # only-ours key disappears entirely
        (self.codex / "config.toml").write_text(
            f"developer_instructions = '''\n{instr}\n'''\nmodel = \"x\"\n", encoding="utf-8", newline="\n")
        self.run_cmd(apply=True)
        self.assertEqual((self.codex / "config.toml").read_text(encoding="utf-8"), 'model = "x"\n')

    def test_orchestration_keeps_config_blocks(self):
        text = f"developer_instructions = '''\n{uc.BEGIN}\nrule\n{uc.END}\n'''\n"
        (self.codex / "config.toml").write_text(text, encoding="utf-8", newline="\n")
        self.run_cmd(apply=True, orchestration=True)
        self.assertEqual((self.codex / "config.toml").read_text(encoding="utf-8"), text)

    def test_workspace_blocks(self):
        ws = self.data.parent
        (ws / "AGENTS.md").write_text(f"# mine\n\n{uc.WS_BEGIN}\nvault\n{uc.WS_END}\n", encoding="utf-8", newline="\n")
        (ws / "CLAUDE.md").write_text(f"{uc.WS_BEGIN}\nvault\n{uc.WS_END}\n", encoding="utf-8", newline="\n")
        self.run_cmd(apply=True)
        self.assertEqual((ws / "AGENTS.md").read_text(encoding="utf-8"), "# mine\n")
        self.assertFalse((ws / "CLAUDE.md").exists())
        self.assertTrue(list(ws.glob("AGENTS.md.bak-*")))

    def test_unsplice_round_trips_splice(self):
        for body in ("", "a\nb\n", "a\n\nb"):
            spliced = uc.splice(body, f"{uc.BEGIN}\nx\n{uc.END}")
            self.assertEqual(un.unsplice(spliced, uc.BEGIN, uc.END), body.rstrip("\n") + "\n" if body.strip() else "")
        with self.assertRaises(uc.ConfigError):
            un.unsplice(f"{uc.BEGIN}\nx\n", uc.BEGIN, uc.END)


class Doctor(Base):
    def test_doctor_lists_no_leftovers_after_orchestration_removal(self):
        self.install_claude()
        self.install_codex()
        agents = self.claude / "agents"
        agents.mkdir()
        (agents / "worker-low.md").write_bytes((TOOLS_DIR / "claude-agents" / "worker-low.md").read_bytes())
        self.assertTrue(onboarding._memory_leftovers(self.data, ch, xh))
        self.run_cmd(apply=True, orchestration=True)
        self.assertEqual(onboarding._memory_leftovers(self.data, ch, xh), [])

    def test_missing_homes_do_not_crash(self):
        for d in (self.codex, self.claude):
            d.rmdir()
        out = self.run_cmd(apply=True)
        self.assertIn("nothing to remove", out)


if __name__ == "__main__":
    unittest.main()
