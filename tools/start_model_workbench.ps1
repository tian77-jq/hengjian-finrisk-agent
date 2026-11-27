#Requires -Version 5.1
<# Non-secret local launcher. Keys remain in current-user Credential Manager.
No calls occur just from startup; model calls require a product action.
#>
param(
    [string]$Db = 'var/model-workbench.db',
    [ValidateRange(1024,65535)][int]$Port = 8768,
    [switch]$CheckOnly,
    [switch]$DisableWebSearch,
    [string]$JevProxy = ''
)
$ErrorActionPreference = 'Stop'
$projectDir = Split-Path -Parent $PSScriptRoot
. (Join-Path $projectDir 'docs/model-connection.example.ps1')
# Search is ready with the workbench; no requests occur until an explicit action.
$env:FINRISK_WEBSEARCH_ENABLED = if ($DisableWebSearch) { '0' } else { '1' }
# Proxy resolution order: explicit -JevProxy param > saved User setting.
# A *stale* Process-level value inherited from an old shell must NOT silently win
# (that dead VPS override is what made Jev intermittently time out); we overwrite it
# with the explicit/User value so a relaunch always uses the working proxy.
$jevProxyName = 'FINRISK_ROLE_JEV_PROXY'
$resolvedJevProxy = if ($JevProxy) { $JevProxy } else { [Environment]::GetEnvironmentVariable($jevProxyName, 'User') }
if ($resolvedJevProxy) {
    [Environment]::SetEnvironmentVariable($jevProxyName, $resolvedJevProxy, 'Process')
}
$env:FINRISK_ROUTE_STRATEGY = 'task_quality'
$env:FINRISK_ROUTE_ALLOW_REAL = 'true'
$env:FINRISK_ROUTE_HY4_ENABLED = 'true'
$env:FINRISK_ROUTE_HY4_MAX_CALLS = '0'
$env:FINRISK_ROUTE_JEV_MAX_CALLS = '0'
# 0 = 不限次数（用户 2026-11-18 要求“每日调用模型次数不限”）。
# 只放开次数；金额仍按 observe 记录费用，协议/凭据/工作区金额门禁照旧。
$env:FINRISK_ROUTE_DEEPSEEK_MAX_CALLS = '0'
$env:FINRISK_ROUTE_WORKSPACE_MAX_CALLS = '0'
# 每轮用户消息最多执行 3 次工具（模型调用本身不限次）。
$env:FINRISK_CHAT_TOOL_CALLS = '3'
foreach ($role in @('JEV','DEEPSEEK','HY4')) {
    Set-Item -LiteralPath ('Env:FINRISK_ROLE_' + $role + '_MODE') -Value 'real'
    Set-Item -LiteralPath ('Env:FINRISK_ROLE_' + $role + '_CONTRACT_VERIFIED') -Value 'true'
    Set-Item -LiteralPath ('Env:FINRISK_ROLE_' + $role + '_MAX_CALLS_TOTAL') -Value '0'
    # 单任务：0 = 不限，避免同一会话几轮后就被“已达调用上限”打断。
    Set-Item -LiteralPath ('Env:FINRISK_ROLE_' + $role + '_MAX_CALLS_PER_TASK') -Value '0'
    Set-Item -LiteralPath ('Env:FINRISK_ROLE_' + $role + '_TIMEOUT') -Value '90'
}
# 2026-11-07 本项目当前配置下两次真实样本：json_schema 与 enabled 同时使用时
# 输出预算全部计入 reasoning_tokens（6,000/6,000、16,000/16,000），正文为空、
# 单次约 3 分钟；样本中放大 max_tokens 未解决。这只说明本项目该组合在该时点的
# 实测失败，不代表厂商协议永远不支持或该组合必然失败。当前策略：产品适配器
# 发送前拒绝 enabled，此处显式关闭思考并保留有界输出上限；有协议证据再演进。
$env:FINRISK_ROLE_HY4_MAX_OUTPUT_TOKENS = '8192'
$env:FINRISK_ROLE_HY4_TIMEOUT = '180'
$env:FINRISK_ROLE_HY4_THINKING_MODE = 'disabled'
$env:FINRISK_ROLE_DEEPSEEK_MAX_OUTPUT_TOKENS = '4096'
# The existing daily button still consumes legacy FINRISK_MODEL_* configuration.
foreach ($field in @('MODE','PROVIDER','ENDPOINT','MODEL_ID','CREDENTIAL_ENV','CREDENTIAL_SOURCE',
    'CONTRACT_VERIFIED','REQUEST_MAPPING','RESPONSE_MAPPING','AUTH_HEADER','AUTH_SCHEME',
    'COST_POLICY','COST_BUDGET','MAX_CALLS_TOTAL','MAX_CALLS_PER_TASK','MAX_OUTPUT_TOKENS',
    'TIMEOUT','CURRENCY','THINKING_MODE')) {
    $setting = [Environment]::GetEnvironmentVariable('FINRISK_ROLE_DEEPSEEK_' + $field, 'Process')
    Set-Item -LiteralPath ('Env:FINRISK_MODEL_' + $field) -Value $setting
}
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONPATH = Join-Path $projectDir 'src'
$pythonExe = Join-Path $projectDir '.venv/Scripts/python.exe'
$samplePdf = Join-Path $projectDir 'var/sources/files/44/442abf9f2b92f22a66b645ee40661b6f356dfe5ec82ff227f7f4177ae29c0d1f.pdf'
Push-Location $projectDir
try {
    if ($CheckOnly) {
        foreach ($role in @('jev','deepseek','hy4')) {
            & $pythonExe -m finrisk.cli model-check --db $Db --role $role --json
            if ($LASTEXITCODE -ne 0) { throw "model-check failed: $role" }
        }
    } else {
        & $pythonExe -m finrisk.cli serve --db $Db --mode normal --port $Port --sample $samplePdf --label '公开开发季报'
    }
    exit $LASTEXITCODE
} finally { Pop-Location }
