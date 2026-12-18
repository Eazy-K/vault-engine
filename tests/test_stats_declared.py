"""stats: where the notes declared by `reinforce` came from."""
from __future__ import annotations

import importlib.util
import json
import sys
import unittest
from argparse import Namespace
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS_DIR))
import _isolation  # noqa: E402,F401
REPO_ROOT = TESTS_DIR.parent
sys.path.insert(0, str(REPO_ROOT / "tools"))
_spec = importlib.util.spec_from_file_location("graph", REPO_ROOT / "tools" / "graph.py")
graph = importlib.util.module_from_spec(_spec)
sys.modules["graph"] = graph
_spec.loader.exec_module(graph)


def ctx(task, notes=(), core=(), omitted=(), ts="2026-05-02T10:00:00"):
    return {"event": "context", "task": task, "notes": list(notes), "core": list(core),
            "omitted": list(omitted), "ts": ts}


def rein(task, notes, ts="2026-05-02T11:00:00"):
    return {"event": "reinforce", "task": task, "notes": list(notes), "ts": ts}


def show(task, note):
    return {"event": "show", "note": note, "task": task, "from_omitted": True}


class TestDeclaredBreakdown(unittest.TestCase):
    def test_each_bucket(self):
        events = [ctx("a", notes=["l"], core=["c"], omitted=["o1", "o2"]),
                  show("a", "o1"), rein("a", ["c", "l", "o1", "o2", "x"])]
        b = graph.declared_breakdown(events)
        self.assertEqual((b["core"], b["loaded"], b["opened"], b["no_open_record"],
                          b["not_a_candidate"], b["total"], b["unjoined"]), (1, 1, 1, 1, 1, 5, 0))
        self.assertEqual(b["percent"]["core"], 20.0)

    def test_priority_order(self):
        events = [ctx("a", notes=["n"], core=["n"], omitted=["n"]), show("a", "n"),
                  rein("a", ["n"])]
        b = graph.declared_breakdown(events)
        self.assertEqual((b["core"], b["loaded"], b["opened"]), (1, 0, 0))
        events = [ctx("a", notes=["n"], omitted=["n"]), show("a", "n"), rein("a", ["n"])]
        self.assertEqual(graph.declared_breakdown(events)["loaded"], 1)

    def test_show_must_be_between_and_same_task(self):
        events = [show("a", "o"), ctx("a", omitted=["o"]), show("b", "o"),
                  rein("a", ["o"]), show("a", "o")]
        self.assertEqual(graph.declared_breakdown(events)["no_open_record"], 1)

    def test_unjoined_left_out_of_percentages(self):
        events = [ctx("a", core=["c"]), rein("a", ["c"]), rein("zz", ["q", "r"]),
                  rein(None, ["s"])]
        b = graph.declared_breakdown(events)
        self.assertEqual((b["total"], b["unjoined"]), (1, 3))
        self.assertEqual(b["percent"]["core"], 100.0)

    def test_window_filter(self):
        events = [ctx("a", core=["c"]), rein("a", ["c"], ts="2026-05-02T11:00:00"),
                  ctx("b", core=["d"]), rein("b", ["d"], ts="2026-06-02T11:00:00")]
        self.assertEqual(graph.declared_breakdown(events, since="2026-06-01")["total"], 1)
        self.assertEqual(graph.declared_breakdown(events, until="2026-05-31")["total"], 1)
        self.assertEqual(graph.declared_breakdown(events)["total"], 2)

    def test_empty(self):
        b = graph.declared_breakdown([])
        self.assertEqual((b["total"], b["unjoined"]), (0, 0))
        self.assertEqual(graph.format_declared_breakdown(b), "")
        none = graph.declared_breakdown([ctx("a"), rein("a", [])])
        self.assertEqual(graph.format_declared_breakdown(none), "")

    def test_output(self):
        events = [ctx("a", core=["c"], omitted=["o"]), rein("a", ["c", "o"]), rein("z", ["q"])]
        out = StringIO()
        with mock.patch.object(graph, "read_usage", return_value=events), \
             mock.patch.object(graph, "default_paths", return_value=None), \
             redirect_stdout(out):
            graph.cmd_stats(Namespace(no_transcripts=True))
        self.assertIn("declared notes:      2 = core 1 (50%), loaded 0 (0%), opened 0 (0%), "
                      "no open record 1 (50%), not a candidate 0 (0%); unjoined 1", out.getvalue())
        out = StringIO()
        with mock.patch.object(graph, "read_usage", return_value=events), \
             mock.patch.object(graph, "default_paths", return_value=None), \
             redirect_stdout(out):
            graph.cmd_stats(Namespace(no_transcripts=True, json=True))
        self.assertEqual(json.loads(out.getvalue())["declared_notes"]["unjoined"], 1)


if __name__ == "__main__":
    unittest.main()
