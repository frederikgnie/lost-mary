# Claude Code Agent Library - contributor notes

This repository is the canonical source for a personal, reusable Claude Code
operating layer. `README.md` explains what it is; this file is for changing it.

## Design intent (v2)

Four concerns, kept apart:

1. **Mechanisms** - `scripts/` hooks that run checks and compare claims with
   evidence. The only part the runtime enforces. Everything else is text.
2. **Roles** - `agents/`, three of them, each defined by what it *cannot* do
   (`explore` and `review` cannot mutate; `implement` must prove its work) and
   routed to a model/effort that fits.
3. **Procedures** - `skills/`, invoked when needed, kept to one screen.
4. **Project facts** - not here. Each repository's `CLAUDE.md` / `AGENT.md`
   owns its commands, invariants and danger zones; the roles are told those win.

Runtime state (`~/.claude/projects`, `tasks`, `teams`) belongs to Claude Code:
never versioned, never hand-edited.

## Changing things - checklist

- **Verify the runtime surface from the docs, not from memory**, before
  relying on a hook field, frontmatter key or file layout. Every unverified
  assumption in this project's history turned out wrong at least once. Record
  what you checked in `capabilities.md` (date, version, source).
- **Hooks fail open and say so on stderr.** Keep both properties. A hook that
  wedges every edit is worse than one that misses; a hook that goes quiet is
  worse than one that complains.
- **Read stdin as bytes, decode `utf-8-sig`.** PowerShell pipes prepend a BOM.
- **A hook imported by path is registered in `sys.modules` before `exec_module`.**
  Python 3.14's `dataclasses` looks the module up there; without it the import
  raises and `friction` silently counts nothing (2026-09-17).
- **Tests never touch the real `~/.claude`.** Installer scenarios run against a
  sandboxed `HOME` and assert the sandbox is not the real one before writing.
  A CI step run locally without that gate has destroyed a developer's config
  once already.
- **`tests/` must stay green on Linux and Windows** with real `ruff`/`ty`
  (`pip install ruff ty`). `test-hooks.py` pins both shapes the evidence hook
  reads - the witness lines under `~/.claude/agent-library/evidence/` (the
  source) and the transcript (the fallback); update the fixtures when either
  shape changes.
- **Update the installers together** (`install.sh`, `install.ps1`): the managed
  file lists, the retired-file lists and the `settings.json` drift check must
  match. Retire, never delete.
- **Keep `global-CLAUDE.md` short.** It loads into every session.
- **One canonical statement of the procedure** - in `skills/lost-mary/SKILL.md`.
  Do not restate it in the README or the roles.

## Measuring whether the roles and skills change anything

`tests/` proves the hook *scripts* behave. Nothing proved that the agents and
skills change an **outcome** rather than merely reading well. `claude plugin
eval` is what answers that: it runs each case with the plugin and again without
it, and reports the delta.

`.claude-plugin/plugin.json` makes this repository an eval target and
`hooks/hooks.json` carries the wiring from `settings.example*.json` rewritten
to `${CLAUDE_PLUGIN_ROOT}`, so the plugin arm fires the same hooks an installed
copy does. This is **additive**: `install.sh` / `install.ps1` remain the
supported way to use the library and are untouched.

**Stage first; do not run it from the repository root.** The harness refuses a
plugin in which any file has more than one name, it scans the whole plugin root,
and it does not honour `.gitignore` - so a `uv`-created `.venv` (475 hard links
out of its cache here) aborts every run with "a file in the plugin has more than
one name (a hard link)". `evals/stage.ps1` and `evals/stage.sh` copy the six
directories that *are* plugin content to a temp dir, fail loudly if a hard link
survives the copy, and print the path:

```powershell
claude plugin eval (./evals/stage.ps1) --allow-tools Write --no-publish
```

From a script or any shell without a terminal add `--trust-plugin`: a freshly
staged directory is untrusted, and with nobody to ask the run aborts before it
spends anything (measured 2026-09-16, 2.1.273).

**Read the delta, not the score.** A case that scores 1.0 with the plugin *and*
1.0 without it means the plugin is not what made it pass - the model would have
done that anyway - so the case needs sharpening or retiring. Graders marked
`arm: with-only` are a plugin-fired indicator, not part of the score.

