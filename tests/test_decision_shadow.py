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
CHECKED = dict(CASE, presentation=["green", "blue ink"])
FOUR = dict(CASE, options=CASE["options"] + [["orange", "warmth"], ["silver", "shine"]],
            presentation=["green", "blue ink", "orange", "silver"])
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
        shadow.g.log_usage(self.paths, {"event": "context", "task": "abc123", "project": "studio",
                                        "project_source": "flag"})

    def call(self, *args):
        return shadow.execute(self.paths, *args)

    def add(self, key="abc123-1", case=CHECKED):
        return self.call("predict", key, case)

    def test_automatic_project_cannot_supply_comparison_evidence(self):
        shadow.g.log_usage(self.paths, {"event": "context", "task": "aaa111",
                                        "project": "a", "project_source": "root"})
        with patch.object(shadow.dm, "current_notes", side_effect=AssertionError("unscoped read")):
            self.add("aaa111-1", CASE)
        self.call("resolve", "aaa111-1", {"choice": 1})
        self.assertEqual(self.call("status")["results"]["n"], 0)
        for i, (source, project) in enumerate([("root", "a"), ("map", "b"), ("none", None),
                                               (None, "b"), ("flag", ""), ("flag", "../b")]):
            task = f"aaa2{i:02d}"
            shadow.g.log_usage(self.paths, {"event": "context", "task": task,
                                            "project": project, "project_source": source})
            with self.subTest(source=source, project=project), self.assertRaisesRegex(ValueError, "--project"):
                self.add(task + "-1", FOUR)
        self.assertEqual(self.call("status")["pending"], 0)

    def test_three_recorded_options_without_presentation_do_not_score(self):
        self.add(case=dict(CASE, options=FOUR["options"][:3]))
        self.call("resolve", "abc123-1", {"choice": 3})
        report = self.call("status")
        self.assertEqual(report["results"]["n"], 0)
        self.assertEqual(report["validated"]["n"], 0)
        self.assertEqual(report["unverified"], 1)

    def test_fourth_choice_uses_the_order_sent_to_presentation(self):
        shadow.g.log_usage(self.paths, {"event": "context", "task": "bbb222",
                                        "project": "b", "project_source": "flag"})
        result = self.add("bbb222-1", FOUR)
        self.assertEqual(result["options"], FOUR["presentation"])
        self.call("resolve", "bbb222-1", {"choice": 4})
        with shadow.database(self.paths) as db:
            row = db.execute("SELECT question,choice FROM forecast JOIN outcome USING(id)").fetchone()
            self.assertEqual(json.loads(row["question"])["options"][row["choice"] - 1][0], "silver")
        self.assertEqual(self.call("status")["validated"]["n"], 1)

    def test_mismatch_never_seals_or_reorders_the_question(self):
        labels = FOUR["presentation"]
        for presentation in [labels[:-1], labels[::-1], labels[:3] + ["gray"], labels + ["extra"],
                             labels[:3] + ["orange"], labels[:3] + ["silver "], None, "silver", [1]]:
            with self.subTest(presentation=presentation), self.assertRaisesRegex(ValueError, "presentation"):
                self.add(case=dict(FOUR, presentation=presentation))
        with self.assertRaisesRegex(ValueError, "presentation"):
            self.add(case=dict(FOUR, options=FOUR["options"][:3]))
        with self.assertRaisesRegex(ValueError, "presentation"):
            self.add(case=dict(FOUR, options=FOUR["options"][:3] + [[" silver", "shine"]]))
        with self.assertRaisesRegex(ValueError, "distinct option"):
            self.add(case=dict(FOUR, options=FOUR["options"][:3] + [["Orange", "shine"]],
                               presentation=labels[:3] + ["Orange"]))
        self.assertEqual(self.call("status")["pending"], 0)

    def test_legacy_seals_and_scores_stay_separate(self):
        with shadow.database(self.paths, write=True) as db:
            prediction = json.dumps(shadow.predict(CASE))
            old = ("def456-1", "old", "", shadow.now(), json.dumps(CASE), prediction, prediction, "[]")
            db.execute("INSERT INTO forecast VALUES (?,?,?,?,?,?,?,?)", old)
        self.call("resolve", "def456-1", {"choice": 1})
        legacy = self.call("status")["results"]
        self.assertEqual(legacy["baseline"]["correct"], 1)
        self.add()
        self.call("resolve", "abc123-1", {"choice": 2})
        self.assertEqual(self.add("abc123-2", dict(CASE, goal="another poster")), {"sealed": "abc123-2"})
        self.call("resolve", "abc123-2", {"choice": 1})
        report = self.call("status")
        self.assertEqual(report["method"], "term-support-v1")
        self.assertEqual(report["results"], legacy)
        self.assertEqual((report["validated"]["n"], report["unverified"], report["resolved"]), (1, 1, 3))
        with shadow.database(self.paths) as db:
            self.assertEqual(tuple(db.execute("SELECT * FROM forecast WHERE id='def456-1'").fetchone()), old)

    def test_unverified_counts_toward_stop_but_neither_checkpoint(self):
        with shadow.database(self.paths, write=True) as db:
            prediction = json.dumps(shadow.predict(CASE))
            for i in range(1, 31):
                key = f"def456-{i}"
                db.execute("INSERT INTO forecast VALUES (?,?,?,?,?,?,?,?)",
                           (key, key, "", shadow.now(), json.dumps(CASE), prediction, prediction, "[]"))
                db.execute("INSERT INTO outcome VALUES (?,?,?,?,?)", (key, shadow.now(), 1, None, None))
        before = self.call("status")
        self.add()
        self.call("resolve", "abc123-1", {"choice": 2})
        for i in range(2, 21):
            self.add(f"abc123-{i}", dict(CASE, goal=f"poster {i}"))
            self.call("resolve", f"abc123-{i}", {"choice": 1})
        after = self.call("status")
        self.assertFalse(after["active"])
        self.assertEqual((after["resolved"], after["unverified"], after["validated"]["n"]), (50, 19, 1))
        self.assertEqual(after["results"], before["results"])
        self.assertEqual(after["first_30"], before["first_30"])
        self.assertNotIn("validated_first_30", after)

    def test_cli_explicit_project_overrides_working_folder(self):
        (self.root / "decisions" / "poster.md").unlink()
        for project in ("a", "b", "c"):
            folder = self.root / "projects" / project
            folder.mkdir(parents=True)
            content = ADR if project == "b" else ADR.replace("blue ink", "orange")
            (folder / "poster.md").write_text("---\ntype: adr\n---\n" + content, encoding="utf-8")
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        cwd = Path(work.name).resolve() / "a"
        cwd.mkdir()
        (self.root / ".graph" / "machine.json").write_text(
            json.dumps({"project_roots": [str(cwd.parent)]}), encoding="utf-8")
        self.assertEqual(shadow.g.resolve_project(cwd, self.paths), ("a", [], "root"))
        env = dict(os.environ, VAULT_DATA=str(self.root), PYTHONUTF8="1", HOME=str(self.root),
                   USERPROFILE=str(self.root), CODEX_HOME=str(self.root / ".codex"))
        text = subprocess.check_output([sys.executable, str(TOOLS / "graph.py"), "context", "poster",
                                        "--project", "b", "--no-semantic"], cwd=cwd, env=env, encoding="utf-8")
        task = re.search(r"reinforce --task ([0-9a-f]{6}) -->\s*$", text)[1]
        self.assertIn("context --project", text)
        self.assertIn('"presentation"', text)
        self.add(task + "-1", FOUR)
        with shadow.database(self.paths) as db:
            row = db.execute("SELECT * FROM forecast").fetchone()
            self.assertEqual([r[0] for r in json.loads(row["sources"])], ["projects/b/poster.md"])
            self.assertEqual([json.loads(row[arm])["choice"] for arm in ("baseline", "memory")], [1, 2])

    def test_sealed_pair_and_independent_reason_scoring(self):
        with patch("socket.socket", side_effect=AssertionError("unexpected network")):
            self.assertEqual(self.add(), {"sealed": "abc123-1", "options": CHECKED["presentation"]})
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
            after = self.call("status")["validated"]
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
            self.add("abc123-2", dict(CASE, options=CASE["options"][::-1],
                                      presentation=CHECKED["presentation"][::-1]))
        shadow.g.log_usage(self.paths, {"event": "reinforce", "task": "abc123"})
        with self.assertRaises(ValueError):
            self.add("abc123-3", dict(CASE, goal="new poster"))
        self.call("resolve", "abc123-1", {"choice": 1})
        with self.assertRaises(ValueError):
            self.call("resolve", "abc123-1", {"choice": 2})
        self.assertEqual(self.call("status")["validated"]["with_reason"], 0)

    def test_missing_and_different_reasons_and_other(self):
        self.add()
        self.call("resolve", "abc123-1", {"choice": 0})
        self.add("abc123-2", dict(CHECKED, goal="poster speed again"))
        self.call("resolve", "abc123-2", {"choice": 2, "reason": "price", "matches": []})
        r = self.call("status")["validated"]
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
        self.assertEqual(self.add()["sealed"], "abc123-1")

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
            self.add(key, dict(CHECKED, goal="poster speed " + str(i)))
            r = self.call("resolve", key, {"choice": 1 if i <= 30 else 2})
            if i in (30, 50):
                self.assertEqual(r["checkpoint"], i)
        final = self.call("status")
        self.assertEqual(final["validated_first_30"]["baseline"]["correct"], 30)
        self.assertEqual(final["validated"]["memory"]["correct"], 20)
        self.assertFalse(self.call("start")["active"])
        self.assertFalse(shadow.context_hint(self.paths, "def456", "graph"))
        with self.assertRaises(ValueError):
            self.add("abc123-51")

    def test_cli_rejects_duplicate_fields_before_writing(self):
        env = dict(os.environ, VAULT_DATA=str(self.root), PYTHONUTF8="1", USERPROFILE=str(self.root),
                   HOME=str(self.root), CODEX_HOME=str(self.root / ".codex"))

        def reject(action, key, raw):
            result = subprocess.run([sys.executable, str(TOOLS / "graph.py"), "shadow", action, key],
                                    cwd=self.root, env=env, capture_output=True, encoding="utf-8", input=raw)
            self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assertIn("duplicate JSON field", result.stderr)
            self.assertNotIn("green", result.stderr)

        with self.subTest(action="predict"):
            raw = '{"presentation":["blue ink","green","orange"],' + json.dumps(CHECKED)[1:]
            reject("predict", "abc123-1", raw)
            self.assertEqual(self.call("status")["pending"], 0)
        with self.subTest(action="resolve"):
            self.add("abc123-2", dict(CHECKED, goal="another poster"))
            reject("resolve", "abc123-2", r'{"choice":2,"choi\u0063e":1}')
            self.assertEqual(self.call("status")["resolved"], 0)
            self.assertEqual(self.call("status")["pending"], 1)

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
