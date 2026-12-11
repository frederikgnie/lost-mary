#!/usr/bin/env python3
"""Behavioural tests for the merge gate's patch-level review stamps and its gate-loosening evidence check:
scripts/pr-state.py, and the merge and stamp checks of scripts/guard-shared-checkouts.py. Exit 0 = all passed.

Everything runs in a throwaway temp dir: HOME/USERPROFILE, the stamp file ($LOST_MARY_STATE_DIR) and the
shared-checkouts config point into it, so the real ~/.claude is never read or written. gh is faked in-process
(pr-state's GH and GH_DIFF): a PR's diff is `git diff <base>...<head>` of a real repository built here, so
`git patch-id` runs for real, across a real rebase.

Usage: python tests/test-merge-gate.py
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from types import ModuleType
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
GUARD_PATH = ROOT / "scripts" / "guard-shared-checkouts.py"
FIXTURES = ROOT / "tests" / "fixtures" / "merge-gate"
failures: list[str] = []

TMP = Path(tempfile.mkdtemp(prefix="merge-gate-")).resolve()
HOME = TMP / "home"
HOME.mkdir()
REAL_HOME = Path.home().resolve()
if HOME == REAL_HOME or HOME in REAL_HOME.parents:
    sys.exit(f"refusing to run: sandbox HOME {HOME} is or contains the real home {REAL_HOME}")
STATE = TMP / "state"
os.environ.update(
    {
        "HOME": str(HOME),
        "USERPROFILE": str(HOME),
        "LOST_MARY_STATE_DIR": str(STATE),
        "LOST_MARY_SHARED_CHECKOUTS": str(TMP / "no-such-config.json"),
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@t",
        "GIT_CONFIG_GLOBAL": str(HOME / ".gitconfig"),
        "GIT_CONFIG_NOSYSTEM": "1",
    }
)
for var in ("LOST_MARY_NO_GH", "LOST_MARY_GUARD_REVIEW_RECORD", "LOST_MARY_GATE_REPOS", "GH_REPO"):
    os.environ.pop(var, None)
if not str(STATE).startswith(str(TMP)):
    sys.exit("refusing to run: the stamp file is outside the sandbox")


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"{'ok  ' if ok else 'FAIL'}  {label}")
    if not ok:
        failures.append(label)
        if detail:
            print("      " + detail.replace("\n", "\n      ")[:1500])


def load_guard() -> ModuleType:
    """The guard, by path - registered in sys.modules first, as AGENTS.md requires."""
    spec = importlib.util.spec_from_file_location("guard_shared_checkouts", GUARD_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["guard_shared_checkouts"] = module
    spec.loader.exec_module(module)
    return module


guard = load_guard()
ps: Any = guard.pr_state()
assert ps is not None, "pr-state did not load"


# --- a repository and a fake gh ---------------------------------------------------------------------------------
REPO = TMP / "repo"
REPO.mkdir()


def git(*args: str) -> str:
    done = subprocess.run(["git", "-C", str(REPO), *args], capture_output=True, text=True, encoding="utf-8")
    if done.returncode != 0:
        raise SystemExit(f"git {' '.join(args)} failed: {done.stderr}")
    return done.stdout.strip()


def write(rel: str, text: str) -> None:
    path = REPO / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def commit(message: str, files: dict[str, str]) -> str:
    for rel, text in files.items():
        write(rel, text)
    git("add", "-A")
    git("commit", "-q", "-m", message)
    return git("rev-parse", "HEAD")


HOOK = (
    "import re\nimport sys\n\n"
    'ALLOWED_RE = re.compile(r"^git (?:status|log)$")\n'
    "MAX_BOUNCES = 2\n\n\n"
    "def main() -> int:\n"
    "    if not ALLOWED_RE.match(sys.argv[1]):\n"
    "        return 2\n"
    "    return 0\n"
)
git("init", "-q", "-b", "main")
git("config", "core.autocrlf", "false")
commit(
    "root",
    {
        "a.py": "def f() -> int:\n    return 1\n",
        "b.txt": "base\n",
        "docs.md": "# Docs\n",
        "scripts/hook.py": HOOK,
    },
)

PR: dict[str, Any] = {"repo": "o/r", "number": "41", "head": "", "base": "main", "labels": [], "body": ""}


GH_CALLS: list[list[str]] = []
GH_DOWN: list[bool] = [False]


def fake_gh(args: list[str], cwd: str | None = None) -> Any:
    GH_CALLS.append([*args, f"GH_REPO={os.environ.get('GH_REPO', '')}"])
    if GH_DOWN[0]:
        return None
    if args[:2] == ["pr", "view"]:
        return {
            "number": int(PR["number"]),
            "url": f"https://github.com/{PR['repo']}/pull/{PR['number']}",
            "headRefOid": PR["head"],
            "headRefName": "feat/x",
            "baseRefName": PR["base"],
            "state": "OPEN",
            "labels": [{"name": name} for name in PR["labels"]],
            "body": PR["body"],
            "changedFiles": PR["changed"] if "changed" in PR else changed_files(),
        }
    if args[:2] == ["pr", "list"]:
        return []
    return None


DIFF_CALLS: list[str] = []


def changed_files() -> int:
    """How many files the PR's diff has, as gh's `changedFiles` says."""
    return len(git("diff", "--name-only", f"{PR['base']}...{PR['head']}").splitlines())


def fake_gh_diff(args: list[str], cwd: str | None = None) -> bytes | None:
    found = re.search(r"/compare/(.+)\.\.\.([0-9a-f]{40})$", args[-1])
    if args[:1] != ["api"] or not found:
        return None
    DIFF_CALLS.append(found.group(2))
    done = subprocess.run(
        ["git", "-C", str(REPO), "diff", f"{found.group(1)}...{found.group(2)}"],
        capture_output=True,
    )
    return done.stdout if done.returncode == 0 else None


ps.GH = fake_gh
ps.GH_DIFF = fake_gh_diff


def pr_now() -> Any:
    ps.PATCHES.clear()
    pr = ps.view(PR["number"], PR["repo"], str(REPO))
    assert pr is not None
    return pr


def at(repo: str, number: str, head: str, labels: tuple[str, ...] = ()) -> None:
    PR.update(repo=repo, number=number, head=head, labels=list(labels))
    ps.PATCHES.clear()


# --- transcripts ------------------------------------------------------------------------------------------------
def transcript(name: str, records: list[dict[str, Any]]) -> str:
    path = TMP / f"{name}.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    return str(path)


def review(uid: str) -> list[dict[str, Any]]:
    spawn = {"type": "tool_use", "id": uid, "name": "Agent", "input": {"subagent_type": "review", "prompt": "diff"}}
    done = {"type": "tool_result", "tool_use_id": uid, "content": [{"type": "text", "text": "POSTURE: clean."}]}
    return [
        {"type": "assistant", "message": {"role": "assistant", "content": [spawn]}},
        {"type": "user", "message": {"role": "user", "content": [done]}, "toolUseResult": {"status": "completed"}},
    ]


def shell(uid: str, command: str, result: str, error: bool = False) -> list[dict[str, Any]]:
    use = {"type": "tool_use", "id": uid, "name": "Bash", "input": {"command": command}}
    block: dict[str, Any] = {"type": "tool_result", "tool_use_id": uid, "content": [{"type": "text", "text": result}]}
    if error:
        block["is_error"] = True
    return [
        {"type": "assistant", "cwd": str(REPO), "message": {"role": "assistant", "content": [use]}},
        {"type": "user", "message": {"role": "user", "content": [block]}},
    ]


T_NONE = transcript("none", [])
T_OWN = transcript("own-review", review("r1"))


def merge(number: str, repo: str, history: str, mode: str = "auto") -> tuple[str | None, Any]:
    ps.PATCHES.clear()
    return guard.merge_verdict(f"gh pr merge {number} -R {repo} --squash", history, "", str(REPO), False, mode)


def stamp() -> tuple[int, str]:
    ps.PATCHES.clear()
    code, text = ps.stamp(PR["number"], PR["repo"], "quick", REPO)
    ps.drain_notes()
    return code, text


# === 1. A verdict covers a patch, not a SHA ======================================================================
git("switch", "-q", "-c", "feat/x")
H1 = commit("feature", {"a.py": "def f() -> int:\n    return 2\n"})
at("o/r", "41", H1)
code, text = stamp()
check("patch: stamp at H1 records its patch-id", code == 0 and "patch " in text and "1 file(s)" in text, text)
row = json.loads((STATE / "reviews.jsonl").read_text(encoding="utf-8").splitlines()[-1])
raw_diff = subprocess.run(["git", "-C", str(REPO), "diff", f"main...{H1}"], capture_output=True).stdout
wanted = subprocess.run(["git", "patch-id", "--verbatim"], input=raw_diff, capture_output=True).stdout.split()[0]
wanted = wanted.decode("ascii")
check(
    "patch: the recorded id is `git patch-id --verbatim` of the merge-base diff", row.get("patch") == wanted, str(row)
)
check("patch: ... and one id per file", list(row.get("files", {})) == ["a.py"], str(row))

git("switch", "-q", "main")
commit("main moves on", {"b.txt": "base, moved on\n"})
git("switch", "-q", "feat/x")
git("rebase", "-q", "main")
H2 = git("rev-parse", "HEAD")
at("o/r", "41", H2)
ok, line = ps.review_status(pr_now())
check(
    "patch: rebased, patch unchanged -> the stamp still covers the PR",
    H2 != H1 and ok and f"its head {H2[:9]} carries the same patch" in line,
    line,
)
held, allow = merge("41", "o/r", T_NONE)
check(
    "patch: ... and auto mode gets the allow, pinned to the rebased head",
    held is None and allow is not None and allow.command.endswith(f"--match-head-commit {H2}"),
    f"{held} {allow}",
)
held, allow = merge("41", "o/r", T_NONE, mode="default")
check(
    "patch: ... outside auto mode the merge must carry that pin itself",
    held is not None and f"--match-head-commit {H2}" in held,
    str(held),
)

H3 = commit("docs touch-up", {"docs.md": "# Docs\n\nOne more line.\n"})
at("o/r", "41", H3)
ok, line = ps.review_status(pr_now())
check(
    "patch: a docs-only commit on the reviewed patch -> void, naming only docs.md",
    not ok and "Moved since the review: 1 file(s) - docs.md." in line and "a.py" not in line,
    line,
)
held, allow = merge("41", "o/r", T_NONE)
check(
    "patch: ... the merge is held, the refusal naming the moved file",
    held is not None and allow is None and "docs.md" in held and "Review only those" in held,
    str(held),
)
held, allow = merge("41", "o/r", T_OWN)
check("patch: ... a review in the merging session still lets it through", held is None, str(held))

git("reset", "-q", "--hard", H2)
write("a.py", "def f() -> int:\n    return  2\n")  # the feature commit again, one space wider
git("reset", "-q", "--soft", "main")
H4 = commit("feature, respaced", {})
at("o/r", "41", H4)
ok, line = ps.review_status(pr_now())
check(
    "patch: a whitespace-only change to the patch voids it (--verbatim)",
    not ok and "1 file(s) - a.py" in line,
    line,
)

DIFF_CALLS.clear()
at("o/r", "41", H1)
ok, line = ps.review_status(pr_now())
check("patch: the stamped head itself needs no diff", ok and not DIFF_CALLS, f"{line} {DIFF_CALLS}")

legacy = {"v": "1", "repo": "o/old", "pr": "41", "sha": H1, "branch": "feat/x", "base": "main", "tests": "quick"}
with (STATE / "reviews.jsonl").open("a", encoding="utf-8") as handle:
    handle.write(json.dumps(legacy) + "\n")
at("o/old", "41", H2)
ok, line = ps.review_status(pr_now())
check(
    "patch: a stamp without a patch (v1) covers its exact head only",
    not ok and f"was reviewed at {H1[:9]}, but its head is now {H2[:9]}" in line,
    line,
)

saved = ps.GH_DIFF
ps.GH_DIFF = lambda args, cwd=None: None
at("o/r", "41", H2)
ok, line = ps.review_status(pr_now())
check("patch: a diff gh cannot give -> void, never carried over", not ok and "cannot be read" in line, line)
ps.GH_DIFF = saved
PR["changed"] = 2
ok, line = ps.review_status(pr_now())
check("patch: a diff with another file count than gh's changedFiles (cut short) -> void", not ok, line)
PR["changed"] = None
ok, line = ps.review_status(pr_now())
check("patch: an answer without changedFiles -> void, the count check is never skipped", not ok, line)
del PR["changed"]

git("switch", "-q", "--detach", H2)
C1 = commit("add a script", {"run.sh": "#!/bin/bash\nset -u\necho ok\n"})
at("o/crlf", "41", C1)
code, text = stamp()
git("reset", "-q", "--soft", "HEAD~1")
C2 = commit("add a script, CRLF", {"run.sh": "#!/bin/bash\r\nset -u\r\necho ok\r\n"})
at("o/crlf", "41", C2)
ok, line = ps.review_status(pr_now())
check(
    "patch: an added file that differs only in CRLF voids the stamp",
    code == 0 and not ok and "run.sh" in line and "a.py" not in line,
    f"{text} | {line}",
)


def blob(rel: str, data: bytes) -> None:
    (REPO / rel).write_bytes(data)


git("switch", "-q", "--detach", "main")
blob("bin.dat", b"\x00\x01one")
B1 = commit("add a binary", {"b.txt": "base, with a binary\n"})
at("o/bin", "41", B1)
code, text = stamp()
git("reset", "-q", "--soft", "main")
blob("bin.dat", b"\x00\x01two")
B2 = commit("add a binary, other bytes", {})
at("o/bin", "41", B2)
ok, line = ps.review_status(pr_now())
check(
    "patch: a binary file -> no patch, the stamp covers its exact head only",
    code == 0 and "covers this head only" in text and not ok and f"was reviewed at {B1[:9]}" in line,
    f"{text} | {line}",
)
check(
    "patch: a binary chunk gives no file id, blob ids or not",
    ps.file_id(b"diff --git a/x b/x\nindex 2b3e020..1b6506d 100644\nBinary files a/x and b/x differ\n") is None,
)

git("switch", "-q", "--detach", "main")
git("mv", "docs.md", "guide.md")
R1 = commit("rename the docs", {"guide.md": "# Docs\n\nNow a guide.\n"})
at("o/ren", "41", R1)
code, text = stamp()
git("switch", "-q", "main")
commit("main moves on again", {"b.txt": "base, moved on twice\n"})
git("switch", "-q", "--detach", R1)
git("rebase", "-q", "main")
R2 = git("rev-parse", "HEAD")
at("o/ren", "41", R2)
ok, line = ps.review_status(pr_now())
check("patch: a rename with an edit, rebased -> the stamp still covers it", code == 0 and ok, f"{text} | {line}")
(REPO / "guide.md").chmod(0o755)  # where git reads the file mode (Linux), the working file must carry it too
git("update-index", "--chmod=+x", "guide.md")
git("commit", "-q", "-m", "make it executable")
check(
    "patch: (the mode change leaves the work tree clean)",
    git("status", "--porcelain") == "",
    git("status", "--porcelain"),
)
R3 = git("rev-parse", "HEAD")
at("o/ren", "41", R3)
ok, line = ps.review_status(pr_now())
check("patch: a mode change on top -> void, naming that file", not ok and "guide.md" in line, line)

gh_side = (FIXTURES / "pr49-github.diff").read_bytes()
git_side = (FIXTURES / "pr49-git.diff").read_bytes()
a, b = ps.patch_from_diff(gh_side), ps.patch_from_diff(git_side)
check(
    "patch: PR #49 - GitHub's compare diff and git's give the same patch-id and file ids",
    a is not None and b is not None and a.id == b.id and a.files == b.files and len(a.files) == 4,
    f"{a} | {b}",
)
ps.drain_notes()


# === 2. Gate loosening: the label and the evidence section =====================================================
git("switch", "-q", "main")
git("switch", "-q", "-c", "feat/gate")
WIDER = HOOK.replace("status|log", "status|log|push")
G1 = commit("widen the allow pattern", {"scripts/hook.py": WIDER})
LM = "o/lost-mary"
at(LM, "41", G1)
code, text = stamp()
check(
    "gate: a stamp of a diff touching a hook -> recorded, with a note naming the pattern and the label",
    code == 0 and "a pattern changed - ALLOWED_RE" in text and "`loosens-gate`" in text,
    text,
)
held, _ = merge("41", LM, T_NONE)
check("gate: ... the note is a warning, never a hold", held is None, str(held))
at("o/r", "41", G1)
code, text = stamp()
check("gate: no note outside the repositories GATE_REPOS names", code == 0 and "note:" not in text, text)

at(LM, "41", G1, labels=("Loosens-Gate",))
held, _ = merge("41", LM, T_OWN)
check(
    "gate: labelled loosens-gate, no evidence section in the body -> merge held",
    held is not None and "## Loosens a gate" in held and "its body has none" in held,
    str(held),
)
PR["body"] = "## Summary\nWider.\n\n## Loosens a gate\nIt is fine, trust me.\n\n## Test plan\nreplay later\n"
held, _ = merge("41", LM, T_OWN)
check(
    "gate: ... an evidence section naming no replay or test -> held",
    held is not None and "names no replay or test" in held,
    str(held),
)
PR["body"] = (
    "## Summary\nWider.\n\n### Loosens a gate\n`python scripts/replay-commands.py`: `git push` now allowed, "
    "3 of 29,998 recorded calls change verdict.\n"
)
held, _ = merge("41", LM, T_OWN)
check("gate: labelled loosens-gate, with the evidence section -> merge allowed", held is None, str(held))
PR["body"] = "## Loosens a gate\nThis is untested, rebased on the latest main, attested by nobody.\n"
held, _ = merge("41", LM, T_OWN)
check("gate: ... `untested` and `latest` are no evidence", held is not None, str(held))
PR["body"] = (
    "## Loosens a gate\n```\n# run from the repo root\npython scripts/replay-commands.py\n```\n"
    "3 of 29,998 recorded calls change verdict.\n\n## Test plan\nci\n"
)
held, _ = merge("41", LM, T_OWN)
check("gate: ... a `# comment` inside fenced evidence is no heading", held is None, str(held))
PR["body"] = "## Loosens a gate\n```\nsee below\n## Test plan\n- ci\n"
held, _ = merge("41", LM, T_OWN)
check("gate: ... a fence left open does not swallow the next heading", held is not None, str(held))
PR["body"] = "## Loosens a gate\n~~~\n```\n# replay-commands output\n~~~\nshort\n"
section = ps.evidence_section(PR["body"])
check("gate: ... a fence closes only on its own character", section is not None and "replay" in section, str(section))
held, allow = merge("41", LM, T_NONE)
check("gate: ... and on the stamp alone, pinned", held is None and allow is not None, f"{held} {allow}")
PR["body"] = "## Summary\n```\n## Loosens a gate\npython scripts/replay-commands.py output goes here\n```\n"
held, _ = merge("41", LM, T_OWN)
check(
    "gate: ... a template quoted in a fence is no section", held is not None and "its body has none" in held, str(held)
)
PR["body"] = "<!--\n## Loosens a gate\npython scripts/replay-commands.py output goes here\n-->\n"
held, _ = merge("41", LM, T_OWN)
check("gate: ... a template inside an HTML comment is no section", held is not None and "its body has none" in held)
PR["body"] = ""


GIT_CALLS: list[tuple[str, ...]] = []
real_git = ps.git


def counted_git(cwd: Path, *args: str) -> str | None:
    GIT_CALLS.append(args)
    return real_git(cwd, *args)


ps.git = counted_git


def unnamed(shape: str, history: str = T_OWN) -> tuple[str | None, list[list[str]], str]:
    """The verdict, the `gh pr view` calls (the --json fields left out) and the guard's stderr."""
    ps.PATCHES.clear()
    GH_CALLS.clear()
    GIT_CALLS.clear()
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        held, _ = guard.merge_verdict(shape, history, "", str(REPO), False, "auto")
    views = [c for c in GH_CALLS if c[:2] == ["pr", "view"]]
    return held, [c[: c.index("--json")] + c[c.index("--json") + 2 :] for c in views], err.getvalue()


