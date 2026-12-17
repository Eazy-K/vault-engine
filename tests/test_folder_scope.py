"""Tests for the folder-scope gate in tools/orch_gate.py: `in_scope` (which folders
the engine recognises), the start-folder helpers for the Claude and Codex hooks and
the statusline, and `active` (profile x VAULT_ORCH x scope).

Everything runs in temporary folders; a fake `.git` file stands in for a linked git
worktree (the engine reads that file, it never runs git). Standard library only."""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolation  # noqa: E402

TOOLS = Path(__file__).resolve().parent.parent / "tools"
NT = os.name == "nt"


def _load_gate():
    spec = importlib.util.spec_from_file_location("orch_gate_scope_test", TOOLS / "orch_gate.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


gate = _load_gate()


class ScopeCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(os.path.realpath(tempfile.mkdtemp()))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.engine = self.tmp / "engine"
        self.data = self.tmp / "data"
        self.root = self.tmp / "work"
        self.outside = self.tmp / "elsewhere"
        for folder in (self.engine, self.data, self.root / "proj" / "sub", self.outside):
            folder.mkdir(parents=True)
        saved = {k: os.environ.pop(k, None) for k in ("VAULT_ORCH", "CLAUDE_PROJECT_DIR")}
        self.addCleanup(lambda: [os.environ.__setitem__(k, v) for k, v in saved.items() if v])
        _isolation.recognise_folders(self.data, self.root)

    def scope(self, start):
        return gate.in_scope(str(start), data=self.data, engine=self.engine)

    def write_machine(self, **keys):
        machine = self.data / ".graph" / "machine.json"
        config = json.loads(machine.read_text(encoding="utf-8"))
        config.update(keys)
        machine.write_text(json.dumps(config), encoding="utf-8")

    def fake_worktree(self, folder: Path, main: Path, name="wt") -> Path:
        gitdir = main / ".git" / "worktrees" / name
        gitdir.mkdir(parents=True)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / ".git").write_text(f"gitdir: {gitdir.as_posix()}\n", encoding="utf-8")
        return folder