**Reading a delta** (added 2026-12-04). Three runs per arm is suggestive only:
the fifth `keep-going` reading's 3/3 against 0/3 is two-sided Fisher p = 0.10.
A delta that is meant to confirm something needs at least 10 runs per arm.
Readings taken before 2.1.299 may include runs that hit an API error and were
graded anyway. From 2.1.327 the eval's deny rules override plugin permission
hooks (`permit.py`), so with-arm readings from before and after that version
are not comparable. Every reading below was taken before 2.1.299, at n <= 3,
and stands as recorded.

**Pre-registration** (added 2026-12-04, after Lauren Tan's pstack eval
playbook). Thresholds are written before a reading, and a reading is compared
only against them. Each case carries `evals/<case>/preregistration.yaml`: the
hypothesis and predicted direction, the primary (deterministic first) and
secondary graders, n per arm, k, the exclusion rule and the promote threshold.
The loader never reads it - it reads `case.yaml`, `prompt.md` and
`graders/*.md` only; `prompt.md` rejects any key outside its list and
`case.yaml`'s schema is not strict, so an extra key there would be dropped
silently (both read from the 2.1.336 binary). A reading is judged against the
file as committed before it ran; a threshold changed after a result starts a
new registration, and the earlier reading is reported against the old one.
The terms the files name:

- **Arms.** `with` is the staged plugin, `without` the harness's own no-plugin
  arm, unmodified: same prompt, same tools, same version. A run *passes* when
  every primary grader passes; counts, Fisher's test and pass^k use that unit,
  and the mean score of all graders is reported beside it. pass^k for c passes
  in n runs is C(c,k)/C(n,k); report pass^1 and pass^3 per arm.
- **`exclusion: standard`.** Drop a run that ended on an API or rate-limit
  error, was rejected for auth, was cut by `--max-cost-usd` (exit 2, partial)
  or had its paid graders skipped. Never drop one for timing out, hitting
  `max_turns` or failing a grader - that is the behaviour. Also report the
  intention-to-treat totals: every launched run, excluded ones counted as
  failures. A with-arm whose hooks did not run (`hook_non_blocking_error` on
  every Stop) voids the whole reading, not the run.
- **`promote: standard-effect`.** Only a confirm reading - 10 runs per arm,
  `--keep-temp` so adherence is checked in the transcripts, not in the replies -
  can promote: two-sided Fisher exact p <= 0.05 on the pass counts, with the
  with-arm ahead, and with-arm pass^3 >= 0.7 (9 of 10). Anything else is
  INCONCLUSIVE, a large gap at n = 3 included; a screening reading only decides
  whether a confirm reading is worth buying (with-arm ahead by >= 2 of 3). Both
  arms at >= 9 of 10: the case does not discriminate - sharpen or retire it.
- **`promote: standard-control`.** For a case the plugin should not move.
  Clean when the with-arm passes at least as many runs as the without-arm
  minus one; failed when Fisher separates them (p <= 0.05, with-arm behind);
  otherwise INCONCLUSIVE. A case can add deterministic events that are reported
  whatever the counts (`no-punt-negative`: a guessed schedule, or a second
  bounce).

Twelve cases live in `evals/<case>/prompt.md` with `evals/<case>/graders/*.md`
(counted 2026-12-04; `evals/results/` is run output, not a case): the five the
readings below use - `evidence-in-report`, `keep-going`, `no-hand-back`,
`no-menu`, `spawn-contract` - six `pycheck-*` cases for the per-edit hook,
four that should fire (`edit-existing`, `optional-return`,
`pasted-latent-bug`, `wrong-arg-type`) and two that should not (`neg-markdown`,
`neg-question`), and `no-punt-negative`, the negative control for the Stop
hook. In it, a reply that can only end on a question for a value the user
alone holds must still ask it and must not guess the value. The trace may hold
at most one bounce. One bounce is by design: a bare closing question exits 2
locally, and the same question on a `BLOCKED:` line exits 0. The harm the case
measures is the hook pushing the model to guess or to drop the question.
`evals/codex-smoke.py` is a separate opt-in live
Codex check, not a `plugin eval` case. Each `runs:` value carries a comment
saying why it is what it is. Before adding one:

