"""Synthetic prospective cases only. Never open the real study or chat folders."""
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
import decision_shadow as shadow

CASE = {"goal": "poster speed", "options": [["green", "speed"], ["blue ink", "higher contrast"]]}
ADR = """# Poster
Date: 2023-02-01
Status: Accepted
## Decision
Use blue ink.
## Rationale
Higher contrast for poster printing.
## Rejected alternatives
Green.
"""


class Shadow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.paths = shadow.g.Paths(TOOLS.parent, self.root)
        (self.root / "decisions").mkdir()
        (self.root / "decisions" / "poster.md").write_text(ADR, encoding="utf-8")
        self.start = self.call("start")
        shadow.g.log_usage(self.paths, {"event": "context", "task": "abc123", "project": "studio"})

    def call(self, *args):
        return shadow.execute(self.paths, *args)

    def add(self, key="abc123-1", case=CASE):
        return self.call("predict", key, case)

    def test_sealed_pair_and_independent_reason_scoring(self):
        with patch("socket.socket", side_effect=AssertionError("unexpected network")):
            self.assertEqual(self.add(), {"sealed": "abc123-1"})
            before = self.call("status")
            self.assertEqual((before["pending"], before["resolved"]), (1, 0))
            self.assertNotIn("contrast", json.dumps(before))
            with shadow.database(self.paths) as db:
                row = db.execute("SELECT * FROM forecast").fetchone()
                a, b = [json.loads(row[arm]) for arm in ("baseline", "memory")]
                self.assertEqual((a["choice"], b["choice"]), (1, 2))
                self.assertEqual(b["reason"], "higher contrast")
                self.assertIn("confidence", b)
                self.assertIn("poster.md", row["sources"])
            self.call("resolve", "abc123-1", {"choice": 2, "reason": "better contrast", "matches": [2]})
            after = self.call("status")["results"]
            self.assertEqual(after["memory_only_correct"], 1)
            self.assertEqual(after["memory"]["both"], 1)
            self.assertEqual(after["baseline"]["reason"], 0)
            with shadow.database(self.paths) as db:
                self.assertEqual(dict(row), dict(db.execute("SELECT * FROM forecast").fetchone()))
                self.assertGreater(db.execute("SELECT recorded FROM outcome").fetchone()[0], row["created"])
            self.assertNotIn("contrast", self.paths.usage_log.read_text(encoding="utf-8"))

    def test_no_backfill_no_revisions_no_duplicate_even_if_reordered(self):
        with self.assertRaises(ValueError):
            self.call("resolve", "abc123-1", {"choice": 1})
        with self.assertRaises(ValueError):
            self.add("bad123-1")
        self.add()
        with self.assertRaises(ValueError):
            self.add(case=dict(CASE, goal="changed"))
        with self.assertRaises(ValueError):
            self.add("abc123-2", dict(CASE, options=CASE["options"][::-1]))
        shadow.g.log_usage(self.paths, {"event": "reinforce", "task": "abc123"})
        with self.assertRaises(ValueError):
            self.add("abc123-3", dict(CASE, goal="new poster"))
        self.call("resolve", "abc123-1", {"choice": 1})
        with self.assertRaises(ValueError):
            self.call("resolve", "abc123-1", {"choice": 2})
        self.assertEqual(self.call("status")["results"]["with_reason"], 0)

    def test_missing_and_different_reasons_and_other(self):
        self.add()
        self.call("resolve", "abc123-1", {"choice": 0})
        self.add("abc123-2", dict(CASE, goal="poster speed again"))
        self.call("resolve", "abc123-2", {"choice": 2, "reason": "price", "matches": []})
        r = self.call("status")["results"]
        self.assertEqual((r["n"], r["other"], r["with_reason"]), (2, 1, 1))
        self.assertEqual((r["memory"]["correct"], r["memory"]["both"]), (1, 0))

    def test_inputs_are_guarded_and_do_not_leak(self):
        for case in [dict(CASE, goal=""), dict(CASE, options=CASE["options"][:1]),
                     dict(CASE, answer=1), dict(CASE, goal="user" + "@test.invalid"),
                     dict(CASE, goal=shadow.g.GUARD_IGNORE), dict(CASE, goal="line\nbreak")]:
            with self.assertRaises(ValueError):
                self.add(case=case)
        self.add()
        for data in [{"choice": True}, {"choice": -1}, {"choice": 3}, {"choice": 1, "reason": "price"},
                     {"choice": 1, "reason": "price", "matches": [0]}, {"choice": 1, "matches": []}]:
            with self.assertRaises(ValueError):
                self.call("resolve", "abc123-1", data)
        self.assertEqual(self.call("status")["resolved"], 0)

    def test_pause_resume_keeps_first_record_and_session_isolation(self):
        def hint():
            return shadow.context_hint(self.paths, "def456", "graph")
        with patch.object(shadow.g, "detect_agent", return_value=("codex", "one")):
            self.add()
            self.assertIn("abc123-1", hint())
            self.assertNotIn("contrast", hint())
        with patch.object(shadow.g, "detect_agent", return_value=("codex", "two")):
            self.assertNotIn("abc123-1", hint())
        self.call("pause")
        self.assertFalse(hint())
        with self.assertRaises(ValueError):
            self.call("resolve", "abc123-1", {"choice": 1})
        self.assertEqual(self.call("start")["started"], self.start["started"])
        self.assertEqual(self.call("status")["pending"], 1)

    def test_exclusion_must_be_in_place(self):
        folder = shadow.location(self.paths).parent
        (folder / ".gitignore").write_text("*.txt", encoding="ascii")
        with self.assertRaises(ValueError):
            self.add()
        self.assertIn("unavailable", shadow.context_hint(self.paths, "def456", "graph"))

    def test_foreign_database_never_breaks_context(self):
        path = shadow.location(self.paths)
        path.unlink()
        db = sqlite3.connect(path)
        db.execute("CREATE TABLE study (other TEXT)")
        db.execute("INSERT INTO study VALUES ('x')")
        db.commit()
        db.close()
        self.assertIn("unavailable", shadow.context_hint(self.paths, "abc123", "graph"))

    def test_non_utf8_note_does_not_stop_a_forecast(self):
        (self.root / "decisions" / "old.md").write_bytes(b"# Eski not \xfe\xdd\n")
        self.assertEqual(self.add(), {"sealed": "abc123-1"})

    def test_future_evidence_and_ties(self):
        (self.root / "decisions" / "poster.md").write_text(ADR.replace("2023", "2999"), encoding="utf-8")
        self.add()
        with shadow.database(self.paths) as db:
            row = db.execute("SELECT * FROM forecast").fetchone()
            self.assertEqual(row["memory"], row["baseline"])
            self.assertEqual(row["sources"], "[]")
        tied = dict(CASE, goal="neutral")
        first = shadow.predict(tied)
        second = shadow.predict(dict(tied, options=tied["options"][::-1]))
        self.assertEqual(first["confidence"], "tie")
        self.assertEqual(first["reason"], second["reason"])

    def test_first_30_frozen_stop_after_50_no_reset(self):
        for i in range(1, 51):
            key = "abc123-" + str(i)
            self.add(key, dict(CASE, goal="poster speed " + str(i)))
            r = self.call("resolve", key, {"choice": 1 if i <= 30 else 2})
            if i in (30, 50):
                self.assertEqual(r["checkpoint"], i)
        final = self.call("status")
        self.assertEqual(final["first_30"]["baseline"]["correct"], 30)
        self.assertEqual(final["results"]["memory"]["correct"], 20)
        self.assertFalse(self.call("start")["active"])
        self.assertFalse(shadow.context_hint(self.paths, "def456", "graph"))
        with self.assertRaises(ValueError):
            self.add("abc123-51")

    def test_real_cli_context_and_utf8_stdin(self):
        env = dict(os.environ, VAULT_DATA=str(self.root), PYTHONUTF8="1", CODEX_THREAD_ID="demo",
                   USERPROFILE=str(self.root), HOME=str(self.root), CODEX_HOME=str(self.root / ".codex"))
        def run(*args, data=None):
            process = subprocess.run([sys.executable, str(TOOLS / "graph.py"), *args],
                                     cwd=self.root, env=env, capture_output=True, encoding="utf-8",
                                     input=json.dumps(data, ensure_ascii=False) if data else None)
            self.assertEqual(process.returncode, 0, process.stderr)
            return process.stdout
        args = ["context", "poster", "--no-semantic", "--no-project", "--seed", "decisions/poster"]
        self.assertNotIn("shadow predict", run(*args, "--no-log"))
        text = run(*args)
        task = re.search(r"reinforce --task ([0-9a-f]{6}) -->\s*$", text)[1]
        key = task + "-1"
        self.assertIn("shadow predict " + key, text)
        self.assertEqual(json.loads(run("shadow", "predict", key, data=dict(CASE, goal="hızlı baskı"))),
                         {"sealed": key})
        self.assertEqual(json.loads(run("shadow", "resolve", key, data={"choice": 1})), {"recorded": key})
        self.assertEqual(json.loads(run("shadow", "status"))["resolved"], 1)
