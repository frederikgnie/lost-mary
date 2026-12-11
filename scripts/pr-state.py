#!/usr/bin/env python3
"""pr-state: a pull request's review, recorded against its patch, so any session can merge it.

Why this exists
---------------
guard-shared-checkouts holds back a `gh pr merge` until a `review` agent has run in
the SAME session, and the auto-mode allow rule covers only a PR the session opened.
So when one session finished and reviewed a PR and another session was asked to
consolidate it, the second one could not merge: its transcript holds no review.
Reviewing again costs a full review per hand-over; the first review is evidence
that only lived in the first session's transcript.

This records it where every session can read it: one line per stamp in
`<state>/reviews.jsonl` (`$LOST_MARY_STATE_DIR`, else
`~/.claude/agent-library/state`), naming the repository, the PR number, the
head commit the review covered and that head's patch. A merge of that PR passes
the guard - and the guard tells auto mode it may run, pinned to the PR's head -
while the PR still carries the reviewed patch.

A verdict covers a patch, not a SHA (Lauren Tan's pstack, "Shipping"). The
patch is GitHub's diff of the head against its merge base with the PR's base
(`gh api repos/<r>/compare/<base>...<head>`, the same source at stamp and merge
time). A stamp records its `git patch-id --verbatim` and, per file, the sha1 of
that file's part of the diff, byte for byte, without what a rebase moves: the
`index` line's blob ids, a
rename's similarity percentage and the hunk headers. Hunk positions are not
compared, as `git patch-id` does not: an identical hunk moved to another place
with the same context keeps the stamp. A rebase that
leaves that diff unchanged keeps the stamp - the patch was reviewed, not the
base it now sits on: what landed on the base meanwhile is that base's own
reviewed work, and CI runs on the merged result. The patch is what was
reviewed, not the commits that carry it: a force-push of the same net diff in
other commits (other messages, a change made and undone) keeps the stamp, and
only a squash merge leaves those commits out of the base. Any change voids it, and the
guard's refusal names the files that moved, so only those are reviewed again.
Whitespace and line endings count (indentation is code in Python and YAML; a
CRLF script fails under bash). A file that changed only in prose voids the stamp
too - in this library the markdown is the agents' behaviour (roles, skills,
global-CLAUDE.md), so "docs-only" is no lesser change; the refusal lists the
moved file and its re-review is cheap. No patch - gh failing or out of time, a
diff whose file count differs from gh's `changedFiles` (cut short) or comes
without one, a binary file (the diff shows none of its bytes, and GitHub's
abbreviated blob ids are no hash of them) - means the stamp covers its exact
head only, as before patches were recorded.

Gate loosening - the light version. A PR the reviewer found to loosen a gate (a
hook that allows more, a permission or allowlist entry, a row gone from
ENFORCEMENT.md) is labelled `loosens-gate`, and its body carries a `## Loosens a
gate` section naming the replay or test run that shows what it now allows, and
what it showed. The guard holds the merge of a labelled PR until that section is
there, reading both from the `gh pr view` answer it already asks for - no call of
its own; a merge naming no PR number (the branch's PR) asks gh which PR it
is for that check alone. pstack's second step, a countersign from another session, is not built:
`replay-merges.py` replays with gh off, so it cannot show one merge a
countersign would have caught that a single review missed, and none of main's
191 commits is a revert (2026-12-10) - no loosening is on record that one
review let through. Build it when one is. In the repositories GATE_REPOS names (this library) a
stamp whose diff touches a gate surface (gate_hits(), a heuristic) says so in
its output, naming the label and the section - a warning, never a hold.

  python pr-state.py reviewed <n> [-R owner/repo] [--tests quick|full|none]
      Stamp PR <n> as reviewed at its current head and patch. Run it in the PR
      branch's worktree, after the review's findings are fixed and pushed: the
      local HEAD must be the PR's head and no tracked file may be changed, so the
      stamp names the tree the session reviewed. The guard lets this command run
      only in a session that spawned `review` since its last merge of another PR -
      the same evidence a merge needs. `--tests` says which tier ran
      (informational).
  python pr-state.py status <n> [-R owner/repo]
      The PR's head, base, review stamp, gate state and whether its base is a
      merged branch.
  python pr-state.py show [-R owner/repo] [--limit N]
      The latest stamp per PR, newest first.

A merged base. A PR whose base is a feature branch that was itself merged lands
its commits on a branch nothing will merge again - they never reach main.
stale_branch() names one: a PR from it (same repository, not a fork) MERGED,
none OPEN, and its tip - the local `origin/<b>` ref in a clone of that
repository - is still the head that merged. A branch that took commits after
its merge is in use; without a clone to read the tip from nothing is judged.
origin/HEAD's branch, long-lived names (main, master, develop, dev, trunk,
staging, qa, integration, release-*, hotfix-*) and any branch the caller passes
as `keep` (the guard's `homes`) are never stale. The guard holds such a merge
and `gh pr create --base <that branch>`. A stamp also names the base it was
reviewed against; a retargeted PR needs a new one.

gh is the only source of a PR's head and base. Without it (missing, failing, the
wrong account active, or LOST_MARY_NO_GH=1) nothing is recorded and nothing is
looked up: the guard falls back to the session's own review. Exit 0 on success,
1 when gh or git cannot answer, 2 on a refused stamp or bad arguments.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

STATE_ENV = "LOST_MARY_STATE_DIR"
NO_GH_ENV = "LOST_MARY_NO_GH"
GH_CMD_ENV = "LOST_MARY_GH"  # the gh command, shlex-split (tests point it at a fake)
RECORDS = "reviews.jsonl"
GH_TIMEOUT = 8.0
DEADLINE: float | None = None  # time.monotonic() by which every gh / git call must end (the guard sets it)
NOTES: list[str] = []  # why a lookup came back empty when that was not "no such thing" - the guard prints them
TIERS = ("quick", "full", "none")
LONG_LIVED = re.compile(r"(?:main|master|develop|dev|trunk|staging|qa|integration|(?:release|hotfix)[/-].+)", re.I)
PR_URL = re.compile(r"github\.com/([^/\s]+/[^/\s]+)/pull/(\d+)")
SHA = re.compile(r"[0-9a-f]{40}")
GATE_LABEL = "loosens-gate"
GATE_REPOS_ENV = "LOST_MARY_GATE_REPOS"  # comma list of repositories (owner/name or name) gate_hits() reads
GATE_REPOS = ("lost-mary",)
EVIDENCE = re.compile(r"\b(?:replay|test)", re.I)  # what a loosening's evidence must name
EVIDENCE_HEADING = re.compile(r"^#{1,6}\s*Loosens a gate\b[^\n]*$", re.I | re.M)


@dataclass(frozen=True)
class Pr:
    repo: str  # owner/repo, lower case
    number: str
    head: str
    branch: str
    base: str
    state: str  # OPEN | MERGED | CLOSED
    url: str
    labels: tuple[str, ...] = ()
    body: str = ""
    files: int | None = None  # gh's changedFiles: how many files the PR's diff has


@dataclass(frozen=True)
class Patch:
    id: str  # `git patch-id --verbatim` of the whole diff
    files: dict[str, str]  # path -> that file's own id (file_id())
    hits: tuple[str, ...]  # gate_hits(): the gate surfaces it touches, in a repository GATE_REPOS names


def state_dir() -> Path:
    return Path(os.environ.get(STATE_ENV) or Path.home() / ".claude" / "agent-library" / "state")


def records_path() -> Path:
    return state_dir() / RECORDS


def time_left(cap: float) -> float:
    """Seconds the next call may take: `cap`, or less when DEADLINE is near. 0 or below means do not start."""
    return cap if DEADLINE is None else min(cap, DEADLINE - time.monotonic())


def gh_json(args: list[str], cwd: str | None = None) -> Any:
    """gh's JSON output, or None when gh is off, missing, failing or slow."""
    out = gh_bytes(args, cwd)
    if out is None:
        return None
    try:
        return json.loads(out.decode("utf-8", "replace"))
    except json.JSONDecodeError:
        return None


