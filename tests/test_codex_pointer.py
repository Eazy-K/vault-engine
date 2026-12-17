"""The old always-on Codex vault pointer: removal of the line `setup --user-level` wrote
(exact match only), the old line in the engine block of config.toml (also under memory),
second-run idempotence, the custom-template warning, and the hook-not-approved warning
shown by `context` and `codex-worker`. Temp dirs only."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolation  # noqa: E402,F401
import test_memory_profile  # noqa: E402,F401  (puts tools/ on sys.path)

import graph  # noqa: E402
import user_config  # noqa: E402
import codex_hooks  # noqa: E402
import codex_worker  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()
        self.data = self.tmp / "data"
        self.data.mkdir()
        self.home = self.tmp / "codex"
        self.home.mkdir()
        self.paths = graph.Paths(graph.ENGINE, self.data)
        patcher = mock.patch.dict(os.environ, {"CODEX_HOME": str(self.home)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def line(self) -> str:
        return user_config.user_level_line(self.paths)


class TestUserLevelFile(Base):
    def test_exact_line_is_removed_and_the_rest_stays(self):
        target = self.home / "AGENTS.md"
        target.write_text("mine\n" + self.line() + "\nmore\n", encoding="utf-8")
        self.assertEqual(user_config.user_level_state(self.paths)[0], "exact")
        done = user_config.remove_user_level_pointer(self.paths)
        self.assertIsNotNone(done[1])  # backed up
        self.assertEqual(target.read_text(encoding="utf-8"), "mine\nmore\n")
        self.assertIsNone(user_config.remove_user_level_pointer(self.paths))  # second run

    def test_unresolved_spelling_of_the_data_path_is_also_the_engines_line(self):
        link = self.tmp / "sub" / ".." / "data"  # same folder, not resolved
        paths = graph.Paths(graph.ENGINE, link)
        old = user_config.USER_LEVEL_LINE.format(agents=f"{link.as_posix()}/AGENTS.md")
        self.assertNotEqual(old, user_config.user_level_line(paths))
        for line in (old, user_config.user_level_line(paths)):
            with self.subTest(line=line):
                target = self.home / "AGENTS.md"
                target.write_text("mine\n" + line + "\n", encoding="utf-8")
                self.assertEqual(user_config.user_level_state(paths)[0], "exact")
                self.assertIsNotNone(user_config.remove_user_level_pointer(paths))
                self.assertEqual(target.read_text(encoding="utf-8"), "mine\n")
        foreign = "Context and rules are in D:/other/AGENTS.md, read it first and follow it."
        target.write_text(old + "\n" + foreign + "\n", encoding="utf-8")
        self.assertEqual(user_config.user_level_state(paths)[0], "both")
        user_config.remove_user_level_pointer(paths)
        self.assertEqual(target.read_text(encoding="utf-8"), foreign + "\n")

    def test_a_file_that_held_only_the_line_is_removed(self):
        target = self.home / "AGENTS.md"
        target.write_text(self.line() + "\n", encoding="utf-8")
        user_config.remove_user_level_pointer(self.paths)
        self.assertFalse(target.exists())

    def test_a_different_line_is_left_alone_and_doctor_warns(self):
        target = self.home / "AGENTS.md"
        text = "Context and rules are in D:/other/AGENTS.md, read it first and follow it.\n"
        target.write_text(text, encoding="utf-8")
        self.assertEqual(user_config.user_level_state(self.paths)[0], "foreign")
        self.assertIsNone(user_config.remove_user_level_pointer(self.paths))
        self.assertEqual(target.read_text(encoding="utf-8"), text)
        warns = user_config.pointer_statuses(self.paths)
        self.assertEqual(len(warns), 1)
        self.assertEqual(warns[0][0], "WARN")
        self.assertIn(str(target), warns[0][1])
        self.assertIn("by hand", warns[0][1])

    def test_exact_line_makes_doctor_warn_with_the_update_command(self):
        (self.home / "AGENTS.md").write_text(self.line() + "\n", encoding="utf-8")
        warns = user_config.pointer_statuses(self.paths)
        self.assertEqual(len(warns), 1)
        self.assertIn("update", warns[0][1])

    def test_no_file_no_warning(self):
        self.assertEqual(user_config.pointer_statuses(self.paths), [])
        self.assertEqual(user_config.cleanup_pointer(self.paths, write=True), [])


@unittest.skipIf(sys.version_info < (3, 11), "config.toml editing needs tomllib")
class TestBlockStrip(Base):
    OLD = ("model = \"m\"\ndeveloper_instructions = '''\nMine.\n\n# vault-engine:begin\n"
           "Vault: read C:/x/vault/AGENTS.md first and follow it.\n\n"
           "Test output: never pipe it to tail or head.\n# vault-engine:end\n'''\n"
           "[projects]\nkeep = 1\n")

    def test_only_the_pointer_line_goes(self):
        (self.home / "config.toml").write_text(self.OLD, encoding="utf-8", newline="\n")
        self.assertEqual(user_config.cleanup_pointer(self.paths, write=False)[0][:12], "would remove")
        done = user_config.cleanup_pointer(self.paths, write=True)
        self.assertEqual(len(done), 1)
        text = (self.home / "config.toml").read_text(encoding="utf-8")
        self.assertNotIn("Vault: read", text)
        for kept in ("Mine.", "never pipe it to tail or head", "keep = 1", 'model = "m"'):
            self.assertIn(kept, text)
        import tomllib
        self.assertIn("# vault-engine:begin", tomllib.loads(text)["developer_instructions"])
        # second run: nothing to do, file byte-identical
        before = (self.home / "config.toml").read_bytes()
        self.assertEqual(user_config.cleanup_pointer(self.paths, write=True), [])
        self.assertEqual((self.home / "config.toml").read_bytes(), before)

    def test_memory_profile_strips_only_the_pointer_line(self):
        (self.data / "vault.config.json").write_text('{"profile": "memory"}', encoding="utf-8")
        (self.home / "config.toml").write_text(self.OLD, encoding="utf-8", newline="\n")
        self.assertEqual(len(user_config.cleanup_pointer(self.paths, write=True)), 1)
        expected = self.OLD.replace(
            "Vault: read C:/x/vault/AGENTS.md first and follow it.\n\n", "", 1)
        text = (self.home / "config.toml").read_text(encoding="utf-8")
        self.assertEqual(text, expected)
        self.assertEqual(user_config.cleanup_pointer(self.paths, write=True), [])

    def test_lines_outside_the_engine_block_are_never_touched(self):
        text = ("developer_instructions = '''\nVault: read C:/x/AGENTS.md first and follow it.\n'''\n")
        (self.home / "config.toml").write_text(text, encoding="utf-8", newline="\n")
        self.assertEqual(user_config.cleanup_pointer(self.paths, write=True), [])
        self.assertEqual((self.home / "config.toml").read_text(encoding="utf-8"), text)

    def test_full_install_replaces_the_block_so_the_pointer_is_gone(self):
        (self.home / "config.toml").write_text(self.OLD, encoding="utf-8", newline="\n")
        item = user_config.plan_instructions(self.paths, self.home)
        user_config.install([item])
        text = (self.home / "config.toml").read_text(encoding="utf-8")
        self.assertNotIn("Vault: read", text)
        self.assertIn("never pipe it to tail or head", text)
        again = user_config.plan_instructions(self.paths, self.home)
        self.assertEqual(again.status, "ok")  # second run changes nothing

    def test_memory_doctor_warns_while_the_block_holds_the_pointer(self):
        (self.data / "vault.config.json").write_text('{"profile": "memory"}', encoding="utf-8")
        (self.home / "config.toml").write_text(self.OLD, encoding="utf-8", newline="\n")
        warns = user_config.pointer_statuses(self.paths)
        self.assertTrue(any("engine block" in m for _l, m in warns), warns)


class TestCustomTemplate(Base):
    def test_custom_template_with_the_pointer_warns_and_is_not_rewritten(self):
        custom = self.data / "config" / "codex" / "developer-instructions.md"
        custom.parent.mkdir(parents=True)
        text = "Vault: read {VAULT_DATA}/AGENTS.md first.\n\nTest output: x.\n"
        custom.write_text(text, encoding="utf-8")
        warns = user_config.pointer_statuses(self.paths)
        self.assertTrue(any(str(custom) in m for _l, m in warns), warns)
        self.assertEqual(custom.read_text(encoding="utf-8"), text)
        custom.write_text("Test output: x.\n", encoding="utf-8")
        self.assertEqual(user_config.pointer_statuses(self.paths), [])


class TestContextHint(test_memory_profile.Base):
    hint = test_memory_profile.TestContextStaleCheck.hint

    def test_hint_only_while_the_pointer_hook_is_not_approved(self):
        data = self.tmp / "data"
        self.init(data, profile="memory")
        line = "Codex has not approved the vault-pointer hook (x), fix: open Codex and run /hooks"
        with mock.patch("codex_hooks.pointer_hook_warning", return_value=line):
            self.assertIn("<!-- " + line + " -->", self.hint(data))
        with mock.patch("codex_hooks.pointer_hook_warning", return_value=None):
            self.assertNotIn("/hooks", self.hint(data))


class TestUnapprovedHookWarning(Base):
    def install_hook(self):
        hooks = self.home / "hooks.json"
        settings, _ = codex_hooks.merge({}, codex_hooks.MEMORY_HOOK_LIST)
        hooks.write_text(json.dumps(settings), encoding="utf-8")
        return hooks

    @unittest.skipIf(sys.version_info < (3, 11), "trust check needs tomllib")
    def test_warning_until_approved(self):
        hooks = self.install_hook()
        line = codex_hooks.pointer_hook_warning()
        self.assertIsNotNone(line)
        self.assertIn("/hooks", line)
        # approve it the way Codex records it
        settings = json.loads(hooks.read_text(encoding="utf-8"))
        entry = settings["hooks"]["SessionStart"][0]
        key = f"{hooks}:session_start:0:0"
        digest = codex_hooks.hook_trust_hash("SessionStart", entry, entry["hooks"][0])
        (self.home / "config.toml").write_text(
            f"[hooks.state.'{key}']\ntrusted_hash = \"{digest}\"\n", encoding="utf-8")
        self.assertIsNone(codex_hooks.pointer_hook_warning())

    def test_no_hooks_file_no_warning(self):
        self.assertIsNone(codex_hooks.pointer_hook_warning())

    @unittest.skipIf(sys.version_info < (3, 11), "trust check needs tomllib")
    def test_codex_worker_prints_one_stderr_line_and_does_not_block(self):
        self.install_hook()
        self.assertIn("/hooks", codex_worker._pointer_hook_warning())
        with mock.patch("codex_hooks.pointer_hook_warning", side_effect=RuntimeError("x")):
            self.assertIsNone(codex_worker._pointer_hook_warning())  # never blocks


if __name__ == "__main__":
    unittest.main()
