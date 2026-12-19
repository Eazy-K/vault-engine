"""Install-profile gaps: odd `profile` values, committing a profile switch, and the
leftovers of an earlier full install under the memory profile.

Everything runs in temp dirs (home, config dirs, git identity, environment).
Standard library `unittest` only.
"""
from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from argparse import Namespace
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))  # tests/ for bare sibling imports
from test_memory_profile import Base, TOOLS_DIR, claude_hooks, graph, onboarding

import codex_hooks  # noqa: E402  (TOOLS_DIR is on sys.path after test_memory_profile)

# value written to vault.config.json, and what read_install_profile must return
ACCEPTED = [("memory", "memory"), ("MEMORY", "memory"), (" memory ", "memory"),
            ("Memory\n", "memory"), ("full", "full"), ("FULL", "full"), (" Full ", "full")]
INVALID = ["banana", "", "   ", None, 1, 0, True, ["memory"], {"a": 1}]


def _raw_config(data: Path, text: str) -> None:
    data.mkdir(parents=True, exist_ok=True)
    (data / "vault.config.json").write_text(text, encoding="utf-8")


class TestProfileValues(Base):
    def test_reader_normalises_case_and_whitespace(self):
        for value, expected in ACCEPTED:
            with self.subTest(value=value):
                data = self.tmp / "d"
                self.write_config(data, profile=value)
                self.assertEqual(graph.read_install_profile(data), expected)
                self.assertIsNone(graph.invalid_profile_message(data))

    def test_invalid_values_mean_full_but_are_reported(self):
        for value in INVALID:
            with self.subTest(value=value):
                data = self.tmp / "d"
                self.write_config(data, profile=value)
                self.assertEqual(graph.read_install_profile(data), "full")
                message = graph.invalid_profile_message(data)
                self.assertIn(json.dumps(value), message)
                self.assertIn('"memory"', message)
                self.assertIn('"full"', message)
                self.assertIn("vault.config.json", message)

    def test_missing_key_file_or_broken_json_are_not_reported(self):
        data = self.tmp / "d"
        self.assertIsNone(graph.invalid_profile_message(data))
        self.assertIsNone(graph.invalid_profile_message(None))
        self.write_config(data)
        self.assertIsNone(graph.invalid_profile_message(data))
        _raw_config(data, "{not json")
        self.assertIsNone(graph.invalid_profile_message(data))
        _raw_config(data, "[1, 2]")
        self.assertIsNone(graph.invalid_profile_message(data))


class TestClaudeHooksValues(Base):
    def install(self, data: Path) -> tuple[dict, str]:
        settings = self.tmp / "settings.json"
        settings.unlink(missing_ok=True)
        args = Namespace(install=True, fix_permissions=False, settings=str(settings),
                         data=str(data))
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
            claude_hooks.cmd_claude_hooks(args)
        return json.loads(settings.read_text(encoding="utf-8")), err.getvalue()

    def test_accepted_values_pick_the_profile_without_warning(self):
        for value, expected in ACCEPTED:
            with self.subTest(value=value):
                data = self.tmp / "d"
                self.write_config(data, profile=value)
                settings, err = self.install(data)
                self.assertEqual(err, "")
                self.assertEqual("agent-guard.py" in json.dumps(settings), expected == "full")

    def test_invalid_values_install_full_with_one_warning_line(self):
        for value in INVALID:
            with self.subTest(value=value):
                data = self.tmp / "d"
                self.write_config(data, profile=value)
                settings, err = self.install(data)
                self.assertIn("agent-guard.py", json.dumps(settings))
                lines = err.strip().splitlines()
                self.assertEqual(len(lines), 1, err)
                self.assertIn("warning", lines[0])
                self.assertIn(json.dumps(value), lines[0])

    def test_missing_key_or_file_is_silent(self):
        data = self.tmp / "d"
        self.write_config(data)
        self.assertEqual(self.install(data)[1], "")
        shutil.rmtree(data)
        data.mkdir()
        self.assertEqual(self.install(data)[1], "")


