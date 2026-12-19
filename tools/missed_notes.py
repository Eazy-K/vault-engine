"""Missed-notes metric (read-only, measurement only).

Answers "did `context` deliver the notes the work needed?" with two signals:
  1. opened-not-shown: a note the agent opened (``show --body`` or Read) after a
     ``context`` call, that the most recent preceding ``context`` call of that
     transcript did not deliver;
  2. reinforced-not-shown: a note named in ``reinforce --task <id>`` that the
     ``context`` event with the same task id did not deliver.

shown = the context event's ``notes`` + ``core`` (bodies printed). ``omitted`` ids
(listed only by id) count as NOT shown.

What ``scores`` holds (tools/graph.py, cmd_context): one entry per retrieved result,
i.e. every note whose activation passed the threshold plus core notes, in rank
order, whether or not its body fit the budget. So scores = shown + omitted (+ ids
cut by the output cap, which are also in ``omitted``). A note absent from scores
was below the threshold or never reached by spreading; the log cannot tell those
two apart. Categories per missed note, from that context event:
  omitted        in the omitted list (retrieved, cut by the budget or output cap)
  not-retrieved  event has scores and the note is absent (below threshold or no path)
  scored-unshown in scores, not shown, not omitted (should not happen; kept as a check)
  unknown        event has no scores (older events) and the note is not omitted

Context events without a ``core`` field (written before that field existed) are
excluded entirely: core notes were printed but not logged then, so shown is unknowable.
Their reinforced/opened notes count neither as used nor as missed; the counts are reported.

Only counts and note ids leave this module; queries and transcript text never do.
"""
from __future__ import annotations

from collections import Counter

CATEGORIES = ("omitted", "not-retrieved", "scored-unshown", "unknown")


def project_of(note_id: str) -> str:
    """Project folder of a note id: projects/<p>/... and inbox/<p>/... give <p>,
    anything else its first folder (or "(root)" for a top-level note)."""
    parts = note_id.split("/")
    if parts[0] in ("projects", "inbox") and len(parts) > 2:
        return parts[1]
    return parts[0] if len(parts) > 1 else "(root)"


def shown_ids(ctx: dict) -> set[str]:
    return set(ctx.get("notes") or []) | set(ctx.get("core") or [])


def classify(ctx: dict, note_id: str) -> str:
    if note_id in (ctx.get("omitted") or []):
        return "omitted"
    scores = ctx.get("scores")
    if not isinstance(scores, dict) or not scores:
        return "unknown"
    return "scored-unshown" if note_id in scores else "not-retrieved"


