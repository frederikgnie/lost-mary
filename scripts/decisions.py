#!/usr/bin/env python3
"""decisions: the lead's append-only "why" log for a task, and an audit of it against the transcript.

Why this exists
---------------
The ledger (`ledger.py`) records *what* each agent edited and ran, read from transcripts. Nothing recorded *why*:
on 2026-12-10 a session taking over another's work had to read a 15 MB transcript to reconstruct the reasons.
This is Lauren Tan's "show me your work" decision log (cursor/plugins, pstack/skills/show-me-your-work), fitted
to lost-mary: the lead writes one row per real decision, each row's evidence is a pointer (never pasted output),
and before handing back `audit` checks every row this session wrote against the session's own transcript and the
ledger. A row whose pointer does not resolve, or contradicts what ran, is superseded by a new row - never edited.

Where. One JSONL file per task, keyed by repository and branch, outside the work tree so it survives the session,
the worktree and a successor:

    ~/.claude/agent-library/decisions/<repo>/<branch>.jsonl

`<repo>` is the main checkout's path slugged the way Claude Code slugs its project directories
(`C:\\repo\\lost-mary` -> `C--repo-lost-mary`), so every worktree of one repository shares it; `<branch>` is the
branch with `/` as `__`. `DECISIONS_ROOT` overrides the root (the tests use it); `--log PATH` names a file.

Row (one JSON object per line): id, ts, session, phase, decision, why, evidence (a list of pointers), result,
supersedes (an id or null). Pointers:

    path[:line[-line]]   a file in the repository (or an absolute / ~ path); the lines must exist
    cmd: <command>       a shell command (Bash or PowerShell tool) that ran in this session or its subagents
    commit: <sha>        a commit in the repository
    agent: <id>          a subagent of this session (its Agent result names the id), or a ledger entry
    pr: / url: / run: / session: <...>   recorded, not checked

Modes:
    log     append a row (the session id comes from CLAUDE_CODE_SESSION_ID). The first row a session adds after
            another session's rows is preceded by a `start` row naming the rows it did not write.
    show    print the log (`--tail N`, `--tsv`)
    path    print the log's path for the current directory
    audit   check this session's rows; `--apply` appends a superseding `audit` row for each finding.
            Exit 0 = every row resolves, 1 = findings, 2 = could not audit (no log, no transcript).

Not a hook: nothing here runs on an event, so nothing here can block a turn. Errors go to stderr.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

ROOT_ENV = "DECISIONS_ROOT"
SESSION_ENV = "CLAUDE_CODE_SESSION_ID"  # set in every Bash/PowerShell call (observed 2.1.341; capabilities.md)
DEFAULT_ROOT = Path.home() / ".claude" / "agent-library" / "decisions"
CONTROL = re.compile(r"[\x00-\x1f\x7f]")
LIMITS = {"phase": 40, "decision": 300, "why": 500, "result": 120, "evidence": 300}
SHELL_TOOLS = frozenset({"Bash", "PowerShell"})
UNCHECKED_KINDS = frozenset({"pr", "url", "run", "session", "transcript"})
POINTER_KIND = re.compile(r"^(cmd|commit|agent|pr|url|run|session|transcript):\s*(.*)$", re.IGNORECASE | re.DOTALL)
LINE_SUFFIX = re.compile(r"^(.*?):(\d+)(?:-(\d+))?$")
PASS_WORDS = re.compile(r"\b(pass(?:es|ed)?|green|ok|clean|verified|succeed(?:s|ed)?|success)\b", re.IGNORECASE)
NEGATED = re.compile(r"\b(not|no|never|fail(?:s|ed|ing)?|red|broke)\b", re.IGNORECASE)
AGENT_ID_IN_RESULT = re.compile(r"agentId.{0,3}?:[ ]*.{0,2}?([0-9a-fA-F]{6,})")
LOG_CALL = re.compile(r"(?:^|\s)log\s+--(?:phase|decision|why|evidence|result|supersedes|session)\b")
SLACK = timedelta(seconds=5)  # a run's result is written a moment after the command; the row a moment after that
NO_EVIDENCE_PHASES = frozenset({"start", "audit"})
BSLASH = chr(92)


def notice(text: str) -> None:
    print(f"decisions: {text}", file=sys.stderr)


def clean(text: str, limit: int) -> str:
    """One line, no control characters, bounded."""
    return CONTROL.sub(" ", " ".join(str(text).split()))[:limit].strip()


def now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_ts(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


# --- where the log lives ---------------------------------------------------------------------------


def git(cwd: Path, *args: str) -> str | None:
    try:
        proc = subprocess.run(
            ["git", "-C", str(cwd), *args], capture_output=True, text=True, timeout=10, encoding="utf-8"
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return proc.stdout.strip() if proc.returncode == 0 else None


def project_slug(path: Path) -> str:
    """Claude Code's project-directory slug: every character outside [A-Za-z0-9] becomes `-`."""
    return re.sub(r"[^A-Za-z0-9]", "-", str(path))