class InScopeTests(ScopeCase):
    def test_root_itself_and_anything_under_it(self):
        self.assertTrue(self.scope(self.root))
        self.assertTrue(self.scope(self.root / "proj"))
        self.assertTrue(self.scope(self.root / "proj" / "sub"))
        self.assertTrue(self.scope(self.root / "not-yet-created" / "x"))

    def test_unrelated_folder_is_out(self):
        self.assertFalse(self.scope(self.outside))
        self.assertFalse(self.scope(self.tmp))  # the parent of the root is not recognised
        self.assertFalse(self.scope(self.tmp / "work-two"))  # shared name prefix is not a match

    def test_default_root_is_the_engine_parent_folder(self):
        (self.data / ".graph" / "machine.json").unlink()
        self.assertTrue(self.scope(self.tmp / "sibling"))  # under the engine's parent
        self.assertTrue(self.scope(self.tmp))
        self.assertFalse(self.scope(self.tmp.parent / "unrelated-xyz"))

    def test_mapped_folder_relative_and_absolute_keys(self):
        (self.root / "mapped" / "deep").mkdir(parents=True)
        # relative key: resolved against the root, which is also in scope on its own, so
        # point the root elsewhere to prove the map is what lets the folder in
        other_root = self.tmp / "other-root"
        other_root.mkdir()
        (other_root / "rel").mkdir()
        absolute = self.outside / "abs"
        absolute.mkdir()
        self.assertFalse(self.scope(absolute))
        self.write_machine(project_roots=[str(other_root)],
                           project_map={"abs-key": "ignored", str(absolute): "p1"})
        self.assertTrue(self.scope(absolute))
        self.assertTrue(self.scope(absolute / "deeper"))
        self.assertFalse(self.scope(self.root / "mapped"))  # the old root no longer counts
        self.write_machine(project_roots=[str(other_root)], project_map={"rel/..": "p2"})
        self.assertTrue(self.scope(other_root / "rel"))

    def test_relative_map_key_outside_the_root_tree(self):
        # a relative key may climb out of the root: "../elsewhere" under work/ is `outside`
        self.write_machine(project_map={"../elsewhere": "p"})
        self.assertTrue(self.scope(self.outside))

    def test_data_and_engine_folders(self):
        (self.data / ".graph" / "machine.json").write_text(
            json.dumps({"project_roots": [str(self.root)]}), encoding="utf-8")
        self.assertTrue(self.scope(self.data))
        self.assertTrue(self.scope(self.data / "notes" / "x"))
        self.assertTrue(self.scope(self.engine))
        self.assertTrue(self.scope(self.engine / "tools"))

    def test_data_and_engine_are_in_scope_although_resolve_project_says_none(self):
        # resolve_project gives None for engine, data and a root itself; the gate must not
        sys.path.insert(0, str(TOOLS))
        try:
            import graph
        finally:
            sys.path.remove(str(TOOLS))
        paths = graph.Paths(self.engine, self.data)
        for folder in (self.engine, self.data, self.root):
            self.assertIsNone(graph.resolve_project(folder, paths)[0])
            self.assertTrue(self.scope(folder))

    def test_claude_worktree_folder_of_a_recognised_repo(self):
        worktree = self.fake_worktree(self.root / "proj" / ".claude" / "worktrees" / "feat",
                                      self.root / "proj")
        self.assertTrue(self.scope(worktree))
        mapped_repo = self.outside / "repo"
        wt2 = self.fake_worktree(mapped_repo / ".claude" / "worktrees" / "x", mapped_repo)
        self.assertFalse(self.scope(wt2))
        self.write_machine(project_map={str(mapped_repo): "p"})
        self.assertTrue(self.scope(wt2))

    def test_linked_worktree_outside_the_repo_resolves_to_the_main_repo(self):
        stray = self.fake_worktree(self.outside / "stray-wt", self.root / "proj")
        self.assertTrue(self.scope(stray))
        self.assertTrue(self.scope(stray / "src"))
        unknown_main = self.tmp / "unknown-main"
        stray2 = self.fake_worktree(self.outside / "stray2", unknown_main)
        self.assertFalse(self.scope(stray2))
        self.write_machine(project_map={str(unknown_main): "p"})
        self.assertTrue(self.scope(stray2))

    def test_unresolvable_folder_fails_open(self):
        self.assertTrue(gate.in_scope(None, data=self.data, engine=self.engine))
        self.assertTrue(gate.in_scope("", data=self.data, engine=self.engine))
        self.assertTrue(gate.in_scope("   ", data=self.data, engine=self.engine))
        self.assertTrue(gate.in_scope("bad\0path", data=self.data, engine=self.engine))
        self.assertTrue(gate.in_scope(12345, data=self.data, engine=self.engine))

    def test_no_data_dir_fails_open(self):
        # without a data folder machine.json (extra roots, map) cannot be read, so
        # the user's roots are unknown: every folder counts as in scope
        saved = {k: os.environ.pop(k, None) for k in ("VAULT_DATA", "VAULT_HOME")}
        self.addCleanup(lambda: [os.environ.__setitem__(k, v) for k, v in saved.items() if v])
        self.assertTrue(gate.in_scope(str(self.engine), engine=self.engine))
        self.assertTrue(gate.in_scope(str(self.tmp / "sibling"), engine=self.engine))
        self.assertTrue(gate.in_scope(str(self.tmp.parent / "nope-xyz"), engine=self.engine))
        self.assertTrue(gate.in_scope(str(self.outside), engine=self.engine))

    def test_corrupt_machine_json_fails_open(self):
        machine = self.data / ".graph" / "machine.json"
        self.assertFalse(self.scope(self.outside))
        for text in ("{not json", "[1, 2]", "\"text\""):
            machine.write_text(text, encoding="utf-8")
            self.assertTrue(self.scope(self.outside), text)
            self.assertTrue(self.scope(self.root / "proj"), text)

    def test_corrupt_vault_config_fails_open(self):
        (self.data / "vault.config.json").write_text("{broken", encoding="utf-8")
        self.assertTrue(self.scope(self.outside))

    def test_missing_or_empty_machine_json_keeps_default_roots(self):
        machine = self.data / ".graph" / "machine.json"
        machine.write_text("  ", encoding="utf-8")
        self.assertFalse(self.scope(self.tmp.parent / "nope-xyz"))
        self.assertTrue(self.scope(self.engine.parent / "sibling"))
        machine.unlink()
        self.assertFalse(self.scope(self.tmp.parent / "nope-xyz"))
        self.assertTrue(self.scope(self.engine.parent / "sibling"))


