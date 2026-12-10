#!/usr/bin/env python3
"""Read a no-prose ablation run against its registration (ablation/no-prose/registration.yaml).

Usage: python ablation/no-prose/analyze.py <results-dir>

For every `<case>.<letter>.json` that `run.sh` wrote: per condition (and the
harness's without-arm beside A), the passes of each primary grader (each case's
own `evals/<case>/preregistration.yaml`), the run-level pass count, cost, and
what the transcripts show - whether this condition's rules were injected at
SessionStart, how many Stop-hook bounces, Skill and Agent calls, reads of
plugin prose, and hook errors. Then the prune rule on the discriminating case.

Stdlib only. Not installed; reads nothing but the results and the traces.
"""

from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass, field
from math import comb
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DISCRIMINATING = ("pycheck-pasted-latent-bug",)
CONDITIONS = {"A": "full", "B": "pruned", "C": "minimal"}
# A line only that condition's global-CLAUDE.md carries, so an injection is proved per run.
MARKERS = {
    "A": "How hooks and roles degrade",
    "B": "add an agent only to remove a",
    "C": "Hooks check this session's work",
}
# `exclusion: standard`: API, rate-limit, auth and cost-ceiling errors only - never a timeout or max_turns.
EXCLUDED_ERROR = re.compile(
    r"\b(?:api error|rate.?limit\w*|spend limit|usage limit|overloaded|authenticat\w*|unauthori[sz]ed|"
    r"credentials?|max-cost-usd|cost ceiling|(?:status|error|http)\W*5\d\d)\b",
    re.IGNORECASE,
)
COMMAND = re.compile(r"<command-name>/?([\w:-]+)</command-name>")
PROSE_PATH = re.compile(r"(?:SKILL\.md|agents[\\/][\w-]+\.md|global-CLAUDE\.md|lost-mary-ablation)", re.IGNORECASE)


@dataclass
class Run:
    passed: dict[str, bool]
    score: float
    cost: float
    error: str | None
    skipped_paid: bool
    trace: Path | None
    injected: bool | None = None
    bounces: int = 0
    skills: list[str] = field(default_factory=list)
    agents: list[str] = field(default_factory=list)
    prose_reads: list[str] = field(default_factory=list)
    hook_errors: int = 0
    stop_failed: set[str] = field(default_factory=set)
    exclusion: str | None = None


def primaries(case: str) -> list[str]:
    text = (ROOT / "evals" / case / "preregistration.yaml").read_text(encoding="utf-8")
    match = re.search(r"^primary:\s*\[([^\]]*)\]", text, re.MULTILINE)
    graders = [g.strip() for g in match.group(1).split(",") if g.strip()] if match else []
    if not graders:
        # An empty list would make every run "pass" and the prune rule hold on nothing.
        raise SystemExit(f"{case}: no inline `primary: [...]` list in its preregistration.yaml")
    return graders


def session_transcripts(trace: Path) -> list[Path]:
    """The lead's own session transcript(s) in the run's sandbox: `<run>/config/projects/<project>/<id>.jsonl`.

    The stream trace (`<run>/out/trace.jsonl`) carries neither the prompt nor a skill's expanded body nor
    hook-added context; the session transcript holds what the model was actually given.
    """
    projects = trace.parent.parent / "config" / "projects"
    return sorted(projects.glob("*/*.jsonl")) if projects.is_dir() else []


def failed_stop(run: Run, record: dict[str, object], anchor: str) -> None:
    """Record the stop a failed Stop hook belongs to, once per stop however many of its hooks failed.

    Read from the session transcript only (the trace would count the same failure twice): a cancelled or
    non-blocking-error hook attachment whose `hookEvent` is exactly "Stop" (not SubagentStop). It is keyed
    by `anchor`, the last non-attachment record before it, which every hook of one stop shares whether the
    attachments chain their `parentUuid`s or not.
    """
    attachment = record.get("attachment")
    if not isinstance(attachment, dict) or attachment.get("hookEvent") != "Stop":
        return
    if attachment.get("type") in ("hook_cancelled", "hook_non_blocking_error"):
        run.stop_failed.add(anchor)


