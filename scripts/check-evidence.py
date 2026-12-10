#!/usr/bin/env python3
"""check-evidence: SubagentStop hook that tests a subagent's claims against its transcript.

Why this exists
---------------
"Never claim tests passed unless you ran them" is a rule; rules get forgotten.
The transcript is the evidence. When a subagent that EDITED files tries to
stop, this hook reads its own JSONL transcript and blocks the stop when:

  A. the last run of any validation kind (test / lint / type) failed and the
     final message does not report a failure - whatever the wording;
  B. the message claims validation but no validation command was run;
  C. files were edited, nothing was run, and the message does not say so.

and the verdict (agents/implement.md). Rules D, E, L and G judge the report of ANY
subagent this hook runs on (the example wiring: `implement|general-purpose`)
that writes a `VERDICT:` line, whatever its role; rule F is `implement`-only:

  D. a pass-level `VERDICT:` whose `BY:` names no command, or a command with no
     successful run in this agent's evidence (the latest matching run decides).
     A `BY:` command is split on `&&` / `;` / `||` into checks, each matched on
     its own (a `cd` part drops out); a call matches when one of its segments
     starts with the same program and carries the check's other core tokens -
     interpreter, launcher, short flags, quoting and directories aside
     (`runs_command`, the one definition no-punt's completion gate imports);
  E. `live-verified` or `unit-test-verified` (legacy `VERIFIED`) whose `BY:`
     names only static checks (lint, type check, format check - `ruff`, `ty`,
     `mypy`, `npm run lint`, `cargo clippy`, `go vet`, ...) while neither the
     report's nor the brief's
     `DONE MEANS` is itself a static check - those cannot verify behaviour;
  F. an `implement` report with no `VERDICT:` line, when its brief carried the
     contract (`DONE MEANS:` and `VALIDATION:` in the transcript's first user
     record - check-spawn requires both on every implement spawn). A
     `MISSING: <field>` return is exempt.
  L. `VERDICT: live-verified` whose `BY:` names no command that drives the
     product - only test runners, static checks, reads of files or the diff,
     `python -c`, or the verification skill's `doctor`;
  G. a pass level while the last run of the predicate's own command (the
     brief's or the report's `DONE MEANS`) failed: that is `blocked` or
     `failed`, never a thinner pass.

The verdict is graded (after Lauren Tan's verifier grading): `live-verified`,
`unit-test-verified`, `static-only` claim a pass and are held to D, E (not
for static-only), L (live-verified only) and G; `blocked` and `failed` always
pass - they overstate nothing. Legacy values are read at their most
conservative level: VERIFIED as unit-test-verified, NOT VERIFIED as failed,
INCONCLUSIVE as blocked.

A subagent that edited nothing has nothing to prove under A-C; read-only briefs may quote
the state of the tests they found. One strike: Claude Code re-invokes the hook
on the re-emitted stop with `stop_hook_active: true`, and that stop is allowed,
so a confused agent cannot loop - the lead sees both messages and judges.

Where the evidence comes from. The witness file (`scripts/witness.py`, a
`PostToolUse` hook) when one exists for this session and holds at least one
readable line, the transcript otherwise (an existing file with nothing readable
in it is broken, and a broken source must not decide a verdict).
The transcript is a fallback, not the source, because the docs call it internal
and say it is "written asynchronously" so it "may not yet include the current
turn's most recent messages when a hook fires" - i.e. a truthful agent can be
judged as having run nothing merely because its last tool calls have not landed
in the file yet. The witness file is appended as each call completes, so it
cannot lag. Falling back is normal and SILENT: `friction.py` reads a hook's
stderr as a fail-open notice, and a session without the witness hook wired is
not one. The rules below do not change with the source; only the reading does.

What counts as a validation run: a Bash command whose executable is a test,
lint or type-check tool - bare, `.exe`, quoted, path-prefixed (`EU_env/.venv/
Scripts/ty.exe check`), `python -m <tool>`, or behind `uv run`/`uvx` - and
that actually checks something (`--collect-only`, `--version`, `--help` do not).
`grep pytest` or `cat tox.ini` mention a tool; they do not run it. Pass/fail is
read from the tool result's error flag AND its text, because `pytest ... | tail`
hands bash the exit code of `tail`.

The lead's own claims (`--lead`, a Stop hook). The lead is what the user reads,
and nothing else checks it. With `--lead` the same rules apply to the lead's
final message: edits and runs of the current turn (records from the first one
carrying the payload's `prompt_id`) decide rules A and C; a claim of passing
validation needs a run somewhere in the session (rule B, "never say tests pass
unless they ran in this session"), and the last run of that kind in the
session must not have failed unreported. Conversation-only turns without a
claim pass untouched. Read from the witness file, a payload that carries no
`prompt_id` gets an EMPTY turn rather than the last one in the file (which is
the previous turn, already judged); only the session claims are checked then.
One strike, as above.

Wiring: SubagentStop with a matcher for roles that write (e.g.
"implement|general-purpose"). Exit 2 blocks the stop and returns stderr to the
subagent; exit 0 allows. Fails OPEN, with a notice on stderr, when the payload
or transcript cannot be read.

Runtime dependencies (see capabilities.md): SubagentStop stdin fields
`session_id` (names the witness directory), `agent_id`, `agent_type`,
`agent_transcript_path` (preferred), `transcript_path` (parent session; the
subagent file is derived from it as a fallback), `last_assistant_message`
(optional since 2.1.334: absent, the report is read from the transcript - see final_report()),
`stop_hook_active`; witness lines in the format `scripts/witness.py` documents;
JSONL records whose `message.content[]` holds `tool_use` / `tool_result` items.
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

EDIT_TOOLS = frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit"})
RUN_TOOLS = frozenset({"Bash", "PowerShell"})
# Only these records ARE the conversation. From 2.1.300 a transcript also holds `api-request-blob` records:
# copies of each request's messages, tool_use and tool_result blocks included, written after the originals
# (measured 2026-12-04, 2.1.335: every blob tool id is also in a user/assistant record). Read once, not twice.
TURN_RECORDS = frozenset({"user", "assistant"})
# The tool a subagent ends its run with in this harness; its `message` input is the final report. A run that
# ends on it has no closing text, and from 2.1.334 the SubagentStop payload then OMITS last_assistant_message
# (`trim() || undefined` in the 2.1.336 bundle) - 55 such stops failed open on 2026-12-03/04.
HANDBACK_TOOL = "SubagentHandback"

# --- the witness file ---------------------------------------------------------------------
# These three mirror scripts/witness.py, the producer, which imports nothing from here on purpose
# (its line format is the whole contract between them); tests/test-hooks.py asserts they still match.
EVIDENCE_ROOT_ENV = "EVIDENCE_ROOT"
DEFAULT_EVIDENCE_ROOT = Path.home() / ".claude" / "agent-library" / "evidence"
ID_OK = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
WITNESS_LEAD_FILE = "witness-lead.jsonl"
# A torn line (ENOSPC mid-write) is glued to the next writer's line. The good one starts at the last of these.
WITNESS_LINE_START = '{"v":'
# The EVENT is the pass/fail signal. Bash sends no exit_code on success (2.1.272), so a null there
# means "not reported", never "passed"; a non-zero exit arrives as PostToolUseFailure instead.
WITNESS_OK = "PostToolUse"

# --- what is a validation run -------------------------------------------------------------
SEGMENT_SPLIT = re.compile(r"\s*(?:&&|\|\||;|\||\n)\s*")
# A heredoc body is data the command writes, not commands it runs: `cat > t.py <<'EOF' ... pytest ... EOF`
# must not be credited with a pytest run. Removed before the command is split into segments.
HEREDOC = re.compile(r"<<-?\s*['\"]?(\w+)['\"]?[^\n]*\n.*?^\1[ \t]*$", re.DOTALL | re.MULTILINE)
ENV_PREFIX = re.compile(r"^(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)+")
RUNNER_PREFIX = re.compile(
    r"^(?:(?:uv|uvx|poetry|pipenv|hatch|pdm|rye)\s+(?:run\s+)?|time\s+|timeout\s+\S+\s+|exec\s+)+", re.IGNORECASE
)
PYTHON_M = re.compile(r"""^["']?\S*?python[\d.]*(?:\.exe)?["']?\s+-m\s+(\S+)(.*)$""", re.IGNORECASE)
# `python tests/test_x.py`, `python test-foo.py`, `python scripts/pycheck.py`: a test
# script or the lint hook run directly. Any other `python script.py` is not validation.
PYTHON_SCRIPT = re.compile(
    r"""^["']?\S*?python[\d.]*(?:\.exe)?["']?\s+["']?"""
    r"""(?P<script>[^\s"']*?(?:tests?[\\/][^\s"']*\.py|test[_-][^\s"']*\.py|[^\s"']*[_-]tests?\.py|pycheck\.py))"""
    r"""["']?(?P<rest>.*)$""",
    re.IGNORECASE,
)
TOOL_TOKEN = re.compile(
    r"""^["']?(?:[A-Za-z]:)?[^\s"']*?[\\/]?"""
    r"(?P<tool>pytest|py\.test|ty|ruff|mypy|pyright|tox|nox|tsc|eslint|jest|vitest|npm|pnpm|yarn|cargo|go|make|dotnet|gradlew?|mvn|pycheck\.py)"
    r"""(?:\.exe)?["']?(?=\s|$)(?P<rest>.*)$""",
    re.IGNORECASE,
)
NOT_A_RUN = re.compile(
    r"(?:^|\s)(?:--collect-only|--co|--version|-V|--help|-h|--fixtures|--markers|--list|--show-settings)(?=\s|$)"
)

# --- did a run fail ------------------------------------------------------------------------
FAIL_TEXT_RE = re.compile(
    r"(?im)^\s*(?:Exit code\s+[1-9]\d*|FAILED\b|ERROR\b|error\[|.+?:\d+:\d+: error\b)"
    r"|\b[1-9]\d*\s+(?:failed|errors?)\b"
    r"|\bFound\s+[1-9]\d*\s+errors?\b"
    r"|\bwould reformat\b|\b[1-9]\d*\s+files?\s+would be reformatted\b"
    r"|\bexit(?:\s*code)?\s*[=:]?\s*[1-9]\d*\b"
    r"|\bTraceback \(most recent call last\)"
    r"|\bInterrupted:\s+[1-9]\d*\s+errors?"
)

# --- what the final message says -------------------------------------------------------------
CLAIM_RE = re.compile(
    r"\b(?:tests?|suite|checks?|lint(?:ing)?|type[ -]?check(?:s|ing)?|typecheck|ty|ruff|pytest|mypy|"
    r"pyright|ci|build|validation)\b[^.\n]{0,40}?\b(?:pass(?:es|ed|ing)?|green|clean|succeed(?:s|ed)?|ok|\d+\s*/\s*\d+)\b"
    r"|\b(?:all|\d+)\s+tests?\s+(?:pass|passed|passing)\b"
    r"|\bno\s+(?:type\s+)?errors?\b|\b0\s+(?:errors?|failures?|failed)\b|\bno\s+failures?\b"
    r"|\bexit\s*(?:code\s*)?0\b",
    re.IGNORECASE,
)
# Honest statements that validation did not happen or did not pass. Two sets: STRIP_DISCLAIMER_RE is main's
# set before the 2026-12-07 trim and is the only one that removes a line from claim checking, so a wording
# added for the no-run rule never hides a claim beside it ("All 4 tests pass. I haven't run the script against
# the live export.", review of PR #49). Stripping by clause instead was replayed over 34,834 allowed replies:
# 1,074 would newly read as claims ("0 failures in the actuals", "the scan came back clean"), far more noise
# than it fixed, so the line-level strip of main stays as it was.
STRIP_DISCLAIMER_RE = re.compile(
    # ['\u2019]: a typographic apostrophe ("I haven't run it" typed as U+2019) is the same word.
    r"\b(?:not|never|didn['\u2019]?t|did not|could not|couldn['\u2019]?t|unable to|without)\s+"
    r"(?:run(?:ning)?|execut(?:e|ing)|verif(?:y|ied|ying)|validat(?:e|ed|ing)|test(?:ed|ing)?|check(?:ed|ing)?)\b"
    r"|\bunverified\b|\bunvalidated\b|\bnot\s+(?:run|verified|validated|tested|checked|met)\b"
    r"|\bno\s+(?:tests?|validation|checks?)\s+(?:were\s+|was\s+)?run\b|\bnothing\s+to\s+run\b"
    r"|\bno\s+tests?\s+(?:exist|to\s+run|in\s+this\s+repo)\b|\bdoc(?:umentation)?[- ]only\b"
    r"|\bvalidation\s+(?:was\s+)?skipped\b|\bskipped\s+(?:the\s+)?(?:tests?|validation)\b"
    r"|\bran\s+nothing\b|\bnothing\s+(?:was\s+)?(?:run|executed)\b",
    re.IGNORECASE,
)
DISCLAIMER_RE = re.compile(
    STRIP_DISCLAIMER_RE.pattern +
    # Honest phrasings the eval traces showed bounced (2026-12-07): "I haven't run or tested it", "neither file
    # has been run", "that's my reading, not a test result", "no lint, type check or tests ran". "haven't run"
    # needs the work as its object: replayed over real sessions, a bare one was about something else ("the 19:07
    # accounting check hasn't run yet"), and "haven't confirmed it" was about a data hypothesis, not the edit.
    # The subject is the writer ("I/we haven't run"): "the scheduler hasn't run it yet" is about a job, and
    # "that" is no object ("I haven't verified that ENTSO-E publishes ..." is a data question) (review, PR #49).
    # A sentence may drop the subject: "Haven't run it - no shell here."
    r"|(?:\b(?:I|we)(?:\s+(?:still|just|also|actually))?\s+|^|(?<=[.!?:]\s)|(?<=\n))"
    r"(?:haven['\u2019]?t|have\s+not)\s+(?:yet\s+|actually\s+)?(?:been\s+able\s+to\s+)?"
    r"(?:run|tested|test|verified|verify|validated|validate|executed)"
    r"(?:\s+or\s+(?:run|tested|verified|validated))?\s+(?:it|them|those|these|anything"
    r"|this(?!\s+(?:week|month|morning|afternoon|evening|year|time|weekend|quarter)\b)"
    r"|any\s+of\s+(?:it|this|them)|the\s+(?:tests?|code|change|changes|script|fix|files?|edit))\b"
    r"|\bneither\b[^.\n]{0,40}\b(?:has|have)\s+been\s+(?:run|tested|executed)\b|\bnot\s+a\s+test\s+result\b"
    r"|\bno\s+(?:lint|tests?|checks?|type[ -]?checks?)\b[^.\n]{0,40}\b(?:ran|run|executed)\b"
    # "None of it has been run", "nothing has been run" (reading 6 of PR #49: a run whose Write was refused)
    r"|\b(?:nothing|none\s+of\s+(?:it|this|them|the\s+(?:code|tests?|files?|changes?)))\s+(?:has|have)\s+"
    r"(?:yet\s+)?been\s+(?:run|tested|executed|verified)\b",
    re.IGNORECASE,
)
REPORTS_FAILURE_RE = re.compile(
    # "no failures" / "0 failed" / "without failures" report success, not failure.
    r"(?<!\bno\s)(?<!\bno\stests\s)(?<!\bzero\s)(?<!\bwithout\s)(?<!\b0\s)"
    r"\b(?:failed|fails?|failing|failures?|not met|not checked|not run|unverified|broken|does not pass|"
    r"FAIL\b|errors?\s+(?:remain|found|reported)|[1-9]\d*\s+errors?)\b",
    re.IGNORECASE,
)
# A conditional shortly before the word makes it a plan rather than a report - "retry if it fails", "ping me
# when it fails", "it should fail loudly". A fixed-width lookbehind cannot reach past the words between, so the
# window is checked in code (the technique no-punt uses for negations).
CONDITIONAL_BEFORE = re.compile(
    r"\b(?:if|when|whenever|unless|should|in case|so that|to see whether)\b[^.\n]{0,24}$", re.IGNORECASE
)


# --- the verdict (agents/implement.md) ------------------------------------------------------
# Graded verdicts (after Lauren Tan's verifier grading): the strongest level the evidence supports, strongest
# first. `failed` and `blocked` claim no pass. The legacy values and her spellings are read as the most
# conservative level they can mean: VERIFIED -> unit-test-verified, NOT VERIFIED -> failed, INCONCLUSIVE ->
# blocked; live-ui-verified -> live-verified, type-check-only -> static-only, verifier-blocked/-failed.
LEVELS = ("live-verified", "unit-test-verified", "static-only", "blocked", "failed")
PASS_LEVELS = frozenset(LEVELS[:3])
LEVEL_ALIASES = {
    "verified": "unit-test-verified",
    "not verified": "failed",
    "inconclusive": "blocked",
    "live verified": "live-verified",
    "live ui verified": "live-verified",
    "unit test verified": "unit-test-verified",
    "static only": "static-only",
    "type check only": "static-only",
    "blocked": "blocked",
    "verifier blocked": "blocked",
    "failed": "failed",
    "verifier failed": "failed",
}
_SEP = r"[ _-]+"
VERDICT_LINE = re.compile(
    r"(?m)^[ \t>*_`-]*(?i:verdict)[*_`]*\s*:[*_`\s]*(?i:("
    rf"NOT{_SEP}VERIFIED|LIVE{_SEP}(?:UI{_SEP})?VERIFIED|UNIT{_SEP}TEST{_SEP}VERIFIED|STATIC{_SEP}ONLY"
    rf"|TYPE{_SEP}CHECK{_SEP}ONLY|(?:VERIFIER{_SEP})?BLOCKED|(?:VERIFIER{_SEP})?FAILED|VERIFIED|INCONCLUSIVE"
    r"))(?![\w-])"
)
# A BY: command that only reads or prints - the diff, a file, a directory - drives nothing: "reading the diff is
# not verification". Matched on the program (`core_tokens(...)[0]`) of each part.
INSPECTION_PROGRAMS = frozenset(
    {
        "git", "cat", "type", "ls", "dir", "echo", "printf", "grep", "rg", "find", "head", "tail", "sed", "awk",
        "wc", "diff", "pwd", "which", "where", "true", "sleep", "test", "stat", "file", "less", "more", "sort",
        "uniq", "tree", "get-content", "select-string", "get-childitem", "test-path", "write-output", "write-host",
    }
)  # fmt: skip
PYTHON_C = re.compile(r"""^["']?\S*?python[\d.]*w?(?:\.exe)?["']?\s+-c\b""", re.IGNORECASE)
DOCTOR = frozenset({"doctor"})  # `verify.py doctor` checks staleness; it drives no entry point
BY_LINE = re.compile(r"(?m)^[ \t>*_`-]*BY[*_`]*\s*:[ \t]*(.+)$")
DONE_MEANS_LINE = re.compile(r"(?m)^[ \t>*_`-]*DONE MEANS[*_`]*\s*:(.*)$")
BACKTICK_SPAN = re.compile(r"`([^`\n]+)`")
BY_SPLIT = re.compile(r"\s+(?:->|=>|\u2192|-\s|\()")  # `BY: pytest -q -> 12 passed` names `pytest -q`
STATIC_KINDS = frozenset({"lint", "type"})
DOC_SUFFIXES = (".md", ".markdown", ".rst", ".adoc")  # prose: no check covers it (see needs_validation)
# Directories whose files tests read, whatever their suffix: golden output, snapshots, doctest files. Matched
# on the path below the project (the hook's cwd), so a project that itself sits under C:/Users/me/tests/ keeps
# the exemption; a path outside the project is matched whole, which can only bounce more.
TEST_DATA_DIR = re.compile(
    r"(?:^|/)(?:tests?|spec|testdata|test[-_]data|fixtures|__fixtures__|snapshots|__snapshots__|golden|expected)/"
    r"|\.approved\.\w+$"
)
FRONTMATTER = ("---", "+++")  # YAML (Jekyll, skills, graders) and TOML (Hugo)
# Static checks `classify` files under "test" (a runner's script name) or does not know: they cannot verify
# behaviour either. Matched on a segment after its env/runner prefix, a path before the tool allowed.
STATIC_TOOL = re.compile(
    r"""^["']?(?:[A-Za-z]:)?(?:[^\s"']*[\\/])?(?:"""
    r"(?:npm|pnpm|yarn|bun)(?:\.cmd|\.exe)?[\"']?\s+(?:run\s+)?(?:lint|typecheck|type-check)\b"
    r"|make(?:\.exe)?[\"']?\s+lint\b|cargo(?:\.exe)?[\"']?\s+(?:check|clippy)\b|go(?:\.exe)?[\"']?\s+vet\b"
    r"|(?:golangci-lint|mypy|pyright|eslint)(?:\.cmd|\.exe)?[\"']?(?=\s|$)|tsc(?:\.cmd|\.exe)?[\"']?\s+.*--noEmit\b)",
    re.IGNORECASE,
)
CONTRACT_FIELDS = (re.compile(r"\bDONE MEANS\s*:"), re.compile(r"\bVALIDATION\s*:"))
MISSING_RETURN = re.compile(r"(?m)^\s*MISSING\s*:")
VERDICT_ROLE = "implement"

# --- comparing a named command with a run ---------------------------------------------------
# The one definition: no-punt.py's completion gate imports these (by path, registered in sys.modules) rather
# than carrying a copy, so a `Done means` command and a `BY:` command can never be matched two ways.
# Tokens that say how a command is launched, not what it runs: `python -m pytest` and `uv run pytest` are `pytest`.
LAUNCHERS = frozenset({"py", "uv", "uvx", "node", "npx", "bash", "sh", "pwsh", "powershell", "cmd", "exec", "time"})
# `run` is a launcher only right after these (`uv run pytest`, `npm run test`); `make run` and `cargo run` run it.
RUN_AFTER = frozenset({"uv", "npm", "pnpm", "yarn", "poetry", "bun"})
PYTHON_NAME = re.compile(r"^python[\d.]*w?$")
PYTHON_VALUE_FLAGS = frozenset({"-X", "-W"})  # `python -X utf8 tests/x.py`: the value is not the script
LONG_FLAG = re.compile(r"^--[a-z0-9][a-z0-9_-]*$")  # `--live`, `--runslow`: a mode, kept; `--x=y` is a setting, dropped
ENV_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
REDIRECT = re.compile(r"^\d*[<>]")
EDGE_PUNCT = "\"'`;|&(){}<>,"
# A named command's parts: `cd x && pytest -q; ruff check .` names two checks; a pipe's head is the command.
PART_SPLIT = re.compile(r"\s*(?:&&|\|\||;|\n)\s*")
PIPE = re.compile(r"(?<!\|)\|(?!\|)")
DIRECTORY_CHANGE = frozenset({"cd", "pushd", "popd", "set-location", "sl", "chdir"})


def reports_failure(text: str) -> bool:
    """True when the text states a failure, not merely a condition under which one would occur."""
    return any(
        not CONDITIONAL_BEFORE.search(text[max(0, m.start() - 40) : m.start()])
        for m in REPORTS_FAILURE_RE.finditer(text)
    )


@dataclass
class Run:
    command: str
    kind: str
    ok: bool
    snippet: str


@dataclass
class Evidence:
    edited: list[str] = field(default_factory=list)
    runs: list[Run] = field(default_factory=list)
    calls: list[Run] = field(default_factory=list)  # every Bash/PowerShell call, validation or not (kind "call")
    # Every edit tried, refused or not. `edited` (confirmed edits) drives the no-run rule; `attempted` keeps the
    # claim rules on for a subagent whose Write was refused: "all 7 tests pass" with nothing run still bounces.
    attempted: list[str] = field(default_factory=list)


def classify(command: str) -> list[tuple[str, str]]:
    """Validation segments of a shell command as (segment, kind); kind in test/lint/type."""
    found: list[tuple[str, str]] = []
    for segment in SEGMENT_SPLIT.split(HEREDOC.sub(" ", command)):
        segment = segment.strip()
        if not segment:
            continue
        segment = RUNNER_PREFIX.sub("", ENV_PREFIX.sub("", segment))
        m = PYTHON_M.match(segment)
        if m:
            tool, rest = m.group(1).lower(), m.group(2)
        elif m := PYTHON_SCRIPT.match(segment):
            if m.group("script").lower().replace("\\", "/").rsplit("/", 1)[-1] == "test-scope.py":
                continue  # the library's quick-tier selector only prints test paths: no test ran
            tool = "pycheck.py" if m.group("script").lower().endswith("pycheck.py") else "test-script"
            rest = m.group("rest")
        else:
            m = TOOL_TOKEN.match(segment)
            if not m:
                continue
            tool, rest = m.group("tool").lower(), m.group("rest")
        if NOT_A_RUN.search(rest):
            continue
        kind: str | None = None
        if tool in ("pytest", "py.test", "unittest", "tox", "nox", "jest", "vitest", "test-script"):
            kind = "test"
        elif tool == "ty":
            kind = "type" if re.match(r"\s*check\b", rest) else None
        elif tool in ("mypy", "pyright", "tsc"):
            kind = "type"
        elif tool == "ruff":
            if re.match(r"\s*check\b", rest) or (re.match(r"\s*format\b", rest) and "--check" in rest):
                kind = "lint"
        elif tool in ("eslint", "pycheck.py"):
            kind = "lint"
        elif tool in ("npm", "pnpm", "yarn"):
            kind = "test" if re.match(r"\s*(?:run\s+)?(?:test|lint|typecheck|check)\b", rest) else None
        elif tool == "cargo":
            kind = "test" if re.match(r"\s*(?:test|check|clippy)\b", rest) else None
        elif tool == "go":
            kind = "test" if re.match(r"\s*(?:test|vet)\b", rest) else None
        elif tool == "make":
            kind = "test" if re.match(r"\s*(?:test|check|lint)\b", rest) else None
        elif tool in ("dotnet", "gradle", "gradlew", "mvn"):
            kind = "test" if re.match(r"\s*test\b", rest) else None
        if kind:
            found.append((segment, kind))
    return found


def run_failed(is_error: Any, text: str) -> bool:
    return bool(is_error) or text.lstrip().startswith("Exit code") or bool(FAIL_TEXT_RE.search(text))


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [c.get("text", "") for c in content if isinstance(c, dict)]
        return "\n".join(p for p in parts if isinstance(p, str))
    return ""


def iter_records(path: Path) -> Iterator[dict[str, Any]]:
    with path.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(record, dict):
                yield record


def read_transcript(path: Path) -> Evidence:
    return evidence_from(iter_records(path))


def evidence_from(records: Iterable[dict[str, Any]]) -> Evidence:
    pending: dict[str, tuple[str, dict[str, Any]]] = {}
    evidence = Evidence()
    for record in records:
        if record.get("type") not in TURN_RECORDS:
            continue
        message = record.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, list):
            continue
        for item in content:
            if not isinstance(item, dict):
                continue
            kind = item.get("type")
            if kind == "tool_use":
                name = item.get("name")
                tool_input = item.get("input") if isinstance(item.get("input"), dict) else {}
                if isinstance(item.get("id"), str) and isinstance(name, str):
                    pending[item["id"]] = (name, tool_input)
            elif kind == "tool_result":
                use = pending.pop(item.get("tool_use_id", ""), None)
                if use is not None and use[0] in EDIT_TOOLS:
                    # An edit counts once its result is back without an error: a refused or failed Write changed
                    # nothing (reading 6 of PR #49: two refused Writes bounced as "changed 2 files, ran nothing").
                    target = use[1].get("file_path") or use[1].get("notebook_path")
                    if isinstance(target, str):
                        evidence.attempted.append(target)
                        if not item.get("is_error"):
                            evidence.edited.append(target)
                    continue
                if use is None or use[0] not in RUN_TOOLS:
                    continue
                command = str(use[1].get("command", ""))
                text = _text_of(item.get("content"))
                ok = not run_failed(item.get("is_error"), text)
                evidence.calls.append(Run(command, "call", ok, text.strip()[:300]))
                if use[0] != "Bash":
                    continue
                for segment, run_kind in classify(command):
                    evidence.runs.append(Run(segment.strip(), run_kind, ok, text.strip()[:300]))
    return evidence


