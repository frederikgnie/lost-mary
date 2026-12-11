#!/usr/bin/env python3
"""friction: how often does Claude Code stop to ask, get refused, or hand work back?

Why this exists
---------------
The library promises fewer permission prompts, fewer questions and no "I'll
leave that for you". Whether that holds is an empirical question, and the
evidence is already on disk: every session transcript under
~/.claude/projects. This CLI reads the most recent N of them and reports:

  questions    AskUserQuestion calls, and how many offered a "(Recommended)"
               option - a decision the model had already made;
  refusals     tool calls refused by a permission prompt or the auto-mode
               classifier, grouped by the command's leading token;
  hand-backs   turn-ending messages that hand work back to the user or stop
               to ask for a go-ahead, judged with scripts/no-punt.py's own
               detector (only a message that ended a turn counts - the next
               record is a real user record, or the file ends); how many of
               them no-punt bounced; how many turns ended on a BLOCKED: line,
               the declared, auditable way to stop early; and how many of
               those were unbacked - no refused tool call in the turn and no
               user-held item named, judged with no-punt's blocked_backed();
  hooks        the firings a hook LEFT BEHIND, split into blocks (the hook
               doing its job), fail-open notices (exit 0 with stderr - a hook
               that could not do its job and said so on a stream nobody reads)
               and plain firings, each attributed to the script its command
               names. Not every firing: a hook that succeeds quietly leaves no
               record at all, so silence here is not evidence of a dead hook.
               `--health` answers that question from the wiring instead;
  allow rules  exact `Bash(...)` entries in settings.json that can never
               match a different command - the shape that keeps prompts
               coming (26 of 45 entries on the author's machine, 2026-09-04).

Read-only: it writes nothing except the reading `--record` asks for.
Run it before and after a change to the rules and compare the numbers
instead of the feeling.

Usage:
  friction.py [--sessions N] [--projects-dir DIR] [--settings FILE] [--json]
             [--since YYYY-MM-DD]  ignore records older than this date, so two
                          readings can cover disjoint windows instead of
                          double-counting the days they share
             [--record]   also save this reading under FRICTION_ROOT (default ~/.claude/agent-library/friction)
             [--history]  print the saved readings as a table and exit
             [--health]   per wired hook: does its script exist, does it parse,
                          when was it last seen firing - writes nothing and
                          imports nothing (it must not run what it judges)
  friction.py --corrections [--since YYYY-MM-DD] [--project SLUG] [--json]
                          user pushback, re-asks after a hand-back, Stop-hook
                          bounces and review findings (CRITICAL/HIGH/MEDIUM),
                          clustered by keyword and shape; each class seen in two
                          or more sessions is printed with examples and one
                          proposed enforcer plus a draft error message. A
                          report, never a loop controller. Default window 30 days.

Runtime dependencies (see capabilities.md): the transcript record shape -
`type: assistant|user`, a top-level ISO `timestamp`, `message.content[]` items
of type `tool_use` {id, name, input} / `tool_result` {tool_use_id, content} /
`text` {text}, and hook firings in two places: an `attachment` in one of
three shapes (`hook_blocking_error` / `hook_success` / `hook_additional_context`,
verified 2026-09-15 on 2.1.260) and - for a hook that blocked on the Stop event,
which leaves no attachment at all - a `user` record whose `message.content` is a
STRING beginning "<Event> hook feedback:" and naming the hook's own command in
square brackets (verified 2026-09-16 on 2.1.273). All of these Claude Code
documents as internal. Unreadable records are skipped.
"""

from __future__ import annotations

import argparse
import ast
import importlib.util
import json
import os
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Any

sys.dont_write_bytecode = True  # read-only means no __pycache__ either, not even for the no-punt import

FRICTION_ROOT_ENV = "FRICTION_ROOT"
DEFAULT_FRICTION_ROOT = Path.home() / ".claude" / "agent-library" / "friction"
BLOCKED_GATE = "BLOCKED: is a claim, and this one is not backed"  # no-punt's BLOCKED_HEADER, pinned by the tests
NOASK_BLOCK = "blocked while this session runs under /lost-mary"  # first sentence of no-punt's sibling, no-ask
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")  # transcript text goes to a terminal; strip escapes
REFUSAL_MARKERS = (
    "denied by the Claude Code auto mode classifier",
    "requested permissions",
    "haven't granted it yet",
    "user doesn't want to proceed",
    "user doesn't want to take this action",
    "has been denied because Claude Code is running in don't ask mode",
    "Shell command permission check failed",
)
TOOL_PREFIX = re.compile(r"\APermission to use \S+ ")  # no-punt's, pinned equal by the tests
ENV_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=\S*$")
PS_ASSIGNMENT = re.compile(r"^\$[A-Za-z_][A-Za-z0-9_]*\s*=")
WRAPPERS = frozenset({"sudo", "timeout", "nohup", "env", "command", "time"})
ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SHELL_TOKEN = re.compile(r"\"[^\"]*\"|'[^']*'|\S+")  # a hook command quotes its interpreter and script paths
# "<Event> hook feedback:\n[<the hook command>]: <its stderr>" - a block on Stop, as it reaches the transcript
HOOK_FEEDBACK = re.compile(r"^(\w+) hook feedback:\n\[(.*?)\]: (.*)", re.DOTALL)
# What a transcript writes for an exec-form hook (`command` + `args`) from 2.1.317 on (first seen 2026-11-04)
# instead of its command line: its 1-based position among the event's command hooks in settings.json, counted
# across matcher groups, or no number when the event has only one. Fingerprinted 2026-12-04 (2.1.335) against
# each hook's own output on Stop, PreToolUse, PostToolUse, SessionStart, SubagentStart and SubagentStop.
HOOK_PLACEHOLDER = re.compile(r"^command hook(?: (\d+))?$")
# Appended to an identity found only by that position, so --health never presents a guess as a match.
BY_POSITION = " (by position)"


@dataclass
class ProjectStats:
    sessions: int = 0
    questions: int = 0
    recommended: int = 0
    blocked: int = 0  # menus no-ask stopped before they reached the user
    refusals: int = 0
    hand_backs: int = 0
    hand_backs_bounced: int = 0  # of those, followed by a no-punt bounce
    blocked_stops: int = 0  # turns that ended on a BLOCKED: line
    blocked_with_hand_back: int = 0  # of those, still carrying a hand-back - the hatch used as a bypass
    blocked_unbacked: int = 0  # of those, with no refused call in the turn and no user-held item named
    blocked_after_gate: int = 0  # of the backed ones, those right after no-punt bounced an unbacked BLOCKED:


@dataclass
class HookSeen:
    """What one hook (identified by the script its command names) left in the transcripts."""

    fires: int = 0
    blocks: int = 0
    notices: int = 0
    last: str = ""  # ISO timestamp of the most recent firing, "" when no record carried one
    events: list[str] = field(default_factory=list)
    # True when at least one firing arrived without a command line, so this entry is named after the
    # event's hookName and stands for "something fired here", not for any particular script.
    commandless: bool = False


@dataclass
class Report:
    sessions: int = 0
    first: str = ""
    last: str = ""
    since: str = ""
    projects: dict[str, ProjectStats] = field(default_factory=dict)
    refused_commands: Counter[str] = field(default_factory=Counter)
    refused_tools: Counter[str] = field(default_factory=Counter)
    # (timestamp, rendered example); kept newest-first so a fixed problem cannot read as a live one
    hand_backs_seen: list[tuple[str, str]] = field(default_factory=list)
    blocked_seen: list[tuple[str, str]] = field(default_factory=list)  # the BLOCKED: lines, to be read
    hook_fires: Counter[str] = field(default_factory=Counter)
    hook_blocks: Counter[str] = field(default_factory=Counter)
    hook_notices: Counter[str] = field(default_factory=Counter)
    hook_notice_last: dict[str, str] = field(default_factory=dict)
    hooks: dict[str, HookSeen] = field(default_factory=dict)
    wired: dict[str, list[str]] = field(default_factory=dict)  # event -> identities of its command hooks, in order
    settings: str = ""  # the user settings `wired` came from - never mistaken for a project's own settings
    project_hooks: dict[str, frozenset[str]] = field(default_factory=dict)  # cwd -> events its project hooks
    allow_total: int = 0
    dead_allow: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def hand_back_examples(self) -> list[str]:
        return [text for _, text in sorted(self.hand_backs_seen, reverse=True)[:8]]

    @property
    def questions(self) -> int:
        return sum(p.questions for p in self.projects.values())

    @property
    def recommended(self) -> int:
        return sum(p.recommended for p in self.projects.values())

    @property
    def refusals(self) -> int:
        return sum(p.refusals for p in self.projects.values())

    @property
    def hand_backs(self) -> int:
        return sum(p.hand_backs for p in self.projects.values())

    @property
    def blocked(self) -> int:
        return sum(p.blocked for p in self.projects.values())

    @property
    def hand_backs_bounced(self) -> int:
        return sum(p.hand_backs_bounced for p in self.projects.values())

    @property
    def blocked_stops(self) -> int:
        return sum(p.blocked_stops for p in self.projects.values())

    @property
    def blocked_with_hand_back(self) -> int:
        return sum(p.blocked_with_hand_back for p in self.projects.values())

    @property
    def blocked_unbacked(self) -> int:
        return sum(p.blocked_unbacked for p in self.projects.values())

    @property
    def blocked_after_gate(self) -> int:
        return sum(p.blocked_after_gate for p in self.projects.values())

    @property
    def blocked_examples(self) -> list[str]:
        return [text for _, text in sorted(self.blocked_seen, reverse=True)[:8]]


