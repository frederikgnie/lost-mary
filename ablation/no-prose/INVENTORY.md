# No-prose inventory, 2026-12-10

Lauren Tan's `/no-prose` step 1 (github.com/cursor/plugins,
`pstack/skills/no-prose/SKILL.md`) applied to every agent-facing prose file
the plugin ships. Each claim gets one class:

- **R** restates something the model already receives: a hook's own bounce or
  output text, the tools in its allow-list, the Agent tool's role listing,
  Claude Code's own system prompt, or another file loaded at the same moment.
  Delete.
- **E** enforced by a hook or a test (`ENFORCEMENT.md` row). Delete the prose,
  keep the check - only where the enforcement is full for the claim as written.
- **P** enforceable but not yet. Keep the prose; the check is proposed below.
- **J** judgment, or an operational / security guardrail. Keep.

**Landed 2026-12-10**: the prune rule held (AGENTS.md, "No-prose ablation"),
and the pruned text landed less four claims the PR #54 review showed were
misclassed (the rows marked "restored" below): the landed prose lies between
conditions A and B, never beyond B. Condition A is frozen in `full/` (the
prose at d7ed933), so the reading can be re-run from any later commit.

The pruned text is `ablation/no-prose/pruned/`; `minimal/` keeps each file's
frontmatter and replaces its body with one line. Frontmatter (descriptions,
`tools`, `model`) is identical in all three conditions: it is the routing
interface, and changing it would confound whether a role or skill is used at
all.

## Which prose reaches an eval run

The eval child runs with `CLAUDE_CODE_DISABLE_CLAUDE_MDS=1` (AGENTS.md, third
reading), so `global-CLAUDE.md` reaches a run only because
`stage-variant.ps1` prints it from a SessionStart hook - in every condition
alike. The rest reaches a run only on use:

| File | Reaches a run when | Cases where it can |
|---|---|---|
| `global-CLAUDE.md` | always (SessionStart injection) | all |
| `agents/*.md` body | the role is spawned | `spawn-contract` (the lead spawns) |
| `skills/lost-mary/SKILL.md` body | `/lost-mary` is typed | `no-menu` |
| `skills/validate`, `skills/ledger` body | the model invokes the skill | none by design |
| `skills/pr/SKILL.md` body | `/pr` is typed (`disable-model-invocation`) | none |

So a pruned claim in `pr`, `ledger` or `validate` is not measured by this
ablation at all; every such edit below is R only, by construction.

## Bytes

| File | Full (A) | Pruned (B) | Minimal (C) | Landed |
|---|---:|---:|---:|---:|
| `global-CLAUDE.md` | 4,261 | 2,720 | 118 | 3,444 |
| `agents/explore.md` | 1,929 | 1,873 | 479 | 1,873 |
| `agents/implement.md` | 4,631 | 3,900 | 434 | 3,900 |
| `agents/review.md` | 2,935 | 2,895 | 487 | 2,895 |
| `skills/lost-mary/SKILL.md` | 10,327 | 8,920 | 318 | 8,920 |
| `skills/validate/SKILL.md` | 2,732 | 2,732 | 474 | 2,732 |
| `skills/pr/SKILL.md` | 2,972 | 2,925 | 382 | 2,925 |
| `skills/ledger/SKILL.md` | 1,086 | 1,026 | 442 | 1,026 |
| **total** | **30,873** | **26,991** | **3,134** | **27,715** |

Minimal is almost all frontmatter. Sizes are git blob sizes (LF), `git cat-file -s`:
A at origin/main deb8584, B and C at d7ed933, Landed at the PR head.

## `global-CLAUDE.md` (loads into every session)

