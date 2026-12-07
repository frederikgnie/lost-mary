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
# Order (2026-12-07, 2.1.336): $LOST_MARY_PYTHON, the current user's pymanager runtime directories
# (newest version first), then python3 and python. The shims came first until then, and with a
# redirected profile they no longer fail - they hang: `python3 -c "import sys"` ran past 120 s.
# Every hook waited on it until its own timeout - SessionStart `cancelled`, PreToolUse "didn't answer
# in time", a Write held 90 s by pycheck - so the first confirm reading's with-arm measured the hooks
# only where a timeout happened to be long enough. A runtime directory is a file test, so it costs
# nothing to try first. Each PATH probe is capped at 3 s by coreutils `timeout` (checked with
# --version: a bare `timeout` can be Windows' timeout.exe, which rejects these arguments), and a probe
# that hangs ends the PATH probing - python3 and python are usually the same shim - so the notice
# below is printed inside the 10 s most hooks get. Only the current user's profile is searched:
# another user's python.exe is not this user's to run. Stdin (the hook payload) passes through
# untouched. Fails OPEN with a notice when nothing works, like every hook in this library.
set -u

script="$1"
shift

# No external tool is trusted by name: System32 carries its own timeout.exe and sort.exe, and a PATH
# that puts it before /usr/bin hands those over. coreutils `timeout` is taken from PATH only if it
# answers --version, else from /usr/bin; the version order below is done in bash.
timeout_cmd=""
for t in timeout /usr/bin/timeout; do
    if "$t" --version </dev/null >/dev/null 2>&1; then
        timeout_cmd="$t"
        break
    fi
done

works() {
    if [ -n "$timeout_cmd" ]; then
        "$timeout_cmd" 3 "$1" -c "import sys" </dev/null >/dev/null 2>&1
    else
        "$1" -c "import sys" </dev/null >/dev/null 2>&1
    fi
}

# minor <path>: the minor version in .../pythoncore-3.<minor>[...]/python.exe, 0 when unreadable.
minor() {
    local rest="${1##*/pythoncore-3.}"
    rest="${rest%%[!0-9]*}"
    echo "${rest:-0}"
}

if [ -n "${LOST_MARY_PYTHON:-}" ] && works "$LOST_MARY_PYTHON"; then
    exec "$LOST_MARY_PYTHON" "$script" "$@"
fi

roots=()
if [ -n "${LOCALAPPDATA:-}" ] && command -v cygpath >/dev/null 2>&1; then
    roots+=("$(cygpath -u "$LOCALAPPDATA" 2>/dev/null)")
fi
if [ -n "${USERNAME:-}" ]; then
    # The real profile, when the sandbox redirects LOCALAPPDATA. A guess: it assumes the profile is
    # C:\Users\<name>, which a moved or renamed profile breaks - then the PATH probes below decide.
    roots+=("/c/Users/$USERNAME/AppData/Local")
fi
for root in ${roots[@]+"${roots[@]}"}; do
    # A glob, not `ls | sort`: no pipe, so the hook payload's stdin stays with the exec.
    candidates=()
    for found in "$root"/Python/pythoncore-3*/python.exe; do
        [ -e "$found" ] || continue
        # Insert newest minor first (3.14 before 3.9): a lexical sort would put 3.9 first.
        i=${#candidates[@]}
        candidates+=("$found")
        while [ "$i" -gt 0 ] && [ "$(minor "${candidates[$((i - 1))]}")" -lt "$(minor "$found")" ]; do
            candidates[i]="${candidates[$((i - 1))]}"
            i=$((i - 1))
        done
        candidates[i]="$found"
    done
    for candidate in ${candidates[@]+"${candidates[@]}"}; do
        if [ -x "$candidate" ] && works "$candidate"; then
            exec "$candidate" "$script" "$@"
        fi
    done
done

for candidate in python3 python; do
    works "$candidate"
    status=$?
    if [ "$status" = 0 ]; then
        exec "$candidate" "$script" "$@"
    fi
    if [ "$status" = 124 ]; then
        echo "hooks/run.sh: $candidate hung for 3 s (a Python Install Manager shim?) - not probing further" >&2
        break
    fi
done

echo "hooks/run.sh: no working python for $script - allowing" >&2
exit 0