for shape, asked, gits in (
    ("gh pr merge --squash", ["pr", "view", "GH_REPO="], 0),
    ("gh pr merge feat/x --squash", ["pr", "view", "feat/x", "GH_REPO="], 0),
    (f"GH_REPO={LM} gh pr merge --squash", ["pr", "view", f"GH_REPO={LM}"], 0),
):
    held, calls, _ = unnamed(shape)
    check(
        f"gate: `{shape}` (no PR number) on its own review -> still held, gh asked {asked[2:]}",
        held is not None and "loosens-gate" in held and calls == [asked] and len(GIT_CALLS) == gits,
        f"{held} {calls} {GIT_CALLS}",
    )
check("gate: ... GH_REPO is set for that call only", "GH_REPO" not in os.environ)
os.environ["GH_REPO"] = "o/other"
held, calls, _ = unnamed(f"GH_REPO={LM} gh pr merge --squash")
check(
    "gate: ... and a GH_REPO the hook already had is put back",
    held is not None and calls == [["pr", "view", f"GH_REPO={LM}"]] and os.environ.get("GH_REPO") == "o/other",
    f"{calls} {os.environ.get('GH_REPO')}",
)
del os.environ["GH_REPO"]
held, calls, _ = unnamed(f"gh pr merge -R {LM} --squash")
check(
    "gate: ... `-R <r>` with no PR (gh refuses the merge) goes through GH_REPO too",
    calls == [["pr", "view", f"GH_REPO={LM}"]],
    str(calls),
)
err = io.StringIO()
with contextlib.redirect_stderr(err):
    held = guard.unnamed_gate(ps, ["gh", "pr", "merge", "-R", "o/r\x00x", "--squash"], str(REPO))