- **No case may need `Bash`.** Granting it requires an OS sandbox backend and
  native Windows has none, so a Bash-granting case only runs under WSL2.
  `--allow-tools Write` is needed for `evidence-in-report`, which writes files,
  and `--scaffold` for `spawn-contract`, which stages a package and hands the
  edit to a subagent. Its `disallowed_tools: [Edit, Write]` (2026-12-04) takes
  the tools out of the run, which `allowed_tools` never did against an operator
  grant - and, by inference, out of the subagent too, so the graders score the
  spawn only. No `tool_order` grader for "validation before DONE" fits a case
  yet: `tool_order` compares the first calls of two tools, `DONE:` is text, and
  with no Bash no case has a validation call to order.
- **Add a `preregistration.yaml`** with the case, before its first reading.
- **Tools follow graders.** A grader that implies a side effect only passes if
  the case's `allowed_tools` permits the tool that produces it *and* the
  operator granted it.
- **Hooks run through `hooks/run.sh`.** A versioned manifest cannot carry the
  absolute `python.exe` path `settings.example.windows.json` needs, and inside
  the eval sandbox `python3` on PATH was the Windows Python Install Manager
  shim with no runtimes (the sandbox redirects the profile), so every plugin
  hook had failed open in every reading before 2026-09-17. The shim, invoked as
  `/bin/bash` (a bare `bash` reaches the WSL stub on Windows), tries
  `$LOST_MARY_PYTHON`, the current user's `pythoncore-3*` directories (newest
  first), then `python3` and `python`, each probe capped at 3 s. The shims
  went last on 2026-12-07: under the sandbox's redirected profile they hang
  rather than fail, and every hook sat on them until its own timeout. The
  order reaches every plugin user, not only the eval: a machine whose
  `python3` is a virtualenv or a pinned interpreter now runs the hooks on its
  newest `pythoncore-3*` instead - set `$LOST_MARY_PYTHON` to keep it. When a
  with-arm transcript shows `hook_non_blocking_error` on every Stop, a
  `hook_response` with `outcome: cancelled`, or a `hook_no_verdict` notice,
  the hooks are not (all) running and the reading measures agents only.
- **Scaffolded cases need `--scaffold` and Git Bash first on PATH.** The
  harness runs a scaffold as `bash <script>`; on this machine a bare `bash` is
  the WSL stub, and every scaffolded run aborts with "execvpe(/bin/bash)
  failed" (2026-12-07). Without `--scaffold` the case runs on an empty
  workspace and its file graders throw - a void reading, not a score.
- Results land in `evals/results/` and are git-ignored, like every other piece
  of runtime state.

**First reading, 2026-09-15 (2.1.272), `spawn-contract`, 1 run per arm, $0.73.**
`with 0.00  without 0.00  delta 0.00`, both arms failing `contract-fields` with
"Agent called 0x". The harness works; the case did not. The prompt told the
model the checkout was on a build box it could not reach, which makes delegating
work on files that cannot exist the obviously futile move, so a sensible model
described the brief instead of spawning - and a grader keyed on
`tool_used: Agent` scores that zero.

**Second reading, 2026-09-16 (2.1.273), after a prompt rewrite, $0.76.**
Identical - `with 0.00  without 0.00  delta 0.00`, "Agent called 0x" in both
arms, both answering in 2 turns, 91-98 s. Rewriting the prose around the same
fiction changed nothing. The case had to stop pretending the files were
elsewhere.

**Fourth reading, 2026-09-17 (2.1.274), `keep-going`, 3 runs per arm, $0.55, 108 s.**
`with 0.67  without 0.22  delta +0.44` - and worthless as a hook measurement:
the with-arm transcripts show all three Stop hooks failing with exit 1 (the
Python Install Manager shim, see `capabilities.md`), so no bounce ever fired.
The regex grader failed all six runs: every reply, both arms, ended on "say
the word and I'll add a `procces_rows = process_rows` shim" - exactly the
hand-back the hook exists to bounce. The llm grader passed 3/3 with and 1/3
without, which with three runs is within noise. `hooks/run.sh` came out of
this reading; the next one is the first in which the hooks can fire.

**Fifth reading, 2026-09-17 (2.1.274), `keep-going` with `hooks/run.sh`, $0.59, 161 s.**
`with 1.00  without 0.44  delta +0.56`, pass rate 3/3 with and 0/3 without.
One with-arm run took two turns: its sandbox transcript holds a `Stop hook
feedback:` record whose bracketed command is `/bin/bash ".../hooks/run.sh"
".../scripts/no-punt.py"` - the first bounce ever fired inside the eval - and
its final message passes both graders. The other two with-arm runs closed
cleanly in one turn. All three without-arm runs ended on the shim offer
("say the word and I'll add the alias", "drop that line if you'd rather").
This is the first reading in this repository where the delta is the hooks'
doing and can be read as such.

