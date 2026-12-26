"""A temporary git engine with an earlier and a current shipped version of the worker
files, for the settings-only refresh tests."""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import codex_hooks
import onboarding

REPO_ROOT = Path(__file__).resolve().parent.parent


class HistoryEngine(unittest.TestCase):
    """self.tmp/engine holds the shipped worker files, committed twice: first with an
    extra "OLD RULE" line (self.old(rel)), then as they are in this checkout."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.engine = self.tmp / "engine"
        self.data = self.tmp / "data"
        self.data.mkdir()
        rels = [p.relative_to(REPO_ROOT).as_posix()
                for folder, pattern in (("claude-agents", "*.md"), ("codex-agents", "*.toml"))
                for p in (REPO_ROOT / "tools" / folder).glob(pattern)]
        self.current = {r: (REPO_ROOT / r).read_text(encoding="utf-8") for r in rels}
        self._git("init", "-q", str(self.engine), cwd=self.tmp)
        for version in (self.old, self.current.__getitem__):
            for rel in rels:
                path = self.engine / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(version(rel).encode("utf-8"))
            self._git("add", "-A")
            self._git("-c", "user.name=t", "-c", "user.email=t@invalid", "-c",
                      "commit.gpgsign=false", "commit", "-qm", "v", "--no-verify")
        for patch in (mock.patch.object(onboarding.g, "ENGINE", self.engine),
                      mock.patch.object(codex_hooks, "AGENTS_DIR",
                                        self.engine / "tools" / "codex-agents")):
            patch.start()
            self.addCleanup(patch.stop)

    def _git(self, *args, cwd=None):
        env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        subprocess.run(["git", "-c", "core.autocrlf=false", "-c", "core.hooksPath=none", *args],
                       cwd=cwd or self.engine, env=env, check=True, capture_output=True)

    def old(self, rel: str) -> str:
        """The earlier shipped text of `rel`: one instruction line fewer up to date."""
        text = self.current[rel]
        if rel.endswith(".toml"):
            head, sep, tail = text.rpartition('"""')
            return f"{head}\n- OLD RULE{sep}{tail}"
        return text + "- OLD RULE\n"

    def config(self, **values):
        import json
        (self.data / "vault.config.json").write_text(json.dumps(values), encoding="utf-8")