class PathSpellingTests(ScopeCase):
    """The same folder in different spellings gives the same answer."""

    def assertSame(self, spellings, expected):
        for text in spellings:
            self.assertEqual(self.scope(text), expected, text)

    def test_trailing_separator_and_dot_segments(self):
        inside = self.root / "proj"
        self.assertSame([str(inside) + os.sep, str(inside) + "/", str(inside / "." / "sub" / ".."),
                         str(self.root / "proj" / "sub" / "..")], True)
        out = self.outside
        self.assertSame([str(out) + os.sep, str(out) + "/"], False)

    @unittest.skipUnless(NT, "Windows spellings")
    def test_case_and_slash_direction(self):
        inside = str(self.root / "proj")
        self.assertSame([inside, inside.upper(), inside.lower(), inside.replace("\\", "/"),
                         inside.replace("\\", "/").upper()], True)
        out = str(self.outside)
        self.assertSame([out, out.upper(), out.replace("\\", "/")], False)

    @unittest.skipUnless(NT, "Windows spellings")
    def test_extended_length_prefix(self):
        inside = str(self.root / "proj")
        self.assertSame(["\\\\?\\" + inside, "//?/" + inside.replace("\\", "/")], True)
        self.assertSame(["\\\\?\\" + str(self.outside)], False)

    @unittest.skipUnless(NT, "msys paths are a Windows spelling")
    def test_msys_form(self):
        inside = str(self.root / "proj")
        drive, rest = inside[0].lower(), inside[2:].replace("\\", "/")
        self.assertSame([f"/{drive}{rest}", f"/{drive.upper()}{rest}", f"/cygdrive/{drive}{rest}"], True)
        out = str(self.outside)
        self.assertSame([f"/{out[0].lower()}{out[2:].replace(chr(92), '/')}"], False)

    def test_clean_path_text_is_pure(self):
        clean = lambda text: gate.clean_path_text(text, nt=True)  # noqa: E731
        self.assertEqual(clean("\\\\?\\C:\\Dev\\x"), "C:\\Dev\\x")
        self.assertEqual(clean("//?/C:/Dev/x"), "C:/Dev/x")
        self.assertEqual(clean("\\\\?\\UNC\\srv\\share\\x"), "\\\\srv\\share\\x")
        self.assertEqual(clean("/c/Dev/x"), "C:/Dev/x")
        self.assertEqual(clean("/c"), "C:/")
        self.assertEqual(clean("/cygdrive/d/a b"), "D:/a b")
        self.assertEqual(clean("  C:/Dev/x  "), "C:/Dev/x")
        self.assertEqual(clean("/cc/x"), "/cc/x")  # not a drive letter
        self.assertEqual(clean("/usr/bin"), "/usr/bin")
        self.assertEqual(gate.clean_path_text("/c/Dev/x", nt=False), "/c/Dev/x")

    def test_link_to_a_recognised_folder(self):
        link = self.outside / "link"
        target = self.root / "proj"
        if NT:
            made = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                                  capture_output=True).returncode == 0
        else:
            try:
                os.symlink(target, link, target_is_directory=True)
                made = True
            except OSError:
                made = False
        if not made:
            self.skipTest("cannot create a junction or symlink here")
        self.addCleanup(lambda: os.rmdir(link) if NT else os.unlink(link))
        self.assertTrue(self.scope(link))
        self.assertTrue(self.scope(link / "sub"))

    @unittest.skipUnless(NT, "subst is Windows only")
    def test_subst_drive(self):
        letter = next((c for c in "RSTUVWXYZ" if not os.path.exists(f"{c}:\\")), None)
        if letter is None:
            self.skipTest("no free drive letter")
        made = subprocess.run(["subst", f"{letter}:", str(self.root)], capture_output=True)
        if made.returncode != 0:
            self.skipTest("subst is not available here")
        self.addCleanup(lambda: subprocess.run(["subst", f"{letter}:", "/d"], capture_output=True))
        self.assertTrue(self.scope(f"{letter}:\\proj\\sub"))
        self.assertTrue(self.scope(f"{letter}:/"))
        self.assertTrue(self.scope(f"/{letter.lower()}/proj"))


