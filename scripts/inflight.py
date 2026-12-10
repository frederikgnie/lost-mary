#!/usr/bin/env python3
"""inflight: record what a turn leaves running, check later whether it is still alive, keep a resume note.

Why this exists
---------------
A `/lost-mary` turn may close on `IN FLIGHT: <agent or branch>` - work that goes on after the turn.
Nothing checked that it did. On 2026-12-10 a session closed IN FLIGHT on a review subagent and a
background eval; both died when that session ended, and nobody noticed until a person asked another
session to take over, which then rebuilt the state from a 15 MB transcript. This is the root audit of
Lauren Tan's pstack (an agent with nothing new past its recorded stuck-after runtime is replaced) and
her pause-safely note, as two hook entry points of one script.

stop (Stop hook, the lead)
    When the turn leaves work in flight - its final message carries an `IN FLIGHT:` line, or the
    payload's `background_tasks` lists a task that has not ended - it writes, per session,
      <state>/inflight/<repo>/<session_id>.json   the items, each with what shows it is alive
      <state>/inflight/<repo>/<session_id>.md     the resume note
    and a turn that leaves nothing in flight removes that session's pair (its work landed or was
    dropped; the next close says which). An item is a background task (id, type, description, its
    output file and subagent transcript) or the IN FLIGHT line itself with the products it names: a
    path (in backticks or with a slash, under the cwd or absolute), a local branch (its tip is
    recorded), `stuck after <n>m|h` (default 30 minutes, `$LOST_MARY_STUCK_AFTER` in minutes).
    Then it runs the check below over OTHER sessions' records not yet reported to this session and,
    when one is dead or stalled, says so in `systemMessage` - shown to the user; it never blocks
    and never continues the turn (Stop `additionalContext` would).

start (SessionStart hook)
    Prints, into the new session's context, the check over other sessions' records (dead and
    stalled items only) and the resume notes of sessions that are no longer running or have a dead
    or stalled item - each record at most once per session. On `compact` and `clear` the session's
    own note is printed again, since the context that held it is gone.

check (both)
    Liveness is judged by side effects, never by status text:
      produced  a product the line names moved after the record (a newer mtime under the path, a
                branch tip other than the recorded one) - left alone;
      dead      a background task whose owning session is no longer running (no
                `~/.claude/sessions/<pid>.json` naming it with a live pid): background shells and
                subagents end with their session;
      stalled   nothing it watches (output file, subagent transcript, products) changed for longer
                than its stuck-after time - the newest side effect, or the record time when there
                is none, is the clock;
      live      anything else - left alone.
    The status a payload gives a task is used only to decide what to RECORD (a task already
    `completed` is not in flight), never to judge it alive.

list / dismiss <session|all> (CLI)
    `list` prints every record of the cwd's repository with its verdicts; `dismiss` removes a
    session's record and note once a successor has taken the work over. Records older than
    KEEP_DAYS are dropped on every run.

The repository is the key, not Claude Code's project directory: a worktree is a project of its own
there, while a successor session usually starts in the main checkout or another worktree. The key is
`git rev-parse --git-common-dir` of the cwd, else the transcript's directory name, else the cwd.

Runtime dependencies (capabilities.md): Stop `session_id`, `cwd`, `transcript_path`,
`last_assistant_message`, `background_tasks` (documented: `id`, `type`, `status`, `description`,
`command`, `agent_type`, `name`; no output path); SessionStart `session_id`, `cwd`, `source`,
`transcript_path`, plain stdout into context (documented, capped at 10,000 characters). Observed,
not documented: the transcript's launch results - a background Bash result's `toolUseResult.
backgroundTaskId` with "Output is being written to: <path>", an async Agent result's
`toolUseResult.agentId` / `isAsync` with an `output_file: <path>` line (2.1.341) - the task output
file `<tempdir>/claude/<hash>/<session_id>/tasks/<id>.output`, subagent transcripts at
`<transcript dir>/<session_id>/subagents/agent-<id>.jsonl`, and `~/.claude/sessions/<pid>.json`
(`pid`, `sessionId`), read through prune-worktrees.py's `live_sessions` (imported by path).

Fails open: any error prints one line on stderr and exits 0. Never blocks a stop or a start.
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import ModuleType
from typing import Any

STATE_ENV = "LOST_MARY_STATE_DIR"
STUCK_ENV = "LOST_MARY_STUCK_AFTER"
DEFAULT_STUCK_MIN = 30.0
KEEP_DAYS = 3.0  # a record older than this is history, not work in flight
ID_OK = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
# Kept equal to no-punt.py's CLOSING_LINE by tests/test-inflight.py.
CLOSING_LINE = re.compile(r"(?m)^\s*(?:[-*]\s+)?[`*]*(DONE|IN[ -]FLIGHT|BLOCKED)[`*]*\s*:[`*]*(?:[ \t]+\S|[^\s`*])")
PARAGRAPH_BREAK = re.compile(r"\n\s*\n")
STUCK = re.compile(r"(?i)stuck[ -]after\s*:?\s*(\d+(?:\.\d+)?)\s*(m|min|mins|minutes?|h|hrs?|hours?)\b")
BACKTICK = re.compile(r"`([^`\n]+)`")
PATHISH = re.compile(r"(?<![\w:/\\.])(?:[A-Za-z]:)?[\w.~-]*[/\\][\w./\\~-]+")
RESUME_LINE = re.compile(r"(?im)^[ \t*_>-]*(PR|Running|Left|Next)\s*[*_]*\s*:[*_]*[ \t]*(\S.*)$")
PR_URL = re.compile(r"github\.com/[\w.-]+/[\w.-]+/pull/(\d+)")
PR_REF = re.compile(r"\bPR\s*#?(\d+)\b")
DONE_MEANS = re.compile(r"(?im)^[ \t*#>_-]*done\s+means\b[^\w\n`]*(.+?)\s*$")
BASH_OUT = re.compile(r"Output is being written to: ([^\n\"]+?\.output)")
AGENT_OUT = re.compile(r"output_file: ([^\n\"]+?\.output)")
ENDED = frozenset({"completed", "complete", "done", "failed", "error", "errored", "killed", "stopped", "cancelled"})
DEFAULT_BRANCHES = frozenset({"main", "master", "trunk", "develop"})
MAX_PATHS = 6
MAX_BRANCHES = 4
MAX_OUTPUT = 6000  # characters printed at SessionStart; the documented cap is 10,000
NOTE_CHARS = 1800
GIT_ENV = {**os.environ, "GIT_OPTIONAL_LOCKS": "0"}
SLACK = 1.0  # seconds: an mtime this close to the record time is the record's own moment


def notice(text: str) -> None:
    print(f"inflight: {text}", file=sys.stderr)


def read_payload() -> dict[str, Any] | None:
    buffer = getattr(sys.stdin, "buffer", None)
    raw = buffer.read() if buffer is not None else sys.stdin.read().encode("utf-8")
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def state_root() -> Path:
    return Path(os.environ.get(STATE_ENV) or Path.home() / ".claude" / "agent-library" / "state") / "inflight"


def git(cwd: str | Path, *args: str) -> str | None:
    try:
        r = subprocess.run(
            ["git", "-C", str(cwd), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=GIT_ENV,
            timeout=3,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def slug(text: str) -> str:
    folded = re.sub(r"[^a-z0-9]+", "-", text.replace("\\", "/").lower()).strip("-")
    digest = hashlib.sha1(text.replace("\\", "/").lower().encode()).hexdigest()[:8]
    return f"{folded[-60:]}-{digest}" if folded else digest


def repo_of(cwd: str, transcript: str) -> tuple[str, str]:
    """(key, repository root or "") for a cwd: the git common dir's parent, else the transcript directory."""
    if cwd and Path(cwd).is_dir():
        common = git(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir")
        if common:
            root = Path(common)
            root = root.parent if root.name == ".git" else root
            return slug(str(root)), str(root)
    if transcript:
        return slug(Path(transcript).parent.name), ""
    return slug(cwd or "unknown"), ""


def stuck_minutes(text: str) -> float:
    match = STUCK.search(text)
    if match:
        value = float(match.group(1))
        return value * 60 if match.group(2).lower().startswith("h") else value
    try:
        return float(os.environ.get(STUCK_ENV) or DEFAULT_STUCK_MIN)
    except ValueError:
        return DEFAULT_STUCK_MIN


def in_flight_paragraph(text: str) -> str:
    """The IN FLIGHT line and the rest of its paragraph, or "" when the message carries none."""
    for match in CLOSING_LINE.finditer(text):
        if match.group(1).replace("-", " ") == "IN FLIGHT":
            return PARAGRAPH_BREAK.split(text[match.start() :], maxsplit=1)[0].strip()
    return ""


def resume_lines(text: str) -> dict[str, list[str]]:
    """The message's `PR:` / `Running:` / `Left:` / `Next:` lines - what the lead says the note must carry."""
    found: dict[str, list[str]] = {}
    for match in RESUME_LINE.finditer(text):
        found.setdefault(match.group(1).capitalize() if match.group(1) != "PR" else "PR", []).append(
            match.group(2).strip()[:300]
        )
    return found


def candidate_paths(text: str, cwd: str) -> list[str]:
    """Paths the text names that are, or can become, files: the path or its parent exists."""
    tokens = [t.strip() for t in BACKTICK.findall(text)] + PATHISH.findall(BACKTICK.sub(" ", text))
    out: list[str] = []
    for token in tokens:
        token = token.strip(".,;:)(\"'")
        if not token or "://" in token or token.startswith("-") or " " in token or len(token) > 260:
            continue
        if "/" not in token and "\\" not in token:
            continue
        path = Path(token).expanduser()
        if not path.is_absolute():
            if not cwd:
                continue
            path = Path(cwd) / path
        if path.exists() or path.parent.is_dir():
            text_path = str(path)
            if text_path not in out:
                out.append(text_path)
        if len(out) >= MAX_PATHS:
            break
    return out


def named_branches(text: str, cwd: str) -> dict[str, str]:
    """Local branches the text names, with their tips now; the default branch moves for everyone, so not it."""
    if not cwd or not Path(cwd).is_dir():
        return {}
    listing = git(cwd, "for-each-ref", "--format=%(refname:short) %(objectname)", "refs/heads")
    if not listing:
        return {}
    tips = dict(line.split(" ", 1) for line in listing.splitlines() if " " in line)
    words = set(re.findall(r"[\w./-]+", text.replace("refs/heads/", "")))
    found: dict[str, str] = {}
    for name, sha in tips.items():
        if name in words and name not in DEFAULT_BRANCHES:
            found[name] = sha
        if len(found) >= MAX_BRANCHES:
            break
    return found


def scan_transcript(transcript: str) -> tuple[dict[str, dict[str, str]], str, str]:
    """(background launches by id, last PR number, last Done-means line) read from the session transcript."""
    launches: dict[str, dict[str, str]] = {}
    pr, done_means = "", ""
    path = Path(transcript) if transcript else None
    if path is None or not path.is_file():
        return launches, pr, done_means
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                if "/pull/" in line:
                    urls = PR_URL.findall(line)
                    if urls:
                        pr = urls[-1]
                framed = "one means" in line and '"assistant"' in line
                if not framed and "backgroundTaskId" not in line and '"isAsync"' not in line:
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if framed and isinstance(record, dict) and isinstance(record.get("message"), dict):
                    content = record["message"].get("content")
                    blocks = content if isinstance(content, list) else []
                    text = "\n".join(b.get("text", "") for b in blocks if isinstance(b, dict))
                    match = DONE_MEANS.search(text)
                    if match:
                        done_means = " ".join(match.group(1).split())[:300]
                result = record.get("toolUseResult") if isinstance(record, dict) else None
                if not isinstance(result, dict):
                    continue
                body = json.dumps(record.get("message", {}))
                if isinstance(result.get("backgroundTaskId"), str):
                    out = BASH_OUT.search(body)
                    launches[result["backgroundTaskId"]] = {
                        "kind": "shell",
                        "description": "",
                        "output": out.group(1).replace("\\\\", "\\") if out else "",
                    }
                elif result.get("isAsync") is True and isinstance(result.get("agentId"), str):
                    out = AGENT_OUT.search(body)
                    launches[result["agentId"]] = {
                        "kind": "subagent",
                        "description": str(result.get("description") or "")[:200],
                        "output": out.group(1).replace("\\\\", "\\") if out else "",
                    }
    except OSError as exc:
        notice(f"cannot read {transcript} ({exc})")
    return launches, pr, done_means


def watch_files(task_id: str, session_id: str, transcript: str, known: str, kind: str) -> list[str]:
    """Files a background task writes while it runs: its output file and, for a subagent, its transcript."""
    files: list[str] = [known] if known else []
    temp = Path(tempfile.gettempdir()) / "claude"
    if temp.is_dir() and ID_OK.match(task_id):
        for found in temp.glob(f"*/{session_id}/tasks/{task_id}.output"):
            if str(found) not in files:
                files.append(str(found))
    if transcript and kind != "shell":
        sub = Path(transcript).with_suffix("") / "subagents" / f"agent-{task_id}.jsonl"
        files.append(str(sub))
    return files


def last_assistant_text(transcript: str) -> str:
    path = Path(transcript) if transcript else None
    if path is None or not path.is_file():
        return ""
    last = ""
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                if '"assistant"' not in line:
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                message = record.get("message") if isinstance(record, dict) else None
                content = message.get("content") if isinstance(message, dict) else None
                if isinstance(content, list):
                    parts = [c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text"]
                    text = "\n".join(parts)
                    if text.strip():
                        last = text
    except OSError:
        return ""
    return last


def build_record(payload: dict[str, Any], message: str, now: float) -> dict[str, Any] | None:
    """The in-flight record this stop leaves, or None when nothing is in flight."""
    session = str(payload.get("session_id") or "")
    cwd = str(payload.get("cwd") or "")
    transcript = str(payload.get("transcript_path") or "")
    paragraph = in_flight_paragraph(message)
    tasks = [
        t
        for t in payload.get("background_tasks") or []
        if isinstance(t, dict) and isinstance(t.get("id"), str) and str(t.get("status", "")).lower() not in ENDED
    ]
    if not paragraph and not tasks:
        return None
    resume = resume_lines(message)
    launches, pr_url, done_means = scan_transcript(transcript)
    product_text = "\n".join([paragraph, *resume.get("Running", [])])
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for task in tasks:
        task_id = task["id"]
        launch = launches.get(task_id, {})
        seen.add(task_id)
        items.append(
            {
                "id": task_id,
                "kind": str(task.get("type") or launch.get("kind") or "task"),
                "label": str(task.get("description") or launch.get("description") or task.get("command") or "")[:200],
                "session_bound": True,
                "watch": watch_files(
                    task_id, session, transcript, launch.get("output", ""), str(task.get("type") or "")
                ),
                "paths": [],
                "branches": {},
            }
        )
    for task_id, launch in launches.items():
        if task_id not in seen and re.search(rf"(?<![\w-]){re.escape(task_id)}(?![\w-])", product_text):
            seen.add(task_id)
            items.append(
                {
                    "id": task_id,
                    "kind": launch.get("kind", "task"),
                    "label": launch.get("description", ""),
                    "session_bound": True,
                    "watch": watch_files(
                        task_id, session, transcript, launch.get("output", ""), launch.get("kind", "")
                    ),
                    "paths": [],
                    "branches": {},
                }
            )
    paths = candidate_paths(product_text, cwd)
    branches = named_branches(product_text, cwd)
    if paragraph and (paths or branches or not items):
        first = " ".join(paragraph.splitlines()[0].split())
        items.append(
            {
                "id": "line",
                "kind": "line",
                "label": first[:200],
                "session_bound": False,
                "watch": [],
                "paths": paths,
                "branches": branches,
            }
        )
    stated = PR_REF.findall("\n".join([paragraph, *resume.get("PR", [])]))
    pr = stated[-1] if stated else pr_url
    branch = git(cwd, "rev-parse", "--abbrev-ref", "HEAD") if cwd and Path(cwd).is_dir() else None
    head = git(cwd, "rev-parse", "--short", "HEAD") if branch else None
    return {
        "v": 1,
        "session_id": session,
        "recorded_at": now,
        "cwd": cwd,
        "transcript": transcript,
        "branch": branch or "",
        "head": head or "",
        "pr": pr,
        "pr_stated": bool(stated),
        "line": paragraph[:1200],
        "stuck_after_min": stuck_minutes(product_text),
        "done_means": done_means,
        "left": resume.get("Left", []),
        "next": resume.get("Next", []),
        "running": resume.get("Running", []),
        "items": items,
        "reported_to": [session],
    }


def stamp(epoch: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%SZ", time.gmtime(epoch))


def resume_note(record: dict[str, Any]) -> str:
    """The note a successor reads instead of the transcript: PR and branch, what runs where, what is left, next."""
    lines = [
        f"# Resume note - session {record['session_id']} ({stamp(record['recorded_at'])})",
        "",
        f"- Worktree: {record['cwd'] or '(unknown)'}",
        f"- Branch: {record['branch'] or '(unknown)'}" + (f" @ {record['head']}" if record["head"] else ""),
        (f"- PR: #{record['pr']}" + ("" if record.get("pr_stated") else " (the transcript's last PR link - check it)"))
        if record["pr"]
        else "- PR: (none found in the turn or the transcript)",
        f"- Transcript: {record['transcript'] or '(unknown)'}",
    ]
    if record["done_means"]:
        lines.append(f"- Done means: {record['done_means']}")
    lines += ["", "## Running", ""]
    for item in record["items"]:
        if item["kind"] == "line":
            products = [*item["paths"], *(f"branch {b} (tip {s[:8]})" for b, s in item["branches"].items())]
            lines.append(f"- IN FLIGHT line -> {', '.join(products) if products else '(names no output)'}")
        else:
            outs = ", ".join(w for w in item["watch"] if w) or "(no output file found)"
            lines.append(f"- {item['kind']} {item['id']}: {item['label'] or '(no description)'} -> {outs}")
    lines += [f"- {r}" for r in record["running"]]
    lines.append(f"- Stuck after {record['stuck_after_min']:g} min without a side effect")
    lines += ["", "## Left", ""]
    lines += [f"- {x}" for x in record["left"]] or ["- (not stated: the turn carried no `Left:` line)"]
    lines += ["", "## Next", ""]
    lines += [f"- {x}" for x in record["next"]] or ["- (not stated: the turn carried no `Next:` line)"]
    if record["line"]:
        lines += ["", "## The turn's IN FLIGHT line", "", record["line"]]
    return "\n".join(lines) + "\n"


def write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def load_sessions_module() -> ModuleType | None:
    """prune-worktrees.py, for `live_sessions` (the ~/.claude/sessions registry and a Windows-safe pid probe)."""
    path = Path(__file__).resolve().parent / "prune-worktrees.py"
    try:
        spec = importlib.util.spec_from_file_location("prune_worktrees", path)
        if spec is None or spec.loader is None:
            return None
        module = importlib.util.module_from_spec(spec)
        sys.modules["prune_worktrees"] = module  # dataclasses looks the module up there (Python 3.14)
        spec.loader.exec_module(module)
        return module
    except Exception as exc:  # noqa: BLE001 - any failure means "owner unknown", never a crash
        notice(f"cannot load {path.name} ({exc}); owners are judged by side effects only")
        return None


def running_sessions() -> set[str] | None:
    module = load_sessions_module()
    if module is None:
        return None
    try:
        ids, _ = module.live_sessions()
    except Exception as exc:  # noqa: BLE001
        notice(f"cannot read the session registry ({exc})")
        return None
    return set(ids)


def newest_mtime(path: Path, budget: int = 2000) -> float:
    """The newest mtime at or under a path (bounded walk); 0 when it does not exist."""
    try:
        newest = path.stat().st_mtime
    except OSError:
        return 0.0
    if path.is_dir():
        seen = 0
        for dirpath, dirnames, filenames in os.walk(path):
            dirnames[:] = [d for d in dirnames if d not in {".git", ".venv", "node_modules", "__pycache__"}]
            for name in [*filenames, *dirnames]:
                seen += 1
                if seen > budget:
                    return newest
                with contextlib.suppress(OSError):
                    newest = max(newest, (Path(dirpath) / name).stat().st_mtime)
    return newest


def judge(record: dict[str, Any], item: dict[str, Any], now: float, running: set[str] | None) -> tuple[str, str]:
    """(verdict, reason) for one item: produced, dead, stalled or live - from side effects only."""
    since = float(record["recorded_at"])
    cwd = record.get("cwd") or ""
    for path in item.get("paths", []):
        moved = newest_mtime(Path(path))
        if moved > since + SLACK:
            return "produced", f"{path} changed {ago(now - moved)} ago"
    git_dir = cwd if cwd and Path(cwd).is_dir() else record.get("repo", "")
    for name, sha in (item.get("branches") or {}).items():
        tip = git(git_dir, "rev-parse", f"refs/heads/{name}") if git_dir else None
        if tip and tip != sha:
            return "produced", f"branch {name} moved to {tip[:8]}"
    times = [newest_mtime(Path(p)) for p in [*item.get("watch", []), *item.get("paths", [])] if p]
    last = max([since, *times])
    newest_effect = max(times, default=0.0)
    effect = f"last side effect {ago(now - newest_effect)} ago" if newest_effect else "no side effect on record"
    if item.get("session_bound") and running is not None and record["session_id"] not in running:
        return "dead", f"its session {record['session_id'][:8]} is no longer running; {effect}"
    stuck = float(record.get("stuck_after_min") or DEFAULT_STUCK_MIN) * 60
    if now - last > stuck:
        return "stalled", f"{effect}, stuck after {stuck / 60:g} min"
    return "live", effect


def ago(seconds: float) -> str:
    minutes = int(max(seconds, 0) // 60)
    if minutes < 60:
        return f"{minutes}m"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h{minutes:02d}m" if hours < 24 else f"{hours // 24}d{hours % 24}h"


def load_records(folder: Path, now: float) -> list[tuple[Path, dict[str, Any]]]:
    """Every record in a repository's folder, newest first; records past KEEP_DAYS are removed."""
    records: list[tuple[Path, dict[str, Any]]] = []
    if not folder.is_dir():
        return records
    for path in folder.glob("*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            continue
        if not isinstance(data, dict) or not isinstance(data.get("recorded_at"), (int, float)):
            continue
        if now - float(data["recorded_at"]) > KEEP_DAYS * 86400:
            for stale in (path, path.with_suffix(".md")):
                with contextlib.suppress(OSError):
                    stale.unlink()
            continue
        records.append((path, data))
    records.sort(key=lambda pair: -float(pair[1]["recorded_at"]))
    return records


def report(
    folder: Path, me: str, now: float, *, show_own: bool = False, with_notes: bool = True, retell: bool = False
) -> tuple[list[str], list[str]]:
    """(problem lines, resume notes) for this session: records of other sessions it has not been told about.

    A record is marked as told to this session only when something about it was shown - a dead or stalled
    item, or its note (`with_notes`: SessionStart prints notes, Stop does not) - so a record that is live
    now still reaches this session when it dies later. `retell` ignores the marks: after a compaction or
    /clear the context that held them is gone.
    """
    problems: list[str] = []
    notes: list[str] = []
    running: set[str] | None = None
    loaded = False
    for path, record in load_records(folder, now):
        own = record.get("session_id") == me
        told = me in (record.get("reported_to") or [])
        if own and not show_own:
            continue
        if told and not retell and not own:
            continue
        if not loaded:
            running, loaded = running_sessions(), True
        verdicts = [(item, *judge(record, item, now, running)) for item in record.get("items", [])]
        bad = [(item, verdict, why) for item, verdict, why in verdicts if verdict in ("dead", "stalled")]
        owner_gone = running is None or record.get("session_id") not in running
        for item, verdict, why in bad:
            name = "IN FLIGHT line" if item["kind"] == "line" else f"{item['kind']} {item['id']}"
            label = f' "{item["label"]}"' if item.get("label") and item["kind"] != "line" else ""
            problems.append(
                f"- {verdict.upper()}: {name}{label} from session {record['session_id'][:8]}"
                f" (IN FLIGHT at {stamp(record['recorded_at'])}, branch {record.get('branch') or '?'}): {why}"
            )
        note_path = path.with_suffix(".md")
        noted = False
        if with_notes and (bad or owner_gone or own) and note_path.is_file():
            with contextlib.suppress(OSError):
                text = note_path.read_text(encoding="utf-8")
                cut = text if len(text) <= NOTE_CHARS else text[: NOTE_CHARS - 40] + f"\n... (full note: {note_path})\n"
                notes.append(cut)
                noted = True
        if (bad or noted) and not own and not told:
            record["reported_to"] = [*(record.get("reported_to") or []), me][-20:]
            with contextlib.suppress(OSError):
                write_atomic(path, json.dumps(record, indent=1))
    return problems, notes


def render(problems: list[str], notes: list[str], script: str) -> str:
    parts: list[str] = []
    if problems:
        parts.append(
            "In-flight check (inflight.py): work an earlier session left IN FLIGHT shows no side effects - judged by"
            " output-file and transcript mtimes, branch tips and whether its session still runs, not by status text."
            " Take it over (re-run or re-spawn it), then"
            f" `python {script} dismiss <session>`.\n" + "\n".join(problems)
        )
    if notes:
        parts.append("Resume notes left by sessions with work in flight:\n\n" + "\n---\n".join(notes))
    text = "\n\n".join(parts)
    return text if len(text) <= MAX_OUTPUT else text[: MAX_OUTPUT - 60] + "\n... (truncated; `inflight.py list`)\n"


def session_ok(session: str) -> bool:
    return bool(ID_OK.match(session))


def on_stop(payload: dict[str, Any], now: float) -> int:
    if payload.get("agent_id"):
        return 0  # a subagent's stop: its lead's Stop records the session
    session = str(payload.get("session_id") or "")
    if not session_ok(session):
        notice("payload has no usable session_id; nothing recorded")
        return 0
    cwd = str(payload.get("cwd") or "")
    transcript = str(payload.get("transcript_path") or "")
    message = payload.get("last_assistant_message")
    if not isinstance(message, str) or not message.strip():
        message = last_assistant_text(transcript)
    key, repo = repo_of(cwd, transcript)
    folder = state_root() / key
    record = build_record(payload, message, now)
    own = folder / f"{session}.json"
    if record is None:
        for path in (own, own.with_suffix(".md")):
            with contextlib.suppress(OSError):
                path.unlink()
    else:
        record["repo"] = repo
        write_atomic(own, json.dumps(record, indent=1))
        write_atomic(own.with_suffix(".md"), resume_note(record))
    problems, _ = report(folder, session, now, with_notes=False)
    if problems:
        text = render(problems, [], Path(__file__).resolve().as_posix())
        print(json.dumps({"systemMessage": text}))
    return 0


def on_start(payload: dict[str, Any], now: float) -> int:
    session = str(payload.get("session_id") or "")
    if not session_ok(session):
        notice("payload has no usable session_id; nothing checked")
        return 0
    key, _ = repo_of(str(payload.get("cwd") or ""), str(payload.get("transcript_path") or ""))
    source = payload.get("source")
    retell = source in ("compact", "clear")
    problems, notes = report(state_root() / key, session, now, show_own=retell or source == "resume", retell=retell)
    text = render(problems, notes, Path(__file__).resolve().as_posix())
    if text:
        print(text)
    return 0


def cli(argv: list[str], now: float) -> int:
    key, _ = repo_of(os.getcwd(), "")
    folder = state_root() / key
    if argv[0] == "list":
        running = running_sessions()
        records = load_records(folder, now)
        if not records:
            print(f"no in-flight records for this repository ({folder})")
        for path, record in records:
            print(f"{record['session_id']}  {stamp(record['recorded_at'])}  branch {record.get('branch') or '?'}")
            for item in record.get("items", []):
                verdict, why = judge(record, item, now, running)
                print(f"  {verdict:8} {item['kind']} {item['id']}: {why}")
            print(f"  note: {path.with_suffix('.md')}")
        return 0
    if argv[0] == "dismiss" and len(argv) == 2:
        target = argv[1]
        removed = 0
        for path, record in load_records(folder, now):
            if target == "all" or str(record.get("session_id", "")).startswith(target):
                for gone in (path, path.with_suffix(".md")):
                    with contextlib.suppress(OSError):
                        gone.unlink()
                removed += 1
        print(f"dismissed {removed} record(s)")
        return 0 if removed else 1
    print("usage: inflight.py stop|start (hooks, payload on stdin) | list | dismiss <session|all>", file=sys.stderr)
    return 2


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    now = time.time()
    if not args:
        return cli(["help"], now)
    if args[0] in ("list", "dismiss", "help"):
        return cli(args, now)
    if args[0] not in ("stop", "start"):
        return cli(["help"], now)
    try:
        payload = read_payload()
        if payload is None:
            notice("unreadable payload; nothing recorded or checked")
            return 0
        return on_stop(payload, now) if args[0] == "stop" else on_start(payload, now)
    except Exception as exc:  # noqa: BLE001 - a hook fails open, and says so
        notice(f"failed open ({type(exc).__name__}: {exc})")
        return 0


if __name__ == "__main__":
    sys.exit(main())