def load_no_punt() -> tuple[Any, str | None]:
    """no-punt.py as a module, imported by path (the file name has a hyphen): hand_back() and closing_states()."""
    path = Path(__file__).with_name("no-punt.py")
    try:
        spec = importlib.util.spec_from_file_location("no_punt", path)
        if spec is None or spec.loader is None:
            return None, f"cannot load {path}"
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module  # dataclasses in the hook look the module up here (3.14)
        spec.loader.exec_module(module)
        return module, None
    except (OSError, ImportError, AttributeError, SyntaxError) as exc:
        return None, f"hand-backs not counted: {exc}"


def leading_token(command: str) -> str:
    """The executable a command starts with - past comments, `cd`, assignments and wrappers.

    `cd X && cmd`, `# note\\n$p = ...\\nStop-ScheduledTask ...` and `VAR=1 cmd` all report `cmd`.
    """
    for segment in re.split(r"\s*(?:&&|\|\||;|\||\n)\s*", command.strip()):
        segment = segment.strip()
        if not segment or segment.startswith("#") or segment == "\\" or PS_ASSIGNMENT.match(segment):
            continue
        tokens = segment.split()
        if tokens[0] == "cd":
            continue
        while tokens and (ENV_ASSIGNMENT.match(tokens[0]) or tokens[0] in WRAPPERS):
            tokens.pop(0)
        if tokens:
            return tokens[0].strip("\"'")[:60]
    return "(empty)"


def text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            item.get("text", "") for item in content if isinstance(item, dict) and item.get("type") == "text"
        )
    return ""


def has_recommended(question: Any) -> bool:
    """A question whose menu already marks one option "(Recommended)": a decision made, then asked."""
    if not isinstance(question, dict):
        return False
    options = question.get("options") or []
    return any(isinstance(o, dict) and "recommended" in str(o.get("label", "")).lower() for o in options)


def shell_tokens(command: str) -> list[str]:
    """Split a hook command into tokens, keeping quoted paths (which contain spaces) whole."""
    return [token.strip("\"'") for token in SHELL_TOKEN.findall(command)]


def hook_identity(command: str, fallback: str = "(unknown hook)") -> str:
    """A readable name for the hook behind a command line: `pycheck.py --hook`, `ledger.py record`.

    The transcript names the hook only by event ("PostToolUse:Edit"), which cannot tell two hooks on
    the same event apart. The command can: the first token ending in `.py` is the script, and its
    arguments are what distinguishes `ledger.py record` from `ledger.py recall`. An unparseable or
    non-python command still gets a name - the command itself - rather than being dropped, and a
    record that carries no command at all (hook_additional_context) falls back to its hookName.
    """
    tokens = shell_tokens(command)
    for index, token in enumerate(tokens):
        if token.lower().endswith(".py"):
            name = PurePosixPath(token.replace(chr(92), "/")).name
            return " ".join([name, *tokens[index + 1 :]])[:60]
    return clean_line(command)[:60] or fallback


def identify(report: Report, event: str, command: str, fallback: str = "(unknown hook)", cwd: str = "") -> str:
    """hook_identity(), with a placeholder name (HOOK_PLACEHOLDER) mapped back to the wired hook it stands for.

    The mapping uses the user settings only, so a mapped name carries BY_POSITION: it is a position, not a
    command match. A project's own hooks would shift the count - when the record's cwd holds a project settings
    file declaring hooks on the event, or the placeholder maps to nothing, the raw `<event> command hook N` is
    kept, and `command hook 2` of Stop and of PostToolUse are never one row.
    """
    found = HOOK_PLACEHOLDER.match(command.strip())
    if found is None:
        return hook_identity(command, fallback)
    raw = f"{event} {command.strip()}"
    if event in project_hook_events(report, cwd):
        return raw
    wired = report.wired.get(event, [])
    index = int(found.group(1)) - 1 if found.group(1) else (0 if len(wired) == 1 else -1)
    return f"{wired[index]}{BY_POSITION}" if 0 <= index < len(wired) else raw


def project_hook_events(report: Report, cwd: str) -> frozenset[str]:
    """The events a project's own `.claude/settings.json` / `settings.local.json` under `cwd` puts hooks on."""
    if not cwd:
        return frozenset()
    cached = report.project_hooks.get(cwd)
    if cached is not None:
        return cached
    user = Path(report.settings).resolve() if report.settings else None
    events: set[str] = set()
    for name in ("settings.json", "settings.local.json"):
        path = Path(cwd) / ".claude" / name
        try:
            if user is not None and path.resolve() == user:
                continue  # a session started in the home directory: these ARE the user settings
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        hooks = data.get("hooks") if isinstance(data, dict) else None
        if isinstance(hooks, dict):
            events.update(str(event) for event, groups in hooks.items() if groups)
    report.project_hooks[cwd] = frozenset(events)
    return report.project_hooks[cwd]


def record_hook_fire(
    report: Report, identity: str, event: str, when: str, *, block: bool, notice: bool, commandless: bool = False
) -> None:
    seen = report.hooks.setdefault(identity, HookSeen())
    seen.fires += 1
    seen.blocks += int(block)
    seen.notices += int(notice)
    seen.commandless = seen.commandless or commandless
    if when > seen.last:
        seen.last = when
    if event not in seen.events:
        seen.events.append(event)


def scan_hook_record(record: dict[str, Any], report: Report, when: str = "") -> None:
    """A hook firing, as Claude Code really records it: an `attachment` in one of three shapes.

    The three carry DIFFERENT keys (verified 2026-09-15, 2.1.260), which is why one test cannot serve
    for all: `hook_blocking_error` has no `exitCode` at all - the block text and the hook's own command
    line sit under `blockingError` - while `hook_success` carries exitCode/stdout/stderr/command and
    `hook_additional_context` carries only the injected `content`. Reading a block as "exitCode == 2"
    therefore never matched anything, and this counter reported 0 blocks through 222 real ones.

    A block is the hook doing its job. exit 0 with stderr is a hook that failed OPEN and explained
    itself to a stream nobody reads - a stale install or a wrong payload assumption hides there.
    """
    attachment = record.get("attachment")
    if not isinstance(attachment, dict) or not attachment.get("hookEvent"):
        return
    event = str(attachment.get("hookEvent"))
    kind = str(attachment.get("type") or "")
    named = f"({attachment.get('hookName') or 'unknown hook'})"  # the only name a record without a command has
    cwd = str(record.get("cwd") or "")
    report.hook_fires[event] += 1
    if kind == "hook_blocking_error":
        detail = attachment.get("blockingError")
        detail = detail if isinstance(detail, dict) else {}
        command = str(detail.get("command") or "")
        report.hook_blocks[event] += 1
        identity = identify(report, event, command, named, cwd)
        record_hook_fire(report, identity, event, when, block=True, notice=False, commandless=not command)
        return
    # hook_success names its own command; hook_additional_context carries neither command nor exitCode
    # nor stderr, so it falls through to a plain firing under its hookName - context added, nothing wrong.
    command = str(attachment.get("command") or "")
    identity = identify(report, event, command, named, cwd)
    stderr = str(attachment.get("stderr") or "").strip()
    if kind == "hook_cancelled" and attachment.get("timedOut") is True:  # 2.1.3xx: a hook killed at its timeout
        stderr = f"timed out after {attachment.get('timeoutMs') or '?'} ms"
    code = attachment.get("exitCode")
    if code == 2:  # not observed on this version, but a block is a block whatever shape it arrives in
        report.hook_blocks[event] += 1
        record_hook_fire(report, identity, event, when, block=True, notice=False, commandless=not command)
        return
    if stderr:
        key = f"{event}: {clean_line(stderr)}"
        report.hook_notices[key] += 1
        if when > report.hook_notice_last.get(key, ""):
            report.hook_notice_last[key] = when
        record_hook_fire(report, identity, event, when, block=False, notice=True, commandless=not command)
        return
    record_hook_fire(report, identity, event, when, block=False, notice=False, commandless=not command)


def scan_hook_feedback(record: dict[str, Any], report: Report, when: str, counted: set[str]) -> None:
    """A hook that BLOCKED on the Stop event, as Claude Code records it: a plain `user` record.

    No attachment is written for such a block - the Stop attachments in the transcripts are
    `hook_success` notices - so scanning attachments alone counted none of the 60 records of this
    shape on disk (measured 2026-09-16, 2.1.273). The content is a STRING: the event name, then
    "hook feedback:", then the hook's command in square brackets exactly as settings.json spells it,
    then the hook's stderr. A `tool_result` that merely quotes that phrase carries a LIST instead,
    and is not a block. The event name is read from the record rather than assumed, and a resumed
    session can write the same record twice, so `uuid` decides what has already been counted.
    """
    if record.get("type") != "user":
        return
    message = record.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, str):
        return
    match = HOOK_FEEDBACK.match(content)
    if match is None:
        return
    uid = str(record.get("uuid") or "")
    if uid:
        if uid in counted:
            return
        counted.add(uid)
    event, command = match.group(1), match.group(2)
    report.hook_fires[event] += 1
    report.hook_blocks[event] += 1
    identity = identify(report, event, command, cwd=str(record.get("cwd") or ""))
    record_hook_fire(report, identity, event, when, block=True, notice=False, commandless=not command)


