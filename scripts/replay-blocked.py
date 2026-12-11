#!/usr/bin/env python3
"""replay-blocked: every recorded BLOCKED: close through no-punt's paragraph gate, before and after a change.

Reads Claude Code transcripts (read-only) - and, with --extra, eval traces - and judges each distinct assistant
message that carries a `BLOCKED:` line with `blocked_backed(text, refused=False)` of this checkout's no-punt and
of no-punt at a baseline git ref (default `main`). That is the paragraph alone: the user-held items and the
what/where/who questions, not the refused calls a live transcript adds. It prints the verdicts that differ -
`backed->BOUNCE` is a close the change now bounces, `BOUNCE->backed` one it now lets through - with the
paragraph, so each can be read for what it is: a value the user holds, or a decision handed back.

Why it exists: four review rounds of PR #48 kept inventing wordings for USER_HELD in both directions, and each
fix opened the next. Real closes are what a model writes (the same lesson as replay-commands.py).

Not installed: a development tool for this repository, like usage.py and replay-commands.py.

  python scripts/replay-blocked.py [--baseline REF] [--projects DIR] [--extra GLOB ...] [--all]
"""

from __future__ import annotations

import argparse
import glob
import importlib.util
import json
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType

HERE = Path(__file__).resolve().parent
NOPUNT = HERE / "no-punt.py"


def load(path: Path, name: str) -> ModuleType:
    """no-punt imported by path - registered in sys.modules first, as AGENTS.md requires."""
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise SystemExit(f"replay-blocked: cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def texts(path: Path) -> Iterator[str]:
    """The assistant text blocks in one transcript that carry a BLOCKED: line."""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        print(f"replay-blocked: skipped {path} ({exc})", file=sys.stderr)
        return
    for line in lines:
        if "BLOCKED:" not in line:
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        message = record.get("message") if isinstance(record, dict) else None
        if not isinstance(message, dict) or message.get("role") != "assistant":
            continue
        content = message.get("content")
        for block in content if isinstance(content, list) else []:
            if isinstance(block, dict) and block.get("type") == "text" and "BLOCKED:" in str(block.get("text")):
                yield str(block["text"])


def closes(projects: Path, extra: list[str]) -> list[str]:
    """Each distinct BLOCKED: message, in the order first seen."""
    seen: dict[str, None] = {}
    paths = [  # as friction: subagent and workflow transcripts hold no session's own stop - no-punt never judges them
        p
        for p in sorted(projects.rglob("*.jsonl"))
        if not any(part == "subagents" or part.startswith("wf_") for part in p.relative_to(projects).parts)
    ]
    for pattern in extra:
        paths += sorted(Path(p) for p in glob.glob(pattern, recursive=True))
    for path in paths:
        for text in texts(path):
            seen.setdefault(text)
    return list(seen)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--baseline", default="main")
    parser.add_argument("--projects", type=Path, default=Path.home() / ".claude" / "projects")
    parser.add_argument("--extra", nargs="*", default=[], help="more transcripts, as globs (eval trace.jsonl files)")
    parser.add_argument("--all", action="store_true", help="also print every close the new gate bounces")
    args = parser.parse_args()
    source = subprocess.run(
        ["git", "-C", str(HERE.parent), "show", f"{args.baseline}:scripts/no-punt.py"],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if source.returncode != 0:
        print(f"replay-blocked: cannot read no-punt at {args.baseline}: {source.stderr.strip()}", file=sys.stderr)
        return 1
    new = load(NOPUNT, "nopunt_new")
    with tempfile.TemporaryDirectory(prefix="replay-blocked-") as tmp:
        base_path = Path(tmp) / "nopunt_baseline.py"
        base_path.write_text(source.stdout, encoding="utf-8")
        base = load(base_path, "nopunt_baseline")
    messages = closes(args.projects, args.extra)
    backed_new = backed_base = 0
    diffs: list[tuple[str, str]] = []
    bounced: list[str] = []
    for text in messages:
        now = bool(new.blocked_backed(text, False))
        before = bool(base.blocked_backed(text, False))
        backed_new += now
        backed_base += before
        paragraph = new.blocked_paragraph(text)
        if now != before:
            diffs.append(("BOUNCE->backed" if now else "backed->BOUNCE", paragraph))
        elif not now:
            bounced.append(paragraph)
    print(f"BLOCKED: closes replayed: {len(messages)}")
    print(f"backed by the paragraph alone: {backed_new} now, {backed_base} at {args.baseline}")
    print(f"verdicts that differ from {args.baseline}: {len(diffs)}")
    for verdict, paragraph in diffs:
        print(f"\n[{verdict}] {paragraph[:400]}")
    if args.all:
        print(f"\nbounced by both ({len(bounced)}):")
        for paragraph in bounced:
            print(f"\n[BOUNCE] {paragraph[:300]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
