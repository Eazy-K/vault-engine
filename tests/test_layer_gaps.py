"""Silent gaps of the orchestration layer separation: an old data-repo codex template that
still holds the rules, a data note shadowing an engine default orchestration note, worker
files the user edited (kept by update, so not "out of date"), and the Codex SessionStart
hook on resume.

Temp dirs only (home, data, CODEX_HOME); nothing real is read or written. unittest only."""
from __future__ import annotations

import io
import json
import shutil
import subprocess
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))  # tests/ for bare sibling imports
from test_profile_gaps import DoctorBase, onboarding, graph, codex_hooks
import test_codex_orch_switch as orch

import user_config  # noqa: E402  (tools/ is on sys.path after test_memory_profile)

OLD_RULES = ("Vault: read {VAULT_DATA}/AGENTS.md first and follow it.\n\n"
             "Orchestration rules (Codex adapter of the core orchestration note):\n"
             "- Delegate only to worker-low or worker-medium via spawn_agent.\n")
POINTER = (graph.ENGINE / "defaults" / "config" / "codex" / "developer-instructions.md")


def lines_with(out: str, level: str, needle: str) -> list[str]:
    return [l for l in out.splitlines() if l.startswith(level) and needle in l]


class TestGateReadsProfileLikeTheEngine(unittest.TestCase):
    def test_case_and_whitespace_are_ignored_by_the_hooks_gate_too(self):
        import tempfile
        import orch_gate
        for value, expected in (("memory", "memory"), (" MEMORY ", "memory"), ("Full", "full"),
                                ("banana", "full"), (None, "full"), (1, "full")):
            with self.subTest(value=value), tempfile.TemporaryDirectory() as tmp:
                (Path(tmp) / "vault.config.json").write_text(
                    json.dumps({"profile": value}), encoding="utf-8")
                self.assertEqual(orch_gate.read_profile(tmp), expected)
                self.assertEqual(graph.read_install_profile(Path(tmp)), expected)


class TestSharedMarker(unittest.TestCase):
    def test_marker_comes_from_the_shipped_rule_file_and_not_the_pointer(self):
        rule = orch.RULE_FILE.read_text(encoding="utf-8")
        self.assertEqual(rule.splitlines()[0].rstrip(":"), user_config.RULE_HEADING)
        for phrase in user_config.RULE_PHRASES:
            self.assertIn(phrase, rule)
        pointer = POINTER.read_text(encoding="utf-8")
        self.assertNotIn(user_config.RULE_HEADING, pointer)
        self.assertFalse(all(p in pointer for p in user_config.RULE_PHRASES))