def clean_line(text: str) -> str:
    return CONTROL.sub("", " ".join(text.split()))[:120]


def record_time(record: dict[str, Any]) -> str:
    """The record's own ISO timestamp - the only thing that dates a finding.

    A file's mtime dates the session, not the event in it: reading mtimes is how this tool once
    reported hand-backs from 09-03..09-06 under a window labelled 09-02..09-15, which made problems
    already fixed read as live ones.
    """
    stamp = record.get("timestamp")
    return stamp[:24] if isinstance(stamp, str) and ISO_DATE.match(stamp[:10]) else ""


def is_no_punt_feedback(record: dict[str, Any]) -> bool:
    message = record.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, str):
        return False
    feedback = HOOK_FEEDBACK.match(content)
    return bool(feedback and ("no-punt" in feedback.group(2) or "(no-punt)." in content[:600]))


def scan_transcript(path: Path, stats: ProjectStats, report: Report, no_punt: Any) -> tuple[str, str] | None:
    """Count one transcript. Returns the (first, last) dates its records carry, or None when none do."""
    pending: dict[str, tuple[str, str]] = {}  # tool_use id -> (tool name, command)
    asked: dict[str, tuple[int, int]] = {}  # AskUserQuestion id -> (questions, of which with a recommended option)
    fed_back: set[str] = set()  # uuid of each hook-feedback record counted here; a resume repeats them
    project = path.parent.name
    dates: list[str] = []
    # The message that may have ended a turn: the current assistant message (records sharing message.id),
    # whether it called a tool, and when it was said. It is judged when the next real user record arrives or
    # the file ends: a message followed by a tool result did not end the turn, and mid-turn text is narrative.
    current_id: object = None
    parts: list[str] = []
    called_tool = False
    said_at = ""
    final: tuple[str, str] | None = None
    unbounced = False  # the last judged hand-back has not (yet) been followed by a no-punt bounce
    turn_refused = False  # a tool call in the current turn was refused - what backs a BLOCKED: stop
    reviewed = False  # a `review` agent was spawned earlier in this session: an unreviewed-merge refusal backs
    after_gate = False  # the last user record was no-punt bouncing an unbacked BLOCKED: stop
    withheld: set[str] = set()  # actions the user's own prompts withhold - judged as the live hook judges them

    def close_message() -> None:
        nonlocal final, parts, called_tool
        joined = "\n".join(parts)
        if called_tool:
            final = None
        elif joined.strip():
            final = (joined, said_at)
        parts, called_tool = [], False

    def judge(follow: dict[str, Any] | None) -> None:
        nonlocal final, unbounced, after_gate
        if final is None or no_punt is None:
            return
        text, when = final
        final = None
        found = no_punt.hand_back(text)
        day = when[:10] or "(undated)"
        if "BLOCKED" in no_punt.closing_states(text):
            stats.blocked_stops += 1
            line = next((ln.strip() for ln in text.splitlines() if "BLOCKED" in ln), "")
            shown = CONTROL.sub("", " ".join(line.split()))[:110]
            if found is not None:
                stats.blocked_with_hand_back += 1
                shown += f"  (also {found.kind}: {CONTROL.sub('', found.phrase)!r})"
            backed = (
                no_punt.blocked_backed(text, turn_refused, withheld)
                if hasattr(no_punt, "withheld_in")
                else no_punt.blocked_backed(text, turn_refused)
            )
            if not backed:
                stats.blocked_unbacked += 1
                shown += "  (unbacked: no refused call in the turn, no user-held item named)"
            elif after_gate:  # the gate bounced the last stop and this one passed: tried, or only reworded
                stats.blocked_after_gate += 1
                shown += "  (passed right after a BLOCKED: bounce - tried, or reworded? read it)"
            report.blocked_seen.append((when, f"{day}  [{project}] {shown}"))
            if len(report.blocked_seen) > 200:
                report.blocked_seen = sorted(report.blocked_seen, reverse=True)[:8]
            return
        if found is None:
            return
        stats.hand_backs += 1
        if follow is not None and is_no_punt_feedback(follow):
            stats.hand_backs_bounced += 1
        else:
            unbounced = True  # a second hook's block may sit between the message and no-punt's bounce
        snippet = CONTROL.sub("", " ".join(text.split()))
        clean_phrase = CONTROL.sub("", found.phrase)
        report.hand_backs_seen.append((when, f"{day}  [{project}] {found.kind} {clean_phrase!r}  {snippet[:110]}"))
        if len(report.hand_backs_seen) > 200:  # dropped ones are older than all we keep
            report.hand_backs_seen = sorted(report.hand_backs_seen, reverse=True)[:8]

    with path.open("r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            if not any(
                k in line
                for k in ('"tool_use"', '"tool_result"', '"assistant"', '"user"', '"hookEvent"', "hook feedback:")
            ):
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(record, dict):
                continue
            when = record_time(record)
            if report.since and when and when[:10] < report.since:
                if no_punt is not None and hasattr(no_punt, "withheld_in") and no_punt.is_prompt(record):
                    message = record.get("message")  # a hold set before --since still holds, as in the live hook
                    content = message.get("content") if isinstance(message, dict) else None
                    if no_punt.command_of(content) == "clear":
                        withheld = set()
                    withheld = (withheld - no_punt.granted_in(record)) | no_punt.withheld_in(record)
                continue  # an undated record cannot be shown to be older, so it stays counted
            if when:
                dates.append(when[:10])
            scan_hook_record(record, report, when)
            scan_hook_feedback(record, report, when, fed_back)
            message = record.get("message")  # a string here (seen in the wild) must cost this record, not the run
            content = message.get("content") if isinstance(message, dict) else None
            kind = record.get("type")
            if kind == "assistant" and isinstance(message, dict):
                unbounced = False
                message_id: object = message.get("id") or record.get("uuid") or object()
                if message_id != current_id:
                    close_message()
                    current_id = message_id
                parts.append(text_of(content) if isinstance(content, list) else "")
                said_at = when or said_at
                if isinstance(content, list) and any(
                    isinstance(i, dict) and i.get("type") == "tool_use" for i in content
                ):
                    called_tool = True
            elif kind == "user" and not (
                isinstance(content, list)
                and any(isinstance(i, dict) and i.get("type") == "tool_result" for i in content)
            ):
                close_message()
                current_id = None
                if final is None and unbounced and is_no_punt_feedback(record):
                    stats.hand_backs_bounced += 1  # the bounce behind another hook's block
                    unbounced = False
                else:
                    judge(record)
                after_gate = is_no_punt_feedback(record) and BLOCKED_GATE in str(content)[:600]
                if no_punt is not None and no_punt.is_prompt(record):
                    turn_refused = False  # a real prompt starts a turn; hook feedback and meta records do not
                    if hasattr(no_punt, "withheld_in"):  # as no-punt's turn_so_far: /clear or a go-ahead releases
                        if no_punt.command_of(content) == "clear":
                            withheld = set()
                        withheld = (withheld - no_punt.granted_in(record)) | no_punt.withheld_in(record)
            # 2.1.300+ `api-request-blob` records repeat each request's calls and results: count them once.
            if kind not in ("user", "assistant") or not isinstance(content, list):
                continue
            for item in content:
                if not isinstance(item, dict):
                    continue
                if item.get("type") == "tool_use":
                    name = str(item.get("name", ""))
                    tool_input = item.get("input")
                    command = str(tool_input.get("command", "")) if isinstance(tool_input, dict) else ""
                    uid = str(item.get("id"))
                    pending[uid] = (name, command)
                    if no_punt is not None and no_punt.review_spawn(item):
                        reviewed = True
                    if name == "AskUserQuestion":
                        questions = tool_input.get("questions") if isinstance(tool_input, dict) else None
                        if not isinstance(questions, list):
                            questions = [None]
                        # Counted when the result arrives: a menu that no-ask blocked was never asked.
                        if uid in asked:  # no result ever came for the earlier one - it was still asked
                            count, recommended = asked.pop(uid)
                            stats.questions += count
                            stats.recommended += recommended
                        asked[uid] = (len(questions), sum(1 for q in questions if has_recommended(q)))
                elif item.get("type") == "tool_result":
                    uid = str(item.get("tool_use_id"))
                    raw = item.get("content")
                    body = raw if isinstance(raw, str) else text_of(raw)
                    denied = refused(body, item.get("is_error"))
                    if uid in asked:
                        count, recommended = asked.pop(uid)
                        if NOASK_BLOCK in body:
                            stats.blocked += count
                            continue
                        if not denied:
                            stats.questions += count
                            stats.recommended += recommended
                            continue
                    if denied:
                        stats.refusals += 1
                        if no_punt is None or no_punt.backs_blocked(body, reviewed):
                            turn_refused = True
                        name, command = pending.get(uid, ("?", ""))
                        report.refused_tools[name] += 1
                        if command:
                            report.refused_commands[leading_token(command)] += 1
    close_message()
    judge(None)
    # Menus whose result never arrived (session cut off) were still asked.
    for count, recommended in asked.values():
        stats.questions += count
        stats.recommended += recommended
    return (min(dates), max(dates)) if dates else None


