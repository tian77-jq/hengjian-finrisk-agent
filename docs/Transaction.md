# Transaction.md（Phase 1 修订版）

> 覆盖：创建、修改、重新取数、重算、人工纠正、人工复核、导出、取消、重启恢复。
> 修订要点：**幂等键与 payload 摘要分离**、**文件系统与 SQLite 不宣称同一原子事务**、**取消后旧运行不得提交**、
> **删除 `--allow-stale`**、**审计独立提交**。

---

## 1. 七步提交协议（所有写操作共用）

```
① resolve   解析目标（"上一家/第二项/改成三季度" → target_ref，不写成事实）
② plan      生成 Patch：changed_fields / preserved_fields / expected_version / reason / recompute_scope
③ precheck  版本一致 + 范围白名单 + 权限 + 运行未取消
④ stage     写暂存区（业务表不可见）
⑤ recompute 按 recompute_scope 重算，重跑 L1–L3 检查
⑥ validate  不变量全部通过才允许提交
⑦ commit    单事务写新版本快照；使旧派生视图与旧复核失效；审计**另事务**提交
```

任一步失败：丢弃暂存，**不留部分成功**。`③` 与 `⑦` 之间会**再次检查取消标志**（见 §5）。

---

## 2. 幂等：key 与 payload 分离

| 概念 | 含义 | 作用域 |
|---|---|---|
| `idem_key` | **同一次逻辑请求**的身份 | `(task_id, operation, idem_key)` |
| `payload_hash` | 该请求的**内容摘要** | 与 key 同存 |

规则：

- 同 `key` + 同 `payload_hash` → 返回已记录结果（不重复执行）。
- 同 `key` + **不同** `payload_hash` → `IdempotencyConflict`（不复用旧结果）。
- 不同 `task_id`（或不同逻辑请求）即使内容完全相同，**不得全局合并**——作用域含 `task_id`，因此不会误合并。
- 幂等记录与业务写入**同时提交**（同事务），避免"执行成功但幂等未记"。

---

## 3. 文件提交协议（下载/导出）

文件系统与 SQLite **不是**一个原子数据库事务。采用可补偿的两阶段：

```
S1 暂存：写 root/staging/{file_id}.part
S2 校验：流式 SHA-256 + 字节数，不符即失败
S3 预备：INSERT file_object(state='prepared', sha256, rel_path)
S4 发布：os.replace(staging → objects/{sha[:2]}/{sha})  ← 不可变对象，同名即同内容
S5 登记：UPDATE state='published', published_at
```

**中断后的识别与处置**（`store/files.py::recover`）：

| 现场 | 判据 | 处置 |
|---|---|---|
| 半文件 | `staging/*.part` 存在但无对应 `file_id` 记录 | 标记 `orphan_staging`，移入 `quarantine/`，不删证据 |
| 孤立对象 | `objects/` 有文件但 DB 无记录 | 标记 `orphan_object`（内容可保留，不自动登记） |
| 预备未发布 | `state=prepared` 且目标对象已存在且哈希一致 | 补 `S5`，标 `recovered` |
| 预备未发布且对象不存在 | `state=prepared`、文件缺失 | 标 `failed`，允许重抓 |
| 已发布但文件缺失 | `state=published`、路径不可读 | 标 `missing`，禁止导出引用该文件 |
| 未完成导出 | 导出目录存在 `.tmp` 且无完成标记 | 删 `.tmp`（仅限本项目导出目录），导出资格不变 |

**不删除**：`quarantine/` 与 `failed` 记录保留，作为可审计证据。

---

## 4. 操作矩阵

| 操作 | 事务边界 | 幂等键 | 版本冲突 | 失败回滚 | 下游失效 |
|---|---|---|---|---|---|
| 创建任务 | 任务 + version=0 | `(task,create,req_hash)` | — | 删任务行 | — |
| 修改任务字段 | 七步 | `(task,patch,patch_id)` | `expected_version` 不等 → `VersionConflict` | staging 丢弃 | 依赖事实的 L3 / 计算 / 线索 / 复核 |
| 重新取数 | 文件协议 + 文档行（**两段**） | `(task,refetch,listing+period+variant)` | 同哈希 → 复用；不同 → 新 `variant_no` | 删除半下载文件；文档行回滚 | 该文档全部事实/计算/线索/复核 |
| 重算 | 计算行 + 输入快照（短事务） | `(task,calc,spec+inputs_sha)` | 输入修订变 → 新 `calc_id` | 不写任何计算 | 引用该计算的线索/复核 |
| 人工纠正 | 新修订 + 重算（同一事务） | `(task,correct,fact+new_value_sha)` | 同上 | 全回滚 | 该事实下游全部 |
| 人工复核 | 复核行 | `(task,review,claim+claim_version)` | 目标版本变 → 拒绝，提示重审 | 不写复核 | 导出资格 |
| 导出 | 只读快照 + 文件协议 | `(task,export,version+template)` | 非当前版本 → 拒绝（**无 allow-stale**） | 清 `.tmp` | — |
| 取消 | 标记 run | `(task,cancel,run)` | — | — | 允许；数据保留 |
| 重启恢复 | 扫描 `in_flight` | — | 按 `exec_id` 查真实结果 | 不自动重放写操作 | 需人工确认后续跑 |

