#Requires -Version 5.1
param(
    [ValidateSet('Install','Remove','Status')][string]$Action = 'Status',
    [string]$Db = 'var/model-workbench.db',
    [ValidateRange(1024,65535)][int]$Port = 8768,
    [string]$JevProxy = 'http://127.0.0.1:7890',
    [string]$ProxyExecutable = ''
)
$ErrorActionPreference = 'Stop'
$projectDir = Split-Path -Parent $PSScriptRoot
$stateDir = Join-Path $projectDir 'var\autostart'
$settingsPath = Join-Path $stateDir 'settings.json'
$startupFolder = [Environment]::GetFolderPath('Startup')
$shortcutPath = Join-Path $startupFolder 'Financial Agent Workbench.lnk'
if ($Action -eq 'Remove') {
    if (Test-Path -LiteralPath $shortcutPath) { Remove-Item -LiteralPath $shortcutPath }
    Write-Output 'Removed this workbench login entry. Existing processes and credentials are unchanged.'
    exit 0
}
if ($Action -eq 'Status') {
    @{ login_entry_present=(Test-Path -LiteralPath $shortcutPath);
       settings_present=(Test-Path -LiteralPath $settingsPath);
       startup_scope='current_user_login'; automatic_model_calls=0 } | ConvertTo-Json
    exit 0
}
$uri = [Uri]$JevProxy
if ($uri.Scheme -ne 'http' -or -not $uri.IsLoopback -or $uri.UserInfo) {
    throw 'Use the already configured loopback HTTP proxy; do not place secrets in its URL.'
}
if (-not $ProxyExecutable) {
    $existingProxy = @(Get-Process -Name FlClash -ErrorAction SilentlyContinue)
    if ($existingProxy.Count -eq 1) { $ProxyExecutable = $existingProxy[0].Path }
    elseif (Test-Path -LiteralPath $settingsPath) {
        $ProxyExecutable = [string](Get-Content -LiteralPath $settingsPath -Raw -Encoding UTF8 | ConvertFrom-Json).proxy_executable
    }
    if (-not $ProxyExecutable) { throw 'Open the installed FlClash once, or pass its existing path with -ProxyExecutable.' }
}
if ($ProxyExecutable -and -not (Test-Path -LiteralPath $ProxyExecutable -PathType Leaf)) {
    throw 'The existing proxy executable was not found.'
}
if (-not [IO.Path]::IsPathRooted($Db)) { $Db = Join-Path $projectDir $Db }
$Db = [IO.Path]::GetFullPath($Db)
New-Item -ItemType Directory -Path $stateDir -Force | Out-Null
$settingsBackup = $null
if (Test-Path -LiteralPath $settingsPath) {
    $settingsBackup = $settingsPath + '.' + [DateTime]::UtcNow.Ticks + '.bak'
    Copy-Item -LiteralPath $settingsPath -Destination $settingsBackup
}
$previous = [Environment]::GetEnvironmentVariable('FINRISK_ROLE_JEV_PROXY','User')
$proxyBackup = Join-Path $stateDir 'previous-jev-proxy.dpapi'
if ($previous -and -not (Test-Path -LiteralPath $proxyBackup)) {
    Add-Type -AssemblyName System.Security
    $encrypted = [Security.Cryptography.ProtectedData]::Protect(
        [Text.Encoding]::UTF8.GetBytes($previous), $null,
        [Security.Cryptography.DataProtectionScope]::CurrentUser)
    [Convert]::ToBase64String($encrypted) | Set-Content -LiteralPath $proxyBackup -Encoding ASCII
}
$shell = New-Object -ComObject WScript.Shell
if ((Test-Path -LiteralPath $shortcutPath) -and
        -not (Test-Path -LiteralPath (Join-Path $stateDir 'previous-startup-entry.lnk'))) {
    Copy-Item -LiteralPath $shortcutPath -Destination (Join-Path $stateDir 'previous-startup-entry.lnk')
}
$shortcut = $shell.CreateShortcut($shortcutPath)
$shortcut.TargetPath = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$helper = Join-Path $PSScriptRoot 'start_workbench_autostart.ps1'
$shortcut.Arguments = '-NoLogo -NoProfile -NonInteractive -WindowStyle Hidden -File "' + $helper + '"'
$shortcut.WorkingDirectory = $projectDir
$shortcut.WindowStyle = 7
$shortcut.Description = 'Financial Agent: current-user login startup; keys stay in Credential Manager; no automatic API calls.'
try {
    [Environment]::SetEnvironmentVariable('FINRISK_ROLE_JEV_PROXY',$JevProxy,'User')
    @{ version=1; database=$Db; port=$Port; jev_proxy=$JevProxy;
       proxy_executable=$ProxyExecutable } | ConvertTo-Json | Set-Content -LiteralPath $settingsPath -Encoding UTF8
    $shortcut.Save()
} catch {
    [Environment]::SetEnvironmentVariable('FINRISK_ROLE_JEV_PROXY',$previous,'User')
    if ($settingsBackup) { Copy-Item -LiteralPath $settingsBackup -Destination $settingsPath -Force }
    elseif (Test-Path -LiteralPath $settingsPath) { Remove-Item -LiteralPath $settingsPath }
    throw
}
Write-Output 'Installed current-user login startup. No model calls were made. Use -Action Status or -Action Remove to manage this entry.'
