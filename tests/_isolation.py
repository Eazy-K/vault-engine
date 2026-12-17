"""Keep hook/CLI tests away from the real vault data dir and the agent session.

The hooks append to `<data>/.graph/usage.log`, where <data> comes from
VAULT_DATA, then VAULT_HOME. CLAUDE_PROJECT_DIR is what a Claude session
exports for the folder it started in; the folder-scope gate reads it first, so
a test run inside an agent session would otherwise differ from CI. Importing
this module removes all three from os.environ, so every subprocess copy of the
environment is clean; tests that need a data dir set their own temp dir
explicitly.

`recognise_folders` is the way to make temporary folders count as recognised
project folders for the gate (no escape-hatch variable exists)."""
from __future__ import annotations

import json
import os
from pathlib import Path

VAULT_DATA_VARS = ("VAULT_DATA", "VAULT_HOME", "CLAUDE_PROJECT_DIR")


def scrub_vault_env() -> None:
    for var in VAULT_DATA_VARS:
        os.environ.pop(var, None)


scrub_vault_env()


def recognise_folders(data, *folders) -> None:
    """Write `project_roots` into <data>/.graph/machine.json so every given folder
    (and anything under it) is inside the folder-scope gate. Keeps other keys that
    are already in the file."""
    machine = Path(data) / ".graph" / "machine.json"
    machine.parent.mkdir(parents=True, exist_ok=True)
    try:
        config = json.loads(machine.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        config = {}
    if not isinstance(config, dict):
        config = {}
    config["project_roots"] = [str(Path(f)) for f in folders]
    machine.write_text(json.dumps(config), encoding="utf-8", newline="\n")