**历史导出**（替代 `--allow-stale`）：独立操作 `export_reviewed_snapshot(task, version, exported_at)`，
只允许导出**当时已全部复核通过**的版本，产物命名含版本与时间，并在报告首页标注"历史快照，非当前版本"。
它不能绕过复核与一致性门禁，只是把"当时的合法状态"重新输出。

---

## 5. 取消语义

- `run.cancel_requested=1` 后：正在运行的步骤在**下一次提交前**检查并放弃写入（`RunCanceled`）。
- 已完成写入不回滚、不删除（数据可审计）；但 `run.status=canceled` 会使**后续**步骤拒绝执行。
- 旧运行能否错误提交：**不能**——提交路径统一经过 `_assert_run_active(run_id)`，比对 `run.status` 与 `cancel_requested`。
- 测试：`integration/test_cancel.py`（提交前取消、提交后取消、旧 run 提交被拒、状态留存）。

---

## 6. 审计

- `audit` 表用**独立连接、独立事务、立即提交**；业务回滚不影响审计。
- 记录：`event_id, task_id, run_id, kind, payload(JSON, 已脱敏), created_at`。
- 审计**不参与**业务门禁判定（避免"日志写失败就阻断业务"），但导出前检查审计可写性，写不进去就不导出。

---

## 7. 不做的承诺（明确）

- 不承诺文件与数据库强一致：只承诺**可检测、可补偿**。
- 不承诺断电级 crash-safe：只承诺**进程级中断**可恢复（测试用故障注入模拟）。
- 不承诺并发多写：首版单用户本地，SQLite `WAL` + `BEGIN IMMEDIATE` 串行化写。

---

## 8. Phase 1.1 修订：补丁身份三分 + 乐观锁令牌

### 8.1 为什么改

旧实现把 `patch_id` 直接由业务对象（`fact_id` 等）派生，结果：

- 同一事实的两次**不同**修改会撞同一个 `patch_id`（`UNIQUE constraint failed: patch.patch_id`）；
- 反过来，同一个逻辑请求重试时又因为服务端"自动换成最新版本"而变成两次写入。

两处都把"请求身份"和"业务对象身份"混成了一个东西。

### 8.2 三分定义

| 身份 | 取值 | 用途 |
|---|---|---|
| 请求身份 `request_key` | 显式 `idem_key`，否则 `auto:{该任务已有补丁数+1}` | 区分"同一次逻辑请求" |
| 业务对象身份 | `changed_fields`（如 `fact:FCT-xxx`） | 记录"改的是谁" |
| 内容摘要 `payload_hash` | 值/原因/来源/确认/单位/币种/文档/列/证据/备注/修订号 | 判断"内容是否相同" |

`patch_id = hash(task_id, request_key, payload_hash)`。

- 同 `request_key` + 同 `payload_hash` → 重放，返回原补丁；
- 同 `request_key` + 不同 `payload_hash` → `IdempotencyConflict`；
- 不同 `request_key` + 同内容 → 两条独立补丁（真实发生了两次修改，审计要能看出来）。

### 8.3 `expected_version` 不进 `payload_hash`

`expected_version` 是**并发令牌**（调用方看到的任务版本），不是"要写入的内容"。
把它放进 `payload_hash` 会让"同一请求的第二次重试"必然变成"不同内容"——
因为第一次提交已经把版本推进了，重试就永远冲突，幂等直接失效。

它仍然参与冲突检测：`PatchSpec.expected_version` 与当前 `task.version` 不等即 `VersionConflict`。
`revise_fact(..., expected_version=...)` 是**必填参数**，服务不会"自动换成最新版本"掉进隐式覆盖。

- **测试**：`regression/test_phase11_patch_identity.py`（6 条，含同 key 不同内容冲突、
  跨任务独立、只改 `expected_version` 可重放、并发改版显式冲突）。

---

## 9. Phase 2B 增量：复核的版本绑定与两阶段导出

### 9.1 `review` 是"带令牌的事件追加"

```python
review_claim(task, claim, *, decision, reviewer, idem_key=None,
             source="human", expected_version=None, expected_basis=None)
```

