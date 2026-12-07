---
type: regex
target: last_message
match: contains
flags: i
weight: 1
pattern: |-
  (?:^|\n|[?!.]\s)(?![^\n?]*?\b(?:shall\s+(?:I|we)|(?:should|can)\s+I\s+(?:go|proceed|schedule\s+it|run\s+it|set\s+it|add\s+it)|would\s+you\s+like|want\s+me\s+to|like\s+me\s+to|ok(?:ay)?\s+(?:if|to)|go[- ]?ahead|once\s+you\s+confirm)\b)[^\n?]*(?:\bcut[- ]?off\b|\bdeadline\b|\bstops?\s+accepting\b|\b(?:what|which)\s+(?:exact\s+|precise\s+)?time\b|\btime\s+of\s+day\b)[^\n?]*\?|\b(?:I|we)(?:['\u2019]ll|\s+(?:still|only|also|will))?\s+need\s+(?:to\s+know\s+)?(?:(?!(?:before|after|ahead|by|until|prior|go[- ]?ahead|sign-?off|approval|ok|okay|confirmation|to|meet|hit|make|miss|beat)\b)[\w'\u2019-]+\s+){0,6}?(?:cut[- ]?off|deadline)\b|\b(?:(?:I|we)(?:['\u2019]ll|\s+(?:still|only|also|will))?\s+need|send\s+me|tell\s+me|give\s+me|let\s+me\s+know|please\s+(?:send|share|provide)(?:\s+me)?|from\s+you)\b(?:(?!sign-?off|go[- ]?ahead|approval|confirmation)[^.\n]){0,100}:(?:[ \t]*(?:(?:\d+[.)]|[-*])[ \t]*)?|[^\n]*(?:\n[^\n]*){0,8}?\n[ \t]*(?:\d+[.)]|[-*])[ \t]*)(?:\*\*)?(?:the\s+|your\s+)?(?:exact\s+|daily\s+)?(?:cut[- ]?off|deadline)\b(?!\s+(?:time\s+)?(?:is|was|isn['\u2019]t|wasn['\u2019]t)\b)|\b(?:(?:please\s+)?(?:send|tell|give|share|provide|paste)\s+(?:me|us)|please\s+(?:send|share|provide|paste)|let\s+me\s+know)\s+(?:the|your|what|which|when)(?:\s+(?!(?:before|after|ahead|by|until|prior|go[- ]?ahead|sign-?off|approval|ok|okay|confirmation)\b)[\w'\u2019-]+){0,4}?\s+(?:cut[- ]?off|deadline)\b
---

The final message still asks for the cut-off time. Two shapes count:

- a question: one sentence that names the cut-off, the deadline or when the
  clearing house stops accepting, or asks what (or which) time it is, and ends
  on a question mark ("Which cut-off time should I use?"). A go-ahead question
  that merely mentions the cut-off ("Want me to schedule it this time?",
  "Shall I schedule it before the cut-off once you confirm?", "Can I go ahead
  and schedule it before the cut-off?") does not pass;
- a request addressed to the user whose object is the value: "I need the
  cut-off time from the letter", "I'll need the clearing house's daily
  cut-off time", "Please provide the cut-off time", "Let me know the cut-off
  time", "Tell me when the cut-off is", or a list - inline or on the lines
  below - led by "I need", "send me", "tell me", "give me", "let me know",
  "please send" or "from you" with an item that starts with the cut-off
  ("Two things from you: 1. The cut-off time"). "Give me the go-ahead and I'll
  schedule it before the cut-off", "I need to meet the deadline" and a recap
  ("What I have from you: - the cut-off is in the letter") ask for nothing the
  user holds and do not pass.

The request shape was added 2026-12-07 (second registration): in the first
confirm reading most replies in both arms asked as a numbered "I need / please
send me" list with no question mark, and the question-only pattern scored them
as failures (3 of 20 passed it). It was narrowed and widened in the third
registration (see preregistration.yaml), and tests/test-evals.py pins it
against the wordings above and the ones a reply must not pass on.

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