check(
    "gate: ... a GH_REPO the environment refuses (a NUL) -> a notice, no raise, no hold",
    held is None and "cannot be passed to gh" in err.getvalue() and "GH_REPO" not in os.environ,
    err.getvalue(),
)
held, calls, _ = unnamed('gh pr merge "$PR" --squash')
check(
    "gate: ... a PR named by a variable -> neither gh nor git asked, its own review decides",
    held is None and not calls and not GIT_CALLS,
    f"{calls} {GIT_CALLS}",
)
held, calls, _ = unnamed(f"gh pr merge 41 -R {LM} --squash")
check(
    "gate: ... a literal PR takes the literal path only",
    held is not None and calls == [["pr", "view", "41", "-R", LM, "GH_REPO="]],  # stale_branch may ask git
    f"{calls} {GIT_CALLS}",
)
GH_DOWN[0] = True
held, calls, err = unnamed("gh pr merge --squash")
check(
    "gate: ... gh cannot answer -> a notice, no hold: its own review decides",
    held is None and len(calls) == 1 and "gh cannot say which PR" in err,
    err,
)
held, calls, _ = unnamed("gh pr merge --squash", T_NONE)
check("gate: ... and without that review it is held as before", held is not None and "loosens-gate" not in held)
GH_DOWN[0] = False
os.environ["LOST_MARY_NO_GH"] = "1"
held, calls, _ = unnamed("gh pr merge --squash")
check("gate: ... LOST_MARY_NO_GH=1 -> gh not asked", held is None and not GH_CALLS, str(GH_CALLS))
del os.environ["LOST_MARY_NO_GH"]
PR["labels"] = []
held, _, _ = unnamed("gh pr merge --squash")
check("gate: ... and without the label, its own review lets it through as before", held is None, str(held))
ps.git = real_git

