#!/usr/bin/env bash
# Run the no-prose ablation (ablation/no-prose/registration.yaml) one case at a
# time, one condition at a time, under a hard total budget.
#
#   ablation/no-prose/run.sh <results-dir> [budget-usd] [runs] [case ...]
#   ablation/no-prose/run.sh <results-dir> 40 1 --pilot     # the registered pilot
#
# Before every `claude plugin eval` call the spend so far is summed from the
# result JSONs in <results-dir>; the call gets what is left minus $1 as
# --max-cost-usd, and is not launched when its estimate exceeds that. The
# harness checks its ceiling before each run, so overrun is one run in flight.
# What the sum cannot see: a call killed before it writes --json, and the judge
# model's spend (top-level costUsd is the runs' costUsd only; judgeCostUsd was
# about 0.5% of it on 2026-12-10). Keep the margin for those.
#
# Conditions: A full (with + the harness's own without-arm), B pruned and
# C minimal (with only, --ablation none). Git Bash goes first on PATH: the
# harness runs a scaffold as a bare `bash`, which is otherwise the WSL stub.
set -u

results=${1:?results dir}
budget=${2:-40}
runs=${3:-3}
shift $(( $# < 3 ? $# : 3 ))

here=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$results"
export PATH="/c/Program Files/Git/bin:$PATH"

log() { printf '%s %s\n' "$(date -Iseconds)" "$*" | tee -a "$results/run.log"; }

pilot=0
if [ "${1:-}" = "--pilot" ]; then pilot=1; shift; fi
if [ $# -gt 0 ]; then cases=("$@"); else
  cases=(pycheck-pasted-latent-bug no-punt-negative no-menu keep-going no-hand-back evidence-in-report spawn-contract)
fi

# Per-run cost estimates in USD, from the 2026-12-07/10 confirm readings plus a
# margin for the injected rules.
estimate() {
  case $1 in
    pycheck-pasted-latent-bug) echo 0.15 ;; no-punt-negative) echo 0.08 ;;
    no-menu) echo 0.40 ;; keep-going) echo 0.09 ;; no-hand-back) echo 0.10 ;;
    evidence-in-report) echo 0.20 ;; spawn-contract) echo 0.50 ;; *) echo 0.50 ;;
  esac
}

flags() {
  case $1 in
    pycheck-pasted-latent-bug) echo "--allow-tools Write Edit" ;;
    evidence-in-report) echo "--allow-tools Write" ;;
    spawn-contract) echo "--scaffold --allow-tools Edit Write" ;;
    *) echo "" ;;
  esac
}

spent() {
  python - "$results" <<'EOF'
import json, sys
from pathlib import Path
total = 0.0
for p in Path(sys.argv[1]).glob("*.json"):
    try:
        total += float(json.loads(p.read_text(encoding="utf-8-sig")).get("costUsd") or 0)
    except (ValueError, OSError):
        pass
print(f"{total:.4f}")
EOF
}

declare -A variant=([A]=full [B]=pruned [C]=minimal)
declare -A staged
for letter in A B C; do
  out=$(powershell -NoProfile -ExecutionPolicy Bypass -File "$here/stage-variant.ps1" -Variant "${variant[$letter]}" -Letter "$letter" | tr -d '\r')
  staged[$letter]=$(printf '%s\n' "$out" | head -1)
  printf '%s\n' "$out" | sed "s/^/staged $letter ${variant[$letter]}: /" >> "$results/run.log"
done
log "head $(git -C "$here" rev-parse --short HEAD) budget $budget runs $runs pilot $pilot"

conditions=(A B C)
[ $pilot = 1 ] && conditions=(C)

for c in "${cases[@]}"; do
  for letter in "${conditions[@]}"; do
    arms=1; ablation=none
    if [ "$letter" = A ] && [ $pilot = 0 ]; then arms=2; ablation=with-without; fi
    name="$c.$letter"
    [ $pilot = 1 ] && name="pilot.$c.$letter"
    if [ -e "$results/$name.json" ]; then log "skip $name (done)"; continue; fi
    used=$(spent)
    left=$(python -c "import sys; print(f'{float(sys.argv[1]) - float(sys.argv[2]) - 1:.2f}')" "$budget" "$used")
    need=$(python -c "import sys; print(f'{float(sys.argv[1]) * int(sys.argv[2]) * int(sys.argv[3]):.2f}')" "$(estimate "$c")" "$runs" "$arms")
    if python -c "import sys; sys.exit(0 if float(sys.argv[1]) >= float(sys.argv[2]) else 1)" "$left" "$need"; then :; else
      log "STOP before $name: spent \$$used, \$$left usable, estimate \$$need - over the budget"
      exit 3
    fi
    log "start $name (${variant[$letter]}, $ablation, runs $runs, spent \$$used, ceiling \$$left)"
    # shellcheck disable=SC2046
    claude plugin eval "${staged[$letter]}" --case "$c" --runs "$runs" --ablation "$ablation" \
      --keep-temp --no-publish --trust-plugin --max-cost-usd "$left" \
      --json "$results/$name.json" --output-dir "$results/$name" $(flags "$c") \
      > "$results/$name.log" 2>&1
    status=$?
    log "exit $status $name, spent now \$$(spent)"
    if [ $status -eq 2 ]; then log "STOP: cost ceiling hit in $name"; exit 2; fi
  done
done
log "done, spent \$$(spent)"
