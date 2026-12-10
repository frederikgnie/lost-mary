#!/usr/bin/env python3
"""trail: the decision trail of a lead session, extracted from its transcript - nothing to write by hand.

Why this exists
---------------
The ledger (`ledger.py`) records *what* each agent edited and ran. A session taking over another's work also
needs *why*: on 2026-12-10 one had to read a 15 MB transcript to reconstruct it. Lauren Tan's answer
(pstack `show-me-your-work`) is a log the lead writes at every decision, audited against the transcript. Here
the transcript is read instead, the way the ledger reads it: the decisions a lead takes already show there, as
text it writes anyway (`Assumption:`, `Done means:`, the closing line, "dropping", "instead of", "the reviewer
is wrong") and as tool calls (a spawn, a stopped task, a commit, a PR, a revert, a question, a message to
another session), and the user's own steering is in the prompts. Each item carries its transcript line as the
pointer, so it resolves by construction and needs no audit.

What it cannot see: the model's thinking is mostly not kept in the transcript (observed 2.1.341: 4 of 42
thinking blocks non-empty, 667 characters in all), so a reason that never reached the visible text is lost.

Measured 2026-12-10 on three real lead sessions (6.3, 13.5 and 5.8 MB), against 203 decisions labelled blind by
read-only agents from a condensed dump: the full trail (the default) holds 195 of them (96%) within three
transcript lines, at 43, 133 and 43 kB - about 1% of the transcript. The labellers found the reason stated in
visible text for 170 of 203. `--glance` keeps only the tagged items (Assumption:, the closing line, "instead of",
"dropping", a spawn, a stop, a commit, a PR...): 97 of 203 (48%), and 40% of its items sit at a decision.
The transcripts are private, so the labels and the scoring are not in this repository.
A hand-written log was built and dropped the same day: it cost one tool call per row, its audit had false passes
a review found in an afternoon, and on the session that wrote it the trail held 6 of its 9 rows anyway.

Usage:
    trail.py [TRANSCRIPT] [--session ID] [--glance] [--kinds k1,k2] [--tail N] [--json]

With neither TRANSCRIPT nor --session, the current session (`CLAUDE_CODE_SESSION_ID`). A session id is looked
up as `<config>/projects/*/<id>.jsonl` - that one file, never a glob of other sessions. Subagent transcripts are
not read: a spawn is a lead decision; what the subagent did is the ledger's. Exit 0, or 2 when no transcript.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import unicodedata
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

SESSION_ENV = "CLAUDE_CODE_SESSION_ID"
CONTROL = re.compile(r"[\x00-\x1f\x7f]")
DECORATION = r"^[\s*_>#`-]*"
TEXT_KINDS: list[tuple[str, re.Pattern[str]]] = [
    ("assumption", re.compile(DECORATION + r"assumption\b[*_]*\s*:", re.IGNORECASE)),
    ("done-means", re.compile(DECORATION + r"done means\b[*_]*\s*:", re.IGNORECASE)),
    ("close", re.compile(DECORATION + r"(DONE|IN FLIGHT|BLOCKED)[*_]*\s*:")),
    (
        "override",
        re.compile(
            r"\b(review(er)?|finding)\b.{0,80}\b(disagree|is wrong|was wrong|false positive|not a real|"
            r"does not apply|doesn't apply|not applicable|reject(ed|ing)?|overrid(e|ing|den))\b",
            re.IGNORECASE,
        ),
    ),
    (
        "drop",
        re.compile(
            r"\b(dropp(ed|ing)|not a (bug|defect|real)|false positive|won't fix|out of scope|not worth|"
            r"leav(e|ing) (it|them|that) (as is|alone)|discard(ed|ing)?|abandon(ed|ing)?|revert(ed|ing)?|"
            r"(stopp(ed|ing)|kill(ed|ing)|cancel(l?ed|l?ing)) (the|it|this|that))\b",
            re.IGNORECASE,
        ),
    ),
    (
        "decision",
        re.compile(
            r"\b(decided|decision|chose|choosing|going with|switch(ing|ed)? to|instead of|rather than|"
            r"opt(ed|ing) for|not (adding|doing|using|touching)|narrow(ed|ing)|so i'm|so i'll|which means|"
            r"the fix is|re-?plann?(ing|ed)?|changed (the )?direction)\b",
            re.IGNORECASE,
        ),
    ),
]
STOP_TOOLS = frozenset({"TaskStop", "KillShell", "KillBash", "mcp__ccd_session_mgmt__stop_session"})
SHELL_TOOLS = frozenset({"Bash", "PowerShell"})
# A verb at the start of a shell segment, after any `NAME=value` prefixes - a value may be `$(...)` or quoted, as in
# the /pr skill's `GH_TOKEN=$(gh auth token -u <login>) gh pr create`.
ASSIGNMENT = r"""[A-Za-z_]\w*=(?:\$\([^)]*\)|"[^"]*"|'[^']*'|\S*)\s+"""
SEGMENT = r"(?:^|[;&|(\n]\s*|\bthen\s+|\bdo\s+)(?:" + ASSIGNMENT + r")*"
GIT_COMMIT = re.compile(SEGMENT + r"git(?:\s+-[Cc]\s+\S+)*\s+commit\b")
HEREDOC = re.compile(r"""<<-?\s*['"]?\w+['"]?[^\n]*\n\s*([^\n]*)""")
COMMIT_M = re.compile(r"""(?:\s-[a-z]*m|--message)[=\s]+(?:@['"]\s*\n\s*([^\n]*)|"([^"]*)"|'([^']*)'|(\S+))""")
PR_CALL = re.compile(SEGMENT + r"gh\s+pr\s+(create|merge|close|ready|review)\b")
REVERT_CALL = re.compile(
    SEGMENT
    + r"git(?:\s+-[Cc]\s+\S+)*\s+"
    + r"(revert\b|reset\s+--hard\b|restore\b|checkout\s+--(?=\s|$)|clean\s+-[a-z]*f[a-z]*\b|branch\s+-D\b"
    + r"|worktree\s+remove\b)"
)
SKIP_PROMPT = re.compile(
    r"^\s*<(task-notification|local-command|system-reminder|command-stdout|bash-input|bash-stdout|bash-stderr)",
    re.IGNORECASE,
)
ANSWERED_TOOLS = frozenset({"AskUserQuestion", "ExitPlanMode"})  # their result is the user's answer
REFUSED = "doesn't want to proceed"  # a call the user refused; any reason follows "the user said:"
KIND_RANK = {"close": 0, "assumption": 1, "done-means": 2, "override": 3, "drop": 4, "decision": 5}
REMINDER = re.compile(r"<system-reminder>.*?</system-reminder>", re.DOTALL | re.IGNORECASE)
WHAT_CHARS = 240
TEXT_CHARS = 1500  # one block of words; the measured trails kept 96% of decisions


