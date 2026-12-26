"""Worker files: model, effort and turn cap are settings, the rest is instructions."""
from __future__ import annotations

import importlib.util
import io
import os
import sys
import types
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

for _var in ("VAULT_DATA", "VAULT_HOME", "CLAUDE_CONFIG_DIR", "CODEX_HOME"):
    os.environ.pop(_var, None)


def _no_registry(*_args):
    raise OSError("tests never read the real registry")


sys.modules["winreg"] = types.SimpleNamespace(HKEY_CURRENT_USER=None, OpenKey=_no_registry)
TOOLS_DIR = Path(__file__).resolve().parent.parent / "tools"
_spec = importlib.util.spec_from_file_location("graph", TOOLS_DIR / "graph.py")
graph = importlib.util.module_from_spec(_spec)
sys.modules["graph"] = graph
_spec.loader.exec_module(graph)
sys.path.insert(0, str(TOOLS_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import codex_hooks  # noqa: E402
import onboarding  # noqa: E402
import uninstall  # noqa: E402
from _worker_history import HistoryEngine  # noqa: E402

LOW = "tools/claude-agents/worker-low.md"
CODEX_LOW = "tools/codex-agents/worker-low.toml"


class ClaudeWorkers(HistoryEngine):
    def setUp(self):
        super().setUp()
        self.agents = self.tmp / "claude" / "agents"
        self.agents.mkdir(parents=True)
        self.target = self.agents / "worker-low.md"

    def install(self, text: str):
        self.target.write_bytes(text.encode("utf-8"))

    def setup_agents(self) -> str:
        with redirect_stdout(io.StringIO()) as out:
            onboarding._setup_agents_in(self.engine / "tools" / "claude-agents", self.agents,
                                        False, self.data)
        return out.getvalue()

    def read(self) -> str:
        return self.target.read_text(encoding="utf-8")

    def backups(self) -> list:
        return list(self.agents.glob("*.bak*"))

    def test_older_version_with_configured_model_is_refreshed_and_keeps_it(self):
        self.config(models={"worker-low": {"model": "haiku"}})
        self.install(self.old(LOW).replace("model: sonnet", "model: haiku"))
        self.assertIn("worker-low.md",
                      onboarding.refreshable_claude_agents(self.agents, self.data))
        self.setup_agents()
        self.assertEqual(self.read(), self.current[LOW].replace("model: sonnet", "model: haiku"))
        self.assertEqual(self.backups(), [])

    def test_edited_instructions_are_kept_byte_for_byte(self):
        mine = (self.current[LOW] + "my rule\n").replace("\n", "\r\n").encode("utf-8")
        self.target.write_bytes(mine)
        self.setup_agents()
        self.assertEqual(self.target.read_bytes(), mine)
        self.assertEqual(onboarding.edited_claude_agents(self.agents, self.data),
                         ["worker-low.md"])

    def test_settings_only_difference_is_up_to_date_and_a_second_run_writes_nothing(self):
        self.config(models={"worker-low": {"model": "haiku", "effort": "medium"}})
        self.setup_agents()
        before = {p.name: p.stat().st_mtime_ns for p in self.agents.iterdir()}
        with mock.patch.object(onboarding.subprocess, "run",
                               side_effect=AssertionError("no git when nothing differs")):
            self.assertEqual(onboarding.stale_claude_agents(self.agents, self.data), [])
            self.assertEqual(onboarding.edited_claude_agents(self.agents, self.data), [])
            out = self.setup_agents()
        self.assertNotIn("updated", out)
        self.assertEqual({p.name: p.stat().st_mtime_ns for p in self.agents.iterdir()}, before)
        import models
        self.assertFalse(models._apply_worker_md(
            models.mc.load_layered(self.data / "vault.config.json", self.data / "no")[0],
            "worker-low", self.agents, self.data))

    def test_hand_set_model_gives_way_to_the_config_with_a_backup_and_a_message(self):
        hand = self.current[LOW].replace("model: sonnet", "model: opus")
        self.install(hand)
        out = self.setup_agents()
        self.assertEqual(self.read(), self.current[LOW])
        self.assertEqual([p.read_text(encoding="utf-8") for p in self.backups()], [hand])
        for part in ("worker-low.md", "model opus -> sonnet", "models --worker-low opus",
                     "--this-computer"):
            self.assertIn(part, out)

    def test_changed_shipped_default_is_not_a_hand_edit(self):
        self.config(models={"worker-low": {"model": "haiku"}})
        self.install(self.old(LOW))
        self.setup_agents()
        self.assertEqual(self.backups(), [])

    def test_turn_cap_from_the_config_survives_a_refresh(self):
        self.config(budgets={"roles": {"worker-low": 100}})
        self.install(self.old(LOW))
        self.setup_agents()
        self.assertIn("maxTurns: 150\n", self.read())
        self.assertNotIn("OLD RULE", self.read())

    def test_unknown_agent_file_is_untouched(self):
        other = self.agents / "my-agent.md"
        other.write_bytes(b"mine\r\n")
        self.setup_agents()
        self.assertEqual(other.read_bytes(), b"mine\r\n")
        self.assertNotIn("my-agent.md", onboarding.stale_claude_agents(self.agents, self.data))

    def test_without_history_only_the_current_version_is_the_engines(self):
        self.install(self.old(LOW))
        with mock.patch.object(onboarding, "_shipped_blob_ids", return_value=set()):
            self.assertEqual(onboarding.claude_agent_versions(self.target.read_bytes(),
                                                              "worker-low.md"), [])
            changed = self.current[LOW].replace("model: sonnet", "model: haiku")
            self.assertTrue(onboarding.claude_agent_versions(changed.encode("utf-8"),
                                                             "worker-low.md"))

    def test_uninstall_treats_a_settings_only_change_as_the_engines(self):
        self.install(self.old(LOW).replace("model: sonnet", "model: haiku"))
        (self.agents / "worker-medium.md").write_text("mine\n", encoding="utf-8")
        kept: list[str] = []
        plans = uninstall.plan_claude_files(self.tmp / "claude", kept)
        self.assertEqual([p.path for p in plans], [self.target])
        self.assertEqual(len(kept), 1)


class CodexWorkers(HistoryEngine):
    def setUp(self):
        super().setUp()
        self.agents = self.tmp / "codex" / "agents"
        self.agents.mkdir(parents=True)
        self.source = codex_hooks.AGENTS_DIR / "worker-low.toml"
        self.target = self.agents / "worker-low.toml"
        self.shipped = self.current[CODEX_LOW]

    def state_after_install(self, text: str) -> str:
        self.target.write_bytes(text.encode("utf-8"))
        with mock.patch.object(codex_hooks, "skill_files", return_value=[]):
            codex_hooks._install_agents(self.agents)
        return self.target.read_text(encoding="utf-8")

    def test_changed_model_is_kept_while_instructions_refresh(self):
        old = self.old(CODEX_LOW).replace('model = "gpt-6.1-sol"', 'model = "my-model"')
        expected = self.shipped.replace('model = "gpt-6.1-sol"', 'model = "my-model"')
        self.assertEqual(self.state_after_install(old), expected)
        self.assertEqual(codex_hooks._agent_state(self.source, self.target), "same")

    def test_unchanged_model_follows_a_new_default(self):
        self.source.write_bytes(self.shipped.replace("gpt-6.1-sol", "gpt-next").encode("utf-8"))
        text = self.state_after_install(self.old(CODEX_LOW))
        self.assertIn('model = "gpt-next"', text)
        self.assertNotIn("OLD RULE", text)

    def test_changed_description_is_untouched(self):
        mine = self.old(CODEX_LOW).replace("description = \"", "description = \"Mine. ")
        self.assertEqual(self.state_after_install(mine), mine)
        self.assertEqual(codex_hooks._agent_state(self.source, self.target), "custom")

    def test_model_line_inside_instructions_is_not_a_setting(self):
        head, sep, tail = self.shipped.rpartition('"""')
        mine = f'{head}\nmodel = "x"{sep}{tail}'
        self.assertEqual(self.state_after_install(mine), mine)
        self.assertEqual(codex_hooks._agent_state(self.source, self.target), "custom")


if __name__ == "__main__":
    unittest.main()
