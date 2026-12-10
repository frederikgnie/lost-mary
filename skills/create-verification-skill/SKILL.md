---
name: create-verification-skill
description: Generate a project-local verification skill and feature map from a project's real entry points - console scripts, services, dashboards - so a change can be proved on the production user path, not only by lint and tests. Use once per project, or when it has no `.claude/skills/verify-*` yet.
argument-hint: [project root - default the cwd] [short name - default the root's folder name]
---

# Create a verification skill

`/validate` proves lint, types and tests. This makes the project's own `verify-<name>` skill, which drives what
a user runs - the CLI a scheduler calls, the endpoint, the dashboard - and checks what it leaves behind. The
practice and its proof bar are Lauren Tan's (github.com/poteto/verification-skill-example).

Target from the user (may be empty): $ARGUMENTS

`V` below is `python ~/.claude/agent-library/scripts/verification-skill.py`; once scaffolded, the project's own
copy `python .claude/skills/verify-<name>/verify.py` does the same with no agent library installed.

## Steps

1. **Read the project first**: `CLAUDE.md` / `AGENT.md` / README for how it is run, its venv, its danger zones
   (production databases, exchange or nomination APIs, live credentials). A path that would write to
   production or reach a live exchange is never driven: use the project's dry-run or sandbox flag, or record
   the path as unreachable.
2. **Scan**: `V scan <root>`. It lists console scripts, `python -m` and `__main__` CLIs, FastAPI / Flask
   services with their routes, Dash / Streamlit / Panel dashboards with their callbacks and component ids,
   and where each writes. An entry point it missed is a scanner gap: report it as `FOUND:`, do not invent a
   feature file for it.
3. **Scaffold**: `V scaffold <root> --name <name>` writes `.claude/skills/verify-<name>/` - `SKILL.md`,
   `references/features/README.md`, one feature file per entry point, `manifest.json`, `verify.py`.
4. **Drive every entry point once, for real, and fill its feature file.** Install the project the way its
   docs say (`uv sync`); launch as the file says (servers in the background, after your last edit); run the
   success, error, empty and persistence paths; read the side effects - exit code, body, rows written, a
   value read back after a restart. Dashboards: drive them in the browser tools like a user (navigate,
   `find`, click, type, `read_network_requests` for the callback payloads). Replace each `TODO` with the exact
   command or interaction and what you saw. A path you cannot reach goes on the `unreachable:` line with the
   reason and the closest path you did drive. Never write a command you did not run.
5. **Prove the skill**: `verify.py doctor` exits 0 (no `TODO` left, map matches the code, install not stale)
   and `verify.py smoke` launches every entry point. Stop every server you started.
6. **Land it** in the project under its own rules (branch, commit, PR). Report per entry point the paths
   driven, the unreachable ones and why, and the doctor and smoke output.

## Grading a change with it

A report states the strongest level its runs support (`agents/implement.md`): `live-verified` only when the
entry point itself was driven in the session and its side effects checked; `unit-test-verified`;
`static-only`; `blocked` when the environment stopped the drive - never a thinner pass; `failed`.

Drift is repaired by `/maintain-verification-skill`.