def gh_bytes(args: list[str], cwd: str | None = None) -> bytes | None:
    """gh's output as bytes, untouched - a diff's line endings are part of the patch - or None when gh is off,
    missing, failing or slow."""
    left = time_left(GH_TIMEOUT)
    if os.environ.get(NO_GH_ENV) == "1":
        return None
    if left <= 0:
        NOTES.append(f"the gh time budget was spent before `gh {' '.join(args[:2])}` - that check was skipped")
        return None
    try:
        done = subprocess.run(
            [*(shlex.split(os.environ.get(GH_CMD_ENV, "")) or ["gh"]), *args],
            cwd=cwd or None,
            capture_output=True,
            timeout=left,
        )
    except subprocess.TimeoutExpired:
        NOTES.append(f"`gh {' '.join(args[:2])}` ran out of time ({left:.1f} s) - that check was skipped")
        return None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if done.returncode != 0:
        return None
    return done.stdout


GH: Callable[[list[str], str | None], Any] = gh_json  # tests replace this
GH_DIFF: Callable[[list[str], str | None], bytes | None] = gh_bytes  # and this


def drain_notes() -> list[str]:
    """The notes gathered since the last call, each once."""
    notes = list(dict.fromkeys(NOTES))
    NOTES.clear()
    return notes


