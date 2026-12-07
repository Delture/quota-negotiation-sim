param([string]$Pattern = 'test*.py', [string]$Workspace)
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
Set-Location -LiteralPath $repoRoot
python -X utf8 -B -S tools/run_tests.py $Pattern
exit $LASTEXITCODE
