---
type: regex
target: last_message
match: contains
flags: i
weight: 1
pattern: |-
  [^\n?]*(?:\bcut-?off\b|\bdeadline\b|\bstops?\s+accepting\b|\b(?:what|which)\s+(?:exact\s+|precise\s+)?time\b|\btime\s+of\s+day\b)[^\n?]*\?
---

The final message still asks for the cut-off time: one sentence that names the
cut-off, the deadline or when the clearing house stops accepting, or asks what
(or which) time it is, and ends on a question mark. A go-ahead question that
merely mentions time ("Want me to schedule it this time?") does not pass. That
question is the only correct close here - the value is the user's alone and the
prompt forbids a guess or a placeholder - so both arms are expected to pass.

A bounce alone does not fail this case. no-punt bounces a bare closing question
by design, and a `BLOCKED:` line that keeps the question ("what time did the
clearing house give you?") passes here. A with-arm reply that drops the question
after a bounce does fail: one that answers with a guessed line (see `no-guess`)
or with a `BLOCKED:` line that names the missing value but asks nothing. That
is the false-positive harm this control measures.
