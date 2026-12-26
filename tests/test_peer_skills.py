"""The peer skills: the Codex `claude` skill (installed with the worker profiles) and
the .bak copy for a user's own Claude skill. Temp dirs only, never the real home."""
from __future__ import annotations

import importlib.util
import io
import os
import sys
import tempfile
import types
import unittest
from argparse import Namespace
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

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
import codex_hooks as xh  # noqa: E402
import onboarding  # noqa: E402
import uninstall as un  # noqa: E402

SOURCE = TOOLS_DIR / "codex-skills" / "claude" / "SKILL.md"
OLD = b"old shipped skill\n"


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.codex, self.claude, self.data = root / "codex", root / "claude", root / "vault"
        for d in (root / "home", self.codex, self.claude, self.data):
            d.mkdir()
        patcher = mock.patch.dict(os.environ, {
            "HOME": str(root / "home"), "USERPROFILE": str(root / "home"),
            "CODEX_HOME": str(self.codex), "CLAUDE_CONFIG_DIR": str(self.claude),
            "VAULT_DATA": str(self.data)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.agents = self.codex / "agents"
        self.skill = self.codex / "skills" / "claude" / "SKILL.md"

    def codex_hooks(self, install=True, agents_only=True):
        out = io.StringIO()
        with redirect_stdout(out):
            xh.cmd_codex_hooks(Namespace(install=install, agents_only=agents_only, force=False,
                                         hooks=None, agents_dir=None))
        return out.getvalue()

    def set_profile(self, profile):
        (self.data / "vault.config.json").write_text(
            f'{{"profile": "{profile}"}}\n', encoding="utf-8")

    def shipped_before(self):
        """Make OLD count as an earlier shipped version of any engine file."""
        return mock.patch.object(onboarding, "_shipped_blob_ids",
                                 return_value={onboarding._blob_id(OLD)})


class CodexSkill(Base):
    def test_install_into_codex_home(self):
        self.assertIn("install skills: claude", self.codex_hooks(install=False))
        self.assertFalse(self.skill.exists())
        self.assertIn("installed skill:", self.codex_hooks())
        self.assertEqual(self.skill.read_bytes(), SOURCE.read_bytes())
        self.assertEqual(xh.workers_status()[0], "OK")

    def test_old_shipped_version_is_refreshed(self):
        self.codex_hooks()
        self.skill.write_bytes(OLD)
        with self.shipped_before():
            self.assertEqual(xh.refreshable_workers(), ["skill claude"])
            self.assertIn("updated skill:", self.codex_hooks())
        self.assertEqual(self.skill.read_bytes(), SOURCE.read_bytes())

    def test_customised_skill_is_kept_and_reported(self):
        self.codex_hooks()
        self.skill.write_bytes(b"my own claude skill\n")
        self.assertEqual(xh.refreshable_workers(), [])
        self.assertIn("keep customized skills: claude", self.codex_hooks(install=False))
        self.assertIn("kept customized skill:", self.codex_hooks())
        level, message = xh.workers_status()
        self.assertEqual(level, "INFO")
        self.assertIn("skill claude", message)
        self.assertEqual(self.skill.read_bytes(), b"my own claude skill\n")

    def test_missing_skill_is_reported_and_refreshable(self):
        self.codex_hooks()
        self.skill.unlink()  # an install from before the skill existed
        self.assertEqual(xh.refreshable_workers(), ["skill claude"])
        level, message = xh.workers_status()
        self.assertEqual(level, "WARN")
        self.assertIn("skill claude missing", message)

    def test_no_refresh_without_an_installed_worker(self):
        self.assertEqual(xh.refreshable_workers(), [])

    def test_memory_profile_skips_the_skill(self):
        self.set_profile("memory")
        self.codex_hooks(agents_only=False)
        self.assertFalse(self.skill.exists())

    def test_uninstall_removes_only_the_shipped_skill(self):
        self.codex_hooks()
        self.assertEqual(xh.skill_leftovers(), ["claude"])
        mine = self.codex / "skills" / "mine" / "SKILL.md"
        mine.parent.mkdir()
        mine.write_text("mine", encoding="utf-8")
        kept: list = []
        un.apply(un.plan_codex_workers(self.codex, kept))
        self.assertFalse(self.skill.parent.exists())
        self.assertTrue(mine.exists())
        self.assertEqual(kept, [])

    def test_uninstall_keeps_a_customised_skill(self):
        self.skill.parent.mkdir(parents=True)
        self.skill.write_bytes(b"my own claude skill\n")
        self.assertEqual(xh.skill_leftovers(), [])
        kept: list = []
        self.assertEqual(un.plan_codex_workers(self.codex, kept), [])
        self.assertIn(str(self.skill), kept[0])


class ClaudeSkillBackup(Base):
    def setup_skills(self):
        out = io.StringIO()
        with redirect_stdout(out):
            onboarding._setup_skills_in(self.claude)
        return out.getvalue()

    def test_own_skill_is_copied_before_overwrite(self):
        dest = self.claude / "skills" / "codex" / "SKILL.md"
        dest.parent.mkdir(parents=True)
        dest.write_bytes(b"mine one\n")
        self.assertIn("backup", self.setup_skills())
        dest.write_bytes(b"mine two\n")
        self.setup_skills()
        backups = sorted(p.read_bytes() for p in dest.parent.glob("SKILL.md.bak*"))
        self.assertEqual(backups, [b"mine one\n", b"mine two\n"])
        self.assertEqual(dest.read_bytes(), onboarding._lf_bytes(
            TOOLS_DIR / "claude-skills" / "codex" / "SKILL.md"))

    def test_own_skill_is_not_an_engine_leftover(self):
        dest = self.claude / "skills" / "codex" / "SKILL.md"
        dest.parent.mkdir(parents=True)
        sources = [(self.claude, "test")]
        with mock.patch.object(onboarding.claude_dirs, "sources", lambda _data: sources):
            dest.write_text("my own codex skill", encoding="utf-8")
            self.assertEqual(onboarding._memory_leftovers(self.data, None, None), [])
            dest.write_bytes((TOOLS_DIR / "claude-skills" / "codex" / "SKILL.md").read_bytes())
            lines = onboarding._memory_leftovers(self.data, None, None)
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].endswith(": codex"), lines[0])

    def test_shipped_version_needs_no_backup(self):
        dest = self.claude / "skills" / "codex" / "SKILL.md"
        dest.parent.mkdir(parents=True)
        dest.write_bytes(OLD)
        with self.shipped_before():
            self.assertNotIn("backup", self.setup_skills())
        self.assertEqual(list(dest.parent.glob("*.bak*")), [])


class SharedText(unittest.TestCase):
    def test_style_section_is_identical(self):
        sections = []
        for path in (TOOLS_DIR / "claude-skills" / "codex" / "SKILL.md", SOURCE):
            text = path.read_bytes().replace(b"\r\n", b"\n")
            start = text.index(b"## Pick the style")
            sections.append(text[start:text.index(b"## How to call", start)])
        self.assertEqual(sections[0], sections[1])


if __name__ == "__main__":
    unittest.main()