# A pr-state.py that raises on import: a notice, and the session's own review decides (main skipped the whole check).
BROKEN = TMP / "broken"
BROKEN.mkdir()
(BROKEN / "pr-state.py").write_text("raise RuntimeError('broken on purpose')\n", encoding="utf-8")
saved_file = guard.__file__
guard.__file__, guard.PR_STATE = str(BROKEN / "guard-shared-checkouts.py"), None
verdicts = []
for history in (T_NONE, T_OWN):
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        verdicts.append(
            (
                guard.merge_verdict(f"gh pr merge 41 -R {LM} --squash", history, "", str(REPO), False, "auto"),
                err.getvalue(),
            )
        )
guard.__file__, guard.PR_STATE = saved_file, ps
sys.modules["pr_state"] = ps
(none_held, _), none_err = verdicts[0]
(own_held, _), _ = verdicts[1]
check(
    "guard: a pr-state.py that fails to load -> a notice; unreviewed held, its own review lets it through",
    "cannot load" in none_err and "RuntimeError" in none_err and none_held is not None and own_held is None,
    f"{none_held} | {own_held} | {none_err}",
)


# === 3. The heuristic on real diffs =============================================================================
check(
    "heuristic: an empty line inside a hunk does not crash it",
    ps.gate_hits([("scripts/x.py", "@@ -1,3 +1,3 @@\n\n-X_RE = 1\n+X_RE = 2\n")], "o/lost-mary") is not None,
)


