# Stage one prose condition of the plugin for the no-prose ablation
# (ablation/no-prose/registration.yaml).
#
#   full     ablation/no-prose/full/ - the prose at d7ed933, frozen when the
#            pruned text landed, so condition A stays reproducible
#   pruned   ablation/no-prose/pruned/ (INVENTORY.md applied)
#   minimal  ablation/no-prose/minimal/ (frontmatter kept, one-line bodies)
#
# Each overlay is laid over the repository's staged copy; all three carry every
# prose file, so what the repository's live prose says does not leak in.
#
# The conditions differ only in prose: the same evals/stage.ps1 copy, the same
# hooks and scripts, the same frontmatter (descriptions, tools, model). Two
# additions apply to all three alike:
#
# * global-CLAUDE.md is printed by a SessionStart hook. The eval child runs with
#   CLAUDE_CODE_DISABLE_CLAUDE_MDS=1 and the staged plugin carries no
#   global-CLAUDE.md, so without this the always-on rules never reach a run and
#   pruning them could not be measured at all.
# * The staged directory is named by a neutral letter (lost-mary-ablation-A/B/C),
#   not by the condition: a Stop-hook bounce quotes the hook's command path to
#   the model, and a path saying "minimal" would unblind it.
#
# Usage: ./ablation/no-prose/stage-variant.ps1 -Variant pruned -Letter B
# Prints the staged path, then one "sha256 <hash> <file>" line per prose file.

[CmdletBinding()]
param(
    [Parameter(Mandatory)] [ValidateSet("full", "pruned", "minimal")] [string] $Variant,
    [Parameter(Mandatory)] [ValidatePattern("^[A-Z]$")] [string] $Letter
)

$ErrorActionPreference = "Stop"

$Here = $PSScriptRoot
$Repo = (Resolve-Path (Join-Path $Here "..\..")).Path
$Destination = Join-Path ([System.IO.Path]::GetTempPath()) "lost-mary-ablation-$Letter"

& (Join-Path $Repo "evals\stage.ps1") -Destination $Destination | Out-Null

Copy-Item -LiteralPath (Join-Path $Repo "global-CLAUDE.md") -Destination (Join-Path $Destination "global-CLAUDE.md")

$overlay = Join-Path $Here $Variant
Get-ChildItem -LiteralPath $overlay -Recurse -File | ForEach-Object {
    $rel = $_.FullName.Substring($overlay.Length + 1)
    $target = Join-Path $Destination $rel
    # An overlay only replaces prose the plugin ships; a new path is a typo.
    if (-not (Test-Path -LiteralPath $target)) { throw "overlay file has no staged counterpart: $rel" }
    Copy-Item -LiteralPath $_.FullName -Destination $target -Force
}
# The other direction: a prose file the plugin gained later would reach every
# condition as live prose; refuse to stage until the overlays carry it.
$staged = @("global-CLAUDE.md") + (Get-ChildItem -LiteralPath (Join-Path $Destination "agents") -Filter *.md -File | ForEach-Object { "agents\$($_.Name)" }) +
    (Get-ChildItem -LiteralPath (Join-Path $Destination "skills") -Directory | ForEach-Object { "skills\$($_.Name)\SKILL.md" })
foreach ($rel in $staged) {
    if (-not (Test-Path -LiteralPath (Join-Path $overlay $rel))) { throw "overlay $Variant has no copy of staged prose file: $rel" }
}

# SessionStart: print this condition's global-CLAUDE.md (plain stdout is added
# to the session's context). Python rewrites the JSON: Windows PowerShell's
# ConvertTo-Json escapes and reflows what it does not need to.
$hooks = Join-Path $Destination "hooks\hooks.json"
$patch = @'
import json, sys
path = sys.argv[1]
data = json.load(open(path, encoding="utf-8"))
data["hooks"]["SessionStart"].append({
    "matcher": "startup",
    "hooks": [{"type": "command", "command": 'cat "${CLAUDE_PLUGIN_ROOT}/global-CLAUDE.md"', "timeout": 5}],
})
with open(path, "w", encoding="utf-8", newline="\n") as f:
    json.dump(data, f, indent=2)
    f.write("\n")
'@
$patch | python - $hooks
if ($LASTEXITCODE -ne 0) { throw "could not patch $hooks" }

Write-Output $Destination
$prose = @("global-CLAUDE.md") + (Get-ChildItem -LiteralPath (Join-Path $Destination "agents") -File | ForEach-Object { "agents\$($_.Name)" }) +
    (Get-ChildItem -LiteralPath (Join-Path $Destination "skills") -Directory | ForEach-Object { "skills\$($_.Name)\SKILL.md" })
foreach ($rel in $prose) {
    $hash = (Get-FileHash -Algorithm SHA256 -LiteralPath (Join-Path $Destination $rel)).Hash.Substring(0, 12)
    Write-Output "sha256 $hash $rel"
}
