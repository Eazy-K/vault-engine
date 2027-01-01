"""Extract dated evidence on demand. No model calls, saved preferences or usage log."""
from __future__ import annotations

import io
import json
import math
import re
import stat
import subprocess
import zipfile
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from pathlib import Path, PurePosixPath

import graph as g


@dataclass(frozen=True)
class Decision:
    date: str
    source: str
    line: int
    scope: str
    evidence: str
    choice: str
    rejected: str = ""
    reason: str = ""
    goal: str = ""
    exceptions: str = ""
    status: str = ""
    title: str = ""


DAY = re.compile(r"(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)")
ACTION = re.compile(
    r"\b(chose|selected|decided|rejected|preferred|approved|declined|opted for|"
    r"secti[km]?|tercih etti[km]?|karar verdi[km]?|reddetti[km]?|onayladi[km]?|"
    r"istedi[km]?|vazgecti[km]?|kabul etti[km]?|kaldirdi[km]?|birakti[km]?)\b")
USER = re.compile(r"\b(the user|user|kullanici|kullanicinin)\b")
LABEL = re.compile(r"\b(user decision|kullanici karari|kullanici secimi|kullanici tercihi)\b")
PENDING = re.compile(r"\b(proposed|pending|undecided|open decision|onerildi|onaysiz|"
                     r"bekliyor|bekleniyor|acik karar|karar vermedi|acik fikirler|"
                     r"sonra konusulacak|eski karar|superseded)\b")
FIRST_PERSON = re.compile(r"\b(i (choose|prefer|want|decided|reject)|sectim|istiyorum|"
                          r"tercih ediyorum|karar verdim|istemiyorum|reddettim)\b")
SIGNALS = {
    "reason": r"\b(because|reason|rationale|cunku|gerekce\w*|nedeni|diye|\w+dig[iu] icin|\w+tigi icin)\b",
    "goal": r"\b(goal|aim|in order to|hedef\w*|amac\w*)\b",
    "exceptions": r"\b(except|unless|only if|exception|istisna\w*|haric|disinda|yalnizca)\b",
    "rejected": r"\b(rejected|declined|instead of|yerine|reddetti\w*|reddedildi|vazgecti\w*)\b",
}
HEADINGS = {
    "choice": ("decision", "decisions", "karar", "kararlar", "secim"),
    "reason": ("rationale", "reason", "reasons", "gerekce", "gerekceler", "neden"),
    "rejected": ("rejected", "reddedilen", "alternatifler (reddedilen)", "alternatives (rejected)"),
    "goal": ("goal", "goals", "objective", "amac", "hedef", "hedefler"),
    "exceptions": ("exception", "exceptions", "istisna", "istisnalar"),
    "scope": ("scope", "kapsam"),
}


def valid_day(text):
    match = DAY.search(text)
    if match:
        try:
            return date.fromisoformat(match.group()).isoformat()
        except ValueError:
            pass
    return ""


def details(text):
    """Keep source clauses verbatim. Missing evidence is not a negative answer."""
    clauses = re.split(r"(?<=[.!?;])\s+|\s+→\s+", text)
    return {key: " ".join(c for c in clauses if re.search(pattern, g.normalize_token(c)))
            for key, pattern in SIGNALS.items()}


def content_lines(text):
    _, body = g.parse_frontmatter(text)
    offset = text.count("\n") - body.count("\n")
    fence = None
    for n, line in enumerate(body.splitlines(), offset + 1):
        line = line.strip()
        if line.startswith(("~~~", chr(96) * 3)):
            if fence is None:
                fence = line[:3]
            elif line.startswith(fence):
                fence = None
            continue
        if not fence and line and not line.startswith(("<!--", "|", ">", "~~")):
            yield n, re.sub(r"^(?:[-*+]|\d+[.)])\s+", "", line).replace("**", "")


