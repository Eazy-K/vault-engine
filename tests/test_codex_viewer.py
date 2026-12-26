"""Tests for the Codex blind viewer (`codex_worker.py viewer`): argv, version gate, output
checker and the no-retry flow. No live codex call: subprocess functions are mocked."""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
try:
    import tomllib
except ImportError:  # Python 3.10
    tomllib = None
import unittest
from argparse import Namespace
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_core import GRAPH_PATH, graph  # noqa: E402

sys.path.insert(0, str(GRAPH_PATH.parent))
import codex_worker  # noqa: E402
import viewer_input  # noqa: E402

codex_worker.g = graph

REPO_ROOT = Path(__file__).resolve().parent.parent
HEROIC = "an uplifting heroic story"
BLEAK = "a bleak tragedy about failure"
GOOD = ("1. What happened\nA dog runs.\n2. What I felt\nCalm.\n3. What I expected next\nA cut.\n"
        "4. Distraction\nNone.\n\nAudio: evaluated\n")


def setUpModule():
    """Never read the real ~/.codex: installed profiles there override the shipped ones."""
    home = tempfile.TemporaryDirectory()
    unittest.addModuleCleanup(home.cleanup)
    env = mock.patch.dict(os.environ, {"CODEX_HOME": home.name})
    env.start()
    unittest.addModuleCleanup(env.stop)


class ViewerBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        (self.tmp / "src").mkdir()
        self.clip = self.tmp / "src" / "a.mp4"
        self.clip.write_bytes(b"fake video")

    def args(self, **kw):
        base = dict(clip=self.clip, lang="tr", brief=None, out_root=self.tmp / "out", forbid=[],
                    profile="worker-viewer", timeout=30, codex="codex", dry_run=False)
        base.update(kw)
        return Namespace(**base)

    def run_flow(self, version="codex-cli 0.177.3", result=None, **kw):
        """Run the flow with mocked version + exec; returns (exit code, exec mock)."""
        def fake_exec(argv, timeout):
            out = Path(argv[argv.index("-o") + 1])
            if result is not None and result[0] == 0 and result[1] is not None:
                out.write_text(result[1], encoding="utf-8")
            return result[0], result[2] if len(result) > 2 else "", "boom", False
        result = result or (0, GOOD)
        with mock.patch.object(codex_worker, "codex_exe", return_value=["codex"]), \
             mock.patch.object(codex_worker, "codex_version_text", return_value=version), \
             mock.patch.object(codex_worker, "exec_viewer", side_effect=fake_exec) as ex, \
             mock.patch.object(codex_worker, "log_codex_exec") as logged, \
             mock.patch("builtins.print"):
            rc = codex_worker.run_viewer(self.args(**kw))
        self.log_mock = logged
        return rc, ex