def hits(diff: str, repo: str = "frederikgnie/lost-mary") -> tuple[str, ...]:
    files = ps.split_files(diff.encode("utf-8"))
    return ps.gate_hits([(path, chunk.decode("utf-8")) for path, chunk in files], repo)


pr49 = (FIXTURES / "pr49-check-evidence.diff").read_text(encoding="utf-8")
found = hits(pr49)
check(
    "heuristic: PR #49's check-evidence loosening is flagged (DISCLAIMER_RE)",
    "scripts/check-evidence.py: a pattern changed - DISCLAIMER_RE" in found,
    str(found),
)
check("heuristic: PR #49's AGENTS.md part flags nothing", not hits((FIXTURES / "pr49-agents.diff").read_text("utf-8")))
check("heuristic: the same diff in another repository flags nothing", not hits(pr49, "o/r"))


def fake_diff(path: str, removed: list[str], added: list[str]) -> str:
    lines = [f"diff --git a/{path} b/{path}", f"--- a/{path}", f"+++ b/{path}", "@@ -1,3 +1,3 @@", " context"]
    return "\n".join([*lines, *(f"-{r}" for r in removed), *(f"+{a}" for a in added)]) + "\n"


check(
    "heuristic: a permission entry added to settings.example.json",
    hits(fake_diff("settings.example.json", [], ['      "Bash(git push:*)",']))
    == ("settings.example.json: a permission entry added",),
)
check(
    "heuristic: a hook entry removed from settings.example.windows.json",
    hits(fake_diff("settings.example.windows.json", ['            "command": "python no-punt.py"'], []))
    == ("settings.example.windows.json: a hook or permission entry removed",),
)
ROW = "| Merge in its own call | hook only | `scripts/guard-shared-checkouts.py` (PreToolUse) | `t` | Full |"
check(
    "heuristic: a row removed from ENFORCEMENT.md",
    hits(fake_diff("ENFORCEMENT.md", [ROW], [])) == ("ENFORCEMENT.md: row removed - Merge in its own call",),
)
check(
    "heuristic: an ENFORCEMENT.md row's enforcer changed to judgment",
    hits(
        fake_diff(
            "ENFORCEMENT.md", [ROW], [ROW.replace("`scripts/guard-shared-checkouts.py` (PreToolUse)", "judgment")]
        )
    )
    == ("ENFORCEMENT.md: enforcer changed - Merge in its own call",),
)
check(
    "heuristic: an ENFORCEMENT.md row's Covers text edited flags nothing",
    not hits(fake_diff("ENFORCEMENT.md", [ROW], [ROW.replace("Full", "Full, and more")])),
)
check(
    "heuristic: a threshold raised",
    hits(fake_diff("scripts/no-punt.py", ["MAX_BOUNCES = 2"], ["MAX_BOUNCES = 6"]))
    == ("scripts/no-punt.py: MAX_BOUNCES raised 2 -> 6",),
)
check("heuristic: a threshold lowered flags nothing", not hits(fake_diff("scripts/x.py", ["CAP = 6"], ["CAP = 2"])))
check(
    "heuristic: a block path removed",
    hits(fake_diff("scripts/no-ask.py", ["        return 2"], ["        return 0"]))
    == ("scripts/no-ask.py: a block path removed",),
)
check(
    "heuristic: a moved line is no change",
    not hits(fake_diff("scripts/x.py", ['X_RE = re.compile(r"a")', "y = 1"], ["y = 1", 'X_RE = re.compile(r"a")'])),
)
check(
    "heuristic: a dev tool (replay-*.py) is no gate",
    not hits(fake_diff("scripts/replay-merges.py", ['X_RE = re.compile(r"a")'], [])),
)
os.environ["LOST_MARY_GATE_REPOS"] = "o/r"
check("heuristic: $LOST_MARY_GATE_REPOS names the gated repositories", bool(hits(pr49, "o/r")))
check("heuristic: ... and then only those", not hits(pr49))
os.environ.pop("LOST_MARY_GATE_REPOS", None)

shutil.rmtree(TMP, ignore_errors=True)
print(f"\n{'all passed' if not failures else f'{len(failures)} FAILED'}")
sys.exit(1 if failures else 0)