def extract(source, text):
    """Accepted ADR sections stay together. Journal entries never inherit ADR fields."""
    lines = list(content_lines(text))
    meta, _ = g.parse_frontmatter(text)
    note_day = day = valid_day(str(meta.get("date", "")))
    status = str(meta.get("status", ""))
    scope = source
    adr = source.startswith("decisions/") or meta.get("type") == "adr"
    section = ""
    title = ""
    user_section = False
    parts = {}
    for n, line in lines:
        norm = g.normalize_token(line)
        if line.startswith("#"):
            if line.startswith("# "):
                title = line[2:].strip()
            if adr and line.startswith("###") and section:
                parts.setdefault(section, []).append((n, line.lstrip("# ")))
                continue
            heading = norm.lstrip("# ").strip()
            section = next((key for key, names in HEADINGS.items()
                            if any(heading == s or heading.startswith(s + " ") for s in names)), "")
            if not adr:
                day = valid_day(line) or note_day
                user_section = bool(re.match(r"(kararlar \(kullanici\)|user decisions)", heading))
            continue
        if re.match(r"^(tarih|date)(?:\s*:|\s+\d{4}-)", norm):
            note_day = day = valid_day(line)
            continue
        if adr and not section and re.match(r"^(durum|status)(?:\s*:|\s+)", norm):
            status = re.split(r"[:\s]+", line, maxsplit=1)[1]
            continue
        if adr:
            if section:
                parts.setdefault(section, []).append((n, line))
            elif re.search(SIGNALS["goal"], norm) and not parts.get("choice"):
                parts.setdefault("goal", []).append((n, line))
            continue
        entry_day = valid_day(line) or day
        if not entry_day or PENDING.search(norm) or line.startswith("~~"):
            continue
        # A long daily log may contain several independent events. Keep the
        # decision and its immediate explanation, not the entire day's log.
        sentences = re.split(r"(?<=[.!?])\s+(?=[A-ZÇİŞÜÖĞ])", line)
        for j, sentence in enumerate(sentences):
            s = g.normalize_token(sentence)
            if sentence.endswith("?") or PENDING.search(s):
                continue
            action = ACTION.search(s)
            explicit = LABEL.search(s) or (USER.search(s) and action) or (user_section and j == 0)
            if not explicit and not action and not re.search(r"\b(karar|decision)\s*:", s):
                continue
            stamp = valid_day(sentence) or entry_day
            if j + 1 < len(sentences) and re.match(
                    r"^(because|reason|goal|except|gerekce|cunku|hedef|istisna|amac|yalnizca)\b",
                    g.normalize_token(sentences[j + 1])):
                sentence += " " + sentences[j + 1]
            yield Decision(stamp, source, n, scope, "reported_user" if explicit else "inferred",
                           sentence, **details(sentence))
    if not adr or not day or not parts.get("choice"):
        return
    state = g.normalize_token(status)
    if not re.match(r"^(accepted|kabul edildi|approved|onaylandi)\b", state):
        return
    if re.search(r"\b(superseded|revoked|withdrawn|iptal|yururlukten|degistirildi|degisti)\b", state):
        return
    fields = {key: " ".join(v for _, v in values) for key, values in parts.items()}
    for key, value in details(fields["choice"]).items():
        fields.setdefault(key, value)
    yield Decision(day, source, parts["choice"][0][0], fields.pop("scope", scope),
                   "recorded", status=status, title=title, **fields)


def conversation(path):
    """Only explicitly supplied exports, never automatic transcript discovery."""
    for n, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            raise ValueError(f"invalid conversation JSON on line {n}") from None
        if not isinstance(row, dict):
            continue
        item = row.get("payload", row.get("message", row))
        if not isinstance(item, dict) or item.get("role") != "user":
            continue
        day = valid_day(str(row.get("date") or row.get("timestamp") or ""))
        text = item.get("content")
        if isinstance(text, list):
            text = " ".join(p["text"] for p in text if isinstance(p, dict)
                            and p.get("type") in ("text", "input_text") and isinstance(p.get("text"), str))
        if day and isinstance(text, str) and FIRST_PERSON.search(g.normalize_token(text)):
            if not text.rstrip().endswith("?"):
                yield Decision(day, path.name, n, path.name, "user", text, **details(text))


def terms(text):
    words = set()
    for w in g.tokenize(re.sub(r"https?://\S+", "", text)):
        stem = g.stem_token(w)
        if (w in g.STOPWORDS or w.isdigit() or len(w) < 2
                or stem in {"karar", "decision", "kullanic", "user"}):
            continue
        words.add(stem)
        # A lower-weight prefix helps when stacked inflections defeat stemming.
        if len(w) >= 6:
            words.add("~" + w[:6])
    return words


def in_scope(source, project):
    return not project or not source.startswith("projects/") or source.startswith(f"projects/{project}/")


def rank(records, query, project=None, limit=3):
    """Rank by discriminative shared words. Project alone cannot create a match."""
    q = terms(query)
    docs = [(r, terms(" ".join((r.title, r.choice, r.reason, r.rejected, r.exceptions, r.goal))))
            for r in records if in_scope(r.source, project)]
    counts = Counter(w for _, words in docs for w in words & q)
    scored = []
    for r, words in docs:
        matched = words & q
        if not matched:
            continue
        in_project = project and r.source.startswith(f"projects/{project}/")
        # A single word in another domain (e.g. "approval") is weak evidence.
        title_hits = q & terms(r.title)
        if project and not in_project and not title_hits and len(query.split()) > 2:
            if sum(not w.startswith("~") for w in matched) < 2:
                continue
        score = sum((.55 if w.startswith("~") else 1) * math.log((len(docs) + 1) / (counts[w] + .5))
                    for w in sorted(matched))
        score /= 1 + len(words) / 90
        score += sum(1.5 for term in title_hits if not term.startswith("~"))
        if in_project:
            score *= 2
        if r.evidence != "inferred":
            score *= 1.7
        # Prefer examples with evidence for both why and what was ruled out.
        score *= 1 + .75 * bool(r.reason) + .75 * bool(r.rejected)
        scored.append((score, r))
    seen = set()
    selected = []
    for _, r in sorted(scored, key=lambda pair: (pair[0], pair[1].date), reverse=True):
        key = g.normalize_token(r.choice)
        if key not in seen:
            seen.add(key)
            selected.append(r)
            if len(selected) == limit:
                break
    return selected