class TestArgv(ViewerBase):
    def argv_for(self, brief):
        prep = viewer_input.prepare(self.clip, self.tmp / "out", brief, "tr", mode="video")
        prof = codex_worker.load_profile("worker-viewer")
        return codex_worker.build_viewer_argv(["codex"], str(prep["dir"]), str(prep["dir"] / "o.txt"),
                                              prep["prompt"], str(prep["clip"]), prof["model"],
                                              prof["effort"], prof["instructions"]), prep

    def test_opposite_briefs_give_identical_argv_and_prompt(self):
        a, pa = self.argv_for(HEROIC)
        b, pb = self.argv_for(BLEAK)
        self.assertEqual(a, b)
        self.assertEqual(pa["prompt"].encode("utf-8"), pb["prompt"].encode("utf-8"))
        joined = "\n".join(a).lower()
        for word in ("heroic", "bleak", "tragedy", "uplifting"):
            self.assertNotIn(word, joined)

    def test_prompt_precedes_image_flag_and_clip_is_last(self):
        argv, prep = self.argv_for(None)
        self.assertEqual(argv[-2:], ["-i", str(prep["clip"])])
        self.assertEqual(argv.index(prep["prompt"]), argv.index("-i") - 1)
        self.assertEqual(argv.count("-i"), 1)

    def test_isolation_and_profile_flags(self):
        argv, _ = self.argv_for(None)
        self.assertEqual(argv[:2], ["codex", "exec"])
        self.assertEqual(argv[argv.index("--sandbox") + 1], "read-only")
        for flag in ("--skip-git-repo-check", "--ignore-user-config", "--ignore-rules", "--ephemeral", "--json"):
            self.assertIn(flag, argv)
        disabled = [argv[i + 1] for i, a in enumerate(argv) if a == "--disable"]
        self.assertIn("hooks", disabled)
        self.assertIn("shell_tool", disabled)
        self.assertNotIn("apps", disabled)  # the video tool is an app connector
        self.assertEqual(argv[argv.index("-m") + 1], "gpt-6.3-astra")
        self.assertIn("model_reasoning_effort=medium", argv)
        self.assertTrue(any(a.startswith("developer_instructions=") for a in argv))
        self.assertNotIn("--dangerously-bypass-approvals-and-sandbox", argv)

    def test_clip_dir_outside_repo_and_git(self):
        argv, prep = self.argv_for(None)
        cd = Path(argv[argv.index("--cd") + 1])
        self.assertNotIn(REPO_ROOT, (cd, *cd.parents))
        self.assertFalse(any((p / ".git").exists() for p in (cd, *cd.parents)))
        self.assertEqual(prep["clip"].parent, cd)

    @unittest.skipIf(tomllib is None, "needs tomllib (Python 3.11+)")
    def test_profile_toml(self):
        data = tomllib.loads((codex_worker.PROFILE_DIR / "worker-viewer.toml").read_text(encoding="utf-8"))
        self.assertEqual((data["name"], data["model"], data["model_reasoning_effort"]),
                         ("worker-viewer", "gpt-6.3-astra", "medium"))
        ins = data["developer_instructions"]
        for h in codex_worker.VIEWER_HEADINGS:
            self.assertIn(h, ins)
        self.assertIn("Audio: evaluated", ins)
        self.assertIn("No PASS/FAIL", ins)
        self.assertEqual(codex_worker.load_profile("worker-viewer")["instructions"], ins)

    def test_installed_viewer_profile_sets_model_not_rules(self):
        shipped = codex_worker.load_profile("worker-viewer")
        home = self.tmp / "codex-home"
        (home / "agents").mkdir(parents=True)
        (home / "agents" / "worker-viewer.toml").write_text(
            'model = "my-viewer"\ndeveloper_instructions = "mine"\n', encoding="utf-8")
        with mock.patch.dict(os.environ, {"CODEX_HOME": str(home)}):
            p = codex_worker.load_profile("worker-viewer")
        self.assertEqual((p["model"], p["effort"], p["instructions"]),
                         ("my-viewer", shipped["effort"], shipped["instructions"]))

    def test_task_flow_profiles_unchanged(self):
        self.assertEqual(codex_worker.PROFILES, ("worker-low", "worker-medium"))


class TestVersionGate(ViewerBase):
    def test_parse_and_gate(self):
        self.assertEqual(codex_worker.parse_codex_version("codex-cli 0.177.3"), (0, 177, 3))
        self.assertIsNone(codex_worker.viewer_version_error("codex-cli 0.177.3"))
        self.assertIsNone(codex_worker.viewer_version_error("codex-cli 0.177.0"))
        self.assertIsNone(codex_worker.viewer_version_error("codex-cli 1.2.0"))
        self.assertIn("too old", codex_worker.viewer_version_error("codex-cli 0.167.0"))
        self.assertIn("too old", codex_worker.viewer_version_error("codex-cli 0.99.9"))
        self.assertIn("cannot read", codex_worker.viewer_version_error("garbage"))

    def test_old_version_rejected_without_exec(self):
        rc, ex = self.run_flow(version="codex-cli 0.167.0")
        self.assertEqual(rc, 3)
        ex.assert_not_called()

    def test_new_version_runs_once(self):
        rc, ex = self.run_flow(version="codex-cli 0.177.3")
        self.assertEqual(rc, 0)
        self.assertEqual(ex.call_count, 1)


