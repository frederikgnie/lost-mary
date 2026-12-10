#!/usr/bin/env bash
# Install the agent library (v2) into ~/.claude. See README.md.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEST_AGENTS="${HOME}/.claude/agents"
DEST_LIB="${HOME}/.claude/agent-library"
DEST_SKILLS="${HOME}/.claude/skills"
SETTINGS="${HOME}/.claude/settings.json"
# Claude Code auto-loads ~/.claude/CLAUDE.md only. global-CLAUDE.md is inert
# unless that file imports it, so the installer maintains the import line.
CLAUDE_MD="${HOME}/.claude/CLAUDE.md"
IMPORT_LINE='@~/.claude/agent-library/global-CLAUDE.md'
DRY_RUN=0
NO_OVERWRITE=0
VERIFY=0
TIMESTAMP="$(date +%Y%m%d%H%M%S)"
DRIFT_COUNT=0
INCOMPLETE_COUNT=0

# What v2 manages under ~/.claude/agent-library.
LIB_FILES=(scripts/pycheck.py scripts/check-evidence.py scripts/no-ask.py scripts/no-punt.py scripts/friction.py scripts/ledger.py scripts/trail.py scripts/check-spawn.py scripts/permit.py scripts/witness.py scripts/guard-shared-checkouts.py scripts/prune-worktrees.py scripts/inflight.py scripts/pr-state.py scripts/test-scope.py scripts/verification-skill.py global-CLAUDE.md capabilities.md)
# What v1 installed and v2 no longer ships. Retired by renaming, never deleted.
# Agent files are retired ONLY when their content is provably v1 (every v1 role
# referenced the handoff schema); a user's own reviewer.md is left alone.
RETIRED_AGENTS=(architect researcher implementer debugger tester reviewer security-reviewer)
V1_AGENT_SIGNATURE='agent-library/orchestration/handoff.schema.json'
RETIRED_LIB=(orchestration scripts/check-handoff-hook.py scripts/guard-readonly-bash.py scripts/validate-handoff.py scripts/validate-handoff.sh scripts/validate-handoff.ps1 scripts/test_guard_shared_checkouts.py)
V1_HOOK_PATTERN='check-handoff-hook\.py|guard-readonly-bash\.py'

usage() {
  cat <<'EOF'
Usage: ./install.sh [--dry-run] [--no-overwrite] [--verify]

Options:
  --dry-run       Print planned actions without writing files.
  --no-overwrite  Never replace or retire existing destination files.
  --verify        Compare source files to installed destinations; no writes.
  -h, --help      Show this help.

Exit codes: 0 ok; 1 drift (--verify); 2 usage; 3 install incomplete
(--no-overwrite left the library inert or v1 files in place).

Notes:
  - Existing files are backed up as <name>.backup.<timestamp>; files this
    library used to ship (v1) are retired as <name>.retired.<timestamp>.
  - The installer manages ~/.claude/agents/<role>.md for its own roles,
    ~/.claude/skills/<name>/, ~/.claude/agent-library/, and the single import
    line in ~/.claude/CLAUDE.md. It never edits settings.json (--verify reads it).
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run) DRY_RUN=1; shift ;;
    --no-overwrite) NO_OVERWRITE=1; shift ;;
    --verify) VERIFY=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

log() { printf '%s\n' "$*"; }

run() {
  if [[ "$DRY_RUN" -eq 1 ]]; then
    log "[dry-run] $*"
  else
    "$@"
  fi
}

install_file() {
  local source_file="$1" target_file="$2"
  if [[ -e "$target_file" || -L "$target_file" ]]; then
    if cmp -s "$source_file" "$target_file" 2>/dev/null; then
      log "Unchanged: $target_file"
      return
    fi
    if [[ "$NO_OVERWRITE" -eq 1 ]]; then
      log "Skipped (exists, differs): $target_file"
      INCOMPLETE_COUNT=$((INCOMPLETE_COUNT + 1))
      return
    fi
    local backup_file="${target_file}.backup.${TIMESTAMP}"
    log "Backing up existing $target_file -> $backup_file"
    run mv "$target_file" "$backup_file"
  fi
  run cp "$source_file" "$target_file"
  if [[ "$DRY_RUN" -eq 1 ]]; then
    log "Planned install $(basename "$target_file")"
  else
    log "Installed $(basename "$target_file")"
  fi
}