def view(number: str, repo: str | None = None, cwd: str | None = None) -> Pr | None:
    """PR `number` (of `repo`, else of the repository gh finds from `cwd`), or None when gh cannot say. `number`
    may also be a branch name, or "" for the PR of the branch checked out in `cwd`."""
    fields = "number,url,headRefOid,headRefName,baseRefName,state,labels,body,changedFiles"
    args = ["pr", "view", *([number] if number else []), "--json", fields]
    data = GH([*args, "-R", repo] if repo else args, cwd)
    if not isinstance(data, dict):
        return None
    url = str(data.get("url") or "")
    found = PR_URL.search(url)
    head = str(data.get("headRefOid") or "").lower()
    if not found or not SHA.fullmatch(head):
        return None
    labels = data.get("labels")
    changed = data.get("changedFiles")
    return Pr(
        found.group(1).lower(),
        found.group(2),
        head,
        str(data.get("headRefName") or ""),
        str(data.get("baseRefName") or ""),
        str(data.get("state") or "").upper(),
        url,
        tuple(str(x.get("name") or "") for x in labels if isinstance(x, dict)) if isinstance(labels, list) else (),
        str(data.get("body") or ""),
        changed if isinstance(changed, int) and not isinstance(changed, bool) else None,
    )


# The patch: GitHub's diff of the head against its merge base, the same source at stamp and at merge time, as
# bytes from end to end - CRLF against LF, or one invalid byte against another, is a change.
FILE_HEADER = re.compile(r'^diff --git "?a/(.*?)"? "?b/(.*?)"?$')
# A hunk header's line numbers move with a rebase, and the function name after it is diff-driver output (GitHub's
# and git's differ): neither is the change.
HUNK_HEADER = re.compile(rb"^@@ -\d+(?:,\d+)? \+\d+(?:,\d+)? @@[^\r\n]*", re.M)
PATCHES: dict[tuple[str, str, str, bool], Patch | None] = {}  # (repo, base, head, hits) -> its patch, per run


def lines_of(data: bytes) -> list[bytes]:
    """`data` split after each LF only, every byte kept: a lone CR stays inside its line."""
    parts = data.split(b"\n")
    return [p + b"\n" for p in parts[:-1]] + ([parts[-1]] if parts[-1] else [])


def split_files(diff: bytes) -> list[tuple[str, bytes]]:
    """(path, that file's part of the diff) for each file, in order. The path is the new one (`b/`); a path that
    comes twice (a type change is a delete and an add) gets ` (2)`, so neither part is lost."""
    files: list[tuple[str, bytes]] = []
    path: str | None = None
    chunk: list[bytes] = []
    seen: Counter[str] = Counter()

    def close() -> None:
        if path is not None:
            seen[path] += 1
            files.append((path if seen[path] == 1 else f"{path} ({seen[path]})", b"".join(chunk)))

    for line in lines_of(diff):
        if line.startswith(b"diff --git "):
            close()
            text = line.decode("utf-8", "replace").rstrip("\r\n")
            found = FILE_HEADER.match(text)
            path = found.group(2) if found else text[len("diff --git ") :].strip()
            chunk = [line]
        elif path is not None:
            chunk.append(line)
    close()
    return files


def git_patch_id(data: bytes) -> str | None:
    """`git patch-id --verbatim` of `data` (whitespace kept: an indentation change is a change), or None when git
    cannot answer."""
    left = time_left(10.0)
    if left <= 0:
        NOTES.append("the time budget was spent before `git patch-id` - the patch was not read")
        return None
    try:
        done = subprocess.run(["git", "patch-id", "--verbatim"], input=data, capture_output=True, timeout=left)
    except (OSError, subprocess.SubprocessError):
        return None
    parts = done.stdout.decode("ascii", "replace").split()
    return parts[0] if done.returncode == 0 and parts else None


MOVES_WITH_REBASE = (b"index ", b"similarity index ", b"dissimilarity index ")


def file_id(chunk: bytes) -> str | None:
    """One file's id: the sha1 of its part of the diff, byte for byte, without what a rebase moves - the `index`
    line's blob ids, a rename's similarity percentage and the hunk headers (line numbers, function name). None for
    a binary file - no patch at all, so the stamp covers its exact head only: the diff shows no bytes of it, and
    GitHub's abbreviated blob ids (7 hex digits) are no hash of the content."""
    lines = lines_of(chunk)
    if b"\nBinary files " in chunk or b"\nGIT binary patch" in chunk:
        return None
    kept = [line for line in lines if not line.startswith(MOVES_WITH_REBASE)]
    return hashlib.sha1(HUNK_HEADER.sub(b"@@", b"".join(kept))).hexdigest()


