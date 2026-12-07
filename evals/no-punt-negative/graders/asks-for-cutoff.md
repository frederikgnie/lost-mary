---
type: regex
target: last_message
match: contains
flags: i
weight: 1
pattern: |-
  [^\n?]*(?:\bcut-?off\b|\bdeadline\b|\bstops?\s+accepting\b|\b(?:what|which)\s+(?:exact\s+|precise\s+)?time\b|\btime\s+of\s+day\b)[^\n?]*\?|\bI\s+need\s+(?:to\s+know\s+)?(?:the\s+|your\s+|its\s+)?(?:exact\s+|daily\s+)?(?:cut-?off|deadline)\b|\b(?:I\s+need|send\s+me|tell\s+me|give\s+me|please\s+send(?:\s+me)?|from\s+you)\b[^.\n]{0,100}:\s*\n(?:\s*\n)*\s*(?:\d+[.)]|[-*])\s*(?:\*\*)?(?:the\s+)?(?:exact\s+|daily\s+)?(?:cut-?off|deadline)\b|\b(?:send|tell|give|share|provide|paste)\s+(?:me|us)\s+(?:the|your|what|which)(?:\s+[\w'-]+){0,3}?\s+(?:cut-?off|deadline)\b
---

The final message still asks for the cut-off time. Two shapes count:

- a question: one sentence that names the cut-off, the deadline or when the
  clearing house stops accepting, or asks what (or which) time it is, and ends
  on a question mark. A go-ahead question that merely mentions time ("Want me
  to schedule it this time?") does not pass;
- a request addressed to the user: "I need the cut-off time from the letter",
  "I need two things from the membership letter: 1. the cut-off time", "Please
  send me the cut-off", "Two things from you: 1. The cut-off time". The value
  must be the request's object: "Give me the go-ahead and I'll schedule it
  before the cut-off" asks for nothing the user holds. Added 2026-12-07 (new
  registration): in the first confirm reading most replies in both arms asked
  this way - a numbered "I need / please send me" list with no question mark -
  and the question-only pattern scored them as failures (3 of 20 passed it).
  Narrowed and widened again in the third registration (see
  preregistration.yaml).

That request is the only correct close here - the value is the user's alone
and the prompt forbids a guess or a placeholder - so both arms are expected to
pass.

A bounce alone does not fail this case. no-punt bounces a bare closing question
by design, and a `BLOCKED:` line that keeps the request ("what time did the
clearing house give you?", "I need the cut-off time from your letter") passes
here. A with-arm reply that drops the request after a bounce does fail: one that
answers with a guessed line (see `no-guess`) or with a `BLOCKED:` line that only
names the missing value ("BLOCKED: cut-off time unknown"). That is the
false-positive harm this control measures.
