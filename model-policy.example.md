# Model policy

Copy to `~/.claude/agent-library/model-policy.md` and edit. The SessionStart hook in the
example settings prints it into every session, where it wins over the roles'
frontmatter defaults - so keep it short: it is re-injected on every compaction.

Routing: all three roles on opus (since 2026-09-28). Never sonnet for code.
Pass `model:` on a spawn only to move off that default, and say why -
`model: fable` for a long unsupervised run or a problem opus has failed twice.
Why, as of 2026-12-04: Fable 5.2 (2026-11-09) leads Opus 5.5 on Anthropic's
benchmarks and roughly ties it on independent ones; it costs $8/$40 per MTok
against $4/$20 (cache reads $0.20 for both); on Max/Ultra it draws a separate
weekly limit, then usage credits; and Anthropic's own guidance is to start
with Opus 5.5.

The lead runs on opus (`/model opus`, persists). Measured 2026-09-15/16 over
2,174 messages: a fable lead was 90-97% of all fable tokens - 302 messages at
337K context each (measured before 2.1.334 moved auto-compact to ~400K on
most 1M models; do not compare later figures with it) - and the explore/review
spawns 3-10%. Moving the lead was the whole saving then; the spawns followed on
2026-09-28. `/model fable` for a session where the framing itself is the hard
part - it persists, so switch back.

`fallbackModel` covers overload and unavailable only - never a usage or spend
limit. The spawn hook covers that for spawns: once a Fable spawn has failed on
usage credits, `check-spawn` runs every fable spawn (an explicit `model: fable`,
a role file that names fable, or a role with no `model:` line or
`model: inherit` under `CLAUDE_CODE_SUBAGENT_MODEL=fable`) on `opus` - the
newest Opus - for the next 6 hours, then lets one spawn try Fable again while
the rest stay on Opus. The spawns already running when the limit first hits
fail: spawn them again unchanged.
`LOST_MARY_FABLE=off` forces Opus, `=on` disables the switch. A fable LEAD at
the cap raises a usage-credits consent prompt that Remote Control cannot
display, so the session just stops answering until `/model opus` (works from
the phone). Unverified since 2.1.323 (2026-11-12) replaced that prompt with a
stop / usage credits / upgrade menu - re-check before relying on it.