def _contexts_by_task(events: list[dict]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for e in events:
        if isinstance(e, dict) and e.get("event") == "context" and e.get("task"):
            out[e["task"]] = e
    return out


def _contexts_by_session(events: list[dict]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for e in events:
        if isinstance(e, dict) and e.get("event") == "context" and e.get("session"):
            out.setdefault(e["session"], []).append(e)
    return out


def _ids(value) -> list[str]:
    return [n for n in value if isinstance(n, str)] if isinstance(value, list) else []


def compute(events: list[dict], sequences: list[dict] | None = None,
            known_ids: set[str] | None = None) -> dict:
    """events: parsed usage.log events (malformed lines already skipped; non-dict
    items are ignored). sequences: usage_metrics.collect(..., with_sequences=True)
    ["sequences"], or None for signal 2 only. known_ids: when given, opened files
    that are not notes (not in the set) are ignored for signal 1."""
    by_task = _contexts_by_task(events)
    by_session = _contexts_by_session(events)

    # Units are (task, note): each is used once and missed or not.
    used: dict[tuple[str, str], dict | None] = {}   # signal 2 denominator
    missed2: dict[tuple[str, str], dict] = {}
    unjoined_reinforce = 0
    excl_reinforced: set[tuple[str, str]] = set()
    excl_opened: set[tuple[str, str]] = set()
    last_rein: dict[str, int] = {}
    task_notes: dict[str, list[str]] = {}
    for i, e in enumerate(events):
        if isinstance(e, dict) and e.get("event") == "reinforce" and e.get("task"):
            last_rein[e["task"]] = i
            task_notes.setdefault(e["task"], []).extend(_ids(e.get("notes")))
    for i, e in enumerate(events):
        if not isinstance(e, dict) or e.get("event") != "reinforce":
            continue
        if e.get("task") and last_rein[e["task"]] != i:
            continue  # several records of one task: evaluated once, with the union of notes
        notes = (list(dict.fromkeys(task_notes[e["task"]])) if e.get("task")
                 else _ids(e.get("notes")))
        ctx = by_task.get(e.get("task")) if e.get("task") else None
        if ctx is None:
            unjoined_reinforce += 1
            continue
        for nid in notes:
            key = (ctx["task"], nid)
            if "core" not in ctx:
                excl_reinforced.add(key)
                continue
            used[key] = ctx
            if nid not in shown_ids(ctx):
                missed2[key] = ctx

    opened: dict[tuple[str, str], dict] = {}        # signal 1 denominator
    missed1: dict[tuple[str, str], dict] = {}
    joined_sessions = unjoinable_sessions = unjoinable_opens = 0
    for seq in sequences or []:
        steps = seq["sequence"]
        main_id = seq["session"].split("/")[0]
        # Task id from the context output when present, else the n-th context call
        # of a main session is the n-th logged context event of that session.
        # Subagent runs only join through the task id.
        session_events = by_session.get(main_id, []) if seq["kind"] == "main" else []
        current, ordinal, joined, unjoined = None, 0, 0, 0
        seen_notes: set[str] = set()
        for kind, value in steps:
            if kind == "context":
                ctx = by_task.get(value) if value else None
                if ctx is None and ordinal < len(session_events):
                    ctx = session_events[ordinal]
                ordinal += 1
                current = ctx
                continue
            if known_ids is not None and value not in known_ids:
                continue
            if value in seen_notes:  # first open per note and transcript
                continue
            seen_notes.add(value)
            if current is None:
                unjoined += 1
                continue
            joined += 1
            key = (current["task"], value)
            if "core" not in current:
                excl_opened.add(key)
                continue
            opened[key] = current
            if value not in shown_ids(current):
                missed1[key] = current
        unjoinable_opens += unjoined
        if joined:
            joined_sessions += 1
        elif unjoined:
            unjoinable_sessions += 1

    union_used = dict(used)
    union_used.update(opened)
    union_missed = dict(missed2)
    union_missed.update(missed1)

    def block(total: dict, missed: dict) -> dict:
        return {"used": len(total), "missed": len(missed),
                "rate": (len(missed) / len(total)) if total else None}

    per_note: dict[str, Counter] = {}
    per_project: dict[str, dict] = {}
    for (task, nid), ctx in union_missed.items():
        per_note.setdefault(nid, Counter())[classify(ctx, nid)] += 1
    for (task, nid) in union_used:
        row = per_project.setdefault(project_of(nid), {"used": 0, "missed": 0})
        row["used"] += 1
        row["missed"] += 1 if (task, nid) in union_missed else 0
    for row in per_project.values():
        row["rate"] = row["missed"] / row["used"] if row["used"] else None
    categories = Counter(classify(c, n) for (_t, n), c in union_missed.items())
    notes_rows = sorted(
        ({"note": nid, "missed": sum(c.values()),
          **{cat: c.get(cat, 0) for cat in CATEGORIES}} for nid, c in per_note.items()),
        key=lambda r: (-r["missed"], r["note"]))
    no_core_events = sum(1 for e in events if isinstance(e, dict)
                         and e.get("event") == "context" and "core" not in e)
    return {
        "excluded_no_core": {"context_events": no_core_events,
                             "reinforced_notes": len(excl_reinforced),
                             "opened_notes": len(excl_opened)},
        "signal_opened_not_shown": {**block(opened, missed1),
                                    "joined_sessions": joined_sessions,
                                    "unjoinable_sessions": unjoinable_sessions,
                                    "unjoinable_opens": unjoinable_opens}
        if sequences is not None else None,
        "signal_reinforced_not_shown": {**block(used, missed2),
                                        "unjoinable_reinforce_events": unjoined_reinforce},
        "union": block(union_used, union_missed),
        "categories": {cat: categories.get(cat, 0) for cat in CATEGORIES},
        "notes": notes_rows,
        "projects": {p: per_project[p] for p in sorted(
            per_project, key=lambda p: (-per_project[p]["missed"], p))},
    }


def _pct(rate) -> str:
    return "-" if rate is None else f"{rate:.0%}"


def format_missed(result: dict, top: int = 10) -> str:
    s1, s2, u = (result["signal_opened_not_shown"], result["signal_reinforced_not_shown"],
                 result["union"])
    out = ["\nmissed notes (needed but not delivered by context; shown = notes + core, "
           "omitted ids count as not shown)"]
    if s1 is None:
        out.append("  opened-not-shown:     not measured (--no-transcripts)")
    else:
        out.append(f"  opened-not-shown:     {s1['missed']}/{s1['used']} ({_pct(s1['rate'])}) "
                   f"[{s1['joined_sessions']} sessions joined, {s1['unjoinable_sessions']} "
                   f"unjoinable ({s1['unjoinable_opens']} opens)]")
    out.append(f"  reinforced-not-shown: {s2['missed']}/{s2['used']} ({_pct(s2['rate'])}) "
               f"[{s2['unjoinable_reinforce_events']} reinforce events without a context "
               "event for their task]")
    out.append(f"  union (miss rate):    {u['missed']}/{u['used']} ({_pct(u['rate'])})")
    x = result["excluded_no_core"]
    out.append(f"  {x['context_events']} context events without core field skipped, "
               f"{x['reinforced_notes']} reinforced / {x['opened_notes']} opened notes excluded")
    c = result["categories"]
    out.append("  by cause: " + ", ".join(f"{k} {c[k]}" for k in CATEGORIES))
    out.append("  (omitted = retrieved but cut by budget/cap; not-retrieved = absent from the "
               "logged scores, i.e. below the threshold or no path - the log cannot split "
               "those; unknown = event has no scores)")
    if result["notes"]:
        out.append(f"most missed (top {top})")
        out.append(f"{'note':<46}{'missed':>7}{'omitted':>9}{'not-retr':>9}{'scored':>7}{'unknown':>8}")
        for r in result["notes"][:top]:
            out.append(f"{r['note'][:45]:<46}{r['missed']:>7}{r['omitted']:>9}"
                       f"{r['not-retrieved']:>9}{r['scored-unshown']:>7}{r['unknown']:>8}")
    if result["projects"]:
        out.append("by project (note's project folder; used = union)")
        out.append(f"{'project':<34}{'missed':>7}{'used':>6}{'rate':>6}")
        for name, r in result["projects"].items():
            out.append(f"{name[:33]:<34}{r['missed']:>7}{r['used']:>6}{_pct(r['rate']):>6}")
    return "\n".join(out)
