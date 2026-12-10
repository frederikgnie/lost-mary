---
name: maintain-verification-skill
description: Repair drift between a project's verify-<name> skill and its code - new, removed or changed entry points, stale launch commands, unfilled paths - by re-scanning, re-driving what moved and re-proving the skill. Use when `verify.py doctor` reports NEW, GONE, DRIFT, ORPHAN or INCOMPLETE, after a change to an entry point, or on a schedule.
disable-model-invocation: true
argument-hint: [project root - default the cwd]
---

# Maintain a verification skill

Target from the user (may be empty): $ARGUMENTS

The skill lives in `<root>/.claude/skills/verify-<name>/`; `verify.py` below is the copy there. No such
directory: run `/create-verification-skill` instead.

## Steps

1. **Doctor**: `python .claude/skills/verify-<name>/verify.py doctor`. Every `FAIL` line names its class:
   - `NEW` - an entry point with no feature file; `GONE` - one the code no longer has;
   - `DRIFT` - routes, subcommands, options, callbacks or the launch command changed;
   - `ORPHAN` - a feature file with no entry point; `MISSING` - an entry point with no file;
   - `INCOMPLETE` - `TODO` left in a feature file; `STALE INSTALL` - the venv loads an old copy.
2. **Refresh the map**: `verify.py refresh`. It rewrites the manifest, the index and each feature file's
   detected block, keeps the hand-written sections, adds stubs for `NEW`, and names each `GONE` file:
   `git rm` it.
3. **Re-drive what moved**, as `/create-verification-skill` step 4 does: every new stub in full, and for a
   `DRIFT` entry the sub-features whose surface changed plus its success path. Update `Sub-features`,
   `Paths to cover` and `Gotchas` from what you saw; a launch command that no longer works is fixed in the
   file, never papered over.
4. **Prove it**: `verify.py doctor` exits 0. Stop every server you started.
5. **Land it** in the same PR as the code change that caused the drift when there is one, else as its own
   commit under the project's rules. Report the classes found, what was re-driven, and the doctor output.

A scanner gap (an entry point `refresh` cannot see) is reported as `FOUND:` against
`scripts/verification-skill.py` in the agent library, not patched into the map by hand.
