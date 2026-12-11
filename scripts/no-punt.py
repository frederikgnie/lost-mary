#!/usr/bin/env python3
"""no-punt: Stop / SubagentStop hook that bounces a final message which hands the turn back to the user.

Why this exists
---------------
Two rules in global-CLAUDE.md say when a turn is over: "Nothing is left on the
table" (a defect the agent finds is fixed in place, delegated to its own
`implement`, or pinned by a failing test - never "I'll leave that for you") and
"Decide, do not ask" (the option you would mark recommended is the decision).
Rules get forgotten. Measured over every lead transcript on this machine since
2026-09-01: of 1,646 turn-ending messages, 279 stopped to ask for a go-ahead -
"Say the word and I'll...", "Want me to...?", "Standing by", "your call", a
closing menu question - and the user's replies were "then do it?", "why do you
ask for my permission?", "go". The first version of this hook knew only the
first rule's phrasing and had bounced 5 of them.

What it does
------------
Reads the final message of the turn and blocks the stop when the message

  parked     hands a defect to the user - "I'll leave that for you", "left
             staging to you", "you may want to fix" - anywhere in the message;
  go-ahead   stops for the user's word in its closing paragraphs - "say the
             word", "want me to", "if you'd like", "standing by", "your call",
             "let me know", "not going to ... unprompted";
  assigned   names the user as the one who will do a step - "the merge is
             yours", "only you can run", "you'll need to run", "run this
             yourself", "the retag is the user's step" - anywhere in the
             message, DONE: line or not. Measured 2026-09-25 over the
             transcripts since 09-18: 83 turns ended on BLOCKED: against 46
             other hand-backs, and the phrasing above carried steps the
             session could have taken (a command it never ran, a merge the
             allow rule covers, a probe another session could run);
  remaining  closes on a label that lists work as still open - "Remaining:",
             "Next steps:", "Pending:" - a queue presented as a report;
  question   ends on a question, which at the end of a turn is asked of the
             user - "Which first?", "Commit it or bin it?";
  unclosed   under /lost-mary only: a turn that edited, ran or delegated
             something and ends without a closing line. The procedure ends a
             turn in one of three states, each an explicit, auditable line -
             `DONE: <the check re-run and what it showed>`, `IN FLIGHT: <the
             named agent or branch that carries the rest>`, `BLOCKED: <what
             only the user can supply, or the irreversible action>`. Requiring
             the line is what the working designs share (a completion token,
             not phrase matching): a message that merely lists leftovers cannot
             pass by rewording;
  unproven   closes on `DONE:` while the turn's `Done means:` line names a
             runnable command in backticks, and the turn holds no successful
             run of it after its last edit (the exit condition is stated first
             and never relaxed). A chained command (`ruff check . && pytest`)
             needs a passing run of each part; a `cd` part drops out. Every
             edit counts, a sibling worktree's too, except a file under the
             system temp dir (`tempfile.gettempdir()`, 8.3 and long spellings
             alike): a scratchpad note written after the run does not make it
             stale. Runs are read from the
             lead's witness lines (`scripts/witness.py`, this turn's
             `prompt_id`), the transcript when there are none. A run matches as
             check-evidence.py's `runs_command` decides (imported, not copied):
             one segment of the call starts with the same program and carries
             the rest of the command's core tokens - so `ruff check tests/x.py`
             is no run of `python tests/x.py`. A `Done means` that is an
             `Assumption:` or has no command in backticks is judgment, never
             bounced. Asked once per turn: the second unproven `DONE:` passes
             with a notice and the lead's claim stands as written.

`BLOCKED:` ends the turn when it is backed - it is the lead's twin of a
subagent's `MISSING: <field>`, and a claim like any other. Backed means the
turn's transcript holds a refused tool call (the result of a call the
auto-mode classifier or the user denied - the model tried), or the BLOCKED
paragraph names something only the user holds: their identity (a login, a
consent screen, an elevated prompt), a credential, money, an irreversible
action, or a value asked for as a what/where/who question. A `BLOCKED:` with
neither is bounced: try it, and the refusal - if one comes - is the evidence.
friction.py counts BLOCKED stops, what else they carried and how many were
unbacked, so they can be audited. The bounce quotes the phrase, restates the
rule, names the way out and carries back the turn's own task and its `Done
means` line, so the model re-reads the whole ask rather than the last item.

Loop guard, from the transcript rather than a state file: this hook's own
feedback records in the current turn (the records carrying the payload's
`prompt_id`; when that matches nothing, or without one, since the last real
prompt). Two bounces in a row with no tool call between them mean the model
only rephrased - the third stop is allowed, with a notice; with work in between
it is bounced again, up to six in one turn (Claude Code's own override is eight
without progress, and every bounce re-bills the whole context). When no turn can
be counted at all - no transcript, an unreadable one, one without a single
prompt - `stop_hook_active` keeps the old one-strike rule: the re-emitted stop
is allowed.

Quoted text is neutralised (double quotes, backtick spans and fenced blocks
become the word QUOTED; markdown `>` lines are dropped), so restating a rule -
never "I'll leave that for you" - is not a violation, while "I'll leave
`loader.py` for you" still is. A negated phrase ("nothing is left for you",
"without waiting for your go-ahead") is the opposite claim and is allowed.

Wiring: Stop (the lead). SubagentStop only with a matcher on roles that report
rather than plan - an `explore` brief legitimately ends on a `Next steps:`
section, which is its deliverable, not a hand-back. Exit 2 blocks the stop and
returns stderr to the model; exit 0 allows. Fails OPEN, with a notice on stderr,
when the payload cannot be read or no final message can be found.

Runtime dependencies (see capabilities.md): stdin fields `last_assistant_message`
(preferred), `prompt_id`, `stop_hook_active`, `agent_id` (present on a
subagent); the transcript at `agent_transcript_path` / `transcript_path` for
the fallback message and for the turn's records - `promptId` on user records
(a Stop block's feedback record carries the same one as its prompt, observed
2026-09-17), a Stop block recorded as a `user` record whose string content
starts `Stop hook feedback:\\n[<hook command>]: ` and carries this hook's own
header, a slash command recorded as a `user` record whose string content
starts with the command tags, and a refused tool call recorded as a
`tool_result` whose body starts with one of REFUSAL_MARKERS (observed
2026-09-25, 2.1.281: "Permission for this action was denied by the Claude Code
auto mode classifier. Reason: [...]", "The user doesn't want to proceed with
this tool use."; the tuple is kept equal to friction.py's by the tests). The
completion gate also reads `session_id`, `cwd`, the sibling `check-evidence.py`
(loaded by path; when it cannot be loaded the gate alone fails open, with a
notice) and the lead's witness lines at
`<EVIDENCE_ROOT>/<session_id>/witness-lead.jsonl` (`prompt_id`, `tool`,
`event`, `command`, `interrupted`, `text` - the format `scripts/witness.py`
documents), and transcript `tool_use` / `tool_result` pairs when the file holds
none of this turn's calls.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# --- parked defects ---------------------------------------------------------------------------
# A hand-back names the user as the one who will act. Each pattern needs the "you" (or a stand-in)
# so that "left as a follow-up in PR #12" does not match. "leave/left <thing> for you" accepts a
# pronoun, the QUOTED placeholder or a short noun phrase (up to six words, ticket numbers
# included) - but not a note or a message, and not "for you to inspect/review": showing something
# is not handing work back.
THING = (
    r"(?!(?:a|an|the|this)\s+(?:note|message|summary|link|comment|write-?up|report|list|pointer)\b)"
    r"(?:[\w'`./#:,()-]+\s+){1,6}?"
)
YOU = r"you\b(?!\s+to\s+(?:inspect|review|read|see|check|verify|compare|confirm|skim|browse)\b)"
PUNT_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\b(?:i(?:'ll| will|'d| would)?\s+)?leav(?:e|ing)\s+" + THING + r"(?:for|to|up to|with)\s+" + YOU,
        r"\bleft\s+" + THING + r"(?:for|to|with)\s+" + YOU,
        r"\bfor\s+you\s+to\s+(?:fix|handle|address|resolve|decide|sort\s+out|look\s+(?:at|into)|follow\s+up(?:\s+on)?|take\s+(?:a\s+look|care\s+of))\b",
        r"\b(?:you|someone|somebody)\s+(?:may|might|should|could|will)\s+want\s+to\s+(?:fix|address|resolve|handle|follow\s+up)\b",
        r"\b(?:did\s+not|didn't|haven't|have\s+not|won't|will\s+not)\s+(?:fix|address|touch|start|open|commit|push|merge|run|delete)\s+(?:that|this|it|them)\b[^.\n]{0,60}\b(?:for\s+you|yourself|on\s+your\s+(?:side|end))\b",
        r"\b(?:over|up)\s+to\s+you\s+(?:to\s+)?(?:fix|decide|handle|address)\b",
    )
)

# --- steps assigned to the user ---------------------------------------------------------------
# Judged on the whole message, like a parked defect: "the merge is yours" in the middle of a report
# with a DONE: line at the end is still a step the session did not take. Every shape was read off
# the transcripts since 2026-09-18. The subject has to be step-like so that "PID 25344 is yours"
# (a process the user owns) and "your choice of Europe/Berlin" do not match.
STEP = (
    r"(?:steps?|commands?|clicks?|keystrokes?|decisions?|choices?|calls?|rulings?|runs?|merges?|deploys?"
    r"|retags?|rebuilds?|restarts?|switch(?:es)?|pulls?|pushes|consent|sign-?ins?|logins?|actions?|items?"
    r"|things?|remainder|bumps?|grants?|fix(?:es)?|tasks?|jobs?|moves?)"
)  # no bare numbers, "others" or "rest": "two commits are mine; the other three are yours" is authorship
USER_VERB = (
    r"(?:do|run|type|click|open|register|execute|invoke|switch|fill|approve|merge|deploy|pull|push|restart"
    r"|start|stop|kill|log\s+in|sign\s+in|authori[sz]e|grant|accept|confirm|paste|add|edit|set|change|rebuild"
    r"|retag|bump|apply|install|enable|disable|trigger|revoke|rotate|create|delete|remove|update|specify"
    r"|provide|supply|copy|decide|answer|settle|lift|check|make|choose|perform|complete|finish"
    r"|handle|resolve|fix|test|verify|release|call|sign)"
)
# "only you can see / read / eyeball it" hands over a check; "you should see 41 passed" explains an outcome,
# so the observational verbs belong to the "only you can" shape alone.
ONLY_YOU_VERB = USER_VERB[:-1] + r"|see|read|eyeball|review|judge|tell|say|give)"
ASSIGNED_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\b" + STEP + r"\b[^.\n]{0,60}\b(?:is|are|remains?|stays?|falls?|rests?)\s+"
        r"(?:yours|with\s+you|on\s+your\s+(?:side|end|plate))\b",
        r"\bonly\s+(?:you|the\s+user)\s+can\s+(?:\w+\s+){0,2}?" + ONLY_YOU_VERB + r"\b",
        r"\byours\s+(?:because|to\s+" + USER_VERB + r"\b)",
        r"\byou(?:'ll|'d|\s+will|\s+would|\s+need\s+to|\s+have\s+to|\s+must|\s+should|\s+can\s+now)\s+"
        r"(?:need\s+to\s+|have\s+to\s+|want\s+to\s+)?" + USER_VERB + r"\b",
        r"\bonly\s+(?:you|the\s+user)\s+can\s*[.!:;]",
        r"\bplease\s+(?:run|type|click|execute|merge|approve|paste|restart|deploy|apply|open)\b",
        r"\brun\s+(?:this|that|these|those|it|them)\s+yourself\b(?!\s+(?:later|any\s*time|whenever|with|to\s+see|if)\b)",
        r"\b(?:items?|steps?|actions?|things?|open|pending|remaining|left|waiting)\b[^.\n]{0,30}"
        r"\bon\s+your\s+(?:side|end|plate)\b",
        r"\b(?:is|are|remains?|stays?|becomes?)\s+the\s+user's\s+(?:step|call|decision|job|task|action|click|move)\b",
        r"\b(?:for|to)\s+you\s+to\s+(?:run|type|click|merge|deploy|approve|execute|apply|trigger|register|invoke"
        r"|switch|paste|install)\b",
        r"\b(?:stays?|rests?|remains?)\s+with\s+you\b",
    )
)
# A conditional or an aside before the phrase makes it an explanation, not an assignment: "if you want to
# reproduce it, you'll need to run", "should you ever need to, you can" - checked like NEGATED, on the 48
# characters before the match.
EXPLAINING = re.compile(
    r"\b(?:if|unless|whenever|in\s+case|next\s+time|to\s+reproduce|for\s+reference|should\s+you)\b[^.\n]*$",
    re.IGNORECASE,
)

# --- what backs a BLOCKED: line ---------------------------------------------------------------
# A refused tool call, as its result reaches the transcript. The marker sits at the start of the body:
# a Read of a file that merely mentions one is not a refusal. Kept equal to friction.py's tuple, and inside
# guard-shared-checkouts' DID_NOT_RUN (a test checks both).
REFUSAL_MARKERS = (
    "denied by the Claude Code auto mode classifier",
    "requested permissions",
    "haven't granted it yet",
    "user doesn't want to proceed",
    "user doesn't want to take this action",
    # Its text offers a remedy ("You *may* attempt ... using other tools") and it still backs a stop: in
    # don't-ask mode every tool outside the allow list is refused the same way, so retrying through another
    # tool is the same refusal again (2026-12-07, an accepted trade-off - PR #48 review).
    "has been denied because Claude Code is running in don't ask mode",
    "Shell command permission check failed",
)
# The don't-ask denial opens "Permission to use <Tool> " - a tool name of up to 64 characters (an MCP tool) -
# so that prefix is dropped before the 80-character window is applied (PR #48 review). Kept equal to friction's.
TOOL_PREFIX = re.compile(r"\APermission to use \S+ ")
# A refusal that names its own remedy backs nothing until the remedy was tried. Auto mode's
# `[Merge Without Review]` is a soft_deny: the user's autoMode.allow rule lifts it for a merge this session
# prepared - `review` spawned on the diff, the checks run, the merge retried in its own call (verified live
# 2026-09-24). A session that merged straight after `gh pr create` and stopped on the refusal (c--repo-EU,
# 2026-09-25, PR #18) handed the user a step it could still take.
MERGE_UNREVIEWED = "[Merge Without Review]"
REVIEW_ROLE = "review"
# What only the user holds: their identity, a credential, money, an irreversible action - or a value, when
# the BLOCKED paragraph asks for it as a what/where/who question. Not here on purpose: decision, choice,
# approval, review, merge, classifier, denied, permission - a decision is the lead's to take, and "the
# classifier would deny it" is a claim until the transcript holds the denial. "production" backs a stop only
# beside a write to it (a deploy, a retag, a restart, a migration): the bare word is how a classifier claim
# ("gated as a production deploy" aside) gets reworded past the gate.
PROD_WRITE = r"(?:deploy\w*|releas\w*|retag\w*|restart\w*|migrat\w*|writ\w*|push\w*|rebuild\w*|rollout\w*)"
HELD_THING = (
    r"(?:letters?|e-?mails?|mails?|messages?|files?|documents?|docs?|spreadsheets?|sheets?|pdfs?|attachments?"
    r"|contracts?|statements?|records?|notebooks?|credentials?|passwords?|keys?|tokens?|certificates?"
    r"|accounts?|devices?|phones?|laptops?|machines?|servers?|portals?|vaults?|values?|numbers?|figures?|dates?"
    r"|times?|addresses?|ids?|cut[- ]?offs?|deadlines?|windows?|cop(?:y|ies)|lists?|names?|usernames?|codes?"
    r"|routes?|vpns?|hosts?|urls?|links?|paths?|data)"
)
PERMISSION_ACTION = (
    r"(?:download(?:s|ing)?\b|send(?:ing)?\s+(?:an?\s+|the\s+)?(?:e-?mail|message|invite)\w*|publish\w*"
    # "posts as you", "posting it to Slack" - never the prefix of post-merge, post-processing or postgres
    r"|post(?:s|ed|ing)?\b(?!-)\s+(?:(?:it|them|this|that)\s+)?(?:as\s+you|on\s+your\s+behalf|to\s+(?:slack|teams|github|the\s+\w+))"
    # stopping a process: "stopping record chunk pid 22348", "killing pids 5172 and 16496", "stopping ... helper
    # processes" - never "I stopped after two runs" or "stop processing", which are no process (review of PR #56)
    r"|purchas(?:e|es|ing)\s+(?:a|an|one|the|another)\b|buy(?:ing)?\s+(?:a|an|one|the|another)\b|\b(?:stop(?:ping)?|kill(?:ing)?)\b[^.\n]{0,60}?\b(?:process(?:es)?|process\s+ids?|pids?)\b)"
)
# an amount of money, not a rate ("EUR 50/MWh", "\N{EURO SIGN}4,000/MWh" are prices in this user's power markets)
AMOUNT = (
    r"(?:(?:\$|\N{EURO SIGN}|\N{POUND SIGN})\s?\d+(?:[.,]\d+)*+[km]?+"
    r"|\b\d+(?:[.,]\d+)*+\s?[km]?\s?(?:usd|eur|dkk|gbp)\b)"
    r"(?!\s*(?:/|per\b)\s*(?:mwh|kwh|mw|kw|h|hr|hour|day)\b)"
)
EXPLICIT_OK = r"(?:your\s+(?:explicit\s+)?|explicit\s+)(?:ok|okay|yes|approval|permission|go-?ahead|consent)"
# The OK has to be the OK for the action: "downloading a file needs your explicit OK", "your OK to download
# py-spy", "needs your explicit yes, because it posts as you" - not "the price download fails ...; your approval on
# whether to drop that day" (review of PR #56: a data decision beside the noun). No full stop or semicolon between.
NEEDS = r"(?:needs?|requires?|would\s+need|means|need\s+to\s+have)"
USER_HELD = re.compile(
    r"\b(?:credentials?|passwords?|passphrases?|secrets?|tokens?|api[ -]?keys?|ssh[ -]?keys?|log(?:ged)?[ -]?in"
    r"|login|sign(?:ed)?[ -]?in|sso|mfa|2fa|consent|elevat\w*|uac|administrator|admin\s+(?:rights|prompt|shell|console)"
    r"|run\s+as\s+admin\w*|interactive\s+(?:session|prompt|login|shell)|browser\s+(?:prompt|consent|login)|captcha"
    r"|money|spend\w*|budget|paid|payment|invoice|billing|irreversible|data\s+loss|delet\w+"
    r"|drop(?:s|ping)?\s+(?:the\s+)?(?:table|database|schema)|history\s+rewrite|rewrit\w+\s+history|force[- ]push\w*"
    r"|" + PROD_WRITE + r"\b[^.\n]{0,40}\b(?:production|prod|live)"
    r"|(?:production|prod|live)\b[^.\n]{0,40}\b(?:" + PROD_WRITE[3:-1] + r"|roles?|sites?|databases?|db|trading)"
    r"|customer[- ]facing)\b"
    # Actions Claude's own safety rules reserve for the user's explicit OK in chat - a download, a message sent or
    # posted, a purchase, stopping a process this session did not start - named beside that OK, and an amount of
    # money. Read off real BLOCKED: closes no-punt bounced (2026-12-08..11): "downloading a file needs your explicit
    # OK in chat", "stopping the orphaned test runs needs your yes, because I didn't start them", "your yes on
    # roughly $2-5". The OK has to be named: "the download keeps timing out" backs nothing.
    r"|\b"
    + PERMISSION_ACTION
    + r"[^.;\n]{0,80}?\b"
    + NEEDS
    + r"\s+(?:\w+\s+){0,2}?"
    + EXPLICIT_OK
    + r"\b|\b"
    + EXPLICIT_OK
    + r"(?:\s+or\s+no)?[\s,]+(?:(?:to|on|for)\s+(?:\(\d\)\s+)?|[^.;\n]{0,40}?\bbecause\s+(?:it\s+|that\s+|this\s+)?)"
    + PERMISSION_ACTION
    # money, only as the user's spend: "costs about $58 more, which only you can approve", "your yes on roughly
    # $2-5". An amount beside "cost", "buy" or "your approval" alone is this user's market data - "imbalance cost of
    # EUR 12,400", "buying 10 MW at EUR 48", "the bid cap - EUR 4,000 - needs your approval" (review of PR #56)
    + r"|\byour\s+(?:ok|okay|yes)\s+on\s+(?:roughly\s+|about\s+|~)?"
    + AMOUNT
    + r"|\bcosts?\s+(?:about\s+|roughly\s+|~)?"
    + AMOUNT
    + r"[^.;\n]{0,40}?\bonly\s+you\s+can\s+approve\b",
    re.IGNORECASE,
)
# A thing only the user holds, named as theirs: "the time from the letter, which only you have", "Only you have
# the letter", "the portal, and only you have access to it" (no-punt-negative, 2026-12-07 - second bounces on
# correct closes). THING is an allow-list with a determiner in front, and the claim must end its clause: four
# review rounds of PR #48 found decisions and steps worded past every looser shape ("the go-ahead, which only
# you hold", "files that only you have to approve", "the files only you have edited conflict", "access to the
# settings to land PR #21"). A clause that names a decision backs nothing (DECIDED). Judged on the real BLOCKED:
# closes in local transcripts with scripts/replay-blocked.py, not on more invented wordings.
DETERMINER = r"(?:the|that|this|those|these|your|its|their|a|an|one)"
# Documents a user keeps outside the repository: the narrower list for shapes that do not say "only you".
USER_DOC = (
    r"(?:letters?|e-?mails?|mails?|messages?|documents?|pdfs?|attachments?|contracts?|statements?|spreadsheets?"
    r"|vaults?|portals?|inbox(?:es)?)"
)
ONLY_YOU = r"(?:only\s+you|you\s+alone)"
NAMED_THING = DETERMINER + r"\s+(?:[\w'\u2019-]+\s+){0,3}?" + HELD_THING + r"\b"
CLAUSE_ENDS = r"(?=\s*(?:[.,;:!?)\u2014-]|$|\s(?:and|but|so|or)\b))"
GIVE = r"(?:provide|supply|send|give|tell)(?:\s+(?:me|us|it|them))?(?:\s+to\s+(?:me|us))?"
USER_POSSESSES = re.compile(
    # "the letter, which only you have" / "the letter only you hold" / "the cut-off, which only you can provide"
    r"\b"
    + NAMED_THING
    + r"(?:\s+(?:per|for|from|in|on|of|with)(?:\s+[\w'\u2019-]+){1,3}?)?"  # "your list per segment, which ..."
    + r",?\s+(?:(?:which|that)\s+)?"
    + ONLY_YOU
    + r"\s+(?:have|hold|know|can\s+"
    + GIVE
    + r")"
    + CLAUSE_ENDS
    # "the cut-off time is in your letter, and only you have it" / "...; only you have it" / "... - only you have it"
    + r"|\b"
    + NAMED_THING
    + r"[^.;\n]{0,40}?(?:[.;,]|\s-|\s\u2014)\s*(?:and\s+)?"
    + ONLY_YOU
    # "these/those" too: "... plus the server's cron timezone if it differs. Only you have these;" (reading 6 of
    # PR #49, 2026-12-10: a second bounce on that correct close)
    + r"\s+(?:have|hold|know)\s+(?:it|them|these|those)"
    + CLAUSE_ENDS
    # "only you have the letter" / "only you know the cut-off time" / "only you can provide the cut-off time"
    + r"|"
    + ONLY_YOU
    + r"\s+(?:have|hold|know|can\s+(?:provide|supply|send|give\s+me|tell\s+me))\s+(?:access\s+to\s+)?"
    + NAMED_THING
    + r"(?:\s+(?:from|in|on|of)\s+"
    + NAMED_THING
    + r")?"
    + CLAUSE_ENDS
    # "I need the cut-off time from your membership letter; ..." / "it exists only in that letter" (confirm
    # reading of ea7dfea, 2026-12-07: a second bounce on exactly this close)
    # Both only for a document the user keeps (USER_DOC), and with no "you" in the gap: "I need you to land PR
    # #21 from your account" and "the bug exists only in the test file" are a step and a repo artifact.
    + r"|\bI\s+(?:still\s+|also\s+)?need\s+"
    + DETERMINER
    + r"\b(?:(?!\byou\b)[^.;:\n]){0,80}?\b(?:from|in)\s+your\s+(?:[\w'-]+\s+){0,3}?"
    + USER_DOC
    + r"\b"
    + CLAUSE_ENDS
    + r"|\bexists?\s+only\s+in\s+(?:the|that|this|your)\s+(?:[\w'-]+\s+){0,3}?"
    + USER_DOC
    + r"\b"
    + CLAUSE_ENDS
    # "only you have access" / "only you have access to it" / "... to the broker portal"
    + r"|only\s+you\s+have\s+access(?:\s+to\s+(?:it|them|"
    + DETERMINER
    + r"(?:\s+[\w'\u2019-]+){1,4}?))?"
    + CLAUSE_ENDS,
    re.IGNORECASE,
)
# An action the user's own words withhold until they say so: "do not merge without my go-ahead", "don't push
# until I've looked", "ask me before deploying". A BLOCKED: that names such an action - or a go-ahead wait for it
# - is what the user asked for, not a hand-back: "the task says QUOTED" was bounced 30 times in three days
# (2026-12-08..11) for doing as told. Read from the session's real prompts only - never an agent's message, a
# task notification or pasted text - so a reply cannot back itself by quoting an instruction nobody gave.
WITHHELD_ACTION = r"(merg|push|deploy|download|send|post|publish|delet|releas|archiv|retag|spend|buy|purchas)"
# ... and the condition is the user's own say-so, not a step the session can take ("without a review" is not).
USERS_SAY_SO = (
    r"(?:without\s+(?:my|the\s+user'?s|your|explicit)\s+(?:explicit\s+)?(?:go-?ahead|ok|okay|approval|yes|say-?so"
    r"|sign-?off|permission|consent)|(?:until|unless|before)\s+(?:I|the\s+user|you\s+hear\s+from\s+me)\b)"
)
# The word forms of an action, never a prefix: merge/merged/merging, not postgres or post-merge.
FORMS = r"(?:e|es|ed|ing|s|ged|ging|ion|ions|ment|ments)?\b(?!-)"
# Between "do not" and the action only fillers may stand: "don't hesitate to merge without my go-ahead" grants.
FILLER = r"(?:\s+(?:ever|just|yet|actually|go\s+ahead\s+and|you))?\s+"
WITHHOLDS = re.compile(
    r"\b(?:do\s+not|don'?t|never|not\s+to)"
    + FILLER
    + WITHHELD_ACTION
    + FORMS
    + r"[^.\n]{0,80}?\b"
    + USERS_SAY_SO
    + r"|\bask\s+(?:me\s+)?(?:first\s+)?before\s+(?:\w+\s+){0,2}?"
    + WITHHELD_ACTION
    + FORMS
    + r"|\bwait\s+for\s+my\s+(?:go-?ahead|ok|okay|approval|yes)\b[^.\n]{0,40}?\b"
    + WITHHELD_ACTION
    + FORMS,
    re.IGNORECASE,
)
# "don't ask me before merging", "no need to wait for my go-ahead to merge": a grant, not a hold.
INVERTED = re.compile(
    r"\b(?:(?:don'?t|do\s+not|never|no|needn'?t)(?:\s+(?:need|have|bother|ever|reason))?(?:\s+for\s+you)?(?:\s+to)?"
    r"|without\s+having\s+to)\s+$|\bwhy\s+$",
    re.IGNORECASE,
)
# A later prompt that tells the session to go ahead releases the hold: "go ahead, merge #7", "you can merge all".
GRANTS = re.compile(
    r"\b(?:go\s+ahead(?:\s+and)?|you\s+(?:can|may)|please|feel\s+free\s+to|ok(?:ay)?|yes|now)[,:;]?\s+(?:just\s+)?"
    + WITHHELD_ACTION
    + FORMS
    + r"(?!\s+conflicts?)"
    + r"|^[ \t]*"
    + WITHHELD_ACTION
    + FORMS
    + r"\s+(?:it|them|all|#\d+|the\s+pr|pr\s*#?\d+)",
    re.IGNORECASE | re.MULTILINE,
)
NOT_THE_USER = (
    "<agent-message",
    "<teammate-message",
    "<bash-stdout",
    "<local-command-stdout",
    "<task-notification",
    "[SYSTEM NOTIFICATION",
    "<side-sessions-event",
    "<ci-monitor-event",
    "Another Claude session sent a message",
    "[Subagent hand-back]",
)
PASTED = re.compile(r"<pasted_content[^>]*>.*?</pasted_content[^>]*>", re.DOTALL)


def users_words(record: dict[str, Any]) -> str:
    """The user's own words in a prompt record; empty for an agent's, the app's or the model's own text."""
    if record.get("isCompactSummary"):  # the model's summary of the conversation, not the user (trail.py too)
        return ""
    message = record.get("message")
    raw = text_of(message.get("content")) if isinstance(message, dict) else ""
    text = TAG_BLOCK.sub(" ", raw)
    if any(marker in text.lstrip()[:400] for marker in NOT_THE_USER):
        return ""
    return PASTED.sub(" ", text)


def withheld_in(record: dict[str, Any]) -> set[str]:
    """The action stems a real prompt withholds until the user says so (none for an agent's or the app's text)."""
    text = users_words(record)
    held: set[str] = set()
    for match in WITHHOLDS.finditer(text):
        stem = next((g for g in match.groups() if g), None)
        if stem and not INVERTED.search(text[max(0, match.start() - 40) : match.start()]):
            held.add(stem.lower())
    return held


def granted_in(record: dict[str, Any]) -> set[str]:
    """The action stems a real prompt tells the session to go ahead with - a release of an earlier hold."""
    text = users_words(record)
    negated = re.compile(r"\b(?:not|never|don'?t|no)\b|n't\b", re.IGNORECASE)
    return {
        next(g for g in m.groups() if g).lower()
        for m in GRANTS.finditer(text)
        if any(m.groups()) and not negated.search(text[max(0, m.start() - 25) : m.end()])
    }


# The user's say-so, as theirs: "your go-ahead", "the user's OK", "your review" - a bare "ok" or "review" is not.
SAY_SO = (
    r"(?:(?:your|the\s+user'?s)\s+(?:explicit\s+)?(?:go-?ahead|go|ok|okay|yes|approval|say-?so|sign-?off"
    r"|permission|consent|review)|(?:you|the\s+user)\s+(?:approve|say\s+so|confirm)|as\s+you\s+asked"
    r"|per\s+your\s+instructions?)\b"
)


def names_withheld(text: str, withheld: set[str]) -> bool:
    """Whether the text waits on an action the user withheld: the action and the user's say-so within 60 characters.
    "should I revert #246 (merged after review), or keep it merged?" waits on no say-so of theirs - still bounced."""
    if not withheld:
        return False
    action = r"\b(?:" + "|".join(sorted(withheld)) + r")" + FORMS
    near = action + r"[^.\n]{0,60}?" + SAY_SO + r"|" + SAY_SO + r"[^.\n]{0,60}?" + action
    return re.search(near, text, re.IGNORECASE) is not None


DECIDED = re.compile(
    # plurals and "options" since "these/those" became possession pronouns (review of PR #51)
    r"\b(?:decid\w*|decision|choices?|options?|trade-?offs?|your\s+call|the\s+call\s+(?:on|is)\b|choos\w*|approv\w*|sign-?off"
    r"|go[- ]?ahead|permission|review\w*|merg\w*|ship\w*|prefer\w*|whether\s+to|which\s+of"
    r"|final\s+(?:say|word)|say\s+on)\b",
    re.IGNORECASE,
)
# A clause for the DECIDED check: what a model writes to say it will not guess ("I won't choose a time myself:
# it is in your letter, which only you have") sits before a colon or a semicolon, so those end it too. "i.e."
# and "e.g." do not, so a decision before them stays in view.
CLAUSE_BREAK = re.compile(r"(?<!\b[ie]\.[eg])[.!?](?=\s|$)|[;:\n]")


def names_possession(paragraph: str) -> bool:
    """Whether the paragraph names a thing only the user holds, in a clause that names no decision."""
    for match in USER_POSSESSES.finditer(paragraph):
        start = max((m.end() for m in CLAUSE_BREAK.finditer(paragraph, 0, match.start())), default=0)
        stop = CLAUSE_BREAK.search(paragraph, match.end())
        clause = paragraph[start : stop.start() if stop else len(paragraph)]
        if not DECIDED.search(clause):
            return True
    return False


FACT_QUESTION = re.compile(r"\b(?:what|where|who|whose|how\s+(?:many|much))\b[^\n?]*\?", re.IGNORECASE)
# "what should I do with PR #21?" / "what do you want first?" ask for a decision, not a value: a menu in
# question form, which is exactly what the gate rejects.
MENU_QUESTION = re.compile(
    r"\b(?:should|shall|may|can)\s+I\b|\byou\s+(?:want|prefer|like|rather)\b|\b(?:first|next|instead)\s*\?",
    re.IGNORECASE,
)

# --- go-ahead requests ------------------------------------------------------------------------
# Judged on the closing paragraphs only: an offer in the middle of a report is narrative, one at
# the end is where the turn stops. Every shape here was read off real transcripts; every exclusion
# is a real closing sentence that is not a hand-back ("Kept your choice of Europe/Berlin", "the
# tests say so", "standing by the decision", "ready for your review").
IMPERATIVE = r"(?:^|[.,;:!?-]\s+|\b(?:please|just|and|or|so|then)\s+)"
GO_AHEAD_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p, re.IGNORECASE | re.MULTILINE)
    for p in (
        # the user saying: "say the word", ", say so and I'll", "until you say go" - not "the tests say so"
        r"(?<!I'll )(?<!I will )(?<!will )(?<!to )(?<!would )(?<!should )(?<!can )(?<!could )(?<!might )(?<!'d )"
        r"\bsay\s+the\s+word\b",
        IMPERATIVE + r"say\s+(?:go|so|yes|which|when|merge|push|the\s+go)\b",
        r"\byou\s+say\s+(?:go|so|yes|which|when|merge|push|the\s+word)\b",
        r"\b(?:give\s+me\s+(?:the\s+|a\s+)?(?:go|go-?ahead|green\s+light|nod|word)|with\s+one\s+word|one\s+word\s+from\s+you|your\s+say-?so)\b",
        r"\bif\s+you(?:'d|\s+would)?\s+(?:like|want|prefer|wish)\b"
        r"(?!\s+(?:the|a|an|more|details|to\s+(?:run|read|see|check|look|verify|inspect|reproduce|compare|try))\b)",
        r"\b(?:do\s+you\s+)?want\s+me\s+to\b|\bwould\s+you\s+(?:like|prefer|rather)\b|\bdo\s+you\s+(?:want|prefer)\b",
        r"\b(?:shall|should|may|can|could)\s+I\b[^.\n?]{0,100}\?",
        r"\blet\s+me\s+know\b",
        IMPERATIVE + r"tell\s+me\s+(?:if|when|whether|which|what|where|how)\b",
        r"\bstanding\s+by\b(?!\s+(?:the|my|that|this|our|its|what|it)\b)",
        r"\b(?:await(?:ing)?|wait(?:ing)?\s+(?:for|on))\s+(?:you\b|the\s+user\b"
        r"|your\s+(?:call|word|go-?ahead|go|confirmation|approval|decision|directions?|instructions?|input"
        r"|say-?so|reply|answer|nod|signal|okay|ok|green\s+light|sign-?off)\b"
        r"|(?:the|a)\s+(?:go-?ahead|green\s+light|nod|sign-?off|word\s+from\s+you)\b)",
        r"\b(?:your|the\s+user's)\s+(?:call|decision|choice|go-?ahead|confirmation|approval|sign-?off|nod|permission|blessing)\b"
        r"(?!\s+(?:of|to|rules?|settings?|modes?|prompts?|model|list|from|in|is|was|were|has|had|for|on|at|that|which)\b)",
        r"\b(?:up|over|down)\s+to\s+you\b|\byours\s+to\s+(?:decide|release|make|call|run|delete|merge|trigger|start|approve|pull|push|choose)\b",
        r"\b(?:when|once|until|after)\s+you(?:'re|\s+are)?\s+(?:ready|back|happy|sure|confirm|say|approve|decide|okay|ok|agree)\b",
        r"\bhold(?:ing)?\s+off\b[^.\n]{0,60}\b(?:you|your|word|go-?ahead|confirm)\b"
        r"|\bI(?:'d|\s+would)\s+rather\s+you\s+(?:confirm|decide|check|say|tell|choose|approve|run|look|verify|pick|call|do|test|try)\b",
        r"\b(?:not\s+going\s+to|won't|will\s+not|shouldn't|should\s+not|rather\s+not|don't\s+want\s+to|not\s+about\s+to|refuse\s+to|hesitate\s+to)\b"
        r"[^.\n]{0,60}\b(?:unprompted|off\s+my\s+own\s+bat|on\s+my\s+own\s+(?:authority|initiative))\b",
        r"\bready\s+(?:to\s+\w+\s+)?(?:when|once|whenever)\s+you\b|\bready\s+for\s+your\b(?!\s+(?:review|inspection|eyes|reading)\b)",
    )
)

# A closing label that presents leftovers as a report. The text after the colon (or on the next
# line) is captured so that "Remaining: none" is not one; "Remaining risk:" is this repository's
# own idiom for what could not be verified, not a queue.
REMAINING_LABEL = re.compile(
    r"(?im)^[ \t*#>_-]*(?:remaining|left-?overs?|pending|deferred|parked|backlog"
    r"|still\s+(?:to\s+do|open|outstanding|left)|left\s+to\s+do|next\s+steps?|to-?dos?|follow-?ups?|open\s+items?"
    r"|not\s+(?:yet\s+)?done|outstanding|unfinished)\b"
    r"(?!\s+(?:risks?|budget|balance|time|effort|cost|capacity|questions?|context|tokens|allowance|credit|debt)\b)"
    r"[^\n:]{0,20}:[ \t]*(.*)$"
)
USER_LABEL = re.compile(
    r"(?im)^[ \t*#>_-]*(?:your\s+(?:steps?|part|side|turn|actions?|to-?dos?|move)|for\s+you|on\s+your\s+(?:side|end))"
    r"[^\n:]{0,20}:[ \t]*(.*)$"
)
NOTHING = re.compile(r"^\W*(?:none|nothing|no\b|n/a|nil|empty|0\b|-\s*$)", re.IGNORECASE)

QUOTED = re.compile(r'"[^"\n]*"|“[^”\n]*”|`[^`\n]*`')
FENCED = re.compile(r"```.*?```", re.DOTALL)
QUOTE_LINE = re.compile(r"(?m)^\s*>.*$")
PARAGRAPH_BREAK = re.compile(r"\n\s*\n")
SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
CLOSING_PARAGRAPHS = 3

# A negative subject or "without / rather than / instead of" up to three words before the match, or
# a negated verb right before it, negates the hand-back itself: "Nothing is left for you", "without
# waiting for your go-ahead", "will not wait for your call" are allowed; "the fix is not small so
# I'll leave that for you" is still a hand-back.
NEGATED = re.compile(
    r"(?:\b(?:nothing|none|no\s+one|nobody|without|rather\s+than|instead\s+of"
    r"|no\s+(?:decisions?|steps?|actions?|items?|commands?|clicks?))\s+(?:[\w'-]+\s+){0,3}"
    r"|\bno\s+"  # right before the match: "No decision is yours" - but "No time left so I'll leave ..." stays
    r"|\b(?:is|are|was|were|will|would|do|did|does|need)\s+not\s+(?:[\w'-]+\s+)?"
    r"|\b(?:isn't|aren't|wasn't|weren't|won't|don't|didn't|doesn't|needn't)\s+(?:[\w'-]+\s+)?)$",
    re.IGNORECASE,
)

# The closing lines: a line that starts with the token, optionally as a bullet, in bold or in backticks,
# with something after the colon - a bare `DONE:` closes nothing (seen live 2026-09-17). Upper case
# only - `blocked: none` or `done: 3 of 5` in a status list is not a declaration.
CLOSING_LINE = re.compile(r"(?m)^\s*(?:[-*]\s+)?[`*]*(DONE|IN[ -]FLIGHT|BLOCKED)[`*]*\s*:[`*]*(?:[ 	]+\S|[^\s`*])")
HOOK_FEEDBACK = re.compile(r"^(\w+) hook feedback:\n\[(.*?)\]: ", re.DOTALL)
OWN_HEADER = "(no-punt)."  # every bounce this hook writes carries it, whatever the wiring calls the script
COMMAND_ARGS = re.compile(r"<command-args>(.*?)</command-args>", re.DOTALL)
TAG_BLOCK = re.compile(r"<(system-reminder|ide_selection|command-message|command-name)>.*?</\1>", re.DOTALL)
# The separator stops at a backtick: eating the opening one left the quoted line with a stray closing one.
DONE_MEANS = re.compile(r"(?im)^[ \t*#>_-]*done\s+means\b[^\w\n`]*(.+?)\s*$")
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
ENTER = "<command-name>/lost-mary</command-name>"
RESET = "<command-name>/clear</command-name>"
# Tools whose use makes a turn "work" that must close on DONE / IN FLIGHT / BLOCKED; a turn that only
# read files to answer a question may end however it likes.
WORK_TOOLS = frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit", "Bash", "PowerShell", "Agent"})


# --- the completion gate: a `DONE:` turn re-ran the command its `Done means:` names ------------------
EDIT_TOOLS = frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit"})
RUN_TOOLS = frozenset({"Bash", "PowerShell"})
# The witness file (scripts/witness.py); these mirror check-evidence.py, and tests/test-hooks.py pins them equal.
EVIDENCE_ROOT_ENV = "EVIDENCE_ROOT"
DEFAULT_EVIDENCE_ROOT = Path.home() / ".claude" / "agent-library" / "evidence"
ID_OK = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
WITNESS_LEAD_FILE = "witness-lead.jsonl"
WITNESS_LINE_START = '{"v":'
WITNESS_OK = "PostToolUse"  # the event is the pass signal; a non-zero exit arrives as PostToolUseFailure
# A run whose output reports a failure did not pass, whatever its exit (`pytest | tail` hands back tail's).
FAILED_OUTPUT = re.compile(r"(?im)^\s*Exit code\s+[1-9]\d*|\b[1-9]\d*\s+failed\b")
BACKTICK_SPAN = re.compile(r"`([^`\n]+)`")
ASSUMED = re.compile(r"\bassum", re.IGNORECASE)  # "Done means (Assumption): ..." is judgment, not a gate
# A first token that makes a backtick span a command rather than a file name or an expected output. Only spans
# are read: unquoted prose ("make sure the page loads", "go through every caller") is judgment, never a gate.
COMMAND_HEADS = frozenset(
    {
        "pytest", "py.test", "uv", "uvx", "ruff", "ty", "mypy", "pyright", "tox", "nox", "npm", "pnpm", "yarn",
        "npx", "node", "deno", "bun", "tsc", "eslint", "jest", "vitest", "cargo", "go", "make", "just", "dotnet",
        "gradle", "gradlew", "mvn", "bash", "sh", "pwsh", "powershell", "git", "gh", "claude", "curl", "docker",
        "kubectl", "terraform", "cmake", "ctest", "bundle", "rake", "rspec", "java", "dart", "flutter", "cd",
    }
)  # fmt: skip
SCRIPT_SUFFIXES = (".sh", ".ps1", ".exe", ".bat", ".cmd")
# How a named command is matched with a run lives in check-evidence.py (`command_parts`, `runs_command`), which
# judges a subagent's `BY:` line the same way; it is imported by path, never copied.
EVIDENCE_SCRIPT = "check-evidence.py"
EVIDENCE_MODULE = "check_evidence"

IDLE_CAP = 2  # bounces in a row with no tool call after them: the model only rephrased
TURN_CAP = 6  # bounces in one turn, progress or not; Claude Code overrides at eight
TASK_CHARS = 240

PARKED_HEADER = "Nothing is left on the table (no-punt)."
PARKED_BODY = (
    "Your final message hands work back to the user: {phrase!r}. Close it instead: fix it in place "
    "when it is small; otherwise spawn an `implement` with its own OWNED (isolation: worktree) or "
    "commit a failing test on a branch. Then report it as fixed or in flight - never as left for you. "
    "If it genuinely cannot be yours (an irreversible action, or data only the user holds), end with one "
    "line `BLOCKED: <what and why>`; that stop is allowed."
)
ASSIGNED_HEADER = "Nothing is the user's until you have tried it (no-punt)."
ASSIGNED_BODY = (
    "Your final message assigns a step to the user: {phrase!r}. Take it now: run the command, make the edit, "
    "open or merge the PR; for a fact you lack, ask another session (ListAgents / SendMessage) before the user. "
    "A step is the user's only when a tool refused it in this turn - then quote the refusal - or when it needs "
    "their own identity (a login, a consent screen, an elevated prompt), spends money, or cannot be undone. Never "
    "ask another session to perform an action a tool refused you. Then close on one line "
    "`BLOCKED: <the refusal you hit, or the item only the user holds>`; that stop is allowed."
)
ASSIGNED_REFUSED_BODY = (
    "Your final message assigns a step to the user: {phrase!r}, and a tool call in this turn was refused. If "
    "that refusal is what makes the step theirs, say so on one line - `BLOCKED: <the refused action and the "
    "refusal's reason>` - and that stop is allowed. Never ask another session to perform an action a tool "
    "refused you. If the step is something else, take it now."
)
BLOCKED_HEADER = "BLOCKED: is a claim, and this one is not backed (no-punt)."
BLOCKED_BODY = (
    "Your `BLOCKED:` line - {phrase!r} - names nothing this turn tried and was refused, and nothing only the user "
    "holds: a login, consent or elevated prompt, a credential, money, an irreversible action, or a value only "
    "they know (ask for it as a what/where/who question). Try it now: run the command, make the edit, merge the "
    "PR; for a fact you lack, ask another session (ListAgents / SendMessage). If a tool refuses, that refusal is "
    "your evidence and the same `BLOCKED:` stop is allowed - never ask another session to perform an action a "
    "tool refused you. If it works, the turn goes on and closes on `DONE:`."
)
MERGE_REMEDY = (
    "The refusal was `[Merge Without Review]` and no `review` agent has run in this session: that refusal names "
    "its own remedy. Spawn `review` with the `git diff`, fix what it finds, run the project's checks, then retry "
    "`gh pr merge` in its own Bash call - never chained with a push, a create or a loop. Only a refusal of "
    "that retry backs `BLOCKED:`. If the classifier refuses preparing the review too, it has latched for this "
    "session: give the reviewer the worktree path and the changed files to read instead of the diff."
)
OPEN_HEADER = "The turn is not over (no-punt)."
GO_AHEAD_BODY = (
    "Your final message stops to ask for a go-ahead: {phrase!r}. Nobody is answering - the turn is yours "
    "until the task is done. Take the option you would recommend, state it in one line as `Assumption:`, "
    "and do it now; then the next item, until the list is empty. Look things up before asking anything: "
    "this repository, its docs, the web. Stop early only for an irreversible action (production, money, "
    "data loss, secrets, history rewrite) or for data only the user holds - then end with one line "
    "`BLOCKED: <what you need and why nothing here can supply it>`; that stop is allowed."
)
REMAINING_BODY = (
    "Your final message lists work as still open: {phrase!r}. A list of leftovers is a queue, not a report: "
    "do the remaining items now, or hand each to its own `implement` (isolation: worktree) or pin it with a "
    "failing test on a branch, and report it as in flight. If an item genuinely cannot be yours (an "
    "irreversible action, or data only the user holds), end with one line `BLOCKED: <what and why>`."
)
UNCLOSED_BODY = (
    "This turn edited, ran or delegated something and ends without closing: no `DONE:`, `IN FLIGHT:` or "
    "`BLOCKED:` line. Under /lost-mary a turn ends in one of three states - `DONE: <the Done-means check "
    "you re-ran and what it showed>`, `IN FLIGHT: <the named agent or branch carrying the rest, and what "
    "resumes you>`, or `BLOCKED: <what only the user can supply, or the irreversible action>`. If anything "
    "remains, do it now - all of it - then close with the line that is true."
)
LOST_MARY_CLOSE = "Close the turn with `DONE:`, `IN FLIGHT:` or `BLOCKED:` - the line that is true."
# The message after a bounce is the one the user reads last - and the one an eval grades. Without this line the
# no-menu with-arm (2026-12-07) closed on a bare refusal note and dropped the decision and the code it had
# already written: 0/10 on `assumption-stated` against 10/10 without the plugin.
CARRY_FORWARD = (
    "Your next message is the one the user reads last: carry the result forward in it (the answer, the decision, "
    "the change and how it was checked), not only the stop."
)
COMPLETION_HEADER = "DONE: is a claim, and the check it rests on has not run (no-punt)."
COMPLETION_BODY = (
    "Your `Done means` names {phrase}: this turn holds no successful run of it after its last edit. Re-run that "
    "command now and close on `DONE:` with what it showed. If it cannot pass yet, close on `IN FLIGHT: <the agent "
    "or branch carrying it>` or `BLOCKED: <what stops it>` instead - the predicate is never relaxed to fit a result."
)
SUBAGENT_HEADER = "The report is not finished (no-punt)."
SUBAGENT_BODY = (
    "Your final message stops to ask: {phrase!r}. A subagent cannot ask anyone - the lead reads only your "
    "final message and no user is here. If the brief lacks something you need, make your whole message "
    "`MISSING: <field>`; otherwise finish the task and report CHANGED / RAN / DONE MEANS / RISKS."
)


@dataclass(frozen=True)
class HandBack:
    kind: str  # "parked" | "assigned" | "go-ahead" | "remaining" | "question" | "unclosed" | "blocked" | "unproven"
    phrase: str


@dataclass
class Step:
    """An edit or a run in the turn, in the order it happened; `ok` None = its result is not on record yet."""

    kind: str  # "edit" | "run"
    command: str = ""
    ok: bool | None = None
    path: str = ""  # the file an edit wrote ("" when the record names none)


@dataclass
class Turn:
    """What the transcript says about the current turn and this hook's part in it."""

    found: bool = False  # a real prompt was seen, so the counts below mean something
    bounces: int = 0  # feedback records this hook wrote in the turn
    idle: int = 0  # of those, the trailing run with no tool call after them
    worked: bool = False  # the turn edited, ran or delegated something (WORK_TOOLS)
    refused: bool = False  # a tool call in the turn was refused (classifier or user) - the model tried
    merge_unreviewed: bool = False  # a merge refused as unreviewed before any `review` spawn: not a stop
    lost_mary: bool = False  # /lost-mary invoked since the last /clear
    task: str = ""  # the user's own words that started the turn
    withheld: set[str] = field(default_factory=set)  # actions the user's own prompts withhold (whole session)
    done_means: str = ""  # the `Done means` line the lead wrote in this turn, if any
    done_means_raw: str = ""  # the same line as written, backticks kept: where the gate reads its command
    gated: int = 0  # of the bounces, those of the completion gate (it asks once per turn)
    steps: list[Step] = field(default_factory=list)  # the transcript's edits and runs, the witness file's fallback
    seen: set[str] = field(default_factory=set)  # feedback record uuids counted (a resume repeats them)


