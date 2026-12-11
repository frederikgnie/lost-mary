#!/usr/bin/env python3
"""replay-inflight: how often inflight.py would have spoken, judged on the real transcripts.

Reads Claude Code lead transcripts (read-only) and replays the record lifecycle `inflight.py stop` keeps: a turn
that closes on `IN FLIGHT:` opens a record naming the background launches its IN FLIGHT line mentions, a
`DONE:` / `BLOCKED:` close removes it, and a turn with no closing line keeps it minus the tasks whose
`<task-notification>` has arrived (the payload's `background_tasks` would list them ended). A record still open
when the transcript ends is one a later session in the same repository would be told about at its start - the
notice rate the lead asked for. It is split by what the record holds:

  orphaned  - a task it names never sent a notification: died with its session, or finished unreported
              (DEAD or ENDED at the next start; the case the hook exists for)
  line only - no task id on the line: judged by named paths, branch tips and the stuck-after clock
              (STALLED after 30 min unless a product moved; the case most likely to be noise)
  notified  - every task it names reported back, yet no later turn closed the work

Then each open record is charged once to every later session that started in the same repository within
KEEP_DAYS (the hook tells each reading session once). It also counts the runtime's own
`__orphan_summary__` notifications - Claude Code telling a resumed session that its background tasks did not
finish - which cover part of the same ground.

What it cannot see: output-file mtimes (gone or moved since), so DEAD vs ENDED vs STALLED is not split further;
`background_tasks` (absent from transcripts) - the hook records only the tasks the close names (the IN FLIGHT line
or a `Running:` line), as here, and takes their type from it: a named cloud session or workflow, never told
DEAD by the hook, is counted here as a launch only if the transcript shows it as one; and the session registry
(judging uses it, opening does not).

Not installed: a development tool for this repository, like replay-blocked.py and usage.py.

  python scripts/replay-inflight.py [--since YYYY-MM-DD] [--projects DIR] [--detail]
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any

HERE = Path(__file__).resolve().parent
NOTIFIED = re.compile(r"<task-id>([A-Za-z0-9_-]{1,64})</task-id>")
ORPHAN = "__orphan_summary__"


def load(path: Path, name: str) -> ModuleType:
    """inflight imported by path - registered in sys.modules first, as AGENTS.md requires."""
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise SystemExit(f"replay-inflight: cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


INFLIGHT = load(HERE / "inflight.py", "inflight")


@dataclass
class Session:
    path: Path
    repo: str = ""
    started: float = 0.0
    ended: float = 0.0
    in_flight_closes: int = 0
    open_ids: set[str] | None = None  # None: no record open
    open_line: str = ""
    open_at: float = 0.0
    notified: set[str] = field(default_factory=set)
    orphan_summaries: int = 0


def stamp(record: dict[str, Any]) -> float:
    raw = record.get("timestamp")
    if not isinstance(raw, str):
        return 0.0
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def text_of(record: dict[str, Any]) -> str:
    content = (record.get("message") or {}).get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(b.get("text", "")) for b in content if isinstance(b, dict) and b.get("type") == "text")
    return ""


def is_prompt(record: dict[str, Any]) -> bool:
    """A record that starts a turn: a real user prompt or a harness notification, not a tool result."""
    if record.get("type") != "user" or record.get("isMeta") or "toolUseResult" in record:
        return False
    content = (record.get("message") or {}).get("content")
    if isinstance(content, list):
        return not any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content)
    return isinstance(content, str)


def repo_key(cwd: str, fallback: str) -> str:
    dirs = INFLIGHT.git_dirs(cwd) if cwd else None
    if dirs is not None:
        return str(Path(dirs[1]).resolve()).lower()
    return fallback


def close_turn(session: Session, text: str, launches: set[str], at: float) -> None:
    state = INFLIGHT.closing_state(text) if text else None
    if state == "IN FLIGHT":
        session.in_flight_closes += 1
        paragraph = INFLIGHT.in_flight_paragraph(text)
        claimed = "\n".join([paragraph, *INFLIGHT.resume_lines(text).get("Running", [])])
        named = {i for i in launches if INFLIGHT.names(claimed, i)}
        session.open_ids = named - session.notified
        session.open_line = " ".join(paragraph.splitlines()[0].split())[:160] if paragraph else ""
        session.open_at = at
    elif state in ("DONE", "BLOCKED"):
        session.open_ids = None
    elif session.open_ids is not None and session.open_ids:
        session.open_ids -= session.notified
        if not session.open_ids:
            session.open_ids = None  # every task it named has ended: the hook prunes the record away


def replay(path: Path) -> Session:
    session = Session(path)
    launches: set[str] = set()
    last_text, last_at, cwd = "", 0.0, ""
    with path.open("r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(record, dict):
                continue
            at = stamp(record)
            if at:
                session.started = session.started or at
                session.ended = at
            cwd = cwd or str(record.get("cwd") or "")
            result = record.get("toolUseResult")
            if isinstance(result, dict):
                if isinstance(result.get("backgroundTaskId"), str):
                    launches.add(result["backgroundTaskId"])
                elif result.get("isAsync") is True and isinstance(result.get("agentId"), str):
                    launches.add(result["agentId"])
            if is_prompt(record):
                body = text_of(record)
                if "<task-notification>" in body:
                    ids = set(NOTIFIED.findall(body))
                    session.orphan_summaries += any(i.startswith(ORPHAN) for i in ids) or ORPHAN in body
                    session.notified |= {i for i in ids if not i.startswith(ORPHAN)}
                if last_text:
                    close_turn(session, last_text, launches, last_at)
                last_text = ""
            elif record.get("type") == "assistant":
                text = text_of(record)
                if text.strip():
                    last_text, last_at = text, at
    if last_text:
        close_turn(session, last_text, launches, last_at)
    session.repo = repo_key(cwd, path.parent.name)
    return session


def told_repos(s: Session, by_repo: dict[str, list[Session]], keep: float) -> set[str]:
    """The record's repository, when a later session started there within KEEP_DAYS to be told."""
    later = any(o is not s and s.open_at < o.started <= s.open_at + keep for o in by_repo[s.repo])
    return {s.repo} if later else set()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--since", default="2026-11-10", help="first day of transcripts to read (default: 30 days)")
    parser.add_argument("--projects", default=str(Path.home() / ".claude" / "projects"))
    parser.add_argument("--detail", action="store_true", help="print each record left open")
    args = parser.parse_args()
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if reconfigure is not None:
        reconfigure(encoding="utf-8", errors="replace")
    since = datetime.fromisoformat(args.since).replace(tzinfo=UTC).timestamp()
    sessions: list[Session] = []
    for path in sorted(Path(args.projects).glob("*/*.jsonl")):
        try:
            if path.stat().st_mtime < since:
                continue
            sessions.append(replay(path))
        except OSError as exc:
            print(f"replay-inflight: skipped {path} ({exc})", file=sys.stderr)
    sessions = [s for s in sessions if s.started >= since]
    by_repo: dict[str, list[Session]] = defaultdict(list)
    for s in sessions:
        by_repo[s.repo].append(s)
    kinds: Counter[str] = Counter()
    deliveries: Counter[str] = Counter()
    starts_told: set[Path] = set()
    keep = INFLIGHT.KEEP_DAYS * 86400
    for s in sessions:
        if s.open_ids is None:
            continue
        orphaned = s.open_ids - s.notified
        kind = "orphaned" if orphaned else "line only" if not s.open_ids else "notified"
        kinds[kind] += 1
        later = [o for o in by_repo[s.repo] if o is not s and s.open_at < o.started <= s.open_at + keep]
        deliveries[kind] += len(later)
        starts_told |= {o.path for o in later}
        if args.detail:
            when = datetime.fromtimestamp(s.open_at, UTC).strftime("%Y-%m-%d %H:%MZ")
            print(
                f"{kind:9}  {when}  told to {len(later):3} later sessions  {s.path.parent.name[:40]}/{s.path.stem[:8]}"
            )
            print(f"           {s.open_line}  ids={sorted(orphaned) or sorted(s.open_ids)}")
    closes = sum(s.in_flight_closes for s in sessions)
    in_flight_sessions = sum(1 for s in sessions if s.in_flight_closes)
    print(f"lead transcripts since {args.since}: {len(sessions)} sessions in {len(by_repo)} repositories")
    print(f"IN FLIGHT closes: {closes} in {in_flight_sessions} sessions")
    print(
        f"records left open at the session's end: {sum(kinds.values())} - "
        + ", ".join(f"{k} {kinds[k]}" for k in ("orphaned", "line only", "notified"))
    )
    print(
        f"notice deliveries (each open record once to each later session in its repository within "
        f"{INFLIGHT.KEEP_DAYS} days): {sum(deliveries.values())} - "
        + ", ".join(f"{k} {deliveries[k]}" for k in ("orphaned", "line only", "notified"))
    )
    print(f"  session starts told anything that way: {len(starts_told)} of {len(sessions)}")
    told = sum(1 for s in sessions if s.open_ids and s.open_ids - s.notified and s.repo in told_repos(s, by_repo, keep))
    print(
        f"what inflight.py tells (DEAD / ENDED tasks only, once in all): {told} records, each to one session start"
        f" and one Stop - {told} of {len(sessions)} session starts"
    )
    print(f"runtime __orphan_summary__ notifications seen: {sum(s.orphan_summaries for s in sessions)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
