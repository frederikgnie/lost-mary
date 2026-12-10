#!/usr/bin/env python3
"""Behavioural tests for the merge gate's patch-level review stamps and its gate-loosening countersign:
scripts/pr-state.py, and the merge and stamp checks of scripts/guard-shared-checkouts.py. Exit 0 = all passed.

Everything runs in a throwaway temp dir: HOME/USERPROFILE, the stamp file ($LOST_MARY_STATE_DIR) and the
shared-checkouts config point into it, so the real ~/.claude is never read or written. gh is faked in-process
(pr-state's GH and GH_TEXT): a PR's diff is `git diff <base>...<head>` of a real repository built here, so
`git patch-id` runs for real, across a real rebase.

Usage: python tests/test-merge-gate.py
"""

from __future__ import annotations

import importlib.util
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

PR: dict[str, Any] = {"repo": "o/r", "number": "41", "head": "", "base": "main", "labels": []}


def fake_gh(args: list[str], cwd: str | None = None) -> Any:
    if args[:2] == ["pr", "view"]:
        return {
            "number": int(PR["number"]),
            "url": f"https://github.com/{PR['repo']}/pull/{PR['number']}",
            "headRefOid": PR["head"],
            "headRefName": "feat/x",
            "baseRefName": PR["base"],
            "state": "OPEN",
            "labels": [{"name": name} for name in PR["labels"]],
        }
    if args[:2] == ["pr", "list"]:
        return []
    return None


DIFF_CALLS: list[str] = []


