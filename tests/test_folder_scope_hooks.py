"""The hooks follow the folder-scope gate (tools/orch_gate.py): the 8 Claude and 5 Codex
orchestration hooks go silent in a session that started in an unrecognised folder
(exactly like VAULT_ORCH=off: no output, no block, no usage.log event), the Claude
git-guard keeps force-push and --no-verify blocks everywhere but ties the sub-agent
push/merge/branch-delete ban to scope, the statusline drops only its `vault` section,
Claude's SessionStart hook adds one fixed vault sentence, and doctor prints two INFO
lines. Hooks run as subprocesses with JSON on stdin, like the agents do. Standard
library only; every folder is a temp dir made "recognised" through
`_isolation.recognise_folders` (there is no escape-hatch variable)."""
from __future__ import annotations

import contextlib
import io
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
import test_codex_orch_switch as codex_switch  # noqa: E402
import test_orch_switch as claude_switch  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS = REPO_ROOT / "tools"
CLAUDE_HOOKS = TOOLS / "claude-hooks"

CLAUDE_NAMES = ("agent-guard", "read-guard", "budget-guard", "context-warn",
                "delegation-warn", "delegation-flush", "subagent-log", "permission-request")


def _real(path) -> Path:
    return Path(os.path.realpath(path))


class ClaudeScope(claude_switch.HookCase):
    """HookCase.setUp recognises self.tmp (the data dir's sibling) as a project root;
    self.outside is a temp folder that is not recognised."""

    def setUp(self):
        super().setUp()
        self.outside = _real(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.outside, ignore_errors=True)

    def with_cwd(self, name: str, cwd: str | None, project_dir: str | None):
        """Run the case with stdin `cwd` and/or CLAUDE_PROJECT_DIR set."""
        script, calls, hook_env = self.cases()[name]
        calls = [dict(c, **({"cwd": cwd} if cwd else {})) for c in calls]
        original = self.cases
        self.cases = lambda: {name: (script, calls, hook_env)}
        try:
            extra = {"CLAUDE_PROJECT_DIR": project_dir} if project_dir else None
            return self.observe(name, extra)
        finally:
            self.cases = original


class TestClaudeHooksFollowScope(ClaudeScope):
    def test_in_scope_start_keeps_every_hook_working(self):
        for name in CLAUDE_NAMES:
            with self.subTest(hook=name):
                outputs, events = self.with_cwd(name, str(self.tmp), str(self.tmp))
                self.assertTrue(outputs or events, f"{name} did nothing in a recognised folder")

    def test_outside_start_is_exactly_vault_orch_off(self):
        for name in CLAUDE_NAMES:
            with self.subTest(hook=name):
                self.assertEqual(
                    self.with_cwd(name, str(self.outside), str(self.outside)), ([], []))

    def test_outside_start_by_stdin_cwd_without_the_env_variable(self):
        for name in CLAUDE_NAMES:
            with self.subTest(hook=name):
                self.assertEqual(self.with_cwd(name, str(self.outside), None), ([], []))

    def test_started_inside_then_cwd_moves_to_a_temp_folder(self):
        """CLAUDE_PROJECT_DIR is the folder the session started in; a later `cd`
        only moves stdin `cwd`, so the guards keep working."""
        for name in CLAUDE_NAMES:
            with self.subTest(hook=name):
                outputs, events = self.with_cwd(name, str(self.outside), str(self.tmp))
                self.assertTrue(outputs or events, f"{name} went silent after a cd")

    def test_started_outside_then_cwd_moves_into_a_project(self):
        for name in CLAUDE_NAMES:
            with self.subTest(hook=name):
                self.assertEqual(
                    self.with_cwd(name, str(self.tmp), str(self.outside)), ([], []))

    def test_vault_orch_off_and_memory_profile_stay_inert_in_a_recognised_folder(self):
        for name in CLAUDE_NAMES:
            with self.subTest(hook=name):
                self.assertEqual(self.observe(name, {"VAULT_ORCH": "off",
                                                     "CLAUDE_PROJECT_DIR": str(self.tmp)}),
                                 ([], []))
                self.assertEqual(self.observe(name, {"CLAUDE_PROJECT_DIR": str(self.tmp)},
                                              profile="memory"), ([], []))


