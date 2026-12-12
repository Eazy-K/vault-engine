#!/usr/bin/env python3
"""Input builder for the blind `worker-viewer` agent (stdlib only).

Works in a neutral folder outside any git work tree and builds a fixed, neutral prompt.
Whatever the creative description of the clip is, the prompt is byte-identical.
  --mode frames (default, Claude): one frame per second (`frames/t0000.png`, file name =
    second) and, if the clip has an audio stream, `audio.wav`; no copy of the clip.
  --mode video (Codex): only `clip.mp4` is copied; the viewer gets the video with sound.

    py -3 tools/viewer_input.py --clip X [--out-root DIR] [--lang tr|en] [--mode frames|video] [--forbid TOKEN ...]

Exit code 2 (with a message) when the input is refused.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable, Iterable

FRAME_WIDTH = 960

FORMAT_HEADINGS = ("1. What happened", "2. What I felt", "3. What I expected next", "4. Distraction")
_HEADINGS = "\n".join(FORMAT_HEADINGS)
MODES = ("frames", "video")
DEFAULT_LANG = "tr"

_TEXT = {
    "en": {
        "intro": "Watch this clip from start to finish, with sound. You get it as frames and an audio file.",
        "intro_silent": "Watch this clip from start to finish. It has no sound; you get it as frames only.",
        "video_intro": "Watch this clip from start to finish, with sound. You get it as a video file "
                       "(attached to this message): {clip}\nOpen nothing else.",
        "frames": "Frames folder: {frames_dir}\nThere are {count} frames, one per second ({seconds} s in total). "
                  "The file name is the second: t0007.png is second 7. Open every frame in order.",
        "audio": "Audio file: {audio}\nIf you cannot hear it, say so.",
        "no_audio": "There is no audio file. Say that audio was not evaluated.",
        "task": "Tell what happened in your own words. What did you feel, and what did you expect next? "
                "If your attention drifted, write the most noticeable moment with its second. "
                "If it did not drift, say so.",
        "format": "Answer in English, in exactly four sections with these headings (keep them exactly):\n"
                  + _HEADINGS + "\n"
                  "Then a final line: `Audio: evaluated` or `Audio: not evaluated — <reason>`.",
    },
    "tr": {
        "intro": "Klibi baştan sona sesli izle. Klip sana kareler ve bir ses dosyası olarak veriliyor.",
        "intro_silent": "Klibi baştan sona izle. Klibin sesi yok; sana yalnızca kareler olarak veriliyor.",
        "video_intro": "Klibi baştan sona sesli izle. Klip sana bir video dosyası olarak veriliyor "
                       "(bu mesaja ekli): {clip}\nBaşka hiçbir şey açma.",
        "frames": "Kare klasörü: {frames_dir}\nSaniyede bir kare var, toplam {count} kare ({seconds} sn). "
                  "Dosya adı saniyedir: t0007.png 7. saniyedir. Her kareyi sırayla aç.",
        "audio": "Ses dosyası: {audio}\nDuyamıyorsan bunu belirt.",
        "no_audio": "Ses dosyası yok. Sesi değerlendirmediğini belirt.",
        "task": "Ne olduğunu kendi sözlerinle anlat. Ne hissettin, devamında ne bekledin? "
                "Dikkatin dağıldıysa en belirgin anı zamanıyla yaz. Dağılmadıysa bunu belirt.",
        "format": "Türkçe cevap ver; tam olarak şu başlıklarla (başlıkları aynen koru) dört bölüm yaz:\n"
                  + _HEADINGS + "\n"
                  "Sonra son satır: `Audio: evaluated` veya `Audio: not evaluated — <neden>`.",
    },
}


def build_prompt(frames_dir, seconds: int, audio_path, lang: str = DEFAULT_LANG) -> str:
    """Fixed neutral task text (frames mode); only the folder, frame count/duration and audio line vary."""
    if lang not in _TEXT:
        raise ValueError(f"unsupported language: {lang!r} (use en or tr)")
    t = _TEXT[lang]
    audio = t["audio"].format(audio=audio_path) if audio_path else t["no_audio"]
    parts = [t["intro"] if audio_path else t["intro_silent"],
             t["frames"].format(frames_dir=frames_dir, count=seconds, seconds=seconds),
             audio, t["task"], t["format"]]
    return "\n\n".join(parts) + "\n"


def build_video_prompt(clip_path, lang: str = DEFAULT_LANG) -> str:
    """Fixed neutral task text (video mode): the viewer gets one video file with sound."""
    if lang not in _TEXT:
        raise ValueError(f"unsupported language: {lang!r} (use en or tr)")
    t = _TEXT[lang]
    return "\n\n".join([t["video_intro"].format(clip=clip_path), t["task"], t["format"]]) + "\n"


def _in_git_tree(path: Path) -> bool:
    for p in (path, *path.parents):
        if (p / ".git").exists():
            return True
    return False


def _is_inside(path: Path, parent: Path) -> bool:
    """True if `path` is `parent` or below it; both are resolved first (symlinks, junctions, `..`)."""
    path, parent = Path(path).resolve(), Path(parent).resolve()
    return path == parent or parent in path.parents


def ffmpeg_extract(clip_copy: Path, frames_dir: Path, audio_path: Path) -> tuple[int, bool]:
    """Extract 1 fps frames (t0000.png ...) and audio.wav. Returns (seconds, has_audio)."""
    frames_dir.mkdir(parents=True, exist_ok=True)
    for old in frames_dir.glob("t*.png"):
        old.unlink()
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(clip_copy),
                    "-vf", f"fps=1,scale={FRAME_WIDTH}:-2", "-start_number", "0",
                    str(frames_dir / "t%04d.png")], check=True)
    seconds = len(list(frames_dir.glob("t*.png")))
    if seconds == 0:  # clip shorter than the first 1 fps tick: ffmpeg exits 0 with no frame
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(clip_copy), "-frames:v", "1",
                        "-vf", f"scale={FRAME_WIDTH}:-2", str(frames_dir / "t0000.png")], check=True)
        seconds = len(list(frames_dir.glob("t*.png")))
    probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a",
                            "-show_entries", "stream=index", "-of", "csv=p=0", str(clip_copy)],
                           capture_output=True, text=True, check=True)
    has_audio = bool(probe.stdout.strip())
    if audio_path.exists():
        audio_path.unlink()
    if has_audio:
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(clip_copy), "-vn",
                        str(audio_path)], check=True)
    return seconds, has_audio


@contextlib.contextmanager
def clip_lock(out_root: Path, digest: str):
    """Exclusive per-clip OS lock (released on crash too): every writer of `clip_<digest>`
    (the Codex viewer and the standalone CLI) shares it, so runs for one clip go one by one.

    Yields a dict; the caller sets `state["refused"] = True` when the run ended without doing
    any work. Then, on Windows only, the lock file is removed again if this call created it
    (after it is released and closed). Directories are never removed (a concurrent call may be
    between its mkdir and its open). On POSIX the lock file stays: unlinking it would let a
    waiter lock the deleted inode while a third process locks a fresh file."""
    state = {"refused": False}
    lock_path = out_root / f"clip_{digest}.lock"
    created = not lock_path.exists()
    fh = None
    for _ in range(50):  # mkdir right before open; retry if a concurrent cleanup raced us
        out_root.mkdir(parents=True, exist_ok=True)
        try:
            fh = open(lock_path, "a+b")
            break
        except FileNotFoundError:
            continue
    if fh is None:
        raise OSError(f"cannot create the lock file {lock_path}")
    with fh:
        if os.name == "nt":
            import errno
            import msvcrt
            while True:
                try:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)  # retries ~10 s, then OSError
                    break
                except OSError as exc:
                    if exc.errno not in (errno.EDEADLOCK, errno.EACCES):
                        raise  # not lock contention: do not spin on it forever
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield state
        finally:
            if os.name == "nt":
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    if state["refused"] and created and os.name == "nt":
        try:
            lock_path.unlink()  # fails (kept) on Windows if another process has it open
        except OSError:
            pass


def _is_link(path: Path) -> bool:
    if os.path.islink(path):
        return True
    isj = getattr(os.path, "isjunction", None)  # Python 3.12+
    return bool(isj and isj(path))


def _check_target_dir(out_root: Path, name: str) -> None:
    """`out_root/name` must be absent or a real directory directly under the resolved out_root
    (not a symlink / junction that would send cleanup somewhere else)."""
    raw = out_root / name
    if not os.path.lexists(raw):
        return
    if _is_link(raw) or not raw.is_dir() or raw.resolve() != out_root.resolve() / name:
        raise ValueError(f"{raw} is a link or not a plain directory directly under the out-root; "
                         "refusing to clean it (nothing was changed)")


def clip_digest(clip: Path) -> str:
    """Short content hash that names the clip's working folder (`clip_<digest>`)."""
    clip = Path(clip).resolve()
    if not clip.is_file():
        raise ValueError(f"clip not found: {clip}")
    return hashlib.sha256(clip.read_bytes()).hexdigest()[:8]


