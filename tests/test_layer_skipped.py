"""Notes skipped because the orchestration layer is off (VAULT_ORCH=off or the memory
profile) exist on disk: they are not "missing". reinforce keeps learned edges to them,
lint stays quiet about them, show and reinforce say why they are not available.

Everything runs through the CLI in temp dirs; no real vault is touched."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
GRAPH = REPO_ROOT / "tools" / "graph.py"
ORCH = "standards/orchestration"
DETAILS = "standards/orchestration-details"
OWN = "notes/own-orch"  # data note marked layer: orchestration
GONE = "notes/never-existed"


class LayerSkippedBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.data = self.tmp / "data"
        (self.data / "notes").mkdir(parents=True)
        (self.data / "standards").mkdir()
        for name in ("a", "b", "linker", "target"):
            (self.data / "notes" / f"{name}.md").write_text(
                f"---\nkeywords: [{name}]\n---\n# {name}\nText.\n", encoding="utf-8")
        # only link goes to a skipped note
        (self.data / "notes" / "linker.md").write_text(
            "# linker\nSee [[standards/orchestration]].\n", encoding="utf-8")
        # a skipped data note is the only one linking to target
        (self.data / "notes" / "own-orch.md").write_text(
            "---\nlayer: orchestration\n---\n# own orch\nSee [[notes/target]].\n", encoding="utf-8")
        # the user's own copy of a default orchestration note (same id, no marker)
        (self.data / "standards" / "orchestration-details.md").write_text(
            "# My details\nText.\n", encoding="utf-8")
        self.learned = self.data / ".graph" / "learned"
        self.learned.mkdir(parents=True)
        self.edges = {f"notes/a|{ORCH}": 0.3, f"notes/b|{DETAILS}": 0.2,
                      f"notes/a|{OWN}": 0.15, f"notes/a|notes/b": 0.1}
        self.write_learned("me", self.edges)
        self.write_learned("other", {f"notes/b|{ORCH}": 0.25})

    def write_learned(self, machine, edges):
        (self.learned / f"{machine}.json").write_text(
            json.dumps(edges, indent=2) + "\n", encoding="utf-8", newline="\n")

    def set_profile(self, profile):
        (self.data / "vault.config.json").write_text(
            json.dumps({"profile": profile}), encoding="utf-8")

    def run_graph(self, *args, off=False):
        env = {k: v for k, v in os.environ.items()
               if k not in ("VAULT_DATA", "VAULT_HOME", "VAULT_ORCH")}
        env.update(VAULT_DATA=str(self.data), VAULT_MACHINE="me",
                   VAULT_FEEDBACK="off", PYTHONIOENCODING="utf-8")
        if off:
            env["VAULT_ORCH"] = "off"
        return subprocess.run([sys.executable, str(GRAPH), *args], capture_output=True,
                              text=True, encoding="utf-8", env=env, cwd=str(self.tmp))

    def own_bytes(self):
        return (self.learned / "me.json").read_bytes()

    def own_edges(self):
        return json.loads((self.learned / "me.json").read_text(encoding="utf-8"))

    def modes(self):
        """(label, kwargs) for the two triggers and the control."""
        return [("env", True, None), ("memory", False, "memory"), ("control", False, None)]


class TestReinforceKeepsEdges(LayerSkippedBase):
    SKIPPED = (f"notes/a|{ORCH}", f"notes/b|{DETAILS}", f"notes/a|{OWN}")

    def test_edges_to_skipped_notes_survive_in_both_modes(self):
        for label, off, profile in self.modes():
            with self.subTest(label):
                self.write_learned("me", self.edges)
                if profile:
                    self.set_profile(profile)
                r = self.run_graph("reinforce", "--task", "t1", "notes/a", "notes/b",
                                   "--outcome", "ok", off=off)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertNotIn("pruned", r.stdout)
                after = self.own_edges()
                for key in self.SKIPPED:
                    self.assertEqual(after[key], self.edges[key], key)
                self.assertGreater(after["notes/a|notes/b"], 0.1)  # other edges change as usual
                (self.data / "vault.config.json").unlink(missing_ok=True)

    def test_skipped_part_of_the_file_is_byte_preserved(self):
        self.set_profile("memory")
        before = self.own_bytes().decode("utf-8").splitlines()
        self.run_graph("reinforce", "--task", "t1", "notes/a", "notes/b")
        after = self.own_bytes().decode("utf-8").splitlines()
        for key in self.SKIPPED:
            line = [ln.rstrip(",") for ln in before if f'"{key}"' in ln]  # comma depends on position
            self.assertEqual(line, [ln.rstrip(",") for ln in after if f'"{key}"' in ln])

    def test_truly_missing_endpoint_is_still_pruned(self):
        for label, off, profile in self.modes():
            with self.subTest(label):
                self.write_learned("me", {**self.edges, f"notes/a|{GONE}": 0.4})
                if profile:
                    self.set_profile(profile)
                r = self.run_graph("reinforce", "--task", "t1", "notes/a", "notes/b", off=off)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn("pruned 1 learned edges", r.stdout)
                after = self.own_edges()
                self.assertNotIn(f"notes/a|{GONE}", after)
                self.assertIn(f"notes/a|{ORCH}", after)
                (self.data / "vault.config.json").unlink(missing_ok=True)

    def test_decay_leaves_skipped_edges_alone(self):
        r = self.run_graph("decay", "--rate", "0.9", off=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        after = self.own_edges()
        for key in self.SKIPPED:
            self.assertEqual(after[key], self.edges[key], key)
        self.assertLess(after["notes/a|notes/b"], 0.1)

    def test_other_computers_file_is_untouched(self):
        before = (self.learned / "other.json").read_bytes()
        self.run_graph("reinforce", "--task", "t1", "notes/a", "notes/b", off=True)
        self.assertEqual((self.learned / "other.json").read_bytes(), before)


class TestReinforceNamesSkippedNote(LayerSkippedBase):
    def usage(self):
        log = self.data / ".graph" / "usage.log"
        if not log.exists():
            return []
        return [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines() if x.strip()]

    def test_skipped_note_does_not_fail_and_task_closes(self):
        for label, off, profile in self.modes()[:2]:
            with self.subTest(label):
                if profile:
                    self.set_profile(profile)
                task = f"task-{label}"
                r = self.run_graph("reinforce", "--task", task, ORCH, "notes/a", "notes/b",
                                   "--outcome", "ok", off=off)
                self.assertEqual(r.returncode, 0, r.stderr)
                lines = [ln for ln in r.stdout.splitlines() if "orchestration layer" in ln]
                self.assertEqual(len(lines), 1, r.stdout)
                self.assertIn("off in this session", lines[0])
                self.assertIn("not counted", lines[0])
                events = [e for e in self.usage()
                          if e.get("event") == "reinforce" and e.get("task") == task]
                self.assertEqual(len(events), 1)
                self.assertEqual(events[0]["notes"], ["notes/a", "notes/b"])
                self.assertEqual(events[0].get("outcome"), "ok")
                (self.data / "vault.config.json").unlink(missing_ok=True)

    def test_only_the_skipped_note_still_closes_the_task(self):
        r = self.run_graph("reinforce", "--task", "solo", ORCH, off=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(any(e.get("task") == "solo" for e in self.usage()))

    def test_unknown_note_is_still_rejected(self):
        r = self.run_graph("reinforce", "--task", "t", GONE, off=True)
        self.assertEqual(r.returncode, 1)
        self.assertIn("missing", r.stderr)

    def test_with_the_layer_on_the_note_counts(self):
        r = self.run_graph("reinforce", "--task", "t", ORCH, "notes/a")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("orchestration layer", r.stdout)
        self.assertIn(f"{ORCH}", r.stdout)


class TestLint(LayerSkippedBase):
    @staticmethod
    def kinds(out, word):
        return sorted(ln for ln in out.splitlines() if word in ln)

    def test_no_learned_edge_or_orphan_warnings_for_skipped_notes(self):
        on = self.run_graph("lint")
        self.assertEqual(on.returncode, 0, on.stdout)
        for label, off, profile in self.modes()[:2]:
            with self.subTest(label):
                if profile:
                    self.set_profile(profile)
                r = self.run_graph("lint", off=off)
                self.assertEqual(r.returncode, 0, r.stdout)
                self.assertEqual(self.kinds(r.stdout, "learned edge"), [])
                self.assertEqual(self.kinds(r.stdout, "orphan"),
                                 self.kinds(on.stdout, "orphan"))
                self.assertNotIn("notes/linker: orphan", r.stdout)
                self.assertNotIn("notes/target: orphan", r.stdout)
                (self.data / "vault.config.json").unlink(missing_ok=True)

    def test_warning_count_with_the_layer_on_is_unchanged_and_missing_still_warns(self):
        on = self.run_graph("lint")
        self.assertEqual(self.kinds(on.stdout, "learned edge"), [])
        self.write_learned("other", {f"notes/b|{ORCH}": 0.25, f"notes/b|{GONE}": 0.1})
        for off in (False, True):
            r = self.run_graph("lint", off=off)
            self.assertEqual(len(self.kinds(r.stdout, "learned edge")), 1, r.stdout)
            self.assertIn(GONE, r.stdout)

    def test_a_real_orphan_is_still_reported(self):
        (self.data / "notes" / "lonely.md").write_text("# lonely\nNothing.\n", encoding="utf-8")
        r = self.run_graph("lint", off=True)
        self.assertIn("notes/lonely: orphan", r.stdout)


class TestShowSkipped(LayerSkippedBase):
    def test_message_names_the_cause(self):
        for label, off, profile, cause in (("env", True, None, "VAULT_ORCH"),
                                           ("memory", False, "memory", "memory profile")):
            with self.subTest(label):
                if profile:
                    self.set_profile(profile)
                for args in (("show", "--body", ORCH), ("show", ORCH)):
                    r = self.run_graph(*args, off=off)
                    self.assertNotEqual(r.returncode, 0)
                    self.assertIn("exists", r.stderr)
                    self.assertIn("skipped", r.stderr)
                    self.assertIn("orchestration layer is off", r.stderr)
                    self.assertIn(cause, r.stderr)
                    self.assertNotIn("missing", r.stderr)
                (self.data / "vault.config.json").unlink(missing_ok=True)

    def test_unknown_note_still_says_missing(self):
        r = self.run_graph("show", GONE, off=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("missing", r.stderr)

    def test_query_seed_of_a_skipped_note(self):
        r = self.run_graph("query", "x", "--seed", ORCH, off=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn("missing", r.stderr)
        self.assertIn("skipped", r.stderr)


if __name__ == "__main__":
    unittest.main()
