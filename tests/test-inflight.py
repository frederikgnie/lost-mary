#!/usr/bin/env python3
"""Behavioural tests for scripts/inflight.py (in-flight liveness and resume notes). Exit 0 = all passed.

Everything runs in a throwaway temp dir: a git repository with a feature branch, a session transcript
holding one background Bash launch and one async Agent launch (the shapes observed on 2.1.341), task
output files, and a session registry. HOME, USERPROFILE, TEMP/TMP, $LOST_MARY_STATE_DIR and
$LOST_MARY_SESSIONS_DIR all point into the sandbox, so the real ~/.claude is neither read nor written.

The two fixtures the task pins: a DEAD item (its session is not running, its output last written two
hours ago) that SessionStart reports, and a LIVE one (its session runs, its output was written now)
that it leaves alone.

Usage: python tests/test-inflight.py
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import ModuleType
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "inflight.py"
NOPUNT = ROOT / "scripts" / "no-punt.py"
failures: list[str] = []

TMP = Path(tempfile.mkdtemp(prefix="inflight-")).resolve()
HOME = TMP / "home"
HOME.mkdir()
REAL_HOME = Path.home().resolve()
if HOME == REAL_HOME or HOME in REAL_HOME.parents:
    sys.exit(f"refusing to run: sandbox HOME {HOME} is or contains the real home {REAL_HOME}")
STATE = TMP / "state"
SESSIONS = TMP / "sessions"
SESSIONS.mkdir()
SANDBOX_TEMP = TMP / "temp"
SANDBOX_TEMP.mkdir()
REPO = TMP / "repo"
PROJECTS = TMP / "projects" / "C--repo"
PROJECTS.mkdir(parents=True)
ENV = {
    **os.environ,
    "HOME": str(HOME),
    "USERPROFILE": str(HOME),
    "TEMP": str(SANDBOX_TEMP),
    "TMP": str(SANDBOX_TEMP),
    "TMPDIR": str(SANDBOX_TEMP),
    "LOST_MARY_STATE_DIR": str(STATE),
    "LOST_MARY_SESSIONS_DIR": str(SESSIONS),
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@t",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@t",
    "GIT_CONFIG_GLOBAL": str(HOME / ".gitconfig"),
    "GIT_CONFIG_NOSYSTEM": "1",
}
ENV.pop("LOST_MARY_STUCK_AFTER", None)

S_DEAD = "11111111-aaaa-4aaa-8aaa-000000000001"
S_LIVE = "33333333-cccc-4ccc-8ccc-000000000003"
S_NEW = "22222222-bbbb-4bbb-8bbb-000000000002"
S_LATER = "44444444-dddd-4ddd-8ddd-000000000004"
S_FRESH = "55555555-eeee-4eee-8eee-000000000005"
BASH_ID = "b0evalrun"
AGENT_ID = "a1234567890abcdef"


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"{'ok  ' if ok else 'FAIL'}  {label}")
    if not ok:
        failures.append(f"{label}: {detail}"[:2000])


def git(cwd: Path, *args: str) -> str:
    r = subprocess.run(
        ["git", "-c", "core.autocrlf=false", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=ENV,
    )
    if r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} in {cwd} failed: {r.stderr}")
    return r.stdout.strip()


def hook(mode: str, payload: dict[str, Any] | str) -> subprocess.CompletedProcess[str]:
    data = payload if isinstance(payload, str) else json.dumps(payload)
    return subprocess.run(
        [sys.executable, str(SCRIPT), mode],
        input=data,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=ENV,
        cwd=str(REPO),
        timeout=60,
    )


def cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=ENV,
        cwd=str(REPO),
        timeout=60,
    )


def load(path: Path, name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def age(path: Path, seconds: float) -> None:
    stamp = time.time() - seconds
    os.utime(path, (stamp, stamp))


def register(session: str, pid: int) -> None:
    (SESSIONS / f"{session[:8]}.json").write_text(json.dumps({"pid": pid, "sessionId": session, "cwd": str(REPO)}))


def unregister(session: str) -> None:
    (SESSIONS / f"{session[:8]}.json").unlink()


def transcript_for(session: str, bash_out: Path, agent_out: Path) -> Path:
    """A session transcript with the launch results Claude Code writes for a background Bash and an async Agent."""
    bash_text = (
        f"Command running in background with ID: {BASH_ID}. Output is being written to: {bash_out}. "
        "You will be notified when it completes."
    )
    agent_text = (
        "Async agent launched successfully.\nagentId: "
        f"{AGENT_ID} (internal ID)\nThe agent is working in the background.\noutput_file: {agent_out}\n"
    )
    records = [
        {"type": "user", "message": {"role": "user", "content": "run the eval and review PR 50"}, "promptId": "p1"},
        {
            "type": "assistant",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "Done means: `python -m pytest`"}]},
        },
        {
            "type": "user",
            "message": {
                "role": "user",
                "content": [{"type": "tool_result", "tool_use_id": "t1", "content": bash_text}],
            },
            "toolUseResult": {"stdout": "", "stderr": "", "interrupted": False, "backgroundTaskId": BASH_ID},
        },
        {
            "type": "user",
            "message": {
                "role": "user",
                "content": [{"type": "tool_result", "tool_use_id": "t2", "content": agent_text}],
            },
            "toolUseResult": {
                "isAsync": True,
                "status": "async_launched",
                "agentId": AGENT_ID,
                "description": "Review PR 50 diff",
            },
        },
        {
            "type": "user",
            "message": {
                "role": "user",
                "content": [{"type": "tool_result", "tool_use_id": "t3", "content": "https://github.com/o/r/pull/50"}],
            },
        },
    ]
    path = PROJECTS / f"{session}.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")
    return path


def record_of(session: str) -> dict[str, Any]:
    found = list(STATE.glob(f"inflight/*/{session}.json"))
    return json.loads(found[0].read_text(encoding="utf-8")) if found else {}


def rewrite(session: str, **changes: Any) -> None:
    path = next(STATE.glob(f"inflight/*/{session}.json"))
    data = json.loads(path.read_text(encoding="utf-8"))
    data.update(changes)
    path.write_text(json.dumps(data), encoding="utf-8")


IN_FLIGHT_MESSAGE = f"""Pushed the fix and started the checks.