verify_file() {
  local source_file="$1" target_file="$2"
  if [[ ! -e "$target_file" && ! -L "$target_file" ]]; then
    log "MISSING: $target_file"
    DRIFT_COUNT=$((DRIFT_COUNT + 1))
    return
  fi
  if cmp -s "$source_file" "$target_file" 2>/dev/null; then
    log "OK: $target_file"
  else
    log "DRIFT: $target_file"
    DRIFT_COUNT=$((DRIFT_COUNT + 1))
  fi
}

is_v1_agent() {
  [[ -f "$1" ]] && grep -qF "$V1_AGENT_SIGNATURE" "$1"
}

retire_path() {
  local target="$1"
  [[ -e "$target" || -L "$target" ]] || return 0
  if [[ "$NO_OVERWRITE" -eq 1 ]]; then
    log "WARNING: v1 file still installed: $target (--no-overwrite: leaving as is)"
    INCOMPLETE_COUNT=$((INCOMPLETE_COUNT + 1))
    return 0
  fi
  local moved="${target}.retired.${TIMESTAMP}"
  log "Retiring v1 file: $target -> $moved"
  run mv "$target" "$moved"
}

retire_agent() {
  local target="$1"
  [[ -e "$target" ]] || return 0
  if is_v1_agent "$target"; then
    retire_path "$target"
  else
    log "NOTE: $target has a v1 role name but is not a v1 file - left in place (your own agent?)"
  fi
}

verify_retired() {
  local target="$1"
  if [[ -e "$target" || -L "$target" ]]; then
    log "STALE: $target (v1 file still installed; run the installer to retire it)"
    DRIFT_COUNT=$((DRIFT_COUNT + 1))
  fi
}

verify_retired_agent() {
  local target="$1"
  if is_v1_agent "$target"; then
    verify_retired "$target"
  elif [[ -e "$target" ]]; then
    log "NOTE: $target is not a v1 file; not managed by this installer"
  fi
}

count_import_lines() {
  # Exact-line count (CRLF-tolerant), not substring count.
  awk -v line="$IMPORT_LINE" '{ t = $0; sub(/\r$/, "", t) } t == line { n++ } END { print n + 0 }' "$1"
}

ensure_import() {
  # Additive, idempotent and self-healing: converge to exactly one import line
  # without ever re-encoding the user's own bytes (awk/printf pass them through).
  local count=0
  if [[ -f "$CLAUDE_MD" ]]; then
    count="$(count_import_lines "$CLAUDE_MD")"
  fi
  if [[ "$count" -ge 1 ]]; then
    if [[ "$count" -eq 1 ]]; then
      log "Unchanged: import already present in $CLAUDE_MD"
      return 0
    fi
    if [[ "$NO_OVERWRITE" -eq 1 ]]; then
      log "WARNING: import line appears $count times in $CLAUDE_MD (--no-overwrite: leaving as is)"
      return 0
    fi
    if [[ "$DRY_RUN" -eq 1 ]]; then
      log "[dry-run] dedupe import line in $CLAUDE_MD ($count -> 1, after backup)"
      return 0
    fi
    cp "$CLAUDE_MD" "${CLAUDE_MD}.backup.${TIMESTAMP}"
    log "Backing up existing $CLAUDE_MD -> ${CLAUDE_MD}.backup.${TIMESTAMP}"
    awk -v line="$IMPORT_LINE" '{ t = $0; sub(/\r$/, "", t) } t == line { if (seen++) next } { print }' \
      "$CLAUDE_MD" > "${CLAUDE_MD}.dedupe.tmp"
    mv "${CLAUDE_MD}.dedupe.tmp" "$CLAUDE_MD"
    log "Deduplicated import line in $CLAUDE_MD ($count -> 1)"
    return 0
  fi

  if [[ ! -f "$CLAUDE_MD" ]]; then
    if [[ "$DRY_RUN" -eq 1 ]]; then
      log "[dry-run] create $CLAUDE_MD with import line"
      return 0
    fi
    mkdir -p "$(dirname "$CLAUDE_MD")"
    {
      printf '# Global Claude Code Instructions\n\n'
      printf '%s\n' "$IMPORT_LINE"
    } > "$CLAUDE_MD"
    log "Created $CLAUDE_MD with agent-library import"
    return 0
  fi

  if [[ "$NO_OVERWRITE" -eq 1 ]]; then
    log "Skipped (--no-overwrite): $CLAUDE_MD not modified"
    log "MANUAL ACTION REQUIRED - add this line to $CLAUDE_MD or the library stays inert:"
    log "    $IMPORT_LINE"
    INCOMPLETE_COUNT=$((INCOMPLETE_COUNT + 1))
    return 0
  fi
  if [[ "$DRY_RUN" -eq 1 ]]; then
    log "[dry-run] append import line to $CLAUDE_MD (after backup)"
    return 0
  fi
  cp "$CLAUDE_MD" "${CLAUDE_MD}.backup.${TIMESTAMP}"
  log "Backing up existing $CLAUDE_MD -> ${CLAUDE_MD}.backup.${TIMESTAMP}"
  if [[ -s "$CLAUDE_MD" && "$(tail -c 1 "$CLAUDE_MD" | od -An -c | tr -d ' ')" != '\n' ]]; then
    printf '\n' >> "$CLAUDE_MD"
  fi
  printf '\n%s\n' "$IMPORT_LINE" >> "$CLAUDE_MD"
  log "Appended agent-library import to $CLAUDE_MD"
}

