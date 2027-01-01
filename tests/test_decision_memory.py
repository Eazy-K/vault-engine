"""Local only. All examples and repository history are synthetic."""
import argparse
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date, timedelta, timezone
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import decision_memory as dm

ADR = """---
keywords: [ink]
---
# Printing
- **Date:** 2024-01-02
- **Status:** Accepted
## Decision
Choose blue ink.
## Rejected alternatives
Red ink.
## Rationale
Higher contrast.
## Goal
Legible prints.
## Scope
Posters.
## Exceptions
Proofs use black.
"""


class Decisions(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def test_adr_preserves_evidence_and_location(self):
        record, = dm.extract("decisions/print.md", ADR)
        self.assertEqual(record.evidence, "recorded")
        self.assertEqual(record.choice, ADR.splitlines()[record.line - 1])
        self.assertEqual(record.reason, "Higher contrast.")
        self.assertEqual(record.rejected, "Red ink.")
        self.assertEqual(record.goal, "Legible prints.")
        self.assertEqual(record.scope, "Posters.")
        self.assertEqual(record.exceptions, "Proofs use black.")
        self.assertEqual(dm.rank([record], "printing materials", "demo"), [record])

    def test_undated_or_not_current(self):
        for status in ("Proposed", "Not accepted", "Accepted, superseded", "Revoked"):
            self.assertFalse(list(dm.extract("decisions/x.md", ADR.replace("Accepted", status))))
        self.assertFalse(list(dm.extract("decisions/x.md", ADR.replace("2024-01-02", "unknown"))))

    def test_labels_without_colon_and_nested_choices(self):
        text = """# Örnek
- **Tarih** 2024-02-03
- **Durum** Kabul edildi.
## Kararlar
### 1. Renk
Mavi.
## Gerekçe
Kolay okunuyor.
"""
        r, = dm.extract("decisions/colors.md", text)
        self.assertEqual(r.choice, "1. Renk Mavi.")
        self.assertEqual(r.reason, "Kolay okunuyor.")

    def test_turkish_journal(self):
        text = """# Journal
- 2024-01-01 Kullanıcı kalemi "çok kalın" diye reddetti.
- 2024-01-02 Mavi seçildi, kağıdı değiştirmeye karar verdik.
- 2024-01-03 Kullanıcı kararı bekliyor.
- 2024-01-04 Açık karar: boya
- 2024-02-31 User chose blue.
- User chose green.
~~~
2024-01-05 User chose blue.
~~~
"""
        a, b = dm.extract("projects/test/log.md", text)
        self.assertEqual((a.date, a.line, a.evidence), ("2024-01-01", 2, "reported_user"))
        self.assertIn("çok kalın", a.reason)
        self.assertIn("reddetti", a.rejected)
        self.assertEqual(b.evidence, "inferred")
        self.assertFalse(b.goal or b.reason or b.exceptions or b.rejected)

    def test_cutoff_includes_fields_and_excludes_evaluation_material(self):
        notes = {"projects/a/measurements/trial.md": ADR, "decisions/a.md": ADR,
                 "notes/b.md": "2024-01-02 User chose blue. Reason: see 2024-01-03.",
                 "notes/c.md": "2024-01-03 User chose blue.", "config/x.md": ADR,
                 "notes/d.md": "---\nlayer: orchestration\n---\n2024-01-01 User chose blue."}
        records = list(dm.collect(notes, date(2024, 1, 3), memory_only=True))
        self.assertEqual([r.source for r in records], ["decisions/a.md"])

    def test_authorized_conversation_only_user_text(self):
        file = self.root / "chat.jsonl"
        rows = [
            {"role": "assistant", "date": "2024-01-02", "content": "I want red."},
            {"role": "user", "date": "2024-01-02", "content": "I prefer blue because it is clear."},
            {"role": "user", "content": "I prefer pink."},
            {"timestamp": "2024-01-03T00:00:00Z", "payload": {"role": "user", "content": [
                {"type": "input_text", "text": "Siyah seçtim."},
                {"type": "tool_result", "text": "I want red."}]}},
        ]
        file.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
        a, b = dm.conversation(file)
        self.assertEqual((a.line, a.evidence, a.reason), (2, "user", rows[1]["content"]))
        self.assertEqual((b.line, b.choice), (4, "Siyah seçtim."))

    def test_retrieval_deduplicates_and_scopes(self):
        records = [dm.Decision("2024-01-01", f"projects/{p}/log.md", 1, p, "inferred", text)
                   for p, text in (("a", "Öyküsünü seçti."), ("a", "Öyküsünü seçti."),
                                   ("b", "Öyküsünü seçti. Öyküler."))]
        self.assertEqual(len(dm.rank(records, "öyküsünü", "a")), 1)
        self.assertFalse(dm.rank(records, "unrelated", "a"))

    def test_scoped_loading_skips_other_project_files(self):
        for name in ("projects/b/log.md", "projects/beta/log.md", "decisions/print.md"):
            path = self.root / name
            path.parent.mkdir(parents=True)
            path.write_text(ADR, encoding="utf-8")
        with patch.object(Path, "read_text", autospec=True, return_value=ADR) as read:
            notes = dm.current_notes(self.root, project="b")
        self.assertEqual(set(notes), {"projects/b/log.md", "decisions/print.md"})
        self.assertEqual(read.call_count, 2)
        self.assertEqual(len(dm.current_notes(self.root)), 3)

    def test_linked_note_cannot_cross_project_scope(self):
        b = self.root / "projects" / "b"
        c = self.root / "projects" / "c"
        b.mkdir(parents=True)
        c.mkdir()
        target = c / "poster.md"
        target.write_text(ADR.replace("keywords:", "type: adr\nkeywords:"), encoding="utf-8")
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(c), str(b / "shared"))
            alias = b / "shared" / target.name
        else:
            alias = b / target.name
            alias.symlink_to(target)
        self.assertEqual(alias.resolve(), target)
        with self.subTest(reader="shadow"):
            with patch.object(Path, "read_text", autospec=True, return_value=ADR) as read:
                self.assertEqual(dm.current_notes(self.root, project="b"), {})
                read.assert_not_called()
        with self.subTest(reader="decisions"):
            parser = argparse.ArgumentParser()
            dm.register(parser.add_subparsers())
            out = io.StringIO()
            with patch.object(dm.g, "default_paths", return_value=argparse.Namespace(data=self.root)), \
                    redirect_stdout(out):
                dm.run(parser.parse_args(["decisions", "printing", "--project", "b"]))
            self.assertEqual(json.loads(out.getvalue())["records"], [])
        self.assertIn("projects/c/poster.md", dm.current_notes(self.root, project="c"))

    def test_cli_no_history_or_writes(self):
        parser = argparse.ArgumentParser()
        dm.register(parser.add_subparsers())
        (self.root / "decisions").mkdir()
        f = self.root / "decisions" / "print.md"
        f.write_text(ADR, encoding="utf-8")
        before = list(self.root.rglob("*"))
        out = io.StringIO()
        with patch.object(dm.g, "default_paths", return_value=argparse.Namespace(data=self.root)), \
                redirect_stdout(out):
            dm.run(parser.parse_args(["decisions", "contrast"]))
            with self.assertRaises(SystemExit):
                dm.run(parser.parse_args(["decisions", "--before", "2024-01-03", "--conversation", str(f)]))
        self.assertEqual(json.loads(out.getvalue())["records"][0]["source"], "decisions/print.md")
        self.assertEqual(before, list(self.root.rglob("*")))

    @unittest.skipUnless(shutil.which("git"), "requires git")
    def test_midnight_and_backdated_edits(self):
        def git(*args, stamp="2024-01-02T20:59:59Z"):
            env = dict(os.environ, GIT_AUTHOR_DATE=stamp, GIT_COMMITTER_DATE=stamp,
                       GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
            return subprocess.check_output(["git", "-c", "user.name=Test", "-c",
                                            "user.email=test@example.org", *args],
                                           cwd=self.root, env=env).decode().strip()

        git("init", "-q")
        (self.root / "decisions").mkdir()
        file = self.root / "decisions" / "print.md"
        file.write_text(ADR, encoding="utf-8")
        git("add", ".")
        git("commit", "-qm", "first")
        old = git("rev-parse", "HEAD")
        file.write_text(ADR.replace("blue", "orange"), encoding="utf-8")
        git("commit", "-qam", "midnight", stamp="2024-01-02T21:00:00Z")
        file.write_text(ADR.replace("blue", "pink"), encoding="utf-8")
        tz = timezone(timedelta(hours=3))
        rev, notes = dm.snapshot(self.root, date(2024, 1, 3), tz)
        self.assertEqual(rev, old)
        self.assertEqual(next(dm.collect(notes)).choice, "Choose blue ink.")
        with self.assertRaises(ValueError):
            dm.snapshot(self.root, date(2024, 1, 2), tz)