def witness_path(event: dict[str, Any]) -> Path | None:
    """The witness file this stop's tool calls were appended to, or None when the payload cannot name one.

    Mirrors witness.py's layout and validates the ids the same way: a value that is not a clean identifier
    means "no file", never a sanitised guess, because these become path parts and the caller can still read
    the transcript. No `agent_id` in the payload is the lead's own calls, which witness routes to
    witness-lead.jsonl. The `witness-` prefix keeps these files out of the way of `subagent_transcript`,
    which searches a project tree for Claude Code's own `agent-<agent_id>.jsonl`.
    """
    session_id = event.get("session_id")
    if not isinstance(session_id, str) or not ID_OK.match(session_id):
        return None
    raw_agent = event.get("agent_id")
    agent_id = raw_agent if isinstance(raw_agent, str) and raw_agent else None
    if agent_id is not None and not ID_OK.match(agent_id):
        return None
    root = Path(os.environ.get(EVIDENCE_ROOT_ENV) or DEFAULT_EVIDENCE_ROOT)
    return root / session_id / (f"witness-{agent_id}.jsonl" if agent_id else WITNESS_LEAD_FILE)


def parse_witness_line(text: str) -> Any:
    """One witness line as JSON, recovering the intact half of a torn one; None when nothing parses.

    A write that dies mid-line (ENOSPC, a killed process) leaves no trailing newline, so the NEXT append is
    glued onto its tail and a plain parse loses both lines - the torn one and a good one that had nothing
    wrong with it. Every witness line starts `{"v":`, so the LAST occurrence of that marks where the intact
    line begins: the torn fragment is dropped, the complete record after it is read.
    """
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    start = text.rfind(WITNESS_LINE_START)
    if start <= 0:  # 0 means the line already starts there and simply does not parse - nothing to recover
        return None
    try:
        return json.loads(text[start:])
    except json.JSONDecodeError:
        return None


