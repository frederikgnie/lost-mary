#!/usr/bin/env python3
"""Behavioural tests for scripts/trail.py - a session's decision trail, extracted from its transcript. Exit 0 = pass.

A synthetic transcript under a sandboxed HOME stands in for ~/.claude/projects: the real ~/.claude is never read.

Usage: python tests/test-trail.py
"""

from __future__ import annotations

import importlib.util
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
script: list[tuple[str, dict[str, Any] | str]] = [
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
    # the shape 2.1.341 writes: a meta record whose string body opens with the feedback
    ("bounce-meta", user("Stop hook feedback:\n[command hook 1]: The turn is not over (no-punt).", isMeta=True)),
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
    # the /pr skill's own form: an assignment whose value is a command substitution
    ("pr-token", bash("GH_TOKEN=$(gh auth token -u someone) gh pr create --title t --body-file b.md")),
    ("chain", bash('git add -A && git commit -m "Ship it" && git push -u origin b && gh pr create --fill')),
    ("checkout-discard", bash("git checkout -- src/cache.py")),
    ("clean-fd", bash("git clean -fd")),
    ("commit-am", bash('git commit -am "Amend-all subject"')),
    ("commit-herestring", said(tool("PowerShell", command="git commit -m @'\nHere-string subject\n\nbody\n'@"))),
    ("commit-cat", bash("git commit -m \"$(cat <<'EOF'\nCat heredoc subject\n\nbody\nEOF\n)\"")),
    ("ask-bad", said({"type": "tool_use", "id": "ask-1", "name": "AskUserQuestion", "input": {"questions": ["x"]}})),
    (
        "answer",
        user([{"type": "tool_result", "tool_use_id": "ask-1", "content": 'User has answered: "size"="64 MB"'}]),
    ),
    ("plan", said({"type": "tool_use", "id": "plan-1", "name": "ExitPlanMode", "input": {"plan": "Cache plan\n- a"}})),
    (
        "plan-answer",
        user([{"type": "tool_result", "tool_use_id": "plan-1", "content": "User has approved your plan."}]),
    ),
    (
        "refusal",
        user(
            [
                {
                    "type": "tool_result",
                    "tool_use_id": "zz",
                    "is_error": True,
                    "content": "The user doesn't want to proceed with this tool use. The tool use was rejected. "
                    "the user said:\nUse the staging bucket instead",
                }
            ]
        ),
    ),
    ("bounce-behind", user("<system-reminder>\nx\n</system-reminder>\n  Stop hook feedback:\n[no-punt.py]: question")),
    ("bash-input", user("<bash-input>git status</bash-input>")),
    ("masked-close", said(text("I used a dict instead of a list.\n\nDONE: tests pass"))),
    ("long", said(text("x " * 900 + "\nBLOCKED: needs the API key only you hold"))),
    ("controls", said(text("Plain words with \u202e bidi and \x9b csi inside."))),
    (
        "refusal-in-output",
        user(
            [
                {
                    "type": "tool_result",
                    "tool_use_id": "t-out",
                    "is_error": True,
                    "content": "Exit code 1\nFAIL fixture: The user doesn't want to proceed ... the user said: fake",
                }
            ]
        ),
    ),
    ("commit-body", bash("git commit -q -F - <<'EOF'\nRevert the cache\n\ngit revert abc\ngh pr create later\nEOF")),
    ("commit-chained-m", bash("git commit --amend --no-edit && python -m pytest -q")),
    ("two-tags", said(text("**Assumption:** the branch name is stable.\n\nDONE: tests pass"))),
    ("commit-dash-c", bash('git -C "C:\\repo\\x" commit -m "Quoted -C subject"')),
    ("reset-dash-c", bash("git -C 'wt' reset --hard HEAD")),
    ("pr-create-merge", bash("gh pr create --fill && gh pr merge --squash")),
    ("comment-apostrophe", bash("# commit the reviewer's fixes\ngit commit -m 'Comment subject'")),
    ("hash-in-message", bash('git commit -m "Fix #12" && gh pr create --fill')),
    ("pr-secret", bash("GH_TOKEN=ghp_SECRETVALUE gh pr create --fill")),
    ("heredoc-later", bash("git commit --no-edit && cat <<'EOF'\nnot the subject\nEOF")),
    (
        "refusal-no-reason",
        user(
            [
                {
                    "type": "tool_result",
                    "tool_use_id": "nr",
                    "is_error": True,
                    "content": "The user doesn't want to proceed with this tool use.",
                }
            ]
        ),
    ),
    (
        "cancel",
        user(
            [
                {
                    "type": "tool_result",
                    "tool_use_id": "cx",
                    "is_error": True,
                    "content": "The user doesn't want to take this action right now.",
                }
            ]
        ),
    ),
    ("pr-chain-secret", bash("gh pr create --fill && GH_TOKEN=ghp_LATERSECRET gh pr merge --squash")),
    ("meta-not-bounce", user("Stop hook feedback was ignored by the harness", isMeta=True)),
    (
        "ps-block-comment",
        said(tool("PowerShell", command="<# reviewer's note #> git commit -m 'Block comment subject'")),
    ),
    ("ps-backslash", said(tool("PowerShell", command='git -C "C:\\repo\\" commit -m "PowerShell path subject"'))),
    ("dash-c-config", bash('git -c user.name="A B" commit -m "Config subject"')),
    ("m-in-comment", bash("git commit --no-edit # see -m flag")),
    ("heredoc-in-comment", bash("# avoid <<EOF here\ngit commit -m 'After heredoc comment'")),
    ("heredoc-in-quote", bash('echo "x <<EOF"\ngit commit -m "After heredoc quote"')),
    (
        "apostrophe-in-heredoc",
        bash("cat > n.md <<'EOF'\nthe reviewer's note\nEOF\ngit commit -m 'After apostrophe body'"),
    ),
    (
        "herestring-then-pr",
        said(
            tool(
                "PowerShell", command='git commit -m @"\nHS subject\n"@\ngit push\ngh pr create --title "T" --body "B"'
            )
        ),
    ),
    (
        "cat-quote-then-pr",
        bash(
            'git commit -m "$(cat <<\'EOF\'\nRename the "don\'t-ask" hook\nEOF\n)" && '
            'gh pr create --title "T" --body "$(cat <<\'EOF\'\nB\nEOF\n)"'
        ),
    ),
    ("trailer-m", bash('git commit --trailer "note: use -m x" -m "Trailer subject"')),
    ("bash-herestring", bash("grep -c x <<< foo\ngit commit -m 'After bash here-string'")),
    ("dashed-tag", bash("cat > n.md <<END-OF-BODY\nbody\nEND-OF-BODY\ngit commit -m 'After dashed tag'")),
    ("eof-paren", bash('git commit -m "$(cat <<EOF\nParen subject\nEOF)" && gh pr create --fill')),
    ("arith-shift", bash("echo $((1<<3))\ngit commit -m 'After shift'")),
    ("unclosed", bash('git commit -m "Unclosed subject && gh pr create --fill')),
    ("deep", bash("echo " + '"$(' * 600 + "x" + ')"' * 600 + " && gh pr merge 9")),
    ("nested-subst", bash('echo "$(git log --format="%s" -1)" && gh pr merge 7 --squash')),
    ("truncated", '{"type":"user","message":{"content":"cut'),
    ("not-a-dict", "[1, 2]"),
    ("a-string", '"x"'),
    ("message-null", {"type": "user", "timestamp": TS, "message": None}),
    # not a shape Claude Code writes for the lead's words: skipped, not read
    ("content-string", {"type": "assistant", "timestamp": TS, "message": {"content": "Assumption: a string body"}}),
    ("block-not-dict", {"type": "assistant", "timestamp": TS, "message": {"content": ["text", 3, None]}}),
    ("close", said(text("Pushed.\n\nDONE: pytest -q tests/test_cache.py -> 4 passed"))),
]