def refused(body: str, is_error: object) -> bool:
    """A refusal is the result itself: an error result with its marker in the opening words. A Read or Grep of a
    file that merely mentions one does not count (the same test as no-punt's refused_body)."""
    body = TOOL_PREFIX.sub("", body, count=1)  # a 64-character tool name would push the marker past 80
    return is_error is True and any(0 <= body.find(marker) < 80 for marker in REFUSAL_MARKERS)


def scan_settings(path: Path, report: Report) -> None:
    if not path.is_file():
        report.notes.append(f"settings not found: {path}")
        return
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        report.notes.append(f"settings unreadable ({exc})")
        return
    allow = (data.get("permissions") or {}).get("allow") if isinstance(data, dict) else None
    if not isinstance(allow, list):
        return
    report.allow_total = len(allow)
    report.dead_allow = [
        rule for rule in allow if isinstance(rule, str) and rule.startswith("Bash(") and "*" not in rule
    ]


def mtime(path: Path) -> float | None:
    """Modification time, or None for a file that vanished or a dangling symlink."""
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def build_report(
    projects_dir: Path, settings: Path, sessions: int, since: str = "", *, hand_backs: bool = True
) -> Report:
    """Read the transcripts. `hand_backs=False` skips the only import this tool does.

    That import is `no-punt.py`, and on an installed machine that file IS the wired Stop hook - so
    `--health`, which promises to judge hook scripts without running any of them, asks for a report
    without hand-backs rather than loading one of the scripts it is about to judge.
    """
    report = Report(since=since, settings=str(settings))
    for hook in wired_hooks(settings)[0]:  # what a placeholder hook name in a transcript maps back to
        report.wired.setdefault(hook.event, []).append(hook.identity)
    no_punt: Any = None
    if hand_backs:
        no_punt, note = load_no_punt()
        if note:
            report.notes.append(note)
    # Only the lead's own transcripts: subagents (<project>/<session>/subagents/) and
    # Workflow agents (wf_* project dirs) cannot ask the user anything.
    by_mtime: dict[Path, float] = {}
    for candidate in projects_dir.rglob("*.jsonl"):
        if candidate.parent.name == "subagents" or candidate.parent.name.startswith("wf_"):
            continue
        stamp = mtime(candidate)
        if stamp is not None:
            by_mtime[candidate] = stamp
    files = sorted(by_mtime, key=by_mtime.__getitem__, reverse=True)[:sessions]
    if not files:
        report.notes.append(f"no transcripts under {projects_dir}")
        return report
    report.sessions = len(files)
    dates: list[str] = []
    for path in files:
        stats = report.projects.setdefault(path.parent.name, ProjectStats())
        stats.sessions += 1
        span: tuple[str, str] | None = None
        try:
            span = scan_transcript(path, stats, report, no_punt)
        except Exception as exc:  # one unreadable transcript costs its file, never the whole report
            report.notes.append(f"skipped {path.name}: {exc}")
        if span is not None:
            dates += [span[0], span[1]]
        elif not since:
            # Nothing in the file was dated: its mtime is the only date left. Under --since that
            # fallback lies - the file contributed nothing precisely because its records are older
            # than the window, and dating it by mtime prints a `first` that precedes `since`.
            stamp = by_mtime.get(path)
            if stamp is not None:
                dates.append(datetime.fromtimestamp(stamp, UTC).date().isoformat())
    if dates:
        report.first, report.last = min(dates), max(dates)
    scan_settings(settings, report)
    return report


def as_json(report: Report) -> dict[str, Any]:
    return {
        "sessions": report.sessions,
        "first": report.first,
        "last": report.last,
        "since": report.since,
        "questions": report.questions,
        "recommended": report.recommended,
        "blocked": report.blocked,
        "refusals": report.refusals,
        "hand_backs": report.hand_backs,
        "hand_backs_bounced": report.hand_backs_bounced,
        "blocked_stops": report.blocked_stops,
        "blocked_with_hand_back": report.blocked_with_hand_back,
        "blocked_unbacked": report.blocked_unbacked,
        "blocked_after_gate": report.blocked_after_gate,
        "blocked_examples": report.blocked_examples,
        "hook_fires": dict(report.hook_fires.most_common()),
        "hook_blocks": dict(report.hook_blocks.most_common()),
        "hook_notices": dict(report.hook_notices.most_common()),
        "hook_notice_last": dict(sorted(report.hook_notice_last.items())),
        "hooks_seen": {
            identity: {
                "fires": seen.fires,
                "blocks": seen.blocks,
                "notices": seen.notices,
                "last": seen.last,
                "events": seen.events,
            }
            for identity, seen in sorted(report.hooks.items(), key=lambda kv: (-kv[1].fires, kv[0]))
        },
        "allow_total": report.allow_total,
        "dead_allow": report.dead_allow,
        "refused_commands": dict(report.refused_commands.most_common()),
        "refused_tools": dict(report.refused_tools.most_common()),
        "projects": {
            name: {
                "sessions": p.sessions,
                "questions": p.questions,
                "recommended": p.recommended,
                "blocked": p.blocked,
                "refusals": p.refusals,
                "hand_backs": p.hand_backs,
                "hand_backs_bounced": p.hand_backs_bounced,
                "blocked_stops": p.blocked_stops,
                "blocked_with_hand_back": p.blocked_with_hand_back,
                "blocked_unbacked": p.blocked_unbacked,
                "blocked_after_gate": p.blocked_after_gate,
            }
            for name, p in sorted(report.projects.items())
        },
        "hand_back_examples": report.hand_back_examples,
        "notes": report.notes,
    }


def friction_root() -> Path:
    return Path(os.environ.get(FRICTION_ROOT_ENV) or DEFAULT_FRICTION_ROOT)


def save_reading(report: Report) -> Path:
    root = friction_root()
    root.mkdir(parents=True, exist_ok=True)
    data = as_json(report)
    data["recorded_at"] = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    target = root / f"{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}.json"
    target.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return target