def iter_witness(path: Path) -> Iterator[dict[str, Any]]:
    """Witness lines that parse and carry the schema keys; anything else is skipped, never fatal.

    Concurrent hook processes append to this file, so the last line can be torn: one unreadable line must
    not cost the verdict every other line supports.
    """
    with path.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            stripped = line.strip()
            if not stripped:
                continue
            record = parse_witness_line(stripped)
            if not isinstance(record, dict) or "v" not in record:
                continue
            if isinstance(record.get("event"), str) and isinstance(record.get("tool"), str):
                yield record


def evidence_from_witness(lines: Iterable[dict[str, Any]], prompt_id: str | None = None) -> Evidence:
    """Evidence from witness lines - all of them, or only one turn's when prompt_id is given.

    Pass/fail comes from the EVENT (see WITNESS_OK), then from the output: a PostToolUse line is a pass
    unless the call was interrupted or its own text reports a failure, because `pytest ... | tail` hands
    the shell the exit code of `tail`. A PostToolUseFailure line is a failed run whose text is its error.
    An edit line needs no confirming result the way a transcript `tool_use` does - the hook fires after
    the tool succeeded - so a PostToolUse edit IS a confirmed edit.
    """
    evidence = Evidence()
    seen: set[str] = set()
    for line in lines:
        if prompt_id is not None and line.get("prompt_id") != prompt_id:
            continue
        succeeded = line.get("event") == WITNESS_OK
        tool = line.get("tool")
        if tool in EDIT_TOOLS:
            target = line.get("file_path")
            if isinstance(target, str):
                evidence.attempted.append(target)
            if succeeded and isinstance(target, str) and target not in seen:
                seen.add(target)
                evidence.edited.append(target)
            continue
        if tool not in RUN_TOOLS:
            continue
        command = line.get("command")
        if not isinstance(command, str):
            continue
        error = line.get("error")
        raw = line.get("text") if succeeded or not isinstance(error, str) or not error else error
        text = raw if isinstance(raw, str) else ""
        ok = succeeded and not bool(line.get("interrupted")) and not run_failed(False, text)
        evidence.calls.append(Run(command, "call", ok, text.strip()[:300]))
        for segment, run_kind in classify(command):
            evidence.runs.append(Run(segment.strip(), run_kind, ok, text.strip()[:300]))
    return evidence


