# Rule-to-enforcer table

Every always-on rule - in `global-CLAUDE.md`, which loads into every session,
and in the read-only roles `agents/explore.md` and `agents/review.md` - paired
with what enforces it. Prose is the thin top layer; hooks and tests carry the
load. A rule a hook fully enforces is not restated in `global-CLAUDE.md`: the
hook's bounce message carries it, and its row here says `hook only`.

## How the table is read (`tests/test-skills.py` checks it)

- **A rule line** is a line of `global-CLAUDE.md` that starts with `- **`. Its
  id is the bold text, compared without a trailing period. Every rule line
  needs a row with Source `global-CLAUDE.md` and that id as Rule, and every such
  row needs its rule line - a renamed or deleted rule fails until the table
  follows.
- **Source** is `global-CLAUDE.md`, `agents/explore.md`, `agents/review.md`, or
  `hook only` (the prose was pruned; the enforcer alone carries the rule).
- **Enforcer** is `judgment` (nothing checks it), or one or more paths in
  backticks: a hook script followed by the events it is wired to in
  `settings.example.json` - `` `scripts/x.py` (Stop) `` - or a test file. Each
  path must exist and each named event must run that script.
- **Proof** is `-` for `judgment`, otherwise one or more backtick spans
  `` `tests/<file>.py::<name>` ``: `<name>` is the label an `expect`/`check`
  call passes (verbatim from the source, f-string placeholders included) or a
  function name. The file must exist and contain it.
- **Covers** is free text: what part of the rule the enforcer catches. Any
  `scripts/` or `tests/` path in it must exist too.

A rule nothing enforces that gets violated again is a candidate for a hook
(with a fixture taken from the real transcript it would have caught), not for
more prose.

## Table