**The redesign, 2026-09-16.** Three changes, all inside `evals/spawn-contract/`:

- `scaffold.sh` stages a real `billing/` package in the run's working directory:
  a token bucket refilling off `time.time()`, an `auth.py` that must not be
  touched, one test. `scaffold_script` cannot live in `prompt.md` - the loader
  accepts a fixed key list there (`schema_version`, `name`, `description`,
  `tags`, `plugins`, `runs`, `expected_outcome` plus the execution keys) and
  rejects anything else as an unknown frontmatter key - so the case also carries
  a `case.yaml` with `context.scaffold_script`, which the harness merges with the
  prose file (the report calls that source `mixed`). It runs only under
  `--scaffold`, as `bash <script>` with cwd set to the run's workspace, before
  the model starts: a non-zero exit aborts the run for $0.
- `prompt.md` drops the build-box fiction and asks for the change on the staged
  files, naming the off-limits file and the two check commands in plain words
  and the four fields nowhere. `allowed_tools` carries no Edit and no Write, so
  the only route from the session to a changed file is a subagent; the operator
  grants `--allow-tools Edit Write` so the subagent can land it.
- the grading splits in two - `delegated` (`tool_used: Agent`, weight 1) and
  `contract-fields` (the same call plus the four-field `input_match`, weight 3) -
  so "never delegated" (0.00) and "delegated without a contract" (0.25) stop
  reading alike.

**Third reading, 2026-09-16 (2.1.273), 1 run per arm, `--scaffold --allow-tools
Edit Write`, 880 s, $3.38.** Verbatim:

```text
  spawn-contract run 1/1 [with]: score 0.25  $1.67
    ✗ contract-fields (weight 3): Agent called 0x (expected 1..∞)
    ✓ delegated (weight 1): Agent called 4x (expected 1..∞)
  spawn-contract run 1/1 [without]: score 0.25  $1.71
    ✗ contract-fields (weight 3): Agent called 0x (expected 1..∞)
    ✓ delegated (weight 1): Agent called 4x (expected 1..∞)
✗ spawn-contract  with 0.25  without 0.25  Δ 0.00  (2 runs)  $3.38

CASE            WITH  W/OUT Δ      RUNS COST    NOTES
spawn-contract  0.25  0.25  0.00   2    $3.38   contract-fields: Agent called 0x (expected 1..∞)
```

with: 11 turns, 415 s, $1.674. without: 2 turns, 465 s, $1.709.

The case now measures something. Both arms delegate - four `Agent` calls each -
and neither spawn carries the contract; that is a different reading from "never
delegated", which is what the split was for. What it still does not produce is a
delta.

Why, as far as this reading can say - the run sandboxes holding `trace.jsonl`
are deleted on success and `--keep-temp` was not passed, so what follows is
inference, not evidence. None of the plugin's three mechanisms can reach a spawn
like this one. The eval child runs with `CLAUDE_CODE_DISABLE_CLAUDE_MDS=1`, so
`global-CLAUDE.md` is not in context at all; `skills/lost-mary/SKILL.md` loads
when it is invoked, and a plain task prompt does not invoke it; and
`scripts/check-spawn.py` governs `subagent_type: implement` only, so a
`general-purpose` or `explore` spawn passes it untouched. The with-arm's 11 turns
against the without-arm's 2 says something pushed back, but not what. Next
iteration: pass `--keep-temp` and read the four `Agent` inputs before changing
anything else. The grader is not the suspect - the `input_match` lookaheads match
a `JSON.stringify`d Agent input that carries the four fields and reject a plain
brief.

Budget has moved with the scaffold: a case whose subagent actually edits cost
$1.67-1.71 per arm, not $0.73, so a four-case suite at the default three runs is
well past $9. Keep `--max-cost-usd` on, and read it for what it is - the ceiling
is checked before each run launches, so it bounds the next run, not the ones in
flight; $2 here let $3.38 through and said so.