def check_target(clip: Path, out_root: Path, forbid: Iterable[str] = (),
                 mode: str = "frames") -> tuple[Path, Path, bool]:
    """Validate input and out_root WITHOUT touching the disk. Returns (clip, target, reuse);
    raises ValueError on any refusal (missing clip, out_root in the clip's folder, git tree,
    forbidden token, input inside the target folder that cannot be reused)."""
    clip = Path(clip).resolve()
    if not clip.is_file():
        raise ValueError(f"clip not found: {clip}")
    out_root = Path(out_root).resolve()
    for d in (out_root, *out_root.parents):
        if os.path.lexists(d):
            if not d.is_dir():
                raise ValueError(f"out-root {out_root} is not usable: {d} is not a directory")
            break
    if _is_inside(out_root, clip.parent):
        raise ValueError(f"out-root {out_root} is the clip's own folder or inside it")
    digest = clip_digest(clip)
    _check_target_dir(out_root, f"clip_{digest}")
    target = (out_root / f"clip_{digest}").resolve()
    if _in_git_tree(target):
        raise ValueError(f"{target} is inside a git work tree; pick another --out-root")
    low = str(target).lower()
    for token in forbid:
        if token and token.lower() in low:
            raise ValueError(f"forbidden token {token!r} appears in the path {target}")
    # The input may be a previous output (<out_root>/clip_<hash>/clip.<ext>): check before cleanup.
    reuse = False
    if _is_inside(clip, target):
        if mode == "video" and clip == target / f"clip{clip.suffix.lower()}":
            reuse = True  # already the target copy: keep it, no copy
        else:
            raise ValueError(f"the input {clip} lies inside the target folder {target}; "
                             "pick another --out-root or the original clip (nothing was changed)")
    return clip, target, reuse


