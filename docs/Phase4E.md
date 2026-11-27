# Phase 4E · 协议保真、意图真实入口与预算可靠性收口（2026-11-07）

## 0. 范围与来源

用户 2026-11-07 下达 Phase 4E 任务书：Phase 4D 的适配器、派发与预算是
「按当时理解编码」，本轮按**官方文档第一手核实**的线协议重写 Jev 线路、
把意图判断从「有实现、无调用方」变成「CLI/HTTP 产品入口真正接线」、
并把预算账本从「区域锁 + O_TRUNC 直写」升级为「sqlite3 单事务」。
本轮仍全部离线完成：**真实 provider 调用 0 次、费用 0、
`model_runtime_mode=off`**（`FINRISK_ROLE_*` 全部保持模板默认 off）。

对应《Agent开发经》教训：「静态发现不等于已实测」「修复必须先复现首错」。
本轮反例探针 `tools/phase4e_gap_probe.py` 用如实标注的 LEGACY-REPLICA
（逐行复刻 4D 交付代码——工程无 git，4D 源码已被本轮覆盖，无法直接取回）
在修复前复现 5/5，修复后用当前真实代码判据 0/5
（`var/phase4e/gap-probe-before.json` / `gap-probe-after.json`）。

## 1. 官方依据（本轮 WebFetch 第一手抓取，2026-11-07）

- **Jev Quickstart / Choice 原语页**（docs.typesafe.ai）：请求
  `{"model","state","questions"}`，questions 是 **question_id → 类型化问题
  对象的 map**（choice: `type/instructions/criteria`，criteria 为选项名→
  描述 map ≤255 项；noul: `type/instructions`）；响应
  `{"model","answers","usage":{"input_tokens","output_tokens"}}`，answers
  按 question_id 返回；Choice 答案 = `choice` + 覆盖每个选项、和为 1 的
  `probabilities` + `confidence`（**分布集中度**）；Noul = 0–1 数值
  `noul`、无 confidence；Score = `score` + `legend` + 序号键概率。
- **TokenHub 价目页**（cloud.tencent.com/document/product/1823/130055）：
  **Hy4 目录价 = 输入 6 / 输出 18 元每百万 tokens**（4D 写 12/18 为错误），
  五折至 2026-12-31；deepseek/deepseek-flash 空闲 1/4、高峰 2/8。

## 2. 修复前反例（before 5/5 → after 0/5）

| # | 缺口 | 修复前行为（LEGACY-REPLICA 复现） |
|---|---|---|
| 1 | questions 发成 list | 官方要求 question_id map；4D 序列化为字符串列表 |
| 2 | answers 按位置兜底解析 | 只接受列表、读 `value` 字段、字符串 Noul 当可用值 |
| 3 | 空白账本当 0 | O_TRUNC 直写 + 空文件当新账本，历史余额可静默归零 |
| 4 | 角色上限互相占用 | by_role 只是展示，DeepSeek 消耗占用 HY4 独立额度 |
| 5 | millisecond rid 可撞 + settle 无幂等 | 重放对账重复计费 |

## 3. Jev 线协议重写（`providers.py` + `modeladapter.py`）

- `ModelRequest.jev_questions` 改为 `Mapping[str, Mapping[str, object]]`；
  发送前 `validate_jev_questions()` 校验类型/instructions/criteria。
- `JevStateProvider`：questions 按 map 原样编码；`_parse_answers` 按
  **question_id 与声明类型关联，不按位置猜**；`_parse_choice` 要求
  `choice` 在 criteria 内、概率覆盖每个选项且和为 1（显式容差
  `PROB_SUM_TOLERANCE=0.005`）、`selected_probability` 另存、provider
  `confidence` 只记录不当正确率；`_parse_noul` 只接受 0–1 有限数值
  （字符串/bool/NaN/越界 → unresolved，不虚构 confidence）；`_parse_score`
  按 legend+序号键解码。个别问题 unresolved 保留在归一化结果里，必需问题
  unresolved → 决策 unknown，不默认补可靠判断。
- 响应传输加固：`model` 缺失 → invalid_format（无法确认身份不判成功）；
  大小上限 `MAX_RESPONSE_BYTES=4MB`（读 MAX+1 判超）；HTTP 402 →
  upstream_error +「账号未开通或额度不足」；DeepSeek `finish_reason≠stop`
  一律 invalid_format。
