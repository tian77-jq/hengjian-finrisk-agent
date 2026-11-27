# V3 F01 历史比较事实身份兼容方案（只读提案与隔离演练）

> 状态：**方案 + 测试侧只读预览原型**。本轮**没有**产品写入口、**没有**执行迁移、**没有**打开真实用户库、**没有**真实模型调用。
> 适用：首版单公司、单份定期报告 `risk_review` 的 `total_assets_yoy`（资产总额增减披露值）。
> WorkBuddy 历史证据目录为 `.git-local/b-phase-20261109/`，Sol 复验另存 `.git-local/sol-b-review-20261109/`。原型代码仅在 `tests/tools/` 与 `tests/integration/`。

## 1. 问题与边界

`comparison-v1` 要求把「当前观察时点 / 比较基期 / 三列原始表头 / 三列位置」绑定为 `ComparisonBasis`。旧库里的 `total_assets_yoy` 事实只有 `2025-12-31` 时点、无比较元数据，`gates.fact_semantic_reasons()` 会持续返回 `comparison_basis_unverified`，因此该事实不能进入计算、解释或正式导出。

不能靠「值看起来一样」直接新建身份：`FactKey.canonical()` 含观察期间，旧 ID 与新 ID 天然不同；人工决定、历史修订、已生成报告都必须保留可追溯性。本方案只提出一个**只读**的身份迁移提案，把「是否接纳」留给人工决定。

## 2. B1 实测结论（不是静态推测）

探针：`.git-local/b-phase-20261109/b1_probe.py` → `b1-probe.json`。隔离库 `b1-isolated.db`，真实公开 PDF `442abf9f…pdf`。

| 项 | 实测结果 |
|---|---|
| 旧 key | `total_assets_yoy|ENT-ISS-SSE:601328::consolidated|consolidated|na|2025-12-31~2025-12-31|instant|PCT|CNY` → `FCT-c770afef010c97c4` |
| 真实 PDF 抽取 key | 同字段，期间 `2026-09-30~2026-09-30` → `FCT-d59ee19322e1efe2` |
| `derive(old.key, comparison.current_at)` | 与抽取 key **完全一致** |
| 历史修订引用 | `REV-c770afef010c97c4-r001` 可按 `fact_id + revision_no` 回读；`FactRef.of()` 携带 `(fact_id, revision_no)`；旧 ID 不改、不复用 |
| 两次重抽 | 只留 1 条候选 `CND-7b18d7a12b89fe6e`，`reason` 是说明文字 |
| **相同值 / 相同文档 / 不同比较基期** | `2025-12-31` 基期与 `2024-12-31` 基期生成 **不同 `evidence_id`**（`EV-b4c4a1715b0e6b26` / `EV-b9a2dd8121ddf35b`），却生成**同一个 `candidate_id`**；`CandidateRepo.add()` 的 `INSERT OR IGNORE` 吞掉第二条，第二条比较关系的 `reason` 全部丢失 |
| 不同文档版本 | `variant_no=3` 产生不同 `doc_id` → 不同 `candidate_id`，候选可区分 |
| `FactCandidate` 字段 | 只有 `candidate_id, task_id, fact_id, field_code, candidate_value, candidate_raw, reason, status, doc_id, created_at`；**没有结构化来源/比较关系列** |

现有候选表不足以承载同一旧事实的多个不同来源或比较关系。Sol 用真实 `persist_report()` 和人为替换基期的受控字段独立复现了折叠。旧 CND 和 `reason` 只用于定位问题，不能授权 `apply`。`doc_id` 由 `(task, listing, report_type, period, variant_no)` 决定，不含 `file_sha256`；预览同时比对哈希、版本号和存储证据。

### 消费者与必须失效的闭包

| 消费者 | 代码位置 | 迁移获批后应如何处理 |
|---|---|---|
| 事实详情 | `api.py::fact_view` | 旧 ID 保留可查；只读历史读取与当前手选/写入解析必须分开 |
| 手选注册表 | `actions.py::referable_registry` + `scope.py::registry_fingerprint` | 清单含 `ref_id/revision_no` 与 `task_version`；新增身份会改变序号与指纹，旧序号答案须判 `stale_registry` |
| 直接/传递计算 | `calc_input` + `deps.invalidate()` | 复用现有失效传播，不另写一套；无关指标不得进入闭包 |
| 解释依据 | `explain.py::basis_material/compute_basis_hash` | 覆盖全部事实（含被排除项）、计算、证据、候选、`task_version`；迁移必然改变 `basis_hash`，旧草稿自动失效 |
| 复核 | `review`、`claim.review_state` | `deps.invalidate()` 标 `stale`，历史复核保留不删 |
| 正式导出预览 | `report.py::plan/prepare` | `PreviewBinding` 绑定 `task_version + digest`；`commit()` 再次重算，迁移会让已准备但未提交的预览冲突 |
| 门禁 | `gates.py::fact_semantic_reasons/publish_reasons` | 旧事实继续 `comparison_basis_unverified`；新身份必须重新走规则确认与人审 |