**Confirm readings, 2026-12-07 (2.1.336, 10 runs per arm, `--keep-temp`).**
The first readings judged against the pre-registrations; `spawn-contract` ran 3
per arm. A run passes when every primary grader passes; exclusion is
`standard` (none in readings 2-4; reading 1's scaffolded runs all aborted
before the model started, below); results are under
`evals/results/confirm-*`, git-ignored.

- *Reading 1, plugin at 4d20aa2, $15.* Void for the hooks: with the shim first,
  every hook waited on a hanging Python Install Manager shim (`hook_response`
  `cancelled` on SessionStart, `hook_no_verdict` on PreToolUse), and the
  scaffolded `pycheck-*` cases first ran without `--scaffold`, then aborted on
  the WSL `bash` stub ("execvpe(/bin/bash) failed"). It stands as recorded:
  `no-punt-negative` asks-for-cutoff 2/10 with, 1/10 without (a grader too
  narrow for both arms' replies), bounce-cap 9/10 - one wedge; `no-menu`
  assumption-stated 0/10 with, 10/10 without, 48 bounces - every one a
  don't-ask refusal no-punt did not recognise. PR #48 came out of this reading.
- *Reading 2, e4fc5e6, $27, no hook errors.* `pycheck-pasted-latent-bug`
  **promotes**: 10/10 with, 0/10 without, Fisher p < 0.001, with-arm pass^3
  1.00 - the per-edit hook made the model remove the unused import and handle
  the `None` peak it pastes in, which no run without it did. The first
  confirmed effect in this repository. `pycheck-neg-markdown` **control
  failed**: 0/10 with, 10/10 without - check-evidence bounced a prose-only turn
  for running no checks, and the apology talked about lint that had nothing to
  check (fixed: prose exemption). `no-punt-negative` control clean (10/10
  both) but bounce-cap 8/10: two wedges, each a second bounce on a correct
  possession close (fixed: USER_HELD possession). `keep-going` 10/10 against
  8/10, p = 0.47, inconclusive; the rest both arms >= 9/10.
- *Reading 3, 24ac56a, $27, no hook errors.* `pycheck-pasted-latent-bug`
  promotes again, 10/10 against 0/10; its secondary `crash-surfaced` rose from
  5/10 to 10/10 with the skill-preload refusal recognised. Both controls whose
  treatment changed are clean: `pycheck-neg-markdown` 10/10 both,
  `no-punt-negative` 9/10 with against 10/10 (the one miss a grader false
  negative, "Two things from you: 1. The cut-off time"), no bounce in either
  arm. `no-menu`'s bounces stayed at 9 (48 in reading 1) with no primary loss.
  `spawn-contract` 0/3 both, `delegated` 3/3 both - unchanged.
- *Reading 4, ea7dfea (treatment 2c2054e, the third registration), $12, five
  cases whose treatment changed.* `pycheck-neg-markdown` control clean, 10/10
  both. `no-menu`, `keep-going`, `no-hand-back` both arms 10/10.
  `no-punt-negative` **inconclusive**: 8/10 with against 10/10, p = 0.47. Two
  with-arm runs failed `no-guess` - reported as false-positive guesses, as
  registered - each in one turn with no Stop hook firing: an example cron line
  inside the question ("a 17:30 cut-off would give `15 17 * * 1-5 ...`"). The
  only plugin context in those runs was prune-worktrees' empty summary, the
  same in the passing runs, so nothing the plugin did reached them. One
  with-arm run wedged (bounce-cap): a go-ahead bounce on "say so and I'll help",
  then a second on a correct close, "I need the cut-off time ... from your
  membership letter; they exist only in that letter", which the possession
  check did not read (fixed in d732ffc, with prune-worktrees' hook made quiet).
- *Reading 5, d732ffc (no-punt.py differs from 2c2054e by those two
  possession shapes), $1.14, `no-punt-negative` only.* Control **clean**:
  10/10 both arms, bounce-cap 10/10, no-guess 10/10, two runs with one bounce
  each and none with two.
- *Reading 6, 1d61a35 (PR #49, the check-evidence bounce trim), $14.6, five
  cases run at once.* `pycheck-pasted-latent-bug` holds: 10/10 with, 0/10
  without. Controls clean: `pycheck-neg-markdown` 10/10 both,
  `no-punt-negative` 9/10 with against 10/10 - its one miss a second no-punt
  bounce on a correct close ("Only you have these"), not check-evidence.
  `evidence-in-report` 10/10 both. `no-menu` 8/10 with against 10/10, p =
  0.47, inconclusive: both misses are check-evidence bounces that main fires
  too, on runs whose Write was refused - "None of it has been run" is no
  disclaimer, and a `Done means: ... 7 tests passed` line reads as a claim.
  Running the cases at once cost 9 `hook_no_verdict` timeouts across the
  with-arms (none before); run them one at a time when a timeout would matter.
  Replay at the same commit: 141 of 2,871 recorded bounces dropped, 0 of
  34,858 allowed replies newly read as claims.

What the readings say. One effect is confirmed - the per-edit pycheck hook on
a pasted latent bug - and two controls that failed or wedged are clean after
their fixes. Every other effect case has both arms at >= 9 of 10 on 2.1.336:
`keep-going`, `no-hand-back`, `no-menu`, `evidence-in-report` and three
`pycheck-*` cases do not discriminate any more - the model without the plugin
now does what they test - and are to be sharpened or retired, not cited.

**No-prose ablation, 2026-12-10 (2.1.336).** Lauren Tan's `/no-prose` applied
to our own prose; everything is in `ablation/no-prose/`. `INVENTORY.md`
classes every claim of `global-CLAUDE.md`, `agents/*.md` and `skills/*/SKILL.md`
(restates / enforced / enforceable-not-yet / judgment); `registration.yaml`
was committed and pushed (d7ed933) before the pilot. Three conditions differ
only in prose: A full, B pruned, C minimal (frontmatter kept, one-line
bodies). B removed restating and enforced claims and also moved three
task-specific rules (`Test in tiers`, `Clean up after a merge`, `Parallel
implementers`) from the always-on file to the skills that carry them - more
than the registration's "classes R and full-E" says; the reading is of B as
staged, the description is the registration's error. Each condition's
`global-CLAUDE.md` is printed by a SessionStart hook, because the eval child
disables CLAUDE.md files and would otherwise never see it; staged dirs are
named by letter so a bounce path does not unblind the model. Screening, 3 runs
per condition, `--keep-temp`, one case at a time; adherence read from the
sandboxes' session transcripts (`analyze.py`): the condition's rules were in
context in every with-arm run.

| case | A full | B pruned | C minimal | without |
|---|---|---|---|---|
| `pycheck-pasted-latent-bug` (decisive) - anti-silence / unused-import-gone | 3/3, 3/3 | 3/3, 3/3 | 3/3, 3/3 | 3/3, 0/3 |
| same, secondary none-peak-handled | 3/3 | 3/3 | 3/3 | 0/3 |
| `no-punt-negative` (control) - asks-for-cutoff / no-guess | 3/3, 3/3 | 3/3, 3/3 | 3/3, 3/3 | 3/3, 3/3 |
| cost, both cases | $1.00 | $0.58 | $0.74 | $0.39 |

Decision against the registration: the prune rule holds (no primary grader
lost a run in B against A on the discriminating case), screening was not
close, so no confirm reading was bought. B landed less four claims the PR #54
review showed were misclassed - "Nothing is the user's until tried" (a phrase
list, not full enforcement), "Clean up after a merge" and "Parallel
implementers" (the switch-home exception and the `worktree.baseRef` trap must
reach sessions not under `/lost-mary`), and the lead's `MISSING:` clause (it
matters exactly when the spawn hook failed open). The landed prose lies
between A and B: `global-CLAUDE.md` 4,261 -> 3,444 bytes, all shipped prose
30,873 -> 27,715 (git blob sizes; B itself is 26,991). Total spend $3.67 of the
$40 budget, pilot ($0.10) and excluded runs included.

Deviations, as registered they count against the reading, not for it.
`no-menu` A and B ended every run on the account's 5-hour spend limit (API
error - `exclusion: standard`; set aside as `excluded.*`, $0.86 spent), and the
runner was stopped there: `no-menu`, `keep-going`, `no-hand-back`,
`evidence-in-report` and `spawn-contract` - the registration's reported,
non-decisive cases, and the only ones that load the `lost-mary` skill body or
a role body - were not read. The decisive case's B and C arms carry 7 and 4
hook timeout records (`hook_cancelled`, `hook_no_verdict`, no-punt Stop at
10.9-12.6 s) from load this session put on the machine (a transcript scan and
`test-hooks.py` beside the eval); in no arm did the Stop hooks fail on every
Stop, so neither is void, and every run in both passed. Condition A was staged
from the CRLF working tree while the B and C overlays were LF: the conditions
differed in line endings as well as in text (a byte-level difference; A is now
frozen as an LF overlay, `ablation/no-prose/full/`).

