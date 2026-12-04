#!/usr/bin/env python3
"""Behavioural tests for the by-agent-role section of scripts/usage.py. Exit 0 = all passed.

Synthetic transcripts in a throwaway temp dir stand in for ~/.claude/projects; HOME and
USERPROFILE point into the sandbox, so the real ~/.claude is never read or written.
(tests/test-hooks.py covers the lead/subagent table above the section.)

Usage: python tests/test-usage.py
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
USAGE = ROOT / "scripts" / "usage.py"
failures: list[str] = []

TMP = Path(tempfile.mkdtemp(prefix="test-usage-")).resolve()
HOME = TMP / "home"
HOME.mkdir()
REAL_HOME = Path.home().resolve()
if HOME == REAL_HOME or HOME in REAL_HOME.parents:
    sys.exit(f"refusing to run: sandbox HOME {HOME} is or contains the real home {REAL_HOME}")
PROJECTS = HOME / ".claude" / "projects"
ENV = {**os.environ, "HOME": str(HOME), "USERPROFILE": str(HOME)}
SINCE = "2026-12-01"
COLUMNS = ("msgs", "out", "in", "cache_w", "cache_r")


def check(label: str, ok: bool, detail: object = "") -> None:
    print(f"  {'ok  ' if ok else 'FAIL'} {label}")
    if not ok:
        failures.append(label)
        print(f"       {str(detail)[:1500]}")


def load_usage() -> Any:
    spec = importlib.util.spec_from_file_location("usage_under_test", USAGE)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def reply(mid: str, out: int, when: str = "2026-12-02T10:00:00Z", model: str = "claude-opus-5-5") -> dict[str, Any]:
    return {
        "parentUuid": None,
        "type": "assistant",
        "timestamp": when,
        "message": {
            "id": mid,
            "model": model,
            "role": "assistant",
            "content": [{"type": "text", "text": "x"}],
            "usage": {
                "input_tokens": 1,
                "output_tokens": out,
                "cache_creation_input_tokens": out * 2,
                "cache_read_input_tokens": out * 10,
            },
        },
    }


def write(path: Path, records: list[dict[str, Any]], agent_type: str | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r, separators=(",", ":")) for r in records) + "\n", encoding="utf-8")
    if agent_type is not None:
        meta = path.with_name(path.name[: -len(".jsonl")] + ".meta.json")
        meta.write_text(json.dumps({"agentType": agent_type, "isBuiltIn": False}), encoding="utf-8")


def build() -> None:
    proj = PROJECTS / "c--repo-u"
    lead = reply("m-lead", 1000)
    blob = {"type": "api-request-blob", "message": reply("m-blob", 5000)["message"]}  # a copy, not a message
    write(proj / "s1.jsonl", [lead, lead | {"timestamp": "2026-12-02T10:00:01Z"}, blob])
    sub = proj / "s1" / "subagents"
    write(sub / "agent-a1.jsonl", [reply("m-i1", 100), reply("m-i1", 100), reply("m-i2", 50)], "implement")
    write(sub / "agent-a2.jsonl", [reply("m-r1", 300)], "review")
    write(sub / "agent-a3.jsonl", [reply("m-r2", 200)], "lost-mary:review")  # a plugin's agent
    write(sub / "agent-a4.jsonl", [reply("m-e1", 40)], "Explore")  # the built-in, capitalised
    write(sub / "agent-a5.jsonl", [reply("m-g1", 30)], "general-purpose")
    write(sub / "agent-a6.jsonl", [reply("m-w1", 20)], "web-fetch")  # a type outside the four: other
    write(sub / "agent-a7.jsonl", [reply("m-n1", 10)])  # no meta file: other, and said so
    write(sub / "agent-a8.jsonl", [reply("m-old", 999, when="2026-11-01T10:00:00Z")], "review")  # before --since
    write(sub / "workflows" / "wf_1" / "agent-a9.jsonl", [reply("m-r3", 7)], "review")  # nested workflow agent
    bad = sub / "agent-b1.jsonl"
    write(bad, [reply("m-b1", 3)])
    bad.with_name("agent-b1.meta.json").write_text("{not json", encoding="utf-8")  # unreadable meta: other


def run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(USAGE), "--root", str(PROJECTS), "--since", SINCE, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=ENV,
    )


def main() -> int:
    build()
    usage = load_usage()

    print("collect(): the by-role split")
    by_role: defaultdict[str, Counter[str]] = defaultdict(Counter)
    totals, files = usage.collect(PROJECTS, SINCE, by_role)
    plain, plain_files = usage.collect(PROJECTS, SINCE)
    check("the split does not change the totals", plain == totals and plain_files == files, (plain, totals))
    sub = Counter[str]()
    for (role, _), t in totals.items():
        if role == "subagent":
            sub.update(t)
    for col in COLUMNS:
        split = sum(by_role[r][col] for r in (*usage.AGENT_ROLES, "other"))
        check(f"role split sums to the subagent total: {col}", split == sub[col], (split, sub[col]))
    check("no role outside the four and other", set(by_role) <= {*usage.AGENT_ROLES, "other"}, sorted(by_role))
    check("one message.id is one message (implement: 2 msgs, 150 out)", by_role["implement"]["out"] == 150, by_role)
    check("implement messages counted once", by_role["implement"]["msgs"] == 2, by_role["implement"])
    check(
        "review gathers the plain, the plugin-prefixed and the workflow agent; not the one before --since",
        by_role["review"]["out"] == 507 and by_role["review"]["msgs"] == 3,
        by_role["review"],
    )
    check("the built-in Explore is explore", by_role["explore"]["out"] == 40, by_role["explore"])
    check("general-purpose is its own role", by_role["general-purpose"]["out"] == 30, by_role["general-purpose"])
    check("an unknown type, no meta and bad meta are other", by_role["other"]["out"] == 33, by_role["other"])
    check("missing or unreadable meta is counted", by_role["other"][usage.NO_META] == 2, by_role["other"])
    check("the api-request-blob copy is not a message", all(t["out"] != 5000 for t in totals.values()), totals)
    check("the lead is not in the split", totals[("lead", "claude-opus-5-5")]["out"] == 1000, totals)

    print("the printed report")
    proc = run()
    check("exit 0", proc.returncode == 0, proc.stderr)
    out = proc.stdout
    bare = run("--no-roles")
    check("--no-roles prints the report as before", "by agent role" not in bare.stdout, bare.stdout)
    check(
        "the default output is that report unchanged, with the section appended",
        out.startswith(bare.stdout.rstrip("\n")) and "subagent tokens by agent role" in out,
        out,
    )
    section = out.split("subagent tokens by agent role", 1)[-1]
    rows = {ln.split()[0]: ln for ln in section.splitlines() if ln and ln.split()[0] in (*usage.AGENT_ROLES, "other")}
    check("one row per role, other included", set(rows) == {*usage.AGENT_ROLES, "other"}, section)
    sub_tokens = sum(sub[c] for c in ("out", "in", "cache_w", "cache_r"))
    review_tokens = sum(by_role["review"][c] for c in ("out", "in", "cache_w", "cache_r"))
    share = f"{review_tokens / sub_tokens:.1%}"
    check(f"review's share of subagent tokens is printed ({share})", share in rows.get("review", ""), rows)
    check("the subagents row is 100% of subagent tokens", "100.0%" in section.split("subagents", 1)[-1], section)
    check("the missing-meta note is printed", "2 of the 'other' messages" in section, section)

    print("the mtime skip: a file last written before --since is not opened")
    start = usage.window_start(SINCE)
    assert start is not None
    old = start - 30 * 86400
    before, before_files = usage.collect(PROJECTS, SINCE)
    stale = PROJECTS / "c--repo-u" / "s-stale.jsonl"
    write(stale, [reply("m-stale", 777, when="2026-11-01T10:00:00Z")])
    os.utime(stale, (old, old))
    opened: list[Path] = []
    real_read_text = Path.read_text

    def spy(self: Path, *args: Any, **kwargs: Any) -> str:
        opened.append(self)
        return real_read_text(self, *args, **kwargs)

    Path.read_text = spy  # type: ignore[method-assign]
    try:
        after, after_files = usage.collect(PROJECTS, SINCE)
    finally:
        Path.read_text = real_read_text  # type: ignore[method-assign]
    check(
        "an old file whose records all predate --since is skipped unread, totals unchanged, counted as scanned",
        stale not in opened and after == before and after_files == before_files + 1 and bool(opened),
        (opened[:3], after_files, before_files),
    )
    # The assumption the skip rests on: a record dated inside the window was written inside it, so its file's
    # mtime is at least that late. A copy that preserved older times (or a clock set back) breaks it - such a
    # file is skipped and its in-window messages are missed. Pinned as it is, so a change to the rule is a choice.
    moved = PROJECTS / "c--repo-u" / "s-preserved.jsonl"
    write(moved, [reply("m-preserved", 555)])
    os.utime(moved, (old, old))
    missed, _ = usage.collect(PROJECTS, SINCE)
    check(
        "a file with in-window records but an mtime before --since is skipped (the documented blind spot)",
        missed == before and all(t["out"] != 555 for t in missed.values()),
        missed,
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
