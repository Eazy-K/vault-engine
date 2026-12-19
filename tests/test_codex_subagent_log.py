"""Tests for tools/codex-hooks/subagent-log.py (SubagentStop measurement hook)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
import sys as _sys
from pathlib import Path as _P
_sys.path.insert(0, str(_P(__file__).resolve().parent))
import _isolation  # noqa: E402,F401  (scrubs VAULT_DATA/VAULT_HOME)

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "tools" / "codex-hooks" / "subagent-log.py"


def ASSISTANT(text):
    return {"type": "assistant", "message": {"role": "assistant",
                                             "content": [{"type": "text", "text": text}]}}


def ASSISTANT_BLOCKS(texts):
    blocks = [{"type": "text", "text": t} for t in texts]
    blocks.insert(1, {"type": "tool_use", "name": "x", "input": {"text": "ignored"}})
    return {"type": "assistant", "message": {"role": "assistant", "content": blocks}}


class TestCodexSubagentLog(unittest.TestCase):
    AGENT = "codex"
    PRINTS_JSON = True

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.data = self.tmp / "data"
        self.data.mkdir()

    def _run(self, stdin, data=True):
        env = dict(os.environ)
        env.pop("VAULT_HOME", None)
        env.pop("VAULT_DATA", None)
        env.pop("VAULT_CODEX_DEPTH", None)
        if data:
            env["VAULT_DATA"] = str(self.data)
        return subprocess.run([sys.executable, str(SCRIPT)], input=stdin,
                              capture_output=True, text=True, env=env)

    def _events(self):
        log = self.data / ".graph" / "usage.log"
        return [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()] \
            if log.exists() else []

    def test_logs_documented_fields_only(self):
        payload = {"session_id": "s1", "hook_event_name": "SubagentStop",
                   "stop_hook_active": False, "agent_id": "def456", "agent_type": "Explore",
                   "agent_transcript_path": "/x/agent.jsonl",
                   "last_assistant_message": "Analysis complete."}
        out = self._run(json.dumps(payload))
        self.assertEqual(out.returncode, 0)
        self.assertEqual(out.stdout.strip(), "{}" if self.PRINTS_JSON else "")
        (event,) = self._events()
        self.assertEqual(event["event"], "subagent_stop")
        self.assertEqual(event["agent"], self.AGENT)
        self.assertEqual(event["session"], "s1")
        self.assertEqual(event["agent_type"], "Explore")
        self.assertEqual(event["agent_id"], "def456")
        self.assertIs(event["stop_hook_active"], False)
        self.assertEqual(event["last_message_chars"], len("Analysis complete."))
        self.assertNotIn("Analysis", json.dumps(event))  # message text is never logged
        self.assertNotIn("agent_transcript_path", event)

    def test_codex_mode_and_subagent_marker(self):
        payload = {"session_id": "s1", "agent_id": "def456", "agent_type": "worker-low"}
        env = dict(os.environ, VAULT_DATA=str(self.data), VAULT_CODEX_DEPTH="1")
        env.pop("VAULT_HOME", None)
        subprocess.run([sys.executable, str(SCRIPT)], input=json.dumps(payload), text=True,
                       capture_output=True, env=env)
        self._run(json.dumps({"session_id": "s2"}))  # nothing marks a subagent: fail-open False
        wrapped, direct = self._events()
        self.assertEqual((wrapped["codex_mode"], wrapped["subagent"]), ("wrapped", True))
        self.assertEqual((direct["codex_mode"], direct["subagent"]), ("direct", False))

    def test_missing_optional_fields_are_omitted(self):
        self._run(json.dumps({"session_id": "s1"}))
        (event,) = self._events()
        for key in ("agent_type", "agent_id", "stop_hook_active"):
            self.assertNotIn(key, event)

    def _transcript(self, lines):
        path = self.tmp / "agent.jsonl"
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return str(path)

    def test_message_chars_from_payload(self):
        self._run(json.dumps({"session_id": "s1", "last_assistant_message": "hello"}))
        (event,) = self._events()
        self.assertEqual(event["last_message_chars"], 5)
        self.assertEqual(event["last_message_source"], "payload")

    def test_message_chars_from_transcript_last_assistant(self):
        path = self._transcript([
            json.dumps(ASSISTANT("first answer")),
            json.dumps({"type": "user", "message": {"role": "user", "content": "q" * 50}}),
            "{not json",
            json.dumps(ASSISTANT_BLOCKS(["abc", "de"])),
            json.dumps({"type": "user", "message": {"role": "user", "content": "tail"}}),
        ])
        self._run(json.dumps({"session_id": "s1", "agent_transcript_path": path}))
        (event,) = self._events()
        self.assertEqual(event["last_message_chars"], 5)
        self.assertEqual(event["last_message_source"], "transcript")

    def test_transcript_path_fallback_and_str_content(self):
        path = self._transcript([json.dumps(
            {"type": "assistant", "message": {"role": "assistant", "content": "plain"}})])
        self._run(json.dumps({"session_id": "s1", "last_assistant_message": "",
                              "transcript_path": path}))
        (event,) = self._events()
        self.assertEqual(event["last_message_chars"], 5)
        self.assertEqual(event["last_message_source"], "transcript")

    def test_message_chars_none_when_nothing_available(self):
        self._run(json.dumps({"session_id": "s1",
                              "agent_transcript_path": str(self.tmp / "missing.jsonl")}))
        (event,) = self._events()
        self.assertEqual(event["last_message_chars"], 0)
        self.assertEqual(event["last_message_source"], "none")

    def test_walks_back_past_empty_assistant_record(self):
        path = self._transcript([
            json.dumps(ASSISTANT("earlier text")),
            json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "tool_use", "name": "x", "input": {}}]}}),
        ])
        self._run(json.dumps({"session_id": "s1", "agent_transcript_path": path}))
        (event,) = self._events()
        self.assertEqual(event["last_message_chars"], len("earlier text"))
        self.assertEqual(event["last_message_source"], "transcript")

    def test_no_text_anywhere_is_source_none(self):
        path = self._transcript([json.dumps({"type": "assistant", "message": {
            "role": "assistant", "content": []}})])
        self._run(json.dumps({"session_id": "s1", "agent_transcript_path": path}))
        (event,) = self._events()
        self.assertEqual(event["last_message_source"], "none")

    def test_codex_rollout_shapes(self):
        path = self._transcript([
            json.dumps({"type": "response_item", "payload": {
                "type": "message", "role": "assistant",
                "content": [{"type": "output_text", "text": "abcdefg"}]}}),
            json.dumps({"type": "response_item", "payload": {
                "type": "message", "role": "user",
                "content": [{"type": "input_text", "text": "zz"}]}}),
        ])
        self._run(json.dumps({"session_id": "s1", "agent_transcript_path": path}))
        (event,) = self._events()
        self.assertEqual(event["last_message_chars"], 7)
        self.assertEqual(event["last_message_source"], "transcript")

    def test_no_data_dir_writes_nothing(self):
        out = self._run(json.dumps({"session_id": "s1"}), data=False)
        self.assertEqual(out.returncode, 0)
        self.assertEqual(self._events(), [])

    def test_garbage_input_fails_open(self):
        for stdin in ("", "not json {{", "[1, 2]"):
            out = self._run(stdin)
            self.assertEqual(out.returncode, 0)
            self.assertEqual(out.stderr.strip(), "")
        self.assertEqual(self._events(), [])


if __name__ == "__main__":
    unittest.main()