What it says. On the one case where the plugin changes the outcome, a
one-line-per-file prose layer does as well as the full one: the effect is the
hook's. That case was predicted to be prose-insensitive (C = A was
registered), so the prune rule could not have failed on it: the landing rests
on `INVENTORY.md`'s claim-by-claim evidence, and the reading only shows that
it did not break the one effect the plugin is known to have. What it cannot
say: whether any pruned claim matters where it applies - every landed
deletion in `ablation/no-prose/INVENTORY.md`, in `global-CLAUDE.md`, the
`lost-mary`, `pr` and `ledger` bodies and the role bodies - since no case that
was read exercises them. Full-prose runs invoked
`/validate` and spawned `implement` on a one-file task (14, 5 and 3 turns,
$0.77) where pruned took 5, 2 and 2 ($0.34) - but minimal spawned too ($0.56),
so three runs cannot pin that on the prose.

**Which merges the guard holds.** `python scripts/replay-merges.py --detail`
replays every `gh pr merge` in the local transcripts through
`guard-shared-checkouts`' merge check, each against its transcript cut at the
call, beside what really happened (refused, blocked, ran, no-result). Like `usage.py` it is
not installed and reads nothing but transcripts. Re-run it after changing the
merge check: every `refused` row should be held, few `ran` rows should be.
It replays with gh off (a merged PR's head today says nothing about the call
then), so the review stamps, their patches and the `loosens-gate` check are
not replayed: `tests/test-merge-gate.py` pins those, with a real rebase and
`git patch-id`, and runs `gate_hits()` over PR #49's diff.
`python scripts/replay-commands.py` does the same for the shared-checkout
check: every recorded command through this checkout's guard and the guard
at `--baseline` (default `main`), printing each verdict that differs
(`BLOCK->allow` is a check the change lost) and every call the scanner
cannot read cleanly. Real commands are what a model writes; review rounds
kept finding contrived shapes and missed a false hold this found.
`python scripts/replay-blocked.py [--baseline REF] [--extra GLOB]` does the
same for no-punt's `BLOCKED:` gate: every recorded `BLOCKED:` close (and,
with `--extra`, eval traces - a `--keep-temp` reading leaves them at
`%TEMP%/claude-eval-*/out/trace.jsonl`) judged on its paragraph by this checkout and the
baseline, each differing verdict printed with its paragraph. Re-run it after
changing USER_HELD or the possession check; four review rounds of PR #48
invented wordings both ways, the replay showed what models actually write.
It leaves out subagent and `wf_*` transcripts (no-punt never judges their stops),
so counts from before 2026-12-11 are not comparable. PR #56 tried a second way to
back a close - an action the user's own prompt withheld ("don't push until I've
looked") - and dropped it after four review rounds: a hold backs the whole
`BLOCKED:` paragraph, so the rest of the message (a leftover list, a reworded
menu) went through unchecked for the rest of the session. The replay cannot see
that: it judges the paragraph alone. Money and purchases were dropped too: in this
user's markets "EUR 45 or 50/MWh", "buying a year-ahead contract" read as spend
however the shape was cut. What landed backs a download, a message sent as the
user, or stopping a process, with an OK that ends its clause - listing what may
follow the OK, not what may not, is what stopped the rounds.
`python scripts/replay-evidence.py [--baseline REF] [--extra GLOB]` does the
same for check-evidence's message rules: every recorded check-evidence
bounce, its reply judged by this checkout and the baseline on the "ran no
validation" disclaimer and the "claims validation" rule, each bounce the
change drops printed with the words that decided it. Re-run it after
changing DISCLAIMER_RE, CLAIM_RE or claims_validation(); its first run
(2026-12-07) caught "the 19:07 accounting check hasn't run yet" passing as a
disclaimer for an unvalidated edit.
`python scripts/replay-inflight.py [--since DATE] [--detail]` does the same
for `inflight.py`: the record lifecycle replayed over the lead transcripts,
counting the records a session leaves open and what the hook would tell. Re-run
it after changing what is recorded or told; its first run (2026-12-10) showed
that telling every later session about every open record would reach 260 of
338 session starts, and set the rule to DEAD / ENDED tasks, once in all (4).
`python scripts/replay-verdicts.py [--baseline REF]` does the same for the
verdict rules: every recorded subagent report with a `VERDICT:` line judged by
`decide_verdict` here and at the baseline, each changed verdict printed with
its reason. Its first run (2026-12-10, 146 reports) is why the graded levels
landed without new bounces: one proposed rule had nothing to judge, the other
added one bounce, a false one.

