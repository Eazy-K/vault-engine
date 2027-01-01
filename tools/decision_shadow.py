"""Opt-in, local prospective comparison. No inference service or chat-log reader."""
from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
import sys
from contextlib import closing, contextmanager
from datetime import date, datetime, timezone

import decision_memory as dm
import graph as g

CHECKPOINT = 30
LIMIT = 50
METHOD = "term-support-v1"
SCHEMA = """
CREATE TABLE IF NOT EXISTS study (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1), started TEXT, active INTEGER, method TEXT);
CREATE TABLE IF NOT EXISTS forecast (
    id TEXT PRIMARY KEY, fingerprint TEXT UNIQUE, session TEXT, created TEXT,
    question TEXT, baseline TEXT, memory TEXT, sources TEXT);
CREATE TABLE IF NOT EXISTS outcome (
    id TEXT PRIMARY KEY REFERENCES forecast(id), recorded TEXT, choice INTEGER,
    reason TEXT, matches TEXT);
"""


def now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def session_key():
    session = g.detect_agent()[1]
    return digest(session) if session else ""


def location(paths):
    return paths.data / ".graph" / "decision-shadow" / "study.sqlite3"


@contextmanager
def database(paths, *, create=False, write=False):
    file = location(paths)
    folder = file.parent
    ignore = folder / ".gitignore"
    if folder.resolve() != paths.data.resolve() / ".graph" / folder.name:
        raise ValueError("shadow storage must stay inside the local vault")
    if create:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not ignore.exists():
            with ignore.open("x", encoding="ascii") as f:
                f.write("*\n")
    if (ignore.is_symlink() or file.is_symlink() or not ignore.is_file()
            or ignore.read_text(encoding="ascii").strip() != "*"):
        raise ValueError("local shadow directory needs its private Git exclusion")
    mode = "rwc" if create else "rw" if write else "ro"
    with closing(sqlite3.connect(file.as_uri() + "?mode=" + mode, uri=True, timeout=2)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        if create:
            db.executescript(SCHEMA)
        with db:
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db


def state(db):
    study = db.execute("SELECT * FROM study").fetchone()
    if study is None or study["method"] != METHOD:
        raise ValueError("study missing or method changed")
    n = db.execute("SELECT count(choice) FROM outcome").fetchone()[0]
    return {"active": bool(study["active"]) and n < LIMIT, "started": study["started"],
            "method": METHOD, "resolved": n, "checkpoint": CHECKPOINT, "limit": LIMIT}


def pending(db):
    key = session_key()
    if not key:
        return []
    return [r[0] for r in db.execute(
        "SELECT id FROM forecast LEFT JOIN outcome USING(id) "
        "WHERE session=? AND recorded IS NULL ORDER BY created DESC LIMIT 5", (key,))]


def context_hint(paths, task, command):
    try:
        if not location(paths).is_file():
            return ""
        with database(paths) as db:
            if not state(db)["active"]:
                return ""
            ids = pending(db)
    except Exception:  # a foreign or damaged database must never break `context`
        return "<!-- Local shadow study unavailable. Skip recording. -->"
    previous = (" Pending in this session: " + ", ".join(ids) + ".") if ids else ""
    return (f"<!-- Local shadow study. Only for a NEW genuine user choice with an explicit "
            "context --project for that decision. Skip if uncertain. BEFORE asking, "
            'pipe sanitized UTF-8 JSON {"goal":"neutral goal","options":[["A","benefit A"],'
            '["B","benefit B"]],"presentation":["A","B"]} '
            f"to {command} shadow predict {task}-1 (increment suffix). "
            "Take presentation from the outgoing question in order. Send the returned options unchanged. "
            "Skip if unavailable or changed. No history in input, "
            "sensitive data, extra questions, backfills, or reading forecasts. "
            'After explicit reply pipe {"choice":1,"reason":"stated why","matches":[1]} to '
            f"{command} shadow resolve ID. 1-based, 0=other. List only benefits explicitly cited "
            "([] if different). Omit reason and matches when absent. Leave silence pending. "
            f"Never act on or disclose forecasts. Keep study local. Skip on error.{previous} -->")


def clean(value):
    if (not isinstance(value, str) or not 1 <= len(value.strip()) <= 300
            or not value.isprintable() or g.GUARD_IGNORE in value or g.scan_line(value)
            or re.search(r"@|://|[\\/]|\d{7}", value)):
        raise ValueError("use a short sanitized single-line description")
    return " ".join(value.split())


def question(payload):
    if set(payload) not in ({"goal", "options"}, {"goal", "options", "presentation"}):
        raise ValueError("expected goal, options and optional presentation")
    options = payload["options"]
    if (not isinstance(options, list) or not 2 <= len(options) <= 8
            or not all(isinstance(o, list) and len(o) == 2 for o in options)):
        raise ValueError("provide 2 to 8 [label, benefit] pairs")
    pairs = [[clean(label), clean(benefit)] for label, benefit in options]
    if len({g.normalize_token(label) for label, _ in pairs}) != len(pairs):
        raise ValueError("use distinct option labels")
    if len({g.normalize_token(reason) for _, reason in pairs}) != len(pairs):
        raise ValueError("use distinct benefits for blind scoring")
    case = {"goal": clean(payload["goal"]), "options": pairs}
    if "presentation" in payload:
        labels = [label for label, _ in pairs]
        if payload["presentation"] != labels or [label for label, _ in options] != labels:
            raise ValueError("presentation must match every option label exactly and in order")
        case["input_status"] = "validated"
    else:
        case["input_status"] = "unverified"
    return case


def support(text, words):
    tokens = dm.terms(text)
    return sum(.5 if w.startswith("~") else 1 for w in sorted(tokens & words)) / math.sqrt(
        max(1, len(tokens)))


def predict(case, records=()):
    """Same lexical rule in each arm. Ties use labels, never presentation order."""
    goal = dm.terms(case["goal"])
    options = case["options"]
    scores = []
    for label, benefit in options:
        text = label + " " + benefit
        score = support(text, goal)
        for rank, record in enumerate(records, 1):
            positive = dm.terms(record.choice + " " + record.reason + " " + record.goal)
            negative = dm.terms(record.rejected)
            # A journal clause can include both the chosen and rejected alternatives.
            score += (support(text, positive - negative) - support(text, negative - positive)) / rank
        scores.append(score)
    order = sorted(range(len(scores)), key=lambda i: (-scores[i], digest(options[i][0])))
    first, second = order[:2]
    gap = scores[first] - scores[second]
    return {"choice": first + 1, "reason": options[first][1],
            "confidence": "tie" if gap == 0 else "weak" if gap < .5 else "strong",
            "scores": [round(s, 5) for s in scores]}


def forecast(db, paths, key, payload):
    study = state(db)
    if not study["active"]:
        raise ValueError("study inactive")
    case = question(payload)
    task = key.split("-")[0]
    events = [e for e in g.read_usage(paths) if e.get("task") == task]
    contexts = [e for e in events if e.get("event") == "context"]
    if (len(contexts) != 1 or any(e.get("event") == "reinforce" for e in events)
            or datetime.fromisoformat(contexts[0]["ts"]).astimezone()
            < datetime.fromisoformat(study["started"]).replace(microsecond=0)):
        raise ValueError("use a new open context task from this study")
    project = contexts[0].get("project")
    validated = case["input_status"] == "validated"
    if validated and (contexts[0].get("project_source") != "flag" or not g._valid_project_name(project)):
        raise ValueError("pin the decision project with context --project or skip recording")
    labels = sorted(g.normalize_token(label) for label, _ in case["options"])
    fingerprint = digest(json.dumps([project, g.normalize_token(case["goal"]), labels]))
    if db.execute("SELECT 1 FROM forecast WHERE id=? OR fingerprint=?", (key, fingerprint)).fetchone():
        raise ValueError("already recorded; first forecast is final")
    baseline = predict(case)
    selected = []
    if validated:
        records = dm.collect(dm.current_notes(paths.data, project=project), date.today(),
                             g.runtime_profile(paths.data) == "memory")
        query = case["goal"] + " " + " ".join(label for label, _ in case["options"])
        selected = dm.rank([r for r in records if r.evidence != "inferred"], query, project, 3)
    memory = predict(case, selected)
    sources = [(r.source, r.line, r.date, r.evidence) for r in selected]
    db.execute("INSERT INTO forecast VALUES (?,?,?,?,?,?,?,?)",
               (key, fingerprint, session_key(), now(), json.dumps(case), json.dumps(baseline),
                json.dumps(memory), json.dumps(sources)))
    result = {"sealed": key}
    if validated:
        result["options"] = [label for label, _ in case["options"]]
    return result


def resolve(db, key, payload):
    if not state(db)["active"]:
        raise ValueError("study inactive")
    row = db.execute("SELECT question,created FROM forecast WHERE id=?", (key,)).fetchone()
    if row is None or db.execute("SELECT 1 FROM outcome WHERE id=?", (key,)).fetchone():
        raise ValueError("expected a pending forecast")
    stamp = now()
    if stamp <= row["created"]:
        raise ValueError("check local clock before recording outcome")
    size = len(json.loads(row["question"])["options"])
    choice = payload.get("choice")
    if set(payload) not in ({"choice"}, {"choice", "reason", "matches"}):
        raise ValueError("provide choice, optionally with stated reason and matches")
    if type(choice) is not int or not 0 <= choice <= size:
        raise ValueError("choice must be 1-based or 0 for another explicit choice")
    reason = matches = None
    if "reason" in payload:
        reason = clean(payload["reason"])
        indices = payload["matches"]
        if (not isinstance(indices, list) or any(type(i) is not int or not 1 <= i <= size
                                                 for i in indices) or len(indices) != len(set(indices))):
            raise ValueError("matches must list the 1-based benefits the user explicitly cited")
        matches = json.dumps(indices)
    db.execute("INSERT INTO outcome VALUES (?,?,?,?,?)", (key, stamp, choice, reason, matches))
    n = state(db)["resolved"]
    result = {"recorded": key}
    if n in (CHECKPOINT, LIMIT):
        result["checkpoint"] = n
        result["instruction"] = "Review shadow status locally and report aggregate counts only."
    return result


def totals(rows):
    result = {"n": len(rows), "with_reason": 0, "other": 0, "with_sources": 0,
              "memory_only_correct": 0, "baseline_only_correct": 0}
    arms = ("baseline", "memory")
    for arm in arms:
        result[arm] = {"correct": 0, "reason": 0, "both": 0, "confidence": {}}
    for row in rows:
        matches = json.loads(row["matches"]) if row["matches"] is not None else None
        result["with_reason"] += matches is not None
        result["other"] += row["choice"] == 0
        result["with_sources"] += bool(json.loads(row["sources"]))
        right = {}
        for arm in arms:
            p = json.loads(row[arm])
            counts = result[arm]
            right[arm] = p["choice"] == row["choice"]
            why = matches is not None and p["choice"] in matches
            counts["correct"] += right[arm]
            counts["reason"] += why
            counts["both"] += right[arm] and why
            band = counts["confidence"].setdefault(p["confidence"], {"n": 0, "correct": 0})
            band["n"] += 1
            band["correct"] += right[arm]
        for arm, other in (arms, arms[::-1]):
            result[arm + "_only_correct"] += right[arm] and not right[other]
    return result


def report(db):
    result = state(db)
    result["pending"] = db.execute(
        "SELECT count(*) FROM forecast LEFT JOIN outcome USING(id) WHERE recorded IS NULL").fetchone()[0]
    rows = db.execute("SELECT question,baseline,memory,sources,choice,matches FROM outcome "
                      "JOIN forecast USING(id) ORDER BY outcome.rowid")
    # Only pre-validation seals lack the marker. Never infer validation for old records.
    legacy, validated = [], []
    result["unverified"] = 0
    for row in rows:
        case = json.loads(row["question"])
        if "input_status" not in case:
            legacy.append(row)
        elif case["input_status"] == "validated":
            validated.append(row)
        else:
            result["unverified"] += 1
    result["results"] = totals(legacy)
    result["validated"] = totals(validated)
    if len(legacy) >= CHECKPOINT:
        result["first_30"] = totals(legacy[:CHECKPOINT])
    if len(validated) >= CHECKPOINT:
        result["validated_first_30"] = totals(validated[:CHECKPOINT])
    return result


def execute(paths, action, key=None, payload=None):
    if action == "status" and not location(paths).exists():
        return {"active": False, "resolved": 0, "pending": 0}
    with database(paths, create=action == "start", write=action != "status") as db:
        if action == "start":
            db.execute("INSERT OR IGNORE INTO study VALUES(1,?,1,?)", (now(), METHOD))
            db.execute("UPDATE study SET active=1")
        elif action == "pause":
            db.execute("UPDATE study SET active=0")
        elif action in ("predict", "resolve"):
            if not re.fullmatch(r"[a-f0-9]{6}-[1-9][0-9]?", key or "") or not isinstance(payload, dict):
                raise ValueError("expected task-number and JSON object")
            if action == "predict":
                return forecast(db, paths, key, payload)
            return resolve(db, key, payload)
        return report(db)


def unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate JSON field")
    return fields


def run(args):
    try:
        payload = None
        if args.action in ("predict", "resolve"):
            raw = sys.stdin.buffer.read(8193)
            if len(raw) > 8192:
                raise ValueError("use a short UTF-8 JSON object")
            payload = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique_fields)
        result = execute(g.default_paths(), args.action, getattr(args, "key", None), payload)
        print(json.dumps(result, indent=2))
    except (OSError, sqlite3.Error, UnicodeError, json.JSONDecodeError, KeyError) as exc:
        raise SystemExit("shadow unavailable or invalid input; check local storage and UTF-8 JSON") from exc
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc


def register(sub):
    parser = sub.add_parser("shadow", help="local prospective decision comparison")
    parser.set_defaults(func=run)
    actions = parser.add_subparsers(dest="action", required=True)
    for action in ("start", "pause", "status"):
        actions.add_parser(action)
    for action in ("predict", "resolve"):
        cmd = actions.add_parser(action, help="read a sanitized JSON object from stdin")
        cmd.add_argument("key", help="context task id with a decision suffix, e.g. abc123-1")