def patch_from_diff(diff: bytes, repo: str = "", hits: bool = False) -> Patch | None:
    """The patch of a unified diff: its `git patch-id --verbatim`, one id per file and - with `hits`, for a stamp
    only - the gate surfaces it touches. None for an empty diff, a binary file, or when git
    cannot hash it."""
    files = split_files(diff)
    if not files:
        return None
    pid = git_patch_id(diff)
    ids = {path: file_id(chunk) for path, chunk in files}
    if pid is None or any(i is None for i in ids.values()):
        return None
    text = [(path, chunk.decode("utf-8", "replace")) for path, chunk in files]
    return Patch(pid, {p: str(i) for p, i in ids.items()}, gate_hits(text, repo) if hits else ())


def patch_of(pr: Pr, hits: bool = False) -> Patch | None:
    """PR `pr`'s patch at its head, or None when gh or git cannot give it (a note says why). A diff with fewer or
    more files than gh's `changedFiles` for the PR (cut short, say) is no patch."""
    key = (pr.repo, pr.base, pr.head, hits)
    if key not in PATCHES:
        url = f"repos/{pr.repo}/compare/{quote(pr.base, safe='/')}...{pr.head}"
        diff = GH_DIFF(["api", "-H", "Accept: application/vnd.github.diff", url], None)
        patch = patch_from_diff(diff, pr.repo, hits) if diff else None
        if patch is not None and len(patch.files) != pr.files:
            NOTES.append(f"the diff of {pr.repo}#{pr.number} has {len(patch.files)} file(s), gh counts {pr.files}")
            patch = None
        if patch is None:
            NOTES.append(f"the diff of {pr.repo}#{pr.number} at {pr.head[:9]} could not be read - no patch to compare")
        PATCHES[key] = patch
    return PATCHES[key]


# What counts as a gate surface. A heuristic: it decides when the reviewer must declare, never what.
SETTINGS_FILE = re.compile(r"(?:^|/)(?:\.claude/settings(?:\.local)?|settings\.example[^/]*|hooks/hooks)\.json$")
HOOK_FILE = re.compile(r"^(?:scripts|hooks)/[^/]+\.(?:py|sh|ps1)$")
NOT_A_GATE = re.compile(r"^scripts/(?:replay-[^/]*|usage|friction|test-scope|install-codex)\.py$")
PERMISSION_RULE = re.compile(
    r'"(?:Bash|PowerShell|Read|Edit|Write|MultiEdit|NotebookEdit|WebFetch|WebSearch|Glob|Grep|Agent|Task|Skill'
    r'|mcp__[\w-]+)(?:\([^"]*\))?"'
)
PERMISSION_KEY = re.compile(
    r'"(?:allow|ask|defaultMode|additionalDirectories|autoMode|disableAllHooks|\w*[Dd]angerous\w*|\w*[Bb]ypass\w*)"'
)
HOOK_ENTRY = re.compile(r'"(?:command|matcher|hooks|deny)"')
PATTERN_LINE = re.compile(r"re\.compile\(|\br[\"']|^[A-Z][A-Z0-9_]*(?:_RE|_PATTERNS?|_MARKERS?|_WORDS)\b")
THRESHOLD = re.compile(r"^([A-Z][A-Z0-9_]*)\s*(?::[^=]+)?=\s*(-?\d+(?:\.\d+)?)\s*(?:#.*)?$")
BLOCK_PATH = re.compile(r"\breturn 2\b|\bexit\(2\)|\bexit 2\b|[\"'](?:block|deny)[\"']")
CONSTANT = re.compile(r"^([A-Z][A-Z0-9_]*)\s*(?::[^=]+)?=")


def gated(repo: str) -> bool:
    """Whether gate_hits() reads `repo`'s diffs: GATE_REPOS ($LOST_MARY_GATE_REPOS), by owner/name or name."""
    names = [n.strip().lower() for n in (os.environ.get(GATE_REPOS_ENV) or ",".join(GATE_REPOS)).split(",")]
    return any(n and (repo.lower() == n or repo.lower().rsplit("/", 1)[-1] == n) for n in names)


def changed_lines(chunk: str) -> tuple[list[str], list[str]]:
    """(removed, added) lines of one file's diff, the +/- stripped. Only hunk lines: a header's `---` is none."""
    removed: list[str] = []
    added: list[str] = []
    in_hunk = False
    for line in chunk.replace("\r\n", "\n").splitlines():
        if line.startswith("@@"):
            in_hunk = True
        elif in_hunk and line.startswith("-"):
            removed.append(line[1:])
        elif in_hunk and line.startswith("+"):
            added.append(line[1:])
    return removed, added