B1 只读盘点确认：`fact_view` 返回 `comparison=null` 与 `publish_reasons`；注册表含旧事实（序号 6）；`gates.publish_reasons` 与 `report.plan('formal')` 都把引用旧事实的线索排除。

## 3. B2 只读预览契约

测试侧原型：`tests/tools/comparison_migration_preview.py`；验收：`tests/integration/test_comparison_migration_preview.py`；产物：`migration-preview.json`。
策略标识 `comparison-identity-preview-v2`。`ReadonlySnapshot` 使用 `mode=ro`、`query_only` 和显式读事务。首次 SELECT 固定快照，后续查询不跨提交混读。`preview_dependency_closure()` 只做 SELECT，`reviews` 列出本轮需要变 stale 的复核，旧复核历史另行盘点。

```
preview_comparison_identity_change(snapshot, task_id, candidate_id, observed,
                                   expected_old_revision_hash=None)
```
`observed` 由测试驱动从版本化公开 PDF 的真实抽取结果构造。预览核对待处理候选、文档与任务版本、同指标位置的持久化证据、证据 ID、原文及三列定位。若同一指标位置有多个证据，保守阻断；若相同 PDF 哈希下提交了无持久证据的替换基期，同样阻断。这是测试侧一致性检查，产品未来应在服务端重新从绑定的 PDF 和结构化证据解析，不能把调用者提供的 `observed` 或旧候选的单行当作授权。

通过时输出任务及版本、候选及状态、旧身份与修订哈希、目标语义键及任务内 ID、比较关系、来源（含文档版本、PDF 哈希、证据 ID、页行列、原文哈希、原始和规范化值）、闭包、历史盘点和资格限制。`preview_digest` 覆盖完整提案正文，仅排除结果说明字段 `status/reason_code/reason` 及摘要本身。`candidate_authorizes_apply=false`。
新事实资格固定为 `unconfirmed` + `requires_fresh_review=true` + `copied_as_qualification=false`，**不复制**任何人工结论。

原交付的 13 类单因素反例由 `CASES` 和 `test_blocked_cases` 一一对应。`metric_mismatch`、`row_locator_unverified` 及其它防御分支不计入原 13 类。Sol 另测 `ambiguous_source_evidence`、`source_evidence_unverified` 和 `candidate_not_pending`。相同数字不能替代来源一致。

同快照摘要稳定；同语义键在不同任务的 ID 分别独立重算。预览 JSON 保存 12 张业务表各自的前后行数与摘要，以及 `invalidated/stale` 计数。`legacy_missing_comparison` 是元数据事实，真实发布门禁通过隔离副本上的 `gates` 与 `report.plan()` 另测。演练要求新建或空工作目录，并独占创建输出，避免覆盖已存在的数据库或历史证据。

原隔离库的 WAL 经 checkpoint 后为 0 字节。Sol 另在隔离库保留非空 WAL，验证读事务内仍可重复读到旧快照，独立只读连接通过 `sqlite3.Connection.backup()` 得到含新提交的副本，两侧逐表摘要一致。`mode=ro` 可能使用 SQLite 共享内存，不承诺目录字节完全不变。真实用户库没有用 `Workspace` 打开。

## 4. 未来 `apply` 的事务顺序（本轮未实现）

以下是**提案**，不是已实现代码；需单独授权后实现产品写入口。

1. 写入口需要单独设计授权与结构化来源绑定。服务端从版本化 PDF 独立解析证据。进事务后重读任务、旧 active 修订、候选状态、文档、结构化证据与所有竞争者，在同一连接比较版本、旧修订哈希、来源指纹和迁移提案摘要。若由交互视图发起，重算并比较用户确认时的 `basis_hash`、`registry_fingerprint` 及相应 `view_digest`。导出 `PreviewBinding` 是独立的版本和报告摘要契约，不能代作迁移确认。
2. 事务内先以任务、操作类型及幂等键检查已有回执，并比对完整请求摘要。精确重放返回原回执；同键异参冲突。仅新操作继续执行上述状态重查和目标占用检查，避免已成功重放被新身份本身拦截。
3. 在**同一事务**内：
   - 登记旧→新身份关系（独立表，不改写旧 `fact` 行的 `semantic_key`/`fact_id`）；
   - 复用 `facts.ensure_in(c, ...)` 与 `facts._add_revision(c, ..., comparison=...)` 的同连接写法，参照 Patch。`Workspace.put_fact()` 自带 `BEGIN IMMEDIATE`，不能嵌入已有写事务。新身份 r1 为 `unconfirmed`；
   - 把旧身份退出当前消费集合（状态变更或显式的当前集合标记），保留全部历史修订、人工决定、已生成报告快照；
   - 调用现有 `deps.invalidate(c, task_id, fact_ids=[old_fact_id])` 传播直接/传递失效，并同步 `task.version += 1`；
   - 在同一事务写入可独立回读的持久化回执，记录提案摘要、请求摘要、幂等键、来源指纹和版本。若使用事务外审计输出，单独处理其失败，不能据此重执行已提交操作。