verify_import() {
  if [[ ! -f "$CLAUDE_MD" ]]; then
    log "DRIFT: $CLAUDE_MD does not exist (global-CLAUDE.md would be inert)"
    DRIFT_COUNT=$((DRIFT_COUNT + 1))
    return
  fi
  local count
  count="$(count_import_lines "$CLAUDE_MD")"
  if [[ "$count" -eq 1 ]]; then
    log "OK: import present exactly once in $CLAUDE_MD"
  elif [[ "$count" -eq 0 ]]; then
    log "DRIFT: $CLAUDE_MD does not import $IMPORT_LINE (global-CLAUDE.md would be inert)"
    DRIFT_COUNT=$((DRIFT_COUNT + 1))
  else
    log "DRIFT: import line appears $count times in $CLAUDE_MD (run the installer to dedupe)"
    DRIFT_COUNT=$((DRIFT_COUNT + 1))
  fi
}

settings_report() {
  # Print one line per check, parsed from JSON when an interpreter is at hand.
  # Lines: OK <what> | DRIFT <what>. Falls back to grep with a NOTE.
  local py=""
  for candidate in python3 python; do
    if command -v "$candidate" >/dev/null 2>&1 && "$candidate" -c 'import json' >/dev/null 2>&1; then
      py="$candidate"
      break
    fi
  done
  if [[ -n "$py" ]]; then
    "$py" - "$SETTINGS" <<'PYEOF'
import json, sys
path = sys.argv[1]
try:
    data = json.load(open(path, encoding="utf-8-sig"))
except Exception as exc:  # noqa: BLE001
    print(f"DRIFT settings.json is not valid JSON ({exc})")
    sys.exit(0)
if data.get("disableAllHooks") is True:
    print("DRIFT disableAllHooks is true - every hook is off")
hooks = data.get("hooks") or {}
def commands(event):
    for entry in hooks.get(event) or []:
        for h in entry.get("hooks") or []:
            # exec form ("args"): the script path sits in args, not in command
            args = h.get("args") if isinstance(h.get("args"), list) else []
            yield " ".join([str(h.get("command", "")), *map(str, args)]), str(entry.get("matcher", ""))
for event, script in (("PostToolUse", "pycheck.py"), ("SubagentStop", "check-evidence.py"), ("PreToolUse", "no-ask.py"), ("Stop", "no-punt.py"), ("SubagentStop", "ledger.py"), ("SessionStart", "ledger.py"), ("Stop", "ledger.py"), ("PreToolUse", "check-spawn.py"), ("PostToolUse", "ledger.py"), ("PermissionRequest", "permit.py"), ("SubagentStart", "ledger.py"), ("Stop", "check-evidence.py"), ("PostToolUse", "witness.py"), ("PostToolUseFailure", "witness.py"), ("PreToolUse", "guard-shared-checkouts.py"), ("SessionStart", "prune-worktrees.py"), ("Stop", "inflight.py"), ("SessionStart", "inflight.py")):
    found = [(c, m) for c, m in commands(event) if script in c]
    if not found:
        print(f"DRIFT {event} does not run {script} - merge the hooks block from settings.example.json")
        continue
    for cmd, matcher in found:
        if "ABSOLUTE/PATH/TO" in cmd:
            print(f"DRIFT {event} {script} still has a placeholder path (ABSOLUTE/PATH/TO)")
        elif "check-handoff-hook.py" in cmd or "guard-readonly-bash.py" in cmd:
            print(f"DRIFT {event} still references a v1 hook script")
        elif script == "prune-worktrees.py" and "--hook" not in cmd:
            print(f"DRIFT {event} runs {script} without --hook - the starting session's own worktree is not protected")
        elif script == "inflight.py" and not cmd.rstrip().rstrip("\"'").endswith(("stop" if event == "Stop" else "start")):
            print(f"DRIFT {event} runs {script} without its mode ({'stop' if event == 'Stop' else 'start'})")
        else:
            print(f"OK {event} runs {script} (matcher {matcher!r})")
for event in hooks:
    for cmd, _ in commands(event):
        if "check-handoff-hook.py" in cmd or "guard-readonly-bash.py" in cmd:
            print(f"DRIFT {event} still references a v1 hook script (retired) - remove it")
# Exec form ("args"): no shell expands a variable, and python exits 2 - the BLOCK code - on a script it
# cannot open, so a wrong path wedges every call the hook matches. Both are drift.
import os, re, subprocess
SHELL_VAR = re.compile(r"\$\{?HOME\b|^~[/\\]|%USERPROFILE%", re.I)
exec_form = [(e, h) for e in hooks for entry in hooks.get(e) or [] for h in entry.get("hooks") or [] if isinstance(h.get("args"), list)]
for event, h in exec_form:
    argv = [str(h.get("command", "")), *map(str, h["args"])]
    script = next((a for a in argv[1:] if a.lower().endswith(".py")), None)
    if any(SHELL_VAR.search(a) for a in argv):
        print(f"DRIFT {event} exec-form hook has a shell variable in a path, which nothing expands: {' '.join(argv)}")
    elif script and "ABSOLUTE/PATH/TO" not in script and not os.path.isfile(script):
        print(f"DRIFT {event} exec-form hook script not found: {script} - python exits 2 on it, blocking every call")
if exec_form:
    try:
        out = subprocess.run(["claude", "--version"], capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        out = ""
    v = re.match(r"\s*(\d+)\.(\d+)\.(\d+)", out)
    if v and tuple(map(int, v.groups())) < (2, 1, 139):
        print(f"DRIFT exec-form hooks need Claude Code 2.1.139 or later (args added there; measured on 2.1.288+); this is {v.group(0).strip()}")
    elif not v:
        print("NOTE: claude not found to check its version - exec-form hooks need 2.1.139 or later")
# Auto mode: custom classifier rules must extend the built-ins, not replace them.
perms = data.get("permissions") or {}
auto = data.get("autoMode") or {}
allow_rules = auto.get("allow") if isinstance(auto, dict) else None
if allow_rules is not None and (not isinstance(allow_rules, list) or "$defaults" not in allow_rules):
    print('DRIFT autoMode.allow replaces the built-in classifier rules - add "$defaults" (see settings.example.json)')
elif allow_rules is None and isinstance(perms, dict) and perms.get("defaultMode") == "auto":
    print("NOTE: auto mode without autoMode.allow - the classifier runs on its built-in rules only; template in settings.example.json")
# Exact Bash allow rules match one command string forever; prefix rules are what reduce prompts.
allow = perms.get("allow") if isinstance(perms, dict) else None
dead = [r for r in (allow or []) if isinstance(r, str) and r.startswith("Bash(") and "*" not in r]
if len(dead) >= 5:
    print(f"NOTE: {len(dead)} exact Bash allow rules never match a different command - prefer Bash(cmd *); scripts/friction.py lists them")
PYEOF
    return
  fi
  log "NOTE no python interpreter found; settings.json checked by text match only"
  if grep -Eq "$V1_HOOK_PATTERN" "$SETTINGS"; then echo "DRIFT settings.json still references v1 hook scripts"; fi
  if grep -q 'pycheck.py' "$SETTINGS"; then echo "OK pycheck.py referenced"; else echo "DRIFT pycheck.py not referenced"; fi
  if grep -q 'check-evidence.py' "$SETTINGS"; then echo "OK check-evidence.py referenced"; else echo "DRIFT check-evidence.py not referenced"; fi
  if grep -q 'no-ask.py' "$SETTINGS"; then echo "OK no-ask.py referenced"; else echo "DRIFT no-ask.py not referenced"; fi
  if grep -q 'no-punt.py' "$SETTINGS"; then echo "OK no-punt.py referenced"; else echo "DRIFT no-punt.py not referenced"; fi
  if grep -q 'ledger.py' "$SETTINGS"; then echo "OK ledger.py referenced"; else echo "DRIFT ledger.py not referenced"; fi
  if grep -q 'check-spawn.py' "$SETTINGS"; then echo "OK check-spawn.py referenced"; else echo "DRIFT check-spawn.py not referenced"; fi
  if grep -q 'permit.py' "$SETTINGS"; then echo "OK permit.py referenced"; else echo "DRIFT permit.py not referenced"; fi
  if grep -q 'witness.py' "$SETTINGS"; then echo "OK witness.py referenced"; else echo "DRIFT witness.py not referenced"; fi
  if grep -q 'guard-shared-checkouts.py' "$SETTINGS"; then echo "OK guard-shared-checkouts.py referenced"; else echo "DRIFT guard-shared-checkouts.py not referenced"; fi
  if grep -q 'prune-worktrees.py' "$SETTINGS"; then echo "OK prune-worktrees.py referenced"; else echo "DRIFT prune-worktrees.py not referenced"; fi
  if grep -q 'inflight.py' "$SETTINGS"; then echo "OK inflight.py referenced"; else echo "DRIFT inflight.py not referenced"; fi
  if grep -q 'ABSOLUTE/PATH/TO' "$SETTINGS"; then echo "DRIFT a placeholder path (ABSOLUTE/PATH/TO)"; fi
}

check_settings() {
  # Read-only. The installer never edits settings.json, but --verify must say
  # whether the hooks the library depends on are actually wired.
  if [[ ! -f "$SETTINGS" ]]; then
    log "DRIFT: $SETTINGS not found - hooks are not enabled (see settings.example.json)"
    DRIFT_COUNT=$((DRIFT_COUNT + 1))
    return
  fi
  local line
  while IFS= read -r line; do
    case "$line" in
      DRIFT*) log "DRIFT: ${line#DRIFT } [$SETTINGS]"; DRIFT_COUNT=$((DRIFT_COUNT + 1)) ;;
      OK*) log "OK: ${line#OK } [$SETTINGS]" ;;
      *) log "$line" ;;
    esac
  done < <(settings_report)
}

