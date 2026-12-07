param([string]$Pattern = 'test*.py')
$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path $PSScriptRoot -Parent
$workspaceRoot = Split-Path $repoRoot -Parent
$taskTemp = Join-Path $workspaceRoot '.agent_tmp'
$taskCache = Join-Path $workspaceRoot '.agent_cache'
New-Item -ItemType Directory -Force -Path $taskTemp,$taskCache | Out-Null
$env:TEMP = $taskTemp
$env:TMP = $taskTemp
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:NEGO_WORKSPACE = $workspaceRoot
$env:NEGO_ENABLE_LIVE_TESTS = '0'
Set-Location -LiteralPath $repoRoot
python -B tools/run_tests.py $Pattern
exit $LASTEXITCODE
