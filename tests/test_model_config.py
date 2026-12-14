"""Tests for tools/model_config.py: model ranking and the vault.config.json +
machine.json config layering shared by `graph.py models`, doctor and
agent-guard.py. Standard library `unittest` only; no real files are touched.
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parent.parent / "tools"
sys.path.insert(0, str(TOOLS_DIR))
import model_config as mc  # noqa: E402


class TestRanking(unittest.TestCase):
    def test_ranking_order(self):
        self.assertLess(mc.rank("haiku"), mc.rank("sonnet"))
        self.assertLess(mc.rank("sonnet"), mc.rank("opus"))

    def test_unknown_model_ranks_none(self):
        self.assertIsNone(mc.rank("gpt-5"))
        self.assertIsNone(mc.rank(None))
        self.assertIsNone(mc.rank(123))

    def test_case_insensitive(self):
        self.assertEqual(mc.rank("Opus"), mc.rank("opus"))

    def test_variant_suffix_ignored_in_rank(self):
        self.assertEqual(mc.rank("opus[1m]"), mc.rank("opus"))
        self.assertEqual(mc.rank(" Opus[1M] "), mc.rank("opus"))
        self.assertIsNone(mc.rank("[1m]"))

    def test_configured_model_defaults_and_layered(self):
        self.assertEqual(mc.configured_model("worker-low"), "sonnet")
        eff = {"worker-low": {"model": "haiku", "effort": "low"}}
        self.assertEqual(mc.configured_model("worker-low", eff), "haiku")

    def test_worker_roles_with_defaults(self):
        self.assertEqual(mc.WORKER_ROLES, ("worker-low", "worker-medium", "worker-verify"))
        self.assertEqual(mc.DESIGN_WORKER_ROLES, ("worker-design", "worker-design-verify"))
        self.assertEqual(mc.VIEWER_ROLES, ("worker-viewer",))
        self.assertEqual(mc.ADVISOR_ROLES, ("worker-advisor",))
        self.assertEqual(mc.CLAUDE_WORKER_ROLES,
                         mc.WORKER_ROLES + mc.DESIGN_WORKER_ROLES + mc.VIEWER_ROLES + mc.ADVISOR_ROLES)
        self.assertEqual(mc.DEFAULT_MODELS["worker-advisor"], {"model": "fable", "effort": "medium"})
        self.assertEqual(mc.DEFAULT_MODELS["worker-viewer"], {"model": "opus", "effort": "medium"})
        for role in mc.CLAUDE_WORKER_ROLES:
            self.assertIn(role, mc.ROLES)
            self.assertIn(role, mc.DEFAULT_MODELS)
        self.assertEqual(mc.DEFAULT_MODELS["worker-verify"], {"model": "sonnet", "effort": "medium"})

    def test_design_roles_default_to_opus(self):
        self.assertEqual(mc.DEFAULT_MODELS["worker-design"], {"model": "opus", "effort": "high"})
        self.assertEqual(mc.DEFAULT_MODELS["worker-design-verify"],
                         {"model": "opus", "effort": "medium"})
        self.assertEqual(mc.configured_model("worker-design"), "opus")

    def test_design_roles_layered_from_config(self):
        import shutil
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        (tmp / "shared.json").write_text(json.dumps(
            {"models": {"worker-design": {"effort": "max"}}}), encoding="utf-8")
        effective, sources = mc.load_layered(tmp / "shared.json", tmp / "machine.json")
        self.assertEqual(effective["worker-design"], {"model": "opus", "effort": "max"})
        self.assertEqual(sources["worker-design"]["effort"], "vault.config.json")
        self.assertEqual(sources["worker-design-verify"]["model"], "default")

    def test_readonly_roles_defaults_tolerate_none(self):
        self.assertEqual(mc.READONLY_AGENT_ROLES, ("explore", "plan", "claude-code-guide"))
        self.assertEqual(mc.READONLY_AGENT_NAMES["explore"], "Explore")
        self.assertEqual(mc.configured_model("explore"), "haiku")
        self.assertIsNone(mc.configured_model("plan"))
        self.assertIsNone(mc.configured_model("claude-code-guide"))


class TestLayering(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.shared = self.tmp / "vault.config.json"
        self.machine = self.tmp / "machine.json"

    def test_no_files_returns_builtin_defaults(self):
        effective, sources = mc.load_layered(self.shared, self.machine)
        self.assertEqual(effective, mc.DEFAULT_MODELS)
        for role in mc.ROLES:
            self.assertEqual(sources[role], {"model": "default", "effort": "default"})

    def test_no_models_key_returns_builtin_defaults(self):
        self.shared.write_text(json.dumps({"schema": 1}), encoding="utf-8")
        effective, _ = mc.load_layered(self.shared, self.machine)
        self.assertEqual(effective, mc.DEFAULT_MODELS)

    def test_shared_overrides_default(self):
        self.shared.write_text(
            json.dumps({"models": {"orchestrator": {"model": "sonnet"}}}), encoding="utf-8")
        effective, sources = mc.load_layered(self.shared, self.machine)
        self.assertEqual(effective["orchestrator"]["model"], "sonnet")
        self.assertEqual(effective["orchestrator"]["effort"], "medium")  # untouched default
        self.assertEqual(sources["orchestrator"]["model"], "vault.config.json")
        self.assertEqual(sources["orchestrator"]["effort"], "default")

    def test_machine_overrides_shared_per_key(self):
        self.shared.write_text(
            json.dumps({"models": {"orchestrator": {"model": "sonnet", "effort": "high"}}}),
            encoding="utf-8")
        self.machine.write_text(
            json.dumps({"models": {"orchestrator": {"model": "opus"}}}), encoding="utf-8")
        effective, sources = mc.load_layered(self.shared, self.machine)
        self.assertEqual(effective["orchestrator"]["model"], "opus")  # machine wins
        self.assertEqual(effective["orchestrator"]["effort"], "high")  # shared value kept
        self.assertEqual(sources["orchestrator"]["model"], "machine.json")
        self.assertEqual(sources["orchestrator"]["effort"], "vault.config.json")

    def test_invalid_json_falls_back_to_defaults(self):
        self.shared.write_text("not json", encoding="utf-8")
        effective, _ = mc.load_layered(self.shared, self.machine)
        self.assertEqual(effective, mc.DEFAULT_MODELS)

    def test_unknown_role_is_ignored(self):
        self.shared.write_text(
            json.dumps({"models": {"nonsense-role": {"model": "opus"}}}), encoding="utf-8")
        effective, _ = mc.load_layered(self.shared, self.machine)
        self.assertEqual(effective, mc.DEFAULT_MODELS)



class TestReadonlyRoleLayering(unittest.TestCase):
    def test_override_explore_and_set_plan(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, ignore_errors=True))
        shared = tmp / "vault.config.json"
        shared.write_text(json.dumps({"models": {"explore": {"model": "sonnet"},
                                                  "plan": {"model": "opus"}}}), encoding="utf-8")
        effective, sources = mc.load_layered(shared, tmp / "machine.json")
        self.assertEqual(effective["explore"]["model"], "sonnet")
        self.assertEqual(effective["plan"]["model"], "opus")
        self.assertIsNone(effective["claude-code-guide"]["model"])
        self.assertEqual(sources["explore"]["model"], "vault.config.json")


if __name__ == "__main__":
    unittest.main()