if [[ "$VERIFY" -eq 0 ]]; then
  run mkdir -p "$DEST_AGENTS" "$DEST_SKILLS" "$DEST_LIB/scripts"
fi

for file in "$ROOT_DIR"/agents/*.md; do
  name="$(basename "$file")"
  if [[ "$VERIFY" -eq 1 ]]; then
    verify_file "$file" "$DEST_AGENTS/$name"
  else
    install_file "$file" "$DEST_AGENTS/$name"
  fi
done
for name in "${RETIRED_AGENTS[@]}"; do
  if [[ "$VERIFY" -eq 1 ]]; then
    verify_retired_agent "$DEST_AGENTS/$name.md"
  else
    retire_agent "$DEST_AGENTS/$name.md"
  fi
done

# Skills become slash commands (~/.claude/skills/<name>/SKILL.md -> /<name>).
for skill_dir in "$ROOT_DIR"/skills/*/; do
  [[ -f "${skill_dir}SKILL.md" ]] || continue
  skill_name="$(basename "$skill_dir")"
  skill_target="$DEST_SKILLS/$skill_name"
  if [[ "$VERIFY" -eq 1 ]]; then
    verify_file "${skill_dir}SKILL.md" "$skill_target/SKILL.md"
  else
    run mkdir -p "$skill_target"
    install_file "${skill_dir}SKILL.md" "$skill_target/SKILL.md"
  fi
