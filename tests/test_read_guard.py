"""Tests for tools/claude-hooks/read-guard.py (PreToolUse hook that gives the
orchestrator a per-prompt read budget). Runs the script as a subprocess with JSON on
stdin, like Claude Code does. Standard library only.
"""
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
SCRIPT = REPO_ROOT / "tools" / "claude-hooks" / "read-guard.py"


class TestReadGuard(unittest.TestCase):
    def setUp(self):
        self.data = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.data, ignore_errors=True)
        self.env = dict(os.environ)
        for k in ("VAULT_READ_GUARD", "VAULT_READ_BUDGET"):
            self.env.pop(k, None)
        for k in ("TMPDIR", "TEMP", "TMP"):
            self.env[k] = str(self.data)
        # payload `cwd` values are made-up folders; the session's start folder (what
        # Claude exports as CLAUDE_PROJECT_DIR) is a recognised temp folder
        _isolation.recognise_folders(self.data, self.data)
        self.env["VAULT_DATA"] = str(self.data)
        self.env["CLAUDE_PROJECT_DIR"] = str(self.data)

    def run_hook(self, payload, env_extra=None):
        env = dict(self.env)
        env.update(env_extra or {})
        stdin = payload if isinstance(payload, str) else json.dumps(payload)
        return subprocess.run([sys.executable, str(SCRIPT)], input=stdin,
                              capture_output=True, text=True, env=env)

    @staticmethod
    def call(tool="Read", prompt="p1", command=None, **extra):
        payload = {"session_id": "s1", "prompt_id": prompt, "tool_name": tool,
                   "tool_input": {"command": command} if command else {"file_path": "x"}}
        payload.update(extra)
        return payload

    def assertPass(self, out):
        self.assertEqual(out.returncode, 0)
        self.assertEqual(out.stdout.strip(), "")

    def assertDenied(self, out):
        self.assertEqual(out.returncode, 0)
        hso = json.loads(out.stdout)["hookSpecificOutput"]
        self.assertEqual(hso["hookEventName"], "PreToolUse")
        self.assertEqual(hso["permissionDecision"], "deny")
        self.assertIn("worker-low", hso["permissionDecisionReason"])

    def test_reads_under_budget_pass_then_denied(self):
        for tool in ("Read", "Grep", "Glob"):
            self.assertPass(self.run_hook(self.call(tool)))
        self.assertDenied(self.run_hook(self.call("Read")))
        self.assertDenied(self.run_hook(self.call("Grep")))

    def test_subagent_call_passes_and_is_not_counted(self):
        for _ in range(6):
            self.assertPass(self.run_hook(self.call(agent_id="a1", agent_type="Explore")))
        self.assertPass(self.run_hook(self.call()))

    def test_bash_verification_not_counted(self):
        for cmd in ("git status", "gh pr view 1", "pytest -q", "python -m unittest",
                    'python "$VAULT_ENGINE/tools/graph.py" context'):
            for _ in range(2):
                self.assertPass(self.run_hook(self.call("Bash", command=cmd)))
        for _ in range(3):
            self.assertPass(self.run_hook(self.call("Read")))
        self.assertDenied(self.run_hook(self.call("Read")))

    def test_bash_cat_and_sed_count(self):
        self.assertPass(self.run_hook(self.call("Bash", command="cat a.txt")))
        self.assertPass(self.run_hook(self.call("Bash", command="sed -n 1,20p a.txt")))
        self.assertPass(self.run_hook(self.call("Bash", command="rg foo src | head")))
        self.assertDenied(self.run_hook(self.call("Bash", command="head -5 a.txt")))

    def test_other_tools_and_writes_ignored(self):
        for tool in ("Edit", "Write", "Agent", "WebFetch"):
            for _ in range(5):
                self.assertPass(self.run_hook(self.call(tool)))
        for _ in range(5):
            self.assertPass(self.run_hook(self.call("Bash", command="rm -rf build")))

    @staticmethod
    def headless(prompt="e4e01f5a-1bcf-44af-8733-b4dc9e2b07bd", **extra):
        """Stdin shape captured from `claude -p ... --model haiku` (PreToolUse): the
        same ids as interactive plus permission_mode/effort/model/scratchpad_dir."""
        payload = {
            "session_id": "7e86b133-e043-4067-8869-7c27c2eb16d6",
            "transcript_path": "C:\\x\\7e86b133.jsonl", "cwd": "C:\\tmp\\proj",
            "scratchpad_dir": "C:\\tmp\\scratch", "prompt_id": prompt,
            "permission_mode": "bypassPermissions", "effort": {"level": "medium"},
            "model": "claude-haiku-5-5", "context_window": {"context_window_size": 1000000},
            "hook_event_name": "PreToolUse", "tool_name": "Read",
            "tool_input": {"file_path": "C:\\tmp\\proj\\a.txt"}, "tool_use_id": "toolu_01"}
        payload.update(extra)
        return payload

    def test_headless_shaped_stdin_denies_fourth_read(self):
        for _ in range(3):
            self.assertPass(self.run_hook(self.headless()))
        self.assertDenied(self.run_hook(self.headless()))

    def test_headless_new_prompt_resets_and_subagent_not_counted(self):
        for _ in range(3):
            self.assertPass(self.run_hook(self.headless()))
        for _ in range(5):
            self.assertPass(self.run_hook(self.headless(agent_id="a1", agent_type="Explore")))
        self.assertDenied(self.run_hook(self.headless()))
        self.assertPass(self.run_hook(self.headless(prompt="another-prompt")))

    def test_headless_inherited_off_switch_is_silent(self):
        # A harness that exports VAULT_READ_GUARD=off into `claude -p` disables the
        # hook (this is what made it look dead in a headless run).
        for _ in range(6):
            self.assertPass(self.run_hook(self.headless(), {"VAULT_READ_GUARD": "off"}))

    def test_off_switch(self):
        for _ in range(6):
            self.assertPass(self.run_hook(self.call(), {"VAULT_READ_GUARD": "off"}))

    def test_budget_override(self):
        extra = {"VAULT_READ_BUDGET": "1"}
        self.assertPass(self.run_hook(self.call(), extra))
        self.assertDenied(self.run_hook(self.call(), extra))
        self.assertPass(self.run_hook(self.call(prompt="q"), {"VAULT_READ_BUDGET": "5"}))

    def test_invalid_budget_falls_back_to_default(self):
        extra = {"VAULT_READ_BUDGET": "many"}
        for _ in range(3):
            self.assertPass(self.run_hook(self.call(), extra))
        self.assertDenied(self.run_hook(self.call(), extra))

    def test_counter_resets_on_new_prompt(self):
        for _ in range(3):
            self.assertPass(self.run_hook(self.call(prompt="p1")))
        self.assertDenied(self.run_hook(self.call(prompt="p1")))
        for _ in range(3):
            self.assertPass(self.run_hook(self.call(prompt="p2")))
        self.assertDenied(self.run_hook(self.call(prompt="p2")))

    def test_state_lives_under_graph_dir(self):
        self.run_hook(self.call())
        self.assertTrue(list((self.data / "vault-engine-read-guard").glob("*.json")))

    def test_malformed_or_incomplete_input_is_silent(self):
        for stdin in ("", "not json", "[1, 2]", "null", '{"tool_name": "Read"}',
                      json.dumps({"tool_name": "Read", "prompt_id": "p"}),
                      json.dumps({"tool_name": "Bash", "session_id": "s", "prompt_id": "p",
                                  "tool_input": "oops"})):
            self.assertPass(self.run_hook(stdin))

    def test_unwritable_state_fails_open(self):
        # A regular file where the hook expects its state directory makes
        # os.makedirs raise inside bump(); the hook must stay silent (fail open).
        # Pointing TMPDIR/TEMP/TMP at a file would not do: tempfile.gettempdir()
        # skips unusable candidates and falls back to the real system temp dir.
        blocker = self.data / "vault-engine-read-guard"
        blocker.write_text("not a directory", encoding="utf-8")
        out = self.run_hook(self.call(prompt="fresh-" + self.id()))
        self.assertPass(out)
        self.assertEqual(out.stderr.strip(), "")


if __name__ == "__main__":
    unittest.main()
