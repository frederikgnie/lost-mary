#!/usr/bin/env python3
"""Behavioural tests for scripts/decisions.py - the decision log and its audit. Exit 0 = all passed.

A throwaway git repository, a sandboxed HOME (so `~/.claude/projects` is synthetic) and DECISIONS_ROOT /
LEDGER_ROOT in the temp dir: the real ~/.claude is never read or written.

Usage: python tests/test-decisions.py
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "decisions.py"
failures: list[str] = []

TMP = Path(tempfile.mkdtemp(prefix="test-decisions-")).resolve()
HOME = TMP / "home"
HOME.mkdir()
REAL_HOME = Path.home().resolve()
if HOME == REAL_HOME or HOME in REAL_HOME.parents or str(HOME).startswith(str(REAL_HOME / ".claude")):
    sys.exit(f"refusing to run: sandbox HOME {HOME} overlaps the real home {REAL_HOME}")
DROOT = TMP / "decisions"
LROOT = TMP / "ledger"
ENV = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_CONFIG_DIR", "CLAUDE_CODE_SESSION_ID", "GIT_DIR")}
ENV.update(
    {
        "HOME": str(HOME),
        "USERPROFILE": str(HOME),
        "DECISIONS_ROOT": str(DROOT),
        "LEDGER_ROOT": str(LROOT),
        "GIT_CEILING_DIRECTORIES": str(TMP),
    }
)
S1 = "11111111-aaaa-4bbb-8ccc-000000000001"
S2 = "22222222-aaaa-4bbb-8ccc-000000000002"


def check(label: str, ok: bool, detail: object = "") -> None:
    print(f"  {'ok  ' if ok else 'FAIL'} {label}")
    if not ok:
        failures.append(label)
        print(f"       {str(detail)[:1500]}")


def git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=cwd,
        env=ENV,
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def run(*args: str, cwd: Path, session: str | None = None) -> subprocess.CompletedProcess[str]:
    env = dict(ENV)
    if session:
        env["CLAUDE_CODE_SESSION_ID"] = session
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args], cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8"
    )


def iso(when: datetime) -> str:
    return when.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def call(tool_id: str, name: str, tool_input: dict[str, Any], when: datetime) -> dict[str, Any]:
    return {
        "type": "assistant",
        "timestamp": iso(when),
        "message": {
            "role": "assistant",
            "content": [{"type": "tool_use", "id": tool_id, "name": name, "input": tool_input}],
        },
    }


def result(tool_id: str, text: str, when: datetime, is_error: bool = False) -> dict[str, Any]:
    item: dict[str, Any] = {"type": "tool_result", "tool_use_id": tool_id, "content": text}
    if is_error:
        item["is_error"] = True
    return {"type": "user", "timestamp": iso(when), "message": {"role": "user", "content": [item]}}


def shell(tool_id: str, command: str, ok: bool, when: datetime, name: str = "Bash") -> list[dict[str, Any]]:
    out = "done" if ok else "Exit code 1\nFAILED"
    return [call(tool_id, name, {"command": command}, when), result(tool_id, out, when, is_error=not ok)]


def write_jsonl(path: Path, records: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")


def rows_of(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


try:
    # --- a repository, a commit, a linked worktree on a feature branch -------------------------------
    repo = TMP / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "src.py").write_text("a = 1\nb = 2\nc = 3\n", encoding="utf-8")
    git(repo, "add", "src.py")
    git(repo, "commit", "-q", "-m", "seed")
    sha = git(repo, "rev-parse", "HEAD")
    wt = TMP / "repo_wt_feat"
    git(repo, "worktree", "add", "-q", str(wt), "-b", "feat/log")

    print("decisions.py - path")
    proc = run("path", cwd=wt)
    slug = re.sub(r"[^A-Za-z0-9]", "-", str(repo.resolve()))
    expected = DROOT / slug / "feat__log.jsonl"
    check(
        "path: keyed by the main checkout and the branch, from a linked worktree",
        proc.returncode == 0 and Path(proc.stdout.strip()) == expected,
        proc.stdout + proc.stderr,
    )
    log = expected
    outside = run("path", cwd=TMP)
    check("path: outside a repository -> exit 2", outside.returncode == 2, outside.stdout + outside.stderr)

    print("decisions.py - log")
    no_session = run("log", "--phase", "p", "--decision", "d", "--why", "w", cwd=wt)
    check("log: no session id -> exit 2, nothing written", no_session.returncode == 2 and not log.exists())

    def log_row(decision: str, *evidence: str, result_text: str = "", session: str = S1) -> int:
        args = ["log", "--phase", "work", "--decision", decision, "--why", "because\tof\nthis"]
        for pointer in evidence:
            args += ["--evidence", pointer]
        args += ["--result", result_text]
        proc = run(*args, cwd=wt, session=session)
        assert proc.returncode == 0, proc.stdout + proc.stderr
        return int(proc.stdout.split()[0].lstrip("#"))

    ids = {
        "ran-ok": log_row("ran the unit tests", "cmd: pytest -q tests/test_src.py", result_text="tests pass"),
        "never-ran": log_row("ran the full suite", "cmd: pytest -q tests/", result_text="all green"),
        "ran-failed": log_row("lint clean", "cmd: ruff check src.py", result_text="clean"),
        "failed-honest": log_row("lint found two errors", "cmd: ruff check src.py", result_text="2 errors, failed"),
        "file-ok": log_row("kept b as is", "src.py:2", "commit: " + sha[:10]),
        "file-past-end": log_row("changed line 9", "src.py:9"),
        "file-missing": log_row("moved it", "lib/gone.py:1"),
        "commit-bogus": log_row("landed it", "commit: deadbeefdeadbeef"),
        "agent-ok": log_row("used the explorer's brief", "agent: abc123def456"),
        "agent-unknown": log_row("used another brief", "agent: 999999999999"),
        "subagent-run": log_row("implementer linted", "cmd: ruff check ."),
        "after-row": log_row("ran the migration", "cmd: python migrate.py"),
        "unchecked": log_row("opened the PR", "pr: 12", "url: https://example.invalid/x"),
        "no-evidence": log_row("picked the simple design"),
        "quoted-only": log_row("ran pytest -k slow", "cmd: pytest -k slow"),
        "path-run": log_row("checked the path", "cmd: python scripts/decisions.py path"),
        "powershell": log_row("ran the PS check", "cmd: Get-ChildItem tests", result_text="ok"),
    }
    first = rows_of(log)
    check("log: ids run 1..n in order", [r["id"] for r in first] == list(range(1, len(ids) + 1)), first)
    check(
        "log: a cell holding a tab and a newline stays one line",
        first[0]["why"] == "because of this" and len(log.read_text(encoding="utf-8").splitlines()) == len(ids),
        first[0],
    )

    # --- the session's transcript, and one subagent's -------------------------------------------------
    now = datetime.now(UTC)
    early = now - timedelta(minutes=10)
    project = HOME / ".claude" / "projects" / "C--some-project"
    transcript = project / f"{S1}.jsonl"
    records: list[dict[str, Any]] = [
        {"type": "user", "timestamp": iso(early), "message": {"role": "user", "content": "do the task"}},
        *shell("t1", "uv run pytest -q tests/test_src.py", True, early),
        *shell("t2", "ruff check src.py", False, early),
        *shell("t3", "python scripts/decisions.py path", True, early),
        *shell("t4", "Get-ChildItem   tests", True, early, name="PowerShell"),
        # a log call quoting a command is not a run of it
        *shell(
            "t5",
            'python scripts/decisions.py log --phase x --decision y --why z --evidence "cmd: pytest -k slow"',
            True,
            early,
        ),
        call("t6", "Agent", {"subagent_type": "explore", "prompt": "look"}, early),
        result("t6", "brief...\nagentId: abc123def456 (use SendMessage)", early),
        # ran, but only after the row that cites it was written
        *shell("t7", "python migrate.py", True, now + timedelta(hours=1)),
        # 2.1.300+ api-request-blob records repeat calls; they must not count as runs
        {
            "type": "api-request-blob",
            "message": {
                "content": [{"type": "tool_use", "id": "t9", "name": "Bash", "input": {"command": "pytest -q tests/"}}]
            },
        },
        result("t9", "done", early),
    ]
    write_jsonl(transcript, records)
    write_jsonl(project / S1 / "subagents" / "agent-fedcba987654.jsonl", shell("s1", "ruff check .", True, early))

    print("decisions.py - audit")
    before = log.read_bytes()
    proc = run("audit", cwd=wt, session=S1)
    flagged = {int(m) for m in re.findall(r"^\s+#(\d+) ", proc.stdout, re.MULTILINE)}
    should_flag = {
        ids[k]
        for k in (
            "never-ran",
            "ran-failed",
            "file-past-end",
            "file-missing",
            "commit-bogus",
            "agent-unknown",
            "after-row",
            "no-evidence",
            "quoted-only",
        )
    }
    check("audit: findings -> exit 1", proc.returncode == 1, proc.stdout + proc.stderr)
    check(
        "audit catches a row whose command never ran",
        ids["never-ran"] in flagged and "never ran" in proc.stdout,
        proc.stdout,
    )
    check(
        "audit: exactly the rows whose evidence fails", flagged == should_flag, (sorted(flagged), sorted(should_flag))
    )
    check(
        "audit: a pass claimed for a command that only failed is a contradiction",
        ids["ran-failed"] in flagged and "every run of" in proc.stdout and ids["failed-honest"] not in flagged,
        proc.stdout,
    )
    check("audit: a log call quoting the command is not a run of it", ids["quoted-only"] in flagged, proc.stdout)
    check("audit: an api-request-blob repeat is not a run", ids["never-ran"] in flagged, proc.stdout)
    check("audit: a subagent's run counts", ids["subagent-run"] not in flagged, proc.stdout)
    check("audit: a PowerShell run counts, whitespace-normalised", ids["powershell"] not in flagged, proc.stdout)
    check("audit: a decisions.py path run is a real run", ids["path-run"] not in flagged, proc.stdout)
    check("audit without --apply writes nothing", log.read_bytes() == before)

    proc = run("audit", "--apply", cwd=wt, session=S1)
    after = log.read_bytes()
    rows = rows_of(log)
    superseding = [r for r in rows if r["phase"] == "audit"]
    check(
        "audit --apply: append-only - every earlier byte unchanged",
        after.startswith(before) and len(after) > len(before),
    )
    check(
        "audit --apply: one superseding row per finding, each naming the transcript",
        {r["supersedes"] for r in superseding} == should_flag
        and all(r["evidence"] == [f"transcript: {transcript}"] for r in superseding),
        superseding,
    )
    again = run("audit", cwd=wt, session=S1)
    check("audit: superseded rows are not audited again -> exit 0", again.returncode == 0, again.stdout + again.stderr)

    print("decisions.py - a successor session")
    successor = log_row("picked up from the resume note", "src.py:1", session=S2)
    rows = rows_of(log)
    start = rows[-2]
    check(
        "log: a second session's first row is preceded by a start row naming the rows it did not write",
        start["phase"] == "start"
        and start["session"] == S2
        and f"#1-#{successor - 2}" in start["decision"]
        and rows[-1]["id"] == successor,
        rows[-2:],
    )
    log_row("second row of the successor", "src.py:1", session=S2)
    check("log: no second start row while the session keeps writing", rows_of(log)[-2]["phase"] != "start")
    missing = run("audit", cwd=wt, session=S2)
    check("audit: no transcript for the session -> exit 2", missing.returncode == 2, missing.stdout + missing.stderr)
    write_jsonl(project / f"{S2}.jsonl", [])
    other = run("audit", cwd=wt, session=S2)
    check(
        "audit: only the session's own rows",
        other.returncode == 0 and "audited 3 rows of session 22222222" in other.stdout,
        other.stdout + other.stderr,
    )

    print("decisions.py - show")
    proc = run("show", cwd=wt)
    check(
        "show: a superseded row is marked with the row that superseded it",
        proc.returncode == 0 and f"#{ids['never-ran']} " in proc.stdout and "(SUPERSEDED by #" in proc.stdout,
        proc.stdout[:800],
    )
    log_row("=HYPERLINK cell", "src.py:1", session=S2)
    tsv = run("show", "--tsv", "--tail", "1", cwd=wt).stdout.splitlines()
    check(
        "show --tsv: a cell a spreadsheet would read as a formula is quoted",
        len(tsv) == 2 and "\t'=HYPERLINK cell\t" in tsv[1],
        tsv,
    )
    sup = run("log", "--phase", "p", "--decision", "d", "--why", "w", "--supersedes", "999", cwd=wt, session=S2)
    check("log --supersedes an unknown row -> exit 2", sup.returncode == 2, sup.stdout + sup.stderr)
finally:
    shutil.rmtree(TMP, ignore_errors=True)

if failures:
    print(f"\n{len(failures)} FAILED: {failures}")
    sys.exit(1)
print("\nall passed")