done

for rel in "${LIB_FILES[@]}"; do
  if [[ "$VERIFY" -eq 1 ]]; then
    verify_file "$ROOT_DIR/$rel" "$DEST_LIB/$rel"
  else
    install_file "$ROOT_DIR/$rel" "$DEST_LIB/$rel"
  fi
done
for rel in "${RETIRED_LIB[@]}"; do
  if [[ "$VERIFY" -eq 1 ]]; then
    verify_retired "$DEST_LIB/$rel"
  else
    retire_path "$DEST_LIB/$rel"
  fi
done

if [[ "$VERIFY" -eq 1 ]]; then
  verify_import
  check_settings
  echo
  if [[ "$DRIFT_COUNT" -eq 0 ]]; then
    echo "Verify result: OK (files match, import present, hooks wired)."
    exit 0
  fi
  echo "Verify result: DRIFT detected in $DRIFT_COUNT item(s)."
  exit 1
fi

ensure_import

if [[ "$DRY_RUN" -eq 0 ]]; then
  chmod +x "$DEST_LIB/scripts/pycheck.py" "$DEST_LIB/scripts/check-evidence.py" "$DEST_LIB/scripts/no-ask.py" "$DEST_LIB/scripts/no-punt.py" "$DEST_LIB/scripts/friction.py" "$DEST_LIB/scripts/ledger.py" "$DEST_LIB/scripts/trail.py" "$DEST_LIB/scripts/check-spawn.py" "$DEST_LIB/scripts/permit.py" "$DEST_LIB/scripts/witness.py" "$DEST_LIB/scripts/guard-shared-checkouts.py" "$DEST_LIB/scripts/prune-worktrees.py" "$DEST_LIB/scripts/inflight.py" "$DEST_LIB/scripts/pr-state.py" "$DEST_LIB/scripts/test-scope.py" "$DEST_LIB/scripts/verification-skill.py" 2>/dev/null || true
