"""Hardening of the Codex viewer (#195): the cross-process clip lock, refused runs leaving nothing
behind, short clips with audio, re-fed outputs and an out_root reached through a link."""
from __future__ import annotations

import errno
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_core import GRAPH_PATH, graph  # noqa: E402

sys.path.insert(0, str(GRAPH_PATH.parent))
import codex_worker  # noqa: E402
import viewer_input  # noqa: E402

codex_worker.g = graph
TOOLS = str(GRAPH_PATH.parent)

CHILD = textwrap.dedent("""
    import sys, time
    from pathlib import Path
    sys.path.insert(0, sys.argv[1])
    import codex_worker
    root, digest, tag = Path(sys.argv[2]), sys.argv[3], sys.argv[5]
    marker = Path(sys.argv[4] + "." + tag)
    with codex_worker.clip_lock(root, digest):
        with open(marker, "a") as f:
            f.write(tag + " in %.3f\\n" % time.time()); f.flush()
        time.sleep(1.0)
        with open(marker, "a") as f:
            f.write(tag + " out %.3f\\n" % time.time())
""")


class Tmp(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        (self.tmp / "src").mkdir()
        self.clip = self.tmp / "src" / "a.mp4"
        self.clip.write_bytes(b"fake video")

    def tree(self, root):
        return sorted(str(p.relative_to(root)) for p in root.rglob("*"))


class TestCrossProcessLock(Tmp):
    def spawn(self, digest, tag, marker):
        return subprocess.Popen([sys.executable, "-c", CHILD, TOOLS, str(self.tmp / "out"),
                                 digest, str(marker), tag])

    def events(self, marker):
        ev = {}
        for tag in "AB":
            for ln in Path(str(marker) + "." + tag).read_text().splitlines():
                _, what, t = ln.split()
                ev[(tag, what)] = float(t)
        return ev

    def test_same_digest_does_not_overlap(self):
        marker = self.tmp / "m.txt"
        ps = [self.spawn("abcd1234", t, marker) for t in ("A", "B")]
        for p in ps:
            self.assertEqual(p.wait(timeout=60), 0)
        ev = self.events(marker)
        first, second = sorted("AB", key=lambda t: ev[(t, "in")])
        self.assertLessEqual(ev[(first, "out")], ev[(second, "in")])

    def test_different_digests_do_not_block_each_other(self):
        marker = self.tmp / "m.txt"
        ps = [self.spawn("aaaa1111", "A", marker), self.spawn("bbbb2222", "B", marker)]
        for p in ps:
            self.assertEqual(p.wait(timeout=60), 0)
        ev = self.events(marker)
        self.assertLess(ev[("A", "in")], ev[("B", "out")])
        self.assertLess(ev[("B", "in")], ev[("A", "out")])


@unittest.skipUnless(os.name == "nt", "msvcrt.locking is Windows only")
class TestWindowsLockErrors(Tmp):
    def test_other_oserror_is_raised_not_retried(self):
        import msvcrt
        calls = []

        def boom(fd, mode, n):
            calls.append(mode)
            raise OSError(errno.EBADF, "bad fd")
        with mock.patch.object(msvcrt, "locking", side_effect=boom):
            with self.assertRaises(OSError):
                with codex_worker.clip_lock(self.tmp / "out", "deadbeef"):
                    pass
        self.assertEqual(len(calls), 1)

    def test_contention_is_retried(self):
        import msvcrt
        real, n = msvcrt.locking, [0]

        def flaky(fd, mode, size):
            if mode == msvcrt.LK_LOCK and n[0] < 2:
                n[0] += 1
                raise OSError(errno.EDEADLOCK, "deadlock")
            return real(fd, mode, size)
        with mock.patch.object(msvcrt, "locking", side_effect=flaky):
            with codex_worker.clip_lock(self.tmp / "out", "deadbeef"):
                pass
        self.assertEqual(n[0], 2)


class TestRefusedRunLeavesNothing(Tmp):
    def run_args(self, **kw):
        from argparse import Namespace
        base = dict(clip=self.clip, lang="en", brief=None, out_root=self.tmp / "new" / "out",
                    forbid=[], profile="worker-viewer", timeout=30, codex="codex", dry_run=False)
        base.update(kw)
        return Namespace(**base)

    def run_it(self, **kw):
        with mock.patch.object(codex_worker, "codex_exe", return_value=["codex"]), \
             mock.patch.object(codex_worker, "codex_version_text", return_value="codex-cli 0.177.3"), \
             mock.patch.object(codex_worker, "exec_viewer") as ex, \
             mock.patch("builtins.print"):
            rc = codex_worker.run_viewer(self.run_args(**kw))
        ex.assert_not_called()
        return rc

    def test_forbidden_token_creates_nothing(self):
        before = self.tree(self.tmp)
        self.assertEqual(self.run_it(forbid=["new"]), 2)
        self.assertEqual(self.tree(self.tmp), before)

    def test_out_root_inside_clip_folder_creates_nothing(self):
        before = self.tree(self.tmp)
        self.assertEqual(self.run_it(out_root=self.clip.parent / "o"), 2)
        self.assertEqual(self.tree(self.tmp), before)

    def test_git_tree_out_root_creates_nothing(self):
        (self.tmp / "repo" / ".git").mkdir(parents=True)
        before = self.tree(self.tmp)
        self.assertEqual(self.run_it(out_root=self.tmp / "repo" / "o"), 2)
        self.assertEqual(self.tree(self.tmp), before)

    def late_refusal(self):
        with mock.patch.object(sys.modules["viewer_input"], "prepare", side_effect=ValueError("late refusal")):
            self.assertEqual(self.run_it(), 2)

    def test_refusal_after_lock_removes_lock_and_new_dirs(self):
        before = self.tree(self.tmp)
        self.late_refusal()
        if os.name == "nt":
            self.assertEqual(self.tree(self.tmp), before)
        else:  # the lock file stays on POSIX, plus the dirs needed for it
            locks = list((self.tmp / "new" / "out").glob("clip_*.lock"))
            self.assertEqual(len(locks), 1)
            extra = {"new", "new/out", "new/out/" + locks[0].name}
            self.assertEqual(set(self.tree(self.tmp)), set(before) | extra)

    def test_refusal_keeps_preexisting_out_root(self):
        out = self.tmp / "new" / "out"
        out.mkdir(parents=True)
        before = self.tree(self.tmp)
        self.late_refusal()
        if os.name == "nt":
            self.assertEqual(self.tree(self.tmp), before)
        else:
            locks = list(out.glob("clip_*.lock"))
            self.assertEqual(len(locks), 1)
            self.assertEqual(set(self.tree(self.tmp)), set(before) | {"new/out/" + locks[0].name})
        self.assertTrue(out.is_dir())

    @unittest.skipIf(os.name == "nt", "POSIX keeps the lock file; Windows removes it")
    def test_posix_keeps_lock_file_after_late_refusal(self):
        self.late_refusal()
        self.assertEqual(len(list((self.tmp / "new" / "out").glob("clip_*.lock"))), 1)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg not on PATH")
class TestShortClipWithAudio(Tmp):
    def test_first_frame_fallback_and_audio(self):
        clip = self.tmp / "src" / "short.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                        "testsrc=size=160x120:rate=10:duration=0.4", "-f", "lavfi", "-i",
                        "sine=frequency=440:duration=0.4", "-shortest", "-pix_fmt", "yuv420p",
                        "-c:a", "aac", str(clip)], check=True)
        res = viewer_input.prepare(clip, self.tmp / "out")
        self.assertEqual(res["seconds"], 1)
        self.assertTrue((res["frames_dir"] / "t0000.png").is_file())
        self.assertIsNotNone(res["audio"])
        self.assertGreater(res["audio"].stat().st_size, 0)


