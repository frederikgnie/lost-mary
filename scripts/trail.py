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

Measured 2026-12-10 (at dd0eec8) on three real lead sessions (6.4, 13.5 and 5.8 MB), against 203 decisions
labelled blind by read-only agents from a condensed dump: the full trail (the default) holds 195 of them (96%)
within three transcript lines, at 46, 134 and 43 kB - about 1% of the transcript. The labellers found the reason
stated in visible text for 170 of 203. `--glance` keeps prompts, calls and tagged words (Assumption:, the closing
line, "instead of", "dropping"...) and drops untagged words: 97 of 203 (48%), and 39% of its items sit at a
decision. The later parsing fixes (bounces stored as meta records, every call in a chain, the shell scanner) were
not re-measured.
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
from dataclasses import asdict, dataclass, field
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
SEGMENT = r"(?:^\s*|[;&|(\n]\s*|\bthen\s+|\bdo\s+)(?:" + ASSIGNMENT + r")*"
# `git -C "<path>"`, `-c k="a b"`: a scrubbed quote is a run of spaces, so a value is unquoted text and quoted strings
GIT = r"""git(?:\s+-[Cc]\s+(?:[^\s"']|"[^"]*"|'[^']*')+)*\s+"""
GIT_COMMIT = re.compile(SEGMENT + GIT + r"commit\b")
HEREDOC = re.compile(r"""<<-?\s*['"]?\w+['"]?[^\n]*\n\s*([^\n]*)""")
COMMIT_M = re.compile(r"""(?:\s-[a-z]*m|--message)[=\s]+(?:@['"]\s*\n\s*([^\n]*)|"([^"]*)"|'([^']*)'|(\S+))""")
PR_CALL = re.compile(SEGMENT + r"(?P<verb>gh\s+pr\s+(create|merge|close|ready|review)\b)")
REVERT_CALL = re.compile(
    SEGMENT
    + r"(?P<verb>"
    + GIT
    + r"(revert\b|reset\s+--hard\b|restore\b|checkout\s+--(?=\s|$)|clean\s+-[a-z]*f[a-z]*\b|branch\s+-D\b"
    + r"|worktree\s+remove\b))"
)
SKIP_PROMPT = re.compile(
    r"^\s*<(task-notification|local-command|system-reminder|command-stdout|bash-input|bash-stdout|bash-stderr)",
    re.IGNORECASE,
)
# a Stop-hook bounce, in the shape friction.py and no-punt.py trust: the header, then `[<command>]: `
BOUNCE = re.compile(r"\s*\w+ hook feedback:\s*\n\[[^\]\n]*\]: ")
ANSWERED_TOOLS = frozenset({"AskUserQuestion", "ExitPlanMode"})  # their result is the user's answer
# A call the user refused, or cancelled with no reason: the marker opens the result (a test run that prints it is
# not a refusal); any reason follows "the user said:". Tool and classifier denials are not the user's words.
REFUSED = ("The user doesn't want to proceed", "The user doesn't want to take this action right now")
# A heredoc opener; `<<<` is a here-string of bash and opens nothing.
HEREDOC_OPEN = re.compile(r"""<<(?!<)-?\s*\\?(['"]?)([\w.-]+)\1""")
ARITHMETIC = re.compile(r"\(\([^()]*$")  # an open `$((` on the text before a `<<`: a shift, not a heredoc
SEPARATOR = re.compile(r"&&|\|\||[;|\n]")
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
    tags: dict[str, str] = field(default_factory=dict)  # every tag the block earned -> the line that earned it


def clean(text: str, limit: int) -> str:
    """One line, bounded, with no control or format characters (C0, C1, bidi overrides): transcript text is data."""
    flat = CONTROL.sub(" ", " ".join(str(text)[: limit * 2 + 200].split()))  # cut first: the pass below is slow
    flat = "".join(" " if unicodedata.category(ch) in ("Cc", "Cf") else ch for ch in flat)
    return " ".join(flat.split())[:limit].strip()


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


def is_peer(record: dict[str, Any]) -> bool:
    origin = record.get("origin")
    return isinstance(origin, dict) and origin.get("kind") == "peer" and isinstance(origin.get("body"), str)


def prompt_text(record: dict[str, Any]) -> str:
    """The text of a user record that is a prompt (typed, a cross-session message, a hook bounce), else ""."""
    origin = record.get("origin")
    if is_peer(record) and isinstance(origin, dict):
        return f"from session {origin.get('name') or origin.get('from') or '?'}: {origin['body']}"  # 2.1.341 shape
    message = record.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str) and BOUNCE.match(content):
        return content  # a Stop-hook bounce is written as a meta record (observed 2.1.341)
    if record.get("isMeta") or record.get("isCompactSummary"):
        return ""
    if isinstance(content, str):
        text = content
    elif isinstance(content, list) and not any(isinstance(c, dict) and c.get("type") == "tool_result" for c in content):
        text = "\n".join(str(c.get("text", "")) for c in content if isinstance(c, dict) and c.get("type") == "text")
    else:
        return ""
    text = REMINDER.sub("", text)  # a typed prompt can arrive behind injected reminder blocks
    return "" if not text.strip() or SKIP_PROMPT.match(text) else text