class TestClaudeOrchestrationContext(claude_switch.HookCase):
    """SessionStart hook: scope and the fixed vault sentence."""

    def run_scope(self, project_dir=None, cwd=None):
        env = {k: v for k, v in os.environ.items() if k not in claude_switch._STRIP}
        env["VAULT_DATA"] = str(self.data)
        env.pop("CLAUDE_PROJECT_DIR", None)
        if project_dir:
            env["CLAUDE_PROJECT_DIR"] = str(project_dir)
        payload = {"hook_event_name": "SessionStart", "session_id": "s", "source": "startup"}
        if cwd:
            payload["cwd"] = str(cwd)
        return subprocess.run([sys.executable, "-I", str(CLAUDE_HOOKS / "orchestration-context.py")],
                              input=json.dumps(payload), capture_output=True, text=True,
                              env=env, timeout=60)

    def test_outside_folder_gets_nothing(self):
        outside = _real(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, outside, ignore_errors=True)
        for kwargs in ({"project_dir": outside}, {"cwd": outside},
                       {"project_dir": outside, "cwd": self.tmp}):
            with self.subTest(**{k: "outside" if v == outside else "inside"
                                 for k, v in kwargs.items()}):
                proc = self.run_scope(**kwargs)
                self.assertEqual((proc.returncode, proc.stdout.strip()), (0, ""), proc.stderr)

    def test_recognised_folder_gets_the_rule_and_one_vault_sentence(self):
        for kwargs in ({"project_dir": self.tmp}, {"cwd": self.tmp}):
            with self.subTest(**{k: "inside" for k in kwargs}):
                proc = self.run_scope(**kwargs)
                text = json.loads(proc.stdout)["hookSpecificOutput"]["additionalContext"]
                gate = claude_switch.gate
                self.assertTrue(text.startswith(gate.ORCHESTRATION_PARAGRAPH))
                sentence = text[len(gate.ORCHESTRATION_PARAGRAPH):]
                self.assertEqual(
                    sentence, f" If `{self.data / 'AGENTS.md'}` is not in your context, "
                              "read it first.")
                self.assertEqual(text.count("read it first"), 1)

    def test_sentence_is_one_fixed_line_even_without_a_data_folder(self):
        env = {k: v for k, v in os.environ.items() if k not in claude_switch._STRIP}
        proc = subprocess.run(
            [sys.executable, "-I", str(CLAUDE_HOOKS / "orchestration-context.py")],
            input=json.dumps({"cwd": str(REPO_ROOT)}), capture_output=True, text=True,
            env=env, timeout=60)
        text = json.loads(proc.stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertEqual(text.count("read it first"), 1)
        self.assertIn("AGENTS.md", text)


class TestClaudeGitGuardScope(unittest.TestCase):
    SCRIPT = CLAUDE_HOOKS / "git-guard.py"

    def setUp(self):
        self.tmp = _real(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.data = self.tmp / "data"
        (self.data / ".graph").mkdir(parents=True)
        self.inside = self.tmp / "work"
        self.outside = _real(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.outside, ignore_errors=True)
        self.inside.mkdir()
        _isolation.recognise_folders(self.data, self.inside)

    def decision(self, command, start, agent_type=None, orch_off=False, cwd=True):
        env = {k: v for k, v in os.environ.items()
               if k not in ("VAULT_DATA", "VAULT_HOME", "VAULT_ORCH", "VAULT_GIT_GUARD",
                            "CLAUDE_PROJECT_DIR")}
        env["VAULT_DATA"] = str(self.data)
        env["CLAUDE_PROJECT_DIR"] = str(start)
        if orch_off:
            env["VAULT_ORCH"] = "off"
        payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "session_id": "s",
                   "tool_input": {"command": command}}
        if cwd:
            payload["cwd"] = str(start)
        if agent_type:
            payload["agent_type"] = agent_type
        proc = subprocess.run([sys.executable, "-I", str(self.SCRIPT)], input=json.dumps(payload),
                              capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout)["hookSpecificOutput"]["permissionDecision"] \
            if proc.stdout.strip() else None

    def test_force_push_and_no_verify_are_blocked_in_every_folder(self):
        for start in (self.inside, self.outside):
            for command in ("git push --force origin main", "git commit -m x --no-verify"):
                for agent in (None, "worker-low"):
                    with self.subTest(start=start.name, command=command, agent=agent):
                        self.assertEqual(self.decision(command, start, agent), "deny")
                        self.assertEqual(self.decision(command, start, agent, orch_off=True),
                                         "deny")

    def test_subagent_push_merge_branch_delete_blocked_only_in_scope(self):
        for command in ("git push origin feat", "git merge main", "git branch -D old",
                        "gh pr merge 5"):
            with self.subTest(command=command):
                self.assertEqual(self.decision(command, self.inside, "worker-low"), "deny")
                self.assertIsNone(self.decision(command, self.outside, "worker-low"))

    def test_orchestrator_push_is_never_blocked_by_the_subagent_ban(self):
        for start in (self.inside, self.outside):
            self.assertIsNone(self.decision("git push origin feat", start))

    def test_scope_follows_the_start_folder_not_the_moved_cwd(self):
        for start, cwd_inside, expected in ((self.inside, False, "deny"),
                                            (self.outside, True, None)):
            env = {k: v for k, v in os.environ.items()
                   if k not in ("VAULT_DATA", "VAULT_HOME", "VAULT_ORCH", "CLAUDE_PROJECT_DIR")}
            env.update({"VAULT_DATA": str(self.data), "CLAUDE_PROJECT_DIR": str(start)})
            payload = {"tool_name": "Bash", "agent_type": "worker-low",
                       "cwd": str(self.inside if cwd_inside else self.outside),
                       "tool_input": {"command": "git push origin feat"}}
            proc = subprocess.run([sys.executable, "-I", str(self.SCRIPT)],
                                  input=json.dumps(payload), capture_output=True, text=True,
                                  env=env, timeout=60)
            got = (json.loads(proc.stdout)["hookSpecificOutput"]["permissionDecision"]
                   if proc.stdout.strip() else None)
            self.assertEqual(got, expected)

    def test_logs_a_block_only_when_it_blocks(self):
        log = self.data / ".graph" / "usage.log"
        self.decision("git push origin feat", self.outside, "worker-low")
        self.assertFalse(log.exists())
        self.decision("git push origin feat", self.inside, "worker-low")
        self.assertTrue(log.exists())


class TestCodexHooksFollowScope(codex_switch.Base):
    NAMES = ("context-warn", "agent-guard", "delegation-warn", "subagent-log",
             "orchestration-context")

    def setUp(self):
        super().setUp()
        self.outside = _real(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.outside, ignore_errors=True)
        self.helper = codex_switch.TestCodexHooksInert()

    def observe(self, name: str, cwd, extra=None):
        script, calls = self.helper.cases()[name]
        (self.data / ".graph" / "usage.log").unlink(missing_ok=True)
        env = self.env(extra)
        outputs = [self.run_hook(script, dict(c, cwd=str(cwd)), env).stdout.strip()
                   for c in calls]
        outputs = [o for o in outputs if o and o != "{}"]
        log = self.data / ".graph" / "usage.log"
        return outputs, (log.read_text(encoding="utf-8").splitlines() if log.exists() else [])

    def test_in_scope_cwd_works_and_outside_cwd_is_silent(self):
        for name in self.NAMES:
            with self.subTest(hook=name):
                outputs, events = self.observe(name, self.tmp)
                self.assertTrue(outputs or events, f"{name} did nothing in a recognised folder")
        for name in self.NAMES:
            with self.subTest(hook=name, where="outside"):
                self.assertEqual(self.observe(name, self.outside), ([], []))

    def test_claude_project_dir_is_ignored_by_codex_hooks(self):
        for name in self.NAMES:
            with self.subTest(hook=name):
                outputs, events = self.observe(
                    name, self.tmp, {"CLAUDE_PROJECT_DIR": str(self.outside)})
                self.assertTrue(outputs or events)

    def test_off_and_memory_unchanged_in_a_recognised_folder(self):
        for name in self.NAMES:
            with self.subTest(hook=name):
                outputs, events = self.observe(name, self.tmp, {"VAULT_ORCH": "off"})
                if name == "orchestration-context":
                    # the vault pointer follows the folder, not VAULT_ORCH; the rule stays off
                    self.assertEqual(events, [])
                    self.assertEqual(len(outputs), 1)
                    self.assertIn("Vault: read", outputs[0])
                    self.assertNotIn("delegate", outputs[0].lower())
                else:
                    self.assertEqual((outputs, events), ([], []))

    def test_subagent_log_still_prints_json_outside(self):
        env = self.env()
        proc = self.run_hook("subagent-log.py",
                             {"agent_id": "a", "cwd": str(self.outside)}, env)
        self.assertEqual(proc.stdout.strip(), "{}")
        self.assertFalse((self.data / ".graph" / "usage.log").exists())

    def test_orchestration_context_reads_stdin_before_the_gate(self):
        """Outside: silent. Inside: the rule. Both with the cwd carried only on stdin."""
        payload = {"session_id": "s", "hook_event_name": "SessionStart", "source": "startup"}
        env = self.env()
        out = self.run_hook("orchestration-context.py", dict(payload, cwd=str(self.outside)), env)
        self.assertEqual(out.stdout.strip(), "")
        out = self.run_hook("orchestration-context.py", dict(payload, cwd=str(self.tmp)), env)
        self.assertIn("additionalContext", out.stdout)


class TestStatuslineScope(unittest.TestCase):
    SCRIPT = CLAUDE_HOOKS / "statusline.py"

    def setUp(self):
        self.tmp = _real(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.data = self.tmp / "data"
        (self.data / ".graph").mkdir(parents=True)
        self.inside = self.tmp / "work"
        self.inside.mkdir()
        self.outside = _real(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.outside, ignore_errors=True)
        _isolation.recognise_folders(self.data, self.inside)
        self.transcript = self.tmp / "sess.jsonl"
        self.transcript.write_text("", encoding="utf-8")

    def line(self, project_dir=None, with_workspace=True):
        env = {k: v for k, v in os.environ.items()
               if k not in ("VAULT_DATA", "VAULT_HOME", "CLAUDE_PROJECT_DIR")}
        env.update({"VAULT_DATA": str(self.data),
                    "CLAUDE_STATUSLINE_CACHE": str(self.tmp / "cache"),
                    "CLAUDE_STATUSLINE_SETTINGS": str(self.tmp / "none.json")})
        payload = {"session_id": "sess", "transcript_path": str(self.transcript),
                   "model": {"id": "claude-opus-5-5", "display_name": "Opus 5.5"},
                   "cost": {"total_cost_usd": 1.5},
                   "context_window": {"context_window_size": 1000000, "used_percentage": 8,
                                      "current_usage": {"input_tokens": 80000}}}
        if with_workspace:
            payload["workspace"] = {"current_dir": str(self.outside)}
            if project_dir is not None:
                payload["workspace"]["project_dir"] = str(project_dir)
        proc = subprocess.run([sys.executable, str(self.SCRIPT)], input=json.dumps(payload),
                              capture_output=True, text=True, encoding="utf-8", env=env,
                              timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout.strip()

    def test_inside_keeps_the_vault_section(self):
        self.assertIn("vault ✗", self.line(self.inside))

    def test_outside_drops_only_the_vault_section(self):
        line = self.line(self.outside)
        self.assertNotIn("vault", line)
        for part in ("Opus 5.5", _real(self.outside).name, "ctx", "$1.50"):
            self.assertIn(part, line)

    def test_missing_project_dir_counts_as_inside(self):
        self.assertIn("vault ✗", self.line(None))
        self.assertIn("vault ✗", self.line(None, with_workspace=False))


class TestDoctorFolderScopeInfo(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, str(TOOLS))
        import graph as g
        import onboarding
        self.g, self.onboarding = g, onboarding
        self.tmp = _real(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.data = self.tmp / "data"
        (self.data / ".graph").mkdir(parents=True)
        self.root = self.tmp / "work"
        self.root.mkdir()
        _isolation.recognise_folders(self.data, self.root)
        self.outside = _real(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.outside, ignore_errors=True)
        self.paths = g.Paths(g.ENGINE, self.data)

    def infos_from(self, folder):
        old = os.getcwd()
        os.chdir(folder)
        try:
            return self.onboarding._folder_scope_infos(self.paths)
        finally:
            os.chdir(old)

    def test_unrecognised_folder_prints_one_info_with_both_commands(self):
        lines = self.infos_from(self.outside)
        self.assertEqual(len(lines), 1)
        self.assertIn("not a recognised project folder", lines[0])
        self.assertIn("machine --project-root", lines[0])
        self.assertIn("machine --map", lines[0])
        self.assertIn(str(self.outside), lines[0])

    def test_recognised_folder_prints_nothing(self):
        self.assertEqual(self.infos_from(self.root), [])

    def test_home_or_drive_root_project_root_prints_one_info(self):
        for risky in (Path.home(), Path(self.tmp.anchor)):
            _isolation.recognise_folders(self.data, self.root, risky)
            lines = [l for l in self.infos_from(self.root) if l.startswith("project root")]
            self.assertEqual(len(lines), 1, risky)
            self.assertIn("every folder counts as a recognised", lines[0])
        _isolation.recognise_folders(self.data, self.root)

    def run_doctor(self, folder):
        out = io.StringIO()
        old = os.getcwd()
        os.chdir(folder)
        saved = os.environ.get("VAULT_DATA")
        os.environ["VAULT_DATA"] = str(self.data)
        try:
            with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as raised:
                self.onboarding.cmd_doctor(self.onboarding.argparse.Namespace(
                    data=str(self.data), live=False))
        finally:
            os.chdir(old)
            if saved is None:
                os.environ.pop("VAULT_DATA", None)
            else:
                os.environ["VAULT_DATA"] = saved
        return raised.exception.code, out.getvalue().splitlines()

    def test_doctor_prints_the_info_and_keeps_its_exit_code(self):
        code_in, lines_in = self.run_doctor(self.root)
        code_out, lines_out = self.run_doctor(self.outside)
        mine = [l for l in lines_out if "not a recognised project folder" in l]
        self.assertEqual(len(mine), 1)
        self.assertTrue(mine[0].startswith("INFO"))
        self.assertFalse([l for l in lines_in if "not a recognised project folder" in l])
        self.assertEqual(code_in, code_out)


class TestHooksSilentOnBadStdinWhenLayerOff(unittest.TestCase):
    """The gate runs after stdin is parsed (it needs `cwd`). With the layer off
    (VAULT_ORCH=off or the memory profile) a hook must still exit 0 without output on
    empty, non-JSON or non-object stdin, exactly as before the gate existed; the Codex
    subagent-log keeps printing `{}`."""

    HOOKS = ([(CLAUDE_HOOKS, n) for n in (
        "agent-guard", "budget-guard", "context-warn", "delegation-warn",
        "permission-request", "read-guard", "subagent-log", "orchestration-context")]
        + [(TOOLS / "codex-hooks", n) for n in (
            "agent-guard", "context-warn", "delegation-warn", "subagent-log",
            "orchestration-context")])
    STDINS = {"empty": "", "garbage": "not json {{", "list": "[1, 2]"}

    def setUp(self):
        self.tmp = _real(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.data = self.tmp / "data"
        (self.data / ".graph").mkdir(parents=True)

    def run_hook(self, folder, name, stdin, mode):
        env = {k: v for k, v in os.environ.items()
               if k not in ("VAULT_DATA", "VAULT_HOME", "VAULT_ORCH", "CLAUDE_PROJECT_DIR")}
        env.update({"VAULT_DATA": str(self.data), "HOME": str(self.tmp),
                    "USERPROFILE": str(self.tmp)})
        profile = "full"
        if mode == "off":
            env["VAULT_ORCH"] = "off"
        else:
            profile = "memory"
        (self.data / "vault.config.json").write_text(
            json.dumps({"profile": profile}), encoding="utf-8")
        return subprocess.run([sys.executable, "-I", str(folder / f"{name}.py")], input=stdin,
                              capture_output=True, text=True, env=env, timeout=60,
                              cwd=str(self.tmp))

    def test_all_hooks_all_bad_stdins_both_off_modes(self):
        for folder, name in self.HOOKS:
            for sname, stdin in self.STDINS.items():
                for mode in ("off", "memory"):
                    label = f"{folder.name}/{name} stdin={sname} mode={mode}"
                    with self.subTest(label):
                        proc = self.run_hook(folder, name, stdin, mode)
                        expected = "{}" if (folder.name == "codex-hooks"
                                            and name == "subagent-log") else ""
                        self.assertEqual(proc.returncode, 0, proc.stderr)
                        self.assertEqual(proc.stdout.strip(), expected)
                        self.assertEqual(proc.stderr.strip(), "")


if __name__ == "__main__":
    unittest.main()