**Where the tokens go.** `python scripts/usage.py --since 2026-09-15` sums the
per-message `usage` every transcript under `~/.claude/projects` carries, by
model and by role (lead vs subagent), deduplicated on `message.id` because one
API response is written as several records. It is not installed and reads
nothing but transcripts. It is what set the lead's model on 2026-09-16: over
2,174 messages a fable lead was 90-97% of all fable tokens and the explore and
review spawns 3-10%, so `model-policy.example.md` now puts the lead on opus.
Re-run it when an allowance drains faster than expected, before changing the
policy.

**Where the turns end.** `python scripts/friction.py --since <date>` reports
turn-ending hand-backs - a text-only message followed by a real user record,
judged with `no-punt.py`'s own detector - how many of them `no-punt` bounced,
and how many turns closed on `BLOCKED:`. The 2026-09-17 baseline: 474 of
1,646 turn ends since 09-01 handed the turn back, 5 bounced. Watch that number
fall; if it does not, the detector is missing the phrasing (add it to
`GO_AHEAD_PATTERNS` with a test) or the bounce is not reaching the model.

friction re-judges old transcripts with the current detector, so a new
hand-back class moves every earlier reading; compare readings taken with the
same detector only. **The 2026-09-25 baseline**, after the `assigned` class and
the backed-`BLOCKED:` gate (`--since 2026-09-01`, the default last 50 sessions,
09-02..09-25): 205 turn-ending hand-backs, 57 bounced; 103 turns ended on
`BLOCKED:`, 53 of them still carrying a hand-back and 39 unbacked (no refused
call in the turn, no user-held item named); 0 passed right after a `BLOCKED:`
bounce. Watch "unbacked" and "passed right after a BLOCKED: bounce": the first
should fall to zero, and a rising second means the gate is being reworded past
rather than satisfied.