class TestLegacyRulesOverride(DoctorBase):
    def setUp(self):
        super().setUp()
        (self.home / ".claude").mkdir()
        (self.home / ".codex").mkdir()
        self.data = self.tmp / "data"
        self.init(self.data, profile="full")
        self.override = self.data / "config" / "codex" / "developer-instructions.md"

    def write_override(self, text):
        self.override.parent.mkdir(parents=True, exist_ok=True)
        self.override.write_text(text, encoding="utf-8")

    def doctor_lines(self):
        env = {"CODEX_HOME": str(self.home / ".codex")}
        with mock.patch.dict("os.environ", env):
            return lines_with(self.doctor(self.data), "WARN", "still holds the orchestration rules")

    @unittest.skipIf(sys.version_info < (3, 11), "config.toml items need tomllib")
    def test_doctor_warns_for_an_override_with_the_rules(self):
        self.write_override(OLD_RULES)
        found = self.doctor_lines()
        self.assertEqual(len(found), 1, found)
        for part in (str(self.override), "always on", "second time", "user-config --install",
                     "remove that block"):
            self.assertIn(part, found[0])

    @unittest.skipIf(sys.version_info < (3, 11), "config.toml items need tomllib")
    def test_no_warning_for_a_pointer_only_override_or_no_override(self):
        self.assertEqual(self.doctor_lines(), [])
        self.write_override("Vault: read {VAULT_DATA}/AGENTS.md first.\n\nNever pipe test output.\n")
        self.assertEqual(self.doctor_lines(), [])

    def test_detection_function(self):
        paths = graph.Paths(graph.ENGINE, self.data)
        self.assertIsNone(user_config.legacy_rules_override(paths))
        self.write_override(POINTER.read_text(encoding="utf-8"))
        self.assertIsNone(user_config.legacy_rules_override(paths))
        self.write_override(OLD_RULES)
        self.assertEqual(user_config.legacy_rules_override(paths), self.override)

    @unittest.skipIf(sys.version_info < (3, 11), "config.toml items need tomllib")
    def test_install_prints_the_same_warning(self):
        self.write_override(OLD_RULES)
        env = {"CODEX_HOME": str(self.home / ".codex")}
        args = type("A", (), {"install": True, "data": str(self.data), "force": False})()
        with mock.patch.dict("os.environ", env), redirect_stdout(io.StringIO()) as buf:
            with self.assertRaises(SystemExit):
                user_config.cmd_user_config(args)
        found = lines_with(buf.getvalue(), "WARN", "still holds the orchestration rules")
        self.assertEqual(len(found), 1, buf.getvalue())
        self.assertIn(str(self.override), found[0])
        # nothing is rewritten for the user
        self.assertEqual(self.override.read_text(encoding="utf-8"), OLD_RULES)
        # a second install changes nothing, so it does not repeat the warning
        with mock.patch.dict("os.environ", env), redirect_stdout(io.StringIO()) as again:
            with self.assertRaises(SystemExit):
                user_config.cmd_user_config(args)
        self.assertEqual(lines_with(again.getvalue(), "WARN", "still holds"), [])

    @unittest.skipIf(sys.version_info < (3, 11), "config.toml items need tomllib")
    def test_install_is_quiet_without_such_an_override(self):
        env = {"CODEX_HOME": str(self.home / ".codex")}
        args = type("A", (), {"install": True, "data": str(self.data), "force": False})()
        with mock.patch.dict("os.environ", env), redirect_stdout(io.StringIO()) as buf:
            with self.assertRaises(SystemExit):
                user_config.cmd_user_config(args)
        self.assertEqual(lines_with(buf.getvalue(), "WARN", "still holds"), [])