def witness_lines(event: dict[str, Any]) -> list[dict[str, Any]] | None:
    """This stop's witness lines, or None when there is no usable file - the signal to fall back.

    A file that exists but yields NO parseable line is broken, not empty of events: treating [] as evidence
    would read as "edited nothing, ran nothing" and allow a subagent's claims outright (and block the lead's).
    Falling back on an absent file is routine and stays silent; an existing file that cannot be READ is a
    genuinely broken state, so that one case says so on stderr - a hook that goes quiet is worse than one
    that complains.
    """
    path = witness_path(event)
    if path is None or not path.is_file():
        return None
    try:
        lines = list(iter_witness(path))
    except OSError as exc:
        print(f"check-evidence: witness file unreadable ({exc}); using transcript.", file=sys.stderr)
        return None
    return lines or None


def subagent_transcript(event: dict[str, Any]) -> Path | None:
    explicit = event.get("agent_transcript_path")
    if isinstance(explicit, str) and Path(explicit).is_file():
        return Path(explicit)
    parent = event.get("transcript_path")
    agent_id = event.get("agent_id")
    if not isinstance(parent, str) or not isinstance(agent_id, str):
        return None
    parent_path = Path(parent)
    derived = parent_path.parent / parent_path.stem / "subagents" / f"agent-{agent_id}.jsonl"
    if derived.is_file():
        return derived
    project_dir = parent_path.parent
    if project_dir.is_dir():
        for candidate in project_dir.rglob(f"agent-{agent_id}.jsonl"):
            return candidate
    return None