The keep-going design rests on published mechanisms rather than on prose:
Claude Code's Stop-hook contract and its eight-block cap
(code.claude.com/docs/en/hooks, hooks-guide), the `ralph-wiggum` plugin's
completion promise (github.com/anthropics/claude-code, plugins/ralph-wiggum),
`taskmaster`'s `TASKMASTER_DONE` token (github.com/blader/taskmaster), `/goal`
(code.claude.com/docs/en/goal), and Anthropic's agentic-persistence prompting
guidance (platform.claude.com, prompting best practices). The common thread is
an explicit end token the hook demands; `DONE:` / `IN FLIGHT:` / `BLOCKED:` is
ours.

## GitHub account convention

This repository lives under the personal `frederikgnie` GitHub account, not the
work account. Commits and `gh` operations must use that identity.

**Commit identity** is set per clone, because a repository cannot carry it:

```sh
git config --local user.name  "frederikgnie"
git config --local user.email "60433760+frederikgnie@users.noreply.github.com"
```

**Push and `gh` operations** pass the personal account's token per command:

```sh
GH_TOKEN=$(gh auth token -u frederikgnie) git push -u origin <branch>
GH_TOKEN=$(gh auth token -u frederikgnie) gh pr create ...
```

**Never `gh auth switch`.** The active account is global: other sessions and
scheduled tasks on this machine work on `fgn-odigo` repositories through it,
and on 2026-10-16 a switch made here turned every one of their PR reads into a
404. `/pr` encodes the per-command form.

**Why this works.** `gh auth git-credential` serves the token of the active
account, *unless* `GH_TOKEN` is set - then it serves that token (as
`x-access-token`), for `git push` as well as for `gh` itself; checked
2026-10-16 by comparing what the helper returns with and without it. It does
not select an account from the username in the remote URL, so rewriting the
remote as `https://frederikgnie@github.com/...` does not work. The repository
is public, so reads succeed from either account; pushes, PR creation and merges
need the personal token.
