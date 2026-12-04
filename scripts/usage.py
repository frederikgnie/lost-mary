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

A closing section splits the subagent rows by agent role - explore, implement,
review, general-purpose, other - read from the `agentType` in the `.meta.json`
Claude Code writes beside each subagent transcript, with each role's share of
subagent and of all tokens: how much goes to verification. Everything above it
is printed as before; `--no-roles` leaves the section out.

    python scripts/usage.py --since 2026-09-15
"""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path

Key = tuple[str, str]  # (role, model)
PLACEHOLDER_USAGE_FIXED = (2, 1, 307)  # subagent transcripts carried placeholder usage before this version
AGENT_ROLES = ("explore", "implement", "review", "general-purpose")  # anything else is "other"
NO_META = "no-meta"  # Counter key in the by-role totals: messages from a subagent without an agentType


def agent_role(path: Path) -> str:
    """The subagent's role from the `<agent>.meta.json` Claude Code writes beside its transcript.

    `agentType` is lower-cased and stripped of a plugin prefix (`lost-mary:review` is `review`, the
    built-in `Explore` is `explore`); a type outside AGENT_ROLES, or a missing or unreadable meta file
    (128 of 2,972 subagent transcripts on this machine, 2026-12-04), is "other".
    """
    meta = path.with_name(path.name[: -len(".jsonl")] + ".meta.json")
    try:
        data = json.loads(meta.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return ""
    kind = data.get("agentType") if isinstance(data, dict) else None
    if not isinstance(kind, str):
        return ""
    role = kind.strip().lower().rsplit(":", 1)[-1]
    return role if role in AGENT_ROLES else "other"


def collect(
    root: Path, since: str, by_role: defaultdict[str, Counter[str]] | None = None
) -> tuple[defaultdict[Key, Counter[str]], int]:
    """Return per-(role, model) token counters and the number of transcript files scanned.

    A file last written before `since` is counted as scanned but not read: it cannot hold a message in
    the window, so skipping it changes no total (and the header reads as it did when every file was read).

    `by_role`, when given, is filled with the subagent messages split by agent role (AGENT_ROLES plus
    "other"); its columns sum to the subagent rows of the returned totals.
    """
    totals: defaultdict[Key, Counter[str]] = defaultdict(Counter)
    seen: set[str] = set()
    files = 0
    start = window_start(since)
    for path in root.rglob("*.jsonl"):
        if start is not None:
            # A file last written before the window opened cannot hold a message inside it: skip the read.
            try:
                if path.stat().st_mtime < start:
                    files += 1
                    continue
            except OSError:
                continue
        role = "subagent" if "subagents" in path.parts else "lead"
        agent = agent_role(path) if role == "subagent" and by_role is not None else ""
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
            if role == "subagent" and by_role is not None:
                r = by_role[agent or "other"]
                r["msgs"] += 1
                r["out"] += int(usage.get("output_tokens") or 0)
                r["in"] += int(usage.get("input_tokens") or 0)
                r["cache_w"] += int(usage.get("cache_creation_input_tokens") or 0)
                r["cache_r"] += int(usage.get("cache_read_input_tokens") or 0)
                if not agent:
                    r[NO_META] += 1
    return totals, files


def window_start(since: str) -> float | None:
    """`since` (YYYY-MM-DD, compared with UTC record timestamps) as the POSIX time of 00:00 UTC that day.

    None when it is not a plain date: then no file is skipped and the per-record check alone decides.
    """
    try:
        return datetime.strptime(since, "%Y-%m-%d").replace(tzinfo=UTC).timestamp()
    except ValueError:
        return None


def older_than(version: object, fixed: tuple[int, ...]) -> bool:
    """Whether a record's `version` ("2.1.304") predates `fixed`; an absent or unreadable one is not counted."""
    if not isinstance(version, str):
        return False
    try:
        return tuple(int(part) for part in version.split(".")) < fixed
    except ValueError:
        return False


def render(
    totals: defaultdict[Key, Counter[str]],
    files: int,
    since: str,
    by_role: defaultdict[str, Counter[str]] | None = None,
) -> str:
    """Format the table plus the share of every column that went to fable, then - given `by_role` - the
    subagent split by agent role as a section of its own after everything else."""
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
    if by_role is not None:
        lines += ["", *render_roles(totals, by_role)]
    return "\n".join(lines)


def tokens(t: Counter[str]) -> int:
    """Every token a message moved: output, input, cache writes and cache reads."""
    return t["out"] + t["in"] + t["cache_w"] + t["cache_r"]


def render_roles(totals: defaultdict[Key, Counter[str]], by_role: defaultdict[str, Counter[str]]) -> list[str]:
    """The subagent rows split by agent role, with each role's share of subagent and of all tokens.

    What share goes to verification (review) against building (implement) is the number to read
    before changing a role's model or effort.
    """
    sub: Counter[str] = Counter()
    grand: Counter[str] = Counter()
    for (role, _), t in totals.items():
        grand.update(t)
        if role == "subagent":
            sub.update(t)
    hdr = (
        f"{'agent role':16} {'msgs':>6} {'output':>12} {'input':>10} {'cache_w':>12} {'cache_r':>14}"
        f" {'tok % sub':>9} {'tok % all':>9} {'out % all':>9}"
    )
    lines = ["subagent tokens by agent role (agentType from each subagent's .meta.json)", "", hdr, "-" * len(hdr)]

    def row(name: str, t: Counter[str]) -> str:
        return (
            f"{name:16} {t['msgs']:>6} {t['out']:>12,} {t['in']:>10,} {t['cache_w']:>12,} {t['cache_r']:>14,}"
            f" {tokens(t) / (tokens(sub) or 1):>9.1%} {tokens(t) / (tokens(grand) or 1):>9.1%}"
            f" {t['out'] / (grand['out'] or 1):>9.1%}"
        )

    lines += [row(name, by_role[name]) for name in (*AGENT_ROLES, "other")]
    lines += ["-" * len(hdr), row("subagents", sub)]
    if by_role["other"][NO_META]:
        lines.append(
            f"  {by_role['other'][NO_META]} of the 'other' messages come from subagents with no readable agentType"
        )
    return lines


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--since", default="1970-01-01", help="YYYY-MM-DD; messages before it are ignored")
    parser.add_argument(
        "--root",
        type=Path,
        default=Path.home() / ".claude" / "projects",
        help="transcript root (default: ~/.claude/projects)",
    )
    parser.add_argument(
        "--no-roles", action="store_true", help="leave out the closing section that splits subagents by agent role"
    )
    args = parser.parse_args()
    by_role: defaultdict[str, Counter[str]] | None = None if args.no_roles else defaultdict(Counter)
    totals, files = collect(args.root, args.since, by_role)
    print(render(totals, files, args.since, by_role))


if __name__ == "__main__":
    main()