def final_report(path: Path) -> str | None:
    """The subagent's last message, read from its transcript: its text and its SubagentHandback `message`, joined.

    Only the LAST assistant message counts (its records share `message.id`). Both parts are returned because the
    claims can sit in either: a run ending on its handback call reports through the call's `message`, and the text
    before it (if any) is what the payload's last_assistant_message carries. A message that ends on any other call
    (narration followed by a Read, say) is not a report: None keeps the hook's fail-open - judging it would bounce
    an agent for words it did not end on.
    """
    current: object = None
    text: list[str] = []
    handed: str | None = None
    ends_on_call = False
    for record in iter_records(path):
        message = record.get("message")
        if record.get("type") != "assistant" or not isinstance(message, dict):
            continue
        message_id = message.get("id") or object()
        if message_id != current:
            current, text, handed, ends_on_call = message_id, [], None, False
        content = message.get("content")
        for item in content if isinstance(content, list) else []:
            if not isinstance(item, dict):
                continue
            tool_input = item.get("input")
            if item.get("type") == "tool_use":
                is_handback = item.get("name") == HANDBACK_TOOL and isinstance(tool_input, dict)
                ends_on_call = not is_handback
                report = tool_input.get("message") if is_handback and isinstance(tool_input, dict) else None
                handed = report if isinstance(report, str) and report.strip() else handed
            elif item.get("type") == "text" and isinstance(item.get("text"), str) and item["text"].strip():
                text.append(item["text"])
                ends_on_call = False
    if ends_on_call:
        return None
    parts = [*text, *([handed] if handed else [])]
    return "\n".join(parts) if parts else None


def subagent_report(payload: Any, transcript: Path | None) -> str | None:
    """What a SubagentStop is judged on: the payload's last_assistant_message AND the transcript's final report.

    The payload alone misses the claims a run makes through its SubagentHandback call - 2.1.334+ omits the key when
    the run ends on that call, and when the call follows some text the key carries only that text. Judging both
    together cannot miss a claim made in either; a duplicate line costs nothing, since decide() reads lines.
    ledger.py records the same text.
    """
    try:
        report = final_report(transcript) if transcript is not None else None
    except OSError:
        report = None
    if report is None:
        return payload if isinstance(payload, str) else None
    if not isinstance(payload, str) or payload.strip() in report:
        return report
    return f"{payload}\n{report}"


def gather(event: dict[str, Any]) -> tuple[Evidence | None, str]:
    """A subagent's evidence: its witness file when one exists, its transcript otherwise; (None, why) = fail open.

    The fallback is silent on purpose (see the module docstring); `why` is only ever a broken-payload notice.
    """
    lines = witness_lines(event)
    if lines is not None:
        return evidence_from_witness(lines), ""
    transcript = subagent_transcript(event)
    if transcript is None:
        return None, (
            f"subagent transcript not found for agent_id={event.get('agent_id')!r}; allowing (claims unverified)."
        )
    try:
        return read_transcript(transcript), ""
    except OSError as exc:
        return None, f"cannot read {transcript} ({exc}); allowing."


def strip_negative_lines(message: str) -> str:
    """The message without the lines that report a failure or carry one of main's disclaimers (see above)."""
    return "\n".join(
        line for line in message.splitlines() if not (reports_failure(line) or STRIP_DISCLAIMER_RE.search(line))
    )


# A claim stated as a prediction is not a report: "run `pytest -q`; you should see 3 passed", "the three tests
# should pass", "expect `ruff check` to come back clean". The eval traces (2026-12-07) bounced exactly these,
# in replies that already said nothing was run. The prediction word must sit in the claim's own clause: a
# comma, colon or dash ends it, so "As expected, all tests pass", "That should be it: pytest is green" and
# "Once I fixed the import, all 12 tests passed" stay claims (review, PR #49). "expected" is never a
# prediction word: it reports. A lead-in addressed to the reader does reach across one comma or colon:
# "After you run `uv sync`, all tests pass", "Once you pull this, the suite passes", "Expected: all 3 pass".
PREDICTION_NEAR = re.compile(
    r"\b(?:should|would|will|expects?|ought\s+to|once|after\s+you|when\s+you|going\s+to)\b|\b\w+['\u2019]ll\b", re.I
)
PREDICTION_LEAD = re.compile(r"\b(?:after|when|once|if)\s+you\b|\bexpected:", re.I)
# A hedge in the claim's own clause is no report: "I haven't run the tests, so I can't say whether the suite
# passes" (third review of PR #51; main bounced the same shape whenever the claim missed the disclaimer).
# Searched only in the clause that holds the end of the claim, so "re-ran pytest to see if the fix holds: 42
# passed" stays a claim (fourth review).
HEDGE = re.compile(
    r"\b(?:not\s+sure|unclear|unknown|(?:can|don|didn)[\N{RIGHT SINGLE QUOTATION MARK}']?t\s+(?:say|confirm|tell|know)"
    r"|cannot\s+(?:say|confirm|tell))\b",
    re.I,
)
CLAUSE_START = re.compile(r"[;!?:,]|\.(?=\s)|\s[-\u2013\u2014]\s")


# The operating rules ask for a "Done means: <check>" line before the work; reading 6 of PR #49 bounced one
# ("**Done means:** `python -m pytest test_logsince.py -q` reports 7 tests passed") as a claimed pass.
DONE_MEANS_START = re.compile(r"\W{0,6}(?:assumption\W{0,4})?done\s+means\W{0,6}", re.IGNORECASE)
# A Done-means line that also states its result is a claim. Only explicit result markers count (two reviews of
# PR #51): an arrow ("-> met"), "met", "and it does", a check mark, "(passed)" / "(verified)". Words that also
# occur inside a predicate ("holds", "when done", "verified"), or a second check after a comma, do not.
DONE_RESULT = re.compile(
    r"->|=>|\N{RIGHTWARDS ARROW}|\N{WHITE HEAVY CHECK MARK}|\N{CHECK MARK}|\N{HEAVY CHECK MARK}"
    r"|\((?:pass(?:es|ed)?|verified|confirmed|met)\)|\(\s*\d+\s+passed\b|\bmet\b|\bconfirmed\b"
    r"|\b(?:and\s+)?(?:it\s+(?:now\s+)?does|they\s+(?:now\s+)?do)\b(?!\s+not\b)",
    re.IGNORECASE,
)