def fake_gh_text(args: list[str], cwd: str | None = None) -> str | None:
    found = re.search(r"/compare/(.+)\.\.\.([0-9a-f]{40})$", args[-1])
    if args[:1] != ["api"] or not found:
        return None
    DIFF_CALLS.append(found.group(2))
    done = subprocess.run(
        ["git", "-C", str(REPO), "diff", f"{found.group(1)}...{found.group(2)}"],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return done.stdout if done.returncode == 0 else None


ps.GH = fake_gh
ps.GH_TEXT = fake_gh_text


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


def stamp(gates: str = "", evidence: str = "") -> tuple[int, str]:
    ps.PATCHES.clear()
    code, text = ps.stamp(PR["number"], PR["repo"], "quick", REPO, gates, evidence)
    ps.drain_notes()
    return code, text


# === 1. A verdict covers a patch, not a SHA ======================================================================
git("switch", "-q", "-c", "feat/x")
H1 = commit("feature", {"a.py": "def f() -> int:\n    return 2\n"})
at("o/r", "41", H1)
code, text = stamp()
check("patch: stamp at H1 records its patch-id", code == 0 and "patch " in text and "1 file(s)" in text, text)
row = json.loads((STATE / "reviews.jsonl").read_text(encoding="utf-8").splitlines()[-1])
wanted = subprocess.run(
    ["git", "patch-id", "--verbatim"], input=git("diff", f"main...{H1}") + "\n", capture_output=True, text=True
).stdout.split()[0]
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

saved = ps.GH_TEXT
ps.GH_TEXT = lambda args, cwd=None: None
at("o/r", "41", H2)
ok, line = ps.review_status(pr_now())
check("patch: a diff gh cannot give -> void, never carried over", not ok and "cannot be read" in line, line)
ps.GH_TEXT = saved
ps.drain_notes()


# === 2. Gate-loosening countersign ==============================================================================
git("switch", "-q", "main")
git("switch", "-q", "-c", "feat/gate")
WIDER = HOOK.replace("status|log", "status|log|push")
G1 = commit("widen the allow pattern", {"scripts/hook.py": WIDER})
LM = "o/lost-mary"
at(LM, "41", G1)
EVIDENCE = "python scripts/replay-commands.py: `git push` now allowed in 3 of 29,998 recorded calls"

code, text = stamp()
check(
    "gate: a stamp of a diff touching a hook, undeclared -> refused, naming the pattern",
    code == 2 and "touches gate surfaces" in text and "a pattern changed - ALLOWED_RE" in text,
    text,
)
code, text = stamp("loosens", "it is fine")
check(
    "gate: --loosens-gate without evidence naming a replay or test -> refused", code == 2 and "evidence" in text, text
)
held, _ = merge("41", LM, T_OWN)
check(
    "gate: no stamp, own review, diff touches a gate -> merge held until the reviewer declares",
    held is not None and "touches gate surfaces" in held and "--keeps-gates" in held,
    str(held),
)
code, text = stamp("loosens", EVIDENCE)
check("gate: --loosens-gate with evidence -> recorded", code == 0 and "countersign" in text, text)
held, _ = merge("41", LM, T_NONE)
check(
    "gate: loosening stamped with evidence, no countersign -> merge held",
    held is not None and "loosens a gate" in held and "pr-state.py countersign 41" in held,
    str(held),
)
held, _ = merge("41", LM, T_OWN)
check(
    "gate: ... and a review in the merging session does not stand in for the countersign",
    held is not None and "loosens a gate" in held,
    str(held),
)

SIGN = f"python scripts/pr-state.py countersign 41 -R {LM}"
STAMPED = shell(
    "s1",
    f'python scripts/pr-state.py reviewed 41 -R {LM} --loosens-gate --evidence "{EVIDENCE}"',
    f"recorded: {LM}#41 reviewed at {G1[:9]} (feat/gate -> main, quick tests)",
)
t_author = transcript("author", [*review("r1"), *STAMPED, *review("r2")])
held = guard.check_stamp(SIGN, t_author, "", str(REPO))
check(
    "gate: countersign from the session that wrote the stamp -> held",
    held is not None and "no owner countersigns its own verdict" in held,
    str(held),
)
held = guard.check_stamp(SIGN, T_NONE, "", str(REPO))
check(
    "gate: countersign with no review in the session -> held",
    held is not None and "countersign 41" in held and "fresh review" in held,
    str(held),
)
other = shell(
    "s9",
    "python scripts/pr-state.py reviewed 50 -R o/x --keeps-gates",
    "recorded: o/x#50 reviewed at 123456789 (b -> main, quick tests)",
)
held = guard.check_stamp(SIGN, transcript("spent", [*review("r1"), *other]), "", str(REPO))
check("gate: countersign whose review a stamp already spent -> held", held is not None, str(held))
failed = shell("s1", f"python scripts/pr-state.py reviewed 41 -R {LM}", "pr-state: gh cannot read PR 41", error=True)
held = guard.check_stamp(SIGN, transcript("failed-stamp", [*failed, *review("r1")]), "", str(REPO))
check("gate: a failed stamp attempt does not make the session the author", held is None, str(held))
held = guard.check_stamp(SIGN + " && git push", transcript("chained", review("r1")), "", str(REPO))
check("gate: countersign chained with another command -> held", held is not None and "alone" in held, str(held))
t_signer = transcript("signer", review("r7"))
held = guard.check_stamp(SIGN, t_signer, "", str(REPO))
check("gate: countersign from another session after its own review -> allowed", held is None, str(held))

ps.PATCHES.clear()
code, text = ps.countersign("41", LM, REPO)
check("gate: pr-state countersign -> recorded", code == 0 and f"recorded: {LM}#41 countersigned at" in text, text)
check("gate: ... the guard reads that line as a stamp's result", guard.RECORDED.search(text) is not None, text)
held, allow = merge("41", LM, T_NONE)
check(
    "gate: stamped with evidence and countersigned -> merge allowed, pinned",
    held is None and allow is not None and allow.command.endswith(f"--match-head-commit {G1}"),
    f"{held} {allow}",
)
code, text = stamp("keeps")
check("gate: once a stamp said it loosens, a later --keeps-gates is refused", code == 2 and "once said" in text, text)

G2 = commit("widen it further", {"scripts/hook.py": WIDER.replace("|push", "|push|reset")})
at(LM, "41", G2)
held, _ = merge("41", LM, T_OWN)
check(
    "gate: a push after the countersign -> held for both a new stamp and a new countersign",
    held is not None and "reviewer's evidence" in held and "a countersign for that patch" in held,
    str(held),
)

ps.GH = lambda args, cwd=None: None
held, _ = merge("41", LM, T_OWN)
check(
    "gate: gh cannot read a PR a stamp marks as loosening -> held, not merged on the own review",
    held is not None and "gh cannot read the PR" in held,
    str(held),
)
held, _ = merge("41", "o/r", T_OWN)
check("gate: ... any other PR falls back to the own review, as before", held is None, str(held))
ps.GH = fake_gh

git("switch", "-q", "main")
git("switch", "-q", "-c", "feat/label")
L1 = commit("harmless", {"b.txt": "base, labelled\n"})
at("o/q", "7", L1, labels=("loosens-gate",))
code, text = stamp("keeps")
check("gate: the loosens-gate label refuses a --keeps-gates stamp", code == 2 and "label" in text, text)
held, _ = merge("7", "o/q", T_OWN)
check("gate: the label holds the merge without a countersign", held is not None and "label" in held, str(held))

at("o/plain", "8", G1)
held, _ = merge("8", "o/plain", T_OWN)
check("gate: the heuristic reads only the repositories GATE_REPOS names", held is None, str(held))
git("switch", "-q", "--detach", G1)
at("p/lost-mary", "9", G1)
code, text = stamp("keeps")
held, _ = merge("9", "p/lost-mary", T_NONE)
check("gate: declared kept by the reviewer -> merge allowed on the stamp", code == 0 and held is None, f"{text} {held}")


# === 3. The heuristic on real diffs =============================================================================
def hits(diff: str, repo: str = "frederikgnie/lost-mary") -> tuple[str, ...]:
    return ps.gate_hits(ps.split_files(diff), repo)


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
