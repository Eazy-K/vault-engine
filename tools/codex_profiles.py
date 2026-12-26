"""Codex worker profile values, shared by tools/codex_worker.py, the Codex agent-guard
hook and `doctor`.

`model` and `model_reasoning_effort` come from the installed profile
(<CODEX_HOME>/agents/<role>.toml, the user may edit it and `update` keeps it), else from
the shipped tools/codex-agents/<role>.toml. Pure standard library with no engine imports:
the hook loads this file by path."""
from __future__ import annotations

import os
import re
from pathlib import Path

KEYS = ("model", "model_reasoning_effort")

# One left-to-right scan, so a quote inside a comment and a # inside a string stay inert.
_TOKEN_RE = re.compile(
    r'''(?P<multi>"""(?:\\.|[^\\])*?"""|\'\'\'.*?\'\'\')'''
    r'''|(?P<open>"""|\'\'\')'''
    r'''|(?P<quoted>"(?:\\[^\n]|[^"\\\n])*"|\'[^\'\n]*\')'''
    r'''|(?P<comment>#[^\n]*)''', re.S)
_QUOTED_RE = re.compile(r'"(?:\\.|[^"\\\n])*"|\'[^\'\n]*\'')
_LINE_RE = re.compile(r"^(\[{1,2}[^\[\]=]+\]{1,2}|[^=\[\]{}]+=\s*\S.*)$")
_VALUE_RE = re.compile(r"^\s*(name|model|model_reasoning_effort)\s*=\s*"
                       r"(?:\"([^\"\n]*)\"|'([^'\n]*)')\s*(?:#.*)?$")


def split_settings(text: str) -> tuple[str, dict[str, str], dict[str, str]]:
    """(instructions, values, lines) of a profile with LF line endings: the root `model`
    and `model_reasoning_effort` lines (KEYS) are taken out of the text; `values` holds
    their strings and `lines` the whole lines. A look-alike line inside a multi-line
    string or a table stays part of the instructions."""
    masked = _TOKEN_RE.sub(
        lambda m: re.sub(r"[^\n]", " ", m.group(0)) if m.group("multi") or m.group("comment")
        else m.group(0), text)
    rest, values, lines, root = [], {}, {}, True
    for line, bare in zip(text.split("\n"), masked.split("\n")):
        root = root and not bare.lstrip().startswith("[")
        match = _VALUE_RE.match(line) if root and bare.strip() else None
        if match and match.group(1) in KEYS:
            values[match.group(1)] = match.group(2) if match.group(2) is not None else match.group(3)
            lines[match.group(1)] = line
        else:
            rest.append(line)
    return "\n".join(rest), values, lines


def keep_changed(shipped: str, installed: str, versions: list[str]) -> str:
    """`shipped` with the installed model and effort kept where the person changed them:
    where they differ from every one of `versions` (the shipped versions the installed
    profile's instructions match)."""
    _, mine, mine_lines = split_settings(installed)
    known = [split_settings(v)[1] for v in versions]
    _, _, new_lines = split_settings(shipped)
    out = shipped
    for key in KEYS:
        if key not in new_lines or any(k.get(key) == mine.get(key) for k in known):
            continue
        kept = mine_lines.get(key)
        out = out.replace(new_lines[key] + "\n", "" if kept is None else kept + "\n", 1)
    return out


def codex_home() -> Path:
    """Same resolution as user_config.codex_home."""
    return Path(os.environ.get("CODEX_HOME", "").strip() or Path.home() / ".codex").expanduser()


def _flatten(match: re.Match) -> str:
    """Empty a multi-line string, drop a comment, keep a one-line string."""
    if match.group("open"):
        raise ValueError("unterminated multi-line string")
    if match.group("multi"):
        return '""'
    return "" if match.group("comment") else match.group(0)


def _parse_minimal(text: str) -> dict:
    """For Python 3.10 (no tomllib): the root string keys the engine uses. Raises ValueError
    on an unterminated string or bracket and on a line that is no TOML statement."""
    out: dict = {}
    depth, root = 0, True
    flat = _TOKEN_RE.sub(_flatten, text)
    for line in flat.split("\n"):
        bare = _QUOTED_RE.sub('""', line).strip()
        if '"' in bare.replace('""', "") or "'" in bare:
            raise ValueError("unterminated string")
        if depth == 0 and bare:
            if not _LINE_RE.match(bare):
                raise ValueError(f"not a TOML statement: {bare[:40]}")
            if bare.startswith("["):
                root = False
            match = _VALUE_RE.match(line) if root else None
            if match:
                out[match.group(1)] = match.group(2) if match.group(2) is not None else match.group(3)
        depth += sum(bare.count(c) for c in "[{") - sum(bare.count(c) for c in "]}")
        if depth < 0:
            raise ValueError("unbalanced bracket")
    if depth:
        raise ValueError("unterminated bracket")
    m = re.search(r'^developer_instructions\s*=\s*"""(.*?)"""', text, re.M | re.S)
    if m:
        body = m.group(1)
        out["developer_instructions"] = body[1:] if body.startswith("\n") else body
    return out


def parse_profile(text: str) -> dict:
    """The profile's TOML as a dict; ValueError when it is invalid."""
    try:
        import tomllib
    except ImportError:
        return _parse_minimal(text)
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(str(exc))


def installed_values(role: str, home: Path | None = None) -> dict[str, str]:
    """The non-empty string KEYS of the installed profile; {} when it is missing,
    unreadable or invalid. Never raises."""
    try:
        path = (home or codex_home()) / "agents" / f"{role}.toml"
        data = parse_profile(path.read_text(encoding="utf-8-sig"))
        return {k: data[k] for k in KEYS if isinstance(data.get(k), str) and data[k].strip()}
    except Exception:
        return {}


def effective(role: str, shipped: dict, home: Path | None = None) -> dict:
    """`shipped` (a parsed profile) with model and effort replaced, key by key, by the
    installed ones. Everything else, developer_instructions included, stays shipped."""
    return {**shipped, **installed_values(role, home)}