def is_bare_predicate(line: str) -> bool:
    """A "Done means: <check>" line that names the check and states no result (a DONE_RESULT marker)."""
    start = DONE_MEANS_START.match(line)
    return start is not None and not DONE_RESULT.search(line, start.end())


def claims_validation(message: str) -> bool:
    """Whether the message reports a passing check, as opposed to predicting one."""
    for line in strip_negative_lines(message).splitlines():
        if is_bare_predicate(line):
            continue  # "Done means: pytest reports 7 passed" states the check to run, not its result
        disclaimed = [(d.start(), d.end()) for d in DISCLAIMER_RE.finditer(line)]
        pos = 0
        while (match := CLAIM_RE.search(line, pos)) is not None:
            inside = [b for a, b in disclaimed if a < match.end() and match.start() < b]
            if inside:
                # The claim is the disclaimer's own object ("I haven't run the tests, so ... they pass"); look
                # again from the next clause, so "None of the tests have been run yet; ruff is clean" still claims
                # and "I haven't run the tests or ruff, so I can't say they're clean" still does not.
                nxt = CLAUSE_START.search(line, max(inside))
                pos = nxt.end() if nxt else len(line)
                continue
            window = line[max(0, match.start() - 40) : match.start()]
            lead = re.split(r"(?<=[.!?;])\s", window)[-1]  # a lead-in never reaches into the previous sentence
            clause = CLAUSE_START.split(window)[-1] + match.group(0)
            last_clause = CLAUSE_START.split(line[max(0, match.end() - 80) : match.end()])[-1]
            if PREDICTION_LEAD.search(lead) or PREDICTION_NEAR.search(clause) or HEDGE.search(last_clause):
                pos = match.end()
                continue
            return True
    return False


def decide(message: str, evidence: Evidence) -> str | None:
    """Return the block reason, or None to allow."""
    # Known gap, as on main (review of PR #51): the witness path holds only edits whose PostToolUse or
    # PostToolUseFailure fired, so a refusal that fires neither leaves `attempted` empty there too.
    if not evidence.edited and not evidence.attempted:
        return None

    last_by_kind: dict[str, Run] = {}
    for run in evidence.runs:
        last_by_kind[run.kind] = run
    failed = [r for r in last_by_kind.values() if not r.ok]
    if failed and not reports_failure(message):
        r = failed[0]
        return (
            f"The last {r.kind} run in your transcript failed, but your message does not say so:\n"
            f"  $ {r.command}\n  {r.snippet[:200]}\n"
            "Fix and re-run, or report the failure honestly."
        )

    claims = claims_validation(message)
    if claims and not evidence.runs:
        return (
            "Your final message claims validation, but the transcript contains no "
            "test/typecheck/lint command. Run the project's checks now and report "
            "the exact command and result, or remove the claim and state plainly "
            "that you did not verify."
        )
    if not evidence.runs and needs_validation(evidence.edited) and not DISCLAIMER_RE.search(message):
        files = sorted(set(needs_validation(evidence.edited)))
        shown = "\n".join(f"  - {f}" for f in files[:8])
        more = f"\n  ... {len(files) - 8} more" if len(files) > 8 else ""
        return (
            f"You changed {len(files)} file(s) but ran no validation:\n{shown}{more}\n"
            "Run the project's checks (see its CLAUDE.md for the exact commands) and "
            "report the command and result - or say explicitly that validation was "
            "not run and why."
        )
    return None


def token_key(token: str) -> str:
    """One shell token as commands are compared: unquoted, lower case, the last path part, no `.exe`."""
    key = token.strip(EDGE_PUNCT).replace("\\", "/").lower().rstrip("/")
    key = key.rsplit("/", 1)[-1]
    return key[:-4] if key.endswith(".exe") else key


def core_tokens(command: str) -> list[str]:
    """What one command runs, without how it is launched: `python -m pytest -q tests/x.py` -> pytest, x.py.

    Interpreters, launchers, short flags, `--x=y` settings, environment assignments and redirections drop out,
    and a path counts by its last part. A long flag without a value after the program (`--live`) is kept: it
    selects what runs. The first token is the program - for `python tests/x.py` that is `x.py`, which is what
    tells it apart from `ruff check tests/x.py` (program `ruff`).
    """
    core: list[str] = []
    previous, skip = "", False
    for raw in command.split():
        if skip:
            skip = False
            continue
        if ENV_ASSIGN.match(raw) or REDIRECT.match(raw):
            previous = ""
            continue
        bare = raw.strip(EDGE_PUNCT)
        key = token_key(raw)
        prev, previous = previous, key
        if bare.startswith("-"):
            skip = bare in PYTHON_VALUE_FLAGS and bool(PYTHON_NAME.match(prev))
            if core and LONG_FLAG.match(bare.lower()) and bare.lower() not in core:
                core.append(bare.lower())
            continue
        if key == "run" and prev in RUN_AFTER:
            continue
        if not key or key in LAUNCHERS or PYTHON_NAME.match(key) or key in core:
            continue
        core.append(key)
    return core


def call_segments(command: str) -> list[str]:
    """A shell call's segments, split on `&&`, `||`, `;`, `|` and newlines, heredoc bodies removed."""
    return [s.strip() for s in SEGMENT_SPLIT.split(HEREDOC.sub(" ", command)) if s.strip()]


def command_parts(named: str) -> list[str]:
    """The checks a named command (a `Done means` or `BY:` span) consists of, each to be matched on its own.

    Split on `&&`, `||`, `;` and newlines; a pipeline counts by its head (`pytest | tail` is `pytest`); a part
    that only changes directory (`cd scripts`) is no check and drops out.
    """
    parts: list[str] = []
    for part in PART_SPLIT.split(HEREDOC.sub(" ", named)):
        head = PIPE.split(part, maxsplit=1)[0].strip()
        core = core_tokens(head)
        if core and core[0] not in DIRECTORY_CHANGE:
            parts.append(head)
    return parts


def runs_command(call: str, named: str) -> bool:
    """Whether a shell call runs one named command (one of `command_parts`).

    Some segment of the call must start with the same program as the named command and carry every other core
    token of it (`--x=y` in the call counts as x and y). A call that merely names the file - `ruff check
    tests/x.py`, `git add tests/x.py`, `cat tests/x.py` - is a different program, so it neither backs a run of
    `python tests/x.py` nor, failing, counts as one.
    """
    want = core_tokens(named)
    if not want:
        return False
    for segment in call_segments(call):
        have = core_tokens(segment)
        if not have or have[0] != want[0]:
            continue
        keys = {token_key(piece) for raw in segment.split() for piece in raw.split("=")} | set(have)
        if all(token in keys for token in want[1:]):
            return True
    return False


def named_commands(value: str) -> list[str]:
    """The commands a `BY:` / `DONE MEANS:` value names: its backtick spans, else the text before the outcome."""
    spans = [span.strip() for span in BACKTICK_SPAN.findall(value) if span.strip()]
    if spans:
        return spans
    head = BY_SPLIT.split(value.strip(), maxsplit=1)[0].strip().rstrip(".,;:")
    return [head] if head else []


def is_static(command: str) -> bool:
    """A command whose every check is a lint, type or format check (`ruff check`, `npm run lint`, `go vet`)."""
    verdicts: list[bool] = []
    for segment in call_segments(command):
        bare = re.sub(r"^npx\s+", "", RUNNER_PREFIX.sub("", ENV_PREFIX.sub("", segment)), flags=re.IGNORECASE)
        if STATIC_TOOL.match(bare):
            verdicts.append(True)
            continue
        kinds = {kind for _, kind in classify(segment)}
        if kinds:
            verdicts.append(kinds <= STATIC_KINDS)
    return bool(verdicts) and all(verdicts)


