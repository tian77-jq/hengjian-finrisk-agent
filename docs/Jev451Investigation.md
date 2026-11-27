# Jev HTTP451：只读调查记录（2026-11-08）

## 已知事实

上一轮J1真实产品入口使用typesafe/jev、jev-1.14.0、https://api.typesafe.ai/v1/systemone，凭据存在，发送时携带当前对象注册表，返回可信HTTP451。该次进程清除继承代理并使用NO_PROXY=*，未改变系统代理。未知：响应由哪一层拒绝、拒绝的具体策略、是否账号/区域/网络或其他条件。不能单凭451宣布Key错误、余额不足、地区封锁或永久不可用。

## 本轮核查

- 官方公开API：https://api.typesafe.ai/docs，仍列POST /v1/systemone、Bearer、state/questions。实现的端点/鉴权/请求形状与公开协议一致，不据此证明账号/本机可用。
- 官方状态：https://status.typesafe.ai/，本次公开抓取概览显示服务在线，附区域及历史过载记录。公共总览不能解释特定请求的451，更不能覆盖该请求的真实失败。
- 官方支持：https://help.typesafe.ai/articles/8737694518-who-should-i-reach-out-to-with-support-requests ，API错误由支持渠道处理；不要发送Key或敏感请求全文。本轮没有联系或发送任何信息给支持方。
- 原适配器保留了HTTP状态，历史回执没有足以定位451的响应原因/厂商请求ID；无法从缺失信息恢复根因。本轮合成HTTP451回归确认仍归provider/upstream_error，不归semantic，也不派发生成或写业务表。

## 结论及后续条件

当前结论为“具体原因未核定”。没有新模型探针，没有切换端点/区域、网络或账户来绕过拒绝，没有调低阈值或关键词兜底。下一次经授权的诊断应获取供应商可追踪的安全请求信息或供应商原因确认，并在一个独立有界run中复验；本轮不把未复测写成恢复。
