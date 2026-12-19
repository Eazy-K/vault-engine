"""queue-runner and codex-worker refuse under the installed memory profile (exit 1, nothing
done), --force overrides, the full profile and dry runs are unchanged. Not tied to VAULT_ORCH."""
from __future__ import annotations

import os
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # tests/ for bare sibling imports
from test_memory_profile import Base, TOOLS_DIR


class TestWorkerMemoryRefusal(Base):
    def setUp(self):
        super().setUp()
        self.env = dict(os.environ)
        for var in ("VAULT_ORCH", "VAULT_HOME"):
            self.env.pop(var, None)
        self.env.update({"HOME": str(self.home), "USERPROFILE": str(self.home)})
        self.marker = self.tmp / "ran.txt"
        self.fake = self.tmp / "fake_bin.py"  # would leave a marker if anything started it
        self.fake.write_text(f"open({str(self.marker)!r}, 'w').write('x')\n", encoding="utf-8")
        self.prompt = self.tmp / "p.md"
        self.prompt.write_text("do nothing\n", encoding="utf-8")

    def run_cmd(self, data: Path, *args: str):
        env = dict(self.env, VAULT_DATA=str(data))
        return subprocess.run([sys.executable, str(TOOLS_DIR / "graph.py"), *args], env=env,
                              capture_output=True, text=True, encoding="utf-8", timeout=120)

    def worker(self, data, *extra):
        return self.run_cmd(data, "codex-worker", "--prompt-file", str(self.prompt),
                            "--worktree", str(self.tmp / "nowt"), "--codex", str(self.fake), *extra)

    def queue(self, data, *extra):
        return self.run_cmd(data, "queue-runner", "--claude", str(self.fake), *extra)

    def test_memory_refuses_and_does_nothing(self):
        data = self.tmp / "d"
        self.write_config(data, profile="memory")
        for res in (self.worker(data), self.queue(data)):
            self.assertEqual(res.returncode, 1, res.stderr)
            self.assertEqual(len(res.stderr.strip().splitlines()), 1, res.stderr)
            self.assertIn("memory profile", res.stderr)
            self.assertIn("--force", res.stderr)
        self.assertFalse(self.marker.exists())
        self.assertFalse((data / ".graph").exists())

    def test_force_runs(self):
        data = self.tmp / "d"
        self.write_config(data, profile="memory")
        for res in (self.worker(data, "--force"), self.queue(data, "--force")):
            self.assertNotIn("memory profile", res.stderr)
            self.assertEqual(res.returncode, 2, res.stderr)  # got past the gate, failed on setup

    def test_full_and_unset_unchanged(self):
        for cfg in ({"profile": "full"}, {}):
            data = self.tmp / "d"
            self.write_config(data, **cfg)
            for res in (self.worker(data), self.queue(data)):
                self.assertNotIn("memory profile", res.stderr)
                self.assertEqual(res.returncode, 2, res.stderr)

    def test_dry_run_is_not_refused(self):
        data = self.tmp / "d"
        self.write_config(data, profile="memory")
        for res in (self.worker(data, "--dry-run"), self.queue(data, "--dry-run"),
                    self.queue(data, "--print-schedule")):
            self.assertNotIn("memory profile", res.stderr)

    def test_orch_switch_does_not_matter(self):
        data = self.tmp / "d"
        self.write_config(data, profile="full")
        self.env["VAULT_ORCH"] = "off"
        for res in (self.worker(data), self.queue(data)):
            self.assertNotIn("memory profile", res.stderr)


if __name__ == "__main__":
    unittest.main()