class StartFolderTests(unittest.TestCase):
    def setUp(self):
        saved = os.environ.pop("CLAUDE_PROJECT_DIR", None)
        self.addCleanup(lambda: os.environ.pop("CLAUDE_PROJECT_DIR", None) if saved is None
                        else os.environ.__setitem__("CLAUDE_PROJECT_DIR", saved))

    def test_claude_env_wins_over_stdin_cwd(self):
        os.environ["CLAUDE_PROJECT_DIR"] = "C:/start"
        self.assertEqual(gate.claude_start({"cwd": "C:\\drifted"}), "C:/start")
        self.assertEqual(gate.claude_start(None), "C:/start")

    def test_claude_falls_back_to_stdin_cwd_then_process_cwd(self):
        self.assertEqual(gate.claude_start({"cwd": "C:\\from-stdin"}), "C:\\from-stdin")
        self.assertEqual(gate.claude_start({"cwd": "  "}), os.getcwd())
        self.assertEqual(gate.claude_start({}), os.getcwd())
        self.assertEqual(gate.claude_start("not a dict"), os.getcwd())
        os.environ["CLAUDE_PROJECT_DIR"] = "  "
        self.assertEqual(gate.claude_start({"cwd": "/x"}), "/x")

    def test_codex_uses_stdin_cwd_and_ignores_the_claude_variable(self):
        os.environ["CLAUDE_PROJECT_DIR"] = "/claude"
        self.assertEqual(gate.codex_start({"cwd": "/codex"}), "/codex")
        self.assertEqual(gate.codex_start({}), os.getcwd())
        self.assertEqual(gate.codex_start(None), os.getcwd())

    def test_statusline_uses_workspace_project_dir_only(self):
        os.environ["CLAUDE_PROJECT_DIR"] = "/env"
        self.assertEqual(gate.statusline_start({"workspace": {"project_dir": "/p", "current_dir": "/c"}}), "/p")
        self.assertIsNone(gate.statusline_start({"workspace": {"current_dir": "/c"}}))
        self.assertIsNone(gate.statusline_start({"cwd": "/c"}))
        self.assertIsNone(gate.statusline_start(None))


class ActiveTests(ScopeCase):
    def setUp(self):
        super().setUp()
        self.old_data = {k: os.environ.get(k) for k in ("VAULT_DATA", "VAULT_HOME")}
        os.environ["VAULT_DATA"] = str(self.data)
        os.environ.pop("VAULT_HOME", None)
        self.addCleanup(self.restore)
        # the engine folder stays the real one; `inside`/`outside` come from machine.json
        self.inside = self.root / "proj"

    def restore(self):
        for key, value in self.old_data.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def set_profile(self, profile):
        (self.data / "vault.config.json").write_text(json.dumps({"profile": profile}), encoding="utf-8")

    def test_matrix_profile_orch_scope(self):
        for profile in ("full", "memory"):
            for orch in (None, "off"):
                for start, in_scope in ((self.inside, True), (self.outside, False)):
                    self.set_profile(profile)
                    if orch is None:
                        os.environ.pop("VAULT_ORCH", None)
                    else:
                        os.environ["VAULT_ORCH"] = orch
                    expected = profile == "full" and orch is None and in_scope
                    self.assertEqual(gate.active(start=str(start)), expected, (profile, orch, start))
        os.environ.pop("VAULT_ORCH", None)

    def test_default_start_is_claude_project_dir_then_process_cwd(self):
        self.set_profile("full")
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.outside)
        self.assertFalse(gate.active())
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.inside).replace("\\", "/")
        self.assertTrue(gate.active())
        del os.environ["CLAUDE_PROJECT_DIR"]
        old = os.getcwd()
        self.addCleanup(os.chdir, old)
        os.chdir(self.outside)
        self.assertFalse(gate.active())
        os.chdir(self.inside)
        self.assertTrue(gate.active())

    def test_explicit_data_argument_is_used_for_profile_and_scope(self):
        self.set_profile("memory")
        self.assertFalse(gate.active(self.data, start=str(self.inside)))
        self.set_profile("full")
        self.assertTrue(gate.active(self.data, start=str(self.inside)))
        self.assertFalse(gate.active(self.data, start=str(self.outside)))

    def test_unresolvable_start_stays_active(self):
        self.set_profile("full")
        self.assertTrue(gate.active(start="bad\0path"))


if __name__ == "__main__":
    unittest.main()