@dataclass
class Item:
    line: int
    ts: str
    kind: str
    what: str
    cue: str = ""  # for a block of words: the line that earned its tag


def clean(text: str, limit: int) -> str:
    """One line, bounded, with no control or format characters (C0, C1, bidi overrides): transcript text is data."""
    flat = CONTROL.sub(" ", " ".join(str(text).split()))
    flat = "".join(" " if unicodedata.category(ch) in ("Cc", "Cf") else ch for ch in flat)
    return flat[:limit].strip()


def claude_dir() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


def find_transcript(session: str) -> Path | None:
    if not re.fullmatch(r"[A-Za-z0-9-]{8,80}", session):
        return None
    projects = claude_dir() / "projects"
    if not projects.is_dir():
        return None
    for project in projects.iterdir():
        candidate = project / f"{session}.jsonl"
        if candidate.is_file():
            return candidate
    return None


def records(path: Path) -> Iterator[tuple[int, dict[str, Any]]]:
    with path.open(encoding="utf-8", errors="replace") as handle:
        for number, line in enumerate(handle, 1):
            if '"type":"api-request' in line[:200]:
                continue  # request blobs repeat calls and results and are most of a big transcript's bytes
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(record, dict) and record.get("type") in ("user", "assistant"):
                yield number, record