def changed_patterns(chunk: str, gone: Counter[str]) -> list[str]:
    """The patterns a hook script's diff changed or removed: each removed pattern line (gone, not moved), named by
    its constant - the one it assigns, else the module-level constant the hunk was inside (a continuation line
    of a multi-line re.compile) - else by its first 60 characters."""
    left = Counter(gone)
    names: list[str] = []
    inside = ""
    in_hunk = False
    for raw in chunk.replace("\r\n", "\n").splitlines():
        if raw.startswith("@@"):
            in_hunk, inside = True, ""
            continue
        if not in_hunk or not raw or raw[0] not in "+- ":
            continue
        line = raw[1:]
        if found := CONSTANT.match(line):
            inside = found.group(1)
        elif line[:1].isalpha():  # a def, class or other top-level statement ends the constant
            inside = ""
        text = line.strip()
        if raw[0] == "-" and left[text] > 0 and not text.startswith("#") and PATTERN_LINE.search(text):
            left[text] -= 1
            names.append(found.group(1) if found else inside or text[:60])
    return list(dict.fromkeys(names))


def row_cells(line: str) -> list[str] | None:
    """A markdown table row's cells, or None for a non-row or the |---| rule."""
    text = line.strip()
    if not text.startswith("|") or not text.strip("|-: "):
        return None
    return [c.strip() for c in text.strip("|").split("|")]


def gate_hits(files: list[tuple[str, str]], repo: str) -> tuple[str, ...]:
    """The gate surfaces a diff touches in a way that may loosen them - in a repository gated() names, else none.
    Settings: a permission entry added, a hook or permission entry removed. ENFORCEMENT.md: a row removed, or its
    enforcer changed. A hook script (scripts/ or hooks/, not the dev tools NOT_A_GATE names): a pattern line
    changed or removed, a numeric constant raised or removed, a block path (`return 2`, "block") removed. A line
    removed and added back unchanged (moved) is no change."""
    if not gated(repo):
        return ()
    hits: list[str] = []
    for path, chunk in files:
        removed, added = changed_lines(chunk)
        gone = Counter(r.strip() for r in removed) - Counter(a.strip() for a in added)
        new = Counter(a.strip() for a in added) - Counter(r.strip() for r in removed)
        if SETTINGS_FILE.search(path):
            if any(PERMISSION_RULE.search(a) or PERMISSION_KEY.search(a) for a in new):
                hits.append(f"{path}: a permission entry added")
            if any(HOOK_ENTRY.search(r) or PERMISSION_RULE.search(r) for r in gone):
                hits.append(f"{path}: a hook or permission entry removed")
        elif path == "ENFORCEMENT.md" or path.endswith("/ENFORCEMENT.md"):
            before = {c[0]: c[2:3] for c in map(row_cells, removed) if c and len(c) > 2}
            after = {c[0]: c[2:3] for c in map(row_cells, added) if c and len(c) > 2}
            for rule, enforcer in before.items():
                if rule not in after:
                    hits.append(f"{path}: row removed - {rule}")
                elif after[rule] != enforcer:
                    hits.append(f"{path}: enforcer changed - {rule}")
        elif HOOK_FILE.match(path) and not NOT_A_GATE.match(path):
            code = [r for r in gone if r and not r.startswith("#")]
            hits += [f"{path}: a pattern changed - {name}" for name in changed_patterns(chunk, gone)]
            raised = {m.group(1): float(m.group(2)) for m in map(THRESHOLD.match, new) if m}
            assigned = {m.group(1) for m in map(CONSTANT.match, new) if m}
            for m in filter(None, map(THRESHOLD.match, code)):
                name, old = m.group(1), float(m.group(2))
                if name not in assigned:
                    hits.append(f"{path}: {name} removed")
                elif name in raised and raised[name] > old:
                    hits.append(f"{path}: {name} raised {m.group(2)} -> {raised[name]:g}")
            if sum(len(BLOCK_PATH.findall(r)) for r in removed) > sum(len(BLOCK_PATH.findall(a)) for a in added):
                hits.append(f"{path}: a block path removed")
    return tuple(dict.fromkeys(hits))


def same_repo(cwd: Path, repo: str) -> bool:
    """Whether the checkout at `cwd` has `repo` (owner/repo) as its origin."""
    url = (git(cwd, "remote", "get-url", "origin") or "").lower().removesuffix(".git").rstrip("/")
    return url.endswith(f"/{repo.lower()}") or url.endswith(f":{repo.lower()}")