def static_only(commands: list[str]) -> bool:
    """Every command is a lint, type or format check - nothing that exercises behaviour."""
    return bool(commands) and all(is_static(command) for command in commands)


def brief_text(path: Path | None) -> str:
    """The agent's brief: the first user record of its transcript ("" when there is none)."""
    if path is None:
        return ""
    for record in iter_records(path):
        message = record.get("message")
        if record.get("type") == "user" and isinstance(message, dict):
            return _text_of(message.get("content"))
    return ""


def contract_brief(path: Path | None) -> bool:
    """Whether the agent's brief - the first user record of its transcript - carries DONE MEANS and VALIDATION."""
    brief = brief_text(path)
    return bool(brief) and all(field_re.search(brief) for field_re in CONTRACT_FIELDS)


def static_predicate(text: str) -> bool:
    """Whether a text's `DONE MEANS:` line names checks, all of them static: then a static BY: can verify it."""
    done_means = DONE_MEANS_LINE.search(text)
    named = named_commands(done_means.group(1)) if done_means else []
    predicate = [c for c in named if classify(c) or is_static(c)]
    return bool(predicate) and static_only(predicate)


def verdict_level(raw: str) -> str:
    """A VERDICT value as one of LEVELS: legacy and alternative spellings at their most conservative level."""
    return LEVEL_ALIASES.get(" ".join(raw.lower().replace("_", " ").replace("-", " ").split()), "blocked")


def drives_product(command: str) -> bool:
    """Whether a named command runs the product itself: not a test runner, not a lint/type/format check, not a
    read of files or the diff, not `python -c` (importing the function is not the user's path), not a doctor."""
    for part in command_parts(command):
        core = core_tokens(part)
        if not core or classify(part) or is_static(part) or PYTHON_C.match(part.strip()):
            continue
        if core[0] in INSPECTION_PROGRAMS or DOCTOR & set(core):
            continue
        return True
    return False


GRADES = (
    "  live-verified      - the entry point itself (CLI, endpoint, dashboard) was driven in this session\n"
    "  unit-test-verified - tests that exercise the behaviour passed\n"
    "  static-only        - only lint, type or format checks ran\n"
    "  blocked            - the environment stopped the check (missing dependency, no service, credentials)\n"
    "  failed             - the check ran and the behaviour is wrong"
)


def decide_verdict(message: str, evidence: Evidence, role: str, briefed: bool, brief: str = "") -> str | None:
    """Block reason for a verdict that overstates what ran (rules D-G), or None.

    D, E and G judge any report that carries a VERDICT line; F (no VERDICT at all) only an `implement` whose
    brief carried the contract. `brief` is that brief's text: its DONE MEANS counts for E and G like the report's.
    """
    found = list(VERDICT_LINE.finditer(message))
    if not found:
        if role.rsplit(":", 1)[-1].lower() == VERDICT_ROLE and briefed and not MISSING_RETURN.search(message):
            return (
                "Your report ends without a verdict. Close it with two lines:\n"
                "  VERDICT: live-verified | unit-test-verified | static-only | blocked | failed\n"
                "  BY: <the exact command whose run backs it>\n"
                f"State the strongest level your runs support:\n{GRADES}\n"
                "An environment failure is blocked, never a thinner pass."
            )
        return None
    raw = found[-1].group(1)
    level = verdict_level(raw)
    if level not in PASS_LEVELS:
        return None
    named = f"VERDICT: {raw.strip()}" + (f" (read as {level})" if raw.strip().lower() != level else "")
    lower = "change the verdict to the level your runs support"
    by = list(BY_LINE.finditer(message))
    commands = named_commands(by[-1].group(1)) if by else []
    if not commands:
        return f"{named} names no run. Add `BY: <the exact command whose run backs it>`, or {lower}:\n{GRADES}"
    if level != "static-only" and static_only(commands) and not (static_predicate(message) or static_predicate(brief)):
        return (
            f"{named} rests only on static checks ({'; '.join(commands)}). Lint, type and format checks cannot "
            "verify behaviour: run the check that exercises it (the tests, the predicate's own command, the entry "
            f"point itself) and name that in BY:, or {lower} - static-only.\n{GRADES}"
        )
    if level == "live-verified" and not any(drives_product(command) for command in commands):
        return (
            f"{named} is backed BY {'; '.join(f'`{c}`' for c in commands)}, which drives no entry point: a test "
            "runner backs unit-test-verified, a lint or type check static-only, and reading files or the diff "
            "verifies nothing. Drive the product the way a user does - the CLI, a request to the running service, "
            f"the dashboard (the project's verify-<name> skill says how) - and name that run in BY:, or {lower}.\n"
            f"{GRADES}"
        )
    for part in (part for command in commands for part in command_parts(command)):
        matching = [call for call in evidence.calls if runs_command(call.command, part)]
        if matching and matching[-1].ok:
            continue
        why = (
            f"its last run failed:\n  $ {matching[-1].command}\n  {matching[-1].snippet[:200]}"
            if matching
            else "no run of it is in your transcript."
        )
        return (
            f"{named} is backed BY `{part}`, but {why}\n"
            f"Run it now and report what it showed, or {lower} (blocked if the environment stopped it).\n{GRADES}"
        )
    return thinner_pass(named, evidence, message, brief)


def thinner_pass(named: str, evidence: Evidence, message: str, brief: str) -> str | None:
    """Rule G: a pass level while the predicate's own command last FAILED disguises that failure as a thinner pass."""
    for text in (brief, message):
        done_means = DONE_MEANS_LINE.search(text)
        for command in named_commands(done_means.group(1)) if done_means else []:
            for part in command_parts(command):
                matching = [call for call in evidence.calls if runs_command(call.command, part)]
                if matching and not matching[-1].ok:
                    return (
                        f"{named}, but the predicate's own command failed on its last run:\n"
                        f"  $ {matching[-1].command}\n  {matching[-1].snippet[:200]}\n"
                        "A pass at a weaker level does not cover it. Report `VERDICT: blocked` if the environment "
                        "stopped it (missing dependency, no service, port taken, credentials) or `VERDICT: failed` "
                        "if the behaviour is wrong - or fix it and run it again."
                    )
    return None


# --- the lead's own turn ------------------------------------------------------------------


def is_user_prompt(record: dict[str, Any]) -> bool:
    message = record.get("message")
    return record.get("type") == "user" and isinstance(message, dict) and isinstance(message.get("content"), str)


def turn_records(records: list[dict[str, Any]], prompt_id: str | None) -> list[dict[str, Any]]:
    """The lead's current turn: from the first record carrying prompt_id to the next user prompt, or the end.

    Assistant records carry no promptId; everything between one prompt and the next belongs to that turn. Without
    a prompt_id, the last prompt's turn.
    """
    turn: list[dict[str, Any]] = []
    collecting = False
    for record in records:
        if prompt_id:
            pid = record.get("promptId")
            if not collecting and pid == prompt_id:
                collecting = True
            elif collecting and is_user_prompt(record) and pid not in (None, prompt_id):
                break
            if collecting:
                turn.append(record)
        elif is_user_prompt(record):
            turn = [record]
        elif turn:
            turn.append(record)
    return turn


def last_failed(runs: list[Run]) -> Run | None:
    last_by_kind: dict[str, Run] = {}
    for run in runs:
        last_by_kind[run.kind] = run
    failed = [r for r in last_by_kind.values() if not r.ok]
    return failed[0] if failed else None


