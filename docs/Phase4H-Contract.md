# Phase 4H 增量小契约（三项责任层修复）

状态：2026-11-08 冻结，用于本轮实现与成对用例；只描述增量字段与判据，不重定义 Fact/Task/Calculation 等核心对象。
本契约不是新阶段架构，不改变 F1–F7、N1–N7、G1–G5 或初赛提交基线（2026-11-06 13:29）。

## 0. 共同口径
- 一个 Agent、单公司单份 risk_review；Jev 判断语义，代码解析对象/守范围/守版本/守取消，人负责正式采纳。
- 三模型是角色分工，不串联、不静默换模型；离线 wire 替身永久标注，不冒充真实模型响应。
- 变更只作用于 `dev/finrisk/` 业务代码与测试；根目录规则文件的既有未提交修改不回退、不覆盖。

## 1. T1 目标选择契约 `target-scope-v1`（新 `src/finrisk/scope.py`）
- 复用 `Referable.ref_id/ordinal/revision_no`、`IntentCandidate.refs`、`ProposedStep.refs`；不新增核心域对象。
- `ScopeRef{ordinal:int>=1, kind:str, ref_id:str, revision_no:int|None, short:str}`；registry 为本次呈现清单。
- `registry_fingerprint(task_id, task_version, refs)` = sha256(契约版本 + 任务 ID/版本 + 有序 (ordinal,kind,ref_id,revision_no))[:20]；序号只在该指纹下有效。
- 同一次 Jev 请求内新增受限问题，**问题 ID 绑定该指纹**：
  - `q_target_scope::<fp>`：Choice，criteria 恰为 `all` / `refs` / `unknown`；
  - `q_target_pick::<fp>::<ordinal>`、`q_target_drop::<fp>::<ordinal>`：每条 referable 一个 Noul（0–1）；
  - Noul >= 0.5 判为"明确选中/明确排除"，0.5 是对称分界（非模型准确率阈值、未标定）；问题未 `status=ok` 视为未知。
- `TargetAnswer{scope, picks, drops, registry_hash, reason}` 为**结构化**结果，不从自然文本拼字符串猜测。
- `resolve_scope(...)` 由代码完成最终判定，输出 `ResolvedScope`：
  - `kind = all | refs | unresolved`；缺目标、指纹不符、未答、冲突一律 `unresolved`，**不默认 all**；
  - `refs`：picks 非空、picks 与 drops 不相交、每个 ref 属于当前 task、kind 正确、`revision_no` 与当前有效修订一致；否则 unresolved；
  - `all`：不得同时出现 picks/drops，否则 unresolved；
  - `requested_refs` / `dependency_refs` / `excluded_refs` 分列；`ordinal_basis` 记录指纹、`task_version` 记录版本。
- READ 服务端按 `requested_refs` 过滤 `fact_rows`；EXPLAIN 把同一 scope 带入 `build_explanation_input`，过滤 facts/evidence/calculations 与校验上下文；仅按指标依赖由代码补 `dependency_refs`，不扩成整份报告。
- 返回 `resolved_scope`（kind、对象 ID、版本依据、实际数据）；CLI 与页面显示同一范围。unresolved 返回具体澄清且 `draft is None`。
- 显式 `daily`/`deep` 按钮不解析自然语言：可传结构化 `--scope` / HTTP `scope`，由同一 `resolve_scope` 校验；未传时标为 `explicit_mode_all`（整任务按钮），并在视图注明"未做自然语言目标消歧"。这是与自动入口不同的**已知边界**，不是把"只看一项"扩成全量。

## 2. T2 缓存复用身份（`explain.call_identity` 增量）
- 新增三项，全部取自运行时真实资产、不含 Key、不可由前端填写：
  - `prompt_contract_hash`：SYSTEM_PROMPT + USER_TEMPLATE 模板 + 实际 OUTPUT_SCHEMA + FORBIDDEN_TOP_LEVEL_KEYS 的规范化 sha256；
  - `validation_policy_version`：显式版本标签 + 运行时校验资产指纹（`validate_output`/`schema_shape_errors`/`classify_numbers` 源码与分类常量、正则）；
  - `correction_policy_version`：同模型纠正一次的策略 ID + 实际反馈文本指纹。
- `thinking_mode` 继续参与身份；改变 SYSTEM 文本但**不改版本标签**也必须改变 `prompt_contract_hash` → 不复用。
- `_find_reusable` 要求旧草稿 `call_identity` 覆盖当前全部键且逐项相等；缺新字段的历史草稿保留但不作当前缓存，不删除、不回填"差不多"对象。
- 三类身份分开：`logical_generation_id` = 工作区 + `input_hash` + `basis_hash` + scope（跨尝试稳定）；`attempt_identity` = 实际 messages/schema/config 摘要（每次尝试可不同）；`call_identity` = 可复用结果身份。草稿另存 `request_summary`（消息摘要、schema 摘要、配置，不含 Key），纠正前后回执可关联同一逻辑请求。
- 完全不变的请求仍复用且外发 0 次；禁止以"关闭缓存"通过。

## 3. T3 取消覆盖同模型纠正链（草稿/PreparedGeneration 增量字段）
- 冻结字段：`logical_request_id`（首尝试 = 根 ID）、`root_request_id`（= 逻辑 ID）、`parent_request_id`（纠正尝试记父尝试 ID）、`attempt_id`（= 自身 request_id）。旧记录按自身 `request_id` 兼容，不按文件 mtime 猜根身份。
- 取消检查点：①创建尝试前；②派发前（`invoke_prepared` 用路径快照，不持全局锁）；③返回接受前（`complete_generate`）。检查自身 ID + 根 ID + 父 ID。
- 根请求取消后：未派发的纠正不发出；已在途的迟到结果隔离丢弃，状态 `cancelled`、无可用 `items`，原失败草稿/取消事件/纠正回执全部保留；不回滚事实、不伪称费用已退。
- 新 `request_id` 不自动构成新授权；重试只在用户明确发起新逻辑请求时成立。纠正不得切换 provider/model。
- UI 目前拿不到在途根 ID：**不新增无效取消按钮、不把后台取消测试写成页面用户可取消**；只在响应中给出 `logical_request_id` 供审计，UI 差距在报告中明确。

## 4. 成对用例与证据口径
- T1 正例：全部 / 单指标 / 第二项 / 两个目标 / 局部解释请求-依赖分列；反例：单指标回全量、未知 ref、跨任务 ref、过期序号指纹、无指向"这一项不对"、排除被当成选中、"不要改值只看某项"被当修改。
- T2 正例：同输入同资产复用（外发 0）；反例：改 SYSTEM 文本（版本标签不变）、改 schema、改数值校验规则、改 thinking、旧身份缺字段。另需证明 wire 请求正文真的消费了对应资产。
- T3 六个时点 + 独立审查路径（prepare_correction 后取消根、再返回纠正结果）+ 另一根请求不受影响 + HTTP 并发期间取消/读取可达。
- 每例比较实际 ref 集合与 expected_ref 集合、实际派发次数、最终文件回读、完整业务快照；不只断言 status/HTTP 200。首跑红记录另存，不覆盖。
