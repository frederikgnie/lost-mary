#!/usr/bin/env python3
"""Validate skill definitions under skills/.

A malformed skill does not announce itself: it silently fails to register, or
registers while carrying none of the content its author thought it referenced.
Both failure modes are silent, so they are asserted here.

Stdlib only, matching the rest of this repo's tooling.

Usage: python tests/test-skills.py     (exit 0 = all valid)
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKILLS = ROOT / "skills"

REQUIRED_KEYS = ("name", "description")
KNOWN_KEYS = {
    "name",
    "description",
    "argument-hint",
    "allowed-tools",
    "disallowed-tools",
    "model",
    "disable-model-invocation",
    "user-invocable",
    "when_to_use",
    "arguments",
    "effort",
    "context",
    "agent",
    "background",
    "hooks",
    "paths",
    "shell",
    "metadata",
    "license",
    "compatibility",
}

# `@path` includes are a CLAUDE.md feature. Inside a skill body they are literal
# text, so an "import" written this way ships as prose and the skill appears to
# work while carrying none of the referenced file. Catch it at author time.
AT_IMPORT = re.compile(r"^\s*@[~./\w-]+\.(?:md|json|ya?ml|txt)\s*$", re.MULTILINE)

failures: list[str] = []

# ENFORCEMENT.md pairs each always-on rule with what enforces it; its preamble
# documents the format these patterns read.
RULE_LINE = re.compile(r"^- \*\*(.+?)\*\*")
SOURCES = {"global-CLAUDE.md", "agents/explore.md", "agents/review.md", "hook only"}
PATH_TOKEN = re.compile(r"(?:scripts|tests)/[\w.-]+\.py")
ENFORCER_PATH = re.compile(r"`((?:scripts|tests)/[\w.-]+\.py)`(?:\s*\(([^)]*)\))?")
SPAN = re.compile(r"`([^`]+)`")


def rule_ids(rules_text: str) -> tuple[list[str], list[str]]:
    """(ids of the rule lines, problems): a rule line is `- **<id>**...`; any other bullet is a problem."""
    ids: list[str] = []
    problems: list[str] = []
    for n, line in enumerate(rules_text.splitlines(), 1):
        if not line.startswith("- "):
            continue
        match = RULE_LINE.match(line)
        if match:
            ids.append(match.group(1).strip().rstrip("."))
        else:
            problems.append(f"global-CLAUDE.md line {n}: a bullet without a `- **<rule id>**` lead: {line[:60]!r}")
    return ids, problems


def table_rows(table_text: str) -> list[list[str]]:
    rows: list[list[str]] = []
    for line in table_text.splitlines():
        if not line.startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if cells[0] == "Rule" or set("".join(cells)) <= set("-: "):
            continue
        rows.append(cells)
    return rows


def wired_commands(root: Path) -> dict[str, list[str]]:
    """Hook event -> the commands settings.example.json wires to it."""
    data = json.loads((root / "settings.example.json").read_text(encoding="utf-8"))
    wired: dict[str, list[str]] = {}
    for event, groups in data.get("hooks", {}).items():
        for group in groups:
            for hook in group.get("hooks", []):
                wired.setdefault(event, []).append(str(hook.get("command", "")))
    return wired


def has_test(source: str, name: str) -> bool:
    """A test is an `expect`/`check` label (verbatim, f-string placeholders included) or a function."""
    return f'"{name}"' in source or f"'{name}'" in source or f"def {name}(" in source


def enforcement_problems(rules_text: str, table_text: str, root: Path) -> list[str]:
    problems: list[str] = []
    ids, bullet_problems = rule_ids(rules_text)
    problems.extend(bullet_problems)
    if not ids:
        problems.append("global-CLAUDE.md has no rule lines")
    rows = table_rows(table_text)
    if not rows:
        problems.append("ENFORCEMENT.md has no table rows")
    wired = wired_commands(root)
    tables: dict[str, list[str]] = {}
    for cells in rows:
        if len(cells) != 5:
            problems.append(f"ENFORCEMENT.md row {cells[0]!r}: {len(cells)} cells, want 5")
            continue
        rule, source, enforcer, proof, _covers = cells
        label = f"ENFORCEMENT.md row {rule!r}"
        if source not in SOURCES:
            problems.append(f"{label}: source {source!r} is not one of {sorted(SOURCES)}")
        tables.setdefault(source, []).append(rule.rstrip("."))
        for token in PATH_TOKEN.findall(" | ".join(cells)):
            if not (root / token).is_file():
                problems.append(f"{label}: {token} does not exist")
        if enforcer == "judgment":
            if proof != "-":
                problems.append(f"{label}: a judgment rule has no proof, write '-'")
            if source == "hook only":
                problems.append(f"{label}: prose pruned and nothing enforces it - the rule is lost")
            continue
        paths = ENFORCER_PATH.findall(enforcer)
        if not paths:
            problems.append(f"{label}: enforcer {enforcer!r} is neither 'judgment' nor a backticked script or test")
        for path, events in paths:
            names = [e.strip() for e in events.split(",") if e.strip()]
            if path.startswith("scripts/") and not names:
                problems.append(f"{label}: hook {path} names no event it is wired to")
            for event in names:
                if not any(Path(path).name in command for command in wired.get(event, [])):
                    problems.append(f"{label}: settings.example.json does not wire {path} to {event}")
        spans = SPAN.findall(proof)
        if not spans:
            problems.append(f"{label}: an enforced rule needs a proof `tests/<file>.py::<name>`")
        for span in spans:
            test_file, sep, name = span.partition("::")
            target = root / test_file
            if not sep or not name:
                problems.append(f"{label}: proof {span!r} is not `tests/<file>.py::<name>`")
            elif not target.is_file():
                problems.append(f"{label}: proof file {test_file} does not exist")
            elif not has_test(target.read_text(encoding="utf-8"), name):
                problems.append(f"{label}: test {name!r} not found in {test_file}")
    listed = tables.get("global-CLAUDE.md", [])
    for rule_id in ids:
        if rule_id not in listed:
            problems.append(f"global-CLAUDE.md rule line {rule_id!r} has no ENFORCEMENT.md row")
    for rule in listed:
        if rule not in ids:
            problems.append(f"ENFORCEMENT.md row {rule!r} names no rule line in global-CLAUDE.md")
    for rule in {r for r in listed if listed.count(r) > 1}:
        problems.append(f"ENFORCEMENT.md lists global rule {rule!r} more than once")
    return problems


def enforcement_self_test(rules_text: str, table_text: str) -> list[str]:
    """The table check must reject what it is meant to reject; each case appends one defect."""
    proof = "`tests/test-agents.py::self_test`"
    cases = [
        ("", f"| X | hook only | `scripts/no-such-hook.py` (Stop) | {proof} | - |", "does not exist"),
        ("", "| X | hook only | `scripts/no-punt.py` (Stop) | `tests/test-agents.py::no test` | - |", "not found in"),
        ("", f"| X | hook only | `scripts/no-ask.py` (Stop) | {proof} | - |", "does not wire"),
        ("", "| X | hook only | judgment | - | - |", "the rule is lost"),
        ("- **A rule with no row.** Text.", "", "has no ENFORCEMENT.md row"),
        ("- a bullet with no bold lead", "", "without a `- **<rule id>**` lead"),
    ]
    problems: list[str] = []
    for extra_rule, extra_row, wanted in cases:
        found = enforcement_problems(f"{rules_text}\n{extra_rule}\n", f"{table_text}\n{extra_row}\n", ROOT)
        if not any(wanted in p for p in found):
            problems.append(f"self-test: a defect expecting {wanted!r} was accepted (got {found})")
    return problems


def repeated_blocks(text: str) -> list[str]:
    """Runs of consecutive non-blank lines (80+ characters, whitespace-normalised) that
    repeat an earlier run, one entry per copy: "lines 17-20 repeat lines 13-16".

    A rule pasted twice loads twice into every session and reads as a botched edit. On
    2026-09-17 global-CLAUDE.md carried one inside a single bullet - no blank line between
    the copies, so a paragraph split cannot see it - and skills/lost-mary/SKILL.md one as
    its own paragraph; every suite passed. Headings and table rows are short and recur
    legitimately, hence the length floor.
    """
    keyed = [(n, " ".join(line.split())) for n, line in enumerate(text.splitlines(), 1)]
    keyed = [(n, line) for n, line in keyed if line]
    hits: list[str] = []
    i = 0
    while i < len(keyed):
        best, origin = 0, 0
        for j in range(i):
            length = 0
            while j + length < i and i + length < len(keyed) and keyed[j + length][1] == keyed[i + length][1]:
                length += 1
            if length > best:
                best, origin = length, j
        if best and len(" ".join(line for _, line in keyed[i : i + best])) >= 80:
            hits.append(
                f"lines {keyed[i][0]}-{keyed[i + best - 1][0]} repeat "
                f"lines {keyed[origin][0]}-{keyed[origin + best - 1][0]}"
            )
            i += best
        else:
            i += 1
    return hits


def parse_frontmatter(text: str, label: str) -> dict[str, str] | None:
    if not text.startswith("---"):
        failures.append(f"{label}: file does not open with a '---' frontmatter block")
        return None
    end = text.find("\n---", 3)
    if end == -1:
        failures.append(f"{label}: frontmatter block is never closed")
        return None
    block = text[3:end].strip("\n")
    data: dict[str, str] = {}
    for line in block.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if ":" not in line:
            failures.append(f"{label}: frontmatter line is not 'key: value': {line!r}")
            continue
        key, _, value = line.partition(":")
        data[key.strip()] = value.strip()
    return data


def main() -> int:
    if not SKILLS.is_dir():
        print(f"no skills/ directory at {SKILLS}", file=sys.stderr)
        return 1

    skill_dirs = sorted(d for d in SKILLS.iterdir() if d.is_dir())
    if not skill_dirs:
        print("no skill directories found", file=sys.stderr)
        return 1

    for directory in skill_dirs:
        label = f"skills/{directory.name}"
        skill_file = directory / "SKILL.md"
        if not skill_file.is_file():
            failures.append(f"{label}: missing SKILL.md")
            continue

        text = skill_file.read_text(encoding="utf-8")
        front = parse_frontmatter(text, label)
        if front is None:
            continue

        for key in REQUIRED_KEYS:
            if key not in front:
                failures.append(f"{label}: frontmatter missing required key {key!r}")

        unknown = sorted(set(front) - KNOWN_KEYS)
        if unknown:
            failures.append(f"{label}: unrecognized frontmatter keys {unknown}")

        # The directory name is what becomes /<name>; a mismatch is confusing.
        if front.get("name") and front["name"] != directory.name:
            failures.append(
                f"{label}: frontmatter name {front['name']!r} does not match directory name {directory.name!r}"
            )

        if "disable-model-invocation" in front and front["disable-model-invocation"] not in ("true", "false"):
            failures.append(
                f"{label}: disable-model-invocation must be true or false, got {front['disable-model-invocation']!r}"
            )

        body = text[text.find("\n---", 3) + 4 :]
        if len(body.strip()) < 50:
            failures.append(f"{label}: body is empty or trivially short")

        bad_imports = AT_IMPORT.findall(body)
        if bad_imports:
            failures.append(
                f"{label}: body contains @-import line(s) {bad_imports}. "
                "@ includes do not work in skills (CLAUDE.md only) - they ship "
                "as literal text. Instruct an explicit file read instead."
            )

        if "$ARGUMENTS" not in body and "argument-hint" in front:
            failures.append(f"{label}: declares argument-hint but body never uses $ARGUMENTS")

        for hit in repeated_blocks(text):
            failures.append(f"{label}: {hit} (a rule pasted twice)")

        if not [f for f in failures if f.startswith(label)]:
            print(f"  ok   {label} (/{directory.name})")

    # The always-on rules file is prose too, and no other test reads it.
    rules = ROOT / "global-CLAUDE.md"
    if rules.is_file():
        for hit in repeated_blocks(rules.read_text(encoding="utf-8")):
            failures.append(f"global-CLAUDE.md: {hit} (a rule pasted twice)")
        if not [f for f in failures if f.startswith("global-CLAUDE.md")]:
            print("  ok   global-CLAUDE.md (no repeated block)")

        enforcement = ROOT / "ENFORCEMENT.md"
        if not enforcement.is_file():
            failures.append("ENFORCEMENT.md: missing - every always-on rule needs its enforcer row")
        else:
            rules_text = rules.read_text(encoding="utf-8")
            table_text = enforcement.read_text(encoding="utf-8")
            found = enforcement_problems(rules_text, table_text, ROOT)
            found += enforcement_self_test(rules_text, table_text)
            failures.extend(found)
            if not found:
                print(
                    f"  ok   ENFORCEMENT.md ({len(table_rows(table_text))} rows, "
                    f"{len(rule_ids(rules_text)[0])} rule lines; self-test rejects 6 defects)"
                )

    print()
    if failures:
        print(f"FAILED ({len(failures)}):")
        for f in failures:
            print(f"  - {f}")
        return 1
    print(f"All {len(skill_dirs)} skill(s) valid.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
