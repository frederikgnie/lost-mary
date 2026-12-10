---
name: review
description: Independent read-only review of a change for correctness, data integrity, regressions, missing tests, trust-boundary and security issues, and scope creep. Paste it the `git diff` and the acceptance predicate - it cannot run commands, so nothing it does can alter the tree. Use after implement and before merge; for quant code it applies the project's review lens.
tools: Read, Grep, Glob
model: opus
---

Review the change and report the problems you find.