def as_count(value: Any) -> int:
    """A count from a saved reading, which may predate the key or hold something that is not a number."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def history_text() -> str:
    """The saved readings as a table.

    Every column reads through `as_count`/`.get` with a default, and one unreadable file costs ONE ROW:
    readings saved by an older version lack today's keys, and a table that dies on the oldest of them
    would throw away the comparison the whole file exists for.
    """
    root = friction_root()
    files = sorted(root.glob("*.json")) if root.is_dir() else []
    if not files:
        return f"no saved readings under {root} (run with --record)"
    lines = ["recorded (UTC)        sessions  questions  recommended  blocked  refusals  hand-backs  dead rules  span"]
    for path in files:
        try:
            d = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(d, dict):
                continue
            q, r = as_count(d.get("questions")), as_count(d.get("recommended"))
            dead = d.get("dead_allow")
            since = str(d.get("since") or "")
            span = f"{d.get('first', '')}..{d.get('last', '')}" + (f" (since {since})" if since else "")
            lines.append(
                f"{str(d.get('recorded_at', path.stem))[:20]:<21} {as_count(d.get('sessions')):>8}  {q:>9}  "
                f"{pct(r, q):>11}  {as_count(d.get('blocked')):>7}  {as_count(d.get('refusals')):>8}  "
                f"{as_count(d.get('hand_backs')):>10}  {len(dead) if isinstance(dead, list) else 0:>10}  {span}"
            )
        except Exception as exc:  # one unreadable reading drops its row, never the table
            lines.append(f"{path.stem:<21} (unreadable: {exc!r})")
    return "\n".join(lines)


def pct(part: int, whole: int) -> str:
    return f"{100 * part // whole}%" if whole else "-"


def as_text(report: Report) -> str:
    window = f"{report.first}..{report.last}" if report.first else "no dated records"
    window += f" (since {report.since})" if report.since else ""
    lines = [f"friction report - {report.sessions} session(s), {window}", ""]
    lines.append(
        f"questions     {report.questions} asked via menus (AskUserQuestion), "
        f'{report.recommended} with a "(Recommended)" option ({pct(report.recommended, report.questions)}); '
        f"{report.blocked} blocked by no-ask"
    )
    tools = ", ".join(f"{n} {c}" for n, c in report.refused_tools.most_common(4))
    lines.append(f"refusals      {report.refusals} tool call(s) refused" + (f"  ({tools})" if tools else ""))
    lines.append(
        f"hand-backs    {report.hand_backs} message(s) ended a turn on a hand-back or a go-ahead request "
        f"(a bounced message and its rewrite both count), {report.hand_backs_bounced} bounced by no-punt; "
        f"{report.blocked_stops} turn(s) ended on BLOCKED:, {report.blocked_with_hand_back} still carrying a "
        f"hand-back, {report.blocked_unbacked} unbacked (no refused call in the turn, no user-held item named), "
        f"{report.blocked_after_gate} passed right after a BLOCKED: bounce"
    )
    fires, blocks, notices = (
        sum(report.hook_fires.values()),
        sum(report.hook_blocks.values()),
        sum(report.hook_notices.values()),
    )
    lines.append(
        f"hooks         {fires} firing(s) recorded, {blocks} block(s), {notices} fail-open notice(s) "
        "- a hook that succeeds quietly leaves no record, so run --health for liveness"
    )
    dead = len(report.dead_allow)
    lines.append(f"allow rules   {report.allow_total} entries, {dead} exact Bash rule(s) that never match again")
    if report.projects:
        lines += ["", "per project"]
        width = min(48, max(len(n) for n in report.projects))
        for name, p in sorted(report.projects.items()):
            lines.append(
                f"  {name[:48]:<{width}}  sessions {p.sessions:>3}  questions {p.questions:>3} "
                f"({p.recommended} recommended, {p.blocked} blocked)  "
                f"refusals {p.refusals:>3}  hand-backs {p.hand_backs:>3}"
            )
    if report.refused_commands:
        lines += ["", "refused commands (leading token)"]
        for token, count in report.refused_commands.most_common(10):
            lines.append(f"  {count:>3}  {token}")
    if report.hand_back_examples:
        lines += ["", "hand-back examples"]
        lines += [f"  {example}" for example in report.hand_back_examples]
    if report.blocked_examples:
        lines += ["", "BLOCKED: stops - the declared early ends, to be read, not trusted"]
        lines += [f"  {example}" for example in report.blocked_examples]
    if report.dead_allow:
        lines += ["", "dead allow rules (exact Bash entries - prefer `Bash(cmd *)`)"]
        lines += [f"  {CONTROL.sub('', rule)[:110]}" for rule in report.dead_allow[:12]]
        if len(report.dead_allow) > 12:
            lines.append(f"  ... and {len(report.dead_allow) - 12} more")
    if report.hooks:
        lines += ["", "hooks seen firing (identity from the hook's own command line)"]
        for identity, seen in sorted(report.hooks.items(), key=lambda kv: (-kv[1].fires, kv[0]))[:12]:
            detail = f"{seen.blocks} block(s), {seen.notices} notice(s)"
            lines.append(
                f"  {identity[:34]:<34}  {seen.fires:>4} firing(s), {detail:<26}  "
                f"last {seen.last[:10] or '(undated)'}  [{', '.join(seen.events)}]"
            )
    if report.hook_notices:
        lines += ["", "hook fail-open notices (a hook that could not do its job)"]
        lines += [
            f"  {n:>3}  last {report.hook_notice_last.get(text, '')[:10] or '(undated)'}  {text}"
            for text, n in report.hook_notices.most_common(8)
        ]
    if report.notes:
        lines += ["", "notes"]
        lines += [f"  {note}" for note in report.notes]
    return "\n".join(lines)


@dataclass
class WiredHook:
    event: str
    matcher: str
    command: str
    identity: str
    script: Path | None  # the .py the command names, already home-expanded; None for a non-python hook


def expand_home(text: str) -> str:
    """`$HOME`/`~` as the installers write them into settings.json - the shell expands these, we do not."""
    home = str(Path.home())
    for token in ("${HOME}", "$HOME", "%USERPROFILE%"):
        text = text.replace(token, home)
    return f"{home}/{text[2:]}" if text.startswith("~/") else text


def wired_hooks(settings: Path) -> tuple[list[WiredHook], list[str]]:
    """Every hook command in settings.json, with the script it names. Notes explain what could not be read."""
    hooks: list[WiredHook] = []
    notes: list[str] = []
    if not settings.is_file():
        return hooks, [f"settings not found: {settings}"]
    try:
        data = json.loads(settings.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        return hooks, [f"settings unreadable ({exc})"]
    events = data.get("hooks") if isinstance(data, dict) else None
    if not isinstance(events, dict):
        return hooks, [f"no hooks block in {settings}"]
    for event, groups in events.items():
        for group in groups if isinstance(groups, list) else []:
            if not isinstance(group, dict):
                continue
            matcher = str(group.get("matcher") or "(any)")
            for entry in group.get("hooks") if isinstance(group.get("hooks"), list) else []:
                if not isinstance(entry, dict) or not entry.get("command"):
                    continue
                command = str(entry.get("command"))
                # Exec form: "args" holds the script, and a transcript names the hook as command and args
                # joined by spaces, unquoted (measured 2026-10-06, 2.1.290).
                args = [str(a) for a in entry.get("args") or []] if isinstance(entry.get("args"), list) else None
                if args is not None:
                    command = " ".join([command, *args])
                script: Path | None = None
                for token in args if args is not None else shell_tokens(command):
                    if token.lower().endswith(".py"):
                        script = Path(expand_home(token))
                        break
                hooks.append(WiredHook(str(event), matcher, command, hook_identity(command), script))
    return hooks, notes


def script_verdict(script: Path | None) -> str:
    """Does the wired script exist, and is it still valid Python?

    `ast.parse` and nothing else: importing a hook script runs its module body, and a health check that
    executes the thing it is checking is a way to break the machine it is meant to reassure you about.
    """
    if script is None:
        return "skipped - not a python hook"
    if not script.is_file():
        return "BROKEN - script missing"
    try:
        ast.parse(script.read_text(encoding="utf-8-sig"))
    except SyntaxError as exc:
        return f"BROKEN - does not parse (line {exc.lineno})"
    except (OSError, ValueError) as exc:
        return f"UNKNOWN - unreadable ({exc})"
    return "ok - exists, parses"


def liveness(hook: WiredHook, report: Report) -> str:
    """When this hook was last seen firing - and, when it was never seen, what that does and does not mean.

    Silence is never by itself a fault verdict. Whether a firing leaves a record is a property of the
    SCRIPT, not of the event: `no-ask` that allowed, `pycheck` that found nothing, `ledger.py recall`
    with no ledger to print and `cat <model-policy>` with no such file all exit 0 with nothing to say,
    and Claude Code records nothing at all for them - on SessionStart as much as on PreToolUse. An event
    that "adds context on every firing" does not exist; only a script that always speaks does, and this
    file cannot tell which is which. Calling that "dead" is the false alarm this function must not raise.

    What it CAN separate is "no evidence about this script" from "no evidence this event fired at all".
    A `hook_additional_context` record carries no command, so it is filed under its hookName and can
    never be attributed to a script: with one of those on the event, the wiring is demonstrably live
    even though this particular hook cannot be found in it. That is worth saying, and it is not a fault.
    """
    seen = report.hooks.get(hook.identity)
    guessed = report.hooks.get(f"{hook.identity}{BY_POSITION}")  # a `command hook N` mapped by its position
    if seen is not None:
        extra = f"; +{guessed.fires} more by position" if guessed is not None else ""
        return f"last fired {seen.last[:10] or '(undated)'} ({seen.fires} firing(s), {seen.blocks} block(s){extra})"
    if guessed is not None:
        return (
            f"last fired {guessed.last[:10] or '(undated)'} by position ({guessed.fires} firing(s), "
            f"{guessed.blocks} block(s)) - `command hook N` mapped through these settings"
        )
    script = hook.identity.split(" ")[0]  # same script, other arguments: still evidence the file runs
    matches = [s for name, s in report.hooks.items() if name.split(" ")[0] == script]
    if matches:
        return f"script seen {max(m.last for m in matches)[:10] or '(undated)'} under other arguments"
    anonymous = [s for s in report.hooks.values() if s.commandless and hook.event in s.events]
    if anonymous:
        when = max(s.last for s in anonymous)[:10] or "(undated)"
        return f"event seen firing {when} (record carries no command; cannot attribute to this script)"
    return "not seen - a hook is recorded only when it blocks, warns or injects context"


def health_text(settings: Path, report: Report) -> str:
    hooks, notes = wired_hooks(settings)
    window = f"{report.first}..{report.last}" if report.first else "no dated records"
    lines = [
        f"hook health - {len(hooks)} hook(s) wired in {settings}",
        f"transcripts read: {report.sessions} session(s), {window}"
        + (f", since {report.since}" if report.since else ""),
        "",
    ]
    for hook in hooks:
        name = hook.identity if hook.script is not None else clean_line(hook.command)[:34]
        lines.append(
            f"  {hook.event[:14]:<14} {hook.matcher[:24]:<24} {name[:34]:<34} "
            f"{script_verdict(hook.script):<28} {liveness(hook, report)}"
        )
    if not hooks:
        lines.append("  (none)")
    for note in notes + report.notes:
        lines.append(f"  note: {note}")
    return "\n".join(lines)


# ------------------------------------------------------------------------------------------ --corrections
# Lauren Tan's `/correct` (pstack): a mistake class counts once it happened twice, and is then fixed at the
# highest level that fits - architecture, a type, a lint rule whose error names the fix, a hook, a test, docs
# last. This mode mines the corrections, clusters them by keyword and shape (no model), and proposes one
# enforcer per recurring class. It reports and proposes; it never drives a loop.
CORRECTION_WINDOW_DAYS = 30  # --corrections without --since reads this many days back
CORRECTION_MIN_SESSIONS = 2  # a class is reported once it happened in this many sessions
CORRECTION_EXAMPLES = 3
UNCLASSIFIED_SHOWN = 10  # keyword clusters no class matched: the text view prints the widest; --json has all
SHORT_PROMPT = 300  # a weak marker ("don't") or a re-ask counts only in a prompt this short: briefs are full of them
REVIEW_FINDING = re.compile(r"^\s*(?:[-*]\s*)?\[(CRITICAL|HIGH|MEDIUM)\]\s*(.+)$", re.MULTILINE)
REVIEW_MARKERS = (b"[CRITICAL]", b"[HIGH]", b"[MEDIUM]")  # LOW and INFO are not corrections
COMMAND_ARGS = re.compile(r"<command-args>(.*?)</command-args>", re.DOTALL)
TAG_BLOCK = re.compile(r"<([a-z][a-z-]*)>.*?</\1>", re.DOTALL)
NOT_A_PROMPT = ("<", "[Request interrupted", "Caveat:", "Base directory for this skill")
STRONG_MARKER = re.compile(
    r"\b(?:i said|i told (?:you|u)|i asked (?:you|u|for)|again|why did (?:you|u)|(?:you|u) didn'?t|(?:you|u) forgot"
    r"|not what i|misunderst\w*|wrong|incorrect|makes no sense|i don'?t understand|that'?s not|how many times"
    r"|tired of|stop (?:doing|asking|making|it|that))\b"
)
OPENING_MARKER = re.compile(r"^\W*(?:no|nope|nah|wait|stop)\b")
WEAK_MARKER = re.compile(r"\b(?:don'?t|dont|do not|never|instead)\b")
PATH_LIKE = re.compile(
    r"(?:[a-z]:)?(?:[\\/][\w.~$-]+){2,}|\b[\w.-]+\.(?:py|md|json|jsonl|ya?ml|toml|ps1|sh|ts|js)(?::\d+(?:-\d+)?)?"
)
WORD = re.compile(r"[a-z][a-z'-]{3,}")
STOPWORDS = frozenset(
    "this that with have what please should would could about there their then than make just like also some more"
    " when where which from into your they them were been being does done dont don't want need here only very"
    " will shall still again other these those after before because while every each much many such same into"
    " over under while path file line lines the and for are not but you can its it's lets let's sure okay think"
    " know right thing things something really maybe yes yeah well good time".split()
)


@dataclass(frozen=True)
class CorrectionClass:
    name: str
    pattern: re.Pattern[str]
    level: str  # architecture | type | lint | hook | test | doc - the highest that fits
    enforcer: str
    message: str  # a draft root-cause error message: what the enforcer would print, naming the fix


@dataclass
class Correction:
    source: str  # prompt | re-ask | hook | review
    text: str  # normalised: what classification reads
    excerpt: str
    session: str
    project: str
    file: str
    when: str
    shape: str = ""  # a hook bounce's header: the cluster when no class matches
    forced: str = ""  # a class decided by context rather than by the words (a re-ask after a hand-back)


def _cc(name: str, pattern: str, level: str, enforcer: str, message: str) -> CorrectionClass:
    return CorrectionClass(name, re.compile(pattern), level, enforcer, message)


GO_AHEAD = "stopped to ask for a go-ahead"
# Ordered most specific first: a correction joins the first class whose pattern its normalised text matches.
CORRECTION_CLASSES: tuple[CorrectionClass, ...] = (
    _cc(
        "unbacked BLOCKED: stop",
        r"blocked: is a claim",
        "hook",
        "hook (exists: no-punt's BLOCKED gate). Recurring bounces mean the gate catches what the prompt does not "
        "prevent: add each bounced line as a no-punt fixture and keep the gate's message naming the refused call",
        "BLOCKED: names nothing this turn tried and was refused - run the step; if a tool refuses it, quote the "
        "refusal on the BLOCKED: line.",
    ),
    _cc(
        "DONE: claimed before its check ran",
        r"done: is a claim",
        "hook",
        "hook (exists: no-punt completion gate); add the bounced closes as fixtures",
        "DONE: rests on `<check>`, which has not run since the last edit - run it and quote its result.",
    ),
    _cc(
        "report says passed, the run did not",
        r"claims validation passed|failed, but your message does not say|(?:you|u) said .{0,40}pass",
        "architecture",
        "architecture: the report quotes witness lines (scripts/witness.py) for every RAN entry instead of the "
        "agent's prose, so a failed or missing run cannot read as passed; check-evidence stays as the backstop",
        "The report says passed, but the last <kind> run exited non-zero: quote the witness line for `<cmd>` "
        "instead of summarising it.",
    ),
    _cc(
        GO_AHEAD,
        r"go-ahead|stops to ask|shall i\b|should i\b|want me to|do you want|your call|let me know|just do it"
        r"|go ahead|you decide|don'?t ask|keep going|why did (?:you|u) stop",
        "hook",
        "hook (exists: no-punt). Each re-ask after an unbounced hand-back is a phrasing it missed: add the phrase "
        "to GO_AHEAD_PATTERNS with a test built from the excerpt",
        "The turn ended on a go-ahead request ('<phrase>'): take the option you would recommend, state it as "
        "`Assumption:`, and do it.",
    ),
    _cc(
        "work handed back to the user",
        r"assigns a step to the user|hands work back|lists work as still open|still open|left (?:open )?for you"
        r"|for you to (?:run|do|decide)|yours to (?:run|decide)|only you can",
        "hook",
        "hook (exists: no-punt hand-back classes); add the bounced phrasings as fixtures",
        "'<phrase>' hands a step to the user that no tool refused: do it, or quote the refusal on a BLOCKED: line.",
    ),
    _cc(
        "edited without running a check",
        r"ran no validation|without (?:running|validation|testing)|did (?:you|u) (?:actually )?(?:run|test|check)"
        r"|not (?:been )?(?:run|tested|verified)|unverified",
        "hook",
        "hook (PostToolUse Edit|Write): run the quick tier for the edited file (`scripts/test-scope.py --cmd`) "
        "right after the edit and append its result, so the Stop-time 'ran no validation' bounce cannot arise",
        "Edited <file>; no check covering it has run since - run `<quick-tier command>` and report its result.",
    ),
    _cc(
        "a figure or claim no committed code produces",
        r"not backed|appears in no|no committed code|not supported by|does not match|contradict|inferred"
        r"|claimed but never|no script output",
        "test",
        "test: every figure in a note or report carries a `source:` pointer to the command that prints it; a test "
        "greps the notes for numbers without one",
        "<file>:<line> states a number that no committed script prints - add `source: <command>` or drop it.",
    ),
    _cc(
        "change without a test",
        r"no test|not tested|untested|tests? (?:can|could) pass|without a test|regression test|not covered|coverage",
        "test",
        "test: the quick tier (scripts/test-scope.py) fails when a changed source file has no test that imports it",
        "<file> changed but no test exercises <function> - add the failing case first.",
    ),
    _cc(
        "Python version compatibility",
        r"python ?3\.1\d|\b3\.1[0-4]\b|\bpy3\d\b|is_junction|target-version|requires-python",
        "lint",
        'lint: pin ruff `target-version = "py311"` and ty `python-version = "3.11"`, so a 3.12+ API fails the '
        "edit hook instead of a CI leg",
        "`<api>` does not exist on Python 3.11, the oldest version this project supports - use <fallback>.",
    ),
    _cc(
        "Windows / shell / encoding portability",
        r"windows|powershell|cmd\.exe|\bcrlf\b|line ending|backslash|\butf-?8\b|encoding|\bbom\b|cp1252"
        r"|path separator|git bash",
        "test",
        "test: a fixture in the Windows shape (BOM, CRLF, backslash path) run on the windows-latest CI leg",
        "<function> breaks on <shape> input from Windows - normalise at the boundary (utf-8-sig, splitlines, pathlib).",
    ),
    _cc(
        "branch state in a shared checkout",
        r"worktree|git (?:switch|stash|reset|checkout)|wrong branch|on main\b|force-?push|rebase|shared checkout",
        "hook",
        "hook (exists: guard-shared-checkouts); extend its refusal to the command shapes in the excerpts",
        "`git <verb>` changes branch state in a checkout other sessions share - work in your own worktree.",
    ),
    _cc(
        "GitHub identity",
        r"gh auth|github account|wrong account|gh_token",
        "hook",
        "hook (PreToolUse Bash): refuse `gh auth switch`; require the per-command GH_TOKEN form",
        "`gh auth switch` changes the account for every session - prefix the command with "
        "GH_TOKEN=$(gh auth token -u <account>) instead.",
    ),
    _cc(
        "unhandled None / NaN / exception",
        r"typeerror|keyerror|attributeerror|\bnan\b|\bnone\b|raises|crash|traceback|unhandled",
        "type",
        "type: declare the value optional (`X | None`) and keep ty on the module, so an unnarrowed use fails the "
        "edit hook",
        "`<expr>` can be None/NaN here - narrow it (`if x is None: ...`) before use.",
    ),
    _cc(
        "documentation contradicts the code",
        r"documented as|docstring|readme|comment says|out of date|\bstale\b|outdated|docs? (?:says|claims)",
        "test",
        "test: assert the documented value against the code (import the constant and compare it with the doc line)",
        "<doc>:<line> says <claim>, the code does <actual> - change one and pin both with a test.",
    ),
    _cc(
        "change outside the asked scope",
        r"didn'?t ask|not asked|unrelated|out of scope|off-limits|too heavyweight|over-?engineer"
        r"|only (?:change|touch|edit)|revert",
        "hook",
        "hook (PreToolUse Edit|Write): refuse an edit outside the spawn's OWNED list and name the list",
        "<file> is outside OWNED (<owned>) - report it as FOUND instead of editing it.",
    ),
    _cc(
        "slow or costly path",
        r"\bslow\b|timeout|timed out|too long|every (?:live )?pass|expensive|latency",
        "test",
        "test: a time or call budget on the path named in the excerpts, failing when it is exceeded",
        "<path> took <n> s against a budget of <b> s - cache or batch <call>.",
    ),
    _cc(
        "misread the request",
        r"misunderst\w*|not what i|i (?:just )?meant|when i said|i said|i told (?:you|u)|i asked|already told",
        "doc",
        "doc (skill step): restate the ask as `Understood: <goal>; done means <check>` before the first edit; "
        "promote to a Stop check if it recurs after that",
        "Restate the request before acting: 'Understood: <goal>; done means <check>'.",
    ),
    _cc(
        "unclear report",
        r"i don'?t understand|what do (?:you|u) mean|makes no sense|explain|what is this|confus",
        "doc",
        "doc (report template): answer first, define each term on first use, no internal label without a gloss",
        "The report uses '<term>' without defining it - lead with the answer and gloss each term.",
    ),
    _cc(
        "the same mistake again",
        r"\bagain\b|every time|keep (?:making|doing|getting)|same mistake|how many times|tired of",
        "test",
        "test: pin the first occurrence as a regression test the fix must keep green, so the next one fails CI "
        "instead of reaching the user",
        "Regression of <earlier mistake>: test_<name> pins its first occurrence.",
    ),
)
CLASS_BY_NAME = {cls.name: cls for cls in CORRECTION_CLASSES}


def subagent_role(path: Path) -> str:
    """The `agentType` Claude Code writes beside a subagent transcript (`<agent>.meta.json`), lower-cased and
    without a plugin prefix; "" when there is none (128 of 2,972 subagent transcripts here, 2026-12-04)."""
    meta = path.with_name(path.name[: -len(".jsonl")] + ".meta.json")
    try:
        data = json.loads(meta.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return ""
    kind = data.get("agentType") if isinstance(data, dict) else None
    return kind.strip().lower().rsplit(":", 1)[-1] if isinstance(kind, str) else ""


def normalise(text: str) -> str:
    return " ".join(PATH_LIKE.sub(" <path> ", text.lower()).split())


def prompt_words(record: dict[str, Any]) -> str | None:
    """The user's own words in a real prompt, or None for tool results, hook feedback, meta and tag-only records."""
    if record.get("isMeta") is True:
        return None
    message = record.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, list):
        if any(isinstance(i, dict) and i.get("type") == "tool_result" for i in content):
            return None
        content = text_of(content)
    if not isinstance(content, str) or HOOK_FEEDBACK.match(content):
        return None
    args = COMMAND_ARGS.search(content)
    if args:
        content = args.group(1)
    elif content.lstrip().startswith(NOT_A_PROMPT):
        return None
    words = " ".join(CONTROL.sub("", TAG_BLOCK.sub(" ", content)).split())
    return words or None


