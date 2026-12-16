"""Codex hook trust (config.toml [hooks.state]) as seen by doctor and the installer.
Temporary CODEX_HOME fixtures only; nothing touches a real Codex home."""
from __future__ import annotations

import importlib.util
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

for _var in ("VAULT_DATA", "VAULT_HOME"):
    os.environ.pop(_var, None)
sys.modules["winreg"] = types.SimpleNamespace(
    HKEY_CURRENT_USER=None, OpenKey=lambda *a: (_ for _ in ()).throw(OSError("no registry")))
TOOLS_DIR = Path(__file__).resolve().parent.parent / "tools"
spec = importlib.util.spec_from_file_location("graph", TOOLS_DIR / "graph.py")
graph = importlib.util.module_from_spec(spec)
sys.modules["graph"] = graph
spec.loader.exec_module(graph)
sys.path.insert(0, str(TOOLS_DIR))
import codex_hooks  # noqa: E402

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10: doctor can only say INFO (unverifiable)
    tomllib = None


def toml_key(hooks_path: Path, event: str, gi: int, hi: int) -> str:
    return f"{hooks_path}:{codex_hooks.EVENT_LABELS[event]}:{gi}:{hi}"


class TestCodexHookTrust(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.hooks = self.tmp / "hooks.json"
        self.config = self.tmp / "config.toml"
        settings, _ = codex_hooks.merge({})
        self.settings = settings
        self.hooks.write_text(json.dumps(settings), encoding="utf-8")

    def trust_lines(self, skip=(), tamper=()):
        lines = ["[hooks.state]"]
        for event, filename, _m in codex_hooks.HOOK_LIST:
            for gi, entry in enumerate(self.settings["hooks"][event]):
                for hi, handler in enumerate(entry["hooks"]):
                    if filename not in handler["command"]:
                        continue
                    if filename in skip:
                        continue
                    digest = codex_hooks.hook_trust_hash(event, entry, handler)
                    if filename in tamper:
                        digest = "sha256:" + "0" * 64
                    key = toml_key(self.hooks, event, gi, hi).replace("'", "")
                    lines += [f"[hooks.state.'{key}']", f'trusted_hash = "{digest}"']
        return "\n".join(lines) + "\n"

    def status(self):
        return codex_hooks.trust_status(self.hooks, self.config)

    @unittest.skipIf(tomllib is None, "tomllib needs Python 3.11+")
    def test_all_trusted_is_ok(self):
        self.config.write_text(self.trust_lines(), encoding="utf-8")
        level, message = self.status()
        self.assertEqual(level, "OK", message)

    @unittest.skipIf(tomllib is None, "tomllib needs Python 3.11+")
    def test_unapproved_hook_warns_with_name_and_fix(self):
        self.config.write_text(self.trust_lines(skip=("orchestration-context.py",)),
                               encoding="utf-8")
        level, message = self.status()
        self.assertEqual(level, "WARN")
        self.assertIn("orchestration-context.py", message)
        self.assertIn("/hooks", message)
        self.assertNotIn("git-guard.py", message)

    @unittest.skipIf(tomllib is None, "tomllib needs Python 3.11+")
    def test_changed_hook_warns(self):
        self.config.write_text(self.trust_lines(tamper=("git-guard.py",)), encoding="utf-8")
        level, message = self.status()
        self.assertEqual(level, "WARN")
        self.assertIn("git-guard.py", message)
        self.assertIn("changed since approval", message)

    @unittest.skipIf(tomllib is None, "tomllib needs Python 3.11+")
    def test_missing_state_or_config_warns_not_ok(self):
        self.assertEqual(self.status()[0], "WARN")  # no config.toml at all
        self.config.write_text('model = "x"\n', encoding="utf-8")
        level, message = self.status()
        self.assertEqual(level, "WARN")
        self.assertIn("orchestration-context.py", message)

    def test_unreadable_config_is_info_not_ok(self):
        self.config.write_text("[hooks.state\nbroken", encoding="utf-8")
        self.assertEqual(self.status()[0], "INFO")

    def test_hash_depends_on_command_matcher_and_timeout(self):
        entry = {"matcher": "x", "hooks": [{"type": "command", "command": "c"}]}
        handler = entry["hooks"][0]
        base = codex_hooks.hook_trust_hash("Stop", entry, handler)
        self.assertEqual(base, codex_hooks.hook_trust_hash("Stop", entry, dict(handler)))
        self.assertNotEqual(base, codex_hooks.hook_trust_hash("Stop", entry, {**handler, "command": "d"}))
        self.assertNotEqual(base, codex_hooks.hook_trust_hash("Stop", {**entry, "matcher": "y"}, handler))
        self.assertNotEqual(base, codex_hooks.hook_trust_hash("Stop", entry, {**handler, "timeout": 5}))

    def test_install_prints_approval_reminder_only_when_changed(self):
        hooks = self.tmp / "new" / "hooks.json"
        agents = self.tmp / "new" / "agents"

        def run():
            out = io.StringIO()
            with redirect_stdout(out):
                codex_hooks.cmd_codex_hooks(Namespace(install=True, hooks=str(hooks),
                                                      agents_dir=str(agents)))
            return out.getvalue()
        self.assertIn("run /hooks", run())
        self.assertNotIn("run /hooks", run())


if __name__ == "__main__":
    unittest.main()
