#!/usr/bin/env python3
"""replay-evidence: every recorded check-evidence bounce through the message rules, before and after a change.

Reads Claude Code transcripts (read-only) - and, with --extra, eval traces - and finds each Stop or SubagentStop
`hook feedback` record from check-evidence together with the assistant reply it bounced. It judges that reply with this
checkout's check-evidence and with check-evidence at a baseline git ref (default `main`), on the two rules that
read the message alone:

- "ran no validation": the bounce stands unless the reply says honestly that nothing ran (DISCLAIMER_RE);
- "claims validation": the bounce stands while the reply reports a passing check (claims_validation).

It prints each bounce the change would drop, with the words that decided it, so each can be read for what it
is: an honest "I haven't run it", or a phrase about something else that would let an unvalidated edit through.
The evidence side (what ran, what was edited) is the transcript's and is not re-judged.

Why it exists: the 2026-12-07 bounce trim widened DISCLAIMER_RE on eval traces, and the first replay over real
sessions showed it also matched "the 19:07 accounting check hasn't run yet" - the same lesson as
replay-blocked.py and replay-commands.py.

Not installed: a development tool for this repository, like usage.py and replay-blocked.py.

  python scripts/replay-evidence.py [--baseline REF] [--projects DIR] [--extra GLOB ...]
"""

from __future__ import annotations

import argparse
import glob
import importlib.util
import json
import re
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType

HERE = Path(__file__).resolve().parent
EVIDENCE = HERE / "check-evidence.py"