class TestRefusingCommandsValues(Base):
    def setUp(self):
        super().setUp()
        self.codex = self.home / ".codex"
        self.claude = self.home / ".claude"
        self.codex.mkdir()
        self.claude.mkdir()
        self.env = dict(os.environ)
        for var in ("VAULT_ORCH", "VAULT_HOME"):
            self.env.pop(var, None)
        self.env.update({"HOME": str(self.home), "USERPROFILE": str(self.home),
                         "CODEX_HOME": str(self.codex), "CLAUDE_CONFIG_DIR": str(self.claude)})

    def run_cmd(self, data: Path, *args: str):
        env = dict(self.env, VAULT_DATA=str(data))
        return subprocess.run([sys.executable, str(TOOLS_DIR / "graph.py"), *args], env=env,
                              capture_output=True, text=True, encoding="utf-8", timeout=120)

    def codex_install(self, data: Path):
        return self.run_cmd(data, "codex-hooks", "--install", "--hooks", str(self.tmp / "h.json"),
                            "--agents-dir", str(self.tmp / "a"))

    def test_uppercase_memory_refuses(self):
        for value in ("MEMORY", " memory "):
            with self.subTest(value=value):
                data = self.tmp / "d"
                self.write_config(data, profile=value)
                res = self.run_cmd(data, "codex-hooks", "--install", "--agents-only",
                                   "--hooks", str(self.tmp / "h.json"),
                                   "--agents-dir", str(self.tmp / "a"))
                self.assertNotEqual(res.returncode, 0)
                self.assertIn("memory profile", res.stderr)
                self.assertNotIn("warning", res.stderr)
                # the plain install is memory too: only the pointer hook, no workers
                res = self.codex_install(data)
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertFalse((self.tmp / "a").exists())
                self.assertTrue((self.tmp / "h.json").exists())
                (self.tmp / "h.json").unlink()

    def test_unknown_value_warns_once_and_proceeds_on_each_command(self):
        data = self.tmp / "d"
        self.write_config(data, profile="banana")
        runs = {
            "codex-hooks": self.codex_install(data),
            "models": self.run_cmd(data, "models", "--apply", "--settings", str(self.tmp / "s.json"),
                                   "--agents-dir", str(self.tmp / "ca")),
            "user-config": self.run_cmd(data, "user-config", "--install", "--data", str(data)),
            "setup": self.run_cmd(data, "setup", "--data", str(data), "--yes", "--no-env",
                                  "--no-agents", "--no-machine"),
        }
        for name, res in runs.items():
            with self.subTest(name):
                warnings = [l for l in res.stderr.splitlines() if "warning" in l]
                self.assertEqual(len(warnings), 1, res.stderr)
                self.assertIn('"banana"', warnings[0])
                self.assertNotIn("memory profile", res.stderr)

    def test_missing_key_is_silent(self):
        data = self.tmp / "d"
        self.write_config(data)
        res = self.codex_install(data)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertNotIn("warning", res.stderr)

    def test_update_and_init_warn(self):
        update = sys.modules.get("update") or __import__("update")
        data = self.tmp / "d"
        self.write_config(data, profile="banana")
        args = Namespace(check=False, all=False, post_only=False, data=str(data), to=None,
                         apply_agents=False, yes=False)
        with mock.patch.object(update, "channel", return_value=("prerelease", "x")), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
            with self.assertRaises(SystemExit):
                update.cmd_update(args)
        self.assertEqual(len([l for l in err.getvalue().splitlines() if "warning" in l]), 1)
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
            self.init(data)
        self.assertIn('"banana"', err.getvalue())
        # --profile rewrites the value, so there is nothing left to warn about
        _raw_config(data, json.dumps({"profile": "banana"}))
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
            self.init(data, profile="memory")
        self.assertEqual(err.getvalue(), "")


class DoctorBase(Base):
    def doctor(self, data: Path) -> str:
        env = {"VAULT_ENGINE": str(graph.ENGINE), "VAULT_DATA": str(data),
               "PATH": os.environ.get("PATH", "")}
        env.update({k: v for k, v in os.environ.items() if k.startswith("GIT_")})
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch("pathlib.Path.home", return_value=self.home), \
                mock.patch("onboarding.urllib.request.urlopen", side_effect=OSError("no ollama")), \
                redirect_stdout(io.StringIO()) as buf:
            with self.assertRaises(SystemExit):
                onboarding.cmd_doctor(Namespace())
        return buf.getvalue()


