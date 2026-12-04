#!/usr/bin/env python3
"""Behavioural tests for `scripts/friction.py --corrections`. Exit 0 = all passed.

Synthetic transcripts in a throwaway temp dir stand in for ~/.claude/projects; HOME and
USERPROFILE point into the sandbox, so the real ~/.claude is never read or written.

Usage: python tests/test-corrections.py
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
FRICTION = ROOT / "scripts" / "friction.py"
failures: list[str] = []

TMP = Path(tempfile.mkdtemp(prefix="test-corrections-")).resolve()
HOME = TMP / "home"
HOME.mkdir()
REAL_HOME = Path.home().resolve()
if HOME == REAL_HOME or HOME in REAL_HOME.parents:
    sys.exit(f"refusing to run: sandbox HOME {HOME} is or contains the real home {REAL_HOME}")
PROJECTS = HOME / ".claude" / "projects"
ENV = {**os.environ, "HOME": str(HOME), "USERPROFILE": str(HOME)}
SINCE = "2026-11-01"


def check(label: str, ok: bool, detail: object = "") -> None:
    print(f"  {'ok  ' if ok else 'FAIL'} {label}")
    if not ok:
        failures.append(label)
        print(f"       {str(detail)[:1500]}")


def load_friction() -> Any:
    spec = importlib.util.spec_from_file_location("friction_under_test", FRICTION)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look the module up here (3.14)
    spec.loader.exec_module(module)
    return module


def line(record: dict[str, Any]) -> str:
    """One record the way Claude Code writes it: compact JSON, conversation records opening on parentUuid."""
    return json.dumps(record, separators=(",", ":"))


def user(uuid: str, when: str, content: object, **extra: object) -> dict[str, Any]:
    return {
        "parentUuid": None,
        "isSidechain": False,
        "type": "user",
        "message": {"role": "user", "content": content},
        "uuid": uuid,
        "timestamp": when,
        **extra,
    }


def assistant(uuid: str, when: str, blocks: list[dict[str, Any]], mid: str = "") -> dict[str, Any]:
    return {
        "parentUuid": None,
        "isSidechain": False,
        "type": "assistant",
        "message": {"id": mid or f"msg_{uuid}", "role": "assistant", "content": blocks},
        "uuid": uuid,
        "timestamp": when,
    }


def say(text: str) -> list[dict[str, Any]]:
    return [{"type": "text", "text": text}]


GO_AHEAD_BOUNCE = (
    "Stop hook feedback:\n[python3 ~/.claude/agent-library/scripts/no-punt.py]: The turn is not over (no-punt).\n"
    "Your final message stops to ask for a go-ahead: 'Do you want'. Nobody is answering - the turn is yours.\n"
    "The task for this turn: fix the parser"
)
EVIDENCE_BOUNCE = (
    "Stop hook feedback:\n[command hook 1]: Evidence check failed (lead).\n"
    "You changed 1 file(s) this turn but ran no validation:\n  - C:\\repo\\x\\parser.py\n"
    "Run the project's checks (or /validate) and report the command and result."
)


def write(path: Path, records: list[dict[str, Any]], raw: list[str] | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join([line(r) for r in records] + (raw or [])) + "\n", encoding="utf-8")


def review_agent(session_dir: Path, name: str, role: str, report: str, when: str) -> None:
    sub = session_dir / "subagents"
    write(
        sub / f"{name}.jsonl",
        [
            user(f"{name}-u", when, "Review this diff."),
            assistant(
                f"{name}-a",
                when,
                [{"type": "tool_use", "id": f"t-{name}", "name": "SubagentHandback", "input": {"message": report}}],
            ),
        ],
    )
    (sub / f"{name}.meta.json").write_text(json.dumps({"agentType": role}), encoding="utf-8")


def build() -> None:
    a = PROJECTS / "c--repo-alpha"
    b = PROJECTS / "c--repo-beta"
    # Session A: a go-ahead bounce, its api-request-blob copy in both spellings, an evidence bounce, a pushback
    # prompt about the worktree, the same pushback once more in this session, a re-ask after a hand-back, a long
    # brief full of "don't", a tool result that quotes a correction, and a record from before --since.
    blob = {
        "type": "api-request-blob",
        "message": {"role": "user", "content": GO_AHEAD_BOUNCE},
        "uuid": "blob-1",
        "timestamp": "2026-11-10T10:00:02Z",
    }
    write(
        a / "sess-a.jsonl",
        [
            user("a1", "2026-11-10T10:00:00Z", "fix the parser"),
            assistant("a2", "2026-11-10T10:00:01Z", say("Done. Do you want me to also update the docs?")),
            user("a3", "2026-11-10T10:00:02Z", GO_AHEAD_BOUNCE),
            user("a4", "2026-11-10T10:01:00Z", EVIDENCE_BOUNCE),
            user("a5", "2026-11-10T10:02:00Z", "no, I said work in the worktree, not on main"),
            user("a6", "2026-11-10T10:03:00Z", "wrong again - you are still using the worktree on main"),
            assistant("a7", "2026-11-10T10:04:00Z", say("The fix is ready. Want me to merge it?")),
            user("a8", "2026-11-10T10:05:00Z", "yes merge it"),
            user("a9", "2026-11-10T10:06:00Z", "Build the importer. " + "Don't touch auth.py. " * 40),
            user(
                "a10",
                "2026-11-10T10:07:00Z",
                [{"type": "tool_result", "tool_use_id": "t1", "content": "no, I said the encoding is wrong"}],
            ),
            user("a11", "2026-10-01T10:00:00Z", "wrong: the python 3.11 build broke"),
            user("a12", "2026-11-10T10:08:00Z", "<task-notification>stop, this is wrong</task-notification>"),
        ],
        raw=[json.dumps(blob), line(blob), "not json"],
    )
    # Session B: the same go-ahead and evidence bounces, the worktree pushback, a re-ask, one Windows pushback.
    write(
        b / "sess-b.jsonl",
        [
            user("b1", "2026-11-12T09:00:00Z", GO_AHEAD_BOUNCE),
            user("b2", "2026-11-12T09:01:00Z", EVIDENCE_BOUNCE),
            user("b3", "2026-11-12T09:02:00Z", "stop - why did you git switch in the shared checkout?"),
            assistant("b4", "2026-11-12T09:03:00Z", say("All green. Shall I open the PR?")),
            user("b5", "2026-11-12T09:04:00Z", "yes"),
            user("b6", "2026-11-12T09:05:00Z", "that's not right, the CRLF line endings break it on windows"),
        ],
    )
    # Session C: a hand-back that a hook bounced, then a clean close; the short prompt after it is no re-ask.
    write(
        PROJECTS / "c--repo-gamma" / "sess-c.jsonl",
        [
            user("c1", "2026-11-13T09:00:00Z", "update the docs"),
            assistant("c2", "2026-11-13T09:01:00Z", say("Updated. Should I also push it?")),
            user("c3", "2026-11-13T09:02:00Z", "Stop hook feedback:\n[python3 other.py]: Something odd.\nDetails"),
            assistant("c4", "2026-11-13T09:03:00Z", say("Pushed.")),
            user("c5", "2026-11-13T09:04:00Z", "ok thanks"),
        ],
    )
    # The same session again under another project dir (a relocated copy): the same uuids, counted once.
    (PROJECTS / "c--repo-alpha-moved").mkdir(parents=True)
    shutil.copy(a / "sess-a.jsonl", PROJECTS / "c--repo-alpha-moved" / "sess-a.jsonl")
    # Review findings: a HIGH missing-test finding in two sessions' review agents, LOW ignored, and the same
    # finding from an implement agent (not a review) ignored.
    finding = "POSTURE: needs rework\nFINDINGS:\n  [HIGH] scripts/parse.py:12 - no test covers the empty-input branch."
    review_agent(a / "sess-a", "agent-r1", "review", finding + "\n  [LOW] x.py:1 - naming.", "2026-11-10T11:00:00Z")
    review_agent(b / "sess-b", "agent-r2", "lost-mary:review", finding, "2026-11-12T11:00:00Z")
    review_agent(b / "sess-b", "agent-i1", "implement", finding.replace("12", "40"), "2026-11-12T11:30:00Z")


def run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(FRICTION), "--corrections", "--projects-dir", str(PROJECTS), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=ENV,
    )


def by_class(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {row["class"]: row for row in report["recurring"]}


def main() -> int:
    build()
    friction = load_friction()

    print("classification")
    for text, expected in (
        ("you changed 1 file(s) this turn but ran no validation", "edited without running a check"),
        ("blocked: is a claim, and this one is not backed (no-punt)", "unbacked BLOCKED: stop"),
        ("`path.is_junction()` is 3.12+ only", "Python version compatibility"),
    ):
        c = friction.Correction("hook", text, text, "s", "p", "f", "2026-11-10")
        got = friction.classify(c)
        check(f"{expected!r} classifies {text!r}", got is not None and got.name == expected, got)
    check(
        "a long brief's weak marker is not a correction",
        friction.correction_marker("Build it. " + "Don't touch auth.py. " * 40) is None,
    )
    check("a short 'don't' is", friction.correction_marker("don't do that") is not None)
    check("a prompt opening on 'no' is", friction.correction_marker("No, use the other file") is not None)

    print("--json over the synthetic transcripts")
    proc = run("--since", SINCE, "--json")
    check("exit 0", proc.returncode == 0, proc.stderr)
    report = json.loads(proc.stdout or "{}")
    check(
        "top-level keys",
        set(report)
        >= {"since", "project", "transcripts", "corrections", "by_source", "recurring", "single_session_classes"},
        sorted(report),
    )
    rows = by_class(report)
    row_keys = {"class", "classified", "count", "sessions", "sources", "level", "enforcer", "message", "examples"}
    check("every row has the row keys", all(set(r) >= row_keys for r in report["recurring"]), report["recurring"])
    check(
        "every example has date, file, source and text",
        all(set(e) == {"date", "file", "source", "text"} for r in report["recurring"] for e in r["examples"]),
        report["recurring"],
    )
    check(
        "levels are from the enforcer ladder",
        all(r["level"] in {"architecture", "type", "lint", "hook", "test", "doc"} for r in report["recurring"]),
    )

    go = rows.get("stopped to ask for a go-ahead", {})
    check("a go-ahead class recurring in two sessions is reported", go.get("sessions") == 2, go)
    check(
        "blob copies and the relocated copy are not counted: 2 bounces + 2 re-asks",
        go.get("count") == 4 and go.get("sources") == {"hook": 2, "re-ask": 2},
        go,
    )
    ev = rows.get("edited without running a check", {})
    check("the evidence bounce recurs: 2 in 2 sessions", ev.get("count") == 2 and ev.get("sessions") == 2, ev)
    check("it proposes a hook with a draft message", ev.get("level") == "hook" and bool(ev.get("message")), ev)
    wt = rows.get("branch state in a shared checkout", {})
    check(
        "pushback prompts cluster by topic: 3 in 2 sessions",
        wt.get("count") == 3 and wt.get("sessions") == 2 and wt.get("sources") == {"prompt": 3},
        wt,
    )
    check(
        "examples prefer one per session, newest first",
        [e["date"] for e in wt.get("examples", [])][:2] == ["2026-11-12", "2026-11-10"],
        wt.get("examples"),
    )
    rv = rows.get("change without a test", {})
    check(
        "a HIGH review finding in two sessions' review agents recurs; LOW and the implement agent's do not count",
        rv.get("count") == 2 and rv.get("sources") == {"review": 2},
        rv,
    )
    check(
        "a review example drops the finding's location",
        any(e["text"].startswith("no test covers") for e in rv.get("examples", [])),
        rv.get("examples"),
    )
    check("a single-session class (Windows) is not reported", "Windows / shell / encoding portability" not in rows)
    check("single-session classes are counted", report.get("single_session_classes", 0) >= 1, report)
    everything = json.dumps(report)
    check("a tool result quoting a correction is not one", "the encoding is wrong" not in everything)
    check("a task notification is not a prompt", "this is wrong" not in everything)
    check("a record before --since is not counted", "3.11 build" not in everything)
    check("the long brief is not counted", "Build the importer" not in everything)
    check("a prompt after a bounced hand-back and a clean close is no re-ask", "ok thanks" not in everything)

    print("--project and the text view")
    proc = run("--since", SINCE, "--json", "--project", "beta")
    beta = json.loads(proc.stdout or "{}")
    check("--project keeps one project: nothing recurs in a single session", beta.get("recurring") == [], beta)
    check("--project reads only its transcripts", beta.get("transcripts") == 3, beta.get("transcripts"))
    proc = run("--since", SINCE)
    text = proc.stdout
    check("text view exits 0", proc.returncode == 0, proc.stderr)
    check(
        "text view names the class, its enforcer, its message and an example",
        "stopped to ask for a go-ahead - 4 in 2 sessions" in text
        and "enforcer (hook):" in text
        and "message:" in text
        and "c--repo-beta/sess-b.jsonl" in text,
        text,
    )
    check("it says it is a report, not a loop", "a report, not a loop" in text, text)
    proc = run("--since", "2026-13-01")
    check("a malformed --since exits 2", proc.returncode == 2, proc)

    print("the mtime skip: a file last written before --since (less a day of slack) is not opened")
    old = datetime.fromisoformat(SINCE).replace(tzinfo=UTC).timestamp() - 30 * 86400
    before, read_before, _ = friction.collect_corrections(PROJECTS, SINCE, "", None)
    stale = PROJECTS / "c--repo-delta" / "sess-old.jsonl"
    write(stale, [user("d1", "2026-10-01T10:00:00Z", "no, I said the old branch")])
    os.utime(stale, (old, old))
    after, read_after, _ = friction.collect_corrections(PROJECTS, SINCE, "", None)
    check(
        "an old file whose records all predate --since is skipped unread, the corrections unchanged",
        read_after == read_before and after == before,
        (read_before, read_after),
    )
    # The assumption the skip rests on: a record dated inside the window was written inside it, so its file's
    # mtime is at least that late. A copy that preserved older times breaks it - such a file is skipped and its
    # corrections are missed. Pinned as it is, so a change to the rule is a choice, not an accident.
    preserved = PROJECTS / "c--repo-delta" / "sess-preserved.jsonl"
    write(preserved, [user("d2", "2026-11-20T10:00:00Z", "no, I said the preserved branch")])
    os.utime(preserved, (old, old))
    missed, read_missed, _ = friction.collect_corrections(PROJECTS, SINCE, "", None)
    check(
        "a file with in-window records but an mtime before --since is skipped (the documented blind spot)",
        read_missed == read_before and "preserved branch" not in json.dumps([c.text for c in missed]),
        (read_missed, [c.text for c in missed][-3:]),
    )

    shutil.rmtree(TMP, ignore_errors=True)
    print()
    if failures:
        print(f"{len(failures)} FAILED: {failures}")
        return 1
    print("all passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