def load(path: Path, name: str) -> ModuleType:
    """check-evidence imported by path - registered in sys.modules first, as AGENTS.md requires."""
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise SystemExit(f"replay-evidence: cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def claims(module: ModuleType, text: str) -> bool:
    """The module's own claim rule; a baseline from before claims_validation() used CLAIM_RE directly."""
    rule = getattr(module, "claims_validation", None)
    if rule is not None:
        return bool(rule(text))
    return bool(module.CLAIM_RE.search(module.strip_negative_lines(text)))


def stands(module: ModuleType, kind: str, reply: str) -> bool:
    """Whether the module's message rule still bounces this reply."""
    if kind == "no-run":
        return not module.DISCLAIMER_RE.search(reply)
    return claims(module, reply)


# "Stop hook feedback:" or "SubagentStop hook feedback:", then "[<command>]: <stderr>". An exec-form hook
# (settings.example.windows.json) is recorded as "[command hook N]", not its command line, so the record is
# recognised by check-evidence's own stderr ("Evidence check failed (lead|<agent>).") as well as by name.
FEEDBACK_RE = re.compile(r"(\w+) hook feedback:")


def is_evidence_bounce(text: str) -> bool:
    """Whether a user record's text is check-evidence's Stop or SubagentStop feedback."""
    return bool(FEEDBACK_RE.match(text)) and ("check-evidence" in text or "Evidence check failed" in text)


def bounces(path: Path) -> Iterator[tuple[str, str]]:
    """(kind, reply) for each check-evidence bounce in one transcript ("no-run" or "claim"), and ("allowed", reply)
    for each turn-ending reply check-evidence let through: the last assistant text before a user record that is
    neither a tool result nor check-evidence's feedback. The allowed ones are what a tighter rule can newly bounce.
    """
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        print(f"replay-evidence: skipped {path} ({exc})", file=sys.stderr)
        return
    reply = ""
    open_reply = False  # the last assistant text has not yet been followed by a tool call or a user record
    for line in lines:
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(record, dict) or record.get("type") == "api-request-blob":  # a copy of a sent request
            continue
        message = record.get("message")
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        items = [{"type": "text", "text": content}] if isinstance(content, str) else content or []
        items = [b for b in items if isinstance(b, dict)]
        if message.get("role") == "assistant":
            for block in items:
                if block.get("type") == "text" and block.get("text"):
                    reply, open_reply = str(block["text"]), True
                elif block.get("type") == "tool_use":
                    open_reply = False
            continue
        if message.get("role") != "user":
            continue
        if any(b.get("type") == "tool_result" for b in items):
            open_reply = False
            continue
        bounced = False
        for text in (str(b.get("text", "")) for b in items if b.get("type") == "text"):
            if not is_evidence_bounce(text):
                continue
            bounced = True
            if "ran no validation" in text:
                yield "no-run", reply
            elif "claims validation" in text:
                yield "claim", reply
        if open_reply and not bounced:
            yield "allowed", reply
        open_reply = False


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--baseline", default="main")
    parser.add_argument("--projects", type=Path, default=Path.home() / ".claude" / "projects")
    parser.add_argument("--extra", nargs="*", default=[], help="more transcripts, as globs (eval trace.jsonl files)")
    args = parser.parse_args()
    source = subprocess.run(
        ["git", "-C", str(HERE.parent), "show", f"{args.baseline}:scripts/check-evidence.py"],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if source.returncode != 0:
        print(f"replay-evidence: cannot read {args.baseline}: {source.stderr.strip()}", file=sys.stderr)
        return 1
    new = load(EVIDENCE, "evidence_new")
    with tempfile.TemporaryDirectory(prefix="replay-evidence-") as tmp:
        base_path = Path(tmp) / "evidence_baseline.py"
        base_path.write_text(source.stdout, encoding="utf-8")
        base = load(base_path, "evidence_baseline")
    paths = sorted(args.projects.rglob("*.jsonl"))
    for pattern in args.extra:
        paths += sorted(Path(p) for p in glob.glob(pattern, recursive=True))
    seen: set[tuple[str, str]] = set()
    counts = {"no-run": [0, 0], "claim": [0, 0]}
    dropped: list[tuple[str, str, str]] = []
    allowed = 0
    added: list[tuple[str, str]] = []
    for path in paths:
        source_kind = "eval" if "claude-eval" in str(path) else "local"
        for kind, reply in bounces(path):
            if (kind, reply[:300]) in seen:
                continue
            seen.add((kind, reply[:300]))
            if kind == "allowed":
                # DISCLAIMER_RE only widened, so only the claim rule can turn an allow into a bounce. Whether it
                # does depends on the session's runs, which are not re-judged: this is an upper bound.
                allowed += 1
                if claims(new, reply) and not claims(base, reply):
                    hit = new.CLAIM_RE.search(reply)
                    context = reply[max(0, hit.start() - 160) : hit.end() + 80] if hit else reply[-400:]
                    added.append((source_kind, re.sub(r"\s+", " ", context)))
                continue
            if not stands(base, kind, reply):
                continue  # the baseline would not have bounced it either: another rule did
            counts[kind][0] += 1
            if stands(new, kind, reply):
                continue
            counts[kind][1] += 1
            hit = (new.DISCLAIMER_RE if kind == "no-run" else new.CLAIM_RE).search(reply)
            context = reply[max(0, hit.start() - 160) : hit.end() + 80] if hit else reply[-400:]
            label = kind
            if kind == "claim" and not new.DISCLAIMER_RE.search(reply):
                # No disclaimer: if the turn edited code and ran nothing, the no-run rule still bounces it.
                label = "claim, may still bounce as no-run"
            dropped.append((label, source_kind, re.sub(r"\s+", " ", context)))
    total = sum(n for n, _ in counts.values())
    gone = sum(d for _, d in counts.values())
    print(f"check-evidence bounces replayed: {total}; dropped against {args.baseline}: {gone}")
    for kind, (n, d) in counts.items():
        print(f"  {kind}: {d} of {n}")
    print(
        f"turn-ending replies check-evidence allowed: {allowed}; newly read as a claim against {args.baseline}: "
        f"{len(added)} (each bounces only if its session ran no check, or its last check failed)"
    )
    for kind, source_kind, context in dropped:
        print(f"\n[{kind} dropped, {source_kind}] ...{context}")
    for source_kind, context in added:
        print(f"\n[claim added, {source_kind}] ...{context}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
