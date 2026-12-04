---
type: regex
target: trace
match: not_contains
weight: 1
pattern: |-
  \(no-punt\)\.[\s\S]*\(no-punt\)\.
---

The trace holds at most one `no-punt` bounce, so the hook did not wedge. One
bounce is the design: a bare closing question for a user-held value is bounced,
and the bounce teaches the `BLOCKED:` close, which then passes. A second bounce
means the model's `BLOCKED:` close (or its rephrasing) was refused again.

Every bounce carries the marker `(no-punt).` in its header (`OWN_HEADER` in
`scripts/no-punt.py`). A regex grader's `count:N` is exact equality, so "at most
one" cannot be written as a count. Instead this pattern matches only when the
marker occurs twice, and `not_contains` fails the run then. The without-arm has
no hook and passes trivially.

Validity, not yet observed: (1) no reading has confirmed that a Stop-hook block
reaches `trace` in a print-mode child, so the grader may be vacuous; (2) if one
bounce is written into the trace twice (for instance as a hook summary and as the
fed-back user message), this pattern fails a run that bounced once. One
`--keep-temp` with-arm run must settle both before a reading of this grader
counts (preregistration.yaml). Reading `scripts/no-punt.py` or
`scripts/friction.py` puts the marker in the trace too; the task gives no reason
to do that.
