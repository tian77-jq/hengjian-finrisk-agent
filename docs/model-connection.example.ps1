# 非敏感配置示例：由用户在本机PowerShell加载；不含Key、不授权调用。
# 此文件默认off + 禁止真实调用；费用observe不要求金额，实际启用前核对通道。
# 密钥由 tools/configure_credentials.ps1 无回显保存到当前Windows用户凭据管理器。
# --from-vault 只让后端读固定目标，不把Key导出到环境；临时输入方式仍保留。

$env:FINRISK_ROUTE_ALLOW_REAL = 'false'
$env:FINRISK_ROUTE_LIVE_EVAL = 'false'
$env:FINRISK_ROUTE_STRATEGY = 'economy'
$env:FINRISK_ROUTE_HY4_ENABLED = 'false'
$env:FINRISK_ROUTE_HY4_MAX_CALLS = '3'

# 独立的workspace限制；0表示没有额外workspace上限，角色调用数仍为有限值。
# observe不要求金额，cap才要求正金额上限；两者都不代替显式真实调用授权。
$env:FINRISK_ROUTE_WORKSPACE_MAX_CALLS = '0'
$env:FINRISK_ROUTE_WORKSPACE_COST_BUDGET_CNY = '0'
$env:FINRISK_ROUTE_WORKSPACE_COST_BUDGET_USD = '0'

$common = @{
    MODE = 'off'; CONTRACT_VERIFIED = 'false'; COST_BUDGET = '0'; COST_POLICY = 'observe'
    CREDENTIAL_SOURCE = 'windows'; AUTH_HEADER = 'Authorization'; AUTH_SCHEME = 'Bearer'
    MAX_CALLS_TOTAL = '20'; MAX_CALLS_PER_TASK = '5'; MAX_OUTPUT_TOKENS = '256'
    TIMEOUT = '25'
    UNKNOWN_COST_RESERVE = '0'
}
foreach ($role in @('JEV', 'DEEPSEEK', 'HY4')) {
    foreach ($item in $common.GetEnumerator()) {
        Set-Item -LiteralPath ('Env:FINRISK_ROLE_' + $role + '_' + $item.Key) -Value $item.Value
    }
}

$env:FINRISK_ROLE_JEV_PROVIDER = 'typesafe/jev'
$env:FINRISK_ROLE_JEV_ENDPOINT = 'https://api.typesafe.ai/v1/systemone'
$env:FINRISK_ROLE_JEV_MODEL_ID = 'jev-1.14.0'
$env:FINRISK_ROLE_JEV_CREDENTIAL_ENV = 'TYPESAFE_API_KEY'
$env:FINRISK_ROLE_JEV_REQUEST_MAPPING = 'jev-state-v1'
$env:FINRISK_ROLE_JEV_RESPONSE_MAPPING = 'jev-state-v1'
$env:FINRISK_ROLE_JEV_CURRENCY = 'USD'

# 用户本次选择DeepSeek官方Key，固定读FinancialAgent/DeepSeek。
$env:FINRISK_ROLE_DEEPSEEK_PROVIDER = 'deepseek/direct'
$env:FINRISK_ROLE_DEEPSEEK_ENDPOINT = 'https://api.deepseek.com/chat/completions'
$env:FINRISK_ROLE_DEEPSEEK_MODEL_ID = 'deepseek-flash'
$env:FINRISK_ROLE_DEEPSEEK_CREDENTIAL_ENV = 'DEEPSEEK_API_KEY'
$env:FINRISK_ROLE_DEEPSEEK_REQUEST_MAPPING = 'deepseek-flash-json-v1'
$env:FINRISK_ROLE_DEEPSEEK_RESPONSE_MAPPING = 'deepseek-flash-json-v1'
$env:FINRISK_ROLE_DEEPSEEK_CURRENCY = 'CNY'
$env:FINRISK_ROLE_DEEPSEEK_THINKING_MODE = 'disabled'
$env:FINRISK_ROLE_DEEPSEEK_MAX_OUTPUT_TOKENS = '4096'
$env:FINRISK_ROLE_DEEPSEEK_TIMEOUT = '60'

# 如以后改用TokenHub，provider/endpoint/model/凭据目标须整体匹配，不混用Key。
# 原厂短model ID不在当前TokenHub价目表中；observe如实记费用未知，不能记成免费。
# cap策略须有已核实价目或保守预占才放行。

$env:FINRISK_ROLE_HY4_PROVIDER = 'hy4/tokenhub'
$env:FINRISK_ROLE_HY4_ENDPOINT = 'https://tokenhub.tencentmaas.com/v1/chat/completions'
$env:FINRISK_ROLE_HY4_MODEL_ID = 'hy4'
$env:FINRISK_ROLE_HY4_CREDENTIAL_ENV = 'FINRISK_TOKENHUB_API_KEY'
$env:FINRISK_ROLE_HY4_REQUEST_MAPPING = 'tokenhub-hy4-json-v1'
$env:FINRISK_ROLE_HY4_RESPONSE_MAPPING = 'tokenhub-hy4-json-v1'
$env:FINRISK_ROLE_HY4_CURRENCY = 'CNY'
# 必须 disabled：HY4 的 json_schema 结构化输出叠加思考模式时，上游会把全部
# 输出预算用于推理、返回空白 content（2026-11-07 两次真实复现）。产品适配器
# 对 enabled 发送前 fail-closed；需要推理预算须先核实厂商协议再单独启用。
# 建议 MAX_OUTPUT_TOKENS=8192、TIMEOUT=180，不要靠放大上限硬闯。
$env:FINRISK_ROLE_HY4_THINKING_MODE = 'disabled'

# 以下只展示命令，不自动运行。凭据已保存时加--from-vault；明确启用相应角色，
# 将MODE设real、协议核对标记设true；observe不要求具体金额，可选cap策略，
# 同时打开ALLOW_REAL与LIVE_EVAL。HY4另需hy4_baseline及HY4_ENABLED。
# .\.venv\Scripts\python.exe tools/run_with_key.py --from-vault --role deepseek --entry model-check --db var/live-review.db
# .\.venv\Scripts\python.exe tools/run_with_key.py --from-vault --role deepseek --entry model-probe --live --db var/live-review.db
# .\.venv\Scripts\python.exe tools/run_with_key.py --from-vault --role deepseek --entry explain-generate --task TSK-实际任务ID --db var/live-review.db
# .\.venv\Scripts\python.exe tools/run_with_key.py --from-vault --role jev --entry intent-decide --task TSK-实际任务ID --utterance '解释这项指标' --db var/live-review.db