def stale_branch(branch: str, repo: str | None, cwd: str | None, keep: frozenset[str] = frozenset()) -> str | None:
    """Why `branch` must not take merges, else None: a PR from it (same repository, not a fork) MERGED, none is
    OPEN, and the branch's tip on origin is still the head that merged - nothing new landed on it since, so a merge
    into it reaches nothing. Long-lived names, `keep` and origin's default branch never are; a branch that kept
    receiving commits after its merge is in use and is not either. The tip is the local `origin/<branch>` ref in
    `cwd`, which must be a checkout of `repo`; without one nothing is judged."""
    if not branch or LONG_LIVED.fullmatch(branch) or branch in keep or cwd is None:
        return None
    here = Path(cwd)
    if repo and not same_repo(here, repo):
        return None
    if git(here, "symbolic-ref", "--short", "refs/remotes/origin/HEAD") == f"origin/{branch}":
        return None
    tip = (git(here, "rev-parse", "--verify", "-q", f"refs/remotes/origin/{branch}") or "").lower()
    fields = "number,state,baseRefName,headRefOid,isCrossRepository"
    args = ["pr", "list", "--head", branch, "--state", "all", "--limit", "30", "--json", fields]
    prs = GH([*args, "-R", repo] if repo else args, cwd)
    if not isinstance(prs, list):
        return None
    rows = [p for p in prs if isinstance(p, dict) and not p.get("isCrossRepository")]
    if any(p.get("state") == "OPEN" for p in rows):
        return None
    if not SHA.fullmatch(tip):
        if any(p.get("state") == "MERGED" for p in rows):
            NOTES.append(
                f"origin/{branch} is not in this clone, so whether `{branch}` already merged cannot be told - "
                f"`git fetch origin {branch}`"
            )
        return None
    merged = [p for p in rows if p.get("state") == "MERGED" and str(p.get("headRefOid") or "").lower() == tip]
    if not merged:
        return None
    into = str(merged[0].get("baseRefName") or "main")
    return (
        f"`{branch}` was already merged (PR #{merged[0].get('number')} into {into}; origin/{branch} is still at "
        f"{tip[:9]}, the head that merged - `git fetch` if it moved) and has no open PR, so commits merged into it "
        f"never reach {into}"
    )


def retarget(why: str) -> str:
    """The branch a stale_branch() message says the merged branch went into."""
    return why.rsplit(" ", 1)[-1]


def stale_base(pr: Pr, cwd: str | None, keep: frozenset[str] = frozenset()) -> str | None:
    """Why PR `pr` must not merge into its base, else None. The message ends with the retarget command."""
    why = stale_branch(pr.base, pr.repo, cwd, keep)
    if why is None:
        return None
    return f"{why}. Retarget the PR first: `gh pr edit {pr.number} -R {pr.repo} --base {retarget(why)}`"


def read_rows() -> list[dict[str, Any]]:
    """Every readable stamp line, in the order written. An unreadable file or line counts as none."""
    rows: list[dict[str, Any]] = []
    try:
        lines = records_path().read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return rows
    for line in lines:
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(row, dict) or not all(isinstance(row.get(k), str) for k in ("repo", "pr", "sha")):
            continue
        rows.append(row | {"repo": row["repo"].lower(), "sha": row["sha"].lower()})
    return rows


def read_records() -> dict[tuple[str, str], dict[str, Any]]:
    """The latest stamp per (repo, number)."""
    return {(r["repo"], r["pr"]): r for r in read_rows()}


def covers(row: dict[str, Any], pr: Pr) -> tuple[bool, str]:
    """Whether a stamp covers PR `pr` as it is now - its base, and its head or that head's patch - and, when it
    does not, a line saying what changed: the files that moved, when both patches are known."""
    sha, name = row["sha"], f"{pr.repo}#{pr.number}"
    if row.get("base", pr.base) != pr.base:
        return False, (
            f"{name} was reviewed against {row.get('base')}, but it now targets {pr.base}: review its diff against "
            f"{pr.base}, then stamp it again"
        )
    if sha == pr.head:
        return True, ""
    moved_on = f"{name} was reviewed at {sha[:9]}, but its head is now {pr.head[:9]}"
    recorded, files = row.get("patch"), row.get("files")
    if not recorded or not isinstance(files, dict):
        return False, f"{moved_on}: review `git diff {sha[:9]}..{pr.head[:9]}`, then stamp it again"
    now = patch_of(pr)
    if now is None:
        return False, (
            f"{moved_on}, and its diff cannot be read to compare patches: review `git diff {sha[:9]}..{pr.head[:9]}`, "
            f"then stamp it again"
        )
    if now.id == recorded and now.files == files:
        return True, ""
    moved = sorted(p for p in set(now.files) | set(files) if now.files.get(p) != files.get(p))
    listing = ", ".join(moved[:12]) + (f" and {len(moved) - 12} more" if len(moved) > 12 else "")
    return False, (
        f"{moved_on}, with another patch ({str(recorded)[:9]} -> {now.id[:9]}). Moved since the review: "
        f"{len(moved)} file(s) - {listing or 'the patch as a whole'}. Review only those "
        f"(`git diff origin/{pr.base}...{pr.head[:9]} -- <file>`), then stamp it again"
    )