def prepare(clip: Path, out_root: Path, creative_brief: str | None = None, lang: str = DEFAULT_LANG,
            forbid: Iterable[str] = (), extract: Callable | None = None, mode: str = "frames",
            locked_digest: str | None = None) -> dict:
    """Build the viewer input for `clip` under `out_root`.

    mode "frames" (Claude worker-viewer): 1 fps frames + audio.wav, no copy of the clip.
    mode "video" (Codex viewer): only `clip.<ext>` is copied; no frames, no audio file.

    `creative_brief` is accepted and deliberately discarded: the viewer must not be primed,
    so the prompt is byte-identical for any description of the clip.

    `extract(dir, clip)` -> (seconds, has_audio) is injectable for tests (frames mode); the
    default uses ffmpeg/ffprobe on the source clip and writes `<dir>/frames/tNNNN.png` and
    `<dir>/audio.wav`. Raises ValueError if the target dir would be in a git work tree,
    contain a forbidden token, or if out_root is the clip's own folder or inside it.

    Takes the per-clip lock itself, unless the caller already holds it and passes its digest as
    `locked_digest` (then it is not re-acquired; the clip must still hash to that digest)."""
    del creative_brief
    if mode not in MODES:
        raise ValueError(f"unsupported mode: {mode!r} (use frames or video)")
    clip, target, reuse = check_target(clip, out_root, forbid, mode)
    out_root = Path(out_root).resolve()
    digest = target.name[len("clip_"):]
    if locked_digest is None:
        with clip_lock(out_root, digest) as state:
            try:
                return _prepare_locked(clip, out_root, target, reuse, digest, lang, extract, mode)
            except ValueError:
                state["refused"] = True
                raise
    if locked_digest != digest:
        raise ValueError(f"the clip changed: its digest is {digest}, the lock held is {locked_digest}")
    return _prepare_locked(clip, out_root, target, reuse, digest, lang, extract, mode)