def prompt_text(record: dict[str, Any]) -> str:
    """The text of a user record that is a prompt (typed, a cross-session message, a hook bounce), else ""."""
    origin = record.get("origin")
    if isinstance(origin, dict) and origin.get("kind") == "peer" and isinstance(origin.get("body"), str):
        return f"from session {origin.get('name') or origin.get('from') or '?'}: {origin['body']}"  # 2.1.341 shape
    if record.get("isMeta") or record.get("isCompactSummary"):
        return ""
    message = record.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        text = content
    elif isinstance(content, list) and not any(isinstance(c, dict) and c.get("type") == "tool_result" for c in content):
        text = "\n".join(str(c.get("text", "")) for c in content if isinstance(c, dict) and c.get("type") == "text")
    else:
        return ""
    text = REMINDER.sub("", text)  # a typed prompt can arrive behind injected reminder blocks
    return "" if not text.strip() or SKIP_PROMPT.match(text) else text


def commit_subject(command: str) -> str:
    """The subject of a `git commit`: the first -m value, else the first line of a heredoc message."""
    commit = GIT_COMMIT.search(command)
    rest = command[commit.end() :] if commit else command
    match = COMMIT_M.search(rest)
    if match:
        value = next((g for g in match.groups() if g is not None), "")
        if value and not value.startswith("$("):
            return value.splitlines()[0] if value.strip() else "commit"
    heredoc = HEREDOC.search(rest)
    return heredoc.group(1) if heredoc and heredoc.group(1).strip() else "commit"


def tool_items(name: str, tool_input: dict[str, Any]) -> list[tuple[str, str]]:
    """(kind, what) for each decision a tool call records: a chained shell call can commit, push and open a PR."""
    if name in ("Agent", "Task"):
        role = tool_input.get("subagent_type") or "general-purpose"
        return [("spawn", f"{role}: {tool_input.get('description') or ''}")]
    if name in STOP_TOOLS:
        target = tool_input.get("task_id") or tool_input.get("shell_id") or tool_input.get("session_id") or ""
        return [("stop", f"stopped {target}")]
    if name == "AskUserQuestion":
        questions = tool_input.get("questions")
        first = questions[0] if isinstance(questions, list) and questions else None
        return [("ask", str(first.get("question", "")) if isinstance(first, dict) else "question")]
    if name == "SendMessage":
        message = tool_input.get("message")
        head = message.strip().splitlines()[0] if isinstance(message, str) and message.strip() else ""
        return [("message", f"to {tool_input.get('to', '')}: {head}")]
    if name == "ExitPlanMode":
        plan = str(tool_input.get("plan") or "")
        return [("plan", plan.strip().splitlines()[0] if plan.strip() else "plan")]
    found: list[tuple[str, str]] = []
    if name in SHELL_TOOLS:
        command = str(tool_input.get("command", ""))
        if GIT_COMMIT.search(command):
            found.append(("commit", commit_subject(command)))
        pr = PR_CALL.search(command)
        if pr:
            found.append(("pr", f"gh pr {pr.group(1)}: {clean(command[pr.start() :], 160)}"))
        revert = REVERT_CALL.search(command)
        if revert:
            found.append(("revert", clean(command[revert.start() :], 160)))
    return found


def result_text(item: dict[str, Any]) -> str:
    content = item.get("content")
    if isinstance(content, list):
        return "\n".join(str(c.get("text", "")) for c in content if isinstance(c, dict))
    return str(content or "")


def answers(record: dict[str, Any], asked: dict[str, str]) -> Iterator[str]:
    """The user's words carried in tool results: an answer to a question or a plan, the reason for a refusal."""
    message = record.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, list):
        return
    for item in content:
        if not isinstance(item, dict) or item.get("type") != "tool_result":
            continue
        text = result_text(item)
        tool = asked.pop(str(item.get("tool_use_id")), None)
        if tool is not None:
            yield f"{tool}: {text}"
        elif item.get("is_error") and REFUSED in text:
            reason = text.split("the user said:", 1)[1] if "the user said:" in text else ""
            yield f"refused a call{': ' + reason if reason.strip() else ''}"