def scrub(command: str, powershell: bool = False) -> str:
    """The command with quoted text, heredoc and here-string bodies and comments blanked to spaces, same length: a
    commit message or an echo that names `gh pr create` is not a call of it."""
    return Scrubber(command, powershell).run()


class Scrubber:
    """One left-to-right read, the way the shell reads it, so whichever construct opens first wins: a `<<EOF` in a
    comment or a quote opens no heredoc, an apostrophe in a comment or a heredoc body opens no quote, and a
    `"$(cat <<'EOF' ...)"` keeps its body's quotes inside the substitution. A heredoc's body starts after the line
    that opened it. PowerShell escapes with a backtick, bash with a backslash; `<# #>` and `@" "@` are PowerShell's.
    An unclosed quote runs to the end of the command, as in the shell."""

    def __init__(self, command: str, powershell: bool) -> None:
        self.text = command
        self.out = list(command)
        self.powershell = powershell
        self.escape = "`" if powershell else "\\"
        self.pending: list[str] = []  # heredoc tags whose bodies start at the next newline

    def run(self) -> str:
        self.normal(0, closer=None)
        return "".join(self.out)

    def blank(self, a: int, b: int) -> None:
        self.out[a:b] = [" "] * (b - a)

    def bodies(self, newline: int) -> int:
        """Blank the pending heredoc bodies after the newline at `newline`; the index after the last terminator."""
        at = newline
        for tag in self.pending:
            start = line = at + 1
            while True:
                end = self.text.find("\n", line)
                end = len(self.text) if end < 0 else end
                body = self.text[line:end].strip()
                if body.startswith(tag + ")"):  # `EOF)` closing a `$(cat <<EOF`: read on from its `)`
                    self.blank(start, line)
                    self.pending.clear()
                    return self.text.index(")", line)
                if body == tag or end == len(self.text):
                    self.blank(start, line if body == tag else end)
                    at = end
                    break
                line = end + 1
            if at >= len(self.text):
                break
        self.pending.clear()
        return at

    def normal(self, i: int, closer: str | None) -> int:
        """Read commands from `i`; inside `$(` stop at its `)`. The index after what was read, or -1 if unclosed."""
        text, n, depth = self.text, len(self.text), 0
        while i < n:
            c = text[i]
            if c == "\n" and self.pending:
                i = self.bodies(i)
                continue
            if c == self.escape:
                i += 2
            elif c in "'\"":
                end = text.find("'", i + 1) if c == "'" else self.double(i + 1)
                if end < 0:  # unclosed: to the end, as the shell reads it
                    self.blank(i + 1, n)
                    return -1 if closer else n
                self.blank(i + 1, end)
                i = end + 1
            elif c == "#" and (i == 0 or text[i - 1] in " \t\n;&|("):
                end = text.find("\n", i)
                end = n if end < 0 else end
                self.blank(i, end)
                i = end
            elif self.powershell and text.startswith("<#", i):
                end = text.find("#>", i + 2)
                end = n if end < 0 else end + 2
                self.blank(i, end)
                i = end
            elif self.powershell and c == "@" and text[i + 1 : i + 2] in ("'", '"') and i + 1 < n:
                end = text.find(text[i + 1] + "@", i + 2)
                end = n if end < 0 else end
                self.blank(i + 2, end)
                i = end + 2
            elif (
                c == "<"
                and text[i - 1 : i] != "<"
                and (opener := HEREDOC_OPEN.match(text, i))
                and not ARITHMETIC.search(text, 0, i)
            ):
                self.pending.append(opener.group(2))
                i = opener.end()
            elif closer and c == "(":
                depth += 1
                i += 1
            elif closer and c == ")":
                if depth == 0:
                    return i + 1
                depth -= 1
                i += 1
            else:
                i += 1
        return -1 if closer else n

    def double(self, i: int) -> int:
        """From inside a double quote: the index of its closing quote, or -1. A `$(...)` inside it is read as
        commands, so a quote in a heredoc inside `"$(cat <<'EOF' ...)"` does not close it."""
        text, n = self.text, len(self.text)
        while i < n:
            c = text[i]
            if c == "\n" and self.pending:
                i = self.bodies(i)
            elif c == self.escape:
                i += 2
            elif c == '"':
                return i
            elif text.startswith("$(", i):
                end = self.normal(i + 2, closer=")")
                if end < 0:
                    return -1
                i = end
            else:
                i += 1
        return -1