- 价目：hy4 目录价改 **6/18 元/百万**（保守按目录价，五折单列 note）；
  `_usage_tokens` 兼容 prompt/completion 与 input/output tokens，
  拒绝 bool/NaN/负值。

## 4. 意图真实入口（`intent.py` + `routing.py` + `actions.py` + CLI/HTTP）

- **问题构造** `build_jev_questions(allowed)`：q_intent 是 Choice（选项由
  allowed 能力经 KIND_CAPABILITY 反查的合法 IntentKind + mixed + unknown，
  **risk_review 等任务类型不在 criteria**）；q_applicable /
  q_needs_clarification 是 Noul。mixed 选择 → `decision.mixed`。
- **Decider 重写**：state 发送 `ctx.minimize()` 白名单快照（原话与脱敏
  映射不出服务端；数字占位符脱敏，年份按设计保留）；payload_hash =
  `ctx.fingerprint()`（sha256，跨进程稳定）；request_id = `REQ-JEV-`+uuid；
  `current_decider()` 改用 `load_role_config(ModelRole.JEV)`。
- **显式角色配置** `load_role_config(role, env)`：读
  `FINRISK_ROLE_{ROLE}_*`（MODE/ENDPOINT/MODEL_ID/CREDENTIAL_ENV/
  CONTRACT_VERIFIED/预算与上限等 17 键）；模板默认 off，**Key 存在不自动
  启用**；三个角色在同一产品进程里各自持有独立配置。
- **产品入口**（此前 Decider 无任何调用方）：
  - `actions.decide_intent()`：构造最小上下文 → 路由 → 配置核对 →
    受限 Runtime（绑定工作区持久账本）→ Jev 判断 → plan_operations →
    审计 `record_decision`；advisory=True / executable=False 结构性成立。
  - CLI：`intent-decide` / `model-check` / `model-probe`（probe 默认只读，
    `--live` 走服务端 LIVE_EVAL 门禁）。
  - HTTP：`/api/intent/decide`（不经 `_write` 全局锁）；`/api/explain/cancel`。
  - `adapter_factory` 可选参数仅用于受控测试注入捕获 opener 的适配器
    （默认 build_adapter，走同一适配器代码，唯一替换传输层）。

## 5. 预算账本 v3（`modeladapter.BudgetLedger`，sqlite3 单事务）

- **崩溃原子性与互斥同源**：`_read_write()` 用 `BEGIN IMMEDIATE` 读最新 →
  mutate → 原子提交。进程中途退出读到旧完整状态或新完整状态；不再有
  O_TRUNC 短写窗口，也不再创建锁文件（4D 锁文件曾被环境层删除保护拦截）。
- **空白文件 fail-closed**：0 字节/部分 JSON/无版本/非法数值一律
  InvalidInput，不静默重置。4E-C 修正：并发首次初始化时另一进程的
  sqlite 连接会先创建 0 字节文件（双子进程竞争测试真实复现），加 0.3s
  重读窗口区分「正在初始化」与「持久截断」——截断历史仍 fail-closed。
- **诚实迁移**：v1/v2 JSON 账本迁移到 sqlite 后原字节改名
  `.legacy-v{N}.json` 保留；v1 未记录币种/角色的金额标 `LEGACY` 桶 +
  `legacy_unallocated`（真实派发 fail-closed 待人工归属），不猜 CNY；
  v2 角色调用数不可知按 total_calls 保守上界。
- **角色独立计数**：`calls_by_role` / `by_role` / `_role_reserved`；角色
  cap 与工作区 cap 同时检查取更严——DeepSeek 的消耗不再占用 HY4 独立
  额度；角色金额分账不相加。
- **幂等对账**：reservation_id = uuid；`settled` 回执使重复 settlement
  不重复计次/计费；币种冲突保守保留预占（`cost_basis=
  currency_conflict_kept_reservation`）；unknown 结局保留预占。
- **unknown_price_without_reserve 闸门**：real + 已确认金额预算 + 价目
  未知且无 unknown_cost_reserve → 派发前拒绝。

## 6. 服务端锁拆分（`explain.py` + `web/server.py`）

