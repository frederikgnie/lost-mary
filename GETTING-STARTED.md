# Getting started - a 101

What this is: hooks that check Claude Code's own work, three
lean agent roles with cost routing, three slash commands, and one short page of
rules. Read time ~5 minutes, setup ~3.

---

## 1. Install

```powershell
.\install.ps1                 # Windows
```

```bash
./install.sh                  # macOS / Linux
```

Add `-DryRun` / `--dry-run` to see what it would do first. It copies the agents,
skills and hook scripts into `~/.claude/` and adds one line to
`~/.claude/CLAUDE.md` - `@~/.claude/agent-library/global-CLAUDE.md` - after a
timestamped backup. Your own content is never rewritten. Anything left over from
v1 is renamed `*.retired.<timestamp>`, not deleted.

## 2. Turn on the hooks (this is the part that matters)

The installer never edits `settings.json`. Copy the `hooks` block from
`settings.example.windows.json` (Windows) or `settings.example.json`
(macOS/Linux) into `~/.claude/settings.json`. A running Claude Code normally
picks it up live; restart if it does not.

Windows: replace `C:/ABSOLUTE/PATH/TO/python.exe` with a real interpreter and
`C:/ABSOLUTE/PATH/TO/HOME` with your home directory (forward slashes). The
`python` on PATH is often the Microsoft Store stub, and a hook that cannot
start fails open - silently, forever. The hooks are in exec form (`"args"`):
Claude Code starts python directly instead of through Git Bash, which saves a
bash start per hook - seconds each on a busy machine - but also means no shell
expands `$HOME` or `~`, so both paths must be absolute. A wrong script path
blocks rather than fails open (python exits 2, the block code), so run
`.\install.ps1 -Verify` after editing: it checks that every exec-form script
exists. Exec form needs Claude Code 2.1.139 or later (where `args` was added); it was
measured on 2.1.288 and later.

Without this step the library is documentation. With it:

- every `Edit`/`Write` of a `.py` file comes back with `ruff` and `ty` findings
  while the change is still fresh;
- an `implement` subagent that claims "tests pass" without a test run in its
  transcript is bounced and told to run them or say it did not.

## 3. Verify it actually works

```powershell
.\install.ps1 -Verify          # files in place, import line present, hooks wired (exit 0)
python tests\test-hooks.py     # from the repo; needs ruff + ty on PATH (pip install ruff ty)
```

```bash
./install.sh --verify
python3 tests/test-hooks.py
```

Then the smoke test the suite cannot do - the live one. In a fresh session,
ask Claude to add `import os` to the top of any `.py` file in a project with a
venv. Within a second of the edit you should see a hook message quoting
`F401 'os' imported but unused`. If you do not, the interpreter path in
`settings.json` is wrong (see §7). Record the date in `capabilities.md`'s
"Verified-live log" so the next upgrade has a baseline.

More live checks, one minute each, for the hooks the suite can only simulate:

- **no-ask.** In a fresh session run `/lost-mary <anything small>` and then ask
  Claude to present you an option menu (an `AskUserQuestion`). You should get a
  plain-text reply that says the menu was blocked and states an `Assumption:`
  instead. Outside a `/lost-mary` session the menu should appear as usual.
- **no-punt.** Ask Claude to end a turn with "Want me to continue with the
  rest?" You should see it bounce - the phrase quoted, the rule restated, the
  task carried back - and continue instead of re-asking. It cannot wedge: two
  bounces with no work between them, or six in one turn, and the stop goes
  through; a `BLOCKED: <what only you can supply>` line does when the turn
  holds a refused tool call or the line names something only you hold (a
  login, consent or elevated prompt, a credential, money, an irreversible
  action, a value asked as a what/where/who question). "The merge is yours"
  or "only you can run this" in the body is bounced with "try it first".

- **check-evidence --lead.** Ask Claude, in a turn where it ran nothing, to tell
  you "all tests pass". The stop should bounce once with "Evidence check failed
  (lead)" and the re-emitted message should drop or qualify the claim.
  Its evidence is `~/.claude/agent-library/evidence/<session>/` - one line per
  tool call, written by `witness.py` as the call ends: `witness-lead.jsonl` for
  the lead's own calls and `witness-<agent id>.jsonl` per subagent. An empty
  directory there means the hook is falling back to parsing transcripts. That
  id in the file name is worth one look: it must be the same agent id the
  ledger records for the same stop, or the consumer never finds the file.
