"""Hardening of the Codex viewer (#195): the cross-process clip lock, refused runs leaving nothing
behind, short clips with audio, re-fed outputs and an out_root reached through a link."""
from __future__ import annotations

import contextlib
import errno
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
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

    def test_refusal_after_lock_removes_lock_but_keeps_dirs(self):
        before = self.tree(self.tmp)
        self.late_refusal()
        dirs = {"new", "new/out"}  # never removed: a concurrent call may sit between mkdir and open
        if os.name == "nt":
            self.assertEqual({q.replace("\\", "/") for q in self.tree(self.tmp)}, {q.replace("\\", "/") for q in before} | dirs)
        else:  # the lock file stays on POSIX
            locks = list((self.tmp / "new" / "out").glob("clip_*.lock"))
            self.assertEqual(len(locks), 1)
            self.assertEqual(set(self.tree(self.tmp)), set(before) | dirs | {"new/out/" + locks[0].name})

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


def make_link(case, target, link):
    """Symlink (or, on Windows, junction) `link` -> `target`; skips the test if impossible."""
    try:
        os.symlink(target, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        if os.name != "nt" or subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                                             capture_output=True).returncode != 0:
            case.skipTest("cannot create a symlink or junction here")
    return link


class TestSymlinkedOutRoot(Tmp):
    def link(self, target, name):
        return make_link(self, target, self.tmp / name)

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


HOLDER = textwrap.dedent("""
    import sys, time
    from pathlib import Path
    sys.path.insert(0, sys.argv[1])
    import viewer_input
    root, digest, ready, hold = Path(sys.argv[2]), sys.argv[3], Path(sys.argv[4]), float(sys.argv[5])
    watch = Path(sys.argv[6]) if len(sys.argv) > 6 else None
    bad = []
    with viewer_input.clip_lock(root, digest):
        ready.write_text("held")
        end = time.time() + hold
        while time.time() < end:
            if watch is not None and not watch.is_file():
                bad.append("missing %.2f" % time.time())
            time.sleep(0.05)
        released = time.time()
    Path(str(ready) + ".done").write_text("%r\\n%.3f" % (bad, released))
""")


def wait_for(path, timeout=30):
    end = time.time() + timeout
    while not path.exists():
        if time.time() > end:
            raise AssertionError(f"{path} never appeared")
        time.sleep(0.02)


class TestLinkedTargetDir(Tmp):
    def outside(self):
        out = self.tmp / "outside"
        (out / "frames").mkdir(parents=True)
        (out / "frames" / "t0000.png").write_bytes(b"png")
        (out / "audio.wav").write_bytes(b"wav")
        (out / "clip.mp4").write_bytes(b"precious")
        return out

    def test_linked_clip_dir_is_refused_and_outside_stays_intact(self):
        digest = viewer_input.clip_digest(self.clip)
        for mode in ("video", "frames"):
            out = self.outside()
            root = self.tmp / "root"
            root.mkdir(exist_ok=True)
            link = root / f"clip_{digest}"
            if link.exists() or os.path.islink(link):
                link.rmdir() if os.name == "nt" else link.unlink()
            make_link(self, out, link)
            before = self.tree(out)
            with self.assertRaises(ValueError):
                viewer_input.prepare(self.clip, root, mode=mode, extract=lambda d, c: (1, False))
            self.assertEqual(self.tree(out), before)
            self.assertEqual((out / "clip.mp4").read_bytes(), b"precious")
            self.assertEqual((out / "audio.wav").read_bytes(), b"wav")
            self.assertTrue((out / "frames" / "t0000.png").is_file())
            link.rmdir() if os.name == "nt" else link.unlink()
            shutil.rmtree(out)

    def test_linked_out_root_itself_still_works(self):
        real = self.tmp / "real"
        real.mkdir()
        link = make_link(self, real, self.tmp / "lnk")
        d = viewer_input.prepare(self.clip, link, mode="video")["dir"]
        self.assertTrue((real / d.name / "clip.mp4").is_file())


class TestStandaloneCliLock(Tmp):
    def test_cli_waits_for_the_clip_lock_and_keeps_the_held_clip(self):
        out = self.tmp / "out"
        d = viewer_input.prepare(self.clip, out, mode="video")["dir"]
        digest = d.name[len("clip_"):]
        mov = self.tmp / "src" / "b.MOV"
        mov.write_bytes(self.clip.read_bytes())
        ready = self.tmp / "ready"
        holder = subprocess.Popen([sys.executable, "-c", HOLDER, TOOLS, str(out), digest, str(ready),
                                   "2.0", str(d / "clip.mp4")])
        try:
            wait_for(ready)
            cli = subprocess.run([sys.executable, str(GRAPH_PATH.parent / "viewer_input.py"),
                                  "--clip", str(mov), "--out-root", str(out), "--mode", "video"],
                                 capture_output=True, timeout=60)
            cli_end = time.time()
            self.assertEqual(holder.wait(timeout=60), 0)
        finally:
            holder.kill()
        self.assertEqual(cli.returncode, 0, cli.stderr)
        bad, released = (self.tmp / "ready.done").read_text().split("\n")
        self.assertEqual(bad, "[]")  # clip.mp4 never vanished while the lock was held
        self.assertGreaterEqual(cli_end, float(released))  # the CLI waited for the release
        self.assertTrue((d / "clip.mov").is_file())  # and then did its own work

    def test_frames_mode_cli_also_takes_the_lock(self):
        out = self.tmp / "out"
        with mock.patch.object(viewer_input, "clip_lock", wraps=viewer_input.clip_lock) as lk:
            viewer_input.prepare(self.clip, out, mode="frames", extract=lambda d, c: (1, False))
        lk.assert_called_once()

    def test_locked_caller_is_not_locked_twice(self):
        digest = viewer_input.clip_digest(self.clip)
        with mock.patch.object(viewer_input, "clip_lock") as lk:
            viewer_input.prepare(self.clip, self.tmp / "out", mode="video", locked_digest=digest)
        lk.assert_not_called()