`generate_draft` 拆为三段（语义逐段保留）：`prepare_generate`（DB 临界区：
路由/身份/预算/复用/建 pending 草稿）→ `invoke_prepared`（**无锁**网络
等待）→ `complete_generate`（临界区：取消检查 → 迟到结果丢弃 → 依据重核
→ 校验 → 持久化）。HTTP `_explain_generate` 同样三段；集成测试用
`runtime_hook` 受控注入延迟替身，证明生成等待期间 `/api/explain/cancel`
与 `/api/intent/decide` 快速可达、迟到结果不采纳。

## 7. 验收测试（任务书 T5：三个新文件，首跑日志留档后另起修复）

| 文件 | 用例数 | 覆盖 |
|---|---|---|
| `tests/unit/test_phase4e_provider_wire.py` | 15 | 官方 wire 编码/解码、按 ID 关联、概率约束、Noul/Score、model 身份、大小上限、402、finish_reason、价目 6/18、risk_review 不入 criteria |
| `tests/integration/test_phase4e_intent_entry.py` | 10 | off 诚实 unknown、real 全链路（捕获 opener + 官方 wire → candidate + 账本持久 + state 最小化脱敏）、两轮上下文、criteria 外 choice 不采纳、mixed、预算跨重启、工作区隔离、CLI subprocess（含 real 缺凭据诚实 unknown）、HTTP 并发取消/意图可达 |
| `tests/integration/test_phase4e_budget_recovery.py` | 7 | 双子进程竞争最后额度（3 轮）、预占后崩溃恢复、连续预占硬退出账目自洽、跨进程 settlement 重放幂等、空白文件不归零、v1 迁移不猜币种、角色分账独立 |

首跑与修复记录（均另起文件留档，不覆盖）：
`var/phase4e/pytest-4d-first-run.txt`（13 failed：4D 测试按官方协议连带
重写）、`pytest-4e-wire-first-run.txt`、
`pytest-4e-intent-entry-first-run.txt`（首轮抓到 `actions.decide_intent`
引用未导入 `explain` 的 NameError——真实调用路径会在运行时崩溃，已修）、
`pytest-4e-budget-recovery-first-run.txt`（首轮抓到并发首次初始化的空白
文件误判，已修）、`pytest-4d-regression-4e.txt`、
`pytest-full-suite-4e-first-run.txt`（677 passed / 1 failed → 竞争窗口
缺陷）、`pytest-full-suite-4e-final.txt`（最终全量）。

## 8. 本轮不动（与任务书一致）

正式导出链路、多 Agent、其他任务类型、OCR、平台/MCP 接入、录片与打包。
`PROVIDER_MAPPINGS` 仍为空；`provider_contract_verified` 仍待首次真实调用
后由用户确认；Jev 字段精确映射与 HY4 完整 schema 兼容性以真实联调为准。

## 9. 交付口径（任务书 T6：六项分开，不合并成「全绿只等 Key」）

① **已运行的离线代码验证**：678 collected / 全量绿（见 §7 最终日志）；
   反例探针 before 5/5 → after 0/5；真实调用 0 次、费用 0。
② **线协议一致性**：questions/answers map、choice/noul/score 字段、
   概率与容差、confidence 语义、input_tokens、Hy4 价目 6/18 —— 均按
   2026-11-07 官方页面原文实现并有测试；**未测**：真实网络响应的
   逐字节形状（需联调）。
③ **产品入口接线**：CLI intent-decide / model-check / model-probe 与
   HTTP /api/intent/decide 已由 subprocess / 真实本地服务客户端取证，
   审计与工作区账本绑定；**未测**：浏览器页面交互（人工验收）。
④ **真实 provider 鉴权/生成/费用**：**完全未测**——无 Key、无预算授权、
   账号开通范围未确认；全部 fail-closed 路径已测（缺凭据 → 诚实 unknown）。
⑤ **人工语义审阅**：解释草稿与意图候选的语义质量未评估（advisory 输出
   仅供人工复核，本轮只验结构）。
⑥ **正式导出/平台缺口**：导出链路本轮未动；平台部署、MCP、在线取数、
   外部共享脚本补丁仍为待办（见 SUBMISSION_BASELINE §9）。
