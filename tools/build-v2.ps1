param([switch]$PrepareModules, [switch]$BackendOnly, [switch]$WithAcceptance, [string]$Tag, [string]$Workspace)
$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path $PSScriptRoot -Parent
$workspaceRoot = if ($Workspace) { (Resolve-Path -LiteralPath $Workspace).Path } elseif ($env:NEGO_WORKSPACE) { (Resolve-Path -LiteralPath $env:NEGO_WORKSPACE).Path } else { $repoRoot }
$taskTemp = Join-Path $workspaceRoot '.agent_tmp'
$taskCache = Join-Path $workspaceRoot '.agent_cache'
$env:TEMP = $taskTemp
$env:TMP = $taskTemp
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:NEGO_WORKSPACE = $workspaceRoot
$env:NEGO_ENABLE_LIVE_TESTS = '0'
$arguments = @('-X', 'utf8', '-B', (Join-Path $repoRoot 'build_v2.py'), '--workspace', $workspaceRoot)
if ($PrepareModules) { $arguments += '--prepare-modules' }
if ($BackendOnly) { $arguments += '--backend-only' }
if ($WithAcceptance) { $arguments += '--with-acceptance' }
if ($Tag) { $arguments += @('--tag', $Tag) }
Set-Location -LiteralPath $repoRoot
& python @arguments
exit $LASTEXITCODE