class TestSourceChangesAfterHash(Tmp):
    def test_changed_source_never_touches_another_digests_folder(self):
        out = self.tmp / "out"
        new_bytes = b"other video"
        d2 = out / f"clip_{__import__('hashlib').sha256(new_bytes).hexdigest()[:8]}"
        (d2 / "frames").mkdir(parents=True)
        (d2 / "frames" / "t0000.png").write_bytes(b"png")
        (d2 / "clip.mp4").write_bytes(b"old copy")
        digest2 = d2.name[len("clip_"):]
        ready = self.tmp / "ready"
        holder = subprocess.Popen([sys.executable, "-c", HOLDER, TOOLS, str(out), digest2, str(ready), "30"])
        real_lock = codex_worker.clip_lock
        clip = self.clip

        @contextlib.contextmanager
        def lock_then_change(root, digest):
            with real_lock(root, digest) as st:
                clip.write_bytes(new_bytes)  # the source changes after the digest was taken
                yield st
        try:
            wait_for(ready)
            before = self.tree(out)
            with mock.patch.object(codex_worker, "clip_lock", lock_then_change), \
                 mock.patch.object(codex_worker, "codex_exe", return_value=["codex"]), \
                 mock.patch.object(codex_worker, "codex_version_text", return_value="codex-cli 0.177.3"), \
                 mock.patch.object(codex_worker, "exec_viewer") as ex, \
                 mock.patch("builtins.print"):
                from argparse import Namespace
                rc = codex_worker.run_viewer(Namespace(
                    clip=self.clip, lang="en", brief=None, out_root=out, forbid=[],
                    profile="worker-viewer", timeout=30, codex="codex", dry_run=False))
        finally:
            holder.kill()
            holder.wait()
        self.assertEqual(rc, 2)
        ex.assert_not_called()
        self.assertEqual((d2 / "clip.mp4").read_bytes(), b"old copy")
        self.assertTrue((d2 / "frames" / "t0000.png").is_file())
        new = [p for p in self.tree(out) if p not in before]
        self.assertFalse([p for p in new if p.startswith(d2.name) or p.endswith(".mp4")], new)

    def test_prepare_with_wrong_locked_digest_writes_nothing(self):
        out = self.tmp / "out"
        with self.assertRaises(ValueError):
            viewer_input.prepare(self.clip, out, mode="video", locked_digest="deadbeef")
        self.assertFalse(out.exists())


class TestLockOpenRace(Tmp):
    def test_refusal_cleanup_between_mkdir_and_open_does_not_crash_the_second_call(self):
        import threading
        out = self.tmp / "new" / "out"
        mkdir_done, a_done = threading.Event(), threading.Event()
        real_mkdir, errors = Path.mkdir, []

        def paused_mkdir(self_, *a, **kw):
            real_mkdir(self_, *a, **kw)
            if threading.current_thread().name == "B" and self_ == out and not mkdir_done.is_set():
                mkdir_done.set()
                a_done.wait(30)

        def b():
            try:
                with viewer_input.clip_lock(out, "abcd1234"):
                    pass
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        with mock.patch.object(Path, "mkdir", paused_mkdir):
            t = threading.Thread(target=b, name="B")
            t.start()
            self.assertTrue(mkdir_done.wait(30))
            with viewer_input.clip_lock(out, "abcd1234") as st:  # call A: refused
                st["refused"] = True
            a_done.set()
            t.join(60)
        self.assertEqual(errors, [])
        self.assertTrue(out.is_dir())

    def test_open_retries_when_the_directory_vanishes(self):
        out = self.tmp / "o" / "x"
        real_mkdir, n = Path.mkdir, [0]

        def vanishing(self_, *a, **kw):
            real_mkdir(self_, *a, **kw)
            if self_ == out and n[0] == 0:
                n[0] = 1
                out.rmdir()
        with mock.patch.object(Path, "mkdir", vanishing):
            with viewer_input.clip_lock(out, "abcd1234"):
                pass
        self.assertEqual(n[0], 1)


class TestOutRootIsAFile(Tmp):
    def test_dry_run_and_cli_report_a_clear_input_error(self):
        from argparse import Namespace
        f = self.tmp / "afile"
        f.write_text("x")
        for out in (f, f / "sub"):
            with mock.patch.object(codex_worker, "codex_exe", return_value=["codex"]), \
                 mock.patch.object(codex_worker, "codex_version_text", return_value="codex-cli 0.177.3"), \
                 mock.patch.object(codex_worker, "exec_viewer") as ex, \
                 mock.patch("builtins.print"):
                rc = codex_worker.run_viewer(Namespace(
                    clip=self.clip, lang="en", brief=None, out_root=out, forbid=[],
                    profile="worker-viewer", timeout=30, codex="codex", dry_run=True))
            self.assertEqual(rc, 2)
            ex.assert_not_called()
            cli = subprocess.run([sys.executable, str(GRAPH_PATH.parent / "viewer_input.py"),
                                  "--clip", str(self.clip), "--out-root", str(out)],
                                 capture_output=True, text=True, timeout=60)
            self.assertEqual(cli.returncode, 2)
            self.assertNotIn("Traceback", cli.stderr)
        self.assertEqual(f.read_text(), "x")


if __name__ == "__main__":
    unittest.main()
