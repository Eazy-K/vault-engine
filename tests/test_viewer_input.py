"""tools/viewer_input.py and tools/claude-agents/worker-viewer.md: the blind viewer's
input builder (neutral path, fixed prompt) and its agent file."""
from __future__ import annotations

import importlib.util
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolation  # noqa: E402,F401

REPO_ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("viewer_input", REPO_ROOT / "tools" / "viewer_input.py")
vi = importlib.util.module_from_spec(_spec)
sys.modules["viewer_input"] = vi
_spec.loader.exec_module(vi)

HEROIC = "an uplifting heroic story"
BLEAK = "a bleak tragedy about failure"


def _fake_extract(dir_, clip_copy):
    frames = Path(dir_) / "frames"
    frames.mkdir(exist_ok=True)
    for i in range(3):
        (frames / f"t{i:04d}.png").write_bytes(b"png")
    (Path(dir_) / "audio.wav").write_bytes(b"wav")
    return 3, True


class ViewerCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self.clipdir = self.tmp / "src"
        self.clipdir.mkdir()
        self.clip = self.clipdir / "my clip.mp4"
        self.clip.write_bytes(b"not really a video")
        self.out = self.tmp / "out"

    def prep(self, **kw):
        kw.setdefault("extract", _fake_extract)
        return vi.prepare(self.clip, self.out, **kw)


class TestPrompt(ViewerCase):
    def test_prompt_identical_for_opposite_briefs(self):
        for lang in ("en", "tr"):
            a = self.prep(creative_brief=HEROIC, lang=lang)["prompt"]
            b = self.prep(creative_brief=BLEAK, lang=lang)["prompt"]
            c = self.prep(lang=lang)["prompt"]
            self.assertEqual(a.encode("utf-8"), b.encode("utf-8"))
            self.assertEqual(a.encode("utf-8"), c.encode("utf-8"))
            for word in ("uplifting", "heroic", "bleak", "tragedy", "failure"):
                self.assertNotIn(word, a.lower())

    def test_default_language_is_turkish(self):
        self.assertEqual(vi.DEFAULT_LANG, "tr")
        self.assertEqual(self.prep()["prompt"], self.prep(lang="tr")["prompt"])
        self.assertNotEqual(self.prep()["prompt"], self.prep(lang="en")["prompt"])
        self.assertIn("Klibi", self.prep()["prompt"])

    def test_headings_and_audio_line_fixed_in_both_languages(self):
        for lang in ("en", "tr"):
            for p in (vi.build_prompt(Path("F"), 3, None, lang),
                      vi.build_video_prompt(Path("c.mp4"), lang)):
                for heading in vi.FORMAT_HEADINGS:
                    self.assertIn("\n" + heading + "\n", p)
                self.assertIn("`Audio: evaluated`", p)
                self.assertIn("`Audio: not evaluated", p)

    def test_video_prompt_identical_for_opposite_briefs(self):
        for lang in ("en", "tr"):
            a = self.prep(creative_brief=HEROIC, lang=lang, mode="video")["prompt"]
            b = self.prep(creative_brief=BLEAK, lang=lang, mode="video")["prompt"]
            self.assertEqual(a.encode("utf-8"), b.encode("utf-8"))
            for word in ("uplifting", "heroic", "bleak", "tragedy", "failure", "PASS", "FAIL"):
                self.assertNotIn(word.lower(), a.lower())

    def test_prompt_has_no_verdict_words(self):
        for lang in ("en", "tr"):
            for audio in (None, Path("x/audio.wav")):
                p = vi.build_prompt(Path("x/frames"), 5, audio, lang)
                self.assertNotIn("PASS", p)
                self.assertNotIn("FAIL", p)
                for word in ("channel", "episode", "brief", "quality"):
                    self.assertNotIn(word, p.lower())

    def test_prompt_substitutions(self):
        p = vi.build_prompt(Path("F"), 7, Path("A.wav"), "en")
        self.assertIn("F", p)
        self.assertIn("7 frames", p)
        self.assertIn("A.wav", p)
        self.assertIn("no audio file", vi.build_prompt(Path("F"), 7, None, "en"))
        with self.assertRaises(ValueError):
            vi.build_prompt(Path("F"), 7, None, "de")