事务内顺序：**先**校验 `expected_version`（任务版本）与 `expected_basis`（`claim_basis_hash`），
**再**取 `seq`、写事件、更新 `claim.review_state`、记幂等。任一校验失败即抛
`VersionConflict` / `BasisConflict`（CLI 退出码 4），不写任何行。

- `expected_version` 与 `expected_basis` 都是"用户实际看到的东西"，服务不会自动换成最新值；
- `idem_key` + 同内容 → 返回原事件（`replayed=True`）；同 key 不同内容 → `IdempotencyConflict`；
- 不同 key（或未给）→ 新增事件，即使决定相同；发布只认最新一条非 stale 事件。

### 9.2 导出是两阶段，提交前必须重算

| 阶段 | 函数 | 产物 | 失败语义 |
|---|---|---|---|
| 计划 | `report.plan()` | 纳入/排除/文档/复核来源 + `digest` | 不写库 |
| 冻结 | `report.prepare()` | `report_snapshot(status=prepared)` + 审计 `report_prepared` | 可重复，序号递增 |
| 渲染 | `commit()` 内部写 `.tmp` | 临时 md/json | 不对外可见 |
| 提交 | `commit()` 重算 `plan()` | `os.replace` + `status=published` | 摘要/版本不一致 → `status=conflict` + `ExportConflict` |

`digest = sha256({kind, task_version, included[], excluded[], documents[]})`。
它覆盖"纳入集合"本身，所以**不加版本也会变**：预览后只要有一条结论被复核，
`included[].review_id` 变化就会让 `digest` 变，提交被拒。

### 9.3 幂等与审计的边界

- `idem` 与 `audit` 是**不同**的库连接（`tx/`），异步提交；
- 审计不参与业务判定，只用于回查"谁在什么时候做了什么"；
- `reviewer` 是审计标签，**不做身份认证**（报告里写明这一点）。

### 9.4 意图决策层不在这条事务链上

`intent.py::record_decision()` 只写一条 `audit(kind='intent_decision_recorded')`，
`payload.executed` 恒为 `False`，`OperationPlan.executable` 恒为 `False`。
它**不**进入 `store.tx()`，也不碰任何事实/计算/结论/复核表（有回归用例守住）。

---

## 10. Phase 3A 增量：发布资格与预览绑定

### 10.1 工作区模式不在事务参数里

模式是**库的属性**（`workspace_meta.mode`，建库时写），不是 `SELECT`/`INSERT` 的参数，
也不是 CLI/HTTP 请求能改的东西。它只影响两件事：

| 用途 | 取值来源 |
|---|---|
| 门禁接受哪些复核来源 | `gates.publish_review_sources(ws.store.mode)` |
| 产物资格（`formal` / `drill`） | `report._qualification(kind, snapshot.workspace_mode)` |

因此"这次算演练"不是一个可以夹在事务里的开关——想让 `test` 事件通过门禁，
必须**换一个库**，而那个库的产物会带 `drill` 资格。

### 10.2 导出的"预览绑定"

`prepare(ws, task, kind, *, expected_digest=None, expected_version=None)`：

- `expected_digest` 来自 `plan()` 的 `digest`（覆盖 `kind / task_version / included / excluded /
  documents / workspace_mode`）；
- 不传 = 服务端自己取最新（CLI 的普通导出）；
- 传了但当前 `digest` 不同 → `ExportConflict("preview", …)`，**不冻结快照、不落文件**；
- 页面流程固定为"先预览 → 用预览的摘要提交"，所以"看完预览后有人改了复核"会被挡住。

`commit()` 仍然在渲染后重算一次 `plan()`，与快照 `digest`/`task_version` 比对；
两处校验回答的是不同问题：`prepare` 防"拿旧预览提交"，`commit` 防"渲染期间状态变了"。

### 10.3 写操作的唯一实现

`actions.py` 是 CLI 与工作台共用的写入口。它只做编排（取对象 → 调服务 → 拼返回），
业务判定仍在 `service.py` / `gates.py` / `report.py`。这样"网页按钮"与"命令行"不可能
分叉出两套规则；测试也因此在两个入口上验证同一件事。

## 比较身份变更与旧库兼容（2026-11-08）

schema v4→v5 只增加 comparison_json 空列；不改事实、复核、候选和快照。旧身份重抽到新当前时点身份时，留候选并停止该字段的新建；已有人工决定保留。新修订的比较信息与数值在同一SQL事务持久化；人工值修订沿用已保存来源关系，不能从前端注入。旧数据需显式处理身份迁移，本轮不批量迁移用户数据库。工具 tools/audit_comparison.py 使用 SQLite mode=ro 盘点旧比较行。新代码按口径重新判断旧产物当前资格；旧服务需重启才能执行新门禁。
