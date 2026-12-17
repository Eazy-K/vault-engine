"""Git-guard folder scope with the data folder only 'saved for the user' (no env var).

The Windows registry is replaced by a fake `winreg` module; the real one is never read."""
from __future__ import annotations

import importlib.util
import os
import shutil
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolation  # noqa: E402

TOOLS = Path(__file__).resolve().parent.parent / "tools"
ENV_KEYS = ("VAULT_DATA", "VAULT_HOME", "VAULT_ORCH", "CLAUDE_PROJECT_DIR")


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def fake_winreg(saved: str | None):
    class Key:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def query(key, name):
        if saved is not None and name == "VAULT_DATA":
            return saved, 1
        raise OSError(name)

    return types.SimpleNamespace(HKEY_CURRENT_USER=None, REG_EXPAND_SZ=2,
                                 OpenKey=lambda *a, **k: Key(), QueryValueEx=query)


class TestSavedDataScope(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(os.path.realpath(tempfile.mkdtemp()))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.data = self.tmp / "data"
        (self.data / ".graph").mkdir(parents=True)
        self.inside = self.tmp / "work"
        self.inside.mkdir()
        self.outside = Path(os.path.realpath(tempfile.mkdtemp()))
        self.addCleanup(shutil.rmtree, self.outside, ignore_errors=True)
        _isolation.recognise_folders(self.data, self.inside)
        self.codex = _load(TOOLS / "codex-hooks" / "git-guard.py", "cx_guard")
        self.claude = _load(TOOLS / "claude-hooks" / "git-guard.py", "cl_guard")

    def run_with(self, saved, cwd):
        env = {k: v for k, v in os.environ.items() if k not in ENV_KEYS}
        payload = {"cwd": str(cwd)}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.dict(sys.modules, {"winreg": fake_winreg(saved)}):
            return self.codex.ban_applies(payload), self.claude._subagent_ban_applies(payload)

    def test_saved_data_recognised_folder_keeps_ban(self):
        self.assertEqual(self.run_with(str(self.data), self.inside), (True, True))

    def test_saved_data_unrecognised_folder_has_no_ban(self):
        self.assertEqual(self.run_with(str(self.data), self.outside), (False, False))

    def test_nothing_saved_keeps_ban_everywhere(self):
        self.assertEqual(self.run_with(None, self.outside), (True, True))
        self.assertEqual(self.run_with(None, self.inside), (True, True))


if __name__ == "__main__":
    unittest.main()