4. 提交后：新身份重新走规则确认 → 人工复核 → 才可能进入导出；旧 ID 的历史读取与当前手选/写入解析必须分开路由。
5. 新 ID 已占、来源漂移、候选无法消歧、任一迁移绑定或交互绑定不符时拒绝新操作。若已有准备中的导出，仍由 `report.prepare/commit` 校验其自身 `PreviewBinding` 与当前 `plan()`，并用隔离用例证明旧预览不再可提交。保留历史已发布快照。

### `deps.invalidate()` 未覆盖的三类消费者

- **解释草稿**：草稿是 `<db>.explanations/` 下的 JSON，不在数据库关系图内。迁移改变 `basis_material()` 中的事实集合、候选集合与 `task_version`，`basis_hash` 必然变化；`load_draft()`/复用判定须按现有 `basis_hash` 重新检查，不得按 `draft_id` 直接复用。
- **已准备导出预览**：`ReportSnapshot` 是冻结快照，`deps.invalidate()` 不改它。`prepare()` 已校验 `PreviewBinding.task_version/digest`，`commit()` 再次 `plan()` 重算；迁移后旧预览应冲突（或显式标 `conflict`），不能沿用旧快照提交正式报告。
- **对象注册表**：`referable_registry()` 每次按当前 `fact` 清单重建，`registry_fingerprint()` 绑定 `task_version` 与每个 `ref_id/revision_no`；`resolve_scope()` 已把 `answer.registry_hash != fp` 判为 `stale_registry`。迁移后旧序号答案应自动失效，不需要手工改注册表。

## 5. 本轮未测项（后续写入口的必测项，不能用本轮结论替代）

- 并发两个 `apply` 提交同一预览、重放同一幂等键、事务中途失败后的回滚与迟到响应；本轮只验证只读预览可验证的断言。
- `apply` 后的真实写入链、失效传播结果、新身份的规则确认与人审闭环、正式导出独立回读。
- 候选处理界面、真实浏览器 200% 缩放与键盘路径、normal/drill 隔离库。
- 真人验收、正式纳入、真实模型语义质量、平台/MCP 接入。
- 历史快照中的人工 `reject` 修订：本夹具只有 `accept/question/reject` 三种复核决定与一条已发布快照，`legacy_rejected_revisions` 实测为空并如实登记，未构造 rejected 修订的迁移目标。
- 所有历史记录均为隔离夹具**合成**，明确标注 `synthetic_history=true`，不是真人复核或真实导出证据。

## 6. 证据与复现

```bash
cd "D:/Financial Agent/dev/finrisk"
# B1 在独立 pytest 临时目录复现，不重跑固定历史输出目录中的旧探针
.venv/Scripts/python.exe -m pytest -q \
  tests/integration/test_comparison_migration_preview.py::test_real_persist_report_collapses_candidate_but_preview_blocks \
  --basetemp="<全新目录>"
# B2 交付预览（14 个正反例）
FINRISK_NETGUARD=1 PYTHONPATH="tests/netguard;src" \
  .venv/Scripts/python.exe tests/tools/comparison_migration_preview.py \
  --out "<新运行目录>/migration-preview.json" \
  --work-dir "<新运行目录>/b2-dbs"
# B2 验收（全新 basetemp + JUnit）
FINRISK_NETGUARD=1 .venv/Scripts/python.exe -m pytest \
  tests/integration/test_comparison_migration_preview.py -q \
  --basetemp="<全新目录>" --junitxml="<run>/b2.xml"
```

原始材料：`b1-probe.json`、`migration-preview.json`、`b2.xml`/`b2.txt`、`b2-cli.txt`、`full.xml`/`full.txt`、`HANDOFF-TO-SOL.md`。
`docs_hash` 以 `build_manifest.json` 为准，本文不写死哈希，避免自指追逐。
