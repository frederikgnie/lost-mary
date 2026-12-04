"""Where the tokens went: sum transcript usage by model and by role since a date.

Every `assistant` record in a Claude Code transcript carries `message.model` and
`message.usage`. One API response is written as several records (thinking, text,
tool_use blocks) that repeat the same usage, so messages are deduplicated on
`message.id`. Subagent transcripts live under `<session>/subagents/`, which is
how lead and subagent are told apart. Reads transcripts only; writes nothing.

Caveat: subagent totals before 2.1.307 (released 2026-10-21) may UNDERCOUNT. Until
then subagent transcripts recorded placeholder token usage for streamed responses
(2.1.307 release notes). The report counts the subagent messages written by an
older version, so a window that reaches back that far says so.

    python scripts/usage.py --since 2026-09-15
"""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path

Key = tuple[str, str]  # (role, model)
PLACEHOLDER_USAGE_FIXED = (2, 1, 307)  # subagent transcripts carried placeholder usage before this version


def collect(root: Path, since: str) -> tuple[defaultdict[Key, Counter[str]], int]:
    """Return per-(role, model) token counters and the number of files read."""
    totals: defaultdict[Key, Counter[str]] = defaultdict(Counter)
    seen: set[str] = set()
    files = 0
    for path in root.rglob("*.jsonl"):
        role = "subagent" if "subagents" in path.parts else "lead"
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        files += 1
        for line in text.splitlines():
            if '"assistant"' not in line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(rec, dict) or rec.get("type") != "assistant":
                continue
            if str(rec.get("timestamp", ""))[:10] < since:
                continue
            msg = rec.get("message")
            if not isinstance(msg, dict):
                continue
            mid = msg.get("id")
            usage = msg.get("usage")
            if not isinstance(mid, str) or not isinstance(usage, dict) or mid in seen:
                continue
            seen.add(mid)
            t = totals[(role, str(msg.get("model", "?")))]
            t["msgs"] += 1
            t["out"] += int(usage.get("output_tokens") or 0)
            t["in"] += int(usage.get("input_tokens") or 0)
            t["cache_w"] += int(usage.get("cache_creation_input_tokens") or 0)
            t["cache_r"] += int(usage.get("cache_read_input_tokens") or 0)
            if role == "subagent" and older_than(rec.get("version"), PLACEHOLDER_USAGE_FIXED):
                t["pre_fix"] += 1
    return totals, files


def older_than(version: object, fixed: tuple[int, ...]) -> bool:
    """Whether a record's `version` ("2.1.304") predates `fixed`; an absent or unreadable one is not counted."""
    if not isinstance(version, str):
        return False
    try:
        return tuple(int(part) for part in version.split(".")) < fixed
    except ValueError:
        return False


def render(totals: defaultdict[Key, Counter[str]], files: int, since: str) -> str:
    """Format the table plus the share of every column that went to fable."""
    lines = [f"since {since}, {files} transcript files"]
    hdr = f"{'role':9} {'model':26} {'msgs':>6} {'output':>10} {'input':>10} {'cache_w':>12} {'cache_r':>14}"
    lines += ["", hdr, "-" * len(hdr)]
    grand: Counter[str] = Counter()
    for (role, model), t in sorted(totals.items(), key=lambda kv: -kv[1]["out"]):
        lines.append(
            f"{role:9} {model:26} {t['msgs']:>6} {t['out']:>10,} {t['in']:>10,} {t['cache_w']:>12,} {t['cache_r']:>14,}"
        )
        grand.update(t)
    lines += ["-" * len(hdr)]
    lines.append(
        f"{'all':9} {'':26} {grand['msgs']:>6} {grand['out']:>10,} {grand['in']:>10,} "
        f"{grand['cache_w']:>12,} {grand['cache_r']:>14,}"
    )
    lines += ["", "fable share of each column"]
    for col in ("msgs", "out", "cache_w", "cache_r"):
        tot = grand[col] or 1
        lead = sum(t[col] for (r, m), t in totals.items() if r == "lead" and "fable" in m)
        sub = sum(t[col] for (r, m), t in totals.items() if r == "subagent" and "fable" in m)
        lines.append(
            f"  {col:8} lead {lead / tot:6.1%}   subagents {sub / tot:6.1%}   fable total {(lead + sub) / tot:6.1%}"
        )
    pre_fix = sum(t["pre_fix"] for (role, _), t in totals.items() if role == "subagent")
    if pre_fix:
        lines += [
            "",
            f"caveat: {pre_fix} subagent message(s) were written before Claude Code 2.1.307 (2026-10-21), whose "
            "subagent transcripts could record placeholder token usage - subagent totals may undercount.",
        ]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--since", default="1970-01-01", help="YYYY-MM-DD; messages before it are ignored")
    parser.add_argument(
        "--root",
        type=Path,
        default=Path.home() / ".claude" / "projects",
        help="transcript root (default: ~/.claude/projects)",
    )
    args = parser.parse_args()
    totals, files = collect(args.root, args.since)
    print(render(totals, files, args.since))


if __name__ == "__main__":
    main()
