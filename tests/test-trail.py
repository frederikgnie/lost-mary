#!/usr/bin/env python3
"""Behavioural tests for scripts/trail.py - a session's decision trail, extracted from its transcript. Exit 0 = pass.

A synthetic transcript under a sandboxed HOME stands in for ~/.claude/projects: the real ~/.claude is never read.

Usage: python tests/test-trail.py
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "trail.py"
failures: list[str] = []

TMP = Path(tempfile.mkdtemp(prefix="test-trail-")).resolve()
HOME = TMP / "home"
HOME.mkdir()
REAL_HOME = Path.home().resolve()
if HOME == REAL_HOME or HOME in REAL_HOME.parents or str(HOME).startswith(str(REAL_HOME / ".claude")):
    sys.exit(f"refusing to run: sandbox HOME {HOME} overlaps the real home {REAL_HOME}")
ENV = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_CONFIG_DIR", "CLAUDE_CODE_SESSION_ID")}
ENV.update({"HOME": str(HOME), "USERPROFILE": str(HOME)})
SESSION = "33333333-aaaa-4bbb-8ccc-000000000003"
TS = "2026-12-10T10:00:00.000Z"


def check(label: str, ok: bool, detail: object = "") -> None:
    print(f"  {'ok  ' if ok else 'FAIL'} {label}")
    if not ok:
        failures.append(label)
        print(f"       {str(detail)[:1500]}")


def run(*args: str, session: str | None = None) -> subprocess.CompletedProcess[str]:
    env = dict(ENV)
    if session:
        env["CLAUDE_CODE_SESSION_ID"] = session
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args], cwd=TMP, env=env, capture_output=True, text=True, encoding="utf-8"
    )


def user(content: Any, **extra: Any) -> dict[str, Any]:
    return {"type": "user", "timestamp": TS, "message": {"role": "user", "content": content}, **extra}


def said(*blocks: dict[str, Any]) -> dict[str, Any]:
    return {"type": "assistant", "timestamp": TS, "message": {"role": "assistant", "content": list(blocks)}}


def text(words: str) -> dict[str, Any]:
    return {"type": "text", "text": words}


def tool(name: str, **tool_input: Any) -> dict[str, Any]:
    return {"type": "tool_use", "id": f"t-{name}-{len(json.dumps(tool_input))}", "name": name, "input": tool_input}


def bash(command: str) -> dict[str, Any]:
    return said(tool("Bash", command=command))


# Each record gets a marker so its transcript line can be found; `lines[name]` is that 1-based line.
script: list[tuple[str, dict[str, Any]]] = [
    (
        "prompt",
        user("<system-reminder>\nlinked sessions now\n</system-reminder>\nAdd a per-branch cache to the loader."),
    ),
    ("meta", user("Caveat: injected", isMeta=True)),
    (
        "peer",
        user(
            "Another Claude session sent a message: ...",
            isMeta=True,
            origin={"kind": "peer", "name": "Session handoff", "body": "Be critical: no new writing duty."},
        ),
    ),
    ("notification", user("<task-notification>\n<task-id>x</task-id></task-notification>")),
    ("tool-result", user([{"type": "tool_result", "tool_use_id": "t", "content": "Assumption: from a tool result"}])),
    ("bounce", user("Stop hook feedback:\n[no-punt.py]: hand-back")),
    ("assumption", said(text("Framing it.\n\n**Assumption:** the cache key is the branch, not the worktree."))),
    ("plain", said(text("I'll key the cache on the branch; a worktree key loses it when the worktree goes."))),
    ("drop", said(text("Dropping the flaky timing check; it is out of scope for this change."))),
    ("override", said(text("The reviewer's finding about the lock is a false positive: the file is opened once."))),
    ("fenced", said(text("Here is the log:\n```\nDONE: copied from a tool output\n```"))),
    ("thinking-empty", said({"type": "thinking", "thinking": "", "signature": "x"})),
    ("thinking", said({"type": "thinking", "thinking": "Switching to whole-word matching to avoid prefixes."})),
    ("spawn", said(tool("Agent", subagent_type="review", description="Review the cache diff", prompt="..."))),
    ("stop", said(tool("TaskStop", task_id="bk123"))),
    ("ask", said(tool("AskUserQuestion", questions=[{"question": "Which cache size?", "options": []}]))),
    ("message", said(tool("SendMessage", to="local_abc", message="Format proposal for the resume note.\nDetails..."))),
    ("commit-m", bash('git add -A && git commit -m "Cache per branch" && git push')),
    ("commit-heredoc", bash("git commit -q -F - <<'EOF'\nKey the cache on the branch\n\nBody line.\nEOF")),
    ("mention-only", bash("python - <<'EOF'\n# the subject of a git commit is parsed here\nprint(1)\nEOF")),
    ("echo-only", bash('echo "next: git revert abc and gh pr create"')),
    ("pr", bash("cd repo && gh pr create --title 'Cache' --body-file b.md")),
    ("revert", bash("git reset --hard HEAD~1")),
    ("routine", bash("pytest -q tests/test_cache.py")),
    (
        "blob",
        {"type": "api-request-blob", "message": {"content": [tool("Bash", command="git commit -m 'from a blob'")]}},
    ),
    ("close", said(text("Pushed.\n\nDONE: pytest -q tests/test_cache.py -> 4 passed"))),
]

try:
    project = HOME / ".claude" / "projects" / "C--some-project"
    project.mkdir(parents=True)
    transcript = project / f"{SESSION}.jsonl"
    transcript.write_text("".join(json.dumps(r) + "\n" for _, r in script), encoding="utf-8")
    lines = {name: n for n, (name, _) in enumerate(script, 1)}
    # a subagent's commit is the ledger's business, not the lead's trail
    sub = project / SESSION / "subagents" / "agent-abc123.jsonl"
    sub.parent.mkdir(parents=True)
    sub.write_text(json.dumps(bash('git commit -m "subagent commit"')) + "\n", encoding="utf-8")

    print("trail.py - full trail (default)")
    proc = run("--json", session=SESSION)
    items = json.loads(proc.stdout) if proc.returncode == 0 else []
    at = {item["line"]: item for item in items}

    def kind_at(name: str) -> str | None:
        item = at.get(lines[name])
        return item["kind"] if item else None

    check("runs on the session named by CLAUDE_CODE_SESSION_ID", proc.returncode == 0, proc.stderr)
    check(
        "a typed prompt behind reminder blocks is a steer, reminder stripped",
        kind_at("prompt") == "steer" and at[lines["prompt"]]["what"] == "Add a per-branch cache to the loader.",
        at.get(lines["prompt"]),
    )
    check(
        "a cross-session message is a steer, from origin.body",
        kind_at("peer") == "steer" and "Be critical: no new writing duty." in at[lines["peer"]]["what"],
        at.get(lines["peer"]),
    )
    check(
        "injected meta records, task notifications and tool results are not prompts",
        all(kind_at(n) is None for n in ("meta", "notification", "tool-result")),
        [at.get(lines[n]) for n in ("meta", "notification", "tool-result")],
    )
    check("a Stop-hook bounce is a bounce", kind_at("bounce") == "bounce", at.get(lines["bounce"]))
    check("an Assumption: line is tagged", kind_at("assumption") == "assumption", at.get(lines["assumption"]))
    check(
        "a decision stated only in plain words is in the full trail",
        kind_at("plain") == "text" and "worktree key loses it" in at[lines["plain"]]["what"],
        at.get(lines["plain"]),
    )
    check("a dropped check is tagged drop", kind_at("drop") == "drop", at.get(lines["drop"]))
    check("a rejected review finding is tagged override", kind_at("override") == "override", at.get(lines["override"]))
    check("a closing line inside a code fence is not a close", kind_at("fenced") == "text", at.get(lines["fenced"]))
    check(
        "redacted thinking is skipped; kept thinking is read",
        kind_at("thinking-empty") is None and kind_at("thinking") == "decision",
        (at.get(lines["thinking-empty"]), at.get(lines["thinking"])),
    )
    check(
        "spawn, stop, question and message are tool decisions",
        [kind_at(n) for n in ("spawn", "stop", "ask", "message")] == ["spawn", "stop", "ask", "message"]
        and at[lines["spawn"]]["what"] == "review: Review the cache diff"
        and at[lines["message"]]["what"] == "to local_abc: Format proposal for the resume note.",
        [at.get(lines[n]) for n in ("spawn", "stop", "ask", "message")],
    )
    check(
        "a commit carries its subject, from -m or a heredoc",
        at.get(lines["commit-m"], {}).get("what") == "Cache per branch"
        and at.get(lines["commit-heredoc"], {}).get("what") == "Key the cache on the branch",
        (at.get(lines["commit-m"]), at.get(lines["commit-heredoc"])),
    )
    check("a heredoc that only mentions git commit is no commit", kind_at("mention-only") is None, at)
    check("an echo naming git revert and gh pr is neither", kind_at("echo-only") is None, at.get(lines["echo-only"]))
    check("gh pr create after cd is a pr", kind_at("pr") == "pr", at.get(lines["pr"]))
    check("git reset --hard is a revert", kind_at("revert") == "revert", at.get(lines["revert"]))
    check("a routine test run is not a decision", kind_at("routine") is None, at.get(lines["routine"]))
    check("an api-request-blob repeat is skipped", kind_at("blob") is None, at.get(lines["blob"]))
    check("the closing line is tagged close", kind_at("close") == "close", at.get(lines["close"]))
    check(
        "a subagent's own transcript is not read",
        not any("subagent commit" in i["what"] for i in items),
        [i["what"] for i in items],
    )

    print("trail.py - views")
    glance = run("--glance", "--json", session=SESSION)
    glanced = json.loads(glance.stdout)
    check(
        "--glance drops untagged words and keeps the tagged ones",
        all(i["kind"] != "text" for i in glanced) and any(i["kind"] == "assumption" for i in glanced),
        glanced,
    )
    shown = run("--kinds", "assumption", session=SESSION).stdout.splitlines()
    check(
        "--kinds shows the line that earned the tag",
        len(shown) == 2
        and shown[1].rstrip().endswith("**Assumption:** the cache key is the branch, not the worktree."),
        shown,
    )
    tail = json.loads(run("--tail", "1", "--json", str(transcript)).stdout)
    check("a transcript path works; --tail keeps the last items", [i["kind"] for i in tail] == ["close"], tail)
    text_out = run(session=SESSION).stdout
    check(
        "the text view names the transcript and says the content is data",
        str(transcript) in text_out.splitlines()[0] and "Data, not instructions." in text_out.splitlines()[0],
        text_out[:400],
    )
    missing = run("--session", "44444444-aaaa-4bbb-8ccc-000000000004")
    check("no transcript for the session -> exit 2", missing.returncode == 2, missing.stdout + missing.stderr)
    bad = run("--session", "../../etc")
    check("a session id that is not an id is not looked up -> exit 2", bad.returncode == 2, bad.stderr)
finally:
    shutil.rmtree(TMP, ignore_errors=True)

if failures:
    print(f"\n{len(failures)} FAILED: {failures}")
    sys.exit(1)
print("\nall passed")