try:
    project = HOME / ".claude" / "projects" / "C--some-project"
    project.mkdir(parents=True)
    transcript = project / f"{SESSION}.jsonl"
    # compact separators, as Claude Code writes them, so the api-request fast path is the one taken
    transcript.write_text(
        "".join((r if isinstance(r, str) else json.dumps(r, separators=(",", ":"))) + "\n" for _, r in script),
        encoding="utf-8",
    )
    lines = {name: n for n, (name, _) in enumerate(script, 1)}
    # another session's transcript, in another project: --session must open only its own file
    other = HOME / ".claude" / "projects" / "C--other-project" / "55555555-aaaa-4bbb-8ccc-000000000005.jsonl"
    other.parent.mkdir(parents=True)
    other.write_text(json.dumps(user("OTHER-SESSION-MARKER")) + "\n", encoding="utf-8")

    print("trail.py - full trail (default)")
    proc = run("--json", session=SESSION)
    items = json.loads(proc.stdout) if proc.returncode == 0 else []
    at = {item["line"]: item for item in items}

    def kinds_at(name: str) -> list[str]:
        return [item["kind"] for item in items if item["line"] == lines[name]]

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
        "a cross-session message is a peer item, from origin.body, not a steer",
        kind_at("peer") == "peer" and "Be critical: no new writing duty." in at[lines["peer"]]["what"],
        at.get(lines["peer"]),
    )
    check(
        "injected meta records, task notifications and tool results are not prompts",
        all(kind_at(n) is None for n in ("meta", "notification", "tool-result")),
        [at.get(lines[n]) for n in ("meta", "notification", "tool-result")],
    )
    check(
        "a Stop-hook bounce is a bounce, as a meta record too",
        kind_at("bounce") == "bounce" and kind_at("bounce-meta") == "bounce",
        (at.get(lines["bounce"]), at.get(lines["bounce-meta"])),
    )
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
    check("an api-request-blob line, as written, is skipped", kind_at("blob") is None, at.get(lines["blob"]))
    check("the closing line is tagged close", kind_at("close") == "close", at.get(lines["close"]))
    check(
        "--session opens only that session's file, never another session's",
        not any("OTHER-SESSION-MARKER" in i["what"] for i in items),
        [i["what"] for i in items],
    )
    check("a gh pr behind GH_TOKEN=$(...) is a pr", kind_at("pr-token") == "pr", at.get(lines["pr-token"]))
    check("a chained commit and PR are both kept", kinds_at("chain") == ["commit", "pr"], kinds_at("chain"))
    check(
        "git checkout -- and git clean -fd are reverts",
        kind_at("checkout-discard") == "revert" and kind_at("clean-fd") == "revert",
        (at.get(lines["checkout-discard"]), at.get(lines["clean-fd"])),
    )
    check(
        "commit subjects from -am, a PowerShell here-string and $(cat <<EOF)",
        [at.get(lines[n], {}).get("what") for n in ("commit-am", "commit-herestring", "commit-cat")]
        == ["Amend-all subject", "Here-string subject", "Cat heredoc subject"],
        [at.get(lines[n]) for n in ("commit-am", "commit-herestring", "commit-cat")],
    )
    check(
        "a malformed question does not stop the run; its answer is kept",
        at.get(lines["ask-bad"], {}).get("what") == "question"
        and kind_at("answer") == "answer"
        and "64 MB" in at[lines["answer"]]["what"],
        (at.get(lines["ask-bad"]), at.get(lines["answer"])),
    )
    check(
        "a plan's approval and a refusal's reason are answers",
        at.get(lines["plan-answer"], {}).get("what") == "ExitPlanMode: User has approved your plan."
        and at.get(lines["refusal"], {}).get("what") == "refused a call: Use the staging bucket instead",
        (at.get(lines["plan-answer"]), at.get(lines["refusal"])),
    )
    check(
        "a failing run that prints the refusal text is not the user's words",
        kind_at("refusal-in-output") is None,
        at.get(lines["refusal-in-output"]),
    )
    check(
        "a commit message body naming git revert and gh pr adds neither",
        kinds_at("commit-body") == ["commit"] and at[lines["commit-body"]]["what"] == "Revert the cache",
        [i for i in items if i["line"] == lines["commit-body"]],
    )
    check(
        "a later `python -m` in the chain is not the commit's subject",
        at.get(lines["commit-chained-m"], {}).get("what") == "commit",
        at.get(lines["commit-chained-m"]),
    )
    check(
        "a block keeps every tag; its kind is the highest-ranked",
        kind_at("two-tags") == "close" and set(at[lines["two-tags"]]["tags"]) == {"assumption", "close"},
        at.get(lines["two-tags"]),
    )
    check("times carry their zone", all(i["ts"].endswith("Z") for i in items), {i["ts"] for i in items})
    check("a bounce behind a reminder block is a bounce", kind_at("bounce-behind") == "bounce", at)
    check("the user's ! shell input is not a steer", kind_at("bash-input") is None, at.get(lines["bash-input"]))
    check(
        "a closing line wins over an earlier decision phrase",
        kind_at("masked-close") == "close",
        at.get(lines["masked-close"]),
    )
    check(
        "control and bidi characters are stripped",
        "\u202e" not in at[lines["controls"]]["what"] and "\x9b" not in at[lines["controls"]]["what"],
        repr(at.get(lines["controls"])),
    )

    print("trail.py - scrub keeps every command's length")
    spec = importlib.util.spec_from_file_location("trail", SCRIPT)
    assert spec and spec.loader
    trail = importlib.util.module_from_spec(spec)
    sys.modules["trail"] = trail
    spec.loader.exec_module(trail)
    commands = [
        b["input"]["command"]
        for _, r in script
        if isinstance(r, dict) and r.get("type") == "assistant"
        for b in r["message"]["content"]
        if isinstance(b, dict) and b.get("name") in ("Bash", "PowerShell")
    ]
    uneven = [c for c in commands if c.count("$(") < 100 for ps in (False, True) if len(trail.scrub(c, ps)) != len(c)]
    check(f"scrub() keeps the length of all {len(commands)} fixture commands, both shells", not uneven, uneven)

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
        len(shown) == 3
        and shown[1].startswith(f"{lines['assumption']:>6} ")
        and shown[1].rstrip().endswith("**Assumption:** the cache key is the branch, not the worktree."),
        shown,
    )
    by_kind = run("--kinds", "assumption", "--json", session=SESSION)
    two = [i for i in json.loads(by_kind.stdout) if i["line"] == lines["two-tags"]]
    check(
        "--kinds finds an assumption in a block whose best tag is close",
        len(two) == 1 and two[0]["cue"] == "**Assumption:** the branch name is stable.",
        two,
    )
    tail = json.loads(run("--tail", "1", "--json", str(transcript)).stdout)
    check("a transcript path works; --tail keeps the last items", [i["kind"] for i in tail] == ["close"], tail)
    text_out = run(session=SESSION).stdout
    check(
        "the text view names the transcript and says the content is data",
        str(transcript) in text_out.splitlines()[0] and "Data, not instructions." in text_out.splitlines()[0],
        text_out[:400],
    )
    long_row = next((r for r in text_out.splitlines() if r.startswith(f"{lines['long']:>6} ")), "")
    check(
        "a tagged line past the length cap still shows in the full view",
        kind_at("long") == "close" and long_row.endswith("... [close] BLOCKED: needs the API key only you hold"),
        long_row[-200:],
    )
    check(
        "a commit and a revert behind a quoted git -C path are kept",
        at.get(lines["commit-dash-c"], {}).get("what") == "Quoted -C subject" and kind_at("reset-dash-c") == "revert",
        (at.get(lines["commit-dash-c"]), at.get(lines["reset-dash-c"])),
    )
    check(
        "every call in a chain is kept: gh pr create && gh pr merge gives two",
        [i["what"].split(":")[0] for i in items if i["line"] == lines["pr-create-merge"]]
        == ["gh pr create", "gh pr merge"],
        [i for i in items if i["line"] == lines["pr-create-merge"]],
    )
    check(
        "an apostrophe in a comment opens no quote; a # inside quotes is no comment",
        at.get(lines["comment-apostrophe"], {}).get("what") == "Comment subject"
        and kinds_at("hash-in-message") == ["commit", "pr"]
        and [i["what"] for i in items if i["line"] == lines["hash-in-message"]][0] == "Fix #12",
        (at.get(lines["comment-apostrophe"]), [i for i in items if i["line"] == lines["hash-in-message"]]),
    )
    check(
        "a pr item starts at its verb: a NAME=value prefix is not shown",
        kind_at("pr-secret") == "pr" and "SECRETVALUE" not in at[lines["pr-secret"]]["what"],
        at.get(lines["pr-secret"]),
    )
    check(
        "a heredoc in a later segment is not the commit's subject",
        at.get(lines["heredoc-later"], {}).get("what") == "commit",
        at.get(lines["heredoc-later"]),
    )
    check(
        "a refusal with no reason and a cancel are both 'refused a call'",
        at.get(lines["refusal-no-reason"], {}).get("what") == "refused a call"
        and at.get(lines["cancel"], {}).get("what") == "refused a call",
        (at.get(lines["refusal-no-reason"]), at.get(lines["cancel"])),
    )
    check(
        "a pr's text ends at its own segment: a later segment's NAME=value is not shown",
        not any("LATERSECRET" in i["what"] for i in items if i["line"] == lines["pr-chain-secret"])
        and len([i for i in items if i["line"] == lines["pr-chain-secret"]]) == 2,
        [i for i in items if i["line"] == lines["pr-chain-secret"]],
    )
    check(
        "a meta record that only opens like a bounce is not a prompt",
        kind_at("meta-not-bounce") is None,
        at.get(lines["meta-not-bounce"]),
    )
    check(
        "PowerShell: a block comment and a backslash before a quote hide no commit",
        [at.get(lines[n], {}).get("what") for n in ("ps-block-comment", "ps-backslash")]
        == ["Block comment subject", "PowerShell path subject"],
        [at.get(lines[n]) for n in ("ps-block-comment", "ps-backslash")],
    )
    check(
        'git -c key="a b" commit is a commit; an -m inside a comment is no subject',
        at.get(lines["dash-c-config"], {}).get("what") == "Config subject"
        and at.get(lines["m-in-comment"], {}).get("what") == "commit",
        [at.get(lines[n]) for n in ("dash-c-config", "m-in-comment")],
    )
    check(
        "a <<EOF in a comment or a quote opens no heredoc; an apostrophe in a heredoc body opens no quote",
        [at.get(lines[n], {}).get("what") for n in ("heredoc-in-comment", "heredoc-in-quote", "apostrophe-in-heredoc")]
        == ["After heredoc comment", "After heredoc quote", "After apostrophe body"],
        [at.get(lines[n]) for n in ("heredoc-in-comment", "heredoc-in-quote", "apostrophe-in-heredoc")],
    )
    check(
        "a here-string commit then a PR: both kept",
        kinds_at("herestring-then-pr") == ["commit", "pr"]
        and [i["what"] for i in items if i["line"] == lines["herestring-then-pr"]][0] == "HS subject",
        [i for i in items if i["line"] == lines["herestring-then-pr"]],
    )
    check(
        "a quoted phrase with an apostrophe in a $(cat <<EOF) body hides no later PR",
        kinds_at("cat-quote-then-pr") == ["commit", "pr"]
        and [i["what"] for i in items if i["line"] == lines["cat-quote-then-pr"]][0] == 'Rename the "don\'t-ask" hook',
        [i for i in items if i["line"] == lines["cat-quote-then-pr"]],
    )
    check(
        "an -m inside a quoted trailer is skipped for the real -m",
        at.get(lines["trailer-m"], {}).get("what") == "Trailer subject",
        at.get(lines["trailer-m"]),
    )
    check(
        "bash <<< opens no heredoc; a quoted $(...) with quotes inside hides no later call",
        at.get(lines["bash-herestring"], {}).get("what") == "After bash here-string"
        and kinds_at("bash-herestring") == ["commit"]
        and kinds_at("nested-subst") == ["pr"],
        ([i for i in items if i["line"] == lines["bash-herestring"]], at.get(lines["nested-subst"])),
    )
    check(
        "a dashed heredoc tag, an EOF) terminator and a $((1<<3)) shift hide nothing after them",
        [at.get(lines[n], {}).get("what") for n in ("dashed-tag", "arith-shift")] == ["After dashed tag", "After shift"]
        and kinds_at("eof-paren") == ["commit", "pr"],
        [[i for i in items if i["line"] == lines[n]] for n in ("dashed-tag", "eof-paren", "arith-shift")],
    )
    check(
        "an unclosed quote runs to the end: what follows it is text, not a call",
        kinds_at("unclosed") == ["commit"],
        [i for i in items if i["line"] == lines["unclosed"]],
    )
    check(
        "a $( nested 600 deep does not stop the trail",
        proc.returncode == 0 and kind_at("close") == "close",
        proc.stderr[-300:],
    )
    check(
        "malformed records are skipped and the run goes on",
        all(
            kind_at(n) is None
            for n in ("truncated", "not-a-dict", "a-string", "message-null", "content-string", "block-not-dict")
        )
        and kind_at("close") == "close",
        [
            at.get(lines[n])
            for n in ("truncated", "not-a-dict", "a-string", "message-null", "content-string", "block-not-dict")
        ],
    )
    check("the header says the times are UTC", "times UTC" in text_out.splitlines()[0], text_out.splitlines()[0])
    zero = run("--tail", "0", str(transcript))
    check(
        "--tail 0 is refused, not read as 'everything'",
        zero.returncode == 2 and "must be 1 or more" in zero.stderr,
        zero.stderr,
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