class TestRefedOutput(Tmp):
    def refeed(self, name):
        out = self.tmp / "out"
        d = viewer_input.prepare(self.clip, out, mode="video")["dir"]
        # a differently named re-feed of the same bytes lands in the same folder name
        fed = d / name
        fed.write_bytes(self.clip.read_bytes())
        return out, d, fed

    def check_safe(self, out, fed, data):
        try:
            res = viewer_input.prepare(fed, out, mode="video")
        except ValueError:
            pass  # a clear refusal is fine
        else:
            self.assertTrue(res["clip"].is_file())
            self.assertEqual(res["clip"].read_bytes(), data)
        # never deleted, bytes intact
        self.assertTrue(fed.is_file() or any(p.read_bytes() == data for p in fed.parent.glob("clip.*")))

    def test_reuse_lowercase(self):
        out = self.tmp / "out"
        d = viewer_input.prepare(self.clip, out, mode="video")["dir"]
        res = viewer_input.prepare(d / "clip.mp4", out, mode="video")
        self.assertEqual(res["clip"].read_bytes(), b"fake video")

    def test_uppercase_extension_is_safe(self):
        out, d, fed = self.refeed("CLIP.MP4")
        self.check_safe(out, fed, b"fake video")

    def test_uppercase_mov_is_safe(self):
        mov = self.tmp / "src" / "b.MOV"
        mov.write_bytes(b"mov bytes")
        out = self.tmp / "out2"
        d = viewer_input.prepare(mov, out, mode="video")["dir"]
        self.assertEqual((d / "clip.mov").read_bytes(), b"mov bytes")
        self.check_safe(out, d / "clip.mov", b"mov bytes")

    def test_other_name_in_target_is_refused_untouched(self):
        out, d, fed = self.refeed("other.mp4")
        with self.assertRaises(ValueError):
            viewer_input.prepare(fed, out, mode="video")
        self.assertEqual(fed.read_bytes(), b"fake video")

    def test_frames_mode_refeed_is_refused_untouched(self):
        out, d, fed = self.refeed("clip.mp4")
        with self.assertRaises(ValueError):
            viewer_input.prepare(fed, out, mode="frames", extract=lambda *a: (1, False))
        self.assertEqual(fed.read_bytes(), b"fake video")


class TestSymlinkedOutRoot(Tmp):
    def link(self, target, name):
        link = self.tmp / name
        try:
            os.symlink(target, link, target_is_directory=True)
        except (OSError, NotImplementedError):
            if os.name != "nt" or subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                                                 capture_output=True).returncode != 0:
                self.skipTest("cannot create a symlink or junction here")
        return link

    def test_link_into_clip_folder_is_refused(self):
        link = self.link(self.clip.parent, "lnk")
        with self.assertRaises(ValueError):
            viewer_input.prepare(self.clip, link / "o", mode="video")
        self.assertEqual(self.clip.read_bytes(), b"fake video")
        self.assertEqual([p.name for p in self.clip.parent.iterdir()], ["a.mp4"])

    def test_refeed_through_link_is_safe(self):
        real = self.tmp / "real"
        real.mkdir()
        link = self.link(real, "lnk")
        d = viewer_input.prepare(self.clip, link, mode="video")["dir"]
        fed = link / d.name / "clip.mp4"
        res = viewer_input.prepare(fed, link, mode="video")
        self.assertEqual(res["clip"].read_bytes(), b"fake video")
        self.assertTrue((real / d.name / "clip.mp4").is_file())


if __name__ == "__main__":
    unittest.main()