Resume:
- PR: #50
- Running: eval {BASH_ID} -> `evals/results/confirm-9`
- Left: the review's findings, then the stamp
- Next: read the review, fix HIGH findings, `scripts/pr-state.py reviewed 50`

IN FLIGHT: review agent {AGENT_ID} on PR #50 and eval {BASH_ID} writing `evals/results/confirm-9` on branch
feat/x; stuck after 45m. The task-notification resumes me."""


# --- fixtures ------------------------------------------------------------------------------------
git(TMP, "init", "-q", "-b", "main", str(REPO))
(REPO / "evals" / "results").mkdir(parents=True)
(REPO / "README.md").write_text("x", encoding="utf-8")
git(REPO, "add", "README.md")
git(REPO, "commit", "-q", "-m", "init")
git(REPO, "branch", "feat/x")

outputs = SANDBOX_TEMP / "claude" / "h4sh"
dead_tasks = outputs / S_DEAD / "tasks"
dead_tasks.mkdir(parents=True)
dead_bash = dead_tasks / f"{BASH_ID}.output"
dead_agent = dead_tasks / f"{AGENT_ID}.output"
dead_bash.write_text("run 1/10\n", encoding="utf-8")
dead_agent.write_text("{}\n", encoding="utf-8")
dead_transcript = transcript_for(S_DEAD, dead_bash, dead_agent)
background = [
    {
        "id": BASH_ID,
        "type": "shell",
        "status": "running",
        "description": "eval confirm",
        "command": "claude plugin eval",
    },
    {"id": "b0finished", "type": "shell", "status": "completed", "description": "ruff"},
]

# --- stop: the record and the resume note ----------------------------------------------------------
print("inflight.py stop - an IN FLIGHT turn leaves a record and a resume note")
payload = {
    "hook_event_name": "Stop",
    "session_id": S_DEAD,
    "cwd": str(REPO),
    "transcript_path": str(dead_transcript),
    "last_assistant_message": IN_FLIGHT_MESSAGE,
    "background_tasks": background,
    "session_crons": [],
}
register(S_DEAD, os.getppid())  # its Stop finds it in the registry: once it is gone, its absence means ended
r = hook("stop", payload)
unregister(S_DEAD)
rec = record_of(S_DEAD)
check("the owner's Stop found itself in the registry: owner_listed", rec.get("owner_listed") is True, str(rec)[:300])
check(
    "stop exits 0 and prints nothing to the user when no other session has a record",
    r.returncode == 0 and not r.stdout,
    r.stdout + r.stderr,
)
ids = {i["id"]: i for i in rec.get("items", [])}
check(
    "the running background task is an item; the completed one is not",
    BASH_ID in ids and "b0finished" not in ids,
    str(ids.keys()),
)
check("the agent named on the IN FLIGHT line is an item, from its transcript launch", AGENT_ID in ids, str(ids.keys()))
check(
    "each task watches its output file (from the launch result)",
    str(dead_bash) in ids.get(BASH_ID, {}).get("watch", [])
    and str(dead_agent) in ids.get(AGENT_ID, {}).get("watch", []),
    json.dumps(ids, indent=1),
)
line = ids.get("line", {})
check(
    "the IN FLIGHT line's products: the results path and the branch with its tip",
    any(p.replace("\\", "/").endswith("evals/results/confirm-9") for p in line.get("paths", []))
    and line.get("branches", {}).get("feat/x") == git(REPO, "rev-parse", "feat/x"),
    json.dumps(line),
)
check("stuck after 45m is read from the line", rec.get("stuck_after_min") == 45, str(rec.get("stuck_after_min")))
check(
    "the PR and the Done-means line are carried",
    rec.get("pr") == "50" and "pytest" in rec.get("done_means", ""),
    str(rec),
)
note_path = next(STATE.glob(f"inflight/*/{S_DEAD}.md"), None)
note = note_path.read_text(encoding="utf-8") if note_path else ""
check(
    "resume note: PR, branch, what runs and where its output goes, what is left, the next step",
    all(
        s in note
        for s in ("PR: #50", "Branch: main", str(dead_bash), "the review's findings", "fix HIGH findings", "IN FLIGHT")
    ),
    note,
)

print("inflight.py stop - only an IN FLIGHT close records; DONE or BLOCKED removes; a turn in between keeps it")
other = transcript_for(S_LATER, dead_bash, dead_agent)
later = {**payload, "session_id": S_LATER, "transcript_path": str(other)}
r = hook("stop", later)
check("a second session's IN FLIGHT stop is recorded", bool(record_of(S_LATER)), r.stderr)
r = hook("stop", {**later, "last_assistant_message": "DONE: ran it, 5 passed"})
check(
    "DONE removes record and note, even while the payload still lists a running task",
    not record_of(S_LATER) and not list(STATE.glob(f"inflight/*/{S_LATER}.md")),
    r.stderr,
)
r = hook("stop", {**later, "last_assistant_message": "Started it; I will check back."})
check("a running task with no IN FLIGHT close makes no record (a dev server is no claim)", not record_of(S_LATER))
hook("stop", later)
first = record_of(S_LATER)
hook("stop", {**later, "last_assistant_message": "It is 3 o'clock."})
kept = record_of(S_LATER)
check(
    "a turn in between (no closing line, the task still runs) leaves the record as it was",
    kept == first and "fix HIGH findings" in next(STATE.glob(f"inflight/*/{S_LATER}.md")).read_text(encoding="utf-8"),
    json.dumps(kept)[:400],
)
no_list = {k: v for k, v in later.items() if k != "background_tasks"}
hook("stop", {**no_list, "last_assistant_message": "ok"})
check("  and so does one whose payload has no task list", record_of(S_LATER) == first)
hook("stop", {**later, "last_assistant_message": "ok", "background_tasks": [{**background[0], "status": "completed"}]})
pruned = {i["id"] for i in record_of(S_LATER).get("items", [])}
check(
    "a task the list shows ended is dropped; the agent the IN FLIGHT line named and the line stay",
    BASH_ID not in pruned and AGENT_ID in pruned and "line" in pruned,
    str(pruned),
)
hook("stop", later)
rewrite(S_LATER, recorded_at=time.time() - 600, reported_to=["x"])
again = record_of(S_LATER)
hook("stop", later)
check(
    "the same work closed IN FLIGHT again keeps its clock and marks",
    record_of(S_LATER).get("recorded_at") == again["recorded_at"] and record_of(S_LATER).get("reported_to") == ["x"],
    json.dumps(record_of(S_LATER))[:300],
)
r = hook(
    "stop",
    {
        **later,
        "last_assistant_message": "```\nIN FLIGHT: an example close\n```\n\nDONE: ran it",
        "background_tasks": [],
    },
)
check("an IN FLIGHT line inside a fence is an example; the turn closed DONE: record removed", not record_of(S_LATER))
hook(
    "stop",
    {
        **later,
        "last_assistant_message": f"IN FLIGHT: eval {BASH_ID} on feat/x.\n\nBLOCKED: the API key is yours to set.",
    },
)
check("IN FLIGHT beside a BLOCKED: the work still runs, so it is recorded", bool(record_of(S_LATER)))
hook("stop", {**later, "last_assistant_message": "BLOCKED: the API key is yours to set.", "background_tasks": []})
check("  and a plain BLOCKED close removes it", not record_of(S_LATER))


def note_line(task_id: str, shape: str = "real") -> str:
    text = f"<task-notification>\n<task-id>{task_id}</task-id>\n<status>completed</status>\n</task-notification>"
    if shape == "tool_result_block":  # a tool result quoting one (a grep over transcripts), no toolUseResult key
        content: Any = [{"type": "tool_result", "tool_use_id": "t9", "content": text}]
        return json.dumps({"type": "user", "message": {"role": "user", "content": content}})
    if shape == "tool_use_result":  # the toolUseResult key alone marks a tool result, even with plain text content
        return json.dumps({"type": "user", "message": {"role": "user", "content": text}, "toolUseResult": {}})
    return json.dumps({"type": "user", "message": {"role": "user", "content": text}})


def item_ids(session: str) -> set[str]:
    return {i["id"] for i in record_of(session).get("items", [])}


hook("stop", later)
for shape in ("tool_result_block", "tool_use_result"):
    with other.open("a", encoding="utf-8") as handle:
        handle.write(note_line(BASH_ID, shape) + "\n")
    hook("stop", {**no_list, "last_assistant_message": "ok"})
    check(f"a tool result that quotes a task notification ends nothing ({shape})", BASH_ID in item_ids(S_LATER))
with other.open("a", encoding="utf-8") as handle:
    handle.write(note_line(BASH_ID) + "\n")
hook("stop", {**no_list, "last_assistant_message": "ok"})
check(
    "the transcript's task notification ends the task: a turn in between drops it",
    BASH_ID not in {i["id"] for i in record_of(S_LATER).get("items", [])} and bool(record_of(S_LATER)),
)
hook("stop", later)
check(
    "an IN FLIGHT close naming a task that already reported back does not record it",
    BASH_ID not in {i["id"] for i in record_of(S_LATER).get("items", [])},
    json.dumps(record_of(S_LATER).get("items"))[:300],
)
hook("stop", {**later, "last_assistant_message": "DONE: ok", "background_tasks": []})

print("inflight.py stop - what a close claims: named tasks, session-bound types, `IN FLIGHT: none`")
fresh_t = transcript_for(S_FRESH, dead_bash, dead_agent)
fresh = {**payload, "session_id": S_FRESH, "transcript_path": str(fresh_t)}
dev = {"id": "b0devsrv", "type": "shell", "status": "running", "description": "npm run dev"}
cloud = {"id": "c0cloud01", "type": "cloud session", "status": "running", "description": "port the parser"}
hook(
    "stop",
    {
        **fresh,
        "last_assistant_message": "IN FLIGHT: the cloud session c0cloud01 ports the parser.",
        "background_tasks": [dev, cloud],
    },
)
items = {i["id"]: i for i in record_of(S_FRESH).get("items", [])}
check("a running task the close does not name (a dev server) is not recorded", "b0devsrv" not in items, str(items))
hook(
    "stop",
    {
        **fresh,
        "last_assistant_message": f"IN FLIGHT: eval {BASH_ID}.",
        "background_tasks": [{"id": BASH_ID, "type": "local_bash", "status": "running"}],
    },
)
check(
    "a payload type word it does not know, for a task with a launch result: still session-bound",
    record_of(S_FRESH).get("items", [{}])[0].get("session_bound") is True,
    json.dumps(record_of(S_FRESH).get("items"))[:300],
)
hook("stop", {**fresh, "last_assistant_message": "- IN FLIGHT: none", "background_tasks": []})
check("a close whose only closing line is `IN FLIGHT: none` removes the record, like DONE", not record_of(S_FRESH))
hook(
    "stop",
    {
        **fresh,
        "last_assistant_message": "IN FLIGHT: the cloud session c0cloud01 ports the parser.",
        "background_tasks": [dev, cloud],
    },
)
items = {i["id"]: i for i in record_of(S_FRESH).get("items", [])}
check(
    "a named task of a type that may outlive its session (cloud session) is recorded, never session-bound",
    "c0cloud01" in items and items["c0cloud01"]["session_bound"] is False,
    str(items),
)
hook(
    "stop", {**fresh, "last_assistant_message": "Status:\n- IN FLIGHT: none\n- DONE: merged #9", "background_tasks": []}
)
check("`IN FLIGHT: none` in a status list is no claim: the DONE close removes the record", not record_of(S_FRESH))
hook("stop", {**fresh, "last_assistant_message": "IN FLIGHT: results land in `evals/results/confirm-9`."})
hook("stop", {**fresh, "last_assistant_message": "It is 3.", "background_tasks": []})
check(
    "a line-only record survives a turn in between whose task list is empty",
    item_ids(S_FRESH) == {"line"},
    str(item_ids(S_FRESH)),
)
hook("stop", {**fresh, "last_assistant_message": "DONE: ok", "background_tasks": []})

print("inflight.py - the transcript scan cache")
mod_scan = load(SCRIPT, "inflight_scan")
cache_t = TMP / "cache-transcript.jsonl"
cache = TMP / "cache.scan"
launch_line = json.dumps({"type": "user", "toolUseResult": {"backgroundTaskId": "bcache001"}, "message": {}})
cache_t.write_text(launch_line + "\n" + note_line("bcache001")[:40], encoding="utf-8")  # the last record half-written
launched, _, _, told = mod_scan.scan_transcript(str(cache_t), cache)
check("a half-written last record is left for the next read", "bcache001" in launched and not told, str(told))
with cache_t.open("a", encoding="utf-8") as handle:
    handle.write(note_line("bcache001")[40:] + "\n")
launched, _, _, told = mod_scan.scan_transcript(str(cache_t), cache)
check("  and read whole once complete, from the cached offset", "bcache001" in launched and "bcache001" in told)
saved = json.loads(cache.read_text(encoding="utf-8"))
check("the cache's offset is the end of the last whole record", saved["offset"] == cache_t.stat().st_size, str(saved))
raw = cache_t.read_bytes()
cache_t.write_bytes(raw.replace(b"bcache001", b"bcache00X", 1))  # same length, before the offset
launched, _, _, _ = mod_scan.scan_transcript(str(cache_t), cache)
check("bytes before the cached offset are not read again", "bcache00X" not in launched, str(launched))
cache_t.write_text(json.dumps({"type": "user", "toolUseResult": {"backgroundTaskId": "bcache002"}}) + "\n")
launched, _, _, told = mod_scan.scan_transcript(str(cache_t), cache)
check(
    "a transcript shorter than the cached offset is read again from the start",
    "bcache002" in launched,
    str(launched),
)
(TMP / "other.jsonl").write_text(json.dumps({"type": "user"}) + "\n" * 400, encoding="utf-8")
launched, _, _, _ = mod_scan.scan_transcript(str(TMP / "other.jsonl"), cache)
check("a cache for another transcript is not used", not launched, str(launched))

# --- the dead fixture and the live fixture --------------------------------------------------------
print("inflight.py start - a dead item is reported, a live one is left alone")
# Dead: the owner is not in the session registry, its outputs were last written before the record.
rewrite(S_DEAD, recorded_at=time.time() - 3 * 3600)
age(dead_bash, 4 * 3600)  # before the record: nothing it writes moved after the IN FLIGHT close
age(dead_agent, 4 * 3600)
# Live: owner registered with this test's own (running) pid, its output written just now.
live_tasks = outputs / S_LIVE / "tasks"
live_tasks.mkdir(parents=True)
live_bash = live_tasks / f"{BASH_ID}.output"
live_agent = live_tasks / f"{AGENT_ID}.output"
live_bash.write_text("run 3/10\n", encoding="utf-8")
live_agent.write_text("{}\n", encoding="utf-8")
live_transcript = transcript_for(S_LIVE, live_bash, live_agent)
register(S_LIVE, os.getpid())
hook(
    "stop",
    {
        **payload,
        "session_id": S_LIVE,
        "transcript_path": str(live_transcript),
        "last_assistant_message": f"IN FLIGHT: review agent {AGENT_ID} and eval {BASH_ID} on PR #51.",
        "background_tasks": [{"id": BASH_ID, "type": "shell", "status": "running", "description": "eval live"}],
    },
)
r = hook("start", {"hook_event_name": "SessionStart", "session_id": S_NEW, "cwd": str(REPO), "source": "startup"})
out = r.stdout
check("start exits 0", r.returncode == 0, r.stderr)
check(
    "the dead fixture: DEAD, its session not running, with the age of its last side effect",
    f"DEAD: shell {BASH_ID}" in out and "is no longer running" in out and "4h00m ago" in out,
    out,
)
check("the dead fixture's resume note is surfaced", "fix HIGH findings" in out and "PR: #50" in out, out)
check("the live fixture is left alone: nothing about its session", S_LIVE[:8] not in out, out)

r = hook("start", {"hook_event_name": "SessionStart", "session_id": S_NEW, "cwd": str(REPO), "source": "startup"})
check("each record is reported to a session once", r.returncode == 0 and r.stdout.strip() == "", r.stdout)
r = hook("start", {"hook_event_name": "SessionStart", "session_id": S_FRESH, "cwd": str(REPO), "source": "startup"})
check(
    "and to one session in all: a third session in the repository hears nothing of it",
    f"DEAD: shell {BASH_ID}" not in r.stdout,
    r.stdout,
)
check(
    "a live record shown nothing is not marked told, so its death still reaches this session",
    S_NEW in record_of(S_DEAD).get("reported_to", []) and S_NEW not in record_of(S_LIVE).get("reported_to", []),
    f"{record_of(S_DEAD).get('reported_to')} / {record_of(S_LIVE).get('reported_to')}",
)

print("inflight.py start - stalled, produced, compact")
# Stalled: the owner still runs, but nothing moved for longer than its stuck-after time.
rewrite(S_LIVE, recorded_at=time.time() - 3 * 3600, reported_to=[S_LIVE])
age(live_bash, 2 * 3600)
age(live_agent, 2 * 3600)
sub = live_transcript.with_suffix("") / "subagents"
sub.mkdir(parents=True)
(sub / f"agent-{AGENT_ID}.jsonl").write_text("{}\n", encoding="utf-8")
r = hook("start", {"hook_event_name": "SessionStart", "session_id": S_NEW, "cwd": str(REPO), "source": "startup"})
check(
    "STALLED is never told: its session still runs, or the wait is quiet by design",
    "STALLED" not in r.stdout and S_LIVE[:8] not in r.stdout,
    r.stdout,
)
r = cli("list")
live_part = r.stdout.split(S_LIVE, 1)[-1].split("\n\n")[0]
check(
    "owner running, outputs quiet past stuck-after, agent transcript fresh: only the shell is STALLED",
    f"stalled  shell {BASH_ID}" in live_part and f"live     subagent {AGENT_ID}" in live_part,
    r.stdout,
)

# Produced: the line's product moved after the record - left alone even though its owner is gone.
(REPO / "evals" / "results" / "confirm-9").mkdir()
(REPO / "evals" / "results" / "confirm-9" / "summary.json").write_text("{}", encoding="utf-8")
git(REPO, "switch", "-q", "feat/x")
(REPO / "fix.txt").write_text("fix", encoding="utf-8")
git(REPO, "add", "fix.txt")
git(REPO, "commit", "-q", "-m", "fix")
git(REPO, "switch", "-q", "main")
rewrite(S_DEAD, reported_to=[])
r = hook("start", {"hook_event_name": "SessionStart", "session_id": S_NEW, "cwd": str(REPO), "source": "startup"})
check(
    "a product that moved after the record is not reported (the line item), dead tasks still are",
    "DEAD: IN FLIGHT line" not in r.stdout
    and "STALLED: IN FLIGHT line" not in r.stdout
    and f"DEAD: shell {BASH_ID}" in r.stdout,
    r.stdout,
)
mod = load(SCRIPT, "inflight")
rec = record_of(S_DEAD)
line_item = next(i for i in rec["items"] if i["kind"] == "line")
os.environ.update({k: v for k, v in ENV.items() if k.startswith(("LOST_MARY", "TEMP", "TMP"))})
verdict, why = mod.judge(rec, {**line_item, "paths": []}, time.time(), set())
check("a branch tip other than the recorded one reads as produced", verdict == "produced" and "feat/x" in why, why)
verdict, _ = mod.judge(rec, {**line_item, "paths": [], "branches": {}}, time.time(), set())
check("a line that names nothing observable stalls after its stuck-after time", verdict == "stalled", verdict)
bash_item = next(i for i in rec["items"] if i["id"] == BASH_ID)
fresh = TMP / "fresh.output"
fresh.write_text("10/10 done\n", encoding="utf-8")
verdict, why = mod.judge(rec, {**bash_item, "watch": [str(fresh)]}, time.time(), set())
check(
    "its session ended but it wrote output after the record: ENDED (read it), not DEAD (redo it)",
    verdict == "ended" and str(fresh) in why,
    why,
)
verdict, _ = mod.judge(rec, bash_item, time.time(), None)
check("a registry that vouches for no one: never dead, the stuck-after clock decides", verdict == "stalled", verdict)
verdict, _ = mod.judge({**rec, "owner_listed": False}, bash_item, time.time(), set())
check(
    "an owner its own Stop did not find in the registry (another profile's): never dead",
    verdict == "stalled",
    verdict,
)

r = hook("start", {"hook_event_name": "SessionStart", "session_id": S_LIVE, "cwd": str(REPO), "source": "compact"})
check("compact: the session's own note is printed again", "Resume note - session " + S_LIVE in r.stdout, r.stdout)
r = hook("start", {"hook_event_name": "SessionStart", "session_id": S_NEW, "cwd": str(REPO), "source": "compact"})
check(
    "compact: dead work already told is told again (the context that held it is gone)",
    "DEAD: shell" in r.stdout,
    r.stdout,
)

# --- a later session's Stop tells the user ---------------------------------------------------------
print("inflight.py stop - a later session's Stop reports dead work in systemMessage, never blocking")
rewrite(S_DEAD, stop_told=[])
register(S_LATER, os.getppid())
r = hook(
    "stop",
    {
        "hook_event_name": "Stop",
        "session_id": S_LATER,
        "cwd": str(REPO),
        "last_assistant_message": "DONE: x",
        "background_tasks": [],
    },
)
try:
    shown = json.loads(r.stdout).get("systemMessage", "") if r.stdout.strip() else ""
except json.JSONDecodeError:
    shown = ""
check(
    "exit 0 with a systemMessage naming the dead task",
    r.returncode == 0 and f"DEAD: shell {BASH_ID}" in shown,
    r.stdout,
)
check(
    "  and no decision or continuation in the output",
    '"decision"' not in r.stdout and "additionalContext" not in r.stdout,
)

r = hook(
    "stop",
    {"hook_event_name": "Stop", "session_id": S_LATER, "cwd": str(REPO), "last_assistant_message": "DONE: y"},
)
check("the Stop report is made once per session", r.returncode == 0 and not r.stdout.strip(), r.stdout)
r = hook(
    "stop",
    {"hook_event_name": "Stop", "session_id": S_FRESH, "cwd": str(REPO), "last_assistant_message": "DONE: z"},
)
check("and once in all: another session's Stop says nothing of it", not r.stdout.strip(), r.stdout)

print("inflight.py - a registry it cannot trust never yields DEAD")
aside = TMP / "sessions-aside"
SESSIONS.rename(aside)
rewrite(S_DEAD, reported_to=[])
r = hook("start", {"hook_event_name": "SessionStart", "session_id": S_FRESH, "cwd": str(REPO), "source": "startup"})
check(
    "no registry: no DEAD or ENDED (the dead fixture is only stalled, and not told)",
    r.returncode == 0 and "DEAD:" not in r.stdout and "ENDED:" not in r.stdout,
    r.stdout,
)
aside.rename(SESSIONS)
S_OTHER = "66666666-ffff-4fff-8fff-000000000006"
other_tasks = outputs / S_OTHER / "tasks"
other_tasks.mkdir(parents=True)
other_bash = other_tasks / f"{BASH_ID}.output"
other_bash.write_text("x\n", encoding="utf-8")
hook(
    "stop",
    {
        **payload,
        "session_id": S_OTHER,
        "transcript_path": str(transcript_for(S_OTHER, other_bash, other_bash)),
        "last_assistant_message": f"IN FLIGHT: eval {BASH_ID}.",
    },
)
rewrite(S_OTHER, recorded_at=time.time() - 3 * 3600)
age(other_bash, 4 * 3600)
r = hook("start", {"hook_event_name": "SessionStart", "session_id": S_FRESH, "cwd": str(REPO), "source": "startup"})
listed = cli("list").stdout.split(S_OTHER, 1)[-1].split("\n\n")[0]
check(
    "a record whose owner was not in this registry at its Stop is never DEAD: stalled in list, not told",
    S_OTHER[:8] not in r.stdout and f"stalled  shell {BASH_ID}" in listed,
    r.stdout + listed,
)
bad = next(STATE.glob(f"inflight/*/{S_OTHER}.json"))
data = json.loads(bad.read_text(encoding="utf-8"))
data["items"][0]["branches"] = "not a mapping"
data["owner_listed"] = True  # its owner gone, so it is judged (a record whose owner runs is skipped unread)
data["reported_to"] = []
bad.write_text(json.dumps(data), encoding="utf-8")
rewrite(S_DEAD, reported_to=[])
r = hook("start", {"hook_event_name": "SessionStart", "session_id": S_FRESH, "cwd": str(REPO), "source": "startup"})
check(
    "a malformed record is skipped with a notice; the others are still reported",
    r.returncode == 0 and "skipped a malformed record" in r.stderr and f"DEAD: shell {BASH_ID}" in r.stdout,
    r.stdout + r.stderr,
)
bad.unlink()

# --- fail open, CLI ----------------------------------------------------------------------------------
print("inflight.py - fails open; list and dismiss")
r = hook("start", "not json")
check("unreadable payload: exit 0 with a notice on stderr", r.returncode == 0 and "inflight:" in r.stderr, r.stderr)
r = hook("stop", {"session_id": "../../etc", "cwd": str(REPO)})
check("a session id that is not an id writes nothing", r.returncode == 0 and "session_id" in r.stderr, r.stderr)
r = hook("stop", {**payload, "agent_id": "a1", "session_id": S_LATER})
check("a subagent's stop records nothing", r.returncode == 0 and not record_of(S_LATER), r.stderr)
r = cli("list")
check(
    "list prints the records with their verdicts",
    r.returncode == 0 and "dead" in r.stdout and S_DEAD in r.stdout,
    r.stdout,
)
r = cli("dismiss", "")
check("dismiss with an empty or short id removes nothing", r.returncode == 1 and bool(record_of(S_DEAD)), r.stderr)
r = hook("Stop", payload)
check("a hook wired with an unknown mode exits 1 (never 2, which blocks a Stop)", r.returncode == 1, r.stderr)
r = cli("dismiss", S_DEAD[:8])
check("dismiss removes a session's record and note", r.returncode == 0 and not record_of(S_DEAD), r.stdout + r.stderr)
rewrite(S_LIVE, recorded_at=time.time() - 4 * 86400)
cli("list")
check("a record past KEEP_DAYS is dropped on the next run", not record_of(S_LIVE))

# --- agreement with no-punt ---------------------------------------------------------------------------
print("inflight.py - agrees with no-punt")
nopunt = load(NOPUNT, "no_punt")
check(
    "CLOSING_LINE is no-punt's (a literal tab there, \\t here)",
    mod.CLOSING_LINE.pattern.replace("\\t", "\t") == nopunt.CLOSING_LINE.pattern.replace("\\t", "\t"),
    f"{mod.CLOSING_LINE.pattern!r} vs {nopunt.CLOSING_LINE.pattern!r}",
)
check(
    "a close with PR, Running, Left and Next lines is not bounced by no-punt as a leftover list",
    nopunt.hand_back(IN_FLIGHT_MESSAGE) is None,
    str(nopunt.hand_back(IN_FLIGHT_MESSAGE)),
)

# --- replay-inflight.py ---------------------------------------------------------------------------
print("replay-inflight.py - counts what the hook would tell, on transcripts")
rp = TMP / "replay-projects" / "c--repo-r"
rp.mkdir(parents=True)


def turn(at: str, text: str) -> list[dict[str, Any]]:
    return [
        {"type": "user", "timestamp": at, "message": {"role": "user", "content": "go"}},
        {
            "type": "assistant",
            "timestamp": at,
            "message": {"role": "assistant", "content": [{"type": "text", "text": text}]},
        },
    ]


launch = {
    "type": "user",
    "timestamp": "2026-12-01T10:00:01Z",
    "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t", "content": "started"}]},
    "toolUseResult": {"backgroundTaskId": "bdied0001"},
}
sessions_r = {
    "a1": [*turn("2026-12-01T10:00:00Z", "x"), launch, *turn("2026-12-01T10:01:00Z", "IN FLIGHT: eval bdied0001.")],
    "a2": [*turn("2026-12-01T11:00:00Z", "IN FLIGHT: PR #9 waits for review.")],
    "a3": [*turn("2026-12-01T12:00:00Z", "IN FLIGHT: x"), *turn("2026-12-01T12:05:00Z", "DONE: y")],
    "a4": [*turn("2026-12-01T13:00:00Z", "DONE: later session")],
}
for name, recs in sessions_r.items():
    (rp / f"{name}.jsonl").write_text("\n".join(json.dumps(r) for r in recs) + "\n", encoding="utf-8")
r = subprocess.run(
    [
        sys.executable,
        str(ROOT / "scripts" / "replay-inflight.py"),
        "--since",
        "2026-11-30",
        "--projects",
        str(rp.parent),
    ],
    capture_output=True,
    text=True,
    env=ENV,
    timeout=120,
)
check(
    "replay: an orphaned task is told once, a line-only record never; DONE closes",
    r.returncode == 0
    and "orphaned 1, line only 1" in r.stdout
    and "IN FLIGHT closes: 3 in 3 sessions" in r.stdout
    and "what inflight.py tells (DEAD / ENDED tasks only, once in all): 1 records" in r.stdout,
    r.stdout + r.stderr,
)

shutil.rmtree(TMP, ignore_errors=True)
if failures:
    print(f"\n{len(failures)} failed:")
    for f in failures:
        print(f"  {f}")
    sys.exit(1)
print("\nall passed")