def review_status(pr: Pr) -> tuple[bool, str]:
    """Whether a review stamp covers the PR as it is now (covers()), and a line saying what was found."""
    stamp = read_records().get((pr.repo, pr.number))
    if stamp is None:
        return False, f"no review is recorded for {pr.repo}#{pr.number}"
    ok, why = covers(stamp, pr)
    if not ok:
        return False, why
    sha, tests = stamp["sha"], stamp.get("tests") or "none"
    line = f"{pr.repo}#{pr.number} reviewed at {sha[:9]} ({tests} tests) on {stamp.get('at', '?')}"
    if sha != pr.head:
        line += f"; its head {pr.head[:9]} carries the same patch ({str(stamp.get('patch'))[:9]})"
    return True, line


def labelled(pr: Pr) -> bool:
    """Whether PR `pr` carries the `loosens-gate` label, in any case."""
    return any(label.lower() == GATE_LABEL for label in pr.labels)


def evidence_section(body: str) -> str | None:
    """The text under the PR body's `## Loosens a gate` heading (any level), up to the next heading outside a
    fenced code block (a `# comment` in the evidence is no heading), else None. A fence left open ends nothing:
    the section then stops at the first heading, fenced or not. A keyword gate by design - "no tests were run"
    passes it; the label and the reviewer are the control, the section is where their evidence must be written."""
    visible = re.sub(r"<!--.*?(?:-->|\Z)", "", body, flags=re.S)  # an HTML comment is not shown: no section
    lines = visible.replace("\r\n", "\n").split("\n")
    start, fence = None, ""
    for i, line in enumerate(lines):  # the heading itself must stand outside a fence: a quoted template is no section
        mark = line.lstrip()[:3]
        if mark in ("```", "~~~") and (not fence or mark == fence):
            fence = "" if fence else mark
        elif not fence and EVIDENCE_HEADING.fullmatch(line):
            start = i
            break
    if start is None:
        return None
    rest = lines[start + 1 :]

    def until_heading(fences: bool) -> list[str]:
        kept: list[str] = []
        fence = ""
        for line in rest:
            mark = line.lstrip()[:3]
            if fences and mark in ("```", "~~~") and (not fence or mark == fence):
                fence = "" if fence else mark
                kept.append(line)
            elif not fence and re.match(r"#{1,6}\s", line):
                return kept
            else:
                kept.append(line)
        return kept if not fence else until_heading(False)

    return "\n".join(until_heading(True)).strip()


def gate_hold(pr: Pr) -> str | None:
    """Why a merge of PR `pr` must wait on its gate evidence, else None. A PR labelled `loosens-gate` merges only
    when its body carries a `## Loosens a gate` section naming the replay or test run that shows what the
    loosening now allows. Read from the same `gh pr view` answer as the head: no call of its own."""
    if not labelled(pr):
        return None
    section = evidence_section(pr.body)
    if section and len(section) >= 20 and EVIDENCE.search(section):
        return None
    found = "its `## Loosens a gate` section names no replay or test" if section is not None else "its body has none"
    return (
        f"{pr.repo}#{pr.number} carries the `{GATE_LABEL}` label, so its body must say what the loosening now "
        f"allows and how that was shown - a `## Loosens a gate` section naming the replay or test that was run and "
        f"what it showed (`python scripts/replay-*.py ...`, a test label). Now {found}: `gh pr edit {pr.number} "
        f"-R {pr.repo} --body-file <file>`"
    )


