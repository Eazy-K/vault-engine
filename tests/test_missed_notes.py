"""Tests for tools/missed_notes.py with a synthetic usage.log and transcripts.

Run with: python -I -m unittest discover -s tests
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS_DIR = str(Path(__file__).resolve().parent.parent / "tools")
sys.path.insert(0, TOOLS_DIR)

import missed_notes  # noqa: E402
import usage_metrics  # noqa: E402

CTX_CMD = 'python "$VAULT_ENGINE/tools/graph.py" context "task"'


def turn(msg_id, *tools):
    return json.dumps({"type": "assistant", "message": {"id": msg_id, "content": [
        {"type": "tool_use", "id": t, "name": n, "input": i} for t, n, i in tools]}})


def result(tool_id, text):
    return json.dumps({"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": tool_id, "content": text}]}})


def ctx(task, session, notes, core=(), omitted=(), scores=None):
    e = {"event": "context", "task": task, "session": session, "query": "SECRET QUERY",
         "notes": list(notes), "core": list(core), "omitted": list(omitted)}
    if scores is not None:
        e["scores"] = {n: [i, 0.9, None, 0.0] for i, n in enumerate(scores, 1)}
    return e


def reinforce(task, notes):
    return {"event": "reinforce", "task": task, "notes": list(notes), "outcome": "ok"}


class MissedNotesTest(unittest.TestCase):
    def test_reinforced_not_shown_categories_and_unjoinable(self):
        events = [
            ctx("aaaaaa", "s1", ["a/shown"], core=["a/core"], omitted=["a/cut"],
                scores=["a/shown", "a/core", "a/cut"]),
            ctx("bbbbbb", "s1", ["a/shown"], scores=["a/shown"]),      # has scores
            ctx("cccccc", "s1", ["a/shown"]),                           # old event: no scores
            reinforce("aaaaaa", ["a/shown", "a/core", "a/cut", "b/late"]),
            reinforce("bbbbbb", ["b/never"]),
            reinforce("cccccc", ["b/old"]),
            reinforce("zzzzzz", ["x/orphan"]),                          # no context event
            reinforce("", ["x/notask"]),                                # no task at all
        ]
        res = missed_notes.compute(events)
        s2 = res["signal_reinforced_not_shown"]
        self.assertEqual((s2["used"], s2["missed"]), (6, 4))  # cut, late, never, old
        # a/cut omitted, b/late absent from aaaaaa scores, b/never absent, b/old unknown
        self.assertEqual(res["categories"], {"omitted": 1, "not-retrieved": 2,
                                             "scored-unshown": 0, "unknown": 1})
        self.assertEqual(s2["unjoinable_reinforce_events"], 2)
        self.assertIsNone(res["signal_opened_not_shown"])
        self.assertEqual(res["union"]["missed"], 4)

    def test_several_reinforce_records_of_a_task_use_the_union_once(self):
        events = [ctx("aaaaaa", "s1", ["a/shown"], omitted=["a/cut"]),
                  reinforce("aaaaaa", ["a/shown", "a/cut"]),
                  reinforce("aaaaaa", ["a/shown"])]  # rerun with fewer notes
        s2 = missed_notes.compute(events)["signal_reinforced_not_shown"]
        self.assertEqual((s2["used"], s2["missed"]), (2, 1))

    def test_events_without_core_field_are_excluded(self):
        old = ctx("oooooo", "s1", ["a/shown"])
        del old["core"]
        events = [old, reinforce("oooooo", ["a/core", "a/shown"])]
        res = missed_notes.compute(events)
        s2 = res["signal_reinforced_not_shown"]
        self.assertEqual((s2["used"], s2["missed"]), (0, 0))
        self.assertEqual(res["excluded_no_core"],
                         {"context_events": 1, "reinforced_notes": 2, "opened_notes": 0})
        self.assertEqual(res["notes"], [])
        self.assertIn("1 context events without core field skipped, 2 reinforced / 0 opened",
                      missed_notes.format_missed(res))

    def test_opened_note_after_event_without_core_is_excluded(self):
        old = ctx("oooooo", "s1", [])
        del old["core"]
        seq = [{"session": "s1", "kind": "main",
                "sequence": [("context", "oooooo"), ("open", "a/core")]}]
        res = missed_notes.compute([old], seq)
        self.assertEqual(res["signal_opened_not_shown"]["used"], 0)
        self.assertEqual(res["excluded_no_core"]["opened_notes"], 1)

    def test_scored_unshown_category(self):
        e = ctx("aaaaaa", "s", ["n/a"], scores=["n/a", "n/b"])
        self.assertEqual(missed_notes.classify(e, "n/b"), "scored-unshown")

    def test_malformed_and_foreign_events_ignored(self):
        events = ["junk", None, {"event": "context"}, {"event": "reinforce", "task": "q",
                                                      "notes": "notalist"},
                  ctx("aaaaaa", "s", ["a/x"]), reinforce("aaaaaa", [1, "a/x"])]
        res = missed_notes.compute(events)
        self.assertEqual(res["signal_reinforced_not_shown"]["used"], 1)
        self.assertEqual(res["signal_reinforced_not_shown"]["missed"], 0)

    def test_signal1_from_transcripts_and_union_dedupe(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        vault, projects = tmp / "vault", tmp / "projects"
        events = [
            ctx("aaaaaa", "sess-1", ["a/shown"], omitted=["a/cut"], scores=["a/shown", "a/cut"]),
            ctx("bbbbbb", "sess-1", ["a/second"], scores=["a/second"]),
            reinforce("aaaaaa", ["a/cut", "a/shown"]),
        ]
        d = projects / "proj"
        d.mkdir(parents=True)
        read_path = str(vault / "p" / "readme.md")
        (d / "sess-1.jsonl").write_text("\n".join([
            turn("m0", ("t0", "Bash", {"command": "graph.py show --body before-ctx"})),
            turn("m1", ("t1", "Bash", {"command": CTX_CMD})),
            result("t1", "<!-- reinforce --task aaaaaa -->"),
            turn("m2", ("t2", "Bash", {"command": "graph.py show --body a/cut a/shown"})),
            # second context: no task id in output -> ordinal fallback (2nd event)
            turn("m3", ("t3", "Bash", {"command": CTX_CMD})),
            turn("m4", ("t4", "Read", {"file_path": read_path}),
                 ("t5", "Bash", {"command": "graph.py show --body a/second not/a-note"})),
            "not json at all",
        ]) + "\n", encoding="utf-8")
        # joined by nothing: unknown session, no task id in output
        (d / "sess-2.jsonl").write_text("\n".join([
            turn("n1", ("u1", "Bash", {"command": CTX_CMD})),
            turn("n2", ("u2", "Bash", {"command": "graph.py show --body a/x a/y"})),
        ]) + "\n", encoding="utf-8")
        coll = usage_metrics.collect(projects, vault, with_sequences=True)
        res = missed_notes.compute(events, coll["sequences"],
                                   known_ids={"a/cut", "a/shown", "a/second", "p/readme",
                                              "a/x", "a/y", "before-ctx"})
        s1 = res["signal_opened_not_shown"]
        # sess-1: a/cut (missed, first ctx), a/shown, then p/readme (missed, 2nd ctx),
        # a/second (shown); not/a-note ignored; sess-2 unjoinable (2 opens)
        self.assertEqual((s1["used"], s1["missed"]), (4, 2))
        self.assertEqual((s1["joined_sessions"], s1["unjoinable_sessions"],
                          s1["unjoinable_opens"]), (1, 1, 2))
        # a/cut is missed by both signals but is one (task, note) unit in the union
        self.assertEqual(res["union"]["used"], 4)   # {cut, shown} x aaaaaa + readme + second
        self.assertEqual(res["union"]["missed"], 2)  # a/cut and p/readme
        by_note = {r["note"]: r for r in res["notes"]}
        self.assertEqual(by_note["a/cut"]["omitted"], 1)
        self.assertEqual(by_note["p/readme"]["not-retrieved"], 1)
        self.assertEqual(missed_notes.project_of("projects/p/x"), "p")
        self.assertEqual(missed_notes.project_of("inbox/q/0001-x"), "q")
        self.assertEqual(missed_notes.project_of("standards/w"), "standards")
        self.assertEqual(missed_notes.project_of("loose"), "(root)")

    def test_output_has_counts_and_ids_only(self):
        events = [ctx("aaaaaa", "s", ["a/x"], omitted=["a/y"], scores=["a/x", "a/y"]),
                  reinforce("aaaaaa", ["a/y"])]
        res = missed_notes.compute(events)
        text = missed_notes.format_missed(res) + json.dumps(res)
        self.assertNotIn("SECRET QUERY", text)
        self.assertIn("reinforced-not-shown: 1/1 (100%)", text)
        self.assertIn("not measured (--no-transcripts)", text)
        self.assertIn("a/y", text)


if __name__ == "__main__":
    unittest.main()