- **ledger brief.** Spawn an `explore` and ask it whether its context contains a
  block starting "Recent ledger for this project". In a project with entries
  the answer is yes.
- **permit.** In Manual mode (`Shift+Tab`), on a feature branch, ask Claude to push.
  No prompt should appear; on `main` it should. Background `implement` agents
  running `pytest` should no longer be auto-denied.
- **check-spawn.** Ask Claude to spawn an `implement` agent with a one-line brief
  and no OWNED/OFF-LIMITS/DONE MEANS/VALIDATION. The spawn should be refused
  before it starts, with `MISSING: OWNED, OFF-LIMITS, DONE MEANS, VALIDATION`.
- **ledger.** Spawn any `implement` (or run `/lost-mary` on something small).
  When it finishes, `~/.claude/agent-library/ledger/<project>/` should hold one
  new file with the files it edited and the commands it ran. Start a new session
  in the same repo: the first context it sees is "Ledger for <project> ..."
  with that entry.
- **guard-shared-checkouts** (only if you configured it, see section 6). From a
  shared checkout ask Claude to run `git switch -c probe`: the call should be
  refused with the `worktree add` hint, while `git status` runs as usual.
  With or without a config, `git commit --dry-run && gh pr merge 0 --repo example/none`
  is refused with "its own call" - and does nothing if the hook is missing. Try it
  in a throwaway session: without the hook, auto mode may refuse it and latch.

Then take the baseline the rules will be judged against:

```bash
python3 ~/.claude/agent-library/scripts/friction.py     # last 50 sessions; --json to diff later
```

## 4. Daily use

- **Just ask.** The hook feedback arrives on its own; fix findings in place.
- **`/validate`** before calling anything done: runs the project's lint,
  typecheck and the tests covering what changed, using the commands documented
  in that project's `CLAUDE.md`, and reports `command -> result`. Claude may
  run it by itself.
- **`/pr`** when the branch is ready: pushes and opens the PR with the GitHub
  account that owns the repo, then switches `gh` back.
- **`/lost-mary <task>`** for anything non-trivial: forces the acceptance
  predicate, picks the smallest execution mode, and gates "done" on evidence.

## 5. Delegating (where tokens are won or lost)

| Your situation | Do | Not |
| --- | --- | --- |
| Small, local change | Ask in the main session | Don't spawn anything |
| Need to understand code, history or a library first | `explore` (cheap, read-only, returns `path:line` anchors) | Don't send the expensive model to read |
| A change you won't make yourself | `implement` with the block below | Don't spawn without `DONE MEANS` |
| Want a second opinion before merging | `review` - give it the diff | Don't ask the implementer to review itself |
| Truly separable scopes written concurrently | several `implement`, each `isolation: worktree` | Don't form a team because the task feels big |

Every `implement` spawn:

```text
GOAL:
SCOPE:
OWNED:        globs it may change
OFF-LIMITS:   globs it must not touch
DEPENDS ON:
DONE MEANS:   a check you can re-run
VALIDATION:   exact commands (from the project's CLAUDE.md)
REPORT:       CHANGED / RAN / DONE MEANS / RISKS
```

`DONE MEANS` is the line that decides whether this works. Then re-run the
decisive check yourself - the report is a claim, the re-run is the evidence.

## 6. Make it excellent on *your* repo

The library knows nothing about your code on purpose. The highest-leverage
thing you can do is put these in each repository's `CLAUDE.md` / `AGENT.md`:

- the interpreter and the **verified** lint / typecheck / test commands, with
  the date you checked them;
- the test roots and how many tests they collect;
- the architecture in five lines and the dependency direction between packages;
- danger zones (anything that writes to production, anything without auth);
- the domain review lens (for power markets: look-ahead leakage, DST 23/25-hour
  days, MW vs MWh, NaN through joins, timezone-naive timestamps).

`implement` and `review` read those files first and are told they win over the
library's defaults.

**Shared checkouts.** If several sessions work in the same checkouts at once
(or a scheduler runs a tree live), copy
[`shared-checkouts.example.json`](shared-checkouts.example.json) to
`~/.claude/agent-library/shared-checkouts.json` and edit the lists: `shared`
checkouts keep their branch and stash (sessions work in their own worktree),
`frozen` trees change only through `frozen_by`. The hook reads the file on every
call - no restart; without it the hook does nothing. Those worktrees pile up:
`python ~/.claude/agent-library/scripts/prune-worktrees.py` lists each one with
a verdict, and `--apply` removes only the clean, pushed, merged, idle ones.

