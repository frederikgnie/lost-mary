#!/usr/bin/env python3
"""replay-verdicts: every recorded subagent report with a VERDICT line, judged before and after a change.

Reads subagent transcripts under ~/.claude/projects (read-only). Each assistant message whose text (or
SubagentHandback message) carries a `VERDICT:` line is judged by `decide_verdict` from this checkout and from
check-evidence at a baseline git ref (default `main`), with the evidence of the records before it and the
agent's brief (its first user record). Prints the counts by level and every verdict the change newly bounces
or newly lets through, with the reason, so a new rule is judged by what agents actually write.

Not installed: a development tool for this repository, like replay-evidence.py.

  python scripts/replay-verdicts.py [--baseline REF] [--projects DIR] [--since YYYY-MM-DD] [--show N]
"""

from __future__ import annotations

import argparse
import importlib.util
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path
from types import ModuleType
from typing import Any

HERE = Path(__file__).resolve().parent
EVIDENCE = HERE / "check-evidence.py"


def _message_id(record: dict[str, Any]) -> object:
    message = record.get("message")
    return message.get("id") if isinstance(message, dict) else None


def load(path: Path, name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise SystemExit(f"replay-verdicts: cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses looks the module up here (AGENTS.md)
    spec.loader.exec_module(module)
    return module


def baseline_module(ref: str, tmp: Path) -> ModuleType:
    source = subprocess.run(
        ["git", "-C", str(HERE.parent), "show", f"{ref}:scripts/check-evidence.py"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    ).stdout
    path = tmp / "check_evidence_baseline.py"
    path.write_text(source, encoding="utf-8")
    return load(path, "check_evidence_baseline")


def message_text(records: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for record in records:
        message = record.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        for item in content if isinstance(content, list) else []:
            if not isinstance(item, dict):
                continue
            if item.get("type") == "text" and isinstance(item.get("text"), str):
                parts.append(item["text"])
            elif item.get("type") == "tool_use" and isinstance(item.get("input"), dict):
                handed = item["input"].get("message")
                if item.get("name") == "SubagentHandback" and isinstance(handed, str):
                    parts.append(handed)
    return "\n".join(parts)


def reports(ce: ModuleType, path: Path) -> list[tuple[int, str]]:
    """(index of the message's first record, its text) for every assistant message carrying a VERDICT word."""
    records = list(ce.iter_records(path))
    found: list[tuple[int, str]] = []
    i = 0
    while i < len(records):
        record = records[i]
        message = record.get("message")
        if record.get("type") != "assistant" or not isinstance(message, dict):
            i += 1
            continue
        mid = message.get("id")
        j = i + 1
        while j < len(records) and mid and _message_id(records[j]) == mid:
            j += 1
        text = message_text(records[i:j])
        if "VERDICT" in text.upper():
            found.append((i, text))
        i = j
    return found


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--baseline", default="main")
    parser.add_argument("--projects", type=Path, default=Path.home() / ".claude" / "projects")
    parser.add_argument("--since", default=None, help="only transcripts modified on or after this date")
    parser.add_argument("--show", type=int, default=40, help="changed verdicts to print in full")
    args = parser.parse_args()
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="backslashreplace")
    current = load(EVIDENCE, "check_evidence_current")
    with tempfile.TemporaryDirectory() as tmp:
        base = baseline_module(args.baseline, Path(tmp))
        since = None
        if args.since:
            from datetime import datetime

            since = datetime.fromisoformat(args.since).timestamp()
        files = [
            p for p in args.projects.glob("*/*/subagents/agent-*.jsonl") if since is None or p.stat().st_mtime >= since
        ]
        levels: Counter[str] = Counter()
        judged = base_blocks = cur_blocks = 0
        changed: list[tuple[str, Path, str, str]] = []
        for path in files:
            try:
                if b"VERDICT" not in path.read_bytes().upper():
                    continue
                found = reports(current, path)
            except OSError:
                continue
            if not found:
                continue
            records = list(current.iter_records(path))
            brief = current.brief_text(path)
            briefed = bool(brief) and all(f.search(brief) for f in current.CONTRACT_FIELDS)
            for index, text in found:
                hit = list(current.VERDICT_LINE.finditer(text))
                if not hit:
                    continue
                judged += 1
                levels[current.verdict_level(hit[-1].group(1))] += 1
                evidence_new = current.evidence_from(records[:index])
                evidence_old = base.evidence_from(records[:index])
                new = current.decide_verdict(text, evidence_new, "implement", briefed, brief)
                old = base.decide_verdict(text, evidence_old, "implement", briefed, brief)
                base_blocks += old is not None
                cur_blocks += new is not None
                if (old is None) != (new is None):
                    kind = "NEW BOUNCE" if new is not None else "NOW ALLOWED"
                    changed.append((kind, path, hit[-1].group(0).strip(), (new or old or "").splitlines()[0]))
    print(f"subagent transcripts with a VERDICT word: scanned {len(files)} files")
    print(f"reports with a VERDICT line judged: {judged}")
    print("levels as this checkout reads them: " + ", ".join(f"{k} {v}" for k, v in levels.most_common()))
    print(f"bounced by {args.baseline}: {base_blocks}; by this checkout: {cur_blocks}")
    counts = Counter(kind for kind, *_ in changed)
    print(f"changed: {counts.get('NEW BOUNCE', 0)} new bounce(s), {counts.get('NOW ALLOWED', 0)} newly allowed")
    for kind, path, line, reason in changed[: args.show]:
        print(f"\n{kind}  {path.parent.parent.parent.name}/{path.name}\n  {line}\n  -> {reason[:300]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
