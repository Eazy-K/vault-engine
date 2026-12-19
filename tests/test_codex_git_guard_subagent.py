"""Codex git-guard: the sub-agent push/merge/branch-delete ban (parity with Claude).

Payloads follow the shape measured on Codex CLI 0.177.3: a sub-agent's PreToolUse payload
has the main session's keys plus `agent_id` and `agent_type` ("default" for the default
role); the main session's has neither. Without both keys the rollout's first record decides."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolation  # noqa: E402

TOOLS = Path(__file__).resolve().parent.parent / "tools"
SCRIPT = TOOLS / "codex-hooks" / "git-guard.py"
sys.modules.setdefault("winreg", types.SimpleNamespace(HKEY_CURRENT_USER=None, OpenKey=None))
sys.path.insert(0, str(TOOLS))

PUSH = "git push origin feat"
BAN = (PUSH, "git merge main", "gh pr merge 5", "git branch -D old",
       "git branch --delete old", "git worktree remove ../wt")
MAIN_META = {"type": "session_meta", "payload": {"source": "exec", "parent_thread_id": None}}
SUB_META = {"type": "session_meta", "payload": {
    "source": {"subagent": {"thread_spawn": {"parent_thread_id": "p1", "depth": 1}}},
    "parent_thread_id": "p1"}}


def _real(path) -> Path:
    return Path(os.path.realpath(path))


class TestCodexSubagentBan(unittest.TestCase):
    SUB = {"agent_id": "019e-thread", "agent_type": "default"}

    def setUp(self):
        self.tmp = _real(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.data = self.tmp / "data"
        (self.data / ".graph").mkdir(parents=True)
        self.inside = self.tmp / "work"
        self.inside.mkdir()
        self.outside = _real(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.outside, ignore_errors=True)
        _isolation.recognise_folders(self.data, self.inside)

    def decision(self, command, cwd, extra=None, env_extra=None):
        env = {k: v for k, v in os.environ.items()
               if k not in ("VAULT_DATA", "VAULT_HOME", "VAULT_ORCH", "VAULT_GIT_GUARD",
                            "CLAUDE_PROJECT_DIR", "VAULT_CODEX_DEPTH")}
        env["VAULT_DATA"] = str(self.data)
        env.update(env_extra or {})
        payload = {"session_id": "s", "turn_id": "t", "transcript_path": None, "cwd": str(cwd),
                   "hook_event_name": "PreToolUse", "model": "m", "permission_mode": "default",
                   "tool_name": "Bash", "tool_input": {"command": command}, "tool_use_id": "u"}
        payload.update(extra or {})
        proc = subprocess.run([sys.executable, "-I", str(SCRIPT)], input=json.dumps(payload),
                              capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return (json.loads(proc.stdout)["hookSpecificOutput"]["permissionDecision"]
                if proc.stdout.strip() else None)

    def rollout(self, meta, name):
        path = self.tmp / name
        path.write_text(json.dumps(meta) + "\n" + json.dumps({"type": "event_msg"}) + "\n",
                        encoding="utf-8")
        return str(path)

    def test_main_session_push_is_allowed(self):
        for command in BAN:
            with self.subTest(command=command):
                self.assertIsNone(self.decision(command, self.inside))

    def test_subagent_denied_in_scope_only(self):
        for command in BAN:
            with self.subTest(command=command):
                self.assertEqual(self.decision(command, self.inside, self.SUB), "deny")
                self.assertIsNone(self.decision(command, self.outside, self.SUB))

    def test_either_key_alone_marks_a_subagent_and_role_name_is_irrelevant(self):
        for extra in ({"agent_id": "x"}, {"agent_type": "default"}, {"agent_type": "worker-low"},
                      {"agent_type": "anything-else"}):
            with self.subTest(extra=extra):
                self.assertEqual(self.decision(PUSH, self.inside, extra), "deny")

    def test_empty_keys_are_the_main_session(self):
        self.assertIsNone(self.decision(PUSH, self.inside, {"agent_id": "", "agent_type": ""}))

    def test_force_push_and_no_verify_stay_blocked_everywhere(self):
        for cwd in (self.inside, self.outside):
            for extra in (None, self.SUB):
                for command in ("git push --force origin main", "git commit -m x --no-verify"):
                    with self.subTest(cwd=cwd.name, extra=extra, command=command):
                        self.assertEqual(self.decision(command, cwd, extra), "deny")

    def test_rollout_fallback(self):
        sub = self.rollout(SUB_META, "sub.jsonl")
        main = self.rollout(MAIN_META, "main.jsonl")
        self.assertEqual(self.decision(PUSH, self.inside, {"transcript_path": sub}), "deny")
        self.assertIsNone(self.decision(PUSH, self.outside, {"transcript_path": sub}))
        self.assertIsNone(self.decision(PUSH, self.inside, {"transcript_path": main}))

    def test_unreadable_rollout_means_main_session(self):
        bad = self.tmp / "bad.jsonl"
        bad.write_text("not json\n", encoding="utf-8")
        for path in (str(self.tmp / "missing.jsonl"), str(bad), ""):
            self.assertIsNone(self.decision(PUSH, self.inside, {"transcript_path": path}))

    def _block_records(self):
        log = self.data / ".graph" / "usage.log"
        return [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()
                if json.loads(x)["event"] == "git_block"] if log.exists() else []

    def test_block_record_has_codex_mode_and_subagent(self):
        self.assertEqual(self.decision(PUSH, self.inside, self.SUB), "deny")
        self.assertEqual(self.decision("git push --force origin main", self.inside), "deny")
        # a sub-agent outside the folder scope is only denied for force push, but is still a sub-agent
        self.assertEqual(self.decision("git push --force origin main", self.outside, self.SUB), "deny")
        sub, main, outside = self._block_records()
        self.assertEqual((sub["agent"], sub["codex_mode"], sub["subagent"]), ("codex", "direct", True))
        self.assertEqual((main["codex_mode"], main["subagent"]), ("direct", False))
        self.assertIs(outside["subagent"], True)
        self.assertEqual(sub["session"], "s")

    def test_block_is_logged_even_when_the_mode_lookup_fails(self):
        import contextlib
        import importlib.util
        import io
        from unittest import mock
        spec = importlib.util.spec_from_file_location("codex_git_guard_under_test", SCRIPT)
        guard = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(guard)
        real_load = guard._load

        def failing_load(path, name):
            if name == "orch_gate":
                raise RuntimeError("orch_gate cannot be loaded")
            return real_load(path, name)

        payload = {"session_id": "s", "turn_id": "t", "transcript_path": None,
                   "cwd": str(self.inside), "hook_event_name": "PreToolUse",
                   "tool_name": "Bash", "tool_input": {"command": "git push --force origin main"}}
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"VAULT_DATA": str(self.data)}), \
                mock.patch.object(guard, "_load", failing_load), \
                mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), \
                contextlib.redirect_stdout(out):
            guard.main()
        self.assertEqual(json.loads(out.getvalue())["hookSpecificOutput"]["permissionDecision"], "deny")
        records = self._block_records()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["agent"], "codex")
        self.assertNotIn("codex_mode", records[0])

    def test_block_record_marks_wrapped(self):
        self.assertEqual(self.decision("git push --force origin main", self.inside,
                                       env_extra={"VAULT_CODEX_DEPTH": "1"}), "deny")
        self.assertEqual(self._block_records()[-1]["codex_mode"], "wrapped")

    def test_hooks_json_entry_is_unchanged(self):
        """Same matcher and command shape as before, so Codex needs no re-approval."""
        import codex_hooks
        settings, _ = codex_hooks.merge({})
        entries = [g for g in settings["hooks"]["PreToolUse"]
                   if "git-guard.py" in json.dumps(g)]
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["matcher"],
                         "^(Bash|exec_command|shell_command|shell|local_shell)$")
        self.assertEqual(set(entries[0]), {"hooks", "matcher"})
        self.assertEqual(len(entries[0]["hooks"]), 1)
        self.assertEqual(set(entries[0]["hooks"][0]), {"type", "command"})
        self.assertTrue(entries[0]["hooks"][0]["command"].endswith(
            os.path.join("codex-hooks", "git-guard.py")))


if __name__ == "__main__":
    unittest.main()