class TestShadowedNotes(DoctorBase):
    def setUp(self):
        super().setUp()
        (self.home / ".claude").mkdir()
        self.data = self.tmp / "data"
        self.init(self.data, profile="full")

    def infos(self, needle="own copy"):
        return lines_with(self.doctor(self.data), "INFO", needle)

    def test_no_info_without_overrides(self):
        for name in ("orchestration.md", "orchestration-details.md"):
            (self.data / "standards" / name).unlink(missing_ok=True)
        self.assertEqual(self.infos(), [])

    def test_info_per_shadowing_note_only(self):
        standards = self.data / "standards"
        standards.mkdir(exist_ok=True)
        (standards / "orchestration.md").write_text("# mine\n", encoding="utf-8")
        (standards / "orchestration-details.md").write_text("# mine too\n", encoding="utf-8")
        (standards / "unrelated.md").write_text("# not a default\n", encoding="utf-8")
        found = self.infos()
        self.assertEqual(len(found), 2, found)
        self.assertTrue(any("standards/orchestration:" in l for l in found))
        self.assertTrue(any("standards/orchestration-details:" in l for l in found))
        for line in found:
            self.assertIn("instead of the engine's default", line)
            self.assertIn("do not reach it", line)
            self.assertIn(str(graph.ENGINE / "defaults"), line)

    def test_inbox_template_info_only_when_it_differs(self):
        shipped = graph.ENGINE / "templates" / "inbox" / "_template.md"
        own = self.data / "inbox" / "_template.md"
        own.parent.mkdir(exist_ok=True)
        own.write_bytes(shipped.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
        self.assertEqual(self.infos("inbox/_template.md"), [])
        own.write_text(shipped.read_text(encoding="utf-8") + "\nmy extra line\n", encoding="utf-8")
        found = self.infos("inbox/_template.md")
        self.assertEqual(len(found), 1, found)
        self.assertIn("never refreshed", found[0])

    def test_memory_profile_has_no_shadow_info(self):
        (self.data / "standards").mkdir(exist_ok=True)
        (self.data / "standards" / "orchestration.md").write_text("# mine\n", encoding="utf-8")
        self.write_config(self.data, profile="memory")
        self.assertEqual(self.infos(), [])


class TestEditedWorkerFiles(DoctorBase):
    def setUp(self):
        super().setUp()
        self.claude = self.home / ".claude"
        self.agents = self.claude / "agents"
        self.agents.mkdir(parents=True)
        for src in (graph.ENGINE / "tools" / "claude-agents").glob("*.md"):
            shutil.copy2(src, self.agents / src.name)
        self.data = self.tmp / "data"
        self.init(self.data, profile="full")
        self.target = self.agents / "worker-low.md"

    def make_stale(self):
        """An earlier shipped version: the updater's own test (blob history) says so."""
        self.target.write_text("an earlier shipped worker-low\n", encoding="utf-8")
        old = onboarding._blob_id(self.target.read_bytes())
        return mock.patch.object(onboarding, "_shipped_blob_ids", return_value={old})

    def make_edited(self):
        self.target.write_text("my own worker-low\n", encoding="utf-8")
        return mock.patch.object(onboarding, "_shipped_blob_ids", return_value=set())

    def test_stale_shipped_version_keeps_the_warning_and_command(self):
        with self.make_stale():
            out = self.doctor(self.data)
            self.assertEqual(onboarding.edited_claude_agents(self.agents), [])
            self.assertEqual(onboarding.refreshable_claude_agents(self.agents), ["worker-low.md"])
        found = lines_with(out, "WARN", "claude-agents out of date")
        self.assertEqual(len(found), 1, out)
        self.assertIn("worker-low.md", found[0])
        self.assertIn("update --all", found[0])
        self.assertEqual(lines_with(out, "INFO", "edited by you"), [])

    def test_edited_file_is_info_without_update_all_advice(self):
        with self.make_edited():
            out = self.doctor(self.data)
            self.assertEqual(onboarding.edited_claude_agents(self.agents), ["worker-low.md"])
            self.assertEqual(onboarding.refreshable_claude_agents(self.agents), [])
        self.assertEqual(lines_with(out, "WARN", "claude-agents out of date"), [])
        found = lines_with(out, "INFO", "edited by you")
        self.assertEqual(len(found), 1, out)
        self.assertIn("worker-low.md", found[0])
        self.assertIn("delete the file", found[0])

    def test_codex_worker_files_follow_the_same_pattern(self):
        home = self.tmp / "codex" / "agents"
        home.mkdir(parents=True)
        for src in codex_hooks.AGENTS_DIR.glob("worker-*.toml"):
            shutil.copy2(src, home / src.name)
        for src, target in codex_hooks.skill_files(home):
            target.parent.mkdir(parents=True)
            shutil.copy2(src, target)
        edited = home / "worker-low.toml"
        edited.write_text("my own\n", encoding="utf-8")
        with mock.patch.object(onboarding, "_shipped_blob_ids", return_value=set()):
            level, msg = codex_hooks.workers_status(home)
        self.assertEqual(level, "INFO")
        self.assertIn("worker-low.toml", msg)
        self.assertIn("delete the file", msg)
        old = onboarding._blob_id(edited.read_bytes())
        with mock.patch.object(onboarding, "_shipped_blob_ids", return_value={old}):
            level, msg = codex_hooks.workers_status(home)
        self.assertEqual(level, "WARN")
        self.assertIn("update --all", msg)


class TestResumeDedup(orch.Base):
    RULE = orch.RULE_FILE.read_text(encoding="utf-8").replace("\r\n", "\n").strip("\n")

    def rollout(self, with_rule=True, name="rollout.jsonl", with_pointer=True) -> Path:
        path = self.tmp / name
        records = [{"type": "session_meta", "payload": {"id": "s", "source": "cli"}}]
        if with_pointer:
            records.append({"type": "response_item", "payload": {
                "type": "message", "role": "developer",
                "content": [{"type": "input_text", "text": self.pointer()}]}})
        if with_rule:
            records.append({"type": "response_item", "payload": {
                "type": "message", "role": "developer",
                "content": [{"type": "input_text", "text": self.RULE}]}})
        records.append({"type": "response_item", "payload": {
            "type": "message", "role": "user", "content": [{"type": "input_text", "text": "hi"}]}})
        path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")
        return path

    def emit(self, source, transcript=None, extra=None, profile=None) -> str:
        payload = {"hook_event_name": "SessionStart", "session_id": "s", "source": source}
        if transcript is not None:
            payload["transcript_path"] = str(transcript)
        return self.run_hook("orchestration-context.py", payload,
                             self.env(extra, profile)).stdout.strip()

    def test_startup_clear_compact_always_inject(self):
        rollout = self.rollout()
        for source in ("startup", "clear", "compact"):
            with self.subTest(source=source):
                out = self.emit(source, rollout)
                self.assertEqual(json.loads(out)["hookSpecificOutput"]["additionalContext"],
                                 self.pointer() + "\n\n" + self.RULE)

    def test_resume_with_the_rule_in_history_injects_nothing(self):
        self.assertEqual(self.emit("resume", self.rollout()), "")

    def test_resume_without_the_rule_injects(self):
        out = self.emit("resume", self.rollout(with_rule=False))
        self.assertEqual(json.loads(out)["hookSpecificOutput"]["additionalContext"], self.RULE)
        # a history without either text gets both, a history with only the rule gets the pointer
        both = self.emit("resume", self.rollout(with_rule=False, with_pointer=False))
        self.assertEqual(json.loads(both)["hookSpecificOutput"]["additionalContext"],
                         self.pointer() + "\n\n" + self.RULE)
        only_rule = self.emit("resume", self.rollout(with_pointer=False))
        self.assertEqual(json.loads(only_rule)["hookSpecificOutput"]["additionalContext"],
                         self.pointer())

    def test_unreadable_or_missing_transcript_injects(self):
        for transcript in (self.tmp / "missing.jsonl", self.tmp, None):
            with self.subTest(transcript=str(transcript)):
                self.assertIn("additionalContext", self.emit("resume", transcript))

    def test_marker_found_across_a_chunk_boundary_and_beyond_the_first_chunk(self):
        hook = orch.HOOKS / "orchestration-context.py"
        import importlib.util
        spec = importlib.util.spec_from_file_location("orch_ctx_hook", hook)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        for pad in (mod.SCAN_CHUNK - 10, mod.SCAN_CHUNK * 2 + 7):
            path = self.tmp / f"big{pad}.jsonl"
            path.write_bytes(b"x" * pad + b"\n" + self.rollout().read_bytes())
            self.assertTrue(mod._history_has_rule(str(path), self.RULE), pad)
        with mock.patch.object(mod, "SCAN_LIMIT", mod.SCAN_CHUNK):
            self.assertFalse(mod._history_has_rule(str(path), self.RULE))  # beyond the cap: inject

    def test_layer_off_and_subagents_stay_silent_on_resume(self):
        rollout = self.rollout(with_rule=False)
        self.assertEqual(self.emit("resume", rollout, {"VAULT_ORCH": "off"}), "")
        self.assertEqual(self.emit("resume", rollout, profile="memory"), "")
        sub = self.tmp / "sub.jsonl"
        sub.write_text(json.dumps({"type": "session_meta", "payload": {
            "source": {"subagent": {"thread_spawn": {}}}, "parent_thread_id": "p"}}) + "\n",
            encoding="utf-8")
        self.assertEqual(self.emit("resume", sub), "")


if __name__ == "__main__":
    unittest.main()