def commit_subject(command: str, scrubbed: str, start: int) -> str:
    """The subject of the `git commit` whose verb ends at `start`: its -m value, else its heredoc's first line.

    Both are searched only within the commit's own shell segment, so `&& python -m pytest` is not a subject.
    """
    stop = SEPARATOR.search(scrubbed, start)
    end = stop.start() if stop else len(command)
    for match in COMMIT_M.finditer(command, start):
        if match.start() >= end:
            break
        flag = match.start() + len(match.group(0)) - len(match.group(0).lstrip())
        if scrubbed[flag] != command[flag]:  # an -m inside a blanked comment or quote is no flag
            continue
        value = next((g for g in match.groups() if g is not None), "")
        if value and not value.startswith("$("):
            return value.splitlines()[0] if value.strip() else "commit"
        break
    heredoc = HEREDOC.search(command, start)
    if heredoc and heredoc.start() < end:  # `-F - <<EOF` and `-m "$(cat <<EOF` both open inside the segment
        return heredoc.group(1) if heredoc.group(1).strip() else "commit"
    return "commit"


def segment(command: str, scrubbed: str, match: re.Match[str]) -> str:
    """The call from its verb to the end of its own shell segment: another segment's `NAME=value` is not shown."""
    stop = SEPARATOR.search(scrubbed, match.end())
    return clean(command[match.start("verb") : stop.start() if stop else len(command)], 160)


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
        try:
            scrubbed = scrub(command, powershell=name == "PowerShell")
        except RecursionError:  # `$(` nested hundreds deep: read the command as written rather than stop the trail
            scrubbed = command
        # every call in a chain, each from its verb: a `NAME=value` prefix may hold a token
        hits: list[tuple[int, str, str]] = []
        for m in GIT_COMMIT.finditer(scrubbed):
            hits.append((m.end(), "commit", commit_subject(command, scrubbed, m.end())))
        for m in PR_CALL.finditer(scrubbed):
            hits.append((m.start("verb"), "pr", f"gh pr {m.group(2)}: {segment(command, scrubbed, m)}"))
        for m in REVERT_CALL.finditer(scrubbed):
            hits.append((m.start("verb"), "revert", segment(command, scrubbed, m)))
        found = [(kind, what) for _, kind, what in sorted(hits, key=lambda hit: hit[0])]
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
        elif item.get("is_error") and text.lstrip().startswith(REFUSED):
            reason = text.split("the user said:", 1)[1] if "the user said:" in text else ""
            yield f"refused a call{': ' + reason if reason.strip() else ''}"


def text_tags(text: str) -> dict[str, str]:
    """Every tag a block of the lead's words earns -> the first line that earned it; {} when none does.

    A line earns the first pattern it matches; a block keeps every tag, so an `Assumption:` beside a `DONE:` line
    is found under either. The block's kind is its highest-ranked tag (`KIND_RANK`), wherever that line sits.
    """
    fenced = False
    tags: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("```"):
            fenced = not fenced
            continue
        if not line or fenced:  # quoted output is not the lead's own words
            continue
        for kind, pattern in TEXT_KINDS:
            if pattern.search(line):
                tags.setdefault(kind, line)
                break
    return tags


def extract(path: Path) -> list[Item]:
    """Every prompt, every block of the lead's words, and the tool calls that record a decision, in order."""
    items: list[Item] = []
    asked: dict[str, str] = {}  # tool_use id -> tool name, for calls whose result is the user's answer
    for number, record in records(path):
        stamp = clean(str(record.get("timestamp", ""))[:16].replace("T", " "), 16)
        ts = f"{stamp}Z" if stamp else ""
        if record.get("type") == "user":
            text = prompt_text(record)
            if text:
                if is_peer(record):  # another session or a subagent's hand-back, not the user typing
                    kind = "peer"
                elif BOUNCE.match(text):
                    kind = "bounce"
                else:
                    kind = "steer"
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
                    tags = {k: clean(v, WHAT_CHARS) for k, v in text_tags(text).items()}
                    kind = min(tags, key=KIND_RANK.__getitem__) if tags else "text"
                    items.append(Item(number, ts, kind, clean(text, TEXT_CHARS), tags.get(kind, ""), tags))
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


def positive(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError(f"must be 1 or more, not {number}")
    return number


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="trail.py", description="A lead session's decision trail, from its transcript."
    )
    parser.add_argument("transcript", nargs="?")
    parser.add_argument("--session")
    parser.add_argument("--tail", type=positive, help="keep the last N items (N >= 1)")
    parser.add_argument("--kinds", help="comma-separated kinds to keep")
    parser.add_argument(
        "--glance",
        action="store_true",
        help="prompts, calls and tagged words only - untagged words dropped; one line each (about half the decisions)",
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
        for item in items:  # show the line that earned the asked-for tag, not the block's best one
            asked_for = [k for k in item.tags if k in keep and k != item.kind]
            if item.kind not in keep and asked_for:
                item.kind, item.cue = asked_for[0], item.tags[asked_for[0]]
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