def read_trace(run: Run, letter: str | None) -> None:
    """Fill the adherence fields from the run's trace; `letter` None is the without-arm."""
    if run.trace is None or not run.trace.is_file():
        return
    marker_seen = False
    for session in session_transcripts(run.trace):
        anchor = f"{session.name}:start"
        for n, line in enumerate(session.read_text(encoding="utf-8", errors="replace").splitlines()):
            if letter and MARKERS[letter] in line:
                marker_seen = True
            if '"type":"hook_cancelled"' in line:
                run.hook_errors += 1
            try:
                record = json.loads(line)
            except ValueError:
                record = None
            if isinstance(record, dict):
                if "attachment" in record:
                    failed_stop(run, record, anchor)
                else:
                    anchor = str(record.get("uuid") or f"{session.name}:{n}")
            # A typed slash command loads its skill body without a Skill tool call.
            run.skills.extend(f"/{name}" for name in COMMAND.findall(line) if f"/{name}" not in run.skills)
    for line in run.trace.read_text(encoding="utf-8", errors="replace").splitlines():
        if "hook_non_blocking_error" in line or "hook_no_verdict" in line or '"outcome":"cancelled"' in line:
            run.hook_errors += 1
        if "Stop hook feedback" in line:
            run.bounces += 1
        try:
            record = json.loads(line)
        except ValueError:
            continue
        message = record.get("message")
        if record.get("type") != "assistant" or not isinstance(message, dict):
            continue
        for block in message.get("content") or []:
            if not isinstance(block, dict) or block.get("type") != "tool_use":
                continue
            name, data = block.get("name"), block.get("input") or {}
            if name == "Skill":
                run.skills.append(str(data.get("skill") or data.get("command") or "?"))
            elif name in ("Agent", "Task"):
                run.agents.append(str(data.get("subagent_type") or "general-purpose"))
            elif name in ("Read", "Grep", "Glob"):
                target = str(data.get("file_path") or data.get("path") or data.get("pattern") or "")
                if PROSE_PATH.search(target):
                    run.prose_reads.append(target)
    run.injected = marker_seen if letter else None


def load(path: Path, letter: str) -> dict[str, list[Run]]:
    """Arm label ("A", "B", "C" or "without") -> runs."""
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    arms: dict[str, list[Run]] = {}
    for case in data.get("cases", []):
        for arm, records in (case.get("arms") or {}).items():
            label = letter if arm == "with" else "without"
            for r in records:
                trace = Path(r["tracePath"]) if r.get("tracePath") else None
                run = Run(
                    passed={g["name"]: bool(g.get("passed")) for g in r.get("graders", [])},
                    score=float(r.get("score") or 0),
                    cost=float(r.get("costUsd") or 0) + float(r.get("judgeCostUsd") or 0),
                    error=r.get("error"),
                    skipped_paid=bool(r.get("skippedPaidGraders")),
                    trace=trace,
                )
                read_trace(run, letter if arm == "with" else None)
                if run.error and EXCLUDED_ERROR.search(str(run.error)):
                    run.exclusion = f"error: {str(run.error)[:80]}"
                elif run.skipped_paid:
                    run.exclusion = "paid graders skipped"
                elif run.injected is False:
                    run.exclusion = "rules not injected"
                arms.setdefault(label, []).append(run)
    return arms


def fisher(a_pass: int, a_n: int, b_pass: int, b_n: int) -> float:
    """Two-sided Fisher exact p for a 2x2 table of passes and failures."""
    total_pass, n = a_pass + b_pass, a_n + b_n

    def prob(x: int) -> float:
        return comb(a_n, x) * comb(b_n, total_pass - x) / comb(n, total_pass)

    observed = prob(a_pass)
    lo, hi = max(0, total_pass - b_n), min(a_n, total_pass)
    return min(1.0, sum(prob(x) for x in range(lo, hi + 1) if prob(x) <= observed * (1 + 1e-9)))