def correction_marker(words: str) -> re.Match[str] | None:
    """Where a prompt pushes back on the agent, or None. Weak markers count only in a short prompt."""
    low = words.lower()
    head = low[:SHORT_PROMPT]
    found = OPENING_MARKER.match(head) or STRONG_MARKER.search(head)
    if found is None and len(low) <= SHORT_PROMPT:
        found = WEAK_MARKER.search(low)
    return found


def hook_correction(content: str) -> tuple[str, str] | None:
    """(shape, reason) of a Stop-hook bounce: its header without the role, and the first line saying why."""
    match = HOOK_FEEDBACK.match(content)
    if match is None:
        return None
    lines = [ln.strip() for ln in match.group(3).strip().splitlines() if ln.strip()]
    if not lines:
        return None
    shape = re.sub(r"\s*\((?:lead|[\w-]+)\)\.?$", "", lines[0]).rstrip(".")
    reason = next((ln for ln in lines[1:] if not ln.startswith(("-", "$", "The task for this turn"))), "")
    return shape, reason


def review_findings(text: str) -> list[str]:
    return [m.group(2).strip() for m in REVIEW_FINDING.finditer(text)]


def finding_excerpt(finding: str) -> str:
    """A finding without its leading location (`path:12-14 - problem` reads as `problem`)."""
    head, sep, tail = finding.partition(" - ")
    return tail if sep and re.search(r"[:/\\.]", head) and tail else finding


