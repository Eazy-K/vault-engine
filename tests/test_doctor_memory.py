"""doctor's agent-memory counter: records, folders, records with no vault-note link."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import onboarding  # noqa: E402

NOTES = {"standards/vault-notes", "projects/demo/overview"}


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class TestAgentMemoryCounts(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.claude = Path(self._tmp.name)
        self.memory = self.claude / "projects" / "proj-a" / "memory"

    def test_linked_record_by_name_and_id(self):
        _write(self.memory / "a.md", "Rule moved, see [[Vault-Notes]].")
        _write(self.memory / "b.md", "See [[projects/demo/overview|the overview]].")
        self.assertEqual(onboarding.agent_memory_counts(self.claude, NOTES), (2, 1, 0))

    def test_unlinked_record(self):
        _write(self.memory / "a.md", "Standalone lesson, links [[no-such-note]] only.")
        _write(self.memory / "b.md", "No link at all.")
        self.assertEqual(onboarding.agent_memory_counts(self.claude, NOTES), (2, 1, 2))

    def test_memory_index_is_ignored(self):
        _write(self.memory / "MEMORY.md", "- [a](a.md)")
        _write(self.memory / "a.md", "[[overview]]")
        self.assertEqual(onboarding.agent_memory_counts(self.claude, NOTES), (1, 1, 0))

    def test_empty_and_missing_dirs(self):
        self.assertEqual(onboarding.agent_memory_counts(self.claude, NOTES), (0, 0, 0))
        self.memory.mkdir(parents=True)
        self.assertEqual(onboarding.agent_memory_counts(self.claude, NOTES), (0, 1, 0))

    def test_undecodable_record_is_counted_not_fatal(self):
        self.memory.mkdir(parents=True)
        (self.memory / "a.md").write_bytes(b"\xff\xfe broken [[vault-notes]]")
        self.assertEqual(onboarding.agent_memory_counts(self.claude, NOTES), (1, 1, 0))


class TestDoctorLine(unittest.TestCase):
    def test_line_never_changes_exit_code(self):
        import io
        from contextlib import redirect_stdout
        with tempfile.TemporaryDirectory() as tmp:
            _write(Path(tmp) / "projects" / "p" / "memory" / "a.md", "unlinked")
            old = os.environ.get("CLAUDE_CONFIG_DIR")
            os.environ["CLAUDE_CONFIG_DIR"] = tmp
            self.addCleanup(lambda: os.environ.pop("CLAUDE_CONFIG_DIR", None) if old is None
                            else os.environ.__setitem__("CLAUDE_CONFIG_DIR", old))
            out = io.StringIO()
            with redirect_stdout(out), self.assertRaises(SystemExit):
                onboarding.cmd_doctor(onboarding.argparse.Namespace(data=None, live=False))
        lines = [ln for ln in out.getvalue().splitlines() if "agent memory" in ln]
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("INFO"))


if __name__ == "__main__":
    unittest.main()
