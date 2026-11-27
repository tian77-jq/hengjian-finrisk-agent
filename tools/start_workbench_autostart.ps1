#Requires -Version 5.1
param([string]$SettingsFile = '', [string]$JevProxy = '')
$ErrorActionPreference = 'Stop'
$projectDir = Split-Path -Parent $PSScriptRoot
if (-not $SettingsFile) { $SettingsFile = Join-Path $projectDir 'var\autostart\settings.json' }
$settings = Get-Content -LiteralPath $SettingsFile -Raw -Encoding UTF8 | ConvertFrom-Json
if ($settings.version -ne 1 -or $settings.port -lt 1024 -or $settings.port -gt 65535) {
    throw 'Invalid autostart settings.'
}
$databasePath = [IO.Path]::GetFullPath([string]$settings.database)
$stateDir = Split-Path -Parent $SettingsFile
$statusPath = Join-Path $stateDir 'status.json'
$proxyText = $JevProxy
if (-not $proxyText) { $proxyText = [Environment]::GetEnvironmentVariable('FINRISK_ROLE_JEV_PROXY', 'User') }
if (-not $proxyText) { $proxyText = [string]$settings.jev_proxy }
# Always refresh the non-secret role route from the user's saved setting.
# An Explorer/terminal process may still hold an older value.
$env:FINRISK_ROLE_JEV_PROXY = $proxyText
$proxy = $null
if ($proxyText) {
    $proxy = [Uri]$proxyText
    if ($proxy.Scheme -ne 'http' -or -not $proxy.IsLoopback -or $proxy.UserInfo) {
        throw 'Autostart only manages the existing loopback HTTP proxy, without credentials.'
    }
}

function Write-State([string]$state, [bool]$proxyReady, [int]$childId = 0) {
    $value = @{ state=$state; at=[DateTimeOffset]::Now.ToString('o');
        port=[int]$settings.port; database=$databasePath; launcher_pid=$PID;
        child_pid=$childId; proxy_tcp_ready=$proxyReady;
        model_health='not_checked_at_startup'; automatic_model_calls=0 }
    $temp = $statusPath + '.' + $PID + '.tmp'
    $value | ConvertTo-Json | Set-Content -LiteralPath $temp -Encoding UTF8
    Move-Item -LiteralPath $temp -Destination $statusPath -Force
}

function Test-Port([string]$hostName, [int]$portNumber) {
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $pending = $client.BeginConnect($hostName, $portNumber, $null, $null)
        if (-not $pending.AsyncWaitHandle.WaitOne(500)) { return $false }
        $client.EndConnect($pending)
        return $true
    } catch { return $false } finally { $client.Dispose() }
}

function Get-Workbench {
    $base = 'http://127.0.0.1:' + $settings.port
    try {
        $page = Invoke-WebRequest -UseBasicParsing -Uri ($base + '/') -TimeoutSec 3
        $match = [regex]::Match($page.Content, 'name="finrisk-token" content="([^"]+)"')
        if (-not $match.Success) { return 'occupied' }
        $boot = Invoke-RestMethod -Uri ($base + '/api/bootstrap') -TimeoutSec 3 `
            -Headers @{ 'X-Finrisk-Token'=$match.Groups[1].Value }
        $found = [string]$boot.workspace.db
        if (-not [IO.Path]::IsPathRooted($found)) { $found = Join-Path $projectDir $found }
        if ([IO.Path]::GetFullPath($found) -ieq $databasePath) { return 'ready' }
        return 'occupied'
    } catch {
        if (Test-Port '127.0.0.1' ([int]$settings.port)) { return 'occupied' }
        return 'absent'
    }
}

$sha = [Security.Cryptography.SHA256]::Create()
try { $idHash = [BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($databasePath.ToLowerInvariant() + ':' + $settings.port))).Replace('-','') }
finally { $sha.Dispose() }
$entryMutex = New-Object System.Threading.Mutex($false, ('Local\FinRiskWorkbench-' + $idHash))
$owned = $false
try {
    try { $owned = $entryMutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $owned = $true }
    if (-not $owned) { Write-Output 'Financial Agent startup is already running.'; exit 0 }
    $proxyReady = -not [bool]$proxy
    if ($proxy) {
        $proxyReady = Test-Port $proxy.Host $proxy.Port
        if (-not $proxyReady -and $settings.proxy_executable -and
                (Test-Path -LiteralPath $settings.proxy_executable)) {
            $proxyProcessName = [IO.Path]::GetFileNameWithoutExtension([string]$settings.proxy_executable)
            $already = @(Get-Process -Name $proxyProcessName -ErrorAction SilentlyContinue | Where-Object {
                $_.Path -and $_.Path -ieq $settings.proxy_executable
            })
            if ($already.Count -eq 0) {
                Start-Process -FilePath $settings.proxy_executable -WindowStyle Hidden | Out-Null
            }
        }
        for ($i=0; $i -lt 20 -and -not $proxyReady; $i++) {
            Start-Sleep -Milliseconds 500
            $proxyReady = Test-Port $proxy.Host $proxy.Port
        }
    }
    $existing = Get-Workbench
    if ($existing -eq 'ready') { Write-State 'reused_existing_workbench' $proxyReady; exit 0 }
    if ($existing -eq 'occupied') { Write-State 'port_in_use_not_replaced' $proxyReady; exit 2 }
    $powershell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $launcher = Join-Path $PSScriptRoot 'start_model_workbench.ps1'
    $launchArguments = @('-NoLogo','-NoProfile','-NonInteractive','-WindowStyle','Hidden',
              '-File',('"' + $launcher + '"'),'-Db',('"' + $databasePath + '"'),
              '-Port',[string]$settings.port)
    $stamp = [DateTime]::Now.ToString('yyyyMMdd-HHmmss') + '-' + $PID
    $child = Start-Process -FilePath $powershell -ArgumentList $launchArguments -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput (Join-Path $stateDir ($stamp + '-out.log')) `
        -RedirectStandardError (Join-Path $stateDir ($stamp + '-error.log'))
    for ($i=0; $i -lt 30; $i++) {
        if ($child.HasExited) { Write-State 'launcher_failed' $proxyReady $child.Id; exit 3 }
        if ((Get-Workbench) -eq 'ready') {
            Write-State 'running' $proxyReady $child.Id
            # Keep the single-instance lease for the lifetime of this launch.
            $child.WaitForExit()
            Write-State 'stopped' $proxyReady $child.Id
            exit $child.ExitCode
        }
        Start-Sleep -Milliseconds 500
    }
    Write-State 'startup_not_confirmed' $proxyReady $child.Id
    # Do not spawn a duplicate or kill an unconfirmed existing process.
    $child.WaitForExit()
    exit $child.ExitCode
} finally {
    if ($owned) { $entryMutex.ReleaseMutex() }
    $entryMutex.Dispose()
}