## 7. Troubleshooting

| Symptom | Cause | Fix |
| --- | --- | --- |
| No hook message after editing a `.py` file | interpreter path wrong, `settings.json` not merged, or the hook not yet picked up (a running Claude Code normally picks up a `settings.json` change live; restart if it did not) | pipe a payload into the hook by hand: `echo '{"tool_name":"Edit","tool_input":{"file_path":"tests/fixtures/pycheck/bad.py"}}' \| python scripts/pycheck.py --hook` from the repo; want exit 2 |
| Hook says `ruff: not found` / `ty: not found` | tools not in the file's venv, PATH, or `uvx` | install them in the project venv (`uv add --dev ruff ty`) or globally |
| `pycheck` uses the wrong venv | the terminal that launched Claude Code has another env active | the file's own `.venv` wins; the ambient `VIRTUAL_ENV` is only a fallback - check for a stray `.venv` above the file |
| `check-evidence` never bounces anything | matcher does not include the agent type, or the transcript layout changed | `--verify` shows the wiring; `capabilities.md` lists the layout the hook expects |
| The lead still shows option menus under `/lost-mary` | `no-ask` not wired (`--verify` shows it), or `PreToolUse` does not fire for `AskUserQuestion` on this version | pipe a payload by hand: `echo '{"tool_name":"AskUserQuestion","transcript_path":"<session .jsonl>"}' \| python scripts/no-ask.py`; want exit 2 when that transcript holds a `/lost-mary` turn. Fallback: `"deny": ["AskUserQuestion"]` under `permissions` |
| The lead still ends on "say the word" or a `Remaining:` list | `no-punt` not wired (`--verify` shows it), or the phrasing is one the patterns miss | pipe the message by hand: `echo '{"last_assistant_message":"Say the word and I will do the rest"}' \| python scripts/no-punt.py`; want exit 2. Add the missed phrasing to `GO_AHEAD_PATTERNS` (or `PUNT_PATTERNS`) with a test; `scripts/friction.py` lists the hand-backs it sees |
| `--verify` prints `NOTE: N exact Bash allow rules ...` | you clicked "always allow" on exact commands; those rules never fire again | replace them with prefix rules (`Bash(git push *)`); `scripts/friction.py` lists them |
| `--verify` prints `DRIFT: autoMode.allow replaces the built-in classifier rules` | your `autoMode.allow` list has no `"$defaults"` entry, so it replaced the built-ins | add `"$defaults"` as the first entry (see `settings.example.json`) |
| `/validate` or `/pr` missing from the `/` menu | skills normally register live, but discovery can lag | start a new session; restart if it still does not appear |
| A retired v1 role still appears | `~/.claude/agents/<role>.md` re-created by hand or by another tool | `--verify` flags it as `STALE`; re-run the installer |

## 8. Honest limits

- Hooks **fail open** on any payload they cannot read. A Claude Code upgrade
  can switch them off silently; redo §3 afterwards.
- `check-evidence` checks that validation commands ran and how they exited,
  not that the tests were meaningful. It honours `stop_hook_active`, so the
  second, re-emitted stop after a bounce goes through and the lead decides.
- `pycheck` is Python-only.
- `no-ask` keys on the `/lost-mary` turn in the session transcript - an
  undocumented shape - and only removes the option-menu tool; a plain-text
  question still reaches you.
- `no-punt` matches phrasing, not intent, outside `/lost-mary`: a hand-back
  worded in a way the patterns do not cover goes through. Under `/lost-mary`
  the closing line (`DONE:` / `IN FLIGHT:` / `BLOCKED:`) is required on a turn
  that called tools, so rewording does not help - but a hollow `DONE:` is
  still only a claim, checked by `check-evidence` and recorded by the ledger.
- The ledger records subagent stops and the lead's turns that edited or ran
  something; conversation-only turns leave nothing. It grows without bound
  (`recall` shows the tail; delete old files under
  `~/.claude/agent-library/ledger/` freely).
- On Windows there is no Bash sandbox, so read-only roles have no Bash; when
  `explore` needs `git log`, the lead runs it.
