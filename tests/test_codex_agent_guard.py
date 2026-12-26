"""Codex PreToolUse agent-guard: worker-only spawns, fail-open behavior."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
import sys as _sys
from pathlib import Path as _P
_sys.path.insert(0, str(_P(__file__).resolve().parent))
import _isolation  # noqa: E402,F401  (scrubs VAULT_DATA/VAULT_HOME)

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "tools" / "codex-hooks" / "agent-guard.py"


def setUpModule():
    """Never read the real ~/.codex: installed profiles there override the shipped ones."""
    home = tempfile.TemporaryDirectory()
    unittest.addModuleCleanup(home.cleanup)
    env = mock.patch.dict(os.environ, {"CODEX_HOME": home.name})
    env.start()
    unittest.addModuleCleanup(env.stop)


def invoke(payload, env=None, raw=None):
    result = subprocess.run(
        [sys.executable, str(SCRIPT)],
        input=raw if raw is not None else json.dumps(payload),
        text=True, capture_output=True, env=env)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout) if result.stdout.strip() else None


def spawn(tool, args):
    return invoke({"tool_name": tool, "tool_input": args})


class TestCodexAgentGuard(unittest.TestCase):
    def test_workers_with_defaults_or_matching_overrides_pass(self):
        self.assertIsNone(spawn("spawn_agent", {"agent_type": "worker-low"}))
        self.assertIsNone(spawn("Agent", {"agent_type": "worker-medium",
                                           "model": "gpt-6.1-sol", "reasoning_effort": "medium"}))

    def test_unapproved_role_model_and_effort_are_denied(self):
        for args in ({"agent_type": "default"}, {"agent_type": "explorer"}, {},
                     {"agent_type": "worker-low", "model": "gpt-6-sol"},
                     {"agent_type": "worker-low", "reasoning_effort": "high"},
                     {"agent_type": "worker-medium", "reasoning_effort": "high"}):
            with self.subTest(args=args):
                out = spawn("spawn_agent", args)
                self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
                self.assertEqual(out["hookSpecificOutput"]["hookEventName"], "PreToolUse")

    def test_default_denied_with_specific_reason(self):
        out = spawn("spawn_agent", {"agent_type": "default"})
        reason = out["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertIn("built-in default agent is not allowed", reason)
        self.assertIn("worker-low", reason)
        self.assertIn("worker-medium", reason)

    def test_unknown_role_denied(self):
        out = spawn("spawn_agent", {"agent_type": "Explore"})
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_real_codex_spawn_shape_and_namespaced_names(self):
        # Shape of a real top-level spawn_agent call (collaboration namespace), anonymized.
        real = {"task_name": "audit", "agent_type": "worker-low", "fork_turns": "none",
                "message": "do the thing"}
        self.assertIsNone(spawn("spawn_agent", real))
        self.assertIsNone(spawn("collaboration.spawn_agent", real))
        out = spawn("collaboration.spawn_agent", dict(real, agent_type="default"))
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_is_spawn_name_set(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("agent_guard_mod", SCRIPT)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        for name in ("Agent", "spawn_agent", "collaboration.spawn_agent", "collaborationspawn_agent",
                     "collaboration/spawn_agent", "a:spawn_agent"):
            self.assertTrue(mod._is_spawn(name), name)
        for name in ("spawn_agent_extra", "send_input", "Bash", "xspawn_agent", "wait_agent", None):
            self.assertFalse(mod._is_spawn(name), name)

    def test_code_mode_exec_is_never_denied(self):
        script = 'const r = await tools.exec_command({cmd:"git status"}); text(r.output);'
        self.assertIsNone(invoke({"tool_name": "exec", "tool_input": script}))
        self.assertIsNone(spawn("exec_command", {"cmd": "git status"}))
        self.assertIsNone(spawn("wait_agent", {"agent_type": "default"}))

    def test_other_tools_and_malformed_input_fail_open(self):
        self.assertIsNone(spawn("Bash", {"agent_type": "default"}))
        for raw in ("", "not json", "[]", '{"tool_name": "spawn_agent", "tool_input": 3}'):
            with self.subTest(raw=raw):
                self.assertIsNone(invoke(None, raw=raw))

    def test_env_switch_disables_guard(self):
        env = dict(os.environ, VAULT_AGENT_GUARD="off")
        self.assertIsNone(invoke({"tool_name": "spawn_agent",
                                  "tool_input": {"agent_type": "default"}}, env=env))


class TestInstalledProfiles(unittest.TestCase):
    """The installed <CODEX_HOME>/agents/<role>.toml wins over the shipped file, per key."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        (self.home / "agents").mkdir()
        self.env = dict(os.environ, CODEX_HOME=str(self.home))
        self.env.pop("VAULT_AGENT_GUARD", None)

    def install(self, role, text):
        (self.home / "agents" / f"{role}.toml").write_text(text, encoding="utf-8")

    def reason(self, role="worker-low", **args):
        out = invoke({"tool_name": "spawn_agent", "tool_input": {"agent_type": role, **args}},
                     env=self.env)
        return out["hookSpecificOutput"]["permissionDecisionReason"] if out else None

    def assert_shipped(self):
        self.assertIsNone(self.reason(model="gpt-6.1-sol", reasoning_effort="low"))
        self.assertIn("must use model gpt-6.1-sol", self.reason(model="my-model"))

    def test_installed_model_and_effort_win(self):
        self.install("worker-low", 'model = "my-model"\nmodel_reasoning_effort = "high"\n')
        self.assertIsNone(self.reason(model="my-model", reasoning_effort="high"))
        self.assertIn("must use model my-model", self.reason(model="gpt-6.1-sol"))
        self.assertIn("reasoning_effort high", self.reason(reasoning_effort="low"))

    def test_no_installed_file_uses_shipped(self):
        self.assert_shipped()

    def test_invalid_installed_file_uses_shipped(self):
        for text in ('model = "my-model"\nbroken ===\n"""', 'model = "my-model\n', "[oops\n"):
            with self.subTest(text=text):
                self.install("worker-low", text)
                self.assert_shipped()
        (self.home / "agents" / "worker-low.toml").write_bytes(b"\xff\xfe\x00")
        self.assert_shipped()

    def test_partial_file_falls_back_per_key(self):
        for text in ('model = "my-model"\n', 'model = "my-model"\nmodel_reasoning_effort = ""\n',
                     'model = "my-model"\nmodel_reasoning_effort = 3\n'):
            with self.subTest(text=text):
                self.install("worker-low", text)
                self.assertIsNone(self.reason(model="my-model", reasoning_effort="low"))

    def test_extra_installed_role_is_not_allowed(self):
        self.install("worker-foo", 'name = "worker-foo"\nmodel = "m"\nmodel_reasoning_effort = "low"\n')
        self.assertIn("only worker-low, worker-medium may", self.reason("worker-foo"))


