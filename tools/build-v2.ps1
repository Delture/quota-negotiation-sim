param([switch]$PrepareToolchain, [switch]$BackendOnly, [switch]$WithAcceptance, [string]$Tag)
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
$arguments = @('-B', (Join-Path $repoRoot 'build_v2.py'))
if ($PrepareToolchain) { $arguments += '--prepare-toolchain' }
if ($BackendOnly) { $arguments += '--backend-only' }
if ($WithAcceptance) { $arguments += '--with-acceptance' }
if ($Tag) { $arguments += @('--tag', $Tag) }
Set-Location -LiteralPath $repoRoot
& python @arguments
exit $LASTEXITCODE