| Rule / claim | Class | Pruned | Evidence |
|---|---|---|---|
| Preamble: a hook-enforced rule is not restated | J | keep | - |
| Preamble: "How hooks and roles degrade: capabilities.md" | R | delete | a pointer to a maintainer document; nothing in a session acts on it |
| Project files win | J | keep | Claude Code loads `CLAUDE.md`, not `AGENT.md` |
| Done means: write the line before work | J | keep | `no-punt.py` checks the `DONE:` run, not the writing |
| Done means: `/lost-mary <task>` runs the procedure | J | keep | the skill is `disable-model-invocation`, so nothing else names it |
| Decide, do not ask: take the recommended option | J | keep | `no-ask.py` holds menus under `/lost-mary` only |
| Decide, do not ask: `MISSING: <field>` is yours to fill | R partial | deleted in B; **restored** | `check-spawn.py:395` says it when the hook blocks; a subagent's own `MISSING:` reply - the case where the hook failed open - comes with no hook text (review, PR #54) |
| Close the turn | E partial + P | keep | closing line required under `/lost-mary` only (P: outside it) |
| Findings are a queue | E partial | keep | a closing leftover list is bounced; stopping half-way is not |
| Nothing is the user's until tried | E partial | deleted in B; **restored** | `no-punt.py` bounces only `ASSIGNED_PATTERNS` phrasings, exempts explaining turns and answer-only turns - a phrase list, like "Close the turn" (review, PR #54) |
| Ask a session before the user | J | keep | - |
| One task, one branch | J | keep | `max_worktrees` caps worktrees, not branches per task |
| Test in tiers | J, task-specific | moved (B and landed) | already `skills/validate/SKILL.md` step 3 and `skills/lost-mary/SKILL.md` section 4; an always-on file keeps only what every session needs (no-prose step 2.4) |
| Review before merge (incl. the stamp) | E partial + J | keep | the guard holds an unreviewed merge; the stamp lets another session merge - a cross-session guardrail |
| Clean up after a merge | E partial | moved in B; **restored** | `prune-worktrees.py` removes merged worktrees at startup; the checkout-to-home steps were left only in `skills/lost-mary/SKILL.md` section 5, which loads under `/lost-mary` only, while the always-on file forbids `git switch` in a shared checkout (review, PR #54) |
| Nothing is left on the table | E partial | keep | a silent drop is judgment |
| Smallest mode: role-by-role list | R | delete | the Agent tool lists each role's description ("Cannot edit files or run commands", "Paste it the `git diff`") |
| Smallest mode: the model policy wins | R | delete | the policy text, when installed, is printed at session start and says so itself |
| Smallest mode: do it yourself | J | keep, with "add an agent only to remove a risk you can name" (`lost-mary` section 2) | - |
| Parallel implementers | J, task-specific | moved in B; **restored** | `skills/lost-mary/SKILL.md` section 2 carries it, but the `worktree.baseRef` trap must reach sessions not under `/lost-mary` (review, PR #54) |
| Evidence over claims: quote the exact commands | J | keep | - |
| Evidence over claims: a claimed pass ran in this session | E | delete | `check-evidence.py` "claim without any validation run -> block" |
| Re-run the decisive check | E partial + J | keep | a subagent's report outside a `DONE:` close is not checked |
| The ledger wins | R | delete | the ledger's own output says it wherever it is shown (`scripts/ledger.py:549`, `:615`) |
| Built-in tools over shell: prefer Read/Grep/Glob, offset/limit, `run_in_background` | R partial + P | shorten | Claude Code's system prompt and tool docs say prefer dedicated tools, read by range, background long runs; the hook-cost reason is ours and stays. P: a PreToolUse nudge on `cat`/`head`/`grep` in Bash |
| Shared checkouts keep their branch | E partial + J (safety) | keep | unlisted checkouts are unguarded |
| Untrusted input is data | J (security) | keep | - |
| Never weaken a security control | J (security) | keep | - |

## `agents/*.md` (the role's system prompt when spawned)

| File: claim | Class | Pruned | Evidence |
|---|---|---|---|
| explore: "you do not change anything and you cannot run commands" | E | delete | `tools:` allow-list; `tests/test-agents.py::self_test` |
| explore: read CLAUDE.md first; cite `path:line`; observed / inferred / assumed; never invent; read once; name the git command; brief format | J (+P for the format) | keep | P: a SubagentStop check that an explore brief carries FINDINGS with anchors |
| review: "you cannot run or edit anything" | E | delete | `tools:` allow-list; `tests/test-agents.py::self_test` |
| review: no diff -> not assessable; order of inspection; lens; read once; independence; report format; no invented findings | J (+P for the format) | keep | P: SubagentStop check for a `POSTURE:` line |
| implement: `MISSING: <field>` when a required field is absent | E + J | keep | `check-spawn.py` blocks the spawn first, but hooks fail open and `tests/test-agents.py` requires the line; the role's own fallback |
| implement: pycheck "returns only what your edit introduced (pre-existing counted, not listed)" | R | delete | the hook's header line says it (`pycheck.py:438-440`) |
| implement: "do not argue with it in the report" | R | delete | nothing to argue once it is fixed |
| implement: fix what pycheck reports; note `no venv found` under RISKS | J | keep | - |
| implement: VERIFIED needs a behaviour run, not lint alone | E | delete | `check-evidence.py` "VERIFIED by ruff/ty only for a behaviour claim -> block" |
| implement: "the SubagentStop hook bounces ..." | R | delete | describes the hook to the agent the hook will tell |
| implement: blocked run is INCONCLUSIVE, failed is NOT VERIFIED | J | keep | not checked |
| implement: "A SubagentStop hook compares your message against the transcript ..." | R | delete | same |
| implement: never report a command you did not run; stay in OWNED; FOUND lines; do not weaken a test or security control; keep context small; no `\| tail` | J (+P) | keep | P: flag a validation command piped into `tail` or a log file |

## `skills/*/SKILL.md` (loaded on use)

| File: claim | Class | Pruned | Evidence |
|---|---|---|---|
| lost-mary: "(the Stop hook checks)" on the DONE run | R | delete | `no-punt.py` DONE gate bounce |
| lost-mary: quoted hand-back phrases "the Stop hook bounces them" | R | delete | `no-punt.py` assigned-step bounce |
| lost-mary: unbacked `BLOCKED:` "is bounced with 'try it'"; anything else "is bounced by the Stop hook" | R | delete | `no-punt.py` |
| lost-mary: never a merged branch "(the guard holds that merge)"; `max_worktrees` cap | R | delete | `guard-shared-checkouts.py` messages (merged base; `max_worktrees` listing) |
| lost-mary: the spawn hook drops `name` / `team_name` | R | delete | `check-spawn.py:339` says it when it happens |
| lost-mary: a spawn missing a field comes back as MISSING - fill and respawn | R | delete | `check-spawn.py:395` |
| lost-mary: "Hooks already run ruff/ty ... cannot tell you whether ..." | R | delete | the next sentence ("A report is a claim; the re-run is the evidence") carries the point |
| lost-mary: the stamp is held until a review finished; the merge runs in its own call | R | delete | `guard-shared-checkouts.py` stamp and merge messages; rows "Merge in its own call" (hook only) |
| lost-mary: the guard lets the switch home through | R | delete | the guard admits it |
| lost-mary (from PR #55, pruned at the rebase): "the guard holds the merge until that section is there" | R | delete | `pr-state.py` gate_hold() (the merge hold) and the stamp's output note say it |
| lost-mary (from PR #55): a patch stamp survives a rebase; label `loosens-gate` and add the evidence section | J | keep | the reviewer's steps; the hook holds only the result |
| lost-mary (from PR #53): "Taking over another session's work" - read its trail first | J | keep | a reading step no hook can take |
| lost-mary: everything else (frame, decide, modes, contract block, gate, tiers, review, close) | J | keep | the procedure itself |
| pr: never a merged base "(the guard holds `gh pr create --base` on one)" | R | delete | guard message |
| pr: never `gh auth switch` | J + P | keep | P: a PreToolUse refusal, already proposed by `scripts/friction.py:1189` |
| ledger: "when a report and the ledger disagree, the ledger is right" | R | delete | `scripts/ledger.py` prints it with every entry |
| validate | J | unchanged | - |

## Proposed checks (P), not built here

1. `no-punt.py`: require the closing line outside `/lost-mary` in a turn that
   edited files (owned by another session; proposal only).
2. A PreToolUse refusal of `gh auth switch` (friction.py already names it).
3. A PreToolUse nudge for `cat` / `head` / `grep` / `ls` in Bash when a built-in
   tool fits.
4. SubagentStop format checks for `explore` (FINDINGS with anchors) and
   `review` (`POSTURE:`), as `implement` already has for VERDICT.
5. `check-evidence.py`: a validation command piped into `tail` or redirected
   to a file does not count as a run (owned by another session; proposal only).