class TestOutputChecker(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(codex_worker.check_viewer_output(GOOD), [])
        bold = GOOD.replace("1. What happened", "**1. What happened**")
        self.assertEqual(codex_worker.check_viewer_output(bold), [])
        tr = GOOD.replace("Audio: evaluated", "Audio: not evaluated — ses yok")
        self.assertEqual(codex_worker.check_viewer_output(tr), [])

    def test_invalid(self):
        chk = codex_worker.check_viewer_output
        self.assertTrue(chk(""))
        self.assertTrue(any("PASS/FAIL" in p for p in chk("PASS\n" + GOOD)))
        self.assertTrue(any("PASS/FAIL" in p for p in chk("fail: no\n" + GOOD)))
        self.assertTrue(any("heading" in p for p in chk(GOOD.replace("4. Distraction", "4. Other"))))
        self.assertTrue(any("Audio" in p for p in chk(GOOD.replace("Audio: evaluated", "Sound: ok"))))
        self.assertTrue(any("Audio" in p for p in chk(GOOD + "trailing words\n")))


class TestOutputCheckerStrict(unittest.TestCase):
    def test_reverse_empty_headings_and_audio_banana_invalid(self):
        chk = codex_worker.check_viewer_output
        rev = "\n".join(reversed(codex_worker.VIEWER_HEADINGS)) + "\nAudio: banana\n"
        self.assertTrue(chk(rev))
        empty = "\n".join(codex_worker.VIEWER_HEADINGS) + "\nAudio: evaluated\n"
        self.assertTrue(any("empty section" in p for p in chk(empty)))

    def test_order_duplicates_and_audio_variants(self):
        chk = codex_worker.check_viewer_output
        swapped = GOOD.replace("1. What happened\nA dog runs.\n2. What I felt\nCalm.",
                               "2. What I felt\nCalm.\n1. What happened\nA dog runs.")
        self.assertTrue(chk(swapped))
        self.assertTrue(chk(GOOD.replace("Audio: evaluated", "1. What happened\nAgain.\nAudio: evaluated")))
        self.assertTrue(chk(GOOD.replace("Audio: evaluated", "Audio: banana")))
        self.assertTrue(chk(GOOD.replace("Audio: evaluated", "Audio: not evaluated")))
        self.assertTrue(chk(GOOD.replace("Audio: evaluated", "Audio: not evaluated \u2014 ")))
        self.assertTrue(chk(GOOD.replace("Audio: evaluated", "Audio: evaluated, mostly")))


class TestOutputCheckerSections(unittest.TestCase):
    H = codex_worker.VIEWER_HEADINGS

    def chk(self, text):
        return codex_worker.check_viewer_output(text)

    def test_contradictory_audio_lines_and_empty_last_section_rejected(self):
        t = ("1. What happened\nA.\n2. What I felt\nB.\n3. What I expected next\nC.\n"
             "4. Distraction\nAudio: not evaluated \u2014 sessiz\nAudio: evaluated\n")
        self.assertTrue(self.chk(t))
        self.assertTrue(any("empty section" in p for p in self.chk(t)))
        self.assertTrue(any("exactly one" in p for p in self.chk(t)))

    def test_first_three_filled_last_empty_rejected(self):
        t = ("1. What happened\nA.\n2. What I felt\nB.\n3. What I expected next\nC.\n"
             "4. Distraction\nAudio: evaluated\n")
        self.assertTrue(self.chk(t))

    def test_separator_only_section_rejected(self):
        self.assertTrue(self.chk(GOOD.replace("None.", "---")))
        self.assertTrue(self.chk(GOOD.replace("Calm.", "---\n * \n")))

    def test_audio_must_be_single_and_last(self):
        self.assertTrue(self.chk(GOOD.replace("A dog runs.", "Audio: evaluated")))
        self.assertTrue(self.chk(GOOD + "Audio: evaluated\n"))

    def test_valid_tr_en_still_pass(self):
        tr = ("1. What happened\nBir k\u00f6pek.\n2. What I felt\nSakin.\n3. What I expected next\nKesme.\n"
              "4. Distraction\nYok.\nAudio: not evaluated \u2014 ses yok\n")
        self.assertEqual(self.chk(tr), [])
        self.assertEqual(self.chk(GOOD), [])


class TestStrictFlow(ViewerBase):
    def test_valid_tr_and_en_exit_0_invalid_exit_4(self):
        tr = ("1. What happened\nBir k\u00f6pek ko\u015fuyor.\n2. What I felt\nSakin.\n"
              "3. What I expected next\nKesme.\n4. Distraction\nYok.\n"
              "Audio: not evaluated \u2014 ses yok\n")
        self.assertEqual(self.run_flow(result=(0, tr))[0], 0)
        self.assertEqual(self.run_flow(result=(0, GOOD))[0], 0)
        bad = "\n".join(reversed(codex_worker.VIEWER_HEADINGS)) + "\nAudio: banana\n"
        self.assertEqual(self.run_flow(result=(0, bad))[0], 4)
        contradictory = ("1. What happened\nA.\n2. What I felt\nB.\n3. What I expected next\nC.\n"
                         "4. Distraction\nAudio: not evaluated \u2014 sessiz\nAudio: evaluated\n")
        self.assertEqual(self.run_flow(result=(0, contradictory))[0], 4)
        self.assertEqual(self.run_flow(result=(0, GOOD.replace("None.", "---")))[0], 4)


class TestFlow(ViewerBase):
    def test_viewer_record_has_duration_and_thread_id_but_no_task(self):
        started = json.dumps({"type": "thread.started", "thread_id": "thread-v1"})
        rc, _ = self.run_flow(result=(0, GOOD, started + "\n"))
        self.assertEqual(rc, 0)
        kwargs = self.log_mock.call_args.kwargs
        self.assertEqual(kwargs["thread_id"], "thread-v1")
        self.assertIsInstance(kwargs["duration_s"], float)
        self.assertNotIn("task", kwargs)
    def test_parallel_runs_for_same_clip_get_their_own_result(self):
        import threading
        results, active, peak, lock = {}, [0], [0], threading.Lock()

        def fake_exec(argv, timeout):
            with lock:
                active[0] += 1
                peak[0] = max(peak[0], active[0])
            time.sleep(0.15)
            lang_marker = "TR" if "Klibi" in argv[argv.index("-o") + 2] else "EN"
            body = GOOD.replace("A dog runs.", f"answer {lang_marker}")
            Path(argv[argv.index("-o") + 1]).write_text(body, encoding="utf-8")
            with lock:
                active[0] -= 1
            return 0, "", "", False

        outs = {}

        def fake_print(*a, **kw):
            outs[threading.current_thread().name] = outs.get(threading.current_thread().name, "") \
                + " ".join(str(x) for x in a)

        def worker(lang):
            results[lang] = codex_worker.run_viewer(self.args(lang=lang))

        with mock.patch.object(codex_worker, "codex_exe", return_value=["codex"]), \
             mock.patch.object(codex_worker, "codex_version_text", return_value="codex-cli 0.177.3"), \
             mock.patch.object(codex_worker, "exec_viewer", side_effect=fake_exec), \
             mock.patch.object(codex_worker, "log_codex_exec"), \
             mock.patch("builtins.print", side_effect=fake_print):
            threads = [threading.Thread(target=worker, args=(lg,), name=lg) for lg in ("tr", "en")]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(results, {"tr": 0, "en": 0})
        self.assertEqual(peak[0], 1)  # serialized per clip
        self.assertIn("answer TR", outs["tr"])
        self.assertNotIn("answer EN", outs["tr"])
        self.assertIn("answer EN", outs["en"])
        self.assertNotIn("answer TR", outs["en"])

    def test_dry_run_keeps_existing_report(self):
        d = viewer_input.prepare(self.clip, self.tmp / "out", mode="video")["dir"]
        report = d / codex_worker.VIEWER_OUT_NAME
        report.write_text("old report", encoding="utf-8")
        rc, ex = self.run_flow(dry_run=True)
        self.assertEqual(rc, 0)
        self.assertEqual(report.read_text(encoding="utf-8"), "old report")

    def test_opposing_briefs_leave_neutral_input_identical(self):
        d = None
        snaps = []
        for brief in (HEROIC, BLEAK):
            self.run_flow(brief=brief)
            d = next(p for p in (self.tmp / "out").glob("clip_*") if p.is_dir())
            snaps.append({p.name: p.read_bytes() for p in d.iterdir()
                          if p.name != codex_worker.VIEWER_OUT_NAME})
        self.assertEqual(snaps[0], snaps[1])
        self.assertNotIn(b"heroic", snaps[0]["prompt.txt"])


    def test_failure_exits_nonzero_without_second_call(self):
        rc, ex = self.run_flow(result=(1, None))
        self.assertEqual(rc, 3)
        self.assertEqual(ex.call_count, 1)

    def test_invalid_output_exits_nonzero_without_retry(self):
        rc, ex = self.run_flow(result=(0, "PASS\nlooks fine\n"))
        self.assertEqual(rc, 4)
        self.assertEqual(ex.call_count, 1)

    def test_missing_output_file_is_invalid(self):
        rc, ex = self.run_flow(result=(0, None))
        self.assertEqual(rc, 4)
        self.assertEqual(ex.call_count, 1)

    def test_timeout_exits_nonzero(self):
        with mock.patch.object(codex_worker, "codex_exe", return_value=["codex"]), \
             mock.patch.object(codex_worker, "codex_version_text", return_value="codex-cli 0.177.3"), \
             mock.patch.object(codex_worker, "exec_viewer", return_value=(None, "", "", True)) as ex, \
             mock.patch.object(codex_worker, "log_codex_exec"), mock.patch("builtins.print"):
            self.assertEqual(codex_worker.run_viewer(self.args()), 3)
        self.assertEqual(ex.call_count, 1)

    def test_bad_clip_exits_2_without_exec(self):
        rc, ex = self.run_flow(clip=self.tmp / "missing.mp4")
        self.assertEqual(rc, 2)
        ex.assert_not_called()

    def test_brief_never_reaches_the_command(self):
        seen = []
        for brief in (HEROIC, BLEAK):
            _, ex = self.run_flow(brief=brief)
            seen.append(ex.call_args[0][0])
        self.assertEqual(seen[0], seen[1])

    def test_dry_run_runs_nothing(self):
        rc, ex = self.run_flow(dry_run=True)
        self.assertEqual(rc, 0)
        ex.assert_not_called()


class TestViewerChildEnv(unittest.TestCase):
    def test_viewer_child_gets_the_wrapper_depth_counter(self):
        code = "import os, sys; sys.stdout.write(os.environ.get('VAULT_CODEX_DEPTH', 'unset'))"
        with mock.patch.dict(codex_worker.os.environ, {"VAULT_CODEX_DEPTH": "1"}):
            rc, out, _, timed_out = codex_worker.exec_viewer([sys.executable, "-c", code], 60)
        self.assertEqual((rc, out, timed_out), (0, "2", False))


if __name__ == "__main__":
    unittest.main()