def scan_corrections(path: Path, root: Path, since: str, seen: set[str], no_punt: Any) -> list[Correction]:
    """The corrections one transcript holds. Reads bytes and parses only lines that can carry one: a 5.8 GB
    window parsed whole took 244 s (2026-12-04), most of it tool results no correction lives in."""
    rel = path.relative_to(root)
    project = rel.parts[0] if len(rel.parts) > 1 else root.name
    sub = "subagents" in rel.parts
    session = rel.parts[rel.parts.index("subagents") - 1] if sub else path.stem
    lead = not sub and not path.parent.name.startswith("wf_")
    review = sub and subagent_role(path) == "review"
    file = rel.as_posix()
    found: list[Correction] = []
    last_text: list[str] = []  # the lead's text since its last tool call: what the next prompt answers

    def add(source: str, text: str, excerpt: str, when: str, key: str, **extra: str) -> None:
        if key in seen:
            return  # a resumed or relocated session repeats its records
        seen.add(key)
        found.append(Correction(source, normalise(text), clean_line(excerpt), session, project, file, when, **extra))

    with path.open("rb") as handle:
        for raw in handle:
            if raw.startswith(b'{"type":"'):
                continue  # non-conversation records, the 2.1.300+ api-request-blob copies among them
            if b"hook feedback:" in raw:
                pass
            elif lead:
                if b'"tool_result"' in raw:
                    continue
                if b'"assistant"' in raw:
                    if b'"tool_use"' in raw:
                        last_text.clear()
                        continue
                    if b'"text"' not in raw:
                        continue
                elif b'"user"' not in raw:
                    continue
            elif not (review and any(marker in raw for marker in REVIEW_MARKERS)):
                continue
            try:
                record = json.loads(raw)
            except ValueError:
                continue
            kind = record.get("type") if isinstance(record, dict) else None
            if kind not in ("user", "assistant"):
                continue  # a blob copy written with other spacing still stops here
            when = record_time(record)
            if since and when and when[:10] < since:
                continue
            day = when[:10]
            uid = str(record.get("uuid") or "") or f"{file}:{len(found)}:{raw[:200]!r}"
            message = record.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            if kind == "assistant":
                blocks = content if isinstance(content, list) else []
                texts = [str(b.get("text", "")) for b in blocks if isinstance(b, dict) and b.get("type") == "text"]
                if lead:
                    last_text.extend(texts)
                    continue
                texts += [
                    str((b.get("input") or {}).get("message", ""))
                    for b in blocks
                    if isinstance(b, dict) and b.get("type") == "tool_use" and isinstance(b.get("input"), dict)
                ]
                for finding in review_findings("\n".join(texts)):
                    key = f"review:{session}:{normalise(finding)}"
                    add("review", finding, finding_excerpt(finding), day, key)
                continue
            if isinstance(content, str) and (bounce := hook_correction(content)) is not None:
                last_text.clear()  # the bounced message is not what the next prompt answers
                shape, reason = bounce
                add("hook", f"{shape}. {reason}", f"{shape} | {reason}", day, f"hook:{uid}", shape=shape)
                continue
            if not lead:
                continue
            words = prompt_words(record)
            if words is None:
                continue
            answered, last_text[:] = "\n".join(last_text), []
            marker = correction_marker(words)
            if marker is not None:
                start = max(0, marker.start() - 40)
                add("prompt", words, ("..." if start else "") + words[start:], day, f"prompt:{uid}")
            elif answered and len(words) <= SHORT_PROMPT and no_punt is not None:
                try:
                    handed = no_punt.hand_back(answered)
                except Exception:  # the detector is another script; its failure costs this check only
                    handed = None
                if handed is not None:
                    excerpt = f"{words}  (after: {CONTROL.sub('', str(handed.phrase))!r})"
                    add("re-ask", words, excerpt, day, f"re-ask:{uid}", forced=GO_AHEAD)
    return found