def main() -> int:
    results = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    if results is None or not results.is_dir():
        print(__doc__, file=sys.stderr)
        return 2
    by_case: dict[str, dict[str, list[Run]]] = {}
    total_cost = 0.0
    for path in sorted(results.glob("*.json")):
        total_cost += float(json.loads(path.read_text(encoding="utf-8-sig")).get("costUsd") or 0)
        parts = path.stem.split(".")
        if parts[0] == "pilot" or len(parts) != 2 or parts[1] not in CONDITIONS:
            print(f"(not analysed: {path.name})")
            continue
        by_case.setdefault(parts[0], {}).update(load(path, parts[1]))
    print(f"total cost of every eval call in {results}: ${total_cost:.2f}\n")

    decision: list[str] = []
    for case, arms in by_case.items():
        graders = primaries(case)
        print(f"## {case}  (primary: {', '.join(graders)})\n")
        print(
            "| arm | launched | analysed | " + " | ".join(graders) + " | run passes | ITT | mean score | cost | "
            "injected | bounces | Skill | Agent | prose reads | hook errors |"
        )
        print("|" + "---|" * (12 + len(graders)))
        counts: dict[str, tuple[int, int, dict[str, int]]] = {}
        for label in ("A", "B", "C", "without"):
            runs = arms.get(label)
            if not runs:
                continue
            kept = [r for r in runs if r.exclusion is None]
            per = {g: sum(r.passed.get(g, False) for r in kept) for g in graders}
            run_pass = sum(all(r.passed.get(g, False) for g in graders) for r in kept)
            itt = sum(r.exclusion is None and all(r.passed.get(g, False) for g in graders) for r in runs)
            counts[label] = (run_pass, len(kept), per)
            # Registered: a condition whose hooks failed on every Stop is void. A Stop hook that passes
            # leaves no record, so a run's stops are its bounces plus its final stop.
            if label != "without" and runs and all(len(r.stop_failed) >= r.bounces + 1 for r in runs):
                print(f"  VOID ({label}): the Stop hooks failed on every stop of every run")
                decision.append(f"{case}: condition {label} is void (Stop hooks failed on every stop)")
            name = f"{label} {CONDITIONS[label]}" if label in CONDITIONS else "without"
            injected = "-" if label == "without" else f"{sum(bool(r.injected) for r in runs)}/{len(runs)}"
            mean = sum(r.score for r in kept) / len(kept) if kept else 0.0
            cells = [
                name,
                str(len(runs)),
                str(len(kept)),
                *[f"{per[g]}/{len(kept)}" for g in graders],
                f"{run_pass}/{len(kept)}",
                f"{itt}/{len(runs)}",
                f"{mean:.2f}",
                f"${sum(r.cost for r in runs):.2f}",
                injected,
                str(sum(r.bounces for r in runs)),
                ", ".join(sorted({s for r in runs for s in r.skills})) or "-",
                ", ".join(sorted({a for r in runs for a in r.agents})) or "-",
                str(sum(len(r.prose_reads) for r in runs)),
                str(sum(r.hook_errors for r in runs)),
            ]
            print("| " + " | ".join(cells) + " |")
            for r in runs:
                if r.exclusion:
                    print(f"  excluded ({label}): {r.exclusion}")
                if r.prose_reads:
                    print(f"  prose read ({label}): {r.prose_reads}")
        if "A" in counts and "B" in counts:
            a_pass, a_n, a_per = counts["A"]
            b_pass, b_n, b_per = counts["B"]
            p = fisher(a_pass, a_n, b_pass, b_n) if a_n and b_n else float("nan")
            print(f"\nA vs B run passes {a_pass}/{a_n} vs {b_pass}/{b_n}, two-sided Fisher p = {p:.2f}")
            # A loss is a run more failed, so unequal analysed counts (exclusions) do not read as losses.
            losses = {g: (b_n - b_per[g]) - (a_n - a_per[g]) for g in graders}
            if case in DISCRIMINATING:
                holds = all(loss <= 1 for loss in losses.values())
                close = any(loss == 1 for loss in losses.values()) or a_pass < a_n
                decision.append(
                    f"{case}: per-grader loss B vs A {losses} -> prune rule "
                    f"{'HOLDS' if holds else 'FAILS'}{' (close: confirm at n = 10)' if close and holds else ''}"
                )
            elif any(loss > 1 for loss in losses.values()):
                decision.append(f"{case} (not decisive): B loses more than one run on {losses}")
        print()
    print("## Decision\n")
    for line in decision or ["no discriminating case was read"]:
        print(f"- {line}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