def snapshot(root, before, tz):
    """First-parent history only, with an exclusive local midnight boundary."""
    cutoff = datetime.combine(before, datetime.min.time(), tz) - timedelta(seconds=1)
    git = ["git", "-C", str(root)]
    rev = subprocess.check_output(git + ["rev-list", "--first-parent", "-1",
                                         "--before=" + cutoff.isoformat(), "HEAD"]).decode().strip()
    if not rev:
        raise ValueError("no vault revision before the requested date")
    archive = subprocess.check_output(git + ["archive", "--format=zip", rev, "*.md"])
    with zipfile.ZipFile(io.BytesIO(archive)) as z:
        return rev, {f.filename: z.read(f).decode("utf-8-sig", "replace") for f in z.infolist()
                     if f.filename.endswith(".md") and not stat.S_ISLNK(f.external_attr >> 16)
                     and eligible(f.filename)}


def eligible(name):
    path = PurePosixPath(name)
    return (path.parts[0] in {"projects", "profile", "notes", "decisions", "standards"}
            and not path.name.startswith("_")
            and not set(path.parts[:-1]) & (g.skip_dirs() | {"measurements", "eval", "research"}))


def collect(notes, before=None, memory_only=False):
    for source, text in notes.items():
        if not eligible(source):
            continue
        if memory_only and g.parse_frontmatter(text)[0].get("layer") == "orchestration":
            continue
        for r in extract(source, text):
            if before is not None:
                body = " ".join((r.title, r.choice, r.reason, r.goal, r.rejected, r.exceptions, r.status, r.scope))
                if max([r.date, *DAY.findall(body)]) >= before.isoformat():
                    continue
            yield r


def current_notes(root, *, project=None):
    root = root.resolve()
    notes = {}
    for path in sorted(root.rglob("*.md")):
        source = path.relative_to(root).as_posix()
        if not in_scope(source, project) or not eligible(source):
            continue
        # A file symlink or parent junction can point into another project.
        try:
            target = path.resolve(strict=True)
            actual = target.relative_to(root).as_posix()
        except (OSError, RuntimeError, ValueError):
            continue  # missing, cyclic or outside the vault
        if target.is_file() and in_scope(actual, project) and eligible(actual):
            notes[source] = target.read_text(encoding="utf-8-sig", errors="replace")
    return notes


def run(args):
    root = g.default_paths().data
    rev = None
    if args.before:
        if args.conversation:
            raise SystemExit("historical mode requires versioned notes only")
        try:
            tz = datetime.strptime(args.offset, "%z").tzinfo
            rev, notes = snapshot(root, args.before, tz)
        except (OSError, ValueError, subprocess.CalledProcessError) as exc:
            raise SystemExit(f"cannot read historical snapshot: {exc}") from exc
    else:
        notes = current_notes(root, project=args.project if args.query else None)
    records = list(collect(notes, args.before, g.runtime_profile(root) == "memory"))
    try:
        for path in args.conversation:
            records.extend(conversation(path))
    except (OSError, ValueError) as exc:
        raise SystemExit(f"cannot read conversation: {exc}") from exc
    if args.query:
        records = rank(records, args.query, args.project, args.limit)
    print(json.dumps({"revision": rev, "records": [asdict(r) for r in records]}, ensure_ascii=False, indent=2))


def register(sub):
    parser = sub.add_parser("decisions", help="read local decision evidence without updating the graph")
    parser.add_argument("query", nargs="?", help="rank similar decisions (default: list all)")
    parser.add_argument("--project", help="restrict query to this project and vault-wide notes")
    parser.add_argument("--before", type=date.fromisoformat, help="exclusive date, from Git history")
    parser.add_argument("--offset", default="+00:00", help="UTC offset for midnight, e.g. +03:00")
    parser.add_argument("--conversation", type=Path, action="append", default=[],
                        help="authorized local JSONL export (date, role, content)")
    parser.add_argument("--limit", type=int, choices=range(1, 21), default=3)
    parser.set_defaults(func=run)