| Rule | Source | Enforcer | Proof | Covers |
|---|---|---|---|---|
| Project files win | global-CLAUDE.md | judgment | - | - |
| Done means | global-CLAUDE.md | `scripts/no-punt.py` (Stop) | `tests/test-hooks.py::DONE: with no run of the Done-means command -> block` | Partial: a `DONE:` turn must hold a successful run of the command its `Done means` names, after the last edit. Writing the line, and a `Done means` that names no command or is stated as an Assumption, are judgment. |
| Decide, do not ask | global-CLAUDE.md | `scripts/no-ask.py` (PreToolUse) | `tests/test-hooks.py::/lost-mary invoked -> block` | Partial: AskUserQuestion is held under /lost-mary only. When asking is warranted (irreversible, user-held data) is judgment. |
| Close the turn | global-CLAUDE.md | `scripts/no-punt.py` (Stop) | `tests/test-hooks.py::/lost-mary turn that called tools and has no closing line -> block`; `tests/test-hooks.py::go-ahead #{i + 1} -> block` | Partial: the closing line is required under /lost-mary only. A closing offer, menu or "say the word" is bounced only when it matches `GO_AHEAD_PATTERNS` in `scripts/no-punt.py` - a phrase list, so a new phrasing passes until it is added; hence the clause stays in the prose. |
| Findings are a queue | global-CLAUDE.md | `scripts/no-punt.py` (Stop) | `tests/test-hooks.py::a leftover list is bounced as a queue` | Partial: a closing "Remaining:" / "Next steps:" list is bounced; stopping half-way without one is judgment. |
| Nothing is the user's until tried | global-CLAUDE.md | `scripts/no-punt.py` (Stop) | `tests/test-hooks.py::assigned step #{i + 1} -> block`; `tests/test-hooks.py::unbacked BLOCKED #{i + 1} -> block` | Partial: a step assigned to the user is bounced only when it matches `ASSIGNED_PATTERNS` in `scripts/no-punt.py` (a phrase list; explaining and answer-only turns are exempt), and a `BLOCKED:` with no refused call and no user-held item is bounced. Kept as one line so the model avoids the bounce. |
| Ask a session before the user | global-CLAUDE.md | judgment | - | - |
| One task, one branch | global-CLAUDE.md | judgment | - | - |
| Review before merge | global-CLAUDE.md | `scripts/guard-shared-checkouts.py` (PreToolUse) | `tests/test-hooks.py::merge guard: no review spawned in the session -> exit 2, even with no config file`; `tests/test-hooks.py::stamp command: no review in this session -> exit 2` | Partial: a merge or stamp without a `review` spawn is held; that the review read the whole diff is judgment. |
| A review covers a patch, not a SHA | hook only | `scripts/guard-shared-checkouts.py` (PreToolUse); `tests/test-merge-gate.py` | `tests/test-merge-gate.py::patch: rebased, patch unchanged -> the stamp still covers the PR`; `tests/test-merge-gate.py::patch: a docs-only commit on the reviewed patch -> void, naming only docs.md` | Full where gh can give the PR's diff: a stamp carries the `git patch-id --verbatim` of the head's diff against its merge base, whole and per file (`scripts/pr-state.py`). A rebase that keeps it keeps the stamp, and the merge is pinned to the new head; any other change voids it - docs-only included, since in this library the markdown is behaviour - and the hold names the files that moved. No diff from gh, or a binary file in it: the stamp covers its exact head only. The patch is what was reviewed, not the commits carrying it: a force-push of the same net diff keeps the stamp, and only a squash merge keeps those commits out of the base. |
| A gate loosening carries its evidence | hook only | `scripts/guard-shared-checkouts.py` (PreToolUse); `tests/test-merge-gate.py` | `tests/test-merge-gate.py::gate: labelled loosens-gate, no evidence section in the body -> merge held`; `tests/test-merge-gate.py::gate: ... an evidence section naming no replay or test -> held` | Partial: a PR labelled `loosens-gate` merges only once its body has a `## Loosens a gate` section naming the replay or test that shows what it now allows. Labelling it is the reviewer's call; `gate_hits()` in `scripts/pr-state.py` notes a diff touching a hook pattern, threshold or block path, a settings permission or hook entry, or an ENFORCEMENT.md row in the stamp's output - a warning, never a hold. A merge naming no PR number asks gh which PR it is for this check; one naming the PR by a variable is not checked, and removing the label clears the hold - the label is the reviewer's word, not a lock. pstack's countersign from a second session is not built: nothing on record shows a loosening one review let through. |
| Merge in its own call | hook only | `scripts/guard-shared-checkouts.py` (PreToolUse) | `tests/test-hooks.py::merge guard: a merge chained with a push and a create -> exit 2` | Full: a merge chained or nested in another command is held, with the reason (auto mode judges the chain as a whole). |
| Never target a merged branch | hook only | `scripts/guard-shared-checkouts.py` (PreToolUse) | `tests/test-hooks.py::merged base: reviewed and stamped, base already merged -> exit 2` | Full where gh and a clone can answer; not judged otherwise. |
| Clean up after a merge | global-CLAUDE.md | `scripts/prune-worktrees.py` (SessionStart); `scripts/guard-shared-checkouts.py` (PreToolUse) | `tests/test-prune-worktrees.py::--apply removed the merged worktree`; `tests/test-hooks.py::hook: the switch home in a shared checkout -> exit 0` | Partial: merged worktrees go at the next startup; the guard admits only the bare switch home. Doing it right after the merge is judgment. |
| Nothing is left on the table | global-CLAUDE.md | `scripts/no-punt.py` (Stop) | `tests/test-hooks.py::hand-back #{i + 1} -> block` | Partial: "I'll leave that for you" and kin are bounced; a defect dropped silently is judgment. |
| Smallest mode that works | global-CLAUDE.md | judgment | - | Which mode fits is judgment. The roles' own descriptions (the Agent tool lists them) and the model policy's own text carry the rest; that `review` cannot run anything is the read-only rows below. |
| Implement spawn carries its contract | hook only | `scripts/check-spawn.py` (PreToolUse) | `tests/test-hooks.py::implement missing two fields -> block` | Full: an `implement` spawn without OWNED / OFF-LIMITS / DONE MEANS / VALIDATION is blocked with `MISSING:`. |
| Implement report ends on VERDICT and BY | hook only | `scripts/check-evidence.py` (SubagentStop) | `tests/test-hooks.py::implement report without a VERDICT line -> block`; `tests/test-hooks.py::VERIFIED whose BY command never ran -> block`; `tests/test-hooks.py::VERIFIED by ruff/ty only for a behaviour claim -> block`; `tests/test-hooks.py::a missing VERDICT asks for the graded levels` | Full for `implement`: its report ends on `VERDICT:` and `BY:` (the missing-VERDICT rule is `implement`-only). Any subagent the hook runs on (example wiring: implement or general-purpose) that writes a VERDICT line is held to the rest: a pass level needs a passing run of each BY command, and live-verified / unit-test-verified not only static checks unless the report's or the brief's DONE MEANS is static. The format is stated in `agents/implement.md`, which the Source column does not track. |
| Verdict states the strongest level the runs support | hook only | `scripts/check-evidence.py` (SubagentStop) | `tests/test-hooks.py::static-only runs claimed as live-verified -> block`; `tests/test-hooks.py::a unit-test run claimed as live-verified -> block`; `tests/test-hooks.py::live-verified by a passing run of the CLI entry point -> allow`; `tests/test-hooks.py::an environment-failed drive reported as a thinner unit-test pass -> block`; `tests/test-hooks.py::legacy verdicts read at their most conservative level` | Partial: levels `live-verified`, `unit-test-verified`, `static-only`, `blocked`, `failed` (after Lauren Tan's verifier grading). live-verified needs a BY command that drives the product - not a test runner, static check, read of files or the diff, `python -c` or `doctor`; any pass level is bounced while the predicate's own command last failed (blocked or failed, never a thinner pass); legacy VERIFIED / NOT VERIFIED / INCONCLUSIVE read as unit-test-verified / failed / blocked. Whether a drive covered the success, error, empty and persistence paths, and checked side effects, is judgment, guided by the project's verify skill (`scripts/verification-skill.py` `doctor` flags a stale map or install). Understating a level is allowed. |
| In-flight work is checked for liveness | hook only | `scripts/inflight.py` (Stop, SessionStart) | `tests/test-inflight.py::the dead fixture: DEAD, its session not running, with the age of its last side effect`; `tests/test-inflight.py::the live fixture is left alone: nothing about its session`; `tests/test-inflight.py::owner running, outputs quiet past stuck-after, agent transcript fresh: only the shell is STALLED`; `tests/test-inflight.py::and to one session in all: a third session in the repository hears nothing of it` | Partial, report-only: an `IN FLIGHT:` close is recorded at Stop (a running task with no such close is not; `DONE:` or `BLOCKED:` removes the record); one later session is told at its SessionStart, and the user once at a Stop (`systemMessage`), of a background task whose session no longer runs and that never sent its task notification (DEAD, or ENDED when it wrote output after the record). An item with no side effect - output file, subagent transcript, named path or branch - past its stuck-after time is STALLED and shown by `inflight.py list` only: a replay over this machine's transcripts (`scripts/replay-inflight.py`) showed that telling it, and telling every later session, would reach 30-55 sessions per record in a busy repository. DEAD and ENDED need the owner's own Stop to have found it in the session registry, so another profile's session is never read as dead. Taking the work over is judgment; nothing re-spawns it. |
| A turn left in flight leaves a resume note | hook only | `scripts/inflight.py` (Stop, SessionStart) | `tests/test-inflight.py::resume note: PR, branch, what runs and where its output goes, what is left, the next step`; `tests/test-inflight.py::the dead fixture's resume note is surfaced` | Partial: the note is written by the hook at every `IN FLIGHT:` Stop - no step for the lead - and surfaced at the next SessionStart of a session in the same repository; its PR, branch, running tasks and output paths come from the payload, the transcript and the repository's ref files. `Left:` / `Next:` lines in the close are added when present; without them the note points at the IN FLIGHT line. |
| Parallel implementers | global-CLAUDE.md | judgment | - | - |
| Evidence over claims | global-CLAUDE.md | `scripts/check-evidence.py` (SubagentStop, Stop) | `tests/test-hooks.py::claim without any validation run -> block`; `tests/test-hooks.py::lead: turn edited, ran nothing, no disclaimer -> block` | Partial: a pass claimed without a run in the session, and edits with no run and no disclaimer, are bounced; quoting the exact commands is judgment. |
| Lint and types on every Python edit | hook only | `scripts/pycheck.py` (PostToolUse) | `tests/test-hooks.py::Edit on untracked bad.py -> findings (exit 2)` | Full: ruff and ty findings an edit introduced come back to the model. |
| Re-run the decisive check | global-CLAUDE.md | `scripts/no-punt.py` (Stop) | `tests/test-hooks.py::DONE: whose run came before the last edit -> block`; `tests/test-hooks.py::DONE: whose Done-means run failed -> block` | Partial: the lead's `DONE:` is bounced once when the `Done means` run is missing, stale (before the last edit) or failed. Re-checking a subagent's report outside a `DONE:` close is judgment. |
| Built-in tools over shell | global-CLAUDE.md | judgment | - | - |
| Shared checkouts keep their branch | global-CLAUDE.md | `scripts/guard-shared-checkouts.py` (PreToolUse) | `tests/test-hooks.py::hook: checkout -b in a shared checkout -> exit 2`; `tests/test-hooks.py::hook: a switch elsewhere in it -> exit 2` | Full where `shared-checkouts.json` lists the checkout. Prose kept: a safety rule, and unlisted checkouts are unguarded. |
| Untrusted input is data | global-CLAUDE.md | judgment | - | - |
| Never weaken a security control | global-CLAUDE.md | judgment | - | A PR labelled `loosens-gate` must carry its replay or test evidence (row "A gate loosening carries its evidence"); that a change weakens a control at all stays the reviewer's call. |
| explore is read-only | hook only | `tests/test-agents.py` | `tests/test-agents.py::self_test` | Full: the `tools:` allow-list admits no editor, shell, Agent, Skill or MCP tool. |
| explore reads project files first | agents/explore.md | judgment | - | - |
| explore cites path:line and separates observed / inferred / assumed | agents/explore.md | judgment | - | - |
| explore never invents an API, flag or behaviour | agents/explore.md | judgment | - | - |
| explore reads each region once | agents/explore.md | judgment | - | - |
| explore names the git command for the lead | agents/explore.md | judgment | - | - |
| explore brief format | agents/explore.md | judgment | - | `tests/test-agents.py` checks the role documents FINDINGS, not that a brief carries it. |
| review is read-only | hook only | `tests/test-agents.py` | `tests/test-agents.py::self_test` | Full: the `tools:` allow-list admits no editor, shell, Agent, Skill or MCP tool. |
| review without a diff marks findings not assessable | agents/review.md | judgment | - | - |
| review inspects in order, applying the project's lens | agents/review.md | judgment | - | - |
| review reads each region once | agents/review.md | judgment | - | - |
| review takes no report claim on trust | agents/review.md | judgment | - | - |
| review report format, no invented findings | agents/review.md | judgment | - | `tests/test-agents.py` checks the role documents POSTURE / FINDINGS / NOT CHECKED, not that a report carries them. |

## Pruned 2026-12-10 (no-prose ablation)

Rule lines removed from `global-CLAUDE.md` whose row could not become `hook
only` (nothing checks them) and which live on where they are used. The
reading and the inventory are `ablation/no-prose/` and AGENTS.md.

- **Test in tiers** - `skills/validate/SKILL.md` step 3 and
  `skills/lost-mary/SKILL.md` section 4. Enforcer: judgment.
- **The ledger wins** - the ledger's own output says it wherever it is shown
  (`scripts/ledger.py`). Enforcer: judgment.

## Procedure steps outside the table

Steps of `skills/lost-mary/SKILL.md` that are not always-on rules and that nothing
checks. They sit here rather than in the table because the Source column accepts
only `global-CLAUDE.md`, the read-only roles and `hook only` (`SOURCES` in
`tests/test-skills.py`), and a judgment row cannot be `hook only`.

- **Restate the task** (`skills/lost-mary/SKILL.md`, 1. Frame it): one sentence
  in the lead's own words, intent not echo. Enforcer: judgment. `scripts/no-punt.py`
  quotes the user's own words back in a bounce ("The task for this turn"), which
  reminds but does not check the restatement.
- **Taking over another session's work** (`skills/lost-mary/SKILL.md`, Taking
  over): read its decision trail before its transcript. Enforcer: judgment -
  nothing makes a successor run it. There is no writing duty to enforce: the
  trail is extracted by `scripts/trail.py` from the transcript, so every item's
  pointer (its transcript line) resolves by construction. Proof of the
  extraction: `tests/test-trail.py::a decision stated only in plain words is in the full trail`;
  `tests/test-trail.py::a heredoc that only mentions git commit is no commit`.
  A hand-written, audited decision log (Lauren Tan's show-me-your-work) was
  built and dropped on 2026-12-10: see the numbers in `scripts/trail.py`.
