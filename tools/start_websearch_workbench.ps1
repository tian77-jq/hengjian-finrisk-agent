param(
    [string]$Python = "",
    [string]$Db = "",
    [int]$Port = 18765,
    [switch]$EnableWebSearch
)
$ErrorActionPreference = 'Stop'
$projectDir = Split-Path -Parent $PSScriptRoot
if (-not $Python) { $Python = Join-Path $projectDir '.venv\Scripts\python.exe' }
if (-not (Test-Path -LiteralPath $Python)) { throw 'Pass -Python with an existing project Python interpreter.' }
if (-not $Db) { $Db = Join-Path $projectDir 'var\websearch\workbench.db' }
$names = @('PYTHONPATH', 'FINRISK_WEBSEARCH_ENABLED', 'FINRISK_MODEL_MODE',
           'FINRISK_ROLE_DEEPSEEK_MODE', 'FINRISK_ROLE_HY4_MODE', 'FINRISK_ROLE_JEV_MODE')
$saved = @{}
foreach ($name in $names) { $saved[$name] = [Environment]::GetEnvironmentVariable($name, 'Process') }
Push-Location -LiteralPath $projectDir
try {
    $env:PYTHONPATH = Join-Path $projectDir 'src'
    $env:FINRISK_WEBSEARCH_ENABLED = if ($EnableWebSearch) { '1' } else { '0' }
    $env:FINRISK_MODEL_MODE = 'off'
    $env:FINRISK_ROLE_DEEPSEEK_MODE = 'off'
    $env:FINRISK_ROLE_HY4_MODE = 'off'
    $env:FINRISK_ROLE_JEV_MODE = 'off'
    Write-Host "Web Search page: http://127.0.0.1:$Port/web-search"
    Write-Host 'Search is explicit; no automatic model generation. Ctrl+C to stop.'
    & $Python -m finrisk.cli serve --db $Db --mode normal --port $Port
    if ($LASTEXITCODE -ne 0) { throw "Workbench exited: $LASTEXITCODE" }
} finally {
    foreach ($name in $names) { [Environment]::SetEnvironmentVariable($name, $saved[$name], 'Process') }
    Pop-Location
}