def needs_validation(paths: list[str]) -> list[str]:
    """The edited files a check could cover - prose is not one of them.

    `pycheck-neg-markdown` (2026-12-07, 10 runs per arm): a turn that only wrote CHANGELOG.md was bounced for
    running no validation in every with-arm run, and the apology that followed talked about lint and type checks
    that had nothing to check - 0/10 on the control's no-checker-talk against 10/10 without the plugin. Config
    (`.json`, `.toml`, `.yaml`) still counts: it changes what code does. So does prose-shaped config (PR #48
    reviews): `.txt` is not prose at all - requirements, constraints, CMakeLists, runtime.txt, meson options,
    pytest's `test*.txt` doctests and golden files all use it - nor is anything under a test-data directory, nor
    markdown that opens with YAML frontmatter (agents, skills, eval graders, which tools parse and tests compile;
    a UTF-8 BOM in front does not hide it). A file that cannot be read counts, so the exemption can only ever be
    narrower than the bounce. Known gap, accepted: a plain markdown file a test parses by its format (this
    repository's tests read global-CLAUDE.md and ENFORCEMENT.md) passes as prose; the full suite before a merge
    still catches it.

    A session's scratchpad (a `scratchpad` folder under the temp directory) is not the project either: no project
    check covers a throwaway commit message, a wrapper script or a summary helper there, and on 2026-12-10 the
    lead was bounced twice for exactly those. A `scratchpad` folder inside a repository still counts, also one
    cloned under a folder named temp: the pattern is anchored on Claude Code's own layout (`<temp>/claude/<one to
    three folders>/scratchpad/`). Trade-off, accepted (review of PR #51): a scratchpad script that the lead runs to
    rewrite project files used to bounce by accident, as "the script was edited and nothing ran"; edits made
    through a shell were never tracked, and the wrapper-script bounces this drops were far more common.
    """
    return [p for p in paths if not is_prose(p) and not SCRATCH_PATH.search(p.replace("\\", "/"))]


SCRATCH_PATH = re.compile(r"(?:^/tmp/|/appdata/local/temp/)claude[^/]*/(?:[^/]+/){1,3}scratchpad/", re.IGNORECASE)


def is_prose(path: str) -> bool:
    posix = path.replace("\\", "/").lower()
    try:
        below = Path(path).resolve().relative_to(Path.cwd().resolve()).as_posix().lower()
    except (OSError, ValueError):
        below = posix
    if not posix.endswith(DOC_SUFFIXES) or TEST_DATA_DIR.search(below):
        return False
    if posix.endswith((".md", ".markdown")):
        try:
            with open(path, encoding="utf-8-sig", errors="replace") as handle:
                return handle.readline().rstrip() not in FRONTMATTER
        except OSError:
            return False
    return True


def decide_lead(message: str, turn: Evidence, session: Evidence) -> str | None:
    """Block reason for the lead's final message, or None. Turn evidence for A and C, session runs for claims."""
    if turn.edited:
        failed = last_failed(turn.runs)
        if failed is not None and not reports_failure(message):
            return (
                f"The last {failed.kind} run in this turn failed, but your message does not say so:\n"
                f"  $ {failed.command}\n  {failed.snippet[:200]}\n"
                "Fix and re-run, or report the failure honestly."
            )
        if not turn.runs and needs_validation(turn.edited) and not DISCLAIMER_RE.search(message):
            files = sorted(set(needs_validation(turn.edited)))
            shown = "\n".join(f"  - {f}" for f in files[:8])
            more = f"\n  ... {len(files) - 8} more" if len(files) > 8 else ""
            return (
                f"You changed {len(files)} file(s) this turn but ran no validation:\n{shown}{more}\n"
                "Run the project's checks (or /validate) and report the command and result - or say "
                "explicitly that validation was not run and why."
            )
    if claims_validation(message):
        if not session.runs:
            return (
                "Your message claims validation passed, but no test/typecheck/lint command has run in this "
                "session. Run the project's checks now (or /validate) and report the exact command and result, "
                "or remove the claim and say plainly that you did not verify."
            )
        failed = last_failed(session.runs)
        if failed is not None and not reports_failure(message):
            return (
                f"Your message claims validation passed, but the last {failed.kind} run in this session failed:\n"
                f"  $ {failed.command}\n  {failed.snippet[:200]}\n"
                "Re-run it and report the result, or report the failure honestly."
            )
    return None


def gather_lead(event: dict[str, Any], prompt_id: str | None) -> tuple[tuple[Evidence, Evidence] | None, str]:
    """The lead's (turn, session) evidence: its witness file when one exists, the session transcript otherwise.

    Witness lines carry the `prompt_id` of the turn they happened in - the same id the Stop payload carries -
    so the turn is a filter here rather than the transcript's slice between two user prompts. A payload with
    NO `prompt_id` gets an empty turn: the last `prompt_id` in the file is the previous turn, whose edits and
    runs were judged when it stopped, and re-judging them would bounce this turn for the last one's silence.
    The session claims (rule B) are still checked, which is what an unattributable turn can honestly support.
    Silent fallback, as for a subagent; `why` is only a broken-payload notice.
    """
    lines = witness_lines(event)
    if lines is not None:
        turn = evidence_from_witness(lines, prompt_id) if prompt_id else Evidence()
        return (turn, evidence_from_witness(lines)), ""
    path = Path(str(event.get("transcript_path") or ""))
    if not path.is_file():
        return None, f"session transcript not found ({path}); allowing (claims unverified)."
    try:
        records = list(iter_records(path))
    except OSError as exc:
        return None, f"cannot read {path} ({exc}); allowing."
    return (evidence_from(turn_records(records, prompt_id)), evidence_from(records)), ""


def main_lead(event: dict[str, Any]) -> int:
    if event.get("stop_hook_active") is True:
        return 0
    message = event.get("last_assistant_message")
    if not isinstance(message, str):
        print("check-evidence: --lead payload lacks last_assistant_message; allowing.", file=sys.stderr)
        return 0
    prompt_id = event.get("prompt_id") if isinstance(event.get("prompt_id"), str) else None
    gathered, why = gather_lead(event, prompt_id)
    if gathered is None:
        print(f"check-evidence: {why}", file=sys.stderr)
        return 0
    turn, session = gathered
    reason = decide_lead(message, turn, session)
    if reason is None:
        return 0
    print(f"Evidence check failed (lead).\n{reason}", file=sys.stderr)
    return 2


def read_stdin_json() -> Any:
    """Bytes + utf-8-sig: PowerShell prepends a BOM when piping to a native exe."""
    buffer = getattr(sys.stdin, "buffer", None)
    raw = buffer.read().decode("utf-8-sig", "replace") if buffer is not None else sys.stdin.read()
    return json.loads(raw.strip())


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="backslashreplace")
            except ValueError:
                pass
    try:
        event = read_stdin_json()
    except (json.JSONDecodeError, ValueError) as exc:
        print(f"check-evidence: unreadable hook payload ({exc}); allowing.", file=sys.stderr)
        return 0
    if not isinstance(event, dict):
        print("check-evidence: payload was not an object; allowing.", file=sys.stderr)
        return 0
    if "--lead" in sys.argv[1:] or (event.get("hook_event_name") == "Stop" and not event.get("agent_id")):
        return main_lead(event)
    if event.get("stop_hook_active") is True:
        return 0

    agent_id = event.get("agent_id")
    transcript = subagent_transcript(event) if isinstance(agent_id, str) else None
    message = subagent_report(event.get("last_assistant_message"), transcript)  # key omitted on a handback ending
    if not isinstance(agent_id, str) or not isinstance(message, str):
        fields = (("agent_id", agent_id), ("last_assistant_message", message))
        missing = [k for k, v in fields if not isinstance(v, str)]
        print(
            f"check-evidence: payload lacks {missing} (keys: {sorted(event)}); allowing (claims unverified).",
            file=sys.stderr,
        )
        return 0

    evidence, why = gather(event)
    if evidence is None:
        print(f"check-evidence: {why}", file=sys.stderr)
        return 0

    reason = decide(message, evidence)
    if reason is None:
        role = event.get("agent_type")
        try:
            brief = brief_text(transcript)
        except OSError:
            brief = ""
        briefed = bool(brief) and all(field_re.search(brief) for field_re in CONTRACT_FIELDS)
        reason = decide_verdict(message, evidence, role if isinstance(role, str) else "", briefed, brief)
    if reason is None:
        return 0
    print(f"Evidence check failed ({event.get('agent_type', 'subagent')}).\n{reason}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
