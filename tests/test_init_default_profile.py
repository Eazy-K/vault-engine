"""`init` on a new data folder installs the memory profile; an existing vault keeps its own.

Runs in temp dirs with an isolated git identity and home. Standard library `unittest` only.
"""
from __future__ import annotations

import io
import json
import os
import shutil
import sys
import tempfile
import types
import unittest
from argparse import Namespace
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

for _var in ("VAULT_DATA", "VAULT_HOME", "CLAUDE_CONFIG_DIR"):
    os.environ.pop(_var, None)


def _no_registry(*_args):
    raise OSError("tests never read the real registry")


sys.modules.setdefault("winreg", types.SimpleNamespace(HKEY_CURRENT_USER=None, OpenKey=_no_registry))

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = REPO_ROOT / "tools"
sys.path.insert(0, str(TOOLS_DIR))
import graph  # noqa: E402
import onboarding  # noqa: E402

ENABLE = "--profile full"


class TestInitDefaultProfile(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        cfg = self.tmp / "gitconfig"
        cfg.write_text("[commit]\n\tgpgsign = false\n[user]\n\tname = Test Runner\n"
                       "\temail = tester@example.com\n", encoding="utf-8", newline="\n")
        env = mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(cfg),
                                           "GIT_CONFIG_NOSYSTEM": "1"}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        self.home = self.tmp / "home"
        self.home.mkdir()

    def init(self, target: Path, **kw) -> str:
        base = dict(dir=str(target), feedback=None, feedback_mode=None, project_root=None,
                    yes=True)
        base.update(kw)
        with redirect_stdout(io.StringIO()) as buf:
            onboarding.cmd_init(Namespace(**base))
        return buf.getvalue()

    def config(self, data: Path) -> dict:
        return json.loads((data / "vault.config.json").read_text(encoding="utf-8"))

    def agents(self, data: Path) -> str:
        return (data / "AGENTS.md").read_text(encoding="utf-8")

    def template(self, name: str) -> str:
        return (REPO_ROOT / "templates" / name).read_text(encoding="utf-8")

    def test_new_folder_without_profile_is_memory(self):
        data = self.tmp / "new"
        out = self.init(data)
        self.assertEqual(self.config(data).get("profile"), "memory")
        self.assertEqual(graph.read_install_profile(data), "memory")
        self.assertEqual(self.agents(data), self.template("AGENTS.memory.md"))
        self.assertIn("not installed", out)
        self.assertIn(f"init \"{data}\" {ENABLE}", out)

    def test_new_folder_explicit_full_is_full(self):
        data = self.tmp / "full"
        out = self.init(data, profile="full")
        self.assertEqual(self.config(data).get("profile"), "full")
        self.assertEqual(self.agents(data), self.template("AGENTS.md"))
        self.assertNotIn("not installed", out)

    def test_new_folder_explicit_memory_is_memory(self):
        data = self.tmp / "mem"
        out = self.init(data, profile="memory")
        self.assertEqual(self.config(data).get("profile"), "memory")
        self.assertIn(ENABLE, out)

    def test_existing_vault_without_profile_key_stays_full(self):
        data = self.tmp / "old"
        data.mkdir()
        (data / "vault.config.json").write_text(
            json.dumps({"feedback": {"level": "off", "mode": "ask"}, "schema": 1}),
            encoding="utf-8")
        out = self.init(data)
        self.assertNotIn("profile", self.config(data))
        self.assertEqual(graph.read_install_profile(data), "full")
        self.assertEqual(self.agents(data), self.template("AGENTS.md"))
        self.assertNotIn("not installed", out)

    def test_existing_vault_with_empty_config_stays_full(self):
        data = self.tmp / "empty"
        data.mkdir()
        (data / "vault.config.json").write_text("{}", encoding="utf-8")
        self.init(data)
        self.assertNotIn("profile", self.config(data))
        self.assertEqual(graph.read_install_profile(data), "full")

    def test_rerun_on_new_default_vault_keeps_memory(self):
        data = self.tmp / "again"
        self.init(data)
        out = self.init(data)
        self.assertEqual(self.config(data).get("profile"), "memory")
        self.assertIn(ENABLE, out)

    def test_existing_memory_vault_reinit_stays_memory(self):
        data = self.tmp / "memvault"
        self.init(data, profile="memory")
        self.init(data)
        self.assertEqual(self.config(data).get("profile"), "memory")

    def test_doctor_info_has_enable_command(self):
        data = self.tmp / "doc"
        self.init(data)
        env = {"VAULT_ENGINE": str(graph.ENGINE), "VAULT_DATA": str(data),
               "PATH": os.environ.get("PATH", "")}
        with mock.patch.dict(os.environ, env, clear=True), \
             mock.patch("pathlib.Path.home", return_value=self.home), \
             mock.patch("onboarding.urllib.request.urlopen", side_effect=OSError("no ollama")), \
             redirect_stdout(io.StringIO()) as buf:
            with self.assertRaises(SystemExit):
                onboarding.cmd_doctor(Namespace())
        line = next(x for x in buf.getvalue().splitlines() if "install profile: memory" in x)
        self.assertIn(ENABLE, line)

    def test_folder_with_agents_md_but_no_config_stays_full(self):
        # A vault from before vault.config.json existed: AGENTS.md is there, the config is not.
        data = self.tmp / "old"
        data.mkdir()
        (data / "AGENTS.md").write_text("# AGENTS.md\n", encoding="utf-8", newline="\n")
        self.init(data)
        self.assertNotEqual(self.config(data).get("profile"), "memory")
        self.assertEqual(graph.read_install_profile(data), "full")


if __name__ == "__main__":
    unittest.main()