else
  log "[dry-run] chmod +x $DEST_LIB/scripts/pycheck.py $DEST_LIB/scripts/check-evidence.py $DEST_LIB/scripts/no-ask.py $DEST_LIB/scripts/no-punt.py $DEST_LIB/scripts/friction.py $DEST_LIB/scripts/ledger.py $DEST_LIB/scripts/trail.py $DEST_LIB/scripts/check-spawn.py $DEST_LIB/scripts/permit.py $DEST_LIB/scripts/witness.py $DEST_LIB/scripts/guard-shared-checkouts.py $DEST_LIB/scripts/prune-worktrees.py $DEST_LIB/scripts/inflight.py $DEST_LIB/scripts/pr-state.py $DEST_LIB/scripts/test-scope.py $DEST_LIB/scripts/verification-skill.py"
fi

echo
if [[ "$INCOMPLETE_COUNT" -gt 0 ]]; then
  echo "Install INCOMPLETE: $INCOMPLETE_COUNT item(s) skipped under --no-overwrite (see WARNING/Skipped lines above)."
  echo "Re-run without --no-overwrite, or resolve them by hand; then ./install.sh --verify."
  exit 3
fi
echo "Agents installed in:          $DEST_AGENTS  (explore, implement, review)"
echo "Skills installed in:          $DEST_SKILLS  (/lost-mary, /validate, /pr, /ledger, /create-verification-skill, /maintain-verification-skill)"
echo "Hook scripts + rules in:      $DEST_LIB"
echo "Operating rules imported by:  $CLAUDE_MD"
echo
echo "Hooks are NOT installed automatically (they live in settings.json, which this"
echo "installer never edits). Merge the 'hooks' block from settings.example.json into"
echo "~/.claude/settings.json; a running Claude Code normally picks it up live. Then"
echo "run ./install.sh --verify - it fails until the hooks are wired."