class TestDoctorProfileValue(DoctorBase):
    def test_warns_for_each_invalid_value(self):
        (self.home / ".claude").mkdir()
        for value in INVALID:
            with self.subTest(value=value):
                data = self.tmp / "d"
                self.write_config(data, profile=value)
                out = self.doctor(data)
                lines = [l for l in out.splitlines() if l.startswith("WARN") and '"profile" is' in l]
                self.assertEqual(len(lines), 1, out)
                self.assertIn(json.dumps(value), lines[0])
                self.assertIn('"memory" and "full"', lines[0])
                self.assertIn("vault.config.json", lines[0])
                self.assertNotIn("install profile: memory", out)

    def test_accepted_and_missing_values_are_silent(self):
        (self.home / ".claude").mkdir()
        for value, expected in ACCEPTED:
            with self.subTest(value=value):
                data = self.tmp / "d"
                self.write_config(data, profile=value)
                out = self.doctor(data)
                self.assertNotIn('"profile" is', out)
                self.assertEqual("install profile: memory" in out, expected == "memory")
        data = self.tmp / "d2"
        self.write_config(data)
        self.assertNotIn('"profile" is', self.doctor(data))


class TestInitCommitsProfileSwitch(Base):
    def git(self, repo: Path, *args: str) -> str:
        return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                              encoding="utf-8").stdout

    def test_switch_is_committed_and_reported(self):
        data = self.tmp / "d"
        self.init(data, profile="full")
        head = self.git(data, "rev-parse", "HEAD")
        out = self.init(data, profile="memory")
        self.assertIn("profile: full -> memory", out)
        self.assertIn("committed in the data repo: chore: set install profile to memory", out)
        self.assertNotEqual(self.git(data, "rev-parse", "HEAD"), head)
        self.assertEqual(self.git(data, "status", "--porcelain").strip(), "")
        self.assertIn("set install profile to memory", self.git(data, "log", "-1", "--format=%s"))
        self.assertIn("doctor", out)  # points at the leftovers
        back = self.init(data, profile="full")
        self.assertIn("profile: memory -> full", back)
        self.assertNotIn("the leftovers", back)  # (not "leftovers": a checkout path may hold it)
        self.assertEqual(self.git(data, "status", "--porcelain").strip(), "")

    def test_same_profile_makes_no_commit(self):
        data = self.tmp / "d"
        self.init(data, profile="memory")
        head = self.git(data, "rev-parse", "HEAD")
        out = self.init(data, profile="memory")
        self.assertNotIn("profile:", out)
        self.assertEqual(self.git(data, "rev-parse", "HEAD"), head)

    def test_without_git_identity_says_how_to_commit(self):
        data = self.tmp / "d"
        self.init(data, profile="full")
        empty = self.tmp / "empty-gitconfig"
        empty.write_text("[user]\n\tuseConfigOnly = true\n", encoding="utf-8")
        with mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(empty)}):
            out = self.init(data, profile="memory")
        self.assertIn("profile: full -> memory", out)
        self.assertIn("commit it yourself", out)
        self.assertIn("vault.config.json", self.git(data, "status", "--porcelain"))