def branch_slug(branch: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", branch.replace("/", "__"))[:120] or "_"


def repo_and_branch(cwd: Path) -> tuple[Path, str] | None:
    """(main checkout, branch) for cwd; None outside a repository. A detached HEAD keys as `detached-<sha>`."""
    common = git(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if not common:
        return None
    common_dir = Path(common).resolve()
    main = common_dir.parent if common_dir.name == ".git" else common_dir
    branch = git(cwd, "symbolic-ref", "--short", "-q", "HEAD")
    if not branch:
        sha = git(cwd, "rev-parse", "--short", "HEAD") or "unborn"
        branch = f"detached-{sha}"
    return main, branch


def log_path(cwd: Path, explicit: str | None) -> Path | None:
    if explicit:
        return Path(explicit).expanduser()
    key = repo_and_branch(cwd)
    if key is None:
        return None
    main, branch = key
    root = Path(os.environ.get(ROOT_ENV) or DEFAULT_ROOT)
    return root / project_slug(main) / f"{branch_slug(branch)}.jsonl"


# --- reading and writing rows ----------------------------------------------------------------------


def read_rows(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not path.is_file():
        return rows
    with path.open(encoding="utf-8", errors="replace") as handle:
        for number, line in enumerate(handle, 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                notice(f"{path}:{number} is not JSON - skipped")
                continue
            if isinstance(row, dict) and isinstance(row.get("id"), int):
                rows.append(row)
    return rows


class Lock:
    """An exclusive lock file beside the log: ids are line counts, so two writers must not interleave."""

    def __init__(self, path: Path) -> None:
        self.path = path.with_name(path.name + ".lock")

    def __enter__(self) -> Lock:
        deadline = time.monotonic() + 5
        while True:
            try:
                self.path.open("x").close()
                return self
            except FileExistsError:
                try:
                    if time.time() - self.path.stat().st_mtime > 30:  # a writer died holding it
                        self.path.unlink()
                        continue
                except OSError:
                    continue
                if time.monotonic() > deadline:
                    raise OSError(f"log is locked: {self.path}") from None
                time.sleep(0.05)

    def __exit__(self, *_exc: object) -> None:
        try:
            self.path.unlink()
        except OSError:
            pass


def make_row(
    rows: list[dict[str, Any]],
    session: str,
    phase: str,
    decision: str,
    why: str,
    evidence: Iterable[str],
    result: str,
    supersedes: int | None,
) -> dict[str, Any]:
    return {
        "id": (rows[-1]["id"] if rows else 0) + 1,
        "ts": now_iso(),
        "session": clean(session, 80),
        "phase": clean(phase, LIMITS["phase"]),
        "decision": clean(decision, LIMITS["decision"]),
        "why": clean(why, LIMITS["why"]),
        "evidence": [p for p in (clean(e, LIMITS["evidence"]) for e in evidence) if p],
        "result": clean(result, LIMITS["result"]),
        "supersedes": supersedes,
    }


def append(path: Path, rows: list[dict[str, Any]], new: dict[str, Any]) -> None:
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(new, ensure_ascii=False) + "\n")
    rows.append(new)


def start_row_needed(rows: list[dict[str, Any]], session: str) -> tuple[int, int] | None:
    """The id range written by other sessions since this session last wrote, when the newest row is not ours."""
    if not rows or rows[-1].get("session") == session:
        return None
    last_own = max((r["id"] for r in rows if r.get("session") == session), default=0)
    others = [r["id"] for r in rows if r["id"] > last_own]
    return (min(others), max(others)) if others else None


def log_row(path: Path, session: str, args: argparse.Namespace) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    with Lock(path):
        rows = read_rows(path)
        if args.supersedes is not None and not any(r["id"] == args.supersedes for r in rows):
            notice(f"no row #{args.supersedes} to supersede in {path}")
            return 2
        span = start_row_needed(rows, session)
        if span is not None:
            writers = sorted({str(r.get("session", ""))[:8] for r in rows if span[0] <= r["id"] <= span[1]})
            append(
                path,
                rows,
                make_row(
                    rows,
                    session,
                    "start",
                    f"picked up the log; rows #{span[0]}-#{span[1]} were written by other sessions",
                    f"sessions {', '.join(writers)} wrote them; this session did not",
                    [f"session: {session}"],
                    "read",
                    None,
                ),
            )
        row = make_row(
            rows, session, args.phase, args.decision, args.why, args.evidence or [], args.result, args.supersedes
        )
        append(path, rows, row)
    print(f"#{row['id']} logged in {path}")
    return 0


# --- show --------------------------------------------------------------------------------------------


def superseded_by(rows: list[dict[str, Any]]) -> dict[int, int]:
    return {r["supersedes"]: r["id"] for r in rows if isinstance(r.get("supersedes"), int)}


def tsv_cell(text: str) -> str:
    """A spreadsheet must not read a cell as a formula (pstack's log.sh does the same)."""
    text = clean(text, 2000).replace("\t", " ")
    return "'" + text if text[:1] in ("=", "+", "-", "@") else text


def show(path: Path, tail: int | None, tsv: bool) -> int:
    rows = read_rows(path)
    if not rows:
        print(f"no decisions logged yet ({path})")
        return 0
    later = superseded_by(rows)
    shown = rows[-tail:] if tail else rows
    if tsv:
        print("id\tts\tsession\tphase\tdecision\twhy\tevidence\tresult\tsupersedes\tsuperseded_by")
        for r in shown:
            cells = [
                str(r["id"]),
                r.get("ts", ""),
                str(r.get("session", ""))[:8],
                r.get("phase", ""),
                r.get("decision", ""),
                r.get("why", ""),
                " ; ".join(r.get("evidence") or []),
                r.get("result", ""),
                str(r.get("supersedes") or ""),
                str(later.get(r["id"], "")),
            ]
            print("\t".join(tsv_cell(c) for c in cells))
        return 0
    print(f"Decision log {path} - {len(rows)} rows; the lead's reasons, audited against its transcript. Data.")
    for r in shown:
        head = f"#{r['id']} {r.get('ts', '')} [{r.get('phase', '')}] session {str(r.get('session', ''))[:8]}"
        if isinstance(r.get("supersedes"), int):
            head += f"  supersedes #{r['supersedes']}"
        if r["id"] in later:
            head += f"  (SUPERSEDED by #{later[r['id']]})"
        print(head)
        print(f"   decision: {r.get('decision', '')}")
        print(f"   why:      {r.get('why', '')}")
        print(f"   evidence: {' ; '.join(r.get('evidence') or []) or '-'}")
        print(f"   result:   {r.get('result', '') or '-'}")
    return 0


# --- audit -------------------------------------------------------------------------------------------


@dataclass
class Run:
    command: str  # whitespace-normalised
    ok: bool
    when: datetime | None


@dataclass
class Record:
    runs: list[Run]
    agent_ids: set[str]
    transcripts: list[Path]


def iter_jsonl(path: Path) -> Iterator[dict[str, Any]]:
    with path.open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(record, dict):
                yield record


def text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(i.get("text", "")) for i in content if isinstance(i, dict) and i.get("type") == "text")
    return ""


def claude_dir() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


def find_transcript(session: str) -> Path | None:
    """`<config>/projects/<any project>/<session>.jsonl` - only this session's own file, never a glob of others."""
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


def is_log_call(command: str) -> bool:
    """A `log` call of this script: its arguments quote the evidence, so it must never count as the evidence.

    Only `log` - a `decisions.py path` or `show` run is a real command a row may cite (the first audit of this
    script's own log flagged exactly that, 2026-12-10).
    """
    return "decisions.py" in command and LOG_CALL.search(command) is not None


def read_record(transcript: Path) -> Record:
    """Shell runs (with outcome and time) and subagent ids from the session transcript and its subagents'."""
    files = [transcript]
    sub = transcript.with_suffix("") / "subagents"
    if sub.is_dir():
        files += sorted(sub.glob("agent-*.jsonl"))
    runs: list[Run] = []
    agent_ids: set[str] = set()
    for path in files:
        if path != transcript:
            agent_ids.add(path.stem.removeprefix("agent-"))
        pending: dict[str, tuple[str, dict[str, Any]]] = {}
        for record in iter_jsonl(path):
            if record.get("type") not in ("user", "assistant"):
                continue  # 2.1.300+ api-request-blob records repeat calls and results
            message = record.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            if not isinstance(content, list):
                continue
            for item in content:
                if not isinstance(item, dict):
                    continue
                if item.get("type") == "tool_use" and isinstance(item.get("id"), str):
                    tool_input = item.get("input") if isinstance(item.get("input"), dict) else {}
                    pending[item["id"]] = (str(item.get("name")), tool_input)
                elif item.get("type") == "tool_result":
                    use = pending.pop(str(item.get("tool_use_id")), None)
                    if use is None:
                        continue
                    name, tool_input = use
                    text = text_of(item.get("content"))
                    if name in SHELL_TOOLS:
                        command = " ".join(str(tool_input.get("command", "")).split())
                        if command and not is_log_call(command):
                            failed = bool(item.get("is_error")) or text.lstrip().startswith("Exit code")
                            runs.append(Run(command, not failed, parse_ts(record.get("timestamp"))))
                    elif name in ("Agent", "Task"):
                        agent_ids.update(m.group(1) for m in AGENT_ID_IN_RESULT.finditer(text))
    return Record(runs, agent_ids, files)


def claims_pass(result: str) -> bool:
    return bool(PASS_WORDS.search(result)) and not NEGATED.search(result)


def contains_tokens(command: str, wanted: str) -> bool:
    """`wanted`'s words appear in `command` as a contiguous run of whole words.

    A substring test would let `pytest -q tests/` resolve to a run of `pytest -q tests/test_src.py`.
    """
    have, want = command.split(), wanted.split()
    return any(have[i : i + len(want)] == want for i in range(len(have) - len(want) + 1))


def check_cmd(command: str, row: dict[str, Any], record: Record) -> str | None:
    wanted = " ".join(command.split())
    if not wanted:
        return "empty cmd: pointer"
    matches = [run for run in record.runs if contains_tokens(run.command, wanted)]
    if not matches:
        return f"cmd `{wanted[:80]}` never ran in this session or its subagents"
    logged = parse_ts(row.get("ts"))
    if logged is not None:
        before = [run for run in matches if run.when is None or run.when <= logged + SLACK]
        if not before:
            return f"cmd `{wanted[:80]}` ran only after the row was written"
        matches = before
    if claims_pass(str(row.get("result", ""))) and not any(run.ok for run in matches):
        return f"result says `{row.get('result')}` but every run of `{wanted[:80]}` failed"
    return None


def check_path(pointer: str, repo: Path | None) -> str | None:
    target, first, last = pointer, 0, 0
    match = LINE_SUFFIX.match(pointer)
    if match and not re.fullmatch(r"[A-Za-z]", match.group(1)):  # `C:` alone is a drive, not a path
        target, first, last = match.group(1), int(match.group(2)), int(match.group(3) or match.group(2))
    path = Path(target).expanduser()
    if not path.is_absolute():
        if repo is None:
            return f"`{target}` is relative and there is no repository to resolve it in"
        path = repo / path
    if not path.is_file():
        return f"`{target}` does not exist" if not path.exists() else None
    if first:
        try:
            with path.open(encoding="utf-8", errors="replace") as handle:
                count = sum(1 for _ in handle)
        except OSError as exc:
            return f"`{target}` unreadable ({exc})"
        if first < 1 or last < first or last > count:
            return f"`{pointer}` is past the end of the file ({count} lines)"
    return None


def check_commit(sha: str, repo: Path | None) -> str | None:
    sha = sha.strip().split()[0] if sha.strip() else ""
    if not re.fullmatch(r"[0-9a-fA-F]{4,40}", sha):
        return f"`{sha}` is not a commit id"
    if repo is None or git(repo, "cat-file", "-e", f"{sha}^{{commit}}") is None:
        return f"commit {sha} is not in the repository"
    return None


def ledger_has_agent(agent_id: str) -> bool:
    root = Path(os.environ.get("LEDGER_ROOT") or Path.home() / ".claude" / "agent-library" / "ledger")
    prefix = re.sub(r"[^A-Za-z0-9]", "", agent_id)[:12]
    return bool(prefix) and root.is_dir() and any(root.glob(f"*/*-{prefix}*.md"))


def check_agent(agent_id: str, record: Record) -> str | None:
    agent_id = agent_id.strip()
    if len(agent_id) < 6:
        return f"agent id `{agent_id}` is too short to match"
    if any(known.startswith(agent_id) or agent_id.startswith(known) for known in record.agent_ids):
        return None
    if ledger_has_agent(agent_id):
        return None
    return f"agent `{agent_id}` is neither a subagent of this session nor in the ledger"


def check_pointer(pointer: str, row: dict[str, Any], record: Record, repo: Path | None) -> str | None:
    match = POINTER_KIND.match(pointer.strip())
    if match is None:
        return check_path(pointer.strip(), repo)
    kind, value = match.group(1).lower(), match.group(2)
    if kind in UNCHECKED_KINDS:
        return None
    if kind == "cmd":
        return check_cmd(value, row, record)
    if kind == "commit":
        return check_commit(value, repo)
    return check_agent(value, record)


def audit_rows(rows: list[dict[str, Any]], session: str, record: Record, repo: Path | None) -> list[tuple[int, str]]:
    """(row id, reason) for each of this session's live rows whose evidence fails."""
    later = superseded_by(rows)
    findings: list[tuple[int, str]] = []
    for row in rows:
        if row.get("session") != session or row["id"] in later or row.get("phase") in NO_EVIDENCE_PHASES:
            continue
        evidence = row.get("evidence") or []
        if not evidence:
            findings.append((row["id"], "no evidence pointer"))
            continue
        problems = [p for p in (check_pointer(e, row, record, repo) for e in evidence) if p]
        if problems:
            findings.append((row["id"], "; ".join(problems)))
    return findings


def audit(path: Path, session: str, transcript: Path | None, repo: Path | None, apply: bool) -> int:
    rows = read_rows(path)
    own = [r for r in rows if r.get("session") == session]
    if not own:
        print(f"no rows from session {session[:8]} in {path} - nothing to audit")
        return 0
    transcript = transcript or find_transcript(session)
    if transcript is None or not transcript.is_file():
        notice(f"transcript for session {session[:8]} not found - cannot audit (pass --transcript)")
        return 2
    record = read_record(transcript)
    findings = audit_rows(rows, session, record, repo)
    print(
        f"audited {len(own)} rows of session {session[:8]} against {len(record.transcripts)} transcript(s), "
        f"{len(record.runs)} shell runs: {len(findings)} finding(s)"
    )
    by_id = {r["id"]: r for r in rows}
    for row_id, reason in findings:
        print(f"  #{row_id} {by_id[row_id].get('decision', '')[:70]!r}: {reason}")
    if findings and apply:
        with Lock(path):
            rows = read_rows(path)
            for row_id, reason in findings:
                new = make_row(
                    rows,
                    session,
                    "audit",
                    f"supersedes #{row_id}: its evidence does not hold",
                    reason,
                    [f"transcript: {transcript}"],
                    "superseded - log what actually happened",
                    row_id,
                )
                append(path, rows, new)
                print(f"  #{new['id']} supersedes #{row_id}")
    elif findings:
        print("  rerun with --apply to supersede them, then log what actually happened")
    return 1 if findings else 0


# --- entry point ---------------------------------------------------------------------------------------


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog="decisions.py", description=__doc__.split("\n\n")[0] if __doc__ else None)
    top.add_argument("--log", help="the log file (default: keyed by the cwd's repository and branch)")
    top.add_argument("--cwd", default=".", help="the directory whose repository and branch key the log")
    sub = top.add_subparsers(dest="mode", required=True)
    log = sub.add_parser("log", help="append a decision row")
    log.add_argument("--phase", required=True)
    log.add_argument("--decision", required=True)
    log.add_argument("--why", required=True)
    log.add_argument("--evidence", action="append", help="a pointer; repeat for several")
    log.add_argument("--result", default="")
    log.add_argument("--supersedes", type=int)
    log.add_argument("--session", help=f"default: ${SESSION_ENV}")
    show_p = sub.add_parser("show", help="print the log")
    show_p.add_argument("--tail", type=int)
    show_p.add_argument("--tsv", action="store_true")
    sub.add_parser("path", help="print the log's path")
    audit_p = sub.add_parser("audit", help="check this session's rows against its transcript and the ledger")
    audit_p.add_argument("--session", help=f"default: ${SESSION_ENV}")
    audit_p.add_argument("--transcript", help="default: <config>/projects/*/<session>.jsonl")
    audit_p.add_argument("--apply", action="store_true", help="append a superseding row for each finding")
    return top


def main(argv: list[str]) -> int:
    args = parser().parse_args(argv)
    cwd = Path(args.cwd).resolve()
    path = log_path(cwd, args.log)
    if path is None:
        notice(f"{cwd} is not in a git repository - pass --log")
        return 2
    if args.mode == "path":
        print(path)
        return 0
    if args.mode == "show":
        return show(path, args.tail, args.tsv)
    session = args.session or os.environ.get(SESSION_ENV) or ""
    if not session:
        notice(f"no session id (${SESSION_ENV} unset) - pass --session")
        return 2
    if args.mode == "log":
        return log_row(path, session, args)
    top = git(cwd, "rev-parse", "--show-toplevel")
    repo = Path(top) if top else None
    transcript = Path(args.transcript) if args.transcript else None
    return audit(path, session, transcript, repo, args.apply)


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
        notice(str(exc))
        sys.exit(2)
