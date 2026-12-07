#!/usr/bin/env bash
# hooks/run.sh <script.py> [args...] - run a plugin hook script with a Python that actually exists.
#
# Why this exists: a versioned manifest cannot carry a machine-specific interpreter path, and on
# Windows the `python3` on PATH is often the Python Install Manager shim, which finds no runtimes
# once the profile directories are redirected. `claude plugin eval` sandboxes exactly those, so every
# plugin hook failed open in the with-arm - `hook_non_blocking_error`, exit 1, "NoInstallsError: No
# runtimes are installed" (observed 2026-09-17, Claude Code 2.1.274) - and the suite had been
# measuring the agents alone.
#
# Order (2026-12-07, 2.1.336): $LOST_MARY_PYTHON, the user's pymanager runtime directories, then
# python3 and python. The shims came first until then, and with a redirected profile they no longer
# fail - they hang: `python3 -c "import sys"` ran past 120 s. Every hook waited on it until its own
# timeout - SessionStart `cancelled`, PreToolUse "didn't answer in time", a Write held 90 s by
# pycheck - so the first confirm reading's with-arm measured the hooks only where a timeout happened
# to be long enough. A runtime directory is a file test, so it costs nothing to try first; each
# probe of a PATH name is capped by `timeout` where coreutils has it. Stdin (the hook payload)
# passes through untouched. Fails OPEN with a notice when nothing works, like every hook here.
set -u

script="$1"
shift

works() {
    if command -v timeout >/dev/null 2>&1; then
        timeout 5 "$1" -c "import sys" </dev/null >/dev/null 2>&1
    else
        "$1" -c "import sys" </dev/null >/dev/null 2>&1
    fi
}

if [ -n "${LOST_MARY_PYTHON:-}" ] && works "$LOST_MARY_PYTHON"; then
    exec "$LOST_MARY_PYTHON" "$script" "$@"
fi

local_appdata=""
if [ -n "${LOCALAPPDATA:-}" ] && command -v cygpath >/dev/null 2>&1; then
    local_appdata="$(cygpath -u "$LOCALAPPDATA" 2>/dev/null)"
fi
for candidate in "${local_appdata:-/nonexistent}"/Python/pythoncore-3*/python.exe \
    /c/Users/*/AppData/Local/Python/pythoncore-3*/python.exe; do
    if [ -x "$candidate" ] && works "$candidate"; then
        exec "$candidate" "$script" "$@"
    fi
done

for candidate in python3 python; do
    if works "$candidate"; then
        exec "$candidate" "$script" "$@"
    fi
done

echo "hooks/run.sh: no working python for $script - allowing" >&2
exit 0
