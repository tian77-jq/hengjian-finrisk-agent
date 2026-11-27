# 受限 AI 语义建议契约（任务 C / EVAL-036）

本契约只描述**新增的一层**：Jev 对「这句话能否由这些资料支持」给出受限语义
建议。它不改变 `docs/ExplanationReviewContract.md` 里的人审接受门禁，也不
修改模型输出 schema、数字识别规则或发布资格。

## 1. 职责边界

| 层 | 由谁决定 | 记录位置 |
| --- | --- | --- |
| 结构 / 数值 / 身份 / 绑定 / 定位 | 代码 | 草稿 `checks`、本模块的 `code_checks` |
| 「这句话能否由这些资料支持」 | 模型受限建议（Jev） | 独立建议文件 |
| 逐断言是否采信、是否接受草稿 | 真人 | `checks.semantic_support` / `checks.human_decision` |

代码只核对：工作区与任务归属、ASR 集合完整且唯一、来源成员资格、对象/期间/
单位绑定来自服务端 `reference_measures`、每条资料有可回读文本与定位、结构
合法、请求包有限长度、请求身份（request_id / payload_hash / prompt_version /
schema_version / task_id / questions 集合）、草稿版本与状态。代码**不**把结构
通过写成语义支持通过。

## 2. 独立 purpose 与服务端身份

`routing.Purpose.ASSERTION_REVIEW` 独立枚举；`decide_route()` 对该用途固定
`role=JEV`、一次 state 打包多个 choice 问题。purpose、角色、provider、
model ID、endpoint、预算账本全部由服务端 `load_role_config()` /
`resolve_dispatch_config()` / `build_adapter()` 决定。HTTP 入口只接受
`task_id`、`draft_id`、`expect_assertions`，其余字段一律 400。

请求复用既有 `ModelRequest`、`JevStateProvider`（`jev-state-v1` 线协议）、
`ModelRuntime` 与工作区持久 `BudgetLedger`，调用回执写入
`assertion-advice-calls.jsonl`。没有另写网络客户端，也没有绕开预占/对账。

## 3. 零外发边界

只有显式用户动作才调用 `request_advisory()`：CLI `explain-assertion-advice`、
POST `/api/explain/assertion-advice`、页面「请求 AI 语义建议」按钮。
普通查看（`explain-view` / GET `/api/explanation` 等）、刷新、只读
`model-check`、off 状态一律不派发。路由门禁未放行或 Jev 调用失败时只记录
固定码故障（`model_off` / `route_blocked` / `unconfigured` / `call_failed` /
`invalid_response`），**不静默改派 DeepSeek 或 HY4**，页面显示
「可继续手动核对原文」。

## 4. 独立保存与状态命名

建议保存在 `<db 文件名>.explanations/assertion-advice/<draft_id>.json`，按
`binding` + `basis_hash` 匹配本版草稿，保留历次记录；后续请求失败不抹掉此前
已取得的建议（单独放在 `previous_available`）。本模块**不写**草稿字节、
`checks.human_decision`、`checks.semantic_support` 或人工 `assertion_reviews`。

建议状态刻意与人工判定不同名：`supported_candidate` /
`unsupported_candidate` / `uncertain`；人工判定仍是 `supported` /
`unsupported` / `uncertain`。只有检索候选、没有披露原文可定位时，`supported_candidate`
按结构边界降为 `uncertain`——这是绑定约束，不是语义判断。

## 5. 页面四层

同一断言旁并列展示：① 原文（quote / selected_cells）、② 定位（页码 /
章节 / locator_hint / document_version / quote_sha256）、③ AI 建议（状态、
理由、绑定资料数）、④ 人工选择（select + 来源勾选）。AI 建议不可用时原文
与人工选择仍然可用。

## 6. 明确未验证

离线测试使用 `StubProvider`（永久 `test_double=true`），脚本化的 choice 答案
**不是**模型语义能力证据，也不是真人逐断言复核。真实 Jev 语义质量、真人
动作与正式纳入仍须另行验收；见 `Submission/06-Evaluations/` 台账。