class TestNeutralDir(ViewerCase):
    def test_dir_outside_repo_and_git_tree(self):
        res = self.prep(forbid=["shorts", "episode"])
        d = res["dir"]
        self.assertTrue(d.name.startswith("clip_") and len(d.name) == len("clip_") + 8)
        self.assertNotIn(REPO_ROOT, (d, *d.parents))
        self.assertFalse(any((p / ".git").exists() for p in (d, *d.parents)))
        self.assertNotIn("shorts", str(d).lower())
        self.assertIsNone(res["clip"])
        self.assertFalse(list(d.glob("clip.*")))
        self.assertEqual(res["frames_dir"], d / "frames")
        self.assertEqual(res["audio"], d / "audio.wav")
        self.assertEqual((d / "prompt.txt").read_text(encoding="utf-8"), res["prompt"])

    def test_idempotent(self):
        self.assertEqual(self.prep()["dir"], self.prep()["dir"])

    def test_no_audio_gives_none(self):
        res = self.prep(extract=lambda d, c: (2, False))
        self.assertIsNone(res["audio"])
        self.assertIn("Ses dosyası yok", res["prompt"])
        self.assertIn("no audio file", self.prep(extract=lambda d, c: (2, False), lang="en")["prompt"])

    def test_video_mode_copies_only_the_clip(self):
        res = self.prep(mode="video")  # no extract call: it would have created frames
        d = res["dir"]
        self.assertEqual(res["clip"], d / "clip.mp4")
        self.assertEqual(res["clip"].read_bytes(), self.clip.read_bytes())
        self.assertEqual(sorted(p.name for p in d.iterdir()), ["clip.mp4", "prompt.txt"])
        self.assertIsNone(res["frames_dir"])
        self.assertIsNone(res["audio"])
        self.assertIn(str(res["clip"]), res["prompt"])

    def test_modes_do_not_leak_into_each_other(self):
        self.prep()  # frames first
        d = self.prep(mode="video")["dir"]
        self.assertEqual(sorted(p.name for p in d.iterdir()), ["clip.mp4", "prompt.txt"])
        d = self.prep()["dir"]
        self.assertFalse((d / "clip.mp4").exists())
        self.assertTrue((d / "frames").is_dir())

    def test_refeeding_produced_clip_preserves_input(self):
        first = self.prep(mode="video")
        produced = first["clip"]
        before = produced.read_bytes()
        again = vi.prepare(produced, self.out, mode="video")
        self.assertEqual(again["clip"], produced)
        self.assertEqual(produced.read_bytes(), before)
        self.assertEqual(sorted(p.name for p in again["dir"].iterdir()), ["clip.mp4", "prompt.txt"])

    def test_refeeding_produced_clip_in_frames_mode_refused_untouched(self):
        produced = self.prep(mode="video")["clip"]
        before = produced.read_bytes()
        with self.assertRaises(ValueError):
            vi.prepare(produced, self.out, extract=_fake_extract)
        self.assertEqual(produced.read_bytes(), before)

    def test_zero_frames_never_succeeds(self):
        with self.assertRaises(ValueError):
            self.prep(extract=lambda d, c: (0, False))

    def test_intro_depends_on_audio(self):
        for lang, silent_word, audio_word in (("en", "no sound", "audio file"),
                                              ("tr", "sesi yok", "ses dosyası")):
            with_audio = self.prep(lang=lang)["prompt"]
            silent = self.prep(lang=lang, extract=lambda d, c: (2, False))["prompt"]
            self.assertNotIn(silent_word, with_audio)
            self.assertIn(audio_word, with_audio.split("\n\n")[0])
            self.assertIn(silent_word, silent.split("\n\n")[0])
            self.assertNotIn(audio_word + " ve", silent.split("\n\n")[0])
            self.assertNotIn("and an audio file", silent)
            self.assertNotIn("with sound", silent)
            self.assertNotIn("sesli", silent)

    def test_unknown_mode_refused(self):
        with self.assertRaises(ValueError):
            self.prep(mode="audio")