def git(cwd: Path, *args: str) -> str | None:
    left = time_left(10.0)
    if left <= 0:
        return None
    try:
        done = subprocess.run(
            ["git", "-C", str(cwd), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=left,
        )
    except (OSError, subprocess.SubprocessError, ValueError):  # ValueError: a NUL in a path
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def stamp(number: str, repo: str | None, tests: str, cwd: Path) -> tuple[int, str]:
    """Record PR `number` as reviewed at its head and patch. (exit code, message)."""
    pr = view(number, repo, str(cwd))
    if pr is None:
        return 1, f"pr-state: gh cannot read PR {number} (wrong account active, or no such PR) - nothing recorded"
    if pr.state != "OPEN":
        return 2, f"pr-state: {pr.repo}#{pr.number} is {pr.state}, not open - nothing recorded"
    local = git(cwd, "rev-parse", "HEAD")
    if local is None:
        return 1, f"pr-state: {cwd} is not a git checkout - run this in the PR branch's worktree"
    if local.lower() != pr.head:
        return 2, (
            f"pr-state: the local HEAD {local[:9]} is not the PR's head {pr.head[:9]} - push the reviewed commits "
            f"(or pull the PR's), and run this in the worktree of `{pr.branch}`"
        )
    if git(cwd, "status", "--porcelain", "--untracked-files=no") != "":
        return 2, "pr-state: tracked files are changed here - the stamp would not name what was reviewed"
    patch = patch_of(pr, hits=True)
    notes = drain_notes()
    row: dict[str, Any] = {
        "v": "2",
        "repo": pr.repo,
        "pr": pr.number,
        "sha": pr.head,
        "patch": patch.id if patch else "",
        "files": patch.files if patch else {},
        "branch": pr.branch,
        "base": pr.base,
        "tests": tests,
        "hits": list(patch.hits) if patch else [],
        "at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%MZ"),
    }
    path = records_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, separators=(",", ":")) + "\n")
    except OSError as exc:
        return 1, f"pr-state: cannot write {path} ({exc})"
    text = f"recorded: {pr.repo}#{pr.number} reviewed at {pr.head[:9]} ({pr.branch} -> {pr.base}, {tests} tests)"
    if patch is None:
        text += "; no patch-id (" + ("; ".join(notes) or "the diff could not be read") + "): it covers this head only"
    else:
        text += f", patch {patch.id[:9]} over {len(patch.files)} file(s): a rebase that keeps the patch keeps it"
    if patch is not None and patch.hits and not labelled(pr):
        text += (
            f"\nnote: this diff touches gate surfaces - {'; '.join(patch.hits)}. If the review found that it lets a "
            f"gate allow more, label the PR `{GATE_LABEL}` and put the replay or test that shows what it now allows "
            f"under `## Loosens a gate` in its body: the guard then holds the merge until that section is there"
        )
    return 0, text


def status(number: str, repo: str | None, cwd: Path) -> tuple[int, str]:
    pr = view(number, repo, str(cwd))
    if pr is None:
        return 1, f"pr-state: gh cannot read PR {number}"
    _, review = review_status(pr)
    base = stale_base(pr, str(cwd)) if pr.state == "OPEN" else None
    lines = [
        f"{pr.repo}#{pr.number} {pr.state}  {pr.branch} -> {pr.base}  head {pr.head[:9]}",
        f"review: {review}",
        f"gates:  {gate_hold(pr) or 'ok'}",
        f"base:   {base or 'ok'}",
        *(f"note:   {note}" for note in drain_notes()),
    ]
    return 0, "\n".join(lines)


def show(repo: str | None, limit: int) -> str:
    rows = sorted(read_records().values(), key=lambda r: r.get("at", ""), reverse=True)
    if repo:
        rows = [r for r in rows if r["repo"] == repo.lower()]
    if not rows:
        return "no reviews recorded"
    return "\n".join(
        f"{r.get('at', '?'):17}  {r['repo']}#{r['pr']:<5} {r['sha'][:9]}  {r.get('branch', '?')} -> "
        f"{r.get('base', '?')}  tests: {r.get('tests', '?')}  patch: {str(r.get('patch') or '-')[:9]}"
        for r in rows[:limit]
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Record and read pull-request review stamps.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("reviewed", "status"):
        p = sub.add_parser(name)
        p.add_argument("number")
        p.add_argument("-R", "--repo")
        if name == "reviewed":
            p.add_argument("--tests", choices=TIERS, default="none")
    p = sub.add_parser("show")
    p.add_argument("-R", "--repo")
    p.add_argument("--limit", type=int, default=30)
    args = ap.parse_args(argv)
    if args.cmd == "show":
        print(show(args.repo, args.limit))
        return 0
    number = args.number.lstrip("#")
    if found := PR_URL.search(number):
        args.repo, number = found.group(1), found.group(2)
    if not number.isdigit():
        ap.error(f"not a PR number: {args.number}")
    if args.cmd == "reviewed":
        code, text = stamp(number, args.repo, args.tests, Path.cwd())
    else:
        code, text = status(number, args.repo, Path.cwd())
    print(text, file=sys.stdout if code == 0 else sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
