"""Tests for the runtime orchestration switch: VAULT_ORCH=off or a data dir with
`"profile": "memory"` makes the orchestration-style Claude Code hooks inert, the
SessionStart hook orchestration-context.py emits the orchestration rule only while
orchestration is active, and `context` leaves the `layer: orchestration` notes out.

Hooks run as subprocesses with a realistic JSON payload on stdin, like Claude Code
does. Standard library only."""
from __future__ import annotations

import importlib.util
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
HOOKS = TOOLS / "claude-hooks"


def _load_gate():
    spec = importlib.util.spec_from_file_location("orch_gate_under_test", TOOLS / "orch_gate.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


gate = _load_gate()
_STRIP = ("VAULT_DATA", "VAULT_HOME", "VAULT_ORCH", "CLAUDE_CONFIG_DIR", "VAULT_AGENT_GUARD",
          "VAULT_READ_GUARD", "VAULT_READ_BUDGET", "VAULT_PERMISSION_HOOK", "VAULT_CONTEXT_WARN")


def _usage_line(tokens: int) -> str:
    return json.dumps({"type": "assistant", "message": {"usage": {
        "input_tokens": tokens, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}}})


class GateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        saved = os.environ.pop("VAULT_ORCH", None)
        self.addCleanup(lambda: os.environ.pop("VAULT_ORCH", None) if saved is None
                        else os.environ.__setitem__("VAULT_ORCH", saved))

    def test_default_is_active(self):
        self.assertTrue(gate.active(self.tmp))
        self.assertTrue(gate.active(None))

    def test_off_values_case_insensitive(self):
        for value in ("off", "OFF", "0", "false", "No", " off "):
            os.environ["VAULT_ORCH"] = value
            self.assertFalse(gate.active(self.tmp), value)
        for value in ("", "on", "1", "yes", "banana"):
            os.environ["VAULT_ORCH"] = value
            self.assertTrue(gate.active(self.tmp), value)

    def test_memory_profile_is_inactive_and_garbage_is_active(self):
        cfg = self.tmp / "vault.config.json"
        cfg.write_text('{"profile": "memory"}', encoding="utf-8")
        self.assertFalse(gate.active(self.tmp))
        cfg.write_text("{not json", encoding="utf-8")
        self.assertTrue(gate.active(self.tmp))
        cfg.write_text('{"profile": "weird"}', encoding="utf-8")
        self.assertTrue(gate.active(self.tmp))


class HookCase(unittest.TestCase):
    """A case is (hook file, payloads, extra env): the hook runs once per payload and
    the test observes stdout plus usage.log lines."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.data = self.tmp / "data"
        (self.data / ".graph").mkdir(parents=True)
        _isolation.recognise_folders(self.data, self.tmp)  # temp cwd counts as a project folder
        self.cfg = self.tmp / "cfg"
        self.cfg.mkdir()
        self.transcript = self.tmp / "proj" / "sess" / "subagents" / "agent-a1.jsonl"
        self.transcript.parent.mkdir(parents=True)
        self.transcript.write_text(
            "\n".join(json.dumps({"type": "assistant", "message": {
                "id": f"m{i}", "role": "assistant", "content": [{"type": "text", "text": "x"}]}})
                for i in range(16)) + "\n", encoding="utf-8")
        self.ctx_transcript = self.tmp / "ctx.jsonl"
        self.ctx_transcript.write_text(_usage_line(200000) + "\n", encoding="utf-8")

    def cases(self) -> dict:
        s = "orch-switch-session"
        bash = {"session_id": s, "prompt_id": "p1", "tool_name": "Bash",
                "hook_event_name": "PostToolUse", "tool_input": {"command": "make build"}}
        return {
            "agent-guard": ("agent-guard.py", [
                {"tool_name": "Agent", "tool_input": {"subagent_type": "bogus-agent"}}], {}),
            "read-guard": ("read-guard.py", [
                {"session_id": s, "prompt_id": "p1", "tool_name": "Read",
                 "tool_input": {"file_path": "x"}}], {"VAULT_READ_BUDGET": "0"}),
            "budget-guard": ("budget-guard.py", [
                {"agent_id": "a1", "agent_type": "worker-low", "tool_name": "Bash",
                 "session_id": s, "transcript_path": str(self.transcript)}], {}),
            "context-warn": ("context-warn.py", [
                {"session_id": s, "transcript_path": str(self.ctx_transcript)}],
                {"VAULT_CONTEXT_WARN": "1000"}),
            "delegation-warn": ("delegation-warn.py", [bash] * 4, {}),
            "delegation-flush": ("delegation-warn.py", [
                bash, {"session_id": s, "prompt_id": "p1", "hook_event_name": "Stop"}], {}),
            "subagent-log": ("subagent-log.py", [
                {"session_id": s, "agent_id": "abc", "agent_type": "worker-low",
                 "hook_event_name": "SubagentStop"}], {}),
            "permission-request": ("permission-request.py", [
                {"hook_event_name": "PermissionRequest", "session_id": s, "tool_name": "Bash",
                 "tool_input": {"command": "rm -rf build"}, "cwd": str(self.tmp)}], {}),
        }

    def observe(self, name: str, env_extra: dict | None = None, profile: str | None = None):
        script, calls, hook_env = self.cases()[name]
        if profile:
            (self.data / "vault.config.json").write_text(
                json.dumps({"profile": profile}), encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if k not in _STRIP}
        for k in ("TMPDIR", "TEMP", "TMP"):
            env[k] = str(self.tmp)
        env.update({"VAULT_DATA": str(self.data), "CLAUDE_CONFIG_DIR": str(self.cfg)})
        env.update(hook_env)
        env.update(env_extra or {})
        outputs = []
        for payload in calls:
            proc = subprocess.run([sys.executable, "-I", str(HOOKS / script)],
                                  input=json.dumps(payload), capture_output=True, text=True,
                                  env=env, timeout=60)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            outputs.append(proc.stdout.strip())
        log = self.data / ".graph" / "usage.log"
        events = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
        return [o for o in outputs if o], events


class TestHooksInert(HookCase):
    NAMES = ("agent-guard", "read-guard", "budget-guard", "context-warn", "delegation-warn",
             "delegation-flush", "subagent-log", "permission-request")

    def test_default_behaviour_is_unchanged(self):
        for name in self.NAMES:
            with self.subTest(hook=name):
                outputs, events = self.observe(name)
                self.assertTrue(outputs or events, f"{name} did nothing by default")

    def test_inert_with_vault_orch_off(self):
        for name in self.NAMES:
            for value in ("off", "0", "FALSE"):
                with self.subTest(hook=name, value=value):
                    outputs, events = self.observe(name, {"VAULT_ORCH": value})
                    self.assertEqual((outputs, events), ([], []))

    def test_inert_with_memory_profile(self):
        for name in self.NAMES:
            with self.subTest(hook=name):
                outputs, events = self.observe(name, profile="memory")
                self.assertEqual((outputs, events), ([], []))

    def test_other_orch_values_do_not_switch_off(self):
        outputs, _events = self.observe("agent-guard", {"VAULT_ORCH": "on"})
        self.assertTrue(outputs)

    def test_existing_kill_switches_still_work(self):
        outputs, _ = self.observe("agent-guard", {"VAULT_AGENT_GUARD": "off"})
        self.assertEqual(outputs, [])
        outputs, _ = self.observe("read-guard", {"VAULT_READ_GUARD": "off"})
        self.assertEqual(outputs, [])


class TestKeptHooks(unittest.TestCase):
    def test_git_guard_still_blocks_with_orch_off(self):
        env = {k: v for k, v in os.environ.items() if k not in ("VAULT_DATA", "VAULT_HOME")}
        env["VAULT_ORCH"] = "off"
        payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "session_id": "s",
                   "tool_input": {"command": "git commit --no-verify -m x"}}
        proc = subprocess.run([sys.executable, "-I", str(HOOKS / "git-guard.py")],
                              input=json.dumps(payload), capture_output=True, text=True,
                              env=env, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = json.loads(proc.stdout)["hookSpecificOutput"]
        self.assertEqual(out["permissionDecision"], "deny")


class TestOrchestrationContextHook(HookCase):
    def run_hook(self, env_extra=None, profile=None) -> subprocess.CompletedProcess:
        if profile:
            (self.data / "vault.config.json").write_text(
                json.dumps({"profile": profile}), encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if k not in _STRIP}
        env["VAULT_DATA"] = str(self.data)
        env.update(env_extra or {})
        payload = {"hook_event_name": "SessionStart", "session_id": "s", "source": "startup"}
        return subprocess.run([sys.executable, "-I", str(HOOKS / "orchestration-context.py")],
                              input=json.dumps(payload), capture_output=True, text=True,
                              env=env, timeout=60)

    def test_emits_the_paragraph_when_active(self):
        proc = self.run_hook()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        hso = json.loads(proc.stdout)["hookSpecificOutput"]
        self.assertEqual(hso["hookEventName"], "SessionStart")
        self.assertEqual(hso["additionalContext"], gate.ORCHESTRATION_PARAGRAPH
                         + f" If `{self.data / 'AGENTS.md'}` is not in your context, read it first.")
        self.assertTrue(hso["additionalContext"].startswith("**Orchestration:**"))

    def test_emits_nothing_when_off_or_memory(self):
        for proc in (self.run_hook({"VAULT_ORCH": "off"}), self.run_hook(profile="memory")):
            self.assertEqual((proc.returncode, proc.stdout.strip()), (0, ""))

    def test_paragraph_is_not_in_the_static_templates(self):
        for name in ("AGENTS.md", "AGENTS.memory.md"):
            text = (REPO_ROOT / "templates" / name).read_text(encoding="utf-8")
            self.assertNotIn("**Orchestration:**", text)
            self.assertNotIn(gate.ORCHESTRATION_PARAGRAPH, text)


class TestContextOmitsOrchestration(unittest.TestCase):
    def test_context_and_query_with_and_without_orch_off(self):
        tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        data = tmp / "data"
        (tmp / "gitconfig").write_text("[user]\n\tname = T\n\temail = t@example.com\n"
                                       "[commit]\n\tgpgsign = false\n", encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if k not in _STRIP}
        env.update({"GIT_CONFIG_GLOBAL": str(tmp / "gitconfig"), "GIT_CONFIG_NOSYSTEM": "1",
                    "VAULT_OLLAMA_URL": "http://127.0.0.1:9", "HOME": str(tmp),
                    "USERPROFILE": str(tmp), "CLAUDE_CONFIG_DIR": str(tmp / "claude")})

        def run(*args, orch=None, with_data=True):
            e = dict(env)
            if with_data:
                e["VAULT_DATA"] = str(data)
            if orch:
                e["VAULT_ORCH"] = orch
            return subprocess.run([sys.executable, str(TOOLS / "graph.py"), *args],
                                  capture_output=True, text=True, env=e, timeout=300,
                                  cwd=str(tmp), encoding="utf-8", errors="replace")

        init = run("init", str(data), "--yes", "--profile", "full", with_data=False)
        self.assertEqual(init.returncode, 0, init.stderr)
        on = run("context", "--no-log", "delegate work to worker subagents")
        off = run("context", "--no-log", "delegate work to worker subagents", orch="off")
        self.assertEqual(on.returncode, 0, on.stderr)
        self.assertEqual(off.returncode, 0, off.stderr)
        self.assertIn("note: standards/orchestration |", on.stdout)
        self.assertNotIn("note: standards/orchestration", off.stdout)
        self.assertNotIn("note: standards/orchestration-details", off.stdout)
        q_on = run("query", "orchestrator delegate worker subagent")
        q_off = run("query", "orchestrator delegate worker subagent", orch="off")
        self.assertIn("standards/orchestration", q_on.stdout)
        self.assertNotIn("standards/orchestration", q_off.stdout)


if __name__ == "__main__":
    unittest.main()