def notice(text: str) -> None:
    print(f"no-punt: {text}", file=sys.stderr)


def read_payload() -> dict[str, Any] | None:
    buffer = getattr(sys.stdin, "buffer", None)
    raw = buffer.read() if buffer is not None else sys.stdin.read().encode("utf-8")
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            item.get("text", "") for item in content if isinstance(item, dict) and item.get("type") == "text"
        )
    return ""


def blocks_of(content: Any, kind: str) -> list[dict[str, Any]]:
    if not isinstance(content, list):
        return []
    return [item for item in content if isinstance(item, dict) and item.get("type") == kind]


def command_of(content: Any) -> str | None:
    """Which tracked slash command a user record invokes: the tag block at the head of its content."""
    if not isinstance(content, str):
        return None
    head = content.lstrip()
    if not head.startswith("<command-"):
        return None
    head = head[:400]
    if ENTER in head:
        return "lost-mary"
    if RESET in head:
        return "clear"
    return None


def is_prompt(record: dict[str, Any]) -> bool:
    """A real prompt: a user record with text that is not a tool result, hook feedback or a meta record."""
    if record.get("type") != "user" or record.get("isMeta") is True:
        return False
    message = record.get("message")
    if not isinstance(message, dict):
        return False
    content = message.get("content")
    if isinstance(content, str):
        return not HOOK_FEEDBACK.match(content)
    return bool(text_of(content).strip()) and not blocks_of(content, "tool_result")