class TestShippedProfileFailures(unittest.TestCase):
    """A broken codex_profiles.py or shipped toml must not let every spawn pass."""

    def setUp(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("agent_guard_failures", SCRIPT)
        self.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.mod)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.mod.AGENTS_DIR = self.agents = Path(tmp.name)
        for role in ("worker-low", "worker-medium"):
            self.ship(role)

    def ship(self, role, extra="", encoding="utf-8"):
        (self.agents / f"{role}.toml").write_text(
            f'name = "{role}"\nmodel = "gpt-6.1-sol"\n'
            f'model_reasoning_effort = "low"\n{extra}', encoding=encoding)

    def assert_enforced(self, *roles):
        profiles = self.mod._profiles()
        self.assertEqual(set(profiles), set(roles))
        for args in [{"agent_type": "default"}] + [{"agent_type": r, "model": "x"} for r in roles]:
            self.assertIsNotNone(self.mod.decide(
                {"tool_name": "spawn_agent", "tool_input": args}, profiles), args)
        for role in roles:
            self.assertIsNone(self.mod.decide(
                {"tool_name": "spawn_agent",
                 "tool_input": {"agent_type": role, "model": "gpt-6.1-sol"}}, profiles))

    def test_codex_profiles_cannot_be_loaded(self):
        with mock.patch.object(self.mod, "_profile_values", side_effect=OSError("gone")):
            self.assert_enforced("worker-low", "worker-medium")

    def test_invalid_shipped_toml(self):
        self.ship("worker-low", extra="[oops\n")
        self.assert_enforced("worker-low", "worker-medium")
        (self.agents / "worker-low.toml").write_bytes(b"\xff\xfe\x00")
        self.assert_enforced("worker-medium")

    def test_shipped_toml_with_bom(self):
        self.ship("worker-low", encoding="utf-8-sig")
        self.assert_enforced("worker-low", "worker-medium")