class TestRefusals(ViewerCase):
    def test_refuses_out_root_inside_git_tree(self):
        repo = self.tmp / "repo"
        (repo / ".git").mkdir(parents=True)
        with self.assertRaises(ValueError):
            vi.prepare(self.clip, repo / "sub", extract=_fake_extract)

    def test_refuses_forbidden_token_case_insensitive(self):
        with self.assertRaises(ValueError):
            self.prep(forbid=["OUT"])

    def test_refuses_out_root_in_clip_folder(self):
        for root in (self.clipdir, self.clipdir / "nested"):
            with self.assertRaises(ValueError):
                vi.prepare(self.clip, root, extract=_fake_extract)

    def test_cli_mode_video_prints_video_prompt(self):
        r = subprocess.run([sys.executable, str(REPO_ROOT / "tools" / "viewer_input.py"),
                            "--clip", str(self.clip), "--out-root", str(self.out),
                            "--mode", "video", "--brief", HEROIC], capture_output=True)
        self.assertEqual(r.returncode, 0)
        text = r.stdout.decode("utf-8")
        self.assertIn("video dosyası", text)
        self.assertNotIn("heroic", text)

    def test_cli_exit_2(self):
        r = subprocess.run([sys.executable, str(REPO_ROOT / "tools" / "viewer_input.py"),
                            "--clip", str(self.clip), "--out-root", str(self.out),
                            "--forbid", "OUT"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)
        self.assertIn("forbidden token", r.stderr)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg not on PATH")
class TestFfmpegIntegration(ViewerCase):
    def test_real_clip(self):
        clip = self.clipdir / "gen.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                        "testsrc=duration=3:size=320x240:rate=10", "-f", "lavfi", "-i",
                        "sine=duration=3", "-shortest", "-pix_fmt", "yuv420p", str(clip)],
                       check=True)
        res = vi.prepare(clip, self.out, creative_brief=HEROIC)
        self.assertFalse((res["dir"] / "clip.mp4").exists())
        for i in range(3):
            self.assertTrue((res["frames_dir"] / f"t{i:04d}.png").is_file(), i)
        self.assertFalse((res["frames_dir"] / "t0003.png").exists())
        self.assertEqual(res["seconds"], 3)
        self.assertTrue((res["dir"] / "audio.wav").is_file())
        self.assertEqual(res["audio"], res["dir"] / "audio.wav")

    def test_short_clip_gives_first_frame(self):
        clip = self.clipdir / "short.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                        "testsrc=duration=0.4:size=320x240:rate=10", "-pix_fmt", "yuv420p",
                        str(clip)], check=True)
        res = vi.prepare(clip, self.out)
        self.assertGreaterEqual(res["seconds"], 1)
        self.assertTrue((res["frames_dir"] / "t0000.png").is_file())
        self.assertIsNone(res["audio"])


class TestViewerAgentFile(unittest.TestCase):
    def test_frontmatter_and_rules(self):
        text = (REPO_ROOT / "tools" / "claude-agents" / "worker-viewer.md").read_text(encoding="utf-8")
        _, head, body = text.split("---\n", 2)
        fm = dict(line.partition(":")[::2] for line in head.splitlines())
        fm = {k: v.strip() for k, v in fm.items()}
        self.assertEqual(fm["name"], "worker-viewer")
        self.assertEqual((fm["model"], fm["effort"], fm["omitClaudeMd"]), ("opus", "medium", "true"))
        self.assertEqual(fm["tools"], "Read, Glob")
        self.assertEqual(fm["maxTurns"], "18")
        self.assertIn("Do not pick this agent on your own.", fm["description"])
        self.assertIn("never returns PASS/FAIL", fm["description"])
        for heading in ("1. What happened", "2. What I felt", "3. What I expected next", "4. Distraction"):
            self.assertIn(heading, body)
        self.assertIn("Audio: not evaluated", body)


class TestAdvisorAgentFile(unittest.TestCase):
    def test_frontmatter_and_rules(self):
        text = (REPO_ROOT / "tools" / "claude-agents" / "worker-advisor.md").read_text(encoding="utf-8")
        _, head, body = text.split("---\n", 2)
        fm = {k: v.strip() for k, v in (line.partition(":")[::2] for line in head.splitlines())}
        self.assertEqual(fm["name"], "worker-advisor")
        self.assertEqual((fm["model"], fm["effort"], fm["omitClaudeMd"]), ("fable", "medium", "true"))
        self.assertEqual(fm["tools"], "Read, Grep, Glob, Write, WebFetch, WebSearch")
        self.assertEqual(fm["maxTurns"], "45")
        self.assertIn("Do not pick this agent on your own.", fm["description"])
        self.assertIn("Never edits project files.", fm["description"])
        self.assertIn("output folder", body)


if __name__ == "__main__":
    unittest.main()