def collect_corrections(
    projects_dir: Path, since: str, project: str, no_punt: Any
) -> tuple[list[Correction], int, list[str]]:
    """Every correction dated on or after `since` in the transcripts under `projects_dir`.

    A file last written before `since` cannot hold a record after it, so it is not opened: that is what keeps a
    bounded window fast. Returns the corrections, the number of transcripts read and notes.
    """
    cutoff = datetime.fromisoformat(since).replace(tzinfo=UTC).timestamp() - 86400  # a day of timezone slack
    notes: list[str] = []
    corrections: list[Correction] = []
    seen: set[str] = set()
    read = 0
    for path in sorted(projects_dir.rglob("*.jsonl")):
        rel = path.relative_to(projects_dir)
        if project and (len(rel.parts) < 2 or project.lower() not in rel.parts[0].lower()):
            continue
        stamp = mtime(path)
        if stamp is None or stamp < cutoff:
            continue
        read += 1
        try:
            corrections += scan_corrections(path, projects_dir, since, seen, no_punt)
        except Exception as exc:  # one unreadable transcript costs its file, never the whole report
            notes.append(f"skipped {rel.as_posix()}: {exc}")
    return corrections, read, notes


def classify(correction: Correction) -> CorrectionClass | None:
    if correction.forced:
        return CLASS_BY_NAME[correction.forced]
    return next((cls for cls in CORRECTION_CLASSES if cls.pattern.search(correction.text)), None)


def fallback_keys(unmatched: list[Correction]) -> list[str]:
    """A cluster for each correction no class matched: a hook bounce by its header, anything else by its most
    widespread salient word - the word found in the most sessions among the unmatched."""
    words_of = [{w for w in WORD.findall(c.text) if w not in STOPWORDS} for c in unmatched]
    sessions_of: dict[str, set[str]] = {}
    for c, words in zip(unmatched, words_of, strict=True):
        for word in words:
            sessions_of.setdefault(word, set()).add(c.session)
    keys: list[str] = []
    for c, words in zip(unmatched, words_of, strict=True):
        if c.source == "hook":
            keys.append(f"unclassified hook bounce: {c.shape}")
            continue
        best = max(sorted(words), key=lambda w: len(sessions_of[w]), default="")
        keys.append(f"unclassified {c.source}: '{best}'" if best else f"unclassified {c.source}")
    return keys


def correction_report(
    corrections: list[Correction], transcripts: int, since: str, project: str, notes: list[str]
) -> dict[str, Any]:
    groups: dict[str, list[Correction]] = {}
    classes: dict[str, CorrectionClass | None] = {}
    unmatched: list[Correction] = []
    for c in corrections:
        cls = classify(c)
        if cls is None:
            unmatched.append(c)
            continue
        groups.setdefault(cls.name, []).append(c)
        classes[cls.name] = cls
    for c, key in zip(unmatched, fallback_keys(unmatched), strict=True):
        groups.setdefault(key, []).append(c)
        classes.setdefault(key, None)
    recurring: list[dict[str, Any]] = []
    single = 0
    for name, items in groups.items():
        sessions = {c.session for c in items}
        if len(sessions) < CORRECTION_MIN_SESSIONS:
            single += 1
            continue
        cls = classes[name]
        newest = sorted(items, key=lambda c: (c.when, c.file), reverse=True)
        examples: list[Correction] = []
        for c in newest:  # one per session first, so the examples show the recurrence
            if len(examples) < CORRECTION_EXAMPLES and all(e.session != c.session for e in examples):
                examples.append(c)
        recurring.append(
            {
                "class": name,
                "classified": cls is not None,
                "count": len(items),
                "sessions": len(sessions),
                "sources": dict(Counter(c.source for c in items).most_common()),
                "level": cls.level if cls else "doc",
                "enforcer": cls.enforcer
                if cls
                else "none proposed: no class matches - read the examples, name the mistake, and add a "
                "CorrectionClass with the highest-level enforcer that fits",
                "message": cls.message if cls else "",
                "examples": [{"date": e.when, "file": e.file, "source": e.source, "text": e.excerpt} for e in examples],
            }
        )
    recurring.sort(key=lambda r: (not r["classified"], -r["sessions"], -r["count"], r["class"]))
    return {
        "since": since,
        "project": project,
        "transcripts": transcripts,
        "corrections": len(corrections),
        "by_source": dict(Counter(c.source for c in corrections).most_common()),
        "min_sessions": CORRECTION_MIN_SESSIONS,
        "recurring": recurring,
        "single_session_classes": single,
        "notes": notes,
    }


def corrections_text(report: dict[str, Any]) -> str:
    sources = ", ".join(f"{k} {v}" for k, v in report["by_source"].items()) or "none"
    scope = f"project {report['project']}" if report["project"] else "all projects"
    lines = [
        f"corrections since {report['since']} ({scope})"
        f": {report['transcripts']} transcripts, {report['corrections']} corrections ({sources})",
        f"classes recurring in >= {report['min_sessions']} sessions: {len(report['recurring'])}"
        f" (single-session classes not shown: {report['single_session_classes']})",
        "a report, not a loop: each class proposes one enforcer at the highest level that fits"
        " (architecture > type > lint > hook > test > doc); prove it fails on an example before adding it",
    ]
    unclassified = [row for row in report["recurring"] if not row["classified"]]
    shown = [row for row in report["recurring"] if row["classified"]] + unclassified[:UNCLASSIFIED_SHOWN]
    for n, row in enumerate(shown, 1):
        sources = ", ".join(f"{k} {v}" for k, v in row["sources"].items())
        lines += ["", f"{n:2}. {row['class']} - {row['count']} in {row['sessions']} sessions ({sources})"]
        lines.append(f"    enforcer ({row['level']}): {row['enforcer']}")
        if row["message"]:
            lines.append(f"    message:  {row['message']}")
        lines += [f"    {e['date'] or '(undated)'}  {e['file']}  [{e['source']}] {e['text']}" for e in row["examples"]]
    if len(unclassified) > UNCLASSIFIED_SHOWN:
        more = len(unclassified) - UNCLASSIFIED_SHOWN
        lines += ["", f"{more} more unclassified recurring clusters: --json lists all"]
    lines += [f"  note: {note}" for note in report["notes"]]
    return "\n".join(lines)


def valid_date(text: str) -> bool:
    try:
        datetime.fromisoformat(text)
    except ValueError:
        return False
    return True


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="backslashreplace")
            except ValueError:
                pass
    parser = argparse.ArgumentParser(description="Report how often Claude Code asked, was refused, or handed back.")
    parser.add_argument("--sessions", type=int, default=50, help="most recent transcripts to read (default 50)")
    parser.add_argument("--projects-dir", type=Path, default=Path.home() / ".claude" / "projects")
    parser.add_argument("--settings", type=Path, default=Path.home() / ".claude" / "settings.json")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    parser.add_argument("--record", action="store_true", help="also save this reading under FRICTION_ROOT")
    parser.add_argument("--history", action="store_true", help="print saved readings and exit")
    parser.add_argument("--health", action="store_true", help="check the wired hooks themselves; writes nothing")
    parser.add_argument("--since", default="", metavar="YYYY-MM-DD", help="ignore records older than this date")
    parser.add_argument(
        "--corrections",
        action="store_true",
        help="report recurring correction classes with a proposed enforcer each (default window: 30 days)",
    )
    parser.add_argument("--project", default="", metavar="SLUG", help="--corrections: project dirs containing SLUG")
    args = parser.parse_args(argv)
    if args.since and not (ISO_DATE.match(args.since) and valid_date(args.since)):
        print(f"friction: --since wants YYYY-MM-DD, got {args.since!r}", file=sys.stderr)
        return 2
    if args.history:
        print(history_text())
        return 0
    if not args.projects_dir.is_dir():
        print(f"friction: no transcripts - {args.projects_dir} is not a directory", file=sys.stderr)
        return 0
    if args.corrections:  # a report over every session in the window; --sessions and --record do not apply
        since = args.since or (datetime.now(UTC).date() - timedelta(days=CORRECTION_WINDOW_DAYS)).isoformat()
        no_punt, note = load_no_punt()  # for re-asks: a short prompt right after a hand-back it would flag
        found, read, notes = collect_corrections(args.projects_dir, since, args.project, no_punt)
        if note:
            notes.append(f"re-asks not counted: {note}")
        result = correction_report(found, read, since, args.project, notes)
        print(json.dumps(result, indent=2, ensure_ascii=False) if args.json else corrections_text(result))
        return 0
    # --health judges hook scripts, so it must not import one: no hand-backs means no no-punt.py load.
    report = build_report(
        args.projects_dir, args.settings, max(1, args.sessions), args.since, hand_backs=not args.health
    )
    if args.health:  # liveness, not friction: reads the wiring, writes nothing, ignores --record
        print(health_text(args.settings, report))
        return 0
    print(json.dumps(as_json(report), indent=2, ensure_ascii=False) if args.json else as_text(report))
    if args.record:
        saved = save_reading(report)
        print(f"saved: {saved}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # a CLI, not a hook: say what broke, exit non-zero, no traceback
        print(f"friction: unexpected error ({exc!r})", file=sys.stderr)
        sys.exit(1)