def _prepare_locked(clip: Path, out_root: Path, target: Path, reuse: bool, digest: str, lang: str,
                    extract: Callable | None, mode: str) -> dict:
    """The writing part of `prepare`; the caller holds the lock of `clip_<digest>`. The clip is
    read once: its bytes must hash to the locked digest, and exactly these bytes are written."""
    data = clip.read_bytes()
    if hashlib.sha256(data).hexdigest()[:8] != digest:
        raise ValueError(f"{clip} changed while it was being prepared (digest no longer {digest}); "
                         "nothing was changed")
    _check_target_dir(out_root, f"clip_{digest}")
    target.mkdir(parents=True, exist_ok=True)
    for stale in (target / "frames", target / "audio.wav", *target.glob("clip.*")):
        if reuse and stale == clip:
            continue
        if stale.is_dir():
            shutil.rmtree(stale, ignore_errors=True)
        elif stale.exists():
            stale.unlink()  # the other mode's leftovers: each mode shows the viewer only its own files
    if mode == "video":
        clip_copy = target / f"clip{clip.suffix.lower()}"
        if not reuse:
            clip_copy.write_bytes(data)
        prompt = build_video_prompt(clip_copy, lang)
        (target / "prompt.txt").write_text(prompt, encoding="utf-8", newline="\n")
        return {"dir": target, "clip": clip_copy, "frames_dir": None, "seconds": None,
                "audio": None, "prompt": prompt, "mode": mode}
    frames_dir = target / "frames"
    audio_path = target / "audio.wav"
    if extract is None:
        seconds, has_audio = ffmpeg_extract(clip, frames_dir, audio_path)
    else:
        seconds, has_audio = extract(target, clip)
    if not seconds:
        raise ValueError(f"no frames could be extracted from {clip}")
    audio = audio_path if has_audio else None
    prompt = build_prompt(frames_dir, seconds, audio, lang)
    (target / "prompt.txt").write_text(prompt, encoding="utf-8", newline="\n")
    return {"dir": target, "clip": None, "frames_dir": frames_dir, "seconds": seconds,
            "audio": audio, "prompt": prompt, "mode": mode}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Build the blind worker-viewer input for a clip.")
    ap.add_argument("--clip", required=True, type=Path)
    ap.add_argument("--out-root", type=Path,
                    default=Path(tempfile.gettempdir()) / "viewer-input")
    ap.add_argument("--brief", default=None, help="accepted and ignored (the viewer is never primed)")
    ap.add_argument("--lang", choices=sorted(_TEXT), default=DEFAULT_LANG,
                    help="answer language (default tr); headings and the Audio: line stay fixed")
    ap.add_argument("--mode", choices=MODES, default="frames",
                    help="frames: frames + audio.wav (Claude); video: only the clip copy (Codex)")
    ap.add_argument("--forbid", nargs="*", default=[], metavar="TOKEN",
                    help="refuse if the working path contains any of these tokens")
    args = ap.parse_args(argv)
    try:
        res = prepare(args.clip, args.out_root, args.brief, args.lang, args.forbid, mode=args.mode)
    except (ValueError, subprocess.CalledProcessError, OSError) as exc:
        print(f"viewer-input: {exc}", file=sys.stderr)
        return 2
    sys.stdout.buffer.write(res["prompt"].encode("utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