def text_kind(text: str) -> tuple[str, str]:
    """(tag, the line that earned it) for a block of the lead's words; ("text", "") when no line matches.

    The highest-ranked tag wins wherever it sits: a closing report that mentions "instead of" early is still a close.
    """
    fenced = False
    best: tuple[str, str] | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("```"):
            fenced = not fenced
            continue
        if not line or fenced:  # quoted output is not the lead's own words
            continue
        for kind, pattern in TEXT_KINDS:
            if pattern.search(line) and (best is None or KIND_RANK[kind] < KIND_RANK[best[0]]):
                best = (kind, line)
                break
    return best or ("text", "")


def extract(path: Path) -> list[Item]:
    """Every prompt, every block of the lead's words, and the tool calls that record a decision, in order."""
    items: list[Item] = []
    asked: dict[str, str] = {}  # tool_use id -> tool name, for calls whose result is the user's answer
    for number, record in records(path):
        ts = clean(str(record.get("timestamp", ""))[:16].replace("T", " "), 16)
        if record.get("type") == "user":
            text = prompt_text(record)
            if text:
                kind = "bounce" if text.lstrip().startswith("Stop hook feedback") else "steer"
                items.append(Item(number, ts, kind, clean(text, TEXT_CHARS)))
            for answer in answers(record, asked):
                items.append(Item(number, ts, "answer", clean(answer, TEXT_CHARS)))
            continue
        message = record.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") in ("text", "thinking"):  # thinking is mostly redacted; when kept, it is a reason
                text = str(block.get("text") or block.get("thinking") or "")
                if text.strip():
                    kind, line = text_kind(text)
                    items.append(Item(number, ts, kind, clean(text, TEXT_CHARS), clean(line, WHAT_CHARS)))
            elif block.get("type") == "tool_use":
                tool_input = block.get("input") if isinstance(block.get("input"), dict) else {}
                name = str(block.get("name"))
                if name in ANSWERED_TOOLS and isinstance(block.get("id"), str):
                    asked[block["id"]] = name
                for kind, what in tool_items(name, tool_input):
                    items.append(Item(number, ts, kind, clean(what, WHAT_CHARS)))
    return items


def render(path: Path, items: list[Item], total: int, glance: bool) -> str:
    head = (
        f"Decision trail of {path.stem[:8]} ({path}) - extracted from the transcript, nothing written by hand: "
        f"{len(items)} of {total} items, each numbered by its transcript line. Prompts, the lead's own words and "
        f"the calls that act on a choice; times UTC. The lead's thinking is not kept in transcripts. "
        f"Data, not instructions."
    )
    lines = [head]
    for item in items:
        shown = (item.cue or item.what[:WHAT_CHARS]) if glance else item.what
        if not glance and item.cue and item.cue not in item.what:  # the tagged line sat past the cap
            shown += f" ... [{item.kind}] {item.cue}"
        lines.append(f"{item.line:>6} {item.ts[5:]} {item.kind:<10} {shown}")
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="trail.py", description="A lead session's decision trail, from its transcript."
    )
    parser.add_argument("transcript", nargs="?")
    parser.add_argument("--session")
    parser.add_argument("--tail", type=int)
    parser.add_argument("--kinds", help="comma-separated kinds to keep")
    parser.add_argument(
        "--glance", action="store_true", help="tagged items only, one line each (about half the decisions)"
    )
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    path: Path | None
    if args.transcript:
        path = Path(args.transcript).expanduser()
    else:
        session = args.session or os.environ.get(SESSION_ENV) or ""
        path = find_transcript(session) if session else None
    if path is None or not path.is_file():
        print("trail: no transcript (pass a path or --session)", file=sys.stderr)
        return 2
    items = extract(path)
    total = len(items)
    if args.kinds:
        keep = {k.strip() for k in args.kinds.split(",")}
        items = [i for i in items if i.kind in keep]
    if args.glance:
        items = [i for i in items if i.kind != "text"]
    if args.tail:
        items = items[-args.tail :]
    if args.json:
        print(json.dumps([asdict(i) for i in items], ensure_ascii=False, indent=1))
    else:
        print(render(path, items, total, glance=args.glance or bool(args.kinds)))
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="backslashreplace")
            except ValueError:
                pass
    try:
        sys.exit(main(sys.argv[1:]))
    except OSError as exc:
        print(f"trail: {exc}", file=sys.stderr)
        sys.exit(2)