class TestProfilesRestricted(unittest.TestCase):
    def test_extra_profile_files_are_not_allowed_agent_types(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("codex_agent_guard", SCRIPT)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        with tempfile.TemporaryDirectory() as tmp:
            agents = Path(tmp)
            for role, effort in (("worker-low", "low"), ("worker-medium", "medium"),
                                 ("worker-foo", "high"), ("worker-high", "high")):
                (agents / f"{role}.toml").write_text(
                    "\n".join([f'name = "{role}"', 'model = "gpt-6.1-sol"',
                                f'model_reasoning_effort = "{effort}"']),
                    encoding="utf-8")
            mod.AGENTS_DIR = agents
            profiles = mod._profiles()
            self.assertEqual(set(profiles), {"worker-low", "worker-medium"})
            for role in ("worker-low", "worker-medium"):
                self.assertIsNone(mod.decide(
                    {"tool_name": "spawn_agent", "tool_input": {"agent_type": role}}, profiles))
            for role in ("worker-foo", "worker-high"):
                self.assertIsNotNone(mod.decide(
                    {"tool_name": "spawn_agent", "tool_input": {"agent_type": role}}, profiles))


class TestClaudeOnlyDesignRoles(unittest.TestCase):
    """worker-design / worker-design-verify are Claude Code only (task 0066)."""

    def test_design_roles_denied(self):
        for role in ("worker-design", "worker-design-verify", "worker-viewer", "worker-advisor"):
            for args in ({"agent_type": role}, {"agent_type": role, "model": "gpt-6.1-sol"}):
                with self.subTest(args=args):
                    out = spawn("spawn_agent", args)
                    self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_design_profile_file_is_still_not_an_allowed_agent_type(self):
        # Even a worker-design.toml dropped into codex-agents/ must not be accepted:
        # the Codex guard's roles come from model_config.WORKER_ROLES, which stays
        # free of the Claude-only design roles.
        import importlib.util
        spec = importlib.util.spec_from_file_location("codex_agent_guard_design", SCRIPT)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.assertNotIn("worker-design", mod._worker_roles())
        self.assertNotIn("worker-design-verify", mod._worker_roles())
        self.assertNotIn("worker-viewer", mod._worker_roles())
        self.assertNotIn("worker-advisor", mod._worker_roles())
        with tempfile.TemporaryDirectory() as tmp:
            agents = Path(tmp)
            for role in ("worker-low", "worker-medium", "worker-design", "worker-design-verify",
                         "worker-viewer"):
                (agents / f"{role}.toml").write_text(
                    "\n".join([f'name = "{role}"', 'model = "gpt-6.1-sol"',
                                'model_reasoning_effort = "medium"']), encoding="utf-8")
            mod.AGENTS_DIR = agents
            self.assertEqual(set(mod._profiles()), {"worker-low", "worker-medium"})


class TestAgentGuardLog(unittest.TestCase):
    def run_guard(self, payload, data, **extra):
        env = {**os.environ, "VAULT_DATA": str(data)}
        env.pop("VAULT_AGENT_GUARD", None)
        env.pop("VAULT_CODEX_DEPTH", None)
        env.update(extra)
        return invoke(payload, env=env)

    def entries(self, data):
        log = Path(data) / ".graph" / "usage.log"
        if not log.exists():
            return []
        return [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]

    def test_deny_and_allow_are_logged_without_message(self):
        with tempfile.TemporaryDirectory() as d:
            out = self.run_guard({"tool_name": "spawn_agent", "tool_input": {
                "agent_type": "default", "message": "SECRET"}}, d)
            self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
            self.assertIsNone(self.run_guard({"tool_name": "spawn_agent", "tool_input": {
                "agent_type": "worker-low", "message": "SECRET"}}, d))
            deny, allow = self.entries(d)
            self.assertEqual((deny["event"], deny["agent"], deny["decision"], deny["agent_type"]),
                             ("agent_guard", "codex", "deny", "default"))
            self.assertIn("reason", deny)
            self.assertEqual((allow["decision"], allow["agent_type"]), ("allow", "worker-low"))
            self.assertNotIn("reason", allow)
            self.assertNotIn("SECRET", (Path(d) / ".graph" / "usage.log").read_text(encoding="utf-8"))

    def test_log_has_session_codex_mode_and_subagent(self):
        with tempfile.TemporaryDirectory() as d:
            spawn_payload = {"tool_name": "spawn_agent", "session_id": "s-1",
                             "tool_input": {"agent_type": "worker-low"}}
            self.run_guard(spawn_payload, d)
            self.run_guard(dict(spawn_payload, agent_id="a1"), d)
            self.run_guard(spawn_payload, d, VAULT_CODEX_DEPTH="2")
            direct, sub, wrapped = self.entries(d)
            self.assertEqual((direct["session"], direct["codex_mode"], direct["subagent"]),
                             ("s-1", "direct", False))
            self.assertEqual((sub["codex_mode"], sub["subagent"]), ("direct", True))
            self.assertEqual((wrapped["codex_mode"], wrapped["subagent"]), ("wrapped", False))

    def test_non_spawn_and_off_switch_log_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            self.run_guard({"tool_name": "exec", "tool_input": {}}, d)
            self.run_guard({"tool_name": "spawn_agent", "tool_input": {"agent_type": "x"}}, d,
                           VAULT_AGENT_GUARD="off")
            self.assertEqual(self.entries(d), [])

    def test_logging_failure_keeps_deny_output(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / ".graph").write_text("not a dir", encoding="utf-8")
            out = self.run_guard({"tool_name": "spawn_agent",
                                  "tool_input": {"agent_type": "default"}}, d)
            self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")


if __name__ == "__main__":
    unittest.main()