class TestDoctorLeftovers(DoctorBase):
    def setUp(self):
        super().setUp()
        self.claude = self.home / ".claude"
        self.codex = self.home / ".codex"
        self.claude.mkdir()
        self.codex.mkdir()

    def make_data(self, profile: str) -> Path:
        data = self.tmp / "data"
        self.init(data, profile=profile)
        return data

    def install_full_pieces(self):
        settings = claude_hooks._load(self.claude / "settings.json")
        claude_hooks.merge(settings)
        # the user's own hook, agent and skill sit next to the engine's
        settings["hooks"]["PreToolUse"].append(
            {"matcher": "Bash", "hooks": [{"type": "command", "command": "python my-own-hook.py"}]})
        (self.claude / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
        agents = self.claude / "agents"
        agents.mkdir()
        for src in (graph.ENGINE / "tools" / "claude-agents").glob("*.md"):
            shutil.copy2(src, agents / src.name)
        (agents / "my-own-agent.md").write_text("mine", encoding="utf-8")
        for src in (graph.ENGINE / "tools" / "claude-skills").glob("*/SKILL.md"):
            dest = self.claude / "skills" / src.parent.name
            dest.mkdir(parents=True)
            shutil.copy2(src, dest / "SKILL.md")
        (self.claude / "skills" / "my-own-skill").mkdir()
        (self.claude / "skills" / "my-own-skill" / "SKILL.md").write_text("mine", encoding="utf-8")
        hooks, _ = codex_hooks.merge({"hooks": {"Stop": [
            {"hooks": [{"type": "command", "command": "python my-codex-hook.py"}]}]}})
        (self.codex / "hooks.json").write_text(json.dumps(hooks), encoding="utf-8")
        (self.codex / "agents").mkdir()
        for src in codex_hooks.AGENTS_DIR.glob("worker-*.toml"):
            shutil.copy2(src, self.codex / "agents" / src.name)
        (self.codex / "agents" / "my-own.toml").write_text("mine", encoding="utf-8")

    def block(self, out: str) -> str:
        marker = "orchestration pieces from an earlier full install"
        lines = out.splitlines()
        start = next((i for i, l in enumerate(lines) if marker in l), None)
        if start is None:
            return ""
        end = start + 1
        while end < len(lines) and lines[end].startswith("      "):
            end += 1
        return "\n".join(lines[start:end])

    def test_leftovers_listed_under_memory(self):
        data = self.make_data("memory")
        self.install_full_pieces()
        out = self.doctor(data)
        block = self.block(out)
        self.assertTrue(block.startswith("INFO"), out)
        self.assertEqual(out.count("orchestration pieces from an earlier full install"), 1)
        self.assertIn("inactive", block)
        self.assertIn("still installed", block)
        self.assertIn("docs/commands.md", block)
        self.assertIn("docs/agent-setup.md", block)
        for expected in ("agent-guard (PreToolUse)", "read-guard (PreToolUse)",
                         "budget-guard (PreToolUse)", "context-warn (UserPromptSubmit)",
                         "delegation-warn (PostToolUse)", "delegation-warn (Stop)",
                         "subagent-log (SubagentStop)", "permission-request (PermissionRequest)",
                         "orchestration-context (SessionStart)", "worker-low.md", "worker-verify.md",
                         "codex-worker", "agent-guard.py (PreToolUse)", "git-guard.py (PreToolUse)",
                         "worker-low.toml",
                         "worker-viewer.toml"):
            self.assertIn(expected, block)
        # the Codex vault-pointer hook is installed under memory on purpose
        self.assertNotIn("orchestration-context.py", block)
        for foreign in ("my-own", "my-codex-hook"):
            self.assertNotIn(foreign, block)
        # the memory hooks are not leftovers
        self.assertNotIn("reinforce-check", block)
        self.assertNotIn("git-guard (", block)
        self.assertNotIn("FAIL", "\n".join(l for l in out.splitlines() if "orchestration" in l))

    def test_only_engine_parts_are_listed_when_user_has_look_alikes(self):
        data = self.make_data("memory")
        (self.claude / "agents").mkdir()
        (self.claude / "agents" / "my-own-agent.md").write_text("mine", encoding="utf-8")
        (self.claude / "settings.json").write_text(json.dumps({"hooks": {"PreToolUse": [
            {"hooks": [{"type": "command", "command": "python my-own-hook.py"}]}]}}),
            encoding="utf-8")
        self.assertEqual(self.block(self.doctor(data)), "")

    def test_clean_memory_install_has_no_block(self):
        data = self.make_data("memory")
        settings = self.claude / "settings.json"
        merged, _ = claude_hooks.merge({}, claude_hooks.MEMORY_HOOKS)
        settings.write_text(json.dumps(merged), encoding="utf-8")
        self.assertEqual(self.block(self.doctor(data)), "")

    def test_no_block_under_full(self):
        data = self.make_data("full")
        self.install_full_pieces()
        self.assertEqual(self.block(self.doctor(data)), "")
        data2 = self.tmp / "data2"
        self.write_config(data2)
        self.assertEqual(self.block(self.doctor(data2)), "")


if __name__ == "__main__":
    unittest.main()
