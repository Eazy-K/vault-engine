"""Codex side of the runtime orchestration switch (VAULT_ORCH=off, or a data dir with
`"profile": "memory"`): the orchestration-style Codex hooks go inert, the SessionStart
hook orchestration-context.py delivers the orchestration rule only while orchestration
is active, git-guard stays on, and the install commands ignore the env switch and keep
a user's hooks.json / config.toml content, byte-identical on a second run.

Hooks run as subprocesses with a realistic JSON payload on stdin, like Codex does.
Standard library only; CODEX_HOME, HOME and the data dir are temp dirs."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolation  # noqa: E402,F401  (scrubs VAULT_DATA/VAULT_HOME)

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS = REPO_ROOT / "tools"
HOOKS = TOOLS / "codex-hooks"
RULE_FILE = REPO_ROOT / "defaults" / "config" / "codex" / "orchestration-instructions.md"
STATIC_FILE = REPO_ROOT / "defaults" / "config" / "codex" / "developer-instructions.md"
_STRIP = ("VAULT_DATA", "VAULT_HOME", "VAULT_ORCH", "CODEX_HOME", "VAULT_AGENT_GUARD",
          "VAULT_GIT_GUARD", "CODEX_CONTEXT_WARN_THRESHOLD", "CODEX_CONTEXT_WARN_STATE_DIR",
          "CODEX_DELEGATION_WARN_STATE_DIR", "VAULT_DELEGATION_AB")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.data = self.tmp / "data"
        (self.data / ".graph").mkdir(parents=True)
        _isolation.recognise_folders(self.data, self.tmp)  # temp cwd counts as a project folder
        self.codex = self.tmp / "codex-home"
        self.codex.mkdir()

    def env(self, extra: dict | None = None, profile: str | None = None) -> dict:
        if profile:
            (self.data / "vault.config.json").write_text(
                json.dumps({"profile": profile}), encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if k not in _STRIP}
        env.update({"VAULT_DATA": str(self.data), "CODEX_HOME": str(self.codex),
                    "HOME": str(self.tmp), "USERPROFILE": str(self.tmp),
                    "CODEX_DELEGATION_WARN_STATE_DIR": str(self.tmp / "dw-state"),
                    "CODEX_CONTEXT_WARN_STATE_DIR": str(self.tmp)})
        env.update(extra or {})
        return env

    def run_hook(self, script: str, payload, env: dict) -> subprocess.CompletedProcess:
        proc = subprocess.run([sys.executable, "-I", str(HOOKS / script)],
                              input=json.dumps(payload), capture_output=True, text=True,
                              env=env, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc


class TestCodexHooksInert(Base):
    """Each orchestration-style hook: acts by default, silent with VAULT_ORCH=off or a
    memory data dir."""

    def cases(self) -> dict:
        s = "codex-orch-switch"
        bash = {"session_id": s, "turn_id": "t1", "tool_name": "Bash",
                "hook_event_name": "PostToolUse", "tool_input": {"command": "make build"}}
        return {
            "context-warn": ("context-warn.py", [
                {"session_id": s, "hook_event_name": "UserPromptSubmit", "prompt": "hi"}]),
            "agent-guard": ("agent-guard.py", [
                {"hook_event_name": "PreToolUse", "tool_name": "spawn_agent",
                 "tool_input": {"agent_type": "default"}}]),
            "delegation-warn": ("delegation-warn.py", [bash] * 8),
            "subagent-log": ("subagent-log.py", [
                {"session_id": s, "agent_id": "abc", "agent_type": "worker-low",
                 "hook_event_name": "SubagentStop"}]),
            "orchestration-context": ("orchestration-context.py", [
                {"session_id": s, "hook_event_name": "SessionStart", "source": "startup"}]),
        }

    def observe(self, name: str, extra: dict | None = None, profile: str | None = None):
        script, calls = self.cases()[name]
        env = self.env(extra, profile)
        outputs = [self.run_hook(script, c, env).stdout.strip() for c in calls]
        outputs = [o for o in outputs if o and o != "{}"]  # subagent-log always prints {}
        log = self.data / ".graph" / "usage.log"
        events = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
        return outputs, events

    def test_default_behaviour_is_unchanged(self):
        for name in self.cases():
            with self.subTest(hook=name):
                outputs, events = self.observe(name)
                self.assertTrue(outputs or events, f"{name} did nothing by default")

    def test_inert_with_vault_orch_off(self):
        for name in self.cases():
            for value in ("off", "0", "FALSE", "No"):
                with self.subTest(hook=name, value=value):
                    self.assertEqual(self.observe(name, {"VAULT_ORCH": value}), ([], []))

    def test_inert_with_memory_profile(self):
        for name in self.cases():
            with self.subTest(hook=name):
                self.assertEqual(self.observe(name, profile="memory"), ([], []))

    def test_other_orch_values_do_not_switch_off(self):
        for value in ("on", "1", "banana", ""):
            with self.subTest(value=value):
                outputs, _ = self.observe("agent-guard", {"VAULT_ORCH": value})
                self.assertTrue(outputs)

    def test_subagent_log_still_prints_json_when_off(self):
        env = self.env({"VAULT_ORCH": "off"})
        proc = self.run_hook("subagent-log.py", {"agent_id": "a"}, env)
        self.assertEqual(proc.stdout.strip(), "{}")

    def test_fail_safe_broken_gate_means_active(self):
        """Copy a hook next to a garbage orch_gate.py: any error in the gate keeps the
        hook running as before the switch existed."""
        tools = self.tmp / "tools"
        (tools / "codex-hooks").mkdir(parents=True)
        (tools / "orch_gate.py").write_text("raise RuntimeError('broken')\n", encoding="utf-8")
        shutil.copy2(TOOLS / "model_config.py", tools / "model_config.py")
        shutil.copytree(TOOLS / "codex-agents", tools / "codex-agents")
        rule_dir = self.tmp / "defaults" / "config" / "codex"
        rule_dir.mkdir(parents=True)
        shutil.copy2(RULE_FILE, rule_dir / RULE_FILE.name)
        for script, payload in (
                ("agent-guard.py", {"hook_event_name": "PreToolUse", "tool_name": "spawn_agent",
                                    "tool_input": {"agent_type": "default"}}),
                ("context-warn.py", {"session_id": "s", "hook_event_name": "UserPromptSubmit"}),
                ("orchestration-context.py", {"session_id": "s", "source": "startup",
                                              "hook_event_name": "SessionStart"}),
                ("subagent-log.py", {"session_id": "s", "agent_id": "abc",
                                     "agent_type": "worker-low",
                                     "hook_event_name": "SubagentStop"})):
            shutil.copy2(HOOKS / script, tools / "codex-hooks" / script)
            with self.subTest(hook=script):
                env = self.env({"VAULT_ORCH": "off"})
                proc = subprocess.run([sys.executable, "-I", str(tools / "codex-hooks" / script)],
                                      input=json.dumps(payload), capture_output=True, text=True,
                                      env=env, timeout=60)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                out = proc.stdout.strip()
                if script == "subagent-log.py":
                    log = self.data / ".graph" / "usage.log"
                    self.assertTrue(log.exists() and log.read_text(encoding="utf-8").strip(),
                                    "subagent-log did not log although the gate is broken")
                elif script == "orchestration-context.py":
                    expected = RULE_FILE.read_text(encoding="utf-8").replace("\r\n", "\n").strip("\n")
                    self.assertEqual(json.loads(out)["hookSpecificOutput"]["additionalContext"],
                                     expected)
                else:
                    self.assertTrue(out, "hook went silent although the gate is broken")

    def test_delegation_flush_silent_when_off(self):
        s = "codex-orch-switch"
        bash = {"session_id": s, "turn_id": "t1", "tool_name": "Bash",
                "hook_event_name": "PostToolUse", "tool_input": {"command": "make build"}}
        stop = {"session_id": s, "turn_id": "t1", "hook_event_name": "Stop"}
        log = self.data / ".graph" / "usage.log"
        results = {}
        for label, extra in (("off", {"VAULT_ORCH": "off"}), ("on", {})):
            env = self.env(extra)
            env["CODEX_DELEGATION_WARN_STATE_DIR"] = str(self.tmp / f"dw-{label}")
            log.unlink(missing_ok=True)
            outs = [self.run_hook("delegation-warn.py", c, env).stdout.strip()
                    for c in [bash] * 8 + [stop]]
            events = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
            results[label] = ([o for o in outs if o and o != "{}"], events)
        self.assertEqual(results["off"], ([], []))
        self.assertTrue(results["on"][1], "Stop flush logged nothing without the switch")

    def test_git_guard_still_blocks_with_orch_off(self):
        payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "session_id": "s",
                   "tool_input": {"command": "git commit --no-verify -m x"}}
        for extra, profile in (({"VAULT_ORCH": "off"}, None), ({}, "memory")):
            proc = self.run_hook("git-guard.py", payload, self.env(extra, profile))
            out = json.loads(proc.stdout)["hookSpecificOutput"]
            self.assertEqual(out["permissionDecision"], "deny")


class TestOrchestrationContextHook(Base):
    def emit(self, extra=None, profile=None, payload=None) -> str:
        payload = payload or {"hook_event_name": "SessionStart", "session_id": "s",
                              "source": "startup"}
        return self.run_hook("orchestration-context.py", payload,
                             self.env(extra, profile)).stdout.strip()

    def test_emits_the_rule_when_active(self):
        out = self.emit()
        hso = json.loads(out)["hookSpecificOutput"]
        self.assertEqual(hso["hookEventName"], "SessionStart")
        expected = RULE_FILE.read_text(encoding="utf-8").replace("\r\n", "\n").strip("\n")
        self.assertEqual(hso["additionalContext"], expected)
        self.assertIn("worker-low", hso["additionalContext"])

    def test_emits_nothing_when_off_or_memory(self):
        self.assertEqual(self.emit({"VAULT_ORCH": "off"}), "")
        self.assertEqual(self.emit(profile="memory"), "")

    def test_data_repo_copy_replaces_the_default(self):
        custom = self.data / "config" / "codex"
        custom.mkdir(parents=True)
        (custom / "orchestration-instructions.md").write_text("My own rule.\n", encoding="utf-8")
        hso = json.loads(self.emit())["hookSpecificOutput"]
        self.assertEqual(hso["additionalContext"], "My own rule.")
        self.assertEqual(self.emit({"VAULT_ORCH": "off"}), "")

    def test_spawned_subagents_get_no_rule(self):
        rollout = self.tmp / "rollout.jsonl"
        rollout.write_text(json.dumps({"type": "session_meta", "payload": {
            "source": {"subagent": {"thread_spawn": {}}}, "parent_thread_id": "p"}}) + "\n",
            encoding="utf-8")
        payload = {"hook_event_name": "SessionStart", "session_id": "s", "source": "startup",
                   "transcript_path": str(rollout)}
        self.assertEqual(self.emit(payload=payload), "")

    def test_rule_is_not_in_the_static_instructions(self):
        static = STATIC_FILE.read_text(encoding="utf-8")
        self.assertIn("{VAULT_DATA}/AGENTS.md", static)  # the memory part stays
        for needle in ("worker-low", "worker-medium", "spawn_agent", "Orchestration", "delegat"):
            self.assertNotIn(needle, static)
        self.assertIn("never pipe", static.lower())


class TestInstallIgnoresSwitchAndPreserves(Base):
    """codex-hooks --install / user-config --install: same result with and without
    VAULT_ORCH=off, user content kept, second run byte-identical."""

    def graph(self, env: dict, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(TOOLS / "graph.py"), *args], env=env,
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=120)

    def full_data(self):
        (self.data / "vault.config.json").write_text('{"profile": "full"}', encoding="utf-8")

    def test_codex_hooks_install(self):
        self.full_data()
        user_entry = {"matcher": "x", "hooks": [{"type": "command", "command": "echo mine"}]}
        results = {}
        for label, extra in (("plain", {}), ("off", {"VAULT_ORCH": "off"})):
            hooks = self.tmp / f"hooks-{label}.json"
            hooks.write_text(json.dumps({"hooks": {"SessionStart": [user_entry]},
                                         "custom": 1}), encoding="utf-8")
            args = ["codex-hooks", "--install", "--hooks", str(hooks),
                    "--agents-dir", str(self.tmp / f"agents-{label}")]
            res = self.graph(self.env(extra), *args)
            self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
            first = hooks.read_bytes()
            res = self.graph(self.env(extra), *args)
            self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
            self.assertEqual(hooks.read_bytes(), first, "second install changed the file")
            results[label] = json.loads(first)
        data = results["plain"]
        self.assertEqual(data["custom"], 1)
        session = data["hooks"]["SessionStart"]
        self.assertIn(user_entry, session)  # the user's own entry is kept
        ours = [e for e in session if "orchestration-context.py" in json.dumps(e)]
        self.assertEqual(len(ours), 1)
        self.assertEqual(ours[0]["matcher"], "startup|resume|clear|compact")
        for name in ("context-warn.py", "agent-guard.py", "delegation-warn.py",
                     "subagent-log.py", "git-guard.py"):
            self.assertIn(name, json.dumps(data), name)
        # Same installed content whether or not the session switch was set
        norm = lambda d: json.loads(json.dumps(d).replace("hooks-off", "hooks-plain"))
        self.assertEqual(norm(results["off"]), results["plain"])

    def test_user_config_install(self):
        if sys.version_info < (3, 11):
            self.skipTest("no tomllib: user-config declines to edit config.toml")
        self.full_data()
        config = self.codex / "config.toml"
        config.write_text('model = "m"\n\n[projects]\nkeep = 1\n\n'
                          "[x]\ny = 2\n", encoding="utf-8", newline="\n")
        outputs = {}
        for label, extra in (("plain", {}), ("off", {"VAULT_ORCH": "off"})):
            if label == "off":  # start the second pass from the same user config
                config.write_text(outputs["start"], encoding="utf-8", newline="\n")
            else:
                outputs["start"] = config.read_text(encoding="utf-8")
            args = ["user-config", "--install", "--data", str(self.data)]
            res = self.graph(self.env(extra), *args)
            self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
            first = config.read_bytes()
            res = self.graph(self.env(extra), *args)
            self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
            self.assertEqual(config.read_bytes(), first, "second install changed config.toml")
            outputs[label] = first.decode("utf-8")
        self.assertEqual(outputs["plain"], outputs["off"])
        text = outputs["plain"]
        self.assertIn('model = "m"', text)
        self.assertIn("keep = 1", text)
        self.assertIn("never pipe it to tail or head", text)
        self.assertNotIn("worker-low", text)
        self.assertNotIn("Orchestration", text)

    def test_user_config_replaces_an_old_block_with_orchestration_text(self):
        if sys.version_info < (3, 11):
            self.skipTest("no tomllib: user-config declines to edit config.toml")
        self.full_data()
        (self.codex / "config.toml").write_text(
            'model = "m"\ndeveloper_instructions = """\nMine.\n\n# vault-engine:begin\n'
            "Orchestration rules: delegate to worker-low.\n# vault-engine:end\n\"\"\"\n",
            encoding="utf-8", newline="\n")
        res = self.graph(self.env(), "user-config", "--install", "--data", str(self.data))
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
        text = (self.codex / "config.toml").read_text(encoding="utf-8")
        self.assertIn("Mine.", text)
        self.assertNotIn("worker-low", text)

    def test_memory_install_profile_still_refuses_with_env_unset_or_off(self):
        (self.data / "vault.config.json").write_text('{"profile": "memory"}', encoding="utf-8")
        for extra in ({}, {"VAULT_ORCH": "off"}):
            hooks = self.tmp / "h.json"
            res = self.graph(self.env(extra), "codex-hooks", "--install", "--hooks", str(hooks),
                             "--agents-dir", str(self.tmp / "a"))
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("memory profile", res.stderr + res.stdout)
            self.assertFalse(hooks.exists())

    def test_full_install_profile_installs_even_when_env_is_off(self):
        """The install path reads the INSTALLED profile only."""
        self.full_data()
        hooks = self.tmp / "h.json"
        res = self.graph(self.env({"VAULT_ORCH": "off"}), "codex-hooks", "--install",
                         "--hooks", str(hooks), "--agents-dir", str(self.tmp / "a"))
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
        self.assertTrue(hooks.exists())


if __name__ == "__main__":
    unittest.main()