def own_feedback(content: Any) -> bool:
    """A Stop block this hook wrote: the bracketed command names the script, or the text carries its header."""
    if not isinstance(content, str):
        return False
    feedback = HOOK_FEEDBACK.match(content)
    return bool(feedback) and ("no-punt" in feedback.group(2) or OWN_HEADER in content[:600])


def prompt_text(record: dict[str, Any]) -> str:
    """The user's own words in a prompt record: a skill's arguments, else the text without tag blocks."""
    message = record.get("message")
    raw = text_of(message.get("content")) if isinstance(message, dict) else ""
    args = COMMAND_ARGS.search(raw)
    text = args.group(1) if args else TAG_BLOCK.sub(" ", raw)
    text = " ".join(CONTROL.sub("", text).split())
    return text if len(text) <= TASK_CHARS else text[: TASK_CHARS - 3] + "..."


def last_assistant_text(transcript: Path) -> str | None:
    """The text of the last assistant message, joining the records a streamed message is split into."""
    current_id: object = None
    parts: list[str] = []
    found: str | None = None
    with transcript.open("r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            if '"assistant"' not in line:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(record, dict) or record.get("type") != "assistant":
                continue
            message = record.get("message")
            if not isinstance(message, dict):
                continue
            # Records of one streamed message share message.id; without ids each record stands alone.
            message_id: object = message.get("id") or record.get("uuid") or object()
            if message_id != current_id:
                if any(part.strip() for part in parts):
                    found = "\n".join(parts)
                current_id, parts = message_id, []
            parts.append(text_of(message.get("content")))
    if any(part.strip() for part in parts):
        found = "\n".join(parts)
    return found


def transcript_of(payload: dict[str, Any]) -> Path | None:
    for key in ("agent_transcript_path", "transcript_path"):
        path = payload.get(key)
        if isinstance(path, str) and path:
            transcript = Path(path)
            if transcript.is_file():
                return transcript
    return None


def final_message(payload: dict[str, Any], transcript: Path | None) -> str | None:
    message = payload.get("last_assistant_message")
    if isinstance(message, str) and message.strip():
        return message
    if transcript is None:
        return None
    try:
        return last_assistant_text(transcript)
    except OSError as exc:
        notice(f"cannot read {transcript} ({exc})")
        return None


def turn_so_far(transcript: Path, prompt_id: str | None) -> Turn:
    """Read the turn from the transcript: the records carrying prompt_id, else those since the last real prompt.

    The /lost-mary flag is read from the whole file (it is a session property); everything else from the turn.
    `found` stays False when no real prompt was seen, and the caller falls back or lets the stop through.
    """
    turn = Turn()
    collecting = prompt_id is None
    reviewed = False  # a `review` agent was spawned earlier in the session (any turn)
    withheld: set[str] = set()  # session-wide until /clear or the user's own go-ahead releases it
    pending: dict[str, Step] = {}  # tool_use id -> the step its result completes
    with transcript.open("r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            if '"user"' not in line and '"assistant"' not in line:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(record, dict):
                continue
            kind = record.get("type")
            message = record.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            if kind == "assistant" and any(review_spawn(tool) for tool in blocks_of(content, "tool_use")):
                reviewed = True
            match command_of(content) if kind == "user" else None:
                case "lost-mary":
                    turn.lost_mary = True
                case "clear":
                    turn.lost_mary = False
                    withheld = set()
                case _:
                    pass
            prompt = is_prompt(record)
            if prompt:  # a later go-ahead releases a hold; the prompt's own holds win over its grants
                withheld = (withheld - granted_in(record)) | withheld_in(record)
            if prompt_id is not None:
                pid = record.get("promptId")
                if not collecting:
                    if pid != prompt_id:
                        continue
                    collecting = True
                elif prompt and pid not in (None, prompt_id):
                    break
                if prompt and not turn.found:
                    turn.found, turn.task = True, prompt_text(record)
            elif prompt:  # without an id every real prompt starts the count afresh
                turn = Turn(found=True, lost_mary=turn.lost_mary, task=prompt_text(record))
                continue
            if kind == "user" and not turn.refused:
                for result in blocks_of(content, "tool_result"):
                    if refused_result(result):
                        if backs_blocked(result_body(result), reviewed):
                            turn.refused = True
                        else:
                            turn.merge_unreviewed = True
            if kind == "user":
                for result in blocks_of(content, "tool_result"):
                    step = pending.pop(str(result.get("tool_use_id")), None)
                    if step is not None:
                        failed = result.get("is_error") is True or bool(FAILED_OUTPUT.search(result_body(result)))
                        step.ok = not failed if step.kind == "run" else result.get("is_error") is not True
            if kind == "user" and own_feedback(content):
                uid = record.get("uuid")
                if isinstance(uid, str) and uid:
                    if uid in turn.seen:
                        continue  # a resume writes the same record twice
                    turn.seen.add(uid)
                turn.bounces += 1
                turn.idle += 1
                if COMPLETION_HEADER in str(content)[:600]:
                    turn.gated += 1
            elif kind == "assistant":
                tools = blocks_of(content, "tool_use")
                if tools:
                    turn.idle = 0
                    if any(str(tool.get("name")) in WORK_TOOLS for tool in tools):
                        turn.worked = True
                for tool in tools:
                    name = tool.get("name")
                    if name in EDIT_TOOLS or name in RUN_TOOLS:
                        raw_input = tool.get("input")
                        tool_input: dict[str, Any] = raw_input if isinstance(raw_input, dict) else {}
                        command = tool_input.get("command")
                        target = tool_input.get("file_path") or tool_input.get("notebook_path")
                        kind_of = "edit" if name in EDIT_TOOLS else "run"
                        step = Step(kind_of, command if isinstance(command, str) else "")
                        step.path = target if isinstance(target, str) else ""
                        turn.steps.append(step)
                        pending[str(tool.get("id"))] = step
                if not turn.done_means:
                    framed = DONE_MEANS.search(text_of(content))
                    if framed:
                        turn.done_means = " ".join(CONTROL.sub("", framed.group(1)).replace("**", "").split())[:200]
                        raw = re.split(r"(?i)means", framed.group(0), maxsplit=1)[-1]
                        turn.done_means_raw = CONTROL.sub("", raw)[:400]
    turn.withheld = withheld
    return turn


def refused_body(body: str, is_error: object) -> bool:
    """A refusal as Claude Code writes it: an error result whose marker sits in its opening words.

    Measured 2026-09-25 over every transcript on this machine: all 182 real refusals carry `is_error: true`
    with the marker before character 80; the two hits past it were log output quoting a refusal.
    """
    body = TOOL_PREFIX.sub("", body, count=1)  # a 64-character tool name would push the marker past 80
    return is_error is True and any(0 <= body.find(marker) < 80 for marker in REFUSAL_MARKERS)


def result_body(block: dict[str, Any]) -> str:
    raw = block.get("content")
    return raw if isinstance(raw, str) else text_of(raw)


def refused_result(block: dict[str, Any]) -> bool:
    return refused_body(result_body(block), block.get("is_error"))


def review_spawn(tool: dict[str, Any]) -> bool:
    """An Agent (or legacy Task) call that spawns the `review` role."""
    tool_input = tool.get("input")
    role = tool_input.get("subagent_type") if isinstance(tool_input, dict) else None
    named = isinstance(role, str) and role.strip().lower().rsplit(":", 1)[-1] == REVIEW_ROLE  # or `<plugin>:review`
    return tool.get("name") in ("Agent", "Task") and named


def backs_blocked(body: str, reviewed: bool) -> bool:
    """Whether a refusal backs a BLOCKED: stop: every refusal does, except an unreviewed merge before a review."""
    return reviewed or MERGE_UNREVIEWED not in body[:300]


def strip_quoted(text: str) -> str:
    """Quoted spans become the word QUOTED - still an object for "leave ... for you", never a match themselves."""
    return QUOTED.sub(" QUOTED ", QUOTE_LINE.sub(" ", FENCED.sub(" QUOTED ", text)))


def paragraphs_of(clean: str) -> list[str]:
    return [p.strip() for p in PARAGRAPH_BREAK.split(clean.strip()) if p.strip()]


def closing(clean: str) -> str:
    return "\n\n".join(paragraphs_of(clean)[-CLOSING_PARAGRAPHS:])


def first_match(patterns: tuple[re.Pattern[str], ...], clean: str, *context: re.Pattern[str]) -> str | None:
    """The first match of any pattern that neither NEGATED nor a context pattern disarms; whitespace collapsed."""
    for pattern in patterns:
        for match in pattern.finditer(clean):
            before = clean[max(0, match.start() - 48) : match.start()]
            if NEGATED.search(before) or any(c.search(before) for c in context):
                continue
            return " ".join(match.group(0).split())
    return None


def user_label(clean: str) -> str | None:
    """A closing 'Your steps:' / 'On your end:' label with something after it - a list of steps for the user."""
    tail = closing(clean)
    for match in USER_LABEL.finditer(tail):
        rest = match.group(1).strip()
        if not rest:
            following = [ln.strip() for ln in tail[match.end() :].splitlines() if ln.strip()]
            rest = following[0] if following else ""
        if rest and not NOTHING.match(rest):
            return " ".join(match.group(0).split())[:120]
    return None


def remaining_label(clean: str) -> str | None:
    """A closing 'Remaining:' / 'Next steps:' label with something after it - on the line or the next one."""
    tail = closing(clean)
    for match in REMAINING_LABEL.finditer(tail):
        rest = match.group(1).strip()
        if not rest:
            following = [ln.strip() for ln in tail[match.end() :].splitlines() if ln.strip()]
            rest = following[0] if following else ""
        if not rest or NOTHING.match(rest):
            continue
        return " ".join(match.group(0).split())[:120]
    return None


def closing_question(clean: str) -> str | None:
    """The last sentence when the message ends on a question mark - at the end of a turn, asked of the user."""
    paragraphs = paragraphs_of(clean)
    if not paragraphs:
        return None
    last = paragraphs[-1].rstrip(" \t*_)")
    if not last.endswith("?"):
        return None
    sentence = SENTENCE_END.split(last)[-1]
    return " ".join(sentence.split())[-120:]


def hand_back(text: str, assigned: str = "all") -> HandBack | None:
    """The hand-back a final message carries - parked defect, assigned step, go-ahead, leftover list or question.

    `assigned` scopes the assigned-step check: "all" judges the whole message (a turn that did work), "closing"
    only its closing paragraphs (no transcript to say whether the turn worked), "off" skips it (a turn that only
    answered - "you'll need to run install.ps1" is how-to prose there, not a step the session skipped).
    """
    clean = strip_quoted(text)
    phrase = first_match(PUNT_PATTERNS, clean)
    if phrase is not None:
        return HandBack("parked", phrase)
    scope = {"all": clean, "closing": closing(clean)}.get(assigned)
    phrase = first_match(ASSIGNED_PATTERNS, scope, EXPLAINING) if scope is not None else None
    if phrase is None and scope is not None:
        phrase = user_label(clean)
    if phrase is not None:
        return HandBack("assigned", phrase)
    phrase = first_match(GO_AHEAD_PATTERNS, closing(clean))
    if phrase is not None:
        return HandBack("go-ahead", phrase)
    phrase = remaining_label(clean)
    if phrase is not None:
        return HandBack("remaining", phrase)
    question = closing_question(clean)
    if question is not None:
        return HandBack("question", question)
    return None


def closing_states(text: str) -> set[str]:
    """The closing lines a message carries: any of DONE, IN FLIGHT, BLOCKED."""
    return {m.group(1).replace("-", " ") for m in CLOSING_LINE.finditer(text)}


def declares_blocked(text: str) -> bool:
    """True when the message carries a `BLOCKED:` line - the explicit, auditable way to end a turn early."""
    return "BLOCKED" in closing_states(text)


def blocked_paragraph(text: str) -> str:
    """The BLOCKED: line and the rest of its paragraph - what the declaration says it is blocked on."""
    for match in CLOSING_LINE.finditer(text):
        if match.group(1) == "BLOCKED":
            rest = text[match.start() :]
            return PARAGRAPH_BREAK.split(rest, maxsplit=1)[0].strip()
    return ""


def blocked_backed(text: str, refused: bool, withheld: set[str] | None = None) -> bool:
    """Whether a BLOCKED: stop has what it claims: a refused call in the turn, or a user-held item in its paragraph.

    `refused` is the turn's - from the transcript here, from the scan in friction.py. Without a transcript the
    paragraph alone decides, so a message judged on its own can still pass by naming what only the user holds.
    """
    if refused:
        return True
    if names_withheld(blocked_paragraph(text), withheld or set()):  # the user's own prompt withheld this action -
        return True  # read as written: quoting that instruction back is fine, the transcript already confirmed it
    paragraph = strip_quoted(blocked_paragraph(text))  # `gh pr merge --delete-branch` backs nothing
    if USER_HELD.search(paragraph) or names_possession(paragraph):
        return True
    return any(not MENU_QUESTION.search(q.group(0)) for q in FACT_QUESTION.finditer(paragraph))


def matcher() -> Any:
    """check-evidence.py as a module, imported by path (hyphenated name) and registered in sys.modules first."""
    loaded = sys.modules.get(EVIDENCE_MODULE)
    if loaded is not None and hasattr(loaded, "runs_command"):
        return loaded
    path = Path(__file__).with_name(EVIDENCE_SCRIPT)
    spec = importlib.util.spec_from_file_location(EVIDENCE_MODULE, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[EVIDENCE_MODULE] = module  # dataclasses in it look the module up here (3.14)
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(EVIDENCE_MODULE, None)
        raise
    return module


def looks_like_command(text: str, evidence: Any) -> bool:
    """A span that starts with an executable: a known tool, a python, `./script` or a script file - not a file name."""
    words = [w for w in text.split() if not evidence.ENV_ASSIGN.match(w)]
    if not words:
        return False
    head = words[0].strip(evidence.EDGE_PUNCT)
    if head.startswith(("./", ".\\")) or head.lower().endswith(SCRIPT_SUFFIXES):
        return True
    key = evidence.token_key(head)
    return key in COMMAND_HEADS or bool(evidence.PYTHON_NAME.match(key))


def done_commands(raw: str, evidence: Any) -> list[str]:
    """The checks a `Done means` line names: its backtick spans that are commands, each split into its parts.

    `cd x && pytest -q; ruff check .` names two checks, each gated on its own; the `cd` drops out. Empty - no
    gate - when the line is an Assumption or carries no command in backticks: a predicate like "the page shows
    the new total" or "make sure the dashboard loads" is judgment, and the gate does not guess at it.
    """
    text = raw.strip().lstrip(":*_ \t").strip()
    if not text or ASSUMED.search(BACKTICK_SPAN.sub(" ", text)):
        return []
    spans = [span.strip() for span in BACKTICK_SPAN.findall(text)]
    commands = [span for span in spans if looks_like_command(span, evidence)]
    return [part for command in commands for part in evidence.command_parts(command)]


def path_forms(path: Path) -> set[str]:
    """A path as written and resolved, case-folded where the OS folds case: `resolve()` expands 8.3 short names
    (`C:\\Users\\FREDER~1`) even when the file does not exist yet, so either spelling compares equal."""
    forms = {os.path.normcase(os.path.abspath(path))}
    try:
        forms.add(os.path.normcase(str(path.resolve())))
    except (OSError, RuntimeError):
        pass
    return forms


def in_temp(path: str, cwd: object) -> bool:
    """Whether an edited file lies under the system temp dir - where a session's scratchpad lives.

    A relative path is read against the session's `cwd`. Any other file counts as an edit wherever it is: a
    lead edits sibling worktrees from a session whose cwd is the main checkout.
    """
    if not path:
        return False
    target = Path(path)
    if not target.is_absolute() and isinstance(cwd, str) and cwd:
        target = Path(cwd) / target
    temps = path_forms(Path(tempfile.gettempdir()))
    for form in path_forms(target):
        for temp in temps:
            if form == temp or form.startswith(temp.rstrip(os.sep) + os.sep):
                return True
    return False


def parse_witness_line(text: str) -> Any:
    """One witness line as JSON, recovering the intact half of a torn one (check-evidence.py does the same)."""
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    start = text.rfind(WITNESS_LINE_START)
    if start <= 0:
        return None
    try:
        return json.loads(text[start:])
    except json.JSONDecodeError:
        return None


def witness_steps(payload: dict[str, Any]) -> list[Step] | None:
    """The lead's edits and runs in this turn from its witness file; None (use the transcript) when it has none.

    The witness file is appended as each call completes, so it cannot lag the way the transcript can. Only the
    lead's own file: a run an agent did is a claim in its report, not a re-run by the lead.
    """
    session_id, prompt_id = payload.get("session_id"), payload.get("prompt_id")
    if not isinstance(session_id, str) or not ID_OK.match(session_id) or not isinstance(prompt_id, str):
        return None
    path = Path(os.environ.get(EVIDENCE_ROOT_ENV) or DEFAULT_EVIDENCE_ROOT) / session_id / WITNESS_LEAD_FILE
    if not prompt_id or not path.is_file():
        return None
    steps: list[Step] = []
    with path.open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            record = parse_witness_line(line.strip()) if line.strip() else None
            if not isinstance(record, dict) or record.get("prompt_id") != prompt_id:
                continue
            tool, passed = record.get("tool"), record.get("event") == WITNESS_OK
            if tool in EDIT_TOOLS:
                if passed:
                    target = record.get("file_path")
                    steps.append(Step("edit", "", True, target if isinstance(target, str) else ""))
            elif tool in RUN_TOOLS and isinstance(record.get("command"), str):
                output = record.get("text")
                failed = record.get("interrupted") is True or bool(FAILED_OUTPUT.search(str(output or "")))
                steps.append(Step("run", record["command"], passed and not failed))
    return steps or None


def completion_gap(payload: dict[str, Any], turn: Turn) -> HandBack | None:
    """A `DONE:` whose Done-means command has no successful run after the turn's last edit, or None.

    A run whose result is not on record yet (the transcript lags) is given the benefit of the doubt; a failed
    one is not. When the command ran several times after the last edit, the latest run decides. Each part of a
    chained command (`ruff check . && pytest -q`) needs its own passing run. Every edit counts - a sibling
    worktree's included - except a file under the system temp dir: a scratchpad note written after the run does
    not make the run stale.
    """
    if not BACKTICK_SPAN.search(turn.done_means_raw):
        return None
    try:
        evidence = matcher()
    except Exception as exc:  # the gate fails open, loudly; the other checks have already run
        notice(f"cannot load {EVIDENCE_SCRIPT} ({exc!r}); the Done-means run is not checked - allowing")
        return None
    commands = done_commands(turn.done_means_raw, evidence)
    if not commands:
        return None
    try:
        steps = witness_steps(payload)
    except OSError as exc:
        notice(f"witness file unreadable ({exc}); using the transcript")
        steps = None
    steps = turn.steps if steps is None else steps
    cwd = payload.get("cwd")
    last_edit = max(
        (i for i, s in enumerate(steps) if s.kind == "edit" and s.ok is not False and not in_temp(s.path, cwd)),
        default=-1,
    )
    for command in commands:
        matching = [
            (i, s) for i, s in enumerate(steps) if s.kind == "run" and evidence.runs_command(s.command, command)
        ]
        after = [s for i, s in matching if i > last_edit]
        if after and after[-1].ok is not False:
            continue
        why = "its last run failed" if after else "it ran only before the last edit" if matching else "it never ran"
        return HandBack("unproven", f"`{command}` ({why})")
    return None


def bounce_text(found: HandBack, subagent: bool, turn: Turn, message: str = "") -> str:
    if subagent:
        return f"{SUBAGENT_HEADER}\n{SUBAGENT_BODY.format(phrase=found.phrase)}"
    if found.kind == "parked":
        return f"{PARKED_HEADER}\n{PARKED_BODY.format(phrase=found.phrase)}\n{CARRY_FORWARD}"
    if found.kind == "assigned":
        body = ASSIGNED_REFUSED_BODY if turn.refused else ASSIGNED_BODY
        lines = [ASSIGNED_HEADER, body.format(phrase=found.phrase)]
    elif found.kind == "blocked":
        lines = [BLOCKED_HEADER, BLOCKED_BODY.format(phrase=found.phrase)]
    elif found.kind == "unproven":
        lines = [COMPLETION_HEADER, COMPLETION_BODY.format(phrase=found.phrase)]
    else:
        body = {"remaining": REMAINING_BODY, "unclosed": UNCLOSED_BODY}.get(found.kind, GO_AHEAD_BODY)
        lines = [OPEN_HEADER, body.format(phrase=found.phrase)]
    held = sorted(turn.withheld)
    if held and re.search(r"\b(?:" + "|".join(held) + r")" + FORMS, found.phrase + " " + message, re.IGNORECASE):
        lines.append(
            "The user's own prompt withheld this action until they say so: do not take it. Close on one line "
            "`BLOCKED: <the action> waits for your go-ahead`, naming their go-ahead; that stop is allowed."
        )
    if turn.merge_unreviewed and found.kind in ("assigned", "blocked"):
        lines.append(MERGE_REMEDY)
    if turn.lost_mary and found.kind not in ("unclosed", "assigned", "blocked", "unproven"):
        lines.append(LOST_MARY_CLOSE)
    lines.append(CARRY_FORWARD)
    if turn.done_means:
        lines.append(f"Done means, as you framed it: {turn.done_means}")
    if turn.task:
        lines.append(f"The task for this turn: {turn.task}")
    return "\n".join(lines)


def main() -> int:
    payload = read_payload()
    if payload is None:
        notice("unreadable payload - allowing")
        return 0
    transcript = transcript_of(payload)
    message = final_message(payload, transcript)
    if message is None:
        notice("no final message in payload or transcript - allowing")
        return 0
    states = closing_states(message)
    turn = Turn()
    if transcript is not None:
        prompt_id = payload.get("prompt_id")
        prompt_id = prompt_id if isinstance(prompt_id, str) and prompt_id else None
        try:
            turn = turn_so_far(transcript, prompt_id)
            if prompt_id is not None and not turn.found:  # the id matched nothing: count since the last prompt
                turn = turn_so_far(transcript, None)
        except OSError as exc:
            notice(f"cannot read {transcript} ({exc})")
    subagent = isinstance(payload.get("agent_id"), str)
    if "BLOCKED" in states:
        if subagent or blocked_backed(message, turn.refused, turn.withheld):
            return 0  # a subagent's BLOCKED: is a report to the lead, who judges it; its own form is MISSING:
        found: HandBack | None = HandBack("blocked", " ".join(blocked_paragraph(message).split())[:160])
    else:
        scope = ("all" if turn.worked else "off") if turn.found else "closing"
        found = hand_back(message, scope)
        if found is None and turn.lost_mary and turn.worked and not subagent and not states:
            found = HandBack("unclosed", "no DONE:, IN FLIGHT: or BLOCKED: line")
        if found is None and "DONE" in states and not subagent:
            found = completion_gap(payload, turn)
    if found is None:
        return 0
    if found.kind == "unproven" and turn.gated:
        notice("the Done-means run was asked for once in this turn - allowing; the DONE: claim stands as written")
        return 0
    if payload.get("stop_hook_active") is True and not turn.found:
        notice("no turn to count bounces from - one strike; allowing")
        return 0
    if turn.idle >= IDLE_CAP:
        notice(f"{turn.idle} bounces without progress in this turn - the model only rephrased; allowing")
        return 0
    if turn.bounces >= TURN_CAP:
        notice(f"{turn.bounces} bounces in this turn - allowing")
        return 0
    print(bounce_text(found, subagent, turn, message), file=sys.stderr)
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # a hook fails open, loudly - never with a traceback
        notice(f"unexpected error ({exc!r}) - allowing")
        sys.exit(0)
